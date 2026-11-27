# -*- coding: utf-8 -*-
"""T6-3（17 号 §8-6）组合层约束 —— 纯函数单测（不连库、不跑回测）。

覆盖：总敞口 / 单标的集中度 / 重叠标检测 / 回撤熔断 / 参数回落 / 缩放语义。
"""

import logging

import pytest

from shared.portfolio import constraints as pc


# ── 夹具 ────────────────────────────────────────────────────────


def _two_legs_same_symbol(each: float = 40_000.0, equity: float = 100_000.0):
    """两条腿买同一只票（各 `each` 元），权益 `equity`。"""
    return (
        equity,
        {
            "s1": {"600000.SH": each},
            "s2": {"600000.SH": each},
        },
    )


# ── AC-1：重叠标的识别 + 约束 ────────────────────────────────────


def test_overlap_symbol_detected_and_scaled():
    equity, holdings = _two_legs_same_symbol(each=20_000.0)  # 合计 40% > 30%
    verdict = pc.evaluate_portfolio(equity, holdings)

    assert verdict.level == pc.LEVEL_DERISK
    assert [o.ts_code for o in verdict.overlaps] == ["600000.SH"]
    assert verdict.overlaps[0].strategies == ("s1", "s2")
    assert verdict.overlaps[0].weight == pytest.approx(0.40)

    # 约束：缩放后该标的合计占比必须 ≤ max_symbol_weight
    scaled = pc.apply_scale({"a1": 0.5, "a2": 0.5}, verdict.scale)
    assert sum(scaled.values()) == pytest.approx(0.75)  # 权重和＝缩放比（不归一化）
    assert verdict.scale == pytest.approx(0.30 / 0.40)
    assert 0.40 * verdict.scale <= pc.DEFAULT_CONSTRAINT_PARAMS["max_symbol_weight"] + 1e-12


def test_single_leg_concentration_recognised_without_overlap():
    """单腿重仓也算集中度，但**不算重叠**（重叠 = ≥2 条腿）。"""
    verdict = pc.evaluate_portfolio(100_000.0, {"s1": {"600000.SH": 50_000.0}})
    assert verdict.level == pc.LEVEL_DERISK
    assert verdict.overlaps == ()
    assert any("单标的 600000.SH" in r for r in verdict.reasons)


def test_overlap_weight_is_sum_of_legs():
    holdings = {
        "s1": {"600000.SH": 1000.0, "000001.SZ": 500.0},
        "s2": {"600000.SH": 2000.0},
        "s3": {"600000.SH": 500.0},
    }
    overlaps = pc.detect_overlaps(holdings, equity=100_000.0)
    assert len(overlaps) == 1
    assert overlaps[0].ts_code == "600000.SH"
    assert overlaps[0].strategies == ("s1", "s2", "s3")
    assert overlaps[0].weight == pytest.approx(0.035)


# ── AC-2：回撤熔断 ──────────────────────────────────────────────


def test_drawdown_breach_halts():
    navs = [100_000.0, 105_000.0, 120_000.0, 100_000.0]  # 峰值 120k → 回撤 16.7%
    verdict = pc.evaluate_portfolio(
        equity=100_000.0,
        holdings_by_strategy={},
        nav_series=navs,
    )
    assert verdict.level == pc.LEVEL_HALT
    assert verdict.block_new_buys is True
    assert verdict.scale == pytest.approx(pc.DEFAULT_CONSTRAINT_PARAMS["halt_scale"])
    assert verdict.drawdown == pytest.approx((120_000.0 - 100_000.0) / 120_000.0)
    assert any("熔断线" in r for r in verdict.reasons)


def test_drawdown_uses_peak_not_first_value():
    """回撤以**运行峰值**为基准（先涨后跌），不是首值。"""
    current, max_dd = pc.portfolio_drawdown([100.0, 150.0, 135.0])
    assert current == pytest.approx(0.10)
    assert max_dd == pytest.approx(0.10)


def test_drawdown_ignores_invalid_navs():
    current, max_dd = pc.portfolio_drawdown([100.0, None, "x", -5.0, 90.0])
    assert current == pytest.approx(0.10)
    assert max_dd == pytest.approx(0.10)


def test_no_nav_series_skips_drawdown():
    verdict = pc.evaluate_portfolio(100_000.0, {}, nav_series=[])
    assert verdict.level == pc.LEVEL_OK
    assert verdict.drawdown == 0.0


# ── AC-3：总敞口 ────────────────────────────────────────────────


def test_gross_exposure_derisk():
    # 持仓合计 120 万 / 权益 100 万 = 120% > 95%；单标的各 30% 恰好不触集中度
    holdings = {
        "s1": {"600000.SH": 300_000.0, "600001.SH": 300_000.0},
        "s2": {"000001.SZ": 300_000.0, "000002.SZ": 300_000.0},
    }
    verdict = pc.evaluate_portfolio(1_000_000.0, holdings)
    assert verdict.level == pc.LEVEL_DERISK
    assert verdict.gross_exposure == pytest.approx(1.20)

    expected_scale = 0.95 / 1.20
    assert verdict.scale == pytest.approx(expected_scale)
    scaled = pc.apply_scale({"a1": 0.5, "a2": 0.5}, verdict.scale)
    post_exposure = 1.20 * (scaled["a1"] + scaled["a2"])  # 权重和 × 敞口
    assert post_exposure <= 0.95 + 1e-12


def test_derisk_floor_converts_to_halt():
    """所需缩放比低于下限时不做半吊子降仓，直接转 halt。"""
    holdings = {"s1": {"600000.SH": 3_000_000.0}}  # 敞口 300%
    verdict = pc.evaluate_portfolio(
        1_000_000.0,
        holdings,
        params={"derisk_floor": 0.5},
    )
    assert verdict.level == pc.LEVEL_HALT
    assert verdict.block_new_buys is True
    assert any("下限" in r for r in verdict.reasons)


# ── AC-4：无违规不改权重 ────────────────────────────────────────


def test_no_violation_keeps_allocation_identical():
    holdings = {"s1": {"600000.SH": 100_000.0}}  # 10% 敞口，10% 集中度
    verdict = pc.evaluate_portfolio(1_000_000.0, holdings, nav_series=[1_000_000.0])
    assert verdict.level == pc.LEVEL_OK
    assert verdict.scale == 1.0

    original = {"a1": 0.7, "a2": 0.2, "a3": 0.1}
    assert pc.apply_scale(original, verdict.scale) == original


def test_apply_scale_does_not_renormalize():
    """缩放后权重和 < 1 是**有意**的现金缓冲（再归一化会抵消降风险）。"""
    scaled = pc.apply_scale({"a1": 0.6, "a2": 0.4}, 0.5)
    assert scaled == {"a1": 0.3, "a2": 0.2}
    assert sum(scaled.values()) == pytest.approx(0.5)


# ── AC-7：参数回落 ──────────────────────────────────────────────


def test_invalid_params_fall_back_with_warning(caplog):
    with caplog.at_level(logging.WARNING, logger=pc.__name__):
        params = pc.resolve_params(
            {
                "max_gross_exposure": "not-a-number",
                "max_symbol_weight": -1,
                "max_drawdown": 1.5,
                "halt_scale": 0,
            }
        )
    assert params["max_gross_exposure"] == pc.DEFAULT_CONSTRAINT_PARAMS["max_gross_exposure"]
    assert params["max_symbol_weight"] == pc.DEFAULT_CONSTRAINT_PARAMS["max_symbol_weight"]
    assert params["max_drawdown"] == pc.DEFAULT_CONSTRAINT_PARAMS["max_drawdown"]
    assert params["halt_scale"] == pc.DEFAULT_CONSTRAINT_PARAMS["halt_scale"]
    assert len([r for r in caplog.records if "回落默认值" in r.message]) == 4


def test_valid_overrides_are_kept():
    params = pc.resolve_params({"max_drawdown": 0.2, "enabled": "false"})
    assert params["max_drawdown"] == 0.2
    assert params["enabled"] is False


def test_disabled_short_circuits():
    verdict = pc.evaluate_portfolio(
        1_000_000.0,
        {"s1": {"600000.SH": 900_000.0}},
        nav_series=[2_000_000.0, 1_000_000.0],  # 回撤 50%
        params={"enabled": False},
    )
    assert verdict.level == pc.LEVEL_OK
    assert verdict.overlaps == ()
    assert verdict.block_new_buys is False


# ── 边界 ────────────────────────────────────────────────────────


def test_unknown_equity_does_not_misfire():
    verdict = pc.evaluate_portfolio(0.0, {"s1": {"600000.SH": 10_000.0}})
    assert verdict.level == pc.LEVEL_OK
    assert "权益未知" in verdict.reasons[0]


def test_empty_holdings_ok():
    verdict = pc.evaluate_portfolio(1_000_000.0, {})
    assert verdict.level == pc.LEVEL_OK
    assert verdict.gross_exposure == 0.0


def test_gross_exposure_ignores_non_numeric():
    assert pc.gross_exposure({"s1": {"x": "bad", "y": 100.0}}, 1000.0) == pytest.approx(0.1)


def test_verdict_to_dict_is_serialisable():
    equity, holdings = _two_legs_same_symbol()
    payload = pc.evaluate_portfolio(equity, holdings).to_dict()
    for key in (
        "level", "scale", "reasons", "gross_exposure", "drawdown",
        "block_new_buys", "overlaps",
    ):
        assert key in payload
    assert payload["overlaps"][0]["ts_code"] == "600000.SH"


def test_decimal_market_value_counts_in_gross():
    """F6：`positions.market_value` 是 NUMERIC → psycopg 给 Decimal。

    早期 `gross_exposure` 只认 int/float，Decimal 被静默跳过 → 总敞口恒 0、上限失效。
    """
    from decimal import Decimal

    holdings = {"s1": {"600000.SH": Decimal("1000")}}
    agg = pc.aggregate_symbol_holdings(holdings)
    assert agg["600000.SH"][1] == pytest.approx(1000.0)
    assert pc.gross_exposure(holdings, 1000.0) == pytest.approx(1.0)


def test_apply_scale_nan_keeps_allocation():
    """F12：NaN 缩放比不能把仓位全清零（`max(0.0, nan)` = 0）。"""
    alloc = {"a1": 0.5}
    assert pc.apply_scale(alloc, float("nan")) == alloc
    assert pc.apply_scale(alloc, float("inf")) == alloc
    assert pc.apply_scale(None, 0.5) == {}


def test_enabled_numeric_zero_disables():
    """F12：JSONB 手写 `"enabled": 0` 必须真的关闭，而不是静默当成开启。"""
    params = pc.resolve_params({"enabled": 0})
    assert params["enabled"] is False
    verdict = pc.evaluate_portfolio(
        equity=1_000.0, holdings_by_strategy={"s1": {"X": 900.0}}, params={"enabled": 0}
    )
    assert verdict.level == "ok"


def test_equity_none_is_treated_as_unknown():
    """F12：`equity=None` 不应抛 TypeError（上游字段缺失不能打崩 rebalance）。"""
    verdict = pc.evaluate_portfolio(equity=None, holdings_by_strategy={"s1": {"X": 1.0}})
    assert verdict.level == "ok"
    assert any("权益未知" in r for r in verdict.reasons)


def test_bool_ratio_param_falls_back(caplog):
    """F12：`max_drawdown=True` 会被 `float()` 读成 1.0（100% 熔断线）→ 必须回落默认。"""
    import logging as _logging

    with caplog.at_level(_logging.WARNING):
        params = pc.resolve_params({"max_drawdown": True})
    assert params["max_drawdown"] == pc.DEFAULT_CONSTRAINT_PARAMS["max_drawdown"]
    assert any("布尔" in r.message for r in caplog.records)


def test_apply_scale_clamps_negative_weight():
    """评审存活变异 M1：去掉 `max(0.0, w)` → 负权重会放大到负数（变相做空）。"""
    assert pc.apply_scale({"a": -0.2}, 0.5) == {"a": 0.0}
