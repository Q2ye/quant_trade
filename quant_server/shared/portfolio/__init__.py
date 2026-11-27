"""组合层能力（shared 层）。

当前内容：
- `constraints`：组合层风控约束（总敞口 / 单标的集中度 / 回撤熔断，纯函数）。

依赖方向：本包只允许依赖标准库，**不得** import `modules.*`。
"""

from shared.portfolio.constraints import (  # noqa: F401
    DEFAULT_CONSTRAINT_PARAMS,
    LEVEL_DERISK,
    LEVEL_HALT,
    LEVEL_OK,
    ConstraintVerdict,
    OverlapPosition,
    aggregate_symbol_holdings,
    apply_scale,
    detect_overlaps,
    evaluate_portfolio,
    gross_exposure,
    portfolio_drawdown,
    resolve_params,
)

__all__ = [
    "DEFAULT_CONSTRAINT_PARAMS",
    "LEVEL_DERISK",
    "LEVEL_HALT",
    "LEVEL_OK",
    "ConstraintVerdict",
    "OverlapPosition",
    "aggregate_symbol_holdings",
    "apply_scale",
    "detect_overlaps",
    "evaluate_portfolio",
    "gross_exposure",
    "portfolio_drawdown",
    "resolve_params",
]
