"""组合层风控约束（纯计算；无 DB / 文件 / 网络 IO）。

用途（17 号文档 §8-6）：组合层**总敞口上限 / 单标的集中度 / 回撤熔断**。
回测（`BacktestEngine.run_composite`）与实盘（`CompositeService._rebalance_one_group`）
共用本模块的同一份判定，避免两套口径（T6-2 的教训：同一规则写两遍必分叉）。

依赖方向：属 `shared/` 层，只允许 import 标准库；**不得** import `modules.*`
（`shared → modules` 是反向依赖）。

日志：本模块只在**配置回落**（参数非法/市值不可解析/权重不可解析）时打 WARNING，
不做任何其他 IO。回测与实盘都会看到这些 WARNING（决策日志要求可追溯）。

设计要点：
- 判定只读入参、不改入参；缩放由调用方用 `apply_scale()` 落地。
- 缩放后**不再归一化**：权重和 < 1 留下的差额就是现金缓冲，再归一化会抵消降风险效果。
- 阈值来自组合的 `allocator_config["constraints"]`（JSONB 既有列，不加 DDL），
  缺项与非法值回落到 `DEFAULT_CONSTRAINT_PARAMS` 并打 WARNING。

三级动作（`ConstraintVerdict.level`）：
- `ok`：无约束触发，权重原样使用。
- `derisk`：总敞口或单标的集中度超限 → 权重**等比缩放**到阈值内（下限 `derisk_floor`）。
- `halt`：组合回撤 ≥ `max_drawdown`（或缩放比已低于 `derisk_floor`）→ 权重缩放到
  `halt_scale`，并置 `block_new_buys=True`（回测跳过 `long` 新开仓；实盘以降资金等价实现）。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# 级别常量
# ---------------------------------------------------------------------------

LEVEL_OK = "ok"
LEVEL_DERISK = "derisk"
LEVEL_HALT = "halt"

#: 工程默认阈值（**未**经回测寻优；首次上线须观察触发频次后再校准）。
DEFAULT_CONSTRAINT_PARAMS: Dict[str, Any] = {
    "enabled": True,
    #: 组合总敞口上限 = Σ持仓市值 / 组合权益
    "max_gross_exposure": 0.95,
    #: 单标的合计市值 / 组合权益 上限（跨策略累加）
    "max_symbol_weight": 0.30,
    #: 组合级回撤熔断线（净值峰值 → 最新）
    "max_drawdown": 0.12,
    #: derisk 缩放的下限；算出的缩放比低于它就直接转 halt
    "derisk_floor": 0.30,
    #: halt 时的权重缩放比
    "halt_scale": 0.50,
}

#: 需要落在 (0, 1] 的参数（`enabled` 是开关，单独处理）
_RATIO_KEYS: Tuple[str, ...] = (
    "max_gross_exposure",
    "max_symbol_weight",
    "max_drawdown",
    "derisk_floor",
    "halt_scale",
)


# ---------------------------------------------------------------------------
# 结果结构
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class OverlapPosition:
    """一条「被多腿同时持有」的标的。"""

    ts_code: str
    strategies: Tuple[str, ...]
    #: 该标的合计市值 / 组合权益
    weight: float

    def to_dict(self) -> Dict[str, Any]:
        return {
            "ts_code": self.ts_code,
            "strategies": list(self.strategies),
            "weight": round(self.weight, 6),
        }


@dataclass(frozen=True)
class ConstraintVerdict:
    """组合层约束判定结果。"""

    level: str
    #: 权重缩放比（1.0 = 不缩放）
    scale: float
    #: 触发原因（人读；进决策日志）
    reasons: Tuple[str, ...]
    gross_exposure: float
    #: 当前回撤（峰 → 最新），非最大回撤
    drawdown: float
    overlaps: Tuple[OverlapPosition, ...]
    block_new_buys: bool

    @property
    def breached(self) -> bool:
        return self.level != LEVEL_OK

    def to_dict(self) -> Dict[str, Any]:
        return {
            "level": self.level,
            "scale": round(self.scale, 6),
            "reasons": list(self.reasons),
            "gross_exposure": round(self.gross_exposure, 6),
            "drawdown": round(self.drawdown, 6),
            "block_new_buys": self.block_new_buys,
            "overlaps": [o.to_dict() for o in self.overlaps],
        }


# ---------------------------------------------------------------------------
# 参数解析
# ---------------------------------------------------------------------------


def _to_float(raw: Any, what: str = "") -> Any:
    """把入参转成 float；不可解析返回 None（调用方决定跳过还是 0）。

    统一口径：`positions.market_value` 是 NUMERIC，psycopg 返回 `Decimal`；
    早期 `gross_exposure` 只认 int/float，把 Decimal 静默当成 0 → 总敞口上限失效
    （REQ-20261127-t63 评审 F6）。此处集中转换，两处调用不再各写一套判断。
    """
    if isinstance(raw, bool):  # bool 是 int 子类，但不该当市值/权重
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        if what:
            logger.warning(f"组合约束：{what} {raw!r} 不可解析，跳过")
        return None
    if value != value or value in (float("inf"), float("-inf")):  # NaN / inf
        if what:
            logger.warning(f"组合约束：{what} {raw!r} 非有限值，跳过")
        return None
    return value


def _as_ratio(key: str, raw: Any, default: float) -> float:
    """把配置值转成 (0, 1] 的比率；非法则回落默认值并 WARNING。"""
    if isinstance(raw, bool):
        logger.warning(f"组合约束参数 {key}={raw!r} 是布尔值，回落默认值 {default}")
        return default
    try:
        value = float(raw)
    except (TypeError, ValueError):
        logger.warning(
            f"组合约束参数 {key}={raw!r} 不是数值，回落默认值 {default}"
        )
        return default
    if not (0.0 < value <= 1.0):
        logger.warning(
            f"组合约束参数 {key}={value} 越界（须在 (0, 1]），回落默认值 {default}"
        )
        return default
    return value


def resolve_params(overrides: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
    """合并并校验约束参数。

    Args:
        overrides: 组合 `allocator_config["constraints"]`（可为 None）。

    Returns:
        完整参数字典（含 `enabled`）；非法值回落默认并打 WARNING，不抛异常。
    """
    params: Dict[str, Any] = dict(DEFAULT_CONSTRAINT_PARAMS)
    if not overrides:
        return params

    if "enabled" in overrides:
        raw = overrides["enabled"]
        # bool 优先；字符串 "false"/"0" 视为关闭（避免配置写成字符串时静默开启）
        if isinstance(raw, bool):
            params["enabled"] = raw
        elif isinstance(raw, int) and raw in (0, 1):
            # JSONB 里手写 "enabled": 0 —— 不能静默当成开启（评审 F12）
            params["enabled"] = bool(raw)
        elif isinstance(raw, str):
            params["enabled"] = raw.strip().lower() not in ("0", "false", "no", "off")
        else:
            logger.warning(f"组合约束参数 enabled={raw!r} 不是布尔，回落默认值 True")
            params["enabled"] = True

    for key in _RATIO_KEYS:
        if key in overrides:
            params[key] = _as_ratio(key, overrides[key], DEFAULT_CONSTRAINT_PARAMS[key])

    return params


# ---------------------------------------------------------------------------
# 度量
# ---------------------------------------------------------------------------


def aggregate_symbol_holdings(
    holdings_by_strategy: Mapping[str, Mapping[str, float]],
) -> Dict[str, Tuple[Tuple[str, ...], float]]:
    """按 `ts_code` 聚合各策略持仓市值。

    Args:
        holdings_by_strategy: `{strategy_id: {ts_code: market_value}}`。

    Returns:
        `{ts_code: (持有它的策略元组, 合计市值)}`；市值 <= 0 的明细被忽略。
        策略元组按 `strategy_id` 排序，保证输出稳定。
    """
    acc: Dict[str, Dict[str, float]] = {}
    for sid, positions in holdings_by_strategy.items():
        for ts_code, market_value in positions.items():
            mv = _to_float(market_value, f"策略 {sid} 的 {ts_code} 市值")
            if mv is None or mv <= 0:
                continue
            acc.setdefault(ts_code, {})[sid] = acc.setdefault(ts_code, {}).get(sid, 0.0) + mv

    return {
        ts_code: (tuple(sorted(per_leg)), sum(per_leg.values()))
        for ts_code, per_leg in acc.items()
    }


def detect_overlaps(
    holdings_by_strategy: Mapping[str, Mapping[str, float]],
    equity: float,
) -> List[OverlapPosition]:
    """检测**被两条及以上腿同时持有**的标的（不做阈值过滤，纯识别）。"""
    if equity <= 0:
        return []
    rows: List[OverlapPosition] = []
    for ts_code, (strategies, total_mv) in aggregate_symbol_holdings(
        holdings_by_strategy
    ).items():
        if len(strategies) < 2:
            continue
        rows.append(
            OverlapPosition(
                ts_code=ts_code,
                strategies=strategies,
                weight=total_mv / equity,
            )
        )
    rows.sort(key=lambda o: (-o.weight, o.ts_code))
    return rows


def gross_exposure(
    holdings_by_strategy: Mapping[str, Mapping[str, float]],
    equity: float,
) -> float:
    """组合总敞口 = Σ持仓市值 / 组合权益；权益未知（<=0）时返回 0.0。"""
    if equity <= 0:
        return 0.0
    total = 0.0
    for positions in holdings_by_strategy.values():
        for raw in positions.values():
            mv = _to_float(raw)
            if mv is not None and mv > 0:
                total += mv
    return total / equity


def portfolio_drawdown(nav_series: Sequence[float]) -> Tuple[float, float]:
    """返回 `(当前回撤, 最大回撤)`，均为正数占比（0.12 = 12%）。

    当前回撤 = (序列峰值 - 最新值) / 序列峰值；最大回撤 = 遍历中的最深值。
    非数值 / 非正数元素被跳过（净值 <= 0 无意义）。
    """
    peak = 0.0
    current = 0.0
    max_dd = 0.0
    last_valid = 0.0
    for raw in nav_series:
        try:
            nav = float(raw)
        except (TypeError, ValueError):
            continue
        if nav <= 0:
            continue
        last_valid = nav
        if nav > peak:
            peak = nav
        if peak > 0:
            dd = (peak - nav) / peak
            if dd > max_dd:
                max_dd = dd
    if peak > 0 and last_valid > 0:
        current = max(0.0, (peak - last_valid) / peak)
    return current, max_dd


# ---------------------------------------------------------------------------
# 判定
# ---------------------------------------------------------------------------


def evaluate_portfolio(
    equity: float,
    holdings_by_strategy: Mapping[str, Mapping[str, float]],
    nav_series: Sequence[float] = (),
    params: Optional[Mapping[str, Any]] = None,
) -> ConstraintVerdict:
    """组合层约束判定（唯一入口，回测与实盘共用）。

    Args:
        equity: 组合权益（实盘 = 共享账户总资产；回测 = broker 总权益）。
        holdings_by_strategy: `{strategy_id: {ts_code: market_value}}`。
            回测侧持仓由单一 broker 按 `ts_code` 聚合、无法区分腿时，
            调用方可传入 `{"_portfolio": {ts_code: market_value}}`（此时只剩集中度判定）。
        nav_series: 净值序列（升序）；实盘取 `composite_account_snapshots.total_nav`，
            回测取当日为止的权益曲线。空序列 → 不做回撤判定。
        params: 约束参数（见 `resolve_params`）；None → 全默认。

    Returns:
        `ConstraintVerdict`。`equity <= 0` 时无法度量敞口/占比，返回 `ok` 并在
        `reasons` 标记原因（不误判为超限）。
    """
    resolved = resolve_params(params)
    if not resolved["enabled"]:
        return ConstraintVerdict(
            level=LEVEL_OK, scale=1.0, reasons=(), gross_exposure=0.0,
            drawdown=0.0, overlaps=(), block_new_buys=False,
        )

    equity = _to_float(equity) or 0.0  # None / 非法值 → 视为未知权益（评审 F12）
    overlaps = tuple(detect_overlaps(holdings_by_strategy, equity))
    if equity <= 0:
        return ConstraintVerdict(
            level=LEVEL_OK, scale=1.0, reasons=("组合权益未知（<=0），跳过组合层约束",),
            gross_exposure=0.0, drawdown=0.0, overlaps=overlaps,
            block_new_buys=False,
        )

    gross = gross_exposure(holdings_by_strategy, equity)
    current_dd, max_dd = portfolio_drawdown(nav_series)
    reasons: List[str] = []

    max_gross = float(resolved["max_gross_exposure"])
    max_symbol = float(resolved["max_symbol_weight"])
    max_dd_cap = float(resolved["max_drawdown"])
    derisk_floor = float(resolved["derisk_floor"])
    halt_scale = float(resolved["halt_scale"])

    # 1) 回撤熔断优先级最高（与「止损优先于信号」的既有原则一致）
    if current_dd >= max_dd_cap:
        reasons.append(
            f"组合回撤 {current_dd:.2%} ≥ 熔断线 {max_dd_cap:.2%}"
            f"（区间最大回撤 {max_dd:.2%}），权重缩放到 {halt_scale:.2f} 并阻断新开仓"
        )
        return ConstraintVerdict(
            level=LEVEL_HALT, scale=halt_scale, reasons=tuple(reasons),
            gross_exposure=gross, drawdown=current_dd, overlaps=overlaps,
            block_new_buys=True,
        )

    # 2) 总敞口 + 单标的集中度 → derisk
    scale = 1.0
    if gross > max_gross:
        scale = min(scale, max_gross / gross)
        reasons.append(f"组合总敞口 {gross:.2%} > 上限 {max_gross:.2%}")

    for ts_code, (strategies, total_mv) in aggregate_symbol_holdings(
        holdings_by_strategy
    ).items():
        weight = total_mv / equity
        if weight > max_symbol:
            scale = min(scale, max_symbol / weight)
            legs = "/".join(strategies)
            tag = "重叠标的" if len(strategies) > 1 else "单标的"
            reasons.append(
                f"{tag} {ts_code} 占比 {weight:.2%} > 上限 {max_symbol:.2%}（腿：{legs}）"
            )

    if not reasons:
        return ConstraintVerdict(
            level=LEVEL_OK, scale=1.0, reasons=(), gross_exposure=gross,
            drawdown=current_dd, overlaps=overlaps, block_new_buys=False,
        )

    if scale < derisk_floor:
        reasons.append(
            f"所需缩放比 {scale:.2f} < 下限 {derisk_floor:.2f} → 转 halt"
            f"（缩放 {halt_scale:.2f} 并阻断新开仓）"
        )
        return ConstraintVerdict(
            level=LEVEL_HALT, scale=halt_scale, reasons=tuple(reasons),
            gross_exposure=gross, drawdown=current_dd, overlaps=overlaps,
            block_new_buys=True,
        )

    reasons.append(f"权重等比缩放至 {scale:.2f}")
    return ConstraintVerdict(
        level=LEVEL_DERISK, scale=scale, reasons=tuple(reasons),
        gross_exposure=gross, drawdown=current_dd, overlaps=overlaps,
        block_new_buys=False,
    )


def apply_scale(allocation: Mapping[str, float], scale: float) -> Dict[str, float]:
    """按 `scale` 等比缩放权重。

    **不做归一化**：缩放后权重和 < 1 的差额即现金缓冲（再归一化会抵消降风险效果）。
    非数值权重按 0 处理并 WARNING。
    """
    if allocation is None:
        return {}
    factor_raw = _to_float(scale, "缩放比")
    if factor_raw is None:
        # NaN/inf 不能当 0 用（会把仓位全清零）；保守起见不缩放
        return dict(allocation)
    if factor_raw >= 1.0:
        return dict(allocation)
    factor = max(0.0, factor_raw)
    scaled: Dict[str, float] = {}
    for sid, raw in allocation.items():
        weight = _to_float(raw, f"权重 {sid}")
        scaled[sid] = max(0.0, weight or 0.0) * factor
    return scaled
