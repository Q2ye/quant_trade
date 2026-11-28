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


def _load_toml_reader():
    """返回能解析 TOML 的模块；两者都拿不到时**失败**（不 skip）。

    pyproject 声明 `requires-python = ">=3.8"`，而 `tomllib` 只有 3.11+ 才有；
    3.8–3.10 由 dev extra 的 `tomli` 条件依赖兜底。缺依赖说明环境不满足本仓库
    声明的 dev 依赖，应失败而不是静默跳过（skip 会让「ML 依赖守卫」在低版本上消失）。
    """
    import importlib

    for name in ("tomllib", "tomli"):
        try:
            return importlib.import_module(name)
        # importlib 对 sys.modules[name] 为 None 抛 ModuleNotFoundError（ImportError 子类）；
        # 真实 `import tomli` 缺子依赖时抛的是 ImportError，故捕父类。
        except ImportError:
            continue
    raise AssertionError(
        "缺少 TOML 解析器：pip install tomli（Python < 3.11 必需，"
        "已由 pyproject.toml 的 dev extra 声明）"
    )


def test_ml_dependencies_declared() -> None:
    from pathlib import Path

    toml = _load_toml_reader()

    root = Path(ts.__file__).resolve().parents[3]
    data = toml.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    deps = " ".join(data["project"]["dependencies"]).lower()
    for name in ("lightgbm", "scikit-learn", "joblib"):
        assert name in deps, f"pyproject.toml 缺少依赖声明: {name}"


def test_toml_reader_does_not_skip_or_return_none() -> None:
    """AC-3b：实现不得用 `importorskip` 或静默返回 None。

    行为测试本身抓不到「退回 importorskip」——那会让用例变成 skip（rc=0、绿），
    也就是本条 TASK 要修掉的原始缺陷。所以再锁一次实现源码。
    """
    import ast as _ast
    import inspect
    import textwrap

    import re as _re

    src = inspect.getsource(_load_toml_reader)
    assert "importorskip" not in src, src
    assert "pytest.skip" not in src, src
    assert "SkipTest" not in src and "Skipped" not in src, src
    assert "AssertionError" in src, src
    # 不得出现 `return None`
    assert not _re.search(r"return\s+None", src), src

    # 子串检查对「删掉兜底」没有咬合力（"tomli" 是 "tomllib" 的子串，docstring 也含 tomli），
    # 所以用 AST 锁 for 循环的候选元组字面量与顺序。
    tree = _ast.parse(textwrap.dedent(src))
    loops = [n for n in _ast.walk(tree) if isinstance(n, _ast.For)]
    assert len(loops) == 1, f"期望恰好 1 个 for 循环，实际 {len(loops)}"
    it = loops[0].iter
    assert isinstance(it, _ast.Tuple), _ast.dump(it)
    names = [e.value for e in it.elts if isinstance(e, _ast.Constant)]
    assert names == ["tomllib", "tomli"], names


def test_missing_toml_reader_fails_loudly(monkeypatch) -> None:
    """AC-3：tomllib/tomli 都不可用时必须**失败**并给出安装提示（不得 skip）。"""
    import sys

    monkeypatch.setitem(sys.modules, "tomllib", None)
    monkeypatch.setitem(sys.modules, "tomli", None)

    with pytest.raises(AssertionError, match="pip install tomli"):
        _load_toml_reader()


def test_pyproject_declares_toml_fallback() -> None:
    """AC-4：`requires-python >=3.x` 与 tomli 条件依赖必须同时存在。"""
    from pathlib import Path

    toml = _load_toml_reader()
    root = Path(ts.__file__).resolve().parents[3]
    data = toml.loads((root / "pyproject.toml").read_text(encoding="utf-8"))

    project = data["project"]
    assert str(project["requires-python"]).startswith(">="), project["requires-python"]

    runtime = project["dependencies"]
    assert not [dep for dep in runtime if "tomli" in dep.lower()], runtime  # 只进 dev extra

    dev = project["optional-dependencies"]["dev"]
    fallbacks = [dep for dep in dev if "tomli" in dep and 'python_version < "3.11"' in dep]
    assert len(fallbacks) == 1, dev


def test_reader_falls_back_to_tomli_when_tomllib_missing(monkeypatch) -> None:
    """3.8–3.10 路径：tomllib 不可用时必须用 tomli（而不是直接失败）。"""
    import sys
    import types

    fake = types.ModuleType("tomli")
    fake.loads = lambda text: {"via": "tomli", "text": text}  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "tomllib", None)
    monkeypatch.setitem(sys.modules, "tomli", fake)

    reader = _load_toml_reader()
    assert reader is fake
    assert reader.loads("a = 1") == {"via": "tomli", "text": "a = 1"}
