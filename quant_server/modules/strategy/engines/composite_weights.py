"""组合权重口径的**唯一定义处**（17 号 §8-1 组合公共化 / T6-2）。

## 为什么有这个模块

2026-11 审计发现「默认组合权重」在仓库里存在 **5 份互相独立的手写副本**，
其中两份还是**互相矛盾**的两套口径：

| 副本 | 口径 | 值 |
|:---|:---|:---|
| `modules/strategy/engines/capital_allocator.py` 类常量 | legacy 命名（etf_bottom/stock_low_high） | 0.8/0.5/0.2 |
| `scripts/ops/setup_composite.py` | legacy 命名（同上，字符串键） | 0.8/0.5/0.2 |
| `modules/backtest/services/backtest_service.py` | 按角色（防守/进攻） | 0.9/0.2/0.0 |
| `modules/strategy/services/composite_service.py` | 按角色（同上） | 0.9/0.2/0.0 |
| `scripts/ops/add_strategy_to_composite.py` | 加成员时的权重重缩放逻辑 | 与 composite_service 重复实现 |

更糟的是两份「按角色」实现**行为不一致**，而且都有同一处缺陷：
`alloc[defense_ids[0]] = ...` 只给**第一个**同角色成员写权重，其余成员在查表时
拿到 `0.0`（`CapitalAllocator._compute_allocation` 对缺失 key 显式置 0），
即**多成员同角色的组合里，排在后面的策略永远分不到钱**。

本模块把两套口径收敛为**两个具名常量** + 三个纯函数，所有消费方只引用这里：

- `LEGACY_TWO_MEMBER_ALLOCATION`：历史两成员口径（仅 `setup_composite` 一次性脚本
  与 `CapitalAllocator.REGIME_BASE_ALLOCATION` 的兜底常量用）。**不用于任何新流程。**
- `ROLE_WEIGHTS`：按角色（防守/进攻）的现行口径，回测与实盘组合共用。
- `build_default_allocation` / `default_allocator_params` / `scale_in_member`：
  默认权重装配与「加成员后重缩放」，两个 service 与 ops 脚本共用同一份实现。

> 口径取值本身（0.9/0.2/0.0）是 2026-08 的既有决策（熊市 7.1 走年线门空仓 → 防守 90%），
> 本模块**不改数值**，只把"同一个数只写一遍、同一条规则只实现一遍"落地。
"""

from __future__ import annotations

import logging
import math
from typing import Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

# =============================================================================
# 口径一：legacy 两成员（历史，不再用于新流程）
# =============================================================================

LEGACY_TWO_MEMBER_ALLOCATION: Dict[str, Dict[str, float]] = {
    "0": {"etf_bottom": 0.8, "stock_low_high": 0.2},  # BEAR:  防御为主
    "1": {"etf_bottom": 0.5, "stock_low_high": 0.5},  # RANGE: 均衡
    "2": {"etf_bottom": 0.2, "stock_low_high": 0.8},  # BULL:  进攻为主
}

# =============================================================================
# 口径二：按角色（现行，回测与实盘组合共用）
# =============================================================================

#: regime → (防守总权重, 进攻总权重)。0=BEAR / 1=RANGE / 2=BULL。
ROLE_WEIGHTS: Dict[int, Tuple[float, float]] = {
    0: (0.9, 0.1),
    1: (0.2, 0.8),
    2: (0.0, 1.0),
}

#: 判定"防守策略"的类名/名称关键词（两处 `_is_defense_strategy` 原本各写一份）。
DEFENSE_MARKERS: Tuple[str, ...] = ("Bottom", "bottom", "防守", "底部")

#: 组合 allocator_config 里的风险平价默认参数（两个 service 原本各写一份）。
DEFAULT_RP_PARAMS: Dict[str, object] = {
    "risk_parity_enabled": False,
    "rp_blend_strength": 0.3,
    "rp_rebalance_freq": "monthly",
}

_ROUND = 4


def looks_defensive(class_name: Optional[str], name: Optional[str]) -> bool:
    """按类名 / 策略名判定是否防守策略（关键词见 `DEFENSE_MARKERS`）。"""
    marker = "{} {}".format(class_name or "", name or "")
    return any(k in marker for k in DEFENSE_MARKERS)


def split_by_role(
    members: Iterable[Tuple[str, bool]],
) -> Tuple[List[str], List[str]]:
    """把 `(allocator_id, is_defense)` 列表拆成 (防守 ids, 进攻 ids)，保持输入顺序。"""
    defense: List[str] = []
    attack: List[str] = []
    for allocator_id, is_defense in members:
        (defense if is_defense else attack).append(allocator_id)
    return defense, attack


def build_default_allocation(
    defense_ids: Sequence[str],
    attack_ids: Sequence[str],
) -> Dict[int, Dict[str, float]]:
    """按角色生成 `REGIME_BASE_ALLOCATION`（键为 int regime）。

    **同角色多成员均分该角色总权重**（修复 T6-2 前"只给第一个成员"的缺陷），
    该角色为空时由另一角色吃满。

    数值按 4 位四舍五入，**每个 regime 内权重总和的误差 ≤ 2e-4**（不是"恰为 1.0"）：
    3 防 3 攻的 RANGE 名义和为 1.0002，下游 `CapitalAllocator._normalize_and_clamp`
    会再归一到 1.0，故功能无影响，但写进 DB 的 config 之和可能与 1 差万分之二。
    """
    allocation: Dict[int, Dict[str, float]] = {}
    for regime, (defense_w, attack_w) in ROLE_WEIGHTS.items():
        alloc: Dict[str, float] = {}
        if defense_ids:
            each = round(defense_w / len(defense_ids), _ROUND)
            for aid in defense_ids:
                alloc[aid] = each
        if attack_ids:
            each = round(attack_w / len(attack_ids), _ROUND)
            for aid in attack_ids:
                alloc[aid] = each
        allocation[regime] = alloc
    return allocation


def default_allocator_params(
    defense_ids: Sequence[str],
    attack_ids: Sequence[str],
) -> Dict[str, object]:
    """`create_group` / 组合回测 的默认 allocator_params（权重 + 风险平价默认值）。"""
    params: Dict[str, object] = {"REGIME_BASE_ALLOCATION": build_default_allocation(defense_ids, attack_ids)}
    params.update(DEFAULT_RP_PARAMS)
    return params


# =============================================================================
# 加成员：权重重缩放（原先在 composite_service 与 ops 脚本里各实现一份）
# =============================================================================


def _as_weight(value: object, label: str) -> float:
    """把单个权重转成 float（bool / 字符串 / 非有限 / 越界 → `ValueError`）。

    允许 `int`（含 `Decimal`）与 `float`；**拒绝 `str`**——`"0.5"` 曾被 `float()` 悄悄接受，
    与"非数值抛 ValueError"的口径不符（D5）。
    """
    if isinstance(value, (bool, str)):
        raise ValueError(f"{label} 必须是数值，收到 {value!r}")
    try:
        num = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label} 必须是数值，收到 {value!r}") from exc
    if not math.isfinite(num) or num < 0.0 or num > 1.0:
        raise ValueError(f"{label} 必须在 [0, 1] 内，收到 {value!r}")
    return num


def scale_in_member(
    base: Optional[Mapping[str, Mapping[str, object]]],
    allocator_id: str,
    weights: Tuple[object, object, object],
) -> Dict[str, Dict[str, float]]:
    """把新成员按 `weights=(w0,w1,w2)` 并入已有 `REGIME_BASE_ALLOCATION`。

    规则（与既有实现等价，但修掉 ops 脚本的 KeyError 与 float 转换缺陷）：
    - 逐 regime 处理；旧权重总和 > 0 且 `旧总和 + 新权重 > 1` 时，把旧成员**整体等比缩放**
      到 `1 - 新权重`；
    - 否则保持旧成员不动，仅追加新成员；
    - `regime` 键统一为字符串（DB JSON 的既有形状）；
    - 入参不合法（非数值 / 越界 / bool）→ `ValueError`，不静默。
    """
    if not allocator_id:
        raise ValueError("allocator_id 不能为空")
    if len(weights) != 3:
        raise ValueError(f"weights 必须是 3 元组 (w0, w1, w2)，收到长度 {len(weights)}")
    w0 = _as_weight(weights[0], "w0")
    w1 = _as_weight(weights[1], "w1")
    w2 = _as_weight(weights[2], "w2")
    new_weights = {"0": w0, "1": w1, "2": w2}

    result: Dict[str, Dict[str, float]] = {}
    for regime_key, old_map in (base or {}).items():
        result[str(regime_key)] = {
            str(k): float(v) for k, v in dict(old_map or {}).items()
        }

    for regime in ("0", "1", "2"):
        old_map = dict(result.get(regime) or {})
        old_total = sum(float(v) for v in old_map.values())
        new_w = new_weights[regime]
        if old_total > 0 and (old_total + new_w) > 1.0:
            scale = (1.0 - new_w) / old_total
            old_map = {k: round(float(v) * scale, _ROUND) for k, v in old_map.items()}
        old_map[allocator_id] = new_w
        result[regime] = old_map
    return result


def total_weight(allocation: Mapping[object, Mapping[str, object]], regime: int) -> float:
    """某 regime 下的权重总和（供测试与巡检用）。

    ⚠ 要求同一 regime 内 `allocator_id` 唯一：`build_default_allocation` 用 allocator_id 作键，
    重复 id（如 UI 传来的字面 `'defense'`）会被折叠成一个键，此时本函数只统计折叠后的值。
    """
    alloc = (allocation.get(regime) or allocation.get(str(regime)) or {})  # type: ignore[arg-type]
    return round(sum(float(v) for v in dict(alloc).values()), _ROUND)


# =============================================================================
# 风险平价覆盖层（8-5 / T6-4）：逆波动率
# =============================================================================
#
# 体系定位：本系统是「择时 + 集中 + 高赔率」（`docs/00-核心策略体系/00-总览架构/执行框架设计.md`
# 明确不学机构式风险平价分散），所以风险平价只做**微调覆盖层**：
# 以 Regime 固定权重为基准，按 `rp_blend_strength` 掺入逆波动率权重，默认强度 0.3、默认关闭。

#: 波动率最少样本数（交易日）。样本不足就**不猜**——4 个点算出来的年化波动率会
#: 把"没数据"伪装成"低波动"，在逆波动率里变成极端权重（决策 D4）。
RP_MIN_OBSERVATIONS: int = 20

#: 日收益 → 年化的交易日数，与 `strategy_daily_performance.annual_volatility` 口径一致。
TRADING_DAYS_PER_YEAR: int = 252


def annualized_volatility(
    returns: Iterable[object],
    *,
    min_observations: int = RP_MIN_OBSERVATIONS,
) -> Optional[float]:
    """日收益序列 → 年化波动率（`std(ddof=1) × √252`）。

    - 非数值 / NaN / inf 样本先剔除，**剔除后**再判样本数；
    - 样本数 < `min_observations` → `None`（视为无有效波动率）；
    - 结果非有限或 `<= 0` → `None`。
    """
    vals: List[float] = []
    for item in returns or ():
        try:
            num = float(item)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            continue
        if math.isfinite(num):
            vals.append(num)
    need = max(2, int(min_observations))
    if len(vals) < need:
        return None
    mean = sum(vals) / len(vals)
    var = sum((v - mean) ** 2 for v in vals) / (len(vals) - 1)
    vol = math.sqrt(var * TRADING_DAYS_PER_YEAR)
    if not math.isfinite(vol) or vol <= 0:
        return None
    return vol


def _as_positive_float(raw: object, default: float, what: str) -> float:
    """配置项的「正浮点」解析：非法 / 非有限 / ≤0 → 默认值 + WARNING（不抛）。"""
    try:
        value = float(raw)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        logger.warning(f"{what}={raw!r} 无法转为数值，按默认 {default} 处理")
        return default
    if not math.isfinite(value) or value <= 0:
        logger.warning(f"{what}={raw!r} 非正数或非有限值，按默认 {default} 处理")
        return default
    return value


def inverse_volatility_weights(
    vols: Mapping[str, object],
    *,
    vol_floor: float = 0.01,
    vol_cap: float = 2.0,
) -> Dict[str, float]:
    """逆波动率权重 `w_i ∝ 1/σ_i`（σ 先钳制到 `[vol_floor, vol_cap]`）。

    只收**有限且 > 0** 的波动率；一个合法值都没有 → 返回 `{}`（由调用方退回基准权重）。
    调用方必须自己决定"缺波动率的腿"怎么处理：本函数不替它猜。
    """
    floor = _as_positive_float(vol_floor, 0.01, "vol_floor")
    cap = _as_positive_float(vol_cap, 2.0, "vol_cap")
    cap = max(cap, floor)

    inv: Dict[str, float] = {}
    for sid, raw in dict(vols or {}).items():
        try:
            vol = float(raw)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            continue
        if not math.isfinite(vol) or vol <= 0:
            continue
        inv[str(sid)] = 1.0 / min(max(vol, floor), cap)

    total = sum(inv.values())
    if total <= 0:
        return {}
    return {sid: weight / total for sid, weight in inv.items()}


def blend_allocation(
    base: Mapping[str, object],
    overlay: Mapping[str, object],
    *,
    strength: float = 0.3,
) -> Dict[str, float]:
    """`(1-s)×base + s×overlay` 逐键混合；**不做归一化**（归一交给 `_normalize_and_clamp`）。

    键集合 = `base ∪ overlay`；`overlay` 里没有的键按 0 处理，所以"缺失的腿"只会保留
    基准权重的一部分（被 `strength` 稀释），不会被无中生有地分配。
    非法 `strength` → 用 0.0（退化为纯基准）并 WARNING。
    """
    try:
        ratio = float(strength)
    except (TypeError, ValueError):
        logger.warning(f"rp_blend_strength={strength!r} 无法转为数值，按 0.0 处理")
        ratio = 0.0
    if not math.isfinite(ratio):
        logger.warning(f"rp_blend_strength={strength!r} 非有限值，按 0.0 处理")
        ratio = 0.0
    if ratio < 0.0 or ratio > 1.0:
        logger.warning(f"rp_blend_strength={strength!r} 不在 [0, 1] 内，按边界值处理")
        ratio = min(1.0, max(0.0, ratio))

    keys: List[str] = [str(k) for k in (base or {})]
    for key in overlay or {}:
        if str(key) not in keys:
            keys.append(str(key))

    out: Dict[str, float] = {}
    for sid in keys:
        b_raw = (base or {}).get(sid, (base or {}).get(str(sid), 0.0))  # type: ignore[union-attr]
        o_raw = (overlay or {}).get(sid, (overlay or {}).get(str(sid), 0.0))  # type: ignore[union-attr]
        try:
            b_val = float(b_raw)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            b_val = 0.0
        try:
            o_val = float(o_raw)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            o_val = 0.0
        out[sid] = (1.0 - ratio) * b_val + ratio * o_val
    return out


# =============================================================================
# 8-8 权重钳制：带 [lower, upper] 约束的归一化（T6-5）
# =============================================================================

WEIGHT_LOWER_BOUND: float = 0.05
WEIGHT_UPPER_BOUND: float = 0.95

# 浮点累加的允许误差：「和 = 1」与「权重恰好压在下/上界」都按这个量级判定。
_WEIGHT_EPS: float = 1e-9


def _resolve_bound(raw: object, default: float, what: str) -> float:
    """解析上下界：非法 / 非有限 / ≤0 / >1 → 回落默认值 + WARNING。"""
    try:
        value = float(raw)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        logger.warning(f"{what}={raw!r} 无法转为数值，按默认 {default} 处理")
        return default
    if not math.isfinite(value) or value <= 0.0 or value > 1.0:
        logger.warning(f"{what}={raw!r} 不在 (0, 1] 内，按默认 {default} 处理")
        return default
    return value


def constrained_normalize(
    weights: Mapping[object, object],
    *,
    lower: float = WEIGHT_LOWER_BOUND,
    upper: float = WEIGHT_UPPER_BOUND,
) -> Dict[str, float]:
    """带 `[lower, upper]` 约束的归一化（8-8：修复「钳制后再归一化」击穿下限）。

    契约：
    - 输入里 ≤0 / 不可解析的腿输出恒为 `0.0`（表达"该腿今日让位"，不抬到下限）——
      例外：**全部腿都非正**时退化为等权均分（此时它们都拿正权重，见下条）；
    - 值为正的腿输出落在 `[lower, upper]`；`n × lower > 1` 时下限物理不可行 →
      返回均分 + 一条 WARNING（不再假装钳制成功）；
    - 全部非正 → 返回等权均分（与旧行为一致），且均分同样受 `upper` 约束；
    - 空字典 / 零腿 → 原样返回 `{}`（没有可分的对象；分配器层再按 `_strategy_ids` 兜底）；
    - 输出之和为 1（浮点误差 ≤ 1e-9），**唯一例外**是「上界已全部顶满、无法吸收」的
      现金缓冲情形（单腿 `{a: 1.0}` → `0.95`，和 = 0.95）。

    算法（n 为正值腿数）：
    1. `n × lower > 1` → 下限物理不可行，均分 + WARNING，直接返回；
    2. 先按正权重比例归一，再把每条腿钳进 `[lower, upper]`；
    3. 若总额偏离 1：多出部分按「各腿到下限的余量」比例扣回，缺的部分按「到上限的
       空间」比例补上，最多迭代 `4n + 8` 轮；
    4. 已无可调整腿时保留总额 + WARNING（差额作现金缓冲，例如只有一条腿时结果就是
       `0.95` 而非 1.0）。

    注意：不能「一次性把越界腿全部冻结」—— 三条腿同时越界时会把总额冻成 1.05。
    """
    low = _resolve_bound(lower, WEIGHT_LOWER_BOUND, "weight_lower")
    high = _resolve_bound(upper, WEIGHT_UPPER_BOUND, "weight_upper")
    if low > high:
        logger.warning(
            f"weight_lower={low} 大于 weight_upper={high}，按默认 "
            f"{WEIGHT_LOWER_BOUND}/{WEIGHT_UPPER_BOUND} 处理"
        )
        low, high = WEIGHT_LOWER_BOUND, WEIGHT_UPPER_BOUND

    # 评审 F5：直接迭代 `items()`，不能再"先 str(key) 再回查原 dict"——
    # int/bool/Decimal 键会让 `weights[key]` 必然 KeyError，正值腿被静默丢弃。
    keys: List[str] = []
    positive: Dict[str, float] = {}
    for raw_key, raw_value in (weights or {}).items():
        key = str(raw_key)
        if key not in keys:
            keys.append(key)
        try:
            value = float(raw_value)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            positive.pop(key, None)
            continue
        if math.isfinite(value) and value > 0.0:
            positive[key] = value
        else:
            positive.pop(key, None)

    if not keys:
        # 零腿：没有可分的对象（评审 N2：早前会退化成 1 条腿的均分并打误导性 WARNING）。
        return {}

    if not positive:
        # 全 0 / 全非法（但腿数 > 0）：均分（沿用旧行为，调用方依赖它避免除零）。
        # 评审 F4：均分也必须尊重上限 —— 否则单腿 `{a: 0.0}` 会拿到 100%（破 0.95）。
        n_all = len(keys) or 1
        share = 1.0 / n_all
        if share > high + _WEIGHT_EPS:
            logger.warning(
                f"权重全部非正：{n_all} 条腿退化为均分，但均分 {share:.4f} 超过上限 "
                f"{high:.4f}，按上限输出（差额作现金缓冲）"
            )
            share = high
        return {key: share for key in keys}

    n = len(positive)
    if n * low > 1.0 + _WEIGHT_EPS:
        logger.warning(
            f"权重下限不可行：{n} 条腿 × 下限 {low:.4f} = {n * low:.4f} > 1，"
            f"退化为均分（各 {1.0 / n:.4f}）"
        )
        out = {key: 0.0 for key in keys}
        for key in positive:
            out[key] = 1.0 / n
        return out

    # 上下界同时满足的「缺陷回填」迭代：
    # 1. 先按比例归一，再把每条腿钳进 [low, high]；
    # 2. 若总和偏离 1：多出的部分按「各腿到下限的余量」比例扣回，缺的部分按「到上限的
    #    空间」比例补上；重复直到总和 = 1 或没有可调整的腿。
    # 不能「一次性把越界腿全冻结」—— 三条腿同时越界时会把总额冻成 1.05（本轮实测踩过）。
    total = sum(positive.values())
    shares: Dict[str, float] = {
        key: min(high, max(low, value / total)) for key, value in positive.items()
    }
    for _ in range(4 * n + 8):
        deficit = 1.0 - sum(shares.values())
        if abs(deficit) <= _WEIGHT_EPS:
            break
        if deficit > 0.0:
            room = {k: high - v for k, v in shares.items() if high - v > _WEIGHT_EPS}
            room_sum = sum(room.values())
            if room_sum <= _WEIGHT_EPS:
                logger.warning(
                    f"权重上限不可再放开：{len(shares)} 条腿已全部到 {high:.4f}，"
                    f"总额保持 {sum(shares.values()):.4f}（差额作现金缓冲）"
                )
                break
            for key, space in room.items():
                shares[key] += deficit * space / room_sum
        else:
            slack = {k: v - low for k, v in shares.items() if v - low > _WEIGHT_EPS}
            slack_sum = sum(slack.values())
            if slack_sum <= _WEIGHT_EPS:
                logger.warning(
                    f"权重下限不可再压缩：{len(shares)} 条腿已全部到 {low:.4f}，"
                    f"总额保持 {sum(shares.values()):.4f}"
                )
                break
            for key, margin in slack.items():
                shares[key] -= (-deficit) * margin / slack_sum

    out: Dict[str, float] = {key: 0.0 for key in keys}
    for key, value in shares.items():
        out[key] = min(high, max(low, value))
    return out
