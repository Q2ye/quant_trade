"""T6-4（8-5 风险平价）—— 逆波动率覆盖层：纯函数契约 + 分配器接线。

三段：
1. `composite_weights` 的纯函数（年化波动率 / 逆波动率权重 / 混合）；
2. `CapitalAllocator` 的喂入与混合（默认关闭逐位不变、样本不足退回基准）；
3. 边界（NaN / 非法参数 / 零权重腿）。
"""

import math

import pytest

from modules.strategy.engines import composite_weights as cw
from modules.strategy.engines.capital_allocator import CapitalAllocator


def _returns(vol_daily: float, n: int = 60, sign: float = 1.0):
    """构造一批日收益：前一半 +x，后一半 -x（均值≈0，std≈|x|），便于验证年化。"""
    x = vol_daily * sign
    half = n // 2
    return [x] * half + [-x] * (n - half)


# ── 1. 纯函数 ─────────────────────────────────────────────────


def test_annualized_volatility_matches_manual_formula():
    rets = [0.01, -0.01, 0.02, -0.02, 0.01, -0.01]
    expect = math.sqrt(
        sum((r - sum(rets) / len(rets)) ** 2 for r in rets) / (len(rets) - 1) * 252
    )
    got = cw.annualized_volatility(rets, min_observations=5)
    assert got == pytest.approx(expect)


def test_annualized_volatility_returns_none_below_min_observations():
    assert cw.annualized_volatility([0.01] * 4, min_observations=20) is None
    assert cw.annualized_volatility([], min_observations=20) is None


def test_annualized_volatility_drops_non_finite_samples_before_counting():
    """5 个 NaN 不算样本：剔除后只剩 4 个 → 仍判样本不足（不猜）。"""
    noisy = [float("nan"), float("inf")] * 5 + [0.01, -0.01, 0.02, -0.02]
    assert cw.annualized_volatility(noisy, min_observations=5) is None
    assert cw.annualized_volatility(noisy, min_observations=4) is not None


def test_annualized_volatility_zero_variance_is_none():
    """全 0 收益（如未开始交易的策略）→ std=0 → None，不当作"零波动"。"""
    assert cw.annualized_volatility([0.0] * 30, min_observations=20) is None


def test_inverse_vol_weights_prefers_low_volatility():
    """AC-1：σ 0.20 vs 0.40 → 4:2 → 2/3 与 1/3。"""
    got = cw.inverse_volatility_weights({"a": 0.20, "b": 0.40})
    assert got["a"] == pytest.approx(2.0 / 3.0, abs=2e-4)
    assert got["b"] == pytest.approx(1.0 / 3.0, abs=2e-4)
    assert sum(got.values()) == pytest.approx(1.0)


def test_inverse_vol_weights_skips_missing_and_invalid():
    """AC-2：非法/负值不参与；只剩一个合法值时它吃满 100%。"""
    got = cw.inverse_volatility_weights({"a": -1.0, "b": 0.4})
    assert got == pytest.approx({"b": 1.0})
    assert cw.inverse_volatility_weights({}) == {}
    assert cw.inverse_volatility_weights({"a": float("nan")}) == {}


def test_inverse_vol_weights_clamps_to_floor_and_cap():
    """0.001 被 floor 抬到 0.01、5.0 被 cap 压到 2.0 → 逆波动比 200:0.5。"""
    got = cw.inverse_volatility_weights({"a": 0.001, "b": 5.0}, vol_floor=0.01, vol_cap=2.0)
    assert got["a"] / got["b"] == pytest.approx(200.0, rel=1e-6)


def test_inverse_vol_weights_floor_above_cap_does_not_crash():
    got = cw.inverse_volatility_weights({"a": 0.3}, vol_floor=2.0, vol_cap=0.1)
    assert got == pytest.approx({"a": 1.0})


def test_blend_allocation_formula_and_keys():
    """键集合 = base ∪ overlay；overlay 缺的键按 0 掺入（被 strength 稀释）。"""
    out = cw.blend_allocation({"a": 0.8, "b": 0.2}, {"a": 1.0}, strength=0.3)
    assert out["a"] == pytest.approx(0.7 * 0.8 + 0.3 * 1.0)
    assert out["b"] == pytest.approx(0.7 * 0.2 + 0.3 * 0.0)
    out2 = cw.blend_allocation({"a": 0.5}, {"a": 0.2, "c": 0.8}, strength=1.0)
    assert out2 == pytest.approx({"a": 0.2, "c": 0.8})


def test_blend_allocation_invalid_strength_falls_back_to_zero(caplog):
    with caplog.at_level("WARNING"):
        out = cw.blend_allocation({"a": 0.6, "b": 0.4}, {"a": 1.0}, strength="bad")
    assert out == pytest.approx({"a": 0.6, "b": 0.4})
    assert any("rp_blend_strength" in rec.message for rec in caplog.records)


def test_blend_allocation_strength_out_of_range_is_clamped(caplog):
    with caplog.at_level("WARNING"):
        out = cw.blend_allocation({"a": 0.6}, {"a": 0.0}, strength=5.0)
    assert out["a"] == pytest.approx(0.0)
    assert any("不在 [0, 1]" in rec.message for rec in caplog.records)


# ── 2. 分配器 ─────────────────────────────────────────────────


def _allocator(**params):
    base = {
        0: {"defense": 0.9, "attack": 0.1},
        1: {"defense": 0.2, "attack": 0.8},
        2: {"defense": 0.0, "attack": 1.0},
    }
    cfg = {"REGIME_BASE_ALLOCATION": base}
    cfg.update(params)
    return CapitalAllocator(
        strategy_ids=["defense", "attack"], allocator_params=cfg, force_regime=1
    )


def test_rp_disabled_output_identical_to_before():
    """AC-4：默认（关闭）时输出就是改造前的字面期望值，喂不喂波动率都一样。

    评审 F6：首版只比较「两个新代码分配器互相比」，属同义反复 —— 一旦有人改坏
    Regime 查表或归一化，该用例照样绿。这里改成与**写死的改造前值**比。
    """
    plain = _allocator()
    plain.rebalance(__import__("datetime").date(2026, 11, 27), {})
    # RANGE（regime=1）基准就是 0.2 / 0.8，改造前改造后都必须逐位相同
    assert plain.allocation == pytest.approx({"defense": 0.2, "attack": 0.8})

    fed = _allocator()
    for r in _returns(0.01):
        fed.update_volatility("defense", r)
    for r in _returns(0.03):
        fed.update_volatility("attack", r)
    fed.rebalance(__import__("datetime").date(2026, 11, 27), {})
    assert fed.allocation == pytest.approx({"defense": 0.2, "attack": 0.8})
    assert fed.allocation == plain.allocation


@pytest.mark.parametrize(
    "bad_lookback",
    [-5, 0, 1, "60", 60.5, None, {"a": 1}, float("inf"), float("nan"), True],
)
def test_invalid_vol_lookback_is_normalized_not_crashing(bad_lookback):
    """评审 F3：`vol_lookback` 来自 JSONB，可能是字符串/浮点/负数 —— 不能进 deque 崩掉。"""
    ca = _allocator(risk_parity_enabled=True, vol_lookback=bad_lookback)
    assert isinstance(ca._vol_lookback, int)
    assert ca._vol_lookback >= 2
    # 缓冲区能正常收样本（不因配置脏值抛异常）
    assert ca.update_volatility("defense", 0.01) is True


def test_rp_min_observations_never_exceeds_lookback():
    """评审 F4：`rp_min_observations > vol_lookback` 会让该腿永远拿不到波动率（静默失效）。"""
    ca = _allocator(risk_parity_enabled=True, vol_lookback=5, rp_min_observations=20)
    assert ca._rp_min_observations == 5

    for r in _returns(0.01, n=5):
        ca.update_volatility("defense", r)
    # 窗口 5 条样本 = 下限 5 → 能算出波动率（修复前恒为 None，静默退回基准）
    assert ca.strategy_volatility("defense") is not None


def test_rp_min_observations_below_two_is_raised_to_two():
    ca = _allocator(risk_parity_enabled=True, rp_min_observations=0)
    assert ca._rp_min_observations == 2


def test_vol_lookback_is_capped(caplog):
    """评审 F18：`vol_lookback` 无上限 → 一次 rebalance 按「每腿 10 万行」拉库/deque。"""
    ca = _allocator(risk_parity_enabled=True, vol_lookback=100000)
    assert ca._vol_lookback == ca.MAX_VOL_LOOKBACK
    assert "超过上限" in caplog.text


def test_vol_lookback_cap_keeps_min_observations_consistent():
    ca = _allocator(
        risk_parity_enabled=True, vol_lookback=100000, rp_min_observations=999999
    )
    assert ca._vol_lookback == ca.MAX_VOL_LOOKBACK
    assert ca._rp_min_observations == ca.MAX_VOL_LOOKBACK


def test_update_volatility_rejects_bool(caplog):
    """bool 会被 `float()` 当成 1.0/0.0 —— 等于把 True 当 100% 日收益喂进波动率。"""
    ca = _allocator(risk_parity_enabled=True)
    assert ca.update_volatility("defense", True) is False
    assert ca.update_volatility("defense", False) is False
    assert len(ca._vol_buffers["defense"]) == 0
    assert "bool 日收益" in caplog.text
    # 正常数值仍可喂入
    assert ca.update_volatility("defense", 0.01) is True


def test_too_few_observations_warns(caplog):
    """评审 F20：`rp_min_observations < 20` 时波动率统计意义弱，必须有提示。"""
    ca = _allocator(risk_parity_enabled=True, vol_lookback=5, rp_min_observations=2)
    assert ca._rp_min_observations == 2
    assert "统计意义弱" in caplog.text


def test_rp_enabled_needs_data_before_changing_anything():
    """开启但没喂过波动率 → 退回基准（等于关闭）。"""
    on = _allocator(risk_parity_enabled=True)
    off = _allocator()
    on.rebalance(__import__("datetime").date(2026, 11, 27), {})
    off.rebalance(__import__("datetime").date(2026, 11, 27), {})
    assert on.allocation == off.allocation


def test_blend_matches_expected_formula():
    """AC-3：base(RANGE)=defense 0.2 / attack 0.8，RP 偏防守 → 混合后防守加权。"""
    ca = _allocator(risk_parity_enabled=True, rp_blend_strength=0.3)
    for r in _returns(0.005):  # 年化 ≈ 0.005*2*√252 ≈ 15.9%，低波
        ca.update_volatility("defense", r)
    for r in _returns(0.015):  # 年化 ≈ 47.6%，高波
        ca.update_volatility("attack", r)

    vol_d = ca.strategy_volatility("defense")
    vol_a = ca.strategy_volatility("attack")
    assert vol_d is not None and vol_a is not None
    rp = cw.inverse_volatility_weights({"defense": vol_d, "attack": vol_a})
    blended = cw.blend_allocation({"defense": 0.2, "attack": 0.8}, rp, strength=0.3)
    expected = ca._normalize_and_clamp(blended)

    ca.rebalance(__import__("datetime").date(2026, 11, 27), {})
    assert ca.allocation["defense"] == pytest.approx(expected["defense"])
    assert ca.allocation["attack"] == pytest.approx(expected["attack"])
    assert ca.allocation["defense"] > 0.2  # 低波腿被加权


def test_rp_falls_back_when_samples_insufficient():
    """AC-5：样本不足 → 该腿视为无波动率 → 退回基准，不抛异常。"""
    ca = _allocator(risk_parity_enabled=True, rp_blend_strength=0.5)
    for r in _returns(0.005, n=6):  # 只有 6 个样本 < rp_min_observations(20)
        ca.update_volatility("defense", r)
    ca.rebalance(__import__("datetime").date(2026, 11, 27), {})
    assert ca.strategy_volatility("defense") is None
    assert ca.allocation == pytest.approx({"defense": 0.2, "attack": 0.8}, abs=1e-6)


def test_update_volatility_rejects_non_finite_and_unknown_ids(caplog):
    ca = _allocator(risk_parity_enabled=True)
    with caplog.at_level("WARNING"):
        assert ca.update_volatility("defense", float("nan")) is False
        assert ca.update_volatility("defense", float("inf")) is False
        assert ca.update_volatility("nobody", 0.01) is False
        assert ca.update_volatility("nobody", 0.02) is False
    # 未知 id 只警告一次
    assert sum("nobody" in rec.message for rec in caplog.records) == 1


def test_zero_weight_leg_stays_zero_under_rp():
    """BEAR 下防守基准 0.0 的腿永远保持 0（不被逆波动率"救"回来）。"""
    ca = CapitalAllocator(
        strategy_ids=["defense", "attack"],
        allocator_params={
            "REGIME_BASE_ALLOCATION": {0: {"defense": 0.0, "attack": 1.0}},
            "risk_parity_enabled": True,
            "rp_blend_strength": 0.5,
        },
        force_regime=0,
    )
    for r in _returns(0.02):
        ca.update_volatility("defense", r)
        ca.update_volatility("attack", r)
    ca.rebalance(__import__("datetime").date(2026, 11, 27), {})
    assert ca.allocation["defense"] == 0.0
    # T6-5（8-8）行为变更：上限 0.95 真的生效，单腿留 5% 现金（旧实现被再归一成 1.0）
    assert ca.allocation["attack"] == pytest.approx(0.95)


def test_rp_min_observations_param_is_respected():
    ca = _allocator(risk_parity_enabled=True, rp_min_observations=5)
    for r in _returns(0.01, n=6):
        ca.update_volatility("defense", r)
    assert ca.strategy_volatility("defense") is not None
