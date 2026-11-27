"""组合权重口径的**唯一定义处**（17 号 §8-1 组合公共化 / T6-2）。

## 为什么有这个模块

2026-11 审计发现「默认组合权重」在仓库里存在 **5 份互相独立的手写副本**，
其中两份还是**互相矛盾**的两套口径：

| 副本 | 口径 | 值 |
|:---|:---|:---|
| `modules/strategy/engines/capital_allocator.py` 类常量 | legacy 命名（etf_bottom/stock_low_high） | 0.8/0.5/0.2 |
| `scripts/ops/setup_composite.py` | legacy 命名（同上，字符串键） | 0.8/0.5/0.2 |
| `modules/backtest/services/backtest_service.py` | 按角色（防守/进攻） | 0.9/0.2/0.0 |
| `modules/strategy/services/composite_service.py` | 按角色（同上） | 0.9/0.2/0.0 |
| `scripts/ops/add_strategy_to_composite.py` | 加成员时的权重重缩放逻辑 | 与 composite_service 重复实现 |

更糟的是两份「按角色」实现**行为不一致**，而且都有同一处缺陷：
`alloc[defense_ids[0]] = ...` 只给**第一个**同角色成员写权重，其余成员在查表时
拿到 `0.0`（`CapitalAllocator._compute_allocation` 对缺失 key 显式置 0），
即**多成员同角色的组合里，排在后面的策略永远分不到钱**。

本模块把两套口径收敛为**两个具名常量** + 三个纯函数，所有消费方只引用这里：

- `LEGACY_TWO_MEMBER_ALLOCATION`：历史两成员口径（仅 `setup_composite` 一次性脚本
  与 `CapitalAllocator.REGIME_BASE_ALLOCATION` 的兜底常量用）。**不用于任何新流程。**
- `ROLE_WEIGHTS`：按角色（防守/进攻）的现行口径，回测与实盘组合共用。
- `build_default_allocation` / `default_allocator_params` / `scale_in_member`：
  默认权重装配与「加成员后重缩放」，两个 service 与 ops 脚本共用同一份实现。

> 口径取值本身（0.9/0.2/0.0）是 2026-08 的既有决策（熊市 7.1 走年线门空仓 → 防守 90%），
> 本模块**不改数值**，只把"同一个数只写一遍、同一条规则只实现一遍"落地。
"""

from __future__ import annotations

import math
from typing import Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

# =============================================================================
# 口径一：legacy 两成员（历史，不再用于新流程）
# =============================================================================

LEGACY_TWO_MEMBER_ALLOCATION: Dict[str, Dict[str, float]] = {
    "0": {"etf_bottom": 0.8, "stock_low_high": 0.2},  # BEAR:  防御为主
    "1": {"etf_bottom": 0.5, "stock_low_high": 0.5},  # RANGE: 均衡
    "2": {"etf_bottom": 0.2, "stock_low_high": 0.8},  # BULL:  进攻为主
}

# =============================================================================
# 口径二：按角色（现行，回测与实盘组合共用）
# =============================================================================

#: regime → (防守总权重, 进攻总权重)。0=BEAR / 1=RANGE / 2=BULL。
ROLE_WEIGHTS: Dict[int, Tuple[float, float]] = {
    0: (0.9, 0.1),
    1: (0.2, 0.8),
    2: (0.0, 1.0),
}

#: 判定"防守策略"的类名/名称关键词（两处 `_is_defense_strategy` 原本各写一份）。
DEFENSE_MARKERS: Tuple[str, ...] = ("Bottom", "bottom", "防守", "底部")

#: 组合 allocator_config 里的风险平价默认参数（两个 service 原本各写一份）。
DEFAULT_RP_PARAMS: Dict[str, object] = {
    "risk_parity_enabled": False,
    "rp_blend_strength": 0.3,
    "rp_rebalance_freq": "monthly",
}

_ROUND = 4


def looks_defensive(class_name: Optional[str], name: Optional[str]) -> bool:
    """按类名 / 策略名判定是否防守策略（关键词见 `DEFENSE_MARKERS`）。"""
    marker = "{} {}".format(class_name or "", name or "")
    return any(k in marker for k in DEFENSE_MARKERS)


def split_by_role(
    members: Iterable[Tuple[str, bool]],
) -> Tuple[List[str], List[str]]:
    """把 `(allocator_id, is_defense)` 列表拆成 (防守 ids, 进攻 ids)，保持输入顺序。"""
    defense: List[str] = []
    attack: List[str] = []
    for allocator_id, is_defense in members:
        (defense if is_defense else attack).append(allocator_id)
    return defense, attack


def build_default_allocation(
    defense_ids: Sequence[str],
    attack_ids: Sequence[str],
) -> Dict[int, Dict[str, float]]:
    """按角色生成 `REGIME_BASE_ALLOCATION`（键为 int regime）。

    **同角色多成员均分该角色总权重**（修复 T6-2 前"只给第一个成员"的缺陷），
    该角色为空时由另一角色吃满。

    数值按 4 位四舍五入，**每个 regime 内权重总和的误差 ≤ 2e-4**（不是"恰为 1.0"）：
    3 防 3 攻的 RANGE 名义和为 1.0002，下游 `CapitalAllocator._normalize_and_clamp`
    会再归一到 1.0，故功能无影响，但写进 DB 的 config 之和可能与 1 差万分之二。
    """
    allocation: Dict[int, Dict[str, float]] = {}
    for regime, (defense_w, attack_w) in ROLE_WEIGHTS.items():
        alloc: Dict[str, float] = {}
        if defense_ids:
            each = round(defense_w / len(defense_ids), _ROUND)
            for aid in defense_ids:
                alloc[aid] = each
        if attack_ids:
            each = round(attack_w / len(attack_ids), _ROUND)
            for aid in attack_ids:
                alloc[aid] = each
        allocation[regime] = alloc
    return allocation


def default_allocator_params(
    defense_ids: Sequence[str],
    attack_ids: Sequence[str],
) -> Dict[str, object]:
    """`create_group` / 组合回测 的默认 allocator_params（权重 + 风险平价默认值）。"""
    params: Dict[str, object] = {"REGIME_BASE_ALLOCATION": build_default_allocation(defense_ids, attack_ids)}
    params.update(DEFAULT_RP_PARAMS)
    return params


# =============================================================================
# 加成员：权重重缩放（原先在 composite_service 与 ops 脚本里各实现一份）
# =============================================================================


def _as_weight(value: object, label: str) -> float:
    """把单个权重转成 float（bool / 字符串 / 非有限 / 越界 → `ValueError`）。

    允许 `int`（含 `Decimal`）与 `float`；**拒绝 `str`**——`"0.5"` 曾被 `float()` 悄悄接受，
    与"非数值抛 ValueError"的口径不符（D5）。
    """
    if isinstance(value, (bool, str)):
        raise ValueError(f"{label} 必须是数值，收到 {value!r}")
    try:
        num = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label} 必须是数值，收到 {value!r}") from exc
    if not math.isfinite(num) or num < 0.0 or num > 1.0:
        raise ValueError(f"{label} 必须在 [0, 1] 内，收到 {value!r}")
    return num


def scale_in_member(
    base: Optional[Mapping[str, Mapping[str, object]]],
    allocator_id: str,
    weights: Tuple[object, object, object],
) -> Dict[str, Dict[str, float]]:
    """把新成员按 `weights=(w0,w1,w2)` 并入已有 `REGIME_BASE_ALLOCATION`。

    规则（与既有实现等价，但修掉 ops 脚本的 KeyError 与 float 转换缺陷）：
    - 逐 regime 处理；旧权重总和 > 0 且 `旧总和 + 新权重 > 1` 时，把旧成员**整体等比缩放**
      到 `1 - 新权重`；
    - 否则保持旧成员不动，仅追加新成员；
    - `regime` 键统一为字符串（DB JSON 的既有形状）；
    - 入参不合法（非数值 / 越界 / bool）→ `ValueError`，不静默。
    """
    if not allocator_id:
        raise ValueError("allocator_id 不能为空")
    if len(weights) != 3:
        raise ValueError(f"weights 必须是 3 元组 (w0, w1, w2)，收到长度 {len(weights)}")
    w0 = _as_weight(weights[0], "w0")
    w1 = _as_weight(weights[1], "w1")
    w2 = _as_weight(weights[2], "w2")
    new_weights = {"0": w0, "1": w1, "2": w2}

    result: Dict[str, Dict[str, float]] = {}
    for regime_key, old_map in (base or {}).items():
        result[str(regime_key)] = {
            str(k): float(v) for k, v in dict(old_map or {}).items()
        }

    for regime in ("0", "1", "2"):
        old_map = dict(result.get(regime) or {})
        old_total = sum(float(v) for v in old_map.values())
        new_w = new_weights[regime]
        if old_total > 0 and (old_total + new_w) > 1.0:
            scale = (1.0 - new_w) / old_total
            old_map = {k: round(float(v) * scale, _ROUND) for k, v in old_map.items()}
        old_map[allocator_id] = new_w
        result[regime] = old_map
    return result


def total_weight(allocation: Mapping[object, Mapping[str, object]], regime: int) -> float:
    """某 regime 下的权重总和（供测试与巡检用）。

    ⚠ 要求同一 regime 内 `allocator_id` 唯一：`build_default_allocation` 用 allocator_id 作键，
    重复 id（如 UI 传来的字面 `'defense'`）会被折叠成一个键，此时本函数只统计折叠后的值。
    """
    alloc = (allocation.get(regime) or allocation.get(str(regime)) or {})  # type: ignore[arg-type]
    return round(sum(float(v) for v in dict(alloc).values()), _ROUND)
