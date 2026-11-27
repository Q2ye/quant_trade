# -*- coding: utf-8 -*-
"""T6-5（17 号 §8-8）权重钳制 —— `constrained_normalize` 与 `CapitalAllocator` 委托测试。

钉住的核心事实：**「钳制后再归一化」会把下限击穿**（旧实现 3 腿 `{0.01,0.01,0.98}` →
`4.76%/4.76%/90.48%`）。这里逐条钉住修复后的契约：
- 正值腿一律落在 `[5%, 95%]`，且总和 = 1（误差 1e-9）；
- 零/负权重腿保持 0（不抬到下限，表达"该腿今日让位"）；
- `n×5% > 100%` 时下限物理不可行 → 均分 + WARNING；
- 全部非正 → 均分（与旧行为一致），空字典 → `{}`；
- 非法 `lower`/`upper` → 回落默认 + WARNING。
"""

import logging

import pytest
from decimal import Decimal

from modules.strategy.engines.capital_allocator import CapitalAllocator
from modules.strategy.engines.composite_weights import (
    WEIGHT_LOWER_BOUND,
    WEIGHT_UPPER_BOUND,
    constrained_normalize,
)

LOW = WEIGHT_LOWER_BOUND
HIGH = WEIGHT_UPPER_BOUND


def _assert_bounded(out, *, low=LOW, high=HIGH, expect_sum=1.0):
    """统一的界内 + 总额断言。"""
    assert set(out)
    if expect_sum is not None:
        assert sum(out.values()) == pytest.approx(expect_sum, abs=1e-9)
    for key, value in out.items():
        if value > 0:
            assert value >= low - 1e-9, f"{key}={value} 低于下限 {low}"
            assert value <= high + 1e-9, f"{key}={value} 高于上限 {high}"


# =============================================================================
# AC-1：三腿极小权重 —— 旧实现的下限击穿场景
# =============================================================================


def test_three_legs_tiny_weights_respect_lower_bound():
    out = constrained_normalize({"a": 0.01, "b": 0.01, "c": 0.98})

    _assert_bounded(out)
    assert out["a"] == pytest.approx(LOW)
    assert out["b"] == pytest.approx(LOW)
    assert out["c"] == pytest.approx(1.0 - 2 * LOW)


def test_old_implementation_would_break_floor():
    """回归锚点：同输入下「先 clamp 再归一」一定低于 5%（旧实现在此失败）。"""
    raw = {"a": 0.01, "b": 0.01, "c": 0.98}
    total = sum(raw.values())
    naive = {k: max(LOW, min(HIGH, v / total)) for k, v in raw.items()}
    total2 = sum(naive.values())
    naive = {k: v / total2 for k, v in naive.items()}

    assert naive["a"] < LOW  # 旧语义确实击穿下限
    assert constrained_normalize(raw)["a"] >= LOW - 1e-9


# =============================================================================
# AC-2：四腿 —— 三条腿被抬到下限，最大腿自动让出
# =============================================================================


def test_four_legs_lift_small_legs_and_shrink_dominant():
    out = constrained_normalize({"a": 0.97, "b": 0.01, "c": 0.01, "d": 0.01})

    _assert_bounded(out)
    assert out["b"] == pytest.approx(LOW)
    assert out["c"] == pytest.approx(LOW)
    assert out["d"] == pytest.approx(LOW)
    assert out["a"] == pytest.approx(1.0 - 3 * LOW)


def test_five_legs_extreme_weights_stay_in_bounds():
    out = constrained_normalize(
        {"a": 0.9, "b": 0.05, "c": 0.03, "d": 0.01, "e": 0.01}
    )

    _assert_bounded(out)
    assert out["a"] == pytest.approx(0.8)
    for key in ("b", "c", "d", "e"):
        assert out[key] == pytest.approx(LOW)


# =============================================================================
# AC-3：腿数使下限不可行 → 均分 + WARNING
# =============================================================================


def test_infeasible_lower_bound_degrades_to_equal_split(caplog):
    legs = {f"s{i}": 1.0 for i in range(21)}

    with caplog.at_level(logging.WARNING):
        out = constrained_normalize(legs)

    _assert_bounded(out, low=0.0)  # 下限已放弃，不再断言 ≥5%
    assert all(value == pytest.approx(1 / 21) for value in out.values())
    assert any("权重下限不可行" in rec.message for rec in caplog.records)
    assert any("21 条腿" in rec.message for rec in caplog.records)


def test_twenty_legs_is_still_feasible():
    """边界：20 × 5% = 100%，恰好可行 → 各 5%，不得进降级分支。"""
    legs = {f"s{i}": 1.0 for i in range(20)}

    out = constrained_normalize(legs)

    assert all(value == pytest.approx(LOW) for value in out.values())
    assert sum(out.values()) == pytest.approx(1.0, abs=1e-9)


# =============================================================================
# AC-4：零权重腿保持 0
# =============================================================================


def test_zero_weight_legs_stay_zero():
    out = constrained_normalize({"a": 0.5, "b": 0.5, "c": 0.0})

    assert out["c"] == 0.0
    assert out["a"] == pytest.approx(0.5)
    assert out["b"] == pytest.approx(0.5)
    _assert_bounded(out)


def test_negative_and_nan_legs_are_zeroed():
    out = constrained_normalize(
        {"a": 0.9, "b": -0.5, "c": float("nan"), "d": "bad"}
    )

    for key in ("b", "c", "d"):
        assert out[key] == 0.0
    # 只剩一条正值腿 → 它被上限压到 95%，差额作现金缓冲
    assert out["a"] == pytest.approx(HIGH)


# =============================================================================
# AC-5：全部非正 / 空字典
# =============================================================================


def test_all_zero_weights_equal_split():
    out = constrained_normalize({"a": 0.0, "b": 0.0, "c": 0.0})

    assert out == pytest.approx({"a": 1 / 3, "b": 1 / 3, "c": 1 / 3})


def test_empty_input_returns_empty():
    assert constrained_normalize({}) == {}


# =============================================================================
# AC-6：上界
# =============================================================================


def test_upper_bound_respected_two_legs():
    out = constrained_normalize({"a": 0.96, "b": 0.04})

    _assert_bounded(out)
    assert out["a"] == pytest.approx(HIGH)
    assert out["b"] == pytest.approx(1.0 - HIGH)


def test_single_leg_capped_with_cash_buffer(caplog):
    """单腿时上限优先：0.95 + 5% 现金缓冲（无法同时满足「和=1」与「≤95%」）。"""
    with caplog.at_level(logging.WARNING):
        out = constrained_normalize({"a": 1.0})

    assert out["a"] == pytest.approx(HIGH)
    assert any("权重上限不可再放开" in rec.message for rec in caplog.records)


def test_custom_upper_bound_narrow():
    out = constrained_normalize({"a": 0.7, "b": 0.2, "c": 0.1}, upper=0.4)

    _assert_bounded(out, high=0.4)
    assert out["a"] == pytest.approx(0.4)


# =============================================================================
# 非法参数回落
# =============================================================================


@pytest.mark.parametrize(
    "kwargs",
    [
        {"lower": "bad"},
        {"lower": -1},
        {"lower": 0},
        {"upper": 1.5},
        {"upper": 0},
        {"lower": 0.9, "upper": 0.1},
        {"lower": float("nan")},
    ],
)
def test_invalid_bounds_fall_back_with_warning(kwargs, caplog):
    with caplog.at_level(logging.WARNING):
        out = constrained_normalize({"a": 1.0, "b": 1.0}, **kwargs)

    assert out == pytest.approx({"a": 0.5, "b": 0.5})
    assert caplog.records, "非法边界参数必须留 WARNING"


# =============================================================================
# CapitalAllocator 委托（AC-1/AC-2/AC-6 的端到端）
# =============================================================================


def test_allocator_delegates_and_fixes_floor():
    allocator = CapitalAllocator(
        strategy_ids=["a", "b", "c"], force_regime=1
    )

    out = allocator._normalize_and_clamp({"a": 0.01, "b": 0.01, "c": 0.98})

    _assert_bounded(out)
    assert out["a"] == pytest.approx(LOW)


def test_allocator_two_leg_regime_table_unchanged():
    """两腿 regime 表（0.2/0.8）在界内 → 数值与改造前逐位一致。"""
    allocator = CapitalAllocator(
        strategy_ids=["etf_bottom", "stock_low_high"], force_regime=1
    )

    out = allocator._normalize_and_clamp({"etf_bottom": 0.2, "stock_low_high": 0.8})

    assert out == pytest.approx({"etf_bottom": 0.2, "stock_low_high": 0.8})


def test_allocator_empty_input_falls_back_to_ids():
    allocator = CapitalAllocator(
        strategy_ids=["x", "y"], force_regime=1
    )

    out = allocator._normalize_and_clamp({})

    assert out == pytest.approx({"x": 0.5, "y": 0.5})


def test_allocator_bull_defense_step_aside_keeps_zero():
    """牛市 regime=2 防守让位（0.0）→ 防守腿必须保持 0，不被抬到 5%。"""
    allocator = CapitalAllocator(
        strategy_ids=["etf_bottom", "stock_low_high"], force_regime=2
    )

    out = allocator._normalize_and_clamp({"etf_bottom": 0.0, "stock_low_high": 1.0})

    assert out["etf_bottom"] == 0.0
    assert out["stock_low_high"] == pytest.approx(HIGH)


# =============================================================================
# 评审 F4/F5（第二轮）：全非正分支的上界 + 非 str 键
# =============================================================================


def test_all_non_positive_single_leg_respects_upper(caplog):
    """评审 F4：`{a: 0.0}` 曾走均分分支直接给 1.0，绕过 0.95 上限且无日志。"""
    with caplog.at_level("WARNING"):
        out = constrained_normalize({"a": 0.0})

    assert out["a"] == pytest.approx(WEIGHT_UPPER_BOUND)
    assert any("超过上限" in rec.message for rec in caplog.records)


def test_all_negative_legs_get_equal_share():
    """评审 F4：全负腿也走均分（历史行为），但和仍为 1 且不越界。"""
    out = constrained_normalize({"a": -1.0, "b": -2.0})

    assert out == pytest.approx({"a": 0.5, "b": 0.5})


def test_non_str_keys_are_not_dropped():
    """评审 F5：先 `str(k)` 再回查原 dict 会让 int/Decimal 键 KeyError 丢掉正值腿。"""
    int_keys = constrained_normalize({1: 0.75, 2: 0.25})
    assert int_keys == pytest.approx({"1": 0.75, "2": 0.25})

    mixed = constrained_normalize({1: 0.9, "b": 0.1})
    # 0.9 已在 [0.05, 0.95] 内 → 原样保留；关键是它不能被 KeyError 静默丢掉
    assert mixed["1"] == pytest.approx(0.9)
    assert mixed["b"] == pytest.approx(0.1)
    assert sum(mixed.values()) == pytest.approx(1.0)

    decimal_key = constrained_normalize({Decimal("0.5"): 1.0})
    assert decimal_key["0.5"] == pytest.approx(WEIGHT_UPPER_BOUND)


def test_duplicate_after_str_coercion_keeps_single_leg():
    """`{1: 1.0, "1": 0.0}` 键归一后会撞在一起 —— 只能出一条腿，且不得凭空少钱。"""
    out = constrained_normalize({1: 1.0, "1": 0.0})

    assert list(out) == ["1"]
    assert out["1"] == pytest.approx(WEIGHT_UPPER_BOUND)


def test_allocator_unknown_regime_single_leg_respects_upper(caplog):
    """评审 F9：未知 regime 的「均分早退」也曾直接给 1.0，绕过上限。"""
    allocator = CapitalAllocator(
        strategy_ids=["only"],
        force_regime=1,
        allocator_params={"REGIME_BASE_ALLOCATION": {0: {"only": 1.0}}},
    )

    with caplog.at_level("WARNING"):
        out = allocator._compute_allocation()

    assert out == pytest.approx({"only": WEIGHT_UPPER_BOUND})
    assert any(
        "不在 REGIME_BASE_ALLOCATION 中" in rec.message for rec in caplog.records
    )


# =============================================================================
# 二轮评审 N2/N3/N6：空输入与「不可行 + 零腿」
# =============================================================================


def test_empty_input_returns_empty_without_warning(caplog):
    """N2：零腿不应退化成「1 条腿均分」并打误导 WARNING。"""
    import logging

    from modules.strategy.engines.composite_weights import constrained_normalize

    with caplog.at_level(logging.WARNING):
        assert constrained_normalize({}) == {}

    assert not [r for r in caplog.records if "均分" in r.getMessage()]


def test_infeasible_with_zero_leg_keeps_zero():
    """N6：21 正 + 1 零（22 键）→ 零腿保持 0，正值腿均分 1/21。"""
    from modules.strategy.engines.composite_weights import constrained_normalize

    weights = {f"s{i}": 1.0 for i in range(21)}
    weights["z"] = 0.0

    out = constrained_normalize(weights)

    assert out["z"] == 0.0
    assert out["s0"] == pytest.approx(1.0 / 21.0)
    assert sum(out.values()) == pytest.approx(1.0)


def test_allocator_empty_input_single_leg_respects_upper():
    """N3：分配器空输入兜底也必须过 upper（单腿 → 0.95，不再 1.0）。"""
    from modules.strategy.engines.capital_allocator import CapitalAllocator

    ca = CapitalAllocator(strategy_ids=["only"])

    assert ca._normalize_and_clamp({}) == pytest.approx({"only": 0.95})
