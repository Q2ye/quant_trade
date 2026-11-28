"""T5-3（17 号 §3-2 / §3-4）训练侧前视与依赖声明守卫。"""

from __future__ import annotations

from datetime import date

import numpy as np
import pandas as pd
import pytest

from modules.strategy.services import training_service as ts


def _frame() -> pd.DataFrame:
    """两段连续日期，train 段末尾缺值、val 段首日有值（bfill 会用上 val 的值）。"""
    rows = []
    dates = [date(2024, 1, d) for d in (2, 3, 4)] + [date(2024, 2, 1), date(2024, 2, 2)]
    values = [np.nan, 5.0, np.nan, 99.0, 7.0]
    for d, v in zip(dates, values):
        rows.append({"ts_code": "510050.SH", "trade_date": d, "f1": v})
    return pd.DataFrame(rows)


def test_impute_never_backfills_across_split() -> None:
    frame = _frame()
    masks = ts._split_masks(frame["trade_date"], frame["trade_date"], date(2024, 1, 31), date(2024, 2, 29))
    parts, _medians = ts._impute_within_splits(frame, masks, ["f1"])

    train_vals = parts["train"]["f1"].tolist()
    # 训练段首日 NaN 只能被中位数补（训练段中位 = 5.0），绝不能变成 val 段的 99
    assert 99.0 not in train_vals
    assert train_vals[0] == 5.0
    # 训练段内部 ffill 生效：2024-01-04 的 NaN 沿用 2024-01-03 的 5.0
    assert train_vals[2] == 5.0
    # val 段保持自身数值，不被训练段覆盖
    assert parts["val"]["f1"].tolist() == [99.0, 7.0]


def test_impute_does_not_backfill_inside_split() -> None:
    """段内也不许 bfill：首段前两个缺失只能由中位数补，不能取后面的 10/20。"""
    frame = pd.DataFrame(
        {
            "ts_code": ["510050.SH"] * 4,
            "trade_date": [date(2024, 1, d) for d in (2, 3, 4, 5)],
            "f1": [np.nan, np.nan, 10.0, 20.0],
        }
    )
    masks = ts._split_masks(frame["trade_date"], frame["trade_date"], date(2024, 1, 31), date(2024, 2, 29))
    parts, _medians = ts._impute_within_splits(frame, masks, ["f1"])

    assert parts["train"]["f1"].tolist() == [15.0, 15.0, 10.0, 20.0]


def test_imputed_value_comes_from_train_median_not_global() -> None:
    """B3：断言"填进去的值"来自训练段，而不是事后补算的中位数（后者无牙）。"""
    frame = pd.DataFrame(
        {
            "ts_code": ["510050.SH"] * 4,
            "trade_date": [date(2024, 1, d) for d in (2, 3, 4, 5)],
            "f1": [np.nan, 10.0, 10.0, 100.0],
        }
    )
    masks = ts._split_masks(frame["trade_date"], frame["trade_date"], date(2024, 1, 10), date(2024, 2, 29))
    parts, _medians = ts._impute_within_splits(frame, masks, ["f1"])

    # 训练段 [10, 10, 100] 中位数 = 10；若误用三段拼接的全量中位数（10 与 100 -> 55），
    # 首行会被填成 55 —— 这里必须看到 10。
    assert parts["train"]["f1"].tolist() == [10.0, 10.0, 10.0, 100.0]


def test_split_masks_exclude_boundary_crossing_labels() -> None:
    trade_dates = pd.Series(pd.to_datetime([date(2024, 1, 30), date(2024, 1, 30), date(2024, 2, 5)]))
    label_ends = pd.Series(pd.to_datetime([date(2024, 1, 30), date(2024, 2, 6), date(2024, 2, 20)]))
    masks = ts._split_masks(trade_dates, label_ends, date(2024, 1, 31), date(2024, 2, 10))

    # 第 2 行样本日在 train 段，但标签窗口伸进 val 段 -> 不得进训练
    assert masks["train"].tolist() == [True, False, False]
    # 第 3 行标签窗口伸到 val_end 之后 -> val 也不收（窗口跨段一律剔除）
    assert masks["val"].tolist() == [False, False, False]
    assert masks["test"].tolist() == [False, False, False]


def test_split_masks_val_requires_window_inside_val() -> None:
    trade_dates = pd.Series(pd.to_datetime([date(2024, 2, 6)]))
    label_ends = pd.Series(pd.to_datetime([date(2024, 2, 20)]))
    masks = ts._split_masks(trade_dates, label_ends, date(2024, 1, 31), date(2024, 2, 10))
    assert masks["val"].tolist() == [False]


def test_load_labels_returns_label_end_date() -> None:
    import asyncio

    rows = []
    for i, d in enumerate([date(2024, 1, d) for d in range(2, 20)]):
        rows.append({"ts_code": "510050.SH", "trade_date": d, "high": 100 + i, "low": 99 + i, "close": 99.5 + i})

    class _Conn:
        async def fetch(self, *a, **k):
            return rows

    svc = ts.TrainingService.__new__(ts.TrainingService)

    labels = asyncio.new_event_loop().run_until_complete(
        svc.load_labels(_Conn(), ["510050.SH"], 5, 0.03, -0.05, date(2024, 1, 1), date(2024, 1, 31))
    )
    assert "label_end_date" in labels.columns
    assert labels.iloc[0]["label_end_date"] == rows[0 + 5]["trade_date"]  # i=0 用到 iloc[0+5]
    assert labels["label_end_date"].notna().all()


def test_run_imputes_after_split_and_has_no_bfill() -> None:
    import inspect

    src = inspect.getsource(ts.TrainingService.run)
    assert "bfill" not in src, "run() 不得再出现 bfill（未来值回填）"
    assert "_impute_within_splits(" in src
    assert "_split_masks(" in src
    assert src.index("_split_masks(") < src.index("_impute_within_splits(")


def test_empty_train_segment_raises() -> None:
    """B9：训练段为空时必须报错，而不是静默产出全 NaN 特征。"""
    frame = _frame()
    masks = {k: pd.Series([False] * len(frame)) for k in ("train", "val", "test")}
    masks["test"] = pd.Series([True] * len(frame))
    with pytest.raises(ValueError, match="训练段为空"):
        ts._impute_within_splits(frame, masks, ["f1"])


def test_no_bfill_call_anywhere_in_module() -> None:
    """全模块 AST 检查：任何 `xxx.bfill()` 调用都不允许（docstring 里的历史描述不算）。"""
    import ast
    import inspect
    import textwrap

    tree = ast.parse(textwrap.dedent(inspect.getsource(ts)))
    hits = [
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "bfill"
    ]
    assert hits == [], f"模块内仍有 bfill 调用: 行 {hits}"


def test_ml_dependencies_declared() -> None:
    from pathlib import Path

    try:
        import tomllib  # noqa: PLC0415  (py>=3.11)
    except ModuleNotFoundError:  # B7：pyproject 声明支持 >=3.8
        tomllib = pytest.importorskip("tomli")

    root = Path(ts.__file__).resolve().parents[3]
    data = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    deps = " ".join(data["project"]["dependencies"]).lower()
    for name in ("lightgbm", "scikit-learn", "joblib"):
        assert name in deps, f"pyproject.toml 缺少依赖声明: {name}"
