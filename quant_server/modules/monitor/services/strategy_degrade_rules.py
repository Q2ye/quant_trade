# -*- coding: utf-8 -*-
"""策略失效降级的可执行规则（纯函数，无 IO）。

对齐 `docs/06-标准规范/06_策略实盘准入标准.md` §五「运行期纪律与失效降级」：

| 触发 | 动作 |
|:---|:---|
| 实盘滚动 20 日回撤 ≥ 设计 MDD × 1.2 | 立即降级 S1 |
| 实盘滚动 20 日年化波动 > 设计上限 × 1.2 | 告警 + 归因（连续 2 周才降级） |
| 实盘年化波动 > 定位上限（B5） | 暂停新增仓位，回 G4 复核 |
| 信号频率与回测偏离 > 50% | 暂停（先查数据链路） |
| 连续 3 月跑输基准 | 暂停回 G4 —— **缺基准数据，当前不可执行** |
| 实盘 vs 回测偏差连续 2 周 > 2σ | 暂停归因 —— **缺偏差数据，当前不可执行** |

设计要点：

- **纯函数**：只吃 metrics/声明值，不碰 DB —— 便于单测，也让 `StrategyHealthService`
  保持「无状态纯计算」的定位。
- **缺数据不猜**：缺 `design_max_drawdown` / 定位上限时对应规则进 ``skipped``，
  而不是用某个默认值假装判定过；健康度本身是 ``insufficient``（样本不足）时
  整轮不判级（返回 ``status="insufficient"``）。
- **声明值来源**：`strategy_parameters` 表（`param_name`/`param_value`，JSONB）里的可选键
  ``design_max_drawdown`` / ``design_annual_vol`` / ``position_limit`` / ``position_profile``；
  缺失即未声明（与 T2-5 的 `target_capital` 同一张表、同一思路：未声明只告警不动作）。
  ⚠️ 不是 ``strategies.parameters``——`strategies` 表没有这个列（2026-11-27 核实）。
"""

import math
from typing import Any, Dict, Iterable, List, Optional

# ---------------------------------------------------------------------------
# 阈值
# ---------------------------------------------------------------------------
DESIGN_MDD_MULTIPLIER = 1.2
DESIGN_VOL_MULTIPLIER = 1.2
SIGNAL_FREQ_DEVIATION = 0.50

#: B5「定位上限」：年化波动率上限（06 §4.2 / §五，原文取值）
#: 主池进攻 ≤40% / 避险·轮动 ≤30% / 纯防守 ≤15% / 赔率型 ≤40% / 组合层 ≤25%
POSITION_VOL_LIMITS: Dict[str, float] = {
    "attack": 0.40,
    "arbitrage": 0.40,
    "defense": 0.15,
    "hedge": 0.30,
    "rotation": 0.30,
    "satellite": 0.40,
    "composite": 0.25,
}

#: 组合层上限（B5 组合 25%）
COMPOSITE_VOL_LIMIT = 0.25

#: 真实 `StrategyType` → 06 的「定位」映射。
#:
#: 为什么要这一层：`StrategyType` 枚举（`modules/strategy/constants.py`）里
#: **没有** attack/defense/hedge/satellite 这些 06 的定位词，直接按类型查上限
#: 会让绝大多数实例落到"无映射 → 跳过"。这里给每个真实类型一个默认定位；
#: 定位不准确的实例可显式声明 `position_profile` / `position_limit` 覆盖。
#:
#: 默认取向：没有明确防守语义的量化策略一律按「进攻/赔率型 40%」这一**最宽**上限，
#: 宁可少误停，也不拿未经验证的定位去停一个正在跑的策略。
TYPE_TO_PROFILE: Dict[str, str] = {
    "rotation": "rotation",          # 轮动（06：避险/轮动 ≤30%）
    "arbitrage": "arbitrage",        # 赔率型 ≤40%
    "trend_following": "attack",
    "cta": "attack",
    "technical": "attack",
    "multi_factor": "attack",
    "mean_reversion": "attack",
    "grid": "attack",
    "index_enhance": "attack",
    "market_making": "attack",
    "ml": "attack",
    "dl": "attack",
    "alpha": "attack",
    "custom": "attack",
}

# ---------------------------------------------------------------------------
# 动作与等级
# ---------------------------------------------------------------------------
DEGRADE_TO_S1 = "degrade_to_s1"
PAUSE_NEW_POSITIONS = "pause_new_positions"
PAUSE = "pause"
ALERT_ONLY = "alert_only"

#: 需要写库（把策略置为 paused）的动作
STATUS_WRITE_ACTIONS = frozenset({DEGRADE_TO_S1, PAUSE_NEW_POSITIONS, PAUSE})

LEVEL_CRITICAL = "critical"
LEVEL_WARNING = "warning"

DECL_DESIGN_MDD = "design_max_drawdown"
DECL_DESIGN_VOL = "design_annual_vol"
DECL_POSITION_LIMIT = "position_limit"
DECL_POSITION_PROFILE = "position_profile"


def _number(value: Any) -> Optional[float]:
    """转成有限浮点数；None/bool/非数值/NaN/inf 一律返回 None。"""
    if value is None or isinstance(value, bool):
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    return num if math.isfinite(num) else None


def position_vol_limit(
    strategy_type: Optional[str] = None,
    explicit: Any = None,
    profile: Any = None,
) -> Optional[float]:
    """定位上限：显式 ``position_limit`` > 显式 ``position_profile`` > 类型默认 > None。"""
    declared = _number(explicit)
    if declared is not None and declared > 0:
        return declared
    key = str(profile or "").strip().lower()
    if key in POSITION_VOL_LIMITS:
        return POSITION_VOL_LIMITS[key]
    type_key = (strategy_type or "").strip().lower()
    if type_key in POSITION_VOL_LIMITS:          # 兼容直接传 06 定位词
        return POSITION_VOL_LIMITS[type_key]
    mapped = TYPE_TO_PROFILE.get(type_key)
    if mapped:
        return POSITION_VOL_LIMITS.get(mapped)
    return None


def _rule(code: str, level: str, action: str, message: str, **extra: Any) -> Dict[str, Any]:
    rule = {"code": code, "level": level, "action": action, "message": message}
    rule.update(extra)
    return rule


def evaluate(
    health: Dict[str, Any],
    declarations: Optional[Dict[str, Any]] = None,
    *,
    strategy_type: Optional[str] = None,
    months: int = 3,
) -> Dict[str, Any]:
    """把一次健康检查结果映射成「动作」。

    Args:
        health: `StrategyHealthService._analyze` 的返回值（含 ``status``/``metrics``/``alerts``）。
        declarations: 策略声明值（``strategy_parameters`` 表里与本规则相关的键，由服务层读出注入）。
        strategy_type: 策略类型，用于查 B5 定位上限。
        months: 近段统计窗口（月），用于把信号总数折算成月均。

    Returns:
        ``{"status": "degraded"|"warning"|"healthy", "actions": [...], "rules": [...], "skipped": [...]}``
    """
    decl = declarations or {}
    metrics = health.get("metrics") or {}
    rules: List[Dict[str, Any]] = []
    skipped: List[Dict[str, str]] = []

    # ⓪ 样本不足 / 策略不存在：不判级（M-3）。3 个交易日的样本也能算出"回撤 40%"，
    #    若直接判级会把"刚上线的策略"当成"失效策略"停掉。
    health_status = str(health.get("status") or "")
    if health_status in ("insufficient", "not_found"):
        return {
            "status": health_status,
            "actions": [],
            "rules": [],
            "skipped": [
                {
                    "code": "INSUFFICIENT_SAMPLE",
                    "reason": "健康度未达可判定状态（{}），本轮不判级：{}".format(
                        health_status, "；".join(health.get("alerts") or ["未知原因"])
                    ),
                }
            ],
        }

    recent_mdd = _number(metrics.get("recent_mdd"))
    recent_vol = _number(metrics.get("recent_annual_vol"))

    # ① 既有健康度判定为 stop：直接暂停（把"体检结论"变成"动作"）
    if health_status == "stop":
        rules.append(
            _rule(
                "HEALTH_STOP",
                LEVEL_CRITICAL,
                PAUSE,
                "健康度判定为 stop：{}".format("；".join(health.get("alerts") or ["未知原因"])),
            )
        )

    # ② 回撤 ≥ 设计 MDD × 1.2 → 降级 S1
    design_mdd = _number(decl.get(DECL_DESIGN_MDD))
    if design_mdd is None or design_mdd <= 0:
        skipped.append({"code": "MDD_OVER_DESIGN", "reason": "未声明设计 MDD（design_max_drawdown）"})
    elif recent_mdd is None:
        skipped.append({"code": "MDD_OVER_DESIGN", "reason": "近段无回撤数据"})
    else:
        threshold = design_mdd * DESIGN_MDD_MULTIPLIER
        if recent_mdd >= threshold:
            rules.append(
                _rule(
                    "MDD_OVER_DESIGN",
                    LEVEL_CRITICAL,
                    DEGRADE_TO_S1,
                    "近段回撤 {:.2%} ≥ 设计 MDD {:.2%} × {:.1f}（{:.2%}）".format(
                        recent_mdd, design_mdd, DESIGN_MDD_MULTIPLIER, threshold
                    ),
                    observed=recent_mdd,
                    threshold=threshold,
                )
            )

    # ③ 年化波动 > 设计上限 × 1.2 → 告警 + 归因（连续 2 周才降级，见 T2-6.1）
    design_vol = _number(decl.get(DECL_DESIGN_VOL))
    if design_vol is None or design_vol <= 0:
        skipped.append({"code": "VOL_OVER_DESIGN", "reason": "未声明设计年化波动（design_annual_vol）"})
    elif recent_vol is None:
        skipped.append({"code": "VOL_OVER_DESIGN", "reason": "近段无波动数据"})
    else:
        threshold = design_vol * DESIGN_VOL_MULTIPLIER
        if recent_vol > threshold:
            rules.append(
                _rule(
                    "VOL_OVER_DESIGN",
                    LEVEL_WARNING,
                    ALERT_ONLY,
                    "近段年化波动 {:.2%} > 设计上限 {:.2%} × {:.1f}（{:.2%}），需归因".format(
                        recent_vol, design_vol, DESIGN_VOL_MULTIPLIER, threshold
                    ),
                    observed=recent_vol,
                    threshold=threshold,
                )
            )

    # ④ 年化波动 > B5 定位上限 → 暂停新增仓位，回 G4
    limit = position_vol_limit(
        strategy_type,
        decl.get(DECL_POSITION_LIMIT),
        profile=decl.get(DECL_POSITION_PROFILE),
    )
    if limit is None:
        skipped.append(
            {
                "code": "VOL_OVER_POSITION",
                "reason": "未声明定位上限（position_limit/position_profile），且策略类型 {} 无映射".format(
                    strategy_type or "未知"
                ),
            }
        )
    elif recent_vol is None:
        skipped.append({"code": "VOL_OVER_POSITION", "reason": "近段无波动数据"})
    elif recent_vol > limit:
        rules.append(
            _rule(
                "VOL_OVER_POSITION",
                LEVEL_CRITICAL,
                PAUSE_NEW_POSITIONS,
                "近段年化波动 {:.2%} > 定位上限 {:.2%}（B5），暂停新增仓位回 G4".format(
                    recent_vol, limit
                ),
                observed=recent_vol,
                threshold=limit,
            )
        )

    # ⑤ 信号频率偏离 > 50% → 暂停（先查数据链路）
    hist_monthly = _number(metrics.get("hist_monthly_signal_avg"))
    recent_count = _number(metrics.get("recent_signal_count"))
    window = max(int(months), 1)
    if hist_monthly is None or hist_monthly <= 0:
        skipped.append({"code": "SIGNAL_FREQ_DEV", "reason": "历史信号月均缺失或为 0"})
    elif recent_count is None:
        skipped.append({"code": "SIGNAL_FREQ_DEV", "reason": "近段无信号数据"})
    else:
        recent_monthly = recent_count / window
        deviation = abs(recent_monthly / hist_monthly - 1.0)
        if deviation > SIGNAL_FREQ_DEVIATION:
            rules.append(
                _rule(
                    "SIGNAL_FREQ_DEV",
                    LEVEL_WARNING,
                    PAUSE,
                    "信号频率偏离 {:.0%}（近 {:.2f}/月 vs 历史 {:.2f}/月），先查数据链路".format(
                        deviation, recent_monthly, hist_monthly
                    ),
                    observed=round(deviation, 6),
                    threshold=SIGNAL_FREQ_DEVIATION,
                )
            )

    # ⑥ 两条明确"代码零实现"的规则：不假装已判定
    skipped.append({"code": "BENCH_UNDERPERF_3M", "reason": "缺基准序列（超额收益未落库），暂不可执行"})
    skipped.append({"code": "BACKTEST_2SIGMA", "reason": "缺实盘 vs 回测逐周偏差序列，暂不可执行"})

    actions = _unique(action for rule in rules for action in [rule["action"]])
    if any(rule["level"] == LEVEL_CRITICAL for rule in rules):
        status = "degraded"
    elif rules:
        status = "warning"
    elif skipped:
        # 全部 skipped ≠ 健康：只是"没数据/没声明"。标 unknown，避免把
        # "未评估"当成"已通过"（S4）。
        status = "unknown"
    else:
        status = "healthy"

    return {"status": status, "actions": actions, "rules": rules, "skipped": skipped}


def _unique(values: Iterable[str]) -> List[str]:
    seen: List[str] = []
    for value in values:
        if value not in seen:
            seen.append(value)
    return seen


__all__ = [
    "ALERT_ONLY",
    "COMPOSITE_VOL_LIMIT",
    "DECL_DESIGN_MDD",
    "DECL_DESIGN_VOL",
    "DECL_POSITION_LIMIT",
    "DEGRADE_TO_S1",
    "DESIGN_MDD_MULTIPLIER",
    "DESIGN_VOL_MULTIPLIER",
    "LEVEL_CRITICAL",
    "LEVEL_WARNING",
    "PAUSE",
    "PAUSE_NEW_POSITIONS",
    "POSITION_VOL_LIMITS",
    "SIGNAL_FREQ_DEVIATION",
    "STATUS_WRITE_ACTIONS",
    "evaluate",
    "position_vol_limit",
]
