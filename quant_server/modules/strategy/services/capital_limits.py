# -*- coding: utf-8 -*-
"""S1 小资金实盘的资金上限（06 标准 §三）。

规范原文：S1 阶段「资金 ≤ 目标仓位的 20–30%，≥ 1 个月」。

**目标仓位从哪来（口径定案，2026-11-27）**：系统没有 ``target_position`` 列，且
"账户总资产"不是目标仓位（历史上 2 万本金账户对应"目标仓位 30 万"的 S1 实例，
用账户口径会把上限压到它的 1/15 —— 见 REQ-20261127-t25-s1-capital 05 的 F1）。
故口径定为**声明式**：策略在 ``strategy_parameters`` 里声明
``target_capital``（元），上限 = ``target_capital × 比例``。

- 未声明 ``target_capital`` → **不钳制**，只返回告警（让既有实例行为不变，直到明确申报）。
- 比例默认 **30%**（06 给出的 20–30% 区间上界），env ``ADMISSION_S1_CAPITAL_RATIO``
  可调低；**环境变量不能高于 30%**（不得放宽标准）；非法值按 **20%**（区间下界）处理，
  即解析失败时取更严格的一侧。

本模块只有纯函数：不读库、无日志副作用，便于单测。
"""
from __future__ import annotations

import math
import os
from typing import List, Optional, Tuple

S1_CAPITAL_RATIO_ENV = "ADMISSION_S1_CAPITAL_RATIO"
S1_CAPITAL_RATIO_DEFAULT = 0.30
S1_CAPITAL_RATIO_MIN = 0.05
S1_CAPITAL_RATIO_MAX = 0.30
S1_CAPITAL_RATIO_FALLBACK = 0.20  # 非法/非正 env → 取 06 区间下界（更严格）

TARGET_CAPITAL_PARAM = "target_capital"


def s1_capital_ratio() -> float:
    """S1 资金上限比例（相对声明式目标仓位），默认 0.30。

    - 未设置/空串 → :data:`S1_CAPITAL_RATIO_DEFAULT`
    - 非法数字、非正数、NaN → :data:`S1_CAPITAL_RATIO_FALLBACK`（0.20，更严格）
    - 超出 ``[MIN, MAX]`` → 双向夹紧（不得放宽到 30% 以上）
    """
    raw = os.getenv(S1_CAPITAL_RATIO_ENV)
    if raw is None or not str(raw).strip():
        return S1_CAPITAL_RATIO_DEFAULT
    try:
        value = float(str(raw).strip())
    except (TypeError, ValueError):
        return S1_CAPITAL_RATIO_FALLBACK
    if not math.isfinite(value) or value <= 0:
        return S1_CAPITAL_RATIO_FALLBACK
    return max(S1_CAPITAL_RATIO_MIN, min(S1_CAPITAL_RATIO_MAX, value))


def clamp_s1_capital(
    requested: float,
    target_capital: float,
    *,
    ratio: Optional[float] = None,
) -> Tuple[float, List[str]]:
    """把请求资金钳制到 S1 上限（= 目标仓位 × 比例）之内。

    Args:
        requested: 调用方请求的启动/同步资金。
        target_capital: 策略声明的目标仓位（``strategy_parameters.target_capital``）。
        ratio: 比例覆盖（测试用）；缺省读 :func:`s1_capital_ratio`。

    Returns:
        ``(生效资金, warnings)``。未声明目标仓位（``<=0``/非有限）时**不钳制**并告警
        —— S1 上限是风险约束而非启动前置条件。
    """
    effective_ratio = s1_capital_ratio() if ratio is None else float(ratio)
    requested = float(requested)
    target = float(target_capital or 0)

    if not math.isfinite(target) or target <= 0:
        return requested, [
            f"S1 资金上限未校验：未声明目标仓位（strategy_parameters.{TARGET_CAPITAL_PARAM}）"
        ]
    if not math.isfinite(requested):
        return requested, ["S1 资金上限未校验：请求资金非有限值"]

    cap = target * effective_ratio
    if cap <= 0:
        return requested, ["S1 资金上限未校验：目标仓位过低"]
    if requested <= cap:
        return requested, []

    warning = (
        f"S1 资金上限 {cap:.0f}（目标仓位 {target:.0f} × {effective_ratio:.0%}），"
        f"请求 {requested:.0f} 已钳制"
    )
    return cap, [warning]
