# -*- coding: utf-8 -*-
"""T6-1（17 号 §8-4）：regime 判定不得静默降级。

覆盖三条：
1. 数据不足 250 条 → 仍返回 RANGE=1，但打 WARNING（且同进程同原因只打一次）。
2. 末 250 条记录跨越自然日 > REGIME_WARN_SPAN_DAYS → 视为缺日，WARNING，判定不变。
3. `breadth_to_regime` 仍是"备用口径、未接线"——执行路径 0 调用方。
"""

import logging
from datetime import date, timedelta

import pytest

from shared import market_regime as mr


@pytest.fixture(autouse=True)
def _reset_warned():
    mr._WARNED.clear()
    yield
    mr._WARNED.clear()


def _series(n: int, start: date = date(2025, 1, 1), step_days: int = 1, close: float = 100.0):
    """构造 n 条 (只)日期→收盘，step_days 控制是否"缺日"。"""
    return {(start + timedelta(days=step_days * i)).isoformat(): close for i in range(n)}


# ── 1. 数据不足 ──────────────────────────────────────────────


def test_insufficient_data_returns_range_and_warns(caplog):
    closes = _series(100)
    with caplog.at_level(logging.WARNING, logger=mr.__name__):
        assert mr.compute_regime(closes, date(2025, 4, 10)) == 1
    text = caplog.text
    assert "regime 判定数据不足" in text
    assert "100 条" in text and "250 条" in text


def test_insufficient_warning_is_emitted_once(caplog):
    closes = _series(100)
    with caplog.at_level(logging.WARNING, logger=mr.__name__):
        for _ in range(5):
            assert mr.compute_regime(closes, date(2025, 4, 10)) == 1
    assert caplog.text.count("regime 判定数据不足") == 1


def test_empty_dict_returns_range_and_warns(caplog):
    with caplog.at_level(logging.WARNING, logger=mr.__name__):
        assert mr.compute_regime({}, "2026-01-05") == 1
    assert "regime 判定数据不足" in caplog.text


# ── 2. 缺口（记录跨度）──────────────────────────────────────


def test_gap_detected_by_span_warns_but_keeps_result(caplog):
    # 250 条但每 2 天一条 → 跨越 ~498 自然日 > 400，判定按 100 平盘走 RANGE
    closes = _series(250, step_days=2)
    with caplog.at_level(logging.WARNING, logger=mr.__name__):
        got = mr.compute_regime(closes, date(2026, 8, 22))
    assert got == 1  # 平盘 → RANGE，说明判定未被改动
    assert "行情疑似缺日" in caplog.text
    assert "上限 400" in caplog.text


def test_gap_warning_is_deduplicated(caplog):
    closes = _series(250, step_days=2)
    with caplog.at_level(logging.WARNING, logger=mr.__name__):
        for _ in range(3):
            mr.compute_regime(closes, date(2026, 8, 22))
    assert caplog.text.count("行情疑似缺日") == 1


def test_contiguous_series_has_no_gap_warning(caplog):
    # 250 个连续交易日（这里用连续自然日近似，跨度 249 <= 400）
    closes = _series(250)
    with caplog.at_level(logging.WARNING, logger=mr.__name__):
        mr.compute_regime(closes, date(2025, 9, 7))
    assert "行情疑似缺日" not in caplog.text


# ── 3. 判定值不变（回归护栏）────────────────────────────────


def test_regime_values_unchanged_by_logging():
    # 末日跌 10% → BEAR；涨 10% → BULL；平盘 → RANGE
    base = _series(249, close=100.0)
    last = (date(2025, 1, 1) + timedelta(days=249)).isoformat()

    bull = dict(base, **{last: 110.0})
    bear = dict(base, **{last: 90.0})
    flat = dict(base, **{last: 100.5})

    assert mr.compute_regime(bull, last) == 2
    assert mr.compute_regime(bear, last) == 0
    assert mr.compute_regime(flat, last) == 1


def test_band_default_is_single_source():
    import inspect

    sig = inspect.signature(mr.compute_regime)
    assert sig.parameters["band"].default is mr.REGIME_GATE_BAND
    assert mr.REGIME_WARN_SPAN_DAYS == 400


def test_mixed_key_types_are_sorted_by_iso():
    """date 与 str 混用：按 ISO 排序后给出**真实判定**（旧实现 TypeError → 静默 1）。

    构造末 250 条线性 100→140（均值≈120）、末日 140 > 120×1.03=123.6 → BULL=2；
    键一半为 str、一半为 date。旧实现 mixed 键抛 TypeError 被吞成 return 1，本用例红。
    """
    dates = [(date(2025, 1, 1) + timedelta(days=i)).isoformat() for i in range(250)]
    closes = {}
    for i, d in enumerate(dates):
        val = 100.0 + i * (40.0 / 249.0)
        closes[date.fromisoformat(d) if i % 2 else d] = val
    assert mr.compute_regime(closes, dates[-1]) == 2


def test_insufficient_warning_mentions_trade_date(caplog):
    """告警文案必须能被定位到具体判定日。"""
    mr._WARNED.clear()
    with caplog.at_level(logging.WARNING, logger=mr.__name__):
        mr.compute_regime({"2025-01-02": 100.0}, "2025-01-03")
    assert "2025-01-03" in caplog.text


def test_span_margin_250_weekdays_does_not_warn(caplog):
    """250 个工作日跨约 349 自然日（< 400 上限），不得误报缺日。"""
    mr._WARNED.clear()
    dates = []
    cur = date(2025, 1, 6)
    while len(dates) < 250:
        if cur.weekday() < 5:
            dates.append(cur.isoformat())
        cur += timedelta(days=1)
    span = (date.fromisoformat(dates[-1]) - date.fromisoformat(dates[0])).days
    assert 340 < span < 400, span
    with caplog.at_level(logging.WARNING, logger=mr.__name__):
        mr.compute_regime({d: 100.0 for d in dates}, dates[-1])
    assert "行情疑似缺日" not in caplog.text


def test_span_over_limit_warns(caplog):
    """250 条跨 >400 自然日须报缺日（本例约 420 天）。"""
    mr._WARNED.clear()
    dates = [(date(2025, 1, 1) + timedelta(days=round(i * 1.69))).isoformat() for i in range(250)]
    span = (date.fromisoformat(dates[-1]) - date.fromisoformat(dates[0])).days
    assert span > 400, span
    with caplog.at_level(logging.WARNING, logger=mr.__name__):
        mr.compute_regime({d: 100.0 for d in dates}, dates[-1])
    assert "行情疑似缺日" in caplog.text


# ── 4. breadth_to_regime 仍未接线 ───────────────────────────


def test_breadth_to_regime_has_no_execution_caller():
    """执行路径 0 调用方（只有定义、docstring 与测试引用）。"""
    import subprocess
    from pathlib import Path

    qs = Path(__file__).resolve().parents[3]
    out = subprocess.run(
        ["git", "grep", "-n", "breadth_to_regime", "--", "*.py"],
        cwd=str(qs),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    hits = [ln for ln in (out.stdout or "").splitlines() if ln.strip()]
    executing = [
        ln
        for ln in hits
        if "shared/market_regime.py" not in ln and "tests/" not in ln
    ]
    assert executing == [], executing
