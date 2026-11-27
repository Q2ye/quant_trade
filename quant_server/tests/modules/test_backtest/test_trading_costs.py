"""成本口径单一来源测试（T5-1 / 17 号 §1-4）。"""

from __future__ import annotations

import io
import re
from pathlib import Path

import pytest

from modules.backtest.engines.backtest_broker import BacktestBrokerConfig
from modules.backtest.engines.trading_costs import (
    ETF,
    STOCK,
    CostProfile,
    buy_cost,
    fill_price,
    round_trip_rate,
    sell_cost,
)

_QS = Path(__file__).resolve().parents[3]  # quant_server/
_REPO = _QS.parent
BROKER_SRC = _QS / "modules/backtest/engines/backtest_broker.py"
SCRIPTS = [
    "quant_server/scripts/backtest/backtest_high_vol_momentum.py",
    "quant_server/scripts/backtest/backtest_small_cap.py",
    "quant_server/scripts/backtest/backtest_cross_market_momentum.py",
    "quant_server/scripts/backtest/backtest_etf_bottom.py",
]


def test_broker_defaults_come_from_shared_profile():
    cfg = BacktestBrokerConfig()
    assert cfg.commission_rate == STOCK.commission_rate
    assert cfg.min_commission == STOCK.min_commission
    assert cfg.stamp_tax == STOCK.stamp_tax
    assert cfg.transfer_fee_rate == STOCK.transfer_fee_rate
    assert cfg.slippage == STOCK.slippage
    assert cfg.stamp_tax_etf == ETF.stamp_tax
    assert cfg.transfer_fee_rate_etf == ETF.transfer_fee_rate


def test_broker_source_has_no_cost_literals():
    raw = io.open(BROKER_SRC, encoding="utf-8").read()
    # 只检查配置类：BrokerOrder.stamp_tax 是成交结果字段，0.0 属合理缺省
    src = raw[raw.index("class BacktestBrokerConfig") :]
    # 默认值必须是引用（`= STOCK.x` / `= ETF.x`），不能写死数字
    for field in (
        "commission_rate",
        "min_commission",
        "stamp_tax",
        "transfer_fee_rate",
        "slippage",
        "stamp_tax_etf",
        "transfer_fee_rate_etf",
    ):
        pattern = rf"^\s+{field}:\s*float\s*=\s*([0-9.]+)\s"
        assert not re.search(pattern, src, re.MULTILINE), f"{field} 仍是字面量"


def test_buy_cost_is_commission_plus_transfer():
    amount = 100_000.0
    expected = amount * STOCK.commission_rate + amount * STOCK.transfer_fee_rate
    assert buy_cost(amount, STOCK) == pytest.approx(expected)


def test_sell_cost_includes_stamp_duty_only_for_stock():
    amount = 100_000.0
    stock_expected = (
        amount * STOCK.commission_rate + amount * STOCK.transfer_fee_rate + amount * STOCK.stamp_tax
    )
    etf_expected = amount * ETF.commission_rate + amount * ETF.transfer_fee_rate
    assert sell_cost(amount, STOCK) == pytest.approx(stock_expected)
    assert sell_cost(amount, ETF) == pytest.approx(etf_expected)
    assert sell_cost(amount, ETF) < sell_cost(amount, STOCK)


def test_min_commission_floor_applies():
    tiny = CostProfile(
        commission_rate=0.0001,
        min_commission=5.0,
        stamp_tax=0.001,
        transfer_fee_rate=0.0,
        slippage=0.001,
    )
    # 1000 元成交额 × 万1 = 0.1 元，低于最低佣金 5 元
    assert buy_cost(1_000.0, tiny) == pytest.approx(5.0)


def test_fill_price_applies_slippage_in_both_directions():
    assert fill_price(10.0, STOCK, "buy") == pytest.approx(10.0 * 1.001)
    assert fill_price(10.0, STOCK, "sell") == pytest.approx(10.0 * 0.999)
    with pytest.raises(ValueError):
        fill_price(10.0, STOCK, "hold")


def test_round_trip_rate_matches_components():
    assert round_trip_rate(STOCK) == pytest.approx(
        2 * STOCK.commission_rate + 2 * STOCK.transfer_fee_rate + STOCK.stamp_tax
    )
    # 股票往返 = 佣金0.02% ×2? 计：2×万1 + 2×十万分之二 + 印花千1 = 0.124%；ETF 仅佣金 → 0.02%
    assert round_trip_rate(STOCK) == pytest.approx(0.00124)
    assert round_trip_rate(ETF) == pytest.approx(0.0002)


def test_profile_is_immutable():
    with pytest.raises(Exception):
        STOCK.slippage = 0.5  # type: ignore[misc]


def test_fee_kwargs_subset_matches_broker_fields():
    kwargs = STOCK.as_fee_kwargs()
    cfg = BacktestBrokerConfig()
    for key, value in kwargs.items():
        assert getattr(cfg, key) == value


@pytest.mark.parametrize("script", SCRIPTS)
def test_backtest_scripts_have_no_local_cost_constants(script: str):
    path = Path(__file__).resolve().parents[3].parent / script
    src = io.open(path, encoding="utf-8").read()
    assert "trading_costs" in src, f"{script} 未引用共享成本口径"
    for banned in ("SLIPPAGE =", "COMMISSION_RATE =", "STAMP_DUTY_RATE =", "COST_PER_SIDE ="):
        assert banned not in src, f"{script} 仍有本地成本常量 {banned}"


def test_broker_fees_matches_shared_profile_for_stock():
    """服务端费用公式与共享档**差额为 0**（01 目标 #4 的对拍）。"""
    from modules.backtest.engines.trading_costs import STOCK, broker_fees

    amount = 123_456.78
    commission, stamp, transfer = broker_fees(
        amount,
        commission_rate=STOCK.commission_rate,
        min_commission=STOCK.min_commission,
        stamp_tax_rate=STOCK.stamp_tax,
        transfer_fee_rate=STOCK.transfer_fee_rate,
        is_sell=True,
    )
    assert commission + stamp + transfer == pytest.approx(sell_cost(amount, STOCK))

    commission_b, stamp_b, transfer_b = broker_fees(
        amount,
        commission_rate=STOCK.commission_rate,
        min_commission=STOCK.min_commission,
        stamp_tax_rate=STOCK.stamp_tax,
        transfer_fee_rate=STOCK.transfer_fee_rate,
        is_sell=False,
    )
    assert stamp_b == 0.0
    assert commission_b + stamp_b + transfer_b == pytest.approx(buy_cost(amount, STOCK))


def test_broker_fees_matches_shared_profile_for_etf():
    from modules.backtest.engines.trading_costs import ETF, broker_fees

    amount = 50_000.0
    commission, stamp, transfer = broker_fees(
        amount,
        commission_rate=ETF.commission_rate,
        min_commission=ETF.min_commission,
        stamp_tax_rate=ETF.stamp_tax,
        transfer_fee_rate=ETF.transfer_fee_rate,
        is_sell=True,
    )
    assert (stamp, transfer) == (0.0, 0.0)
    assert commission + stamp + transfer == pytest.approx(sell_cost(amount, ETF))


def test_broker_source_uses_shared_fee_function():
    """服务端撮合不得再内联费用公式（否则又会出现第二份副本）。"""
    broker_src = BROKER_SRC.read_text(encoding="utf-8")
    assert "broker_fees(" in broker_src
    assert "fill_amount * self.config.commission_rate" not in broker_src


def test_broker_passes_sell_side_to_fee_function():
    """`broker_fees` 的 `is_sell` 必须由订单方向决定（否则卖出会被免印花税）。"""
    broker_src = BROKER_SRC.read_text(encoding="utf-8")
    assert 'is_sell=order.direction == "SHORT"' in broker_src


@pytest.mark.parametrize(
    "script",
    SCRIPTS,
    ids=lambda p: Path(p).name,
)
def test_scripts_apply_slippage_on_both_sides(script):
    """买入与卖出两个分支都必须过 `fill_price`，且方向正确（杀"删掉滑点照样绿"）。"""
    import ast

    path = _REPO / script
    tree = ast.parse(path.read_text(encoding="utf-8"))
    sides = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = getattr(func, "id", None) or getattr(func, "attr", None)
        if name != "fill_price":
            continue
        for arg in node.args:
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                sides.add(arg.value.strip().lower())
    assert "buy" in sides, f"{script} 买入分支未过 fill_price"
    assert "sell" in sides, f"{script} 卖出分支未过 fill_price"

    src = path.read_text(encoding="utf-8")
    assert "buy_cost(" in src and "sell_cost(" in src, f"{script} 未计费用"


def test_rolling_start_analysis_uses_shared_profile():
    """第 5 份成本副本（滚动起始日工具）也已收口。"""
    rel = _QS / "scripts/backtest/rolling_start_analysis.py"
    src = rel.read_text(encoding="utf-8")
    assert "from modules.backtest.engines.trading_costs import" in src
    assert "fill_price(" in src
    assert "COST = 0.0001" not in src
