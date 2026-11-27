# -*- coding: utf-8 -*-
"""统一市场 regime 判定（单一可信源）。

策略择时、组合资金分配、回测 CapitalAllocator、组合实盘 regime 判定四处
统一调用本模块，口径一致：CSI500 收盘 vs MA250 ±band 带。

与 ``market_state_daily.regime`` 的关系（17 号 §8-4）：
    后者由 ``modules/data/services/market_state_classifier.py``（沪深300 的
    MA20/MA60/slope20）产出，**仅供展示与 ETF 因子输入**，不参与资金分配与
    策略择时；资金分配与策略择时一律走本模块 ``compute_regime``。
"""

import logging
from typing import Dict, Final, Union

logger = logging.getLogger(__name__)

#: CSI500 vs MA250 的默认偏离带宽（±3%）。
#:
#: 全系统唯一来源（2026-11-26 收敛）：策略择时、组合资金分配、回测 CapitalAllocator、
#: 组合实盘 regime 判定四处一律引用本常量，禁止再各写一份字面量。
#: 历史教训：`capital_allocator` 曾写 0.0（二元门）、`bottom_strategy` 兜底写 0.01，
#: 与声明口径 0.03 分叉，导致同一交易日组合层与策略层判定不同 regime。
REGIME_GATE_BAND: Final[float] = 0.03

#: 末 250 条记录允许跨越的自然日上限（250 个交易日约 350–365 自然日）。
#: 超过此值说明调用方传入的行情缺日，MA250 实际覆盖已 >250 个交易日（口径漂移）。
REGIME_WARN_SPAN_DAYS: Final[int] = 400

#: 告警去重：按原因只打一次，避免日终/回测逐日刷屏。
_WARNED: set = set()


def _warn_once(reason: str, msg: str, *args) -> None:
    """同进程同原因只告警一次（17 号 §8-4「缺日/数据不足不得静默」）。"""
    if reason in _WARNED:
        return
    _WARNED.add(reason)
    logger.warning(msg, *args)


def _key(d) -> str:
    return str(d)[:10]


def compute_regime(
    csi500_closes: Dict[Union[str, object], float],
    trade_date,
    band: float = REGIME_GATE_BAND,
) -> int:
    """CSI500 收盘 vs MA250 ±band 判定市场 regime（资金分配/策略择时的唯一入口）。

    与 ``market_state_daily.regime`` 的关系（17 号 §8-4）：后者由
    ``modules/data/services/market_state_classifier.py``（沪深300 MA20/MA60/slope20）
    产出，**仅供展示与 ETF 因子输入**，不参与资金分配与策略择时。

    参数:
        csi500_closes: {trade_date: close}，日期键接受 "YYYY-MM-DD" 字符串或 date 对象
        trade_date: 判定日（"YYYY-MM-DD" 字符串或 date 对象）
        band: 偏离阈值（±3% 回测验证最优）

    返回:
        0 = BEAR（熊市，CSI500 < MA250×(1-band)）
        1 = RANGE（震荡）
        2 = BULL（牛市，CSI500 > MA250×(1+band)）

    数据不足 250 日 → RANGE=1 并打 WARNING；末 250 条记录跨越自然日
    超过 ``REGIME_WARN_SPAN_DAYS`` → 视为缺日并打 WARNING（判定结果不变）。
    """

    trade_key = _key(trade_date)
    try:
        dates = sorted((d for d in csi500_closes if _key(d) <= trade_key), key=_key)
    except (TypeError, ValueError):
        return 1

    if len(dates) < 250:
        _warn_once(
            "insufficient",
            "regime 判定数据不足：%s 只有 %d 条 CSI500 收盘（需 250 条），"
            "本次按 RANGE=1 处理（均线口径不成立）",
            trade_key,
            len(dates),
        )
        return 1

    window = dates[-250:]
    try:
        from datetime import date as _date

        _span = (
            _date.fromisoformat(_key(window[-1]))
            - _date.fromisoformat(_key(window[0]))
        ).days
    except (TypeError, ValueError):
        _span = None

    if _span is not None and _span > REGIME_WARN_SPAN_DAYS:
        _warn_once(
            "gap",
            "regime 判定行情疑似缺日：%s 末 250 条记录跨越 %d 自然日（上限 %d），"
            "MA250 实际覆盖与 250 个交易日不等，请检查 index_daily(000905.SH) 回填",
            trade_key,
            _span,
            REGIME_WARN_SPAN_DAYS,
        )

    closes = [float(csi500_closes[d]) for d in window]
    ma250 = sum(closes) / len(closes)
    close = closes[-1]

    if close < ma250 * (1 - band):
        return 0
    if close > ma250 * (1 + band):
        return 2
    return 1


def breadth_to_regime(
    breadth,
    bear_threshold: float = 30.0,
    bull_threshold: float = 60.0,
) -> int:
    """市场宽度（全市场站上 MA250 比例，0~100）→ regime。

    替代 CSI500 年线门（单一中盘指数无法代表全市场动量票，错配致 54% 回撤）。
    市场宽度直接反映「策略实际交易的全市场股票」的整体状态。

    ⚠ 当前**未接线**（全仓 0 调用方）：接线等于更换 regime 标准，须完整回测后
    另立 REQ（T6-1.1）。保留本函数是为了让 54% 回撤的备选口径不丢失。

    参数:
        breadth: 0~100 的站上 MA250 比例（market_state_daily.above_ma250_pct）
        bear_threshold: 低于此值 → 熊市(0)
        bull_threshold: 高于此值 → 牛市(2)

    返回:
        0 = BEAR（普跌，空仓）
        1 = RANGE（震荡，半仓/等待）
        2 = BULL（普涨，满仓）
    breadth 缺失/None → RANGE=1。
    """
    if breadth is None:
        return 1
    try:
        b = float(breadth)
    except (TypeError, ValueError):
        return 1
    if b < bear_threshold:
        return 0
    if b > bull_threshold:
        return 2
    return 1
