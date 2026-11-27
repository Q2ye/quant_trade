# -*- coding: utf-8 -*-
"""
组合层事件（8-9 / T6-5）
=======================

组合调仓、持仓变化等组合维度的事件。

设计约束（重要）：
- 本模块的事件**只做广播**，不承载控制流。策略资金写入仍由 `CompositeService`
  在调仓的同一事务内同步完成 —— 事件丢了最多丢一条审计记录，不会让「下单预算」
  与「策略权重」脱节。彻底事件化（订阅者写资金）见 T6-5.1。
- 载荷必须可序列化：所有数值转 `float`、键转 `str`，不放 ORM 对象/`Decimal`。
- 载荷**原样广播，不校验权重范围**（`_safe_float` 只滤 NaN/inf）。权重在
  `constrained_normalize` **缩放前**满足 `[0.05, 0.95]`，但 `apply_scale`（组合层
  约束）之后可能整体低于下限（例如 halt 日 × 0.5 → 两腿 0.025/0.45）——
  订阅方若拿它直接下单，需自行再校验。
"""
from datetime import datetime
from typing import Any, Dict, Optional

from core.events.base import BaseEvent, EventPriority
from modules.strategy.events.types import StrategyEventType


class PortfolioRebalanceEvent(BaseEvent):
    """组合调仓事件 —— 每次 `CompositeService` 完成一次组合调仓后广播一次。

    `data` 字段：
    - `composite_group_id`：组合组 id
    - `trade_date`：调仓判定日（`YYYY-MM-DD`）
    - `regime`：当日 market regime（0/1/2）
    - `allocation`：调仓后各腿权重（`{allocator_id: weight}`）
    - `account_total`：组合账户总权益（资金基准）
    - `capital_changes`：各腿资金变更（`{allocator_id: {"from": x, "to": y}}`）
    - `constraints`：组合层约束裁定（`ConstraintVerdict.to_dict()`；未启用时为空字典）
    - `source`：事件发布方标识（与 `BaseEvent.source` 同值，默认 `composite_service`）
    - `rebalance_time`：事件生成时刻（ISO8601）
    """

    event_type: str = StrategyEventType.PORTFOLIO_REBALANCED.value

    def __init__(
        self,
        composite_group_id: str,
        trade_date: str,
        regime: int,
        allocation: Optional[Dict[str, Any]] = None,
        account_total: float = 0.0,
        capital_changes: Optional[Dict[str, Dict[str, Any]]] = None,
        constraints: Optional[Dict[str, Any]] = None,
        source: str = "composite_service",
        **kwargs
    ):
        super().__init__(
            source=source,
            module="strategy",
            event_type=StrategyEventType.PORTFOLIO_REBALANCED.value,
            priority=EventPriority.NORMAL,
            **kwargs
        )

        self.data = {
            "composite_group_id": composite_group_id,
            "trade_date": trade_date,
            "regime": _safe_int(regime),
            "allocation": _safe_floats(allocation),
            "account_total": _safe_float(account_total),
            "capital_changes": _safe_changes(capital_changes),
            "constraints": dict(constraints or {}),
            "source": str(source or "composite_service"),
            "rebalance_time": datetime.now().isoformat(),
        }


def _safe_float(raw: Any) -> float:
    """事件载荷不接受不可序列化 / 非有限值：解析失败按 0.0（事件不该因脏值抛错）。"""
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return 0.0
    if value != value or value in (float("inf"), float("-inf")):  # NaN / inf
        return 0.0
    return value


def _safe_int(raw: Any) -> int:
    try:
        return int(raw)
    except (TypeError, ValueError):
        return 0


def _safe_floats(raw: Optional[Dict[str, Any]]) -> Dict[str, float]:
    return {str(k): _safe_float(v) for k, v in (raw or {}).items()}


def _safe_changes(
    raw: Optional[Dict[str, Dict[str, Any]]],
) -> Dict[str, Dict[str, float]]:
    out: Dict[str, Dict[str, float]] = {}
    for key, change in (raw or {}).items():
        if not isinstance(change, dict):
            continue
        out[str(key)] = {str(k): _safe_float(v) for k, v in change.items()}
    return out
