# -*- coding: utf-8 -*-
"""8-3 组合回测 regime 基准预热 —— 单测（纯函数，不连库）。

背景：`shared.market_regime.compute_regime` 在判定日之前不足 250 个交易日时
直接返回 RANGE(1)。组合回测此前只加载 `[start_date, end_date]` 的 CSI500，
导致每段回测前 250 个交易日 regime 恒为 1。本单测锁定"预热 500 自然日"这一修复。
"""

from datetime import date, datetime, timedelta

import inspect

from modules.backtest.engines.backtest_engine import (
    REGIME_WARMUP_CALENDAR_DAYS,
    BacktestEngine,
)
from shared.market_regime import compute_regime


def test_warmup_constant_is_500():
    """365 自然日实测只有 241~244 个交易日，必须 ≥400；这里锁定 500 留余量。"""
    assert REGIME_WARMUP_CALENDAR_DAYS == 500
    assert REGIME_WARMUP_CALENDAR_DAYS > 365


def test_warmup_start_from_str():
    assert BacktestEngine._regime_warmup_start("2016-01-04") == "2014-08-22"
    assert BacktestEngine._regime_warmup_start("2024-03-01") == "2022-10-18"


def test_warmup_start_from_date_and_datetime():
    expected = "2014-08-22"
    assert BacktestEngine._regime_warmup_start(date(2016, 1, 4)) == expected
    # datetime 必须丢掉时间分量，否则返回带 "T09:30:00" 的字符串，无法与 DB 日期比较
    assert BacktestEngine._regime_warmup_start(datetime(2016, 1, 4, 9, 30)) == expected


def test_warmup_start_crosses_year_boundary():
    """跨年场景（回测起点在 1 月早段）也要回退到上一年。"""
    start = "2021-01-04"
    warm = BacktestEngine._regime_warmup_start(start)
    assert warm.startswith("2019-")
    assert date.fromisoformat(start) - date.fromisoformat(warm) == timedelta(
        days=REGIME_WARMUP_CALENDAR_DAYS
    )


def test_warmup_start_full_500_days():
    """任意起点都精确回退 500 个自然日。"""
    for start in ("2010-06-15", "2018-02-14", "2023-10-09", "2026-11-20"):
        warm = BacktestEngine._regime_warmup_start(start)
        delta = date.fromisoformat(start) - date.fromisoformat(warm)
        assert delta == timedelta(days=REGIME_WARMUP_CALENDAR_DAYS)


def test_composite_regime_call_uses_warm_start():
    """接线测试：唯一的 regime 加载点必须传预热起点，基准加载点仍传 start_date。

    纯静态断言（不跑回测、不连库）：把 `run_composite` 里那次加载改回 `start_date`，
    本用例会立刻变红——这是"常量 + helper 都正确但忘了接线"的唯一防线。
    """
    src = inspect.getsource(BacktestEngine.run_composite)
    assert "warm_start = self._regime_warmup_start(start_date)" in src
    assert 'self._load_benchmark_data("000905.SH", warm_start, end_date)' in src
    # 基准曲线/超额收益那次加载必须保持原区间
    assert "benchmark_ts_code, start_date, end_date" in src


def _closes_with_history(n_prior: int, last_close: float = 110.0):
    """构造 n_prior 个平盘交易日（收盘 100）+ 1 个判定日。"""
    days = [date(2020, 1, 1) + timedelta(days=i) for i in range(n_prior)]
    closes = {d.isoformat(): 100.0 for d in days}
    trade_date = (date(2020, 1, 1) + timedelta(days=n_prior)).isoformat()
    closes[trade_date] = last_close
    return closes, trade_date


def test_warmup_window_yields_real_regime_not_range():
    """预热后（判定日含自身共 ≥250 个交易日）应判出 BULL，而不是兜底的 RANGE。"""
    closes, trade_date = _closes_with_history(249)  # 249 个历史日 + 判定日 = 250
    # 110 > 100 × 1.03 → BULL(2)
    assert compute_regime(closes, trade_date) == 2


def test_short_window_still_falls_back_to_range():
    """反向断言：含判定日不足 250 日仍是 RANGE，证明修复点确实是"窗口长度"。"""
    closes, trade_date = _closes_with_history(248)  # 248 + 1 = 249
    assert compute_regime(closes, trade_date) == 1


def test_500_calendar_days_covers_250_trading_days():
    """自然日→交易日的余量校验：A 股一年约 242~244 个交易日。

    500 自然日 ≈ 1.37 年 × 242 ≈ 331 个交易日，远超 250，留足长假损耗
    （春节 + 国庆 + 五一 ≈ 25~28 个交易日/年）。
    """
    trading_days_estimate = REGIME_WARMUP_CALENDAR_DAYS / 365.0 * 242
    assert trading_days_estimate > 250 * 1.2
