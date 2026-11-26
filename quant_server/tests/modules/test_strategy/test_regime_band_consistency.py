# -*- coding: utf-8 -*-
"""REQ-20261126-regime-band-align · AC-2 口径一致性单测。

守护三件事（对应 `02-设计.md` 的验收口径）：

1. **单一来源**：`REGIME_GATE_BAND == 0.03`，且 `compute_regime` 的默认参数、
   `CapitalAllocator.DEFAULT_PARAMS`、`HighVolMomentumStrategy.DEFAULT_PARAMS`、
   `LightGBMBottomStrategy.DEFAULT_PARAMS` 全部引用它，不再各写一个字面量。
2. **band 真的生效**：MA250×(1±3%) 边界内外翻转；`band=0` 与默认 0.03 在
   同一输入下结论不同（这正是历史上组合层与策略层分叉的形态）。
3. **四处调用方同结论**：同样输入下 `CapitalAllocator._get_regime`、
   `HighVolMomentumStrategy._current_regime`、`LightGBMBottomStrategy._market_regime`
   与 `compute_regime` 返回值一致。

测试用「260 个日期、前 259 天收盘 100、最后一天收盘 X」构造输入，
此时 MA250 = (249×100 + X) / 250，收盘 = X，边界可直接手算。
"""
from __future__ import annotations

import inspect
from datetime import date, timedelta

import pandas as pd
import pytest

from modules.strategy.engines.capital_allocator import CapitalAllocator
from modules.strategy.strategies.etf.bottom_strategy import LightGBMBottomStrategy
from modules.strategy.strategies.rotation.high_vol_momentum_strategy import (
    HighVolMomentumStrategy,
)
from shared.market_regime import REGIME_GATE_BAND, compute_regime

_BASE = date(2024, 1, 1)
_DAYS = 260
_TRADE_KEY = (_BASE + timedelta(days=_DAYS - 1)).strftime("%Y-%m-%d")


def _closes(last_close: float) -> dict:
    """260 个升序日期，前 259 天收盘 100，最后一天为 last_close。"""
    out = {
        (_BASE + timedelta(days=i)).strftime("%Y-%m-%d"): 100.0 for i in range(_DAYS)
    }
    out[_TRADE_KEY] = float(last_close)
    return out


# ---------------------------------------------------------------------------
# 1. 单一来源
# ---------------------------------------------------------------------------
def test_constant_is_single_source():
    assert REGIME_GATE_BAND == 0.03
    # 用 `is` 而不是 `==`：字面量 0.03 也能通过相等断言，只有同一对象才能证明"确实引用常量"
    assert compute_regime.__defaults__[0] is REGIME_GATE_BAND
    assert CapitalAllocator.DEFAULT_PARAMS["regime_gate_band"] is REGIME_GATE_BAND
    assert HighVolMomentumStrategy.DEFAULT_PARAMS["annual_gate_band"] is REGIME_GATE_BAND
    assert LightGBMBottomStrategy.DEFAULT_PARAMS["regime_gate_band"] is REGIME_GATE_BAND


def test_bottom_no_longer_recomputes_ma250():
    """底部策略必须委托 compute_regime，不得再自带一份 MA250 数学。"""
    src = inspect.getsource(LightGBMBottomStrategy._market_regime)
    assert "compute_regime(" in src
    assert "ma250 = sum(" not in src
    assert "* (1 - band)" not in src and "* (1 + band)" not in src


# ---------------------------------------------------------------------------
# 2. band 生效
# ---------------------------------------------------------------------------
def test_band_boundary_flips_regime():
    # X=104 → 收盘 > MA250×1.03 → BULL
    assert compute_regime(_closes(104.0), _TRADE_KEY) == 2
    # X=103 → 收盘略低于 MA250×1.03 → RANGE
    assert compute_regime(_closes(103.0), _TRADE_KEY) == 1
    # X=96 → 收盘 < MA250×0.97 → BEAR
    assert compute_regime(_closes(96.0), _TRADE_KEY) == 0
    # X=97 → 收盘略高于 MA250×0.97 → RANGE
    assert compute_regime(_closes(97.0), _TRADE_KEY) == 1


def test_zero_band_never_yields_range():
    """旧组合层口径（band=0）会把 +2% 直接判牛；3% 带判震荡。"""
    closes = _closes(102.0)
    assert compute_regime(closes, _TRADE_KEY, 0.0) == 2
    assert compute_regime(closes, _TRADE_KEY) == 1


def test_insufficient_history_returns_range():
    assert compute_regime({}, _TRADE_KEY) == 1
    short = {d: 100.0 for d in sorted(_closes(100.0))[:100]}  # 只有 100 个交易日
    assert compute_regime(short, _TRADE_KEY) == 1


# ---------------------------------------------------------------------------
# 3. 四处调用方与单一来源一致
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("last_close", [96.0, 97.0, 102.0, 103.0, 104.0])
def test_all_callers_match_single_source(last_close):
    closes = _closes(last_close)
    expected = compute_regime(closes, _TRADE_KEY)

    # (a) 回测/组合层 CapitalAllocator
    allocator = CapitalAllocator(
        strategy_ids=["etf_bottom", "stock_low_high"],
        csi500_closes=closes,
    )
    assert allocator._get_regime(_TRADE_KEY, {}) == expected

    # (b) 高波动动量（牛/震荡/熊 年线门）
    hv = object.__new__(HighVolMomentumStrategy)
    hv.use_annual_gate = True
    hv._csi500_cache = pd.DataFrame(
        [{"trade_date": d, "close": c} for d, c in sorted(closes.items())]
    )
    hv._last_trade_date = _TRADE_KEY
    hv.annual_gate_band = REGIME_GATE_BAND
    assert hv._current_regime() == expected

    # (c) ETF 底部
    bs = object.__new__(LightGBMBottomStrategy)
    bs.use_market_gate = True
    bs._csi500_cache = sorted(closes.items())
    bs.parameters = dict(LightGBMBottomStrategy.DEFAULT_PARAMS)
    assert bs._market_regime(_TRADE_KEY) == expected


def test_caller_defaults_fall_back_to_constant():
    """不显式传 band 时，保底值必须是常量。

    高波动走**真实 `__init__`**（而不是 `object.__new__` + 手动赋值），
    这样才真正覆盖 `merged.get("annual_gate_band", REGIME_GATE_BAND)` 那条保底路径；
    底部策略的 `parameters` 直接留空，覆盖 `self.parameters.get(..., REGIME_GATE_BAND)`。
    """
    closes = _closes(102.0)
    frame = pd.DataFrame(
        [{"trade_date": d, "close": c} for d, c in sorted(closes.items())]
    )

    hv = HighVolMomentumStrategy(name="band兜底-高波动", parameters={})
    assert hv.annual_gate_band is REGIME_GATE_BAND
    hv._csi500_cache = frame
    hv._last_trade_date = _TRADE_KEY
    assert hv._current_regime() == 1  # +2% 偏离仍在 3% 带内 → RANGE

    # 显式覆盖仍然生效（证明保底没把用户参数吃掉）
    hv_override = HighVolMomentumStrategy(
        name="band覆盖-高波动", parameters={"annual_gate_band": 0.05}
    )
    assert hv_override.annual_gate_band == 0.05

    bs = object.__new__(LightGBMBottomStrategy)
    bs.use_market_gate = True
    bs._csi500_cache = sorted(closes.items())
    bs.parameters = {}  # 空参数 → 兜底走 REGIME_GATE_BAND，而非旧的 0.01
    assert bs._market_regime(_TRADE_KEY) == 1


def test_gate_disabled_paths_stay_neutral():
    hv = object.__new__(HighVolMomentumStrategy)
    hv.use_annual_gate = False
    hv._csi500_cache = pd.DataFrame()
    hv._last_trade_date = ""
    hv.annual_gate_band = REGIME_GATE_BAND
    assert hv._current_regime() == 2

    bs = object.__new__(LightGBMBottomStrategy)
    bs.use_market_gate = False
    bs._csi500_cache = []
    bs.parameters = {}
    assert bs._market_regime(_TRADE_KEY) == 1
