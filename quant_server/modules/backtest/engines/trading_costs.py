"""回测成本口径单点定义（T5-1 / 17 号 §1-4）。

背景：脚本回测与服务端回测此前各有一套成本常量——脚本 `SLIPPAGE=0.0002`、
`backtest_etf_bottom.py` 更是零滑点，而服务端 `BacktestBrokerConfig.slippage=0.001`。
同一策略同一区间跑两条路径，收益因**成本口径不同**而不可比。

本模块把口径收敛成"一份定义 + 两个命名档"：服务端 `BacktestBrokerConfig` 的默认值
引用 `STOCK`/`ETF`（值逐一不变），4 个回测脚本改为引用同一档，从而消除 4 套副本。

纯数据 + 纯函数：本文件自身只用标准库（dataclasses/typing），无 I/O、无 DB。
注意：它位于 `modules/backtest/engines/` 包内，`import` 会触发该包的
`__init__`（进而加载引擎栈与 sqlalchemy/pandas），所以脚本侧能 import 不代表
“零依赖”；之所以不放 `services/` 是为了避免
`services/__init__` → backtest_service → backtest_broker 的循环导入。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final


@dataclass(frozen=True)
class CostProfile:
    """一条成本口径。字段与 `BacktestBrokerConfig` 一一对应。"""

    commission_rate: float
    min_commission: float
    stamp_tax: float
    transfer_fee_rate: float
    slippage: float

    def as_fee_kwargs(self) -> dict:
        """给 `BacktestBrokerConfig(**...)` 用的费用字段子集。"""
        return {
            "commission_rate": self.commission_rate,
            "min_commission": self.min_commission,
            "stamp_tax": self.stamp_tax,
            "transfer_fee_rate": self.transfer_fee_rate,
            "slippage": self.slippage,
        }


# 股票档：佣金万1（免五）、印花税千1（仅卖）、过户费十万分之二（双向）、滑点千1
STOCK: Final[CostProfile] = CostProfile(
    commission_rate=0.0001,
    min_commission=0.0,
    stamp_tax=0.001,
    transfer_fee_rate=0.00002,
    slippage=0.001,
)

# `BrokerOrder.stamp_tax`（成交结果字段）的缺省值：撮合成功后由 `_execute_fill`
# 按 `BacktestBrokerConfig.stamp_tax` 重新赋值，故此处的 0.0 只是未成交订单的占位值，
# **不代表服务端不征印花税**（`BacktestBrokerConfig.stamp_tax` 默认 0.001，仅卖出征收）。
BROKER_ORDER_DEFAULT_STAMP_TAX: Final[float] = 0.0

# 场内基金档：佣金同上，印花税与过户费免征，滑点同档（ETF 流动性好但也不为零）
ETF: Final[CostProfile] = CostProfile(
    commission_rate=0.0001,
    min_commission=0.0,
    stamp_tax=0.0,
    transfer_fee_rate=0.0,
    slippage=0.001,
)


def _commission(amount: float, profile: CostProfile) -> float:
    return max(abs(amount) * profile.commission_rate, profile.min_commission)


def buy_cost(amount: float, profile: CostProfile = STOCK) -> float:
    """买入费用（元）：佣金（含最低）+ 过户费。滑点不在此函数内（见 `fill_price`）。"""
    return _commission(amount, profile) + abs(amount) * profile.transfer_fee_rate


def sell_cost(amount: float, profile: CostProfile = STOCK) -> float:
    """卖出费用（元）：佣金（含最低）+ 过户费 + 印花税。"""
    stamp = abs(amount) * profile.stamp_tax
    return (
        _commission(amount, profile)
        + abs(amount) * profile.transfer_fee_rate
        + stamp
    )


def fill_price(price: float, profile: CostProfile, side: str) -> float:
    """按滑点调整成交价：买入向上滑（更贵），卖出向下滑（更便宜）。"""
    normalized = side.strip().lower()
    if normalized in ("buy", "b"):
        return price * (1.0 + profile.slippage)
    if normalized in ("sell", "s"):
        return price * (1.0 - profile.slippage)
    raise ValueError(f"未知方向: {side!r}（只接受 buy/sell）")


def round_trip_rate(profile: CostProfile = STOCK) -> float:
    """一买一卖的费率合计（不含最低佣金与滑点），用于快速估算"几个点的成本"。"""
    return (
        2.0 * profile.commission_rate
        + 2.0 * profile.transfer_fee_rate
        + profile.stamp_tax
    )

def broker_fees(
    amount: float,
    *,
    commission_rate: float,
    min_commission: float,
    stamp_tax_rate: float,
    transfer_fee_rate: float,
    is_sell: bool,
) -> tuple:
    """服务端撮合用的费用公式单点（返回 `(佣金, 印花税, 过户费)`，单位元）。

    与 `buy_cost`/`sell_cost` 是同一套算式，区别只在于费率来源：本函数吃
    `BacktestBrokerConfig` 的字段（可能被实例覆盖），后两者吃命名档（`STOCK`/`ETF`）。
    `tests/modules/test_backtest/test_trading_costs.py` 用"档位费率喂给本函数"
    的方式对拍，保证两条路径差额为 0。
    """
    base = abs(amount)
    commission = max(base * commission_rate, min_commission)
    stamp_tax = base * stamp_tax_rate if is_sell else 0.0
    transfer_fee = base * transfer_fee_rate
    return commission, stamp_tax, transfer_fee
