# -*- coding: utf-8 -*-
"""ETF 底部模型：标签契约（三分类）与概率提取约定。

背景（2026-11-27，T4-5）：
    `training_service.load_labels` 一直按三分类构造标签——
        2 = 高质量底（未来 N 日反弹 >= X% 且最大跌幅 >= Y）
        1 = 低质量底（反弹 >= X% 但没扛住深跌）
        0 = 不是底
    但训练前被 `y = (target >= 1)` 压回二分类，导致"高质量 vs 低质量"对模型不可见，
    且产物写的是 `label_type="binary_merged"`，与 docstring 口径不一致。

本模块把"标签语义 + 正类概率"抽成唯一契约，训练侧与策略侧都从这里取，
避免再次出现"训练二分类、消费侧取 [:,1]、docstring 三分类"的三套口径。

约定：
    * 正类 = 高质量底（class 2）。策略只应买"高质量底"，因此阈值寻优、
      胜率、AUC 的二元版本都以 `target == 2` 为正样本。
    * 兼容旧工件：`predict_proba` 输出 2 列时按二分类处理（取 `[:, 1]`），
      输出 >=3 列时取 `[:, 2]`（多分类下 class 2 的概率）。
"""

from __future__ import annotations

from typing import Any, Dict, Iterable

import numpy as np

#: 标签类别
LABEL_NOT_BOTTOM = 0
LABEL_LOW_QUALITY_BOTTOM = 1
LABEL_QUALITY_BOTTOM = 2

#: 正类（策略买入目标）
POSITIVE_CLASS = LABEL_QUALITY_BOTTOM

#: 产物里的 label_type 标记
LABEL_TYPE_TERNARY = "ternary"

#: 三分类标签的语义说明（写入产物，便于事后核对）
LABEL_SEMANTICS: Dict[int, str] = {
    LABEL_NOT_BOTTOM: "不是底：未来N日反弹未达X%",
    LABEL_LOW_QUALITY_BOTTOM: "低质量底：反弹达X%但期间跌幅超过|Y|（扛了深跌，买入体验差）",
    LABEL_QUALITY_BOTTOM: "高质量底：反弹达X%且期间跌幅未超过|Y|（浅回撤，买入体验好）",
}


def build_targets(frame: Any) -> np.ndarray:
    """从合并后的 DataFrame/Series 取三分类标签（int64 数组）。

    参数必须是含 `target` 列的 DataFrame，或直接传 target 序列。
    上游 `load_labels` 已保证 target ∈ {0,1,2}；这里再做一次范围校验，
    防止未来有人把二分标签偷偷塞进来而不被发现。
    """
    if hasattr(frame, "columns"):
        if "target" not in frame.columns:
            raise ValueError("build_targets 需要含 target 列的数据（或直接传 target 序列）")
        raw = frame["target"].to_numpy()
    else:
        raw = np.asarray(frame)

    # 先校验整数性：1.9 若被 astype(int) 截成 1 会静默通过
    as_float = raw.astype(float)
    if not np.all(np.isfinite(as_float)) or not np.all(as_float == np.floor(as_float)):
        raise ValueError("标签必须为整数取值 {0,1,2}，输入含小数或非有限值")
    y = as_float.astype(int)
    unknown = sorted(set(np.unique(y).tolist()) - {0, 1, 2})
    if unknown:
        raise ValueError(f"标签出现未定义的类别 {unknown}，期望 {{0,1,2}}")
    return y


def label_distribution(y: Iterable[int]) -> Dict[str, Any]:
    """标签分布（计数 + 占比），写入 summary / 产物 metadata，证明第三类存在。"""
    arr = np.asarray(list(y), dtype=int)
    total = int(arr.size)
    counts = {int(k): int((arr == k).sum()) for k in (0, 1, 2)}
    shares = {int(k): (counts[k] / total if total else 0.0) for k in counts}
    return {
        "counts": counts,
        "shares": shares,
        "total": total,
        "positive_class": POSITIVE_CLASS,
        "semantics": LABEL_SEMANTICS,
    }


def positive_probability(proba: Any) -> np.ndarray:
    """把 `predict_proba` 输出收敛成"高质量底"的一维概率。

    * 2 列（旧二分类工件）→ 取 `[:, 1]`
    * >=3 列（三分类及以上）→ 取 `[:, POSITIVE_CLASS]`
    其余形状直接报错，避免静默取错列（历史上 `[0, 1]` 硬编码就是这类问题）。
    """
    arr = np.asarray(proba, dtype=float)
    if arr.ndim == 1:
        return arr
    if arr.shape[1] == 2:
        return arr[:, 1]
    if arr.shape[1] > 2:
        return arr[:, POSITIVE_CLASS]
    raise ValueError(f"predict_proba 输出形状异常: {arr.shape}")


def label_type_of(proba_columns: int) -> str:
    """按概率列数反推标签契约名，用于日志/断言（旧工件返回 binary_merged）。"""
    return LABEL_TYPE_TERNARY if int(proba_columns) > 2 else "binary_merged"
