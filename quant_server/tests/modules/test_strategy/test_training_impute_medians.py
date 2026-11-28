# -*- coding: utf-8 -*-
"""T5-3.3 训练/推理填充口径对齐（AC-1~AC-8）。

训练侧：`_impute_within_splits` 用**训练段中位数**填充，且中位数以原始量纲随工件下发
（`build_training_artifact(..., impute_medians=...)`）。
推理侧：`LightGBMBottomStrategy._predict` 优先用工件中位数填充缺失（在标准化之前），
旧工件无该键时退回 0.0（改动前行为）并只提示一次。
"""

import datetime as _dt
import importlib.util
import io
import os
from types import SimpleNamespace

import numpy as np
import pandas as pd

import modules.strategy.services.training_service as ts

_STRATEGY_PATH = os.path.abspath(
    os.path.join(
        os.path.dirname(__file__),
        "..",
        "..",
        "..",
        "modules",
        "strategy",
        "strategies",
        "etf",
        "bottom_strategy.py",
    )
)
_SCRIPT_PATH = os.path.abspath(
    os.path.join(
        os.path.dirname(__file__),
        "..",
        "..",
        "..",
        "scripts",
        "backtest",
        "backtest_etf_bottom.py",
    )
)


def _load_module(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _strategy_cls():
    return _load_module(_STRATEGY_PATH, "t533_bottom_strategy").LightGBMBottomStrategy


class _StubModel:
    """三分类桩模型：predict_proba 返回固定概率（不关心输入数值）。"""

    classes_ = np.array([0, 1, 2])

    def predict_proba(self, X):  # noqa: N803 - sklearn 命名
        return np.array([[0.1, 0.2, 0.7]])


def _make_strategy(feature_names, mu=None, sigma=None, medians=None, cache=None):
    strat = _strategy_cls()(name="T533-填充口径", parameters={})
    strat.feature_names = list(feature_names)
    strat.scaler_mu = list(mu or [])
    strat.scaler_sigma = list(sigma or [])
    strat.impute_medians = dict(medians or {})
    strat.model = _StubModel()
    if cache is not None:
        strat._factor_cache = cache
    return strat


def _frame():
    """train/val/test 三段，f1 各段数值刻意拉开，便于判定中位数来源。"""
    return pd.DataFrame(
        {
            "ts_code": ["510050.SH"] * 6,
            "trade_date": pd.to_datetime(
                ["2024-01-01", "2024-01-02", "2024-02-01", "2024-02-02", "2024-03-01", "2024-03-02"]
            ),
            "f1": [1.0, 3.0, 100.0, 200.0, 1000.0, 2000.0],
            "f2": [1.0, 1.0, 1.0, 1.0, 1.0, 1.0],
        }
    )


def _masks():
    flags = [True, True, False, False, False, False]
    val = [False, False, True, True, False, False]
    test = [False, False, False, False, True, True]
    return {
        "train": pd.Series(flags),
        "val": pd.Series(val),
        "test": pd.Series(test),
    }


# ── AC-1 ────────────────────────────────────────────────────────────────
def test_medians_come_from_train_segment_only() -> None:
    frame = _frame()
    # train 段 f1 缺一个值，val/test 段有极端离群值
    frame.loc[1, "f1"] = np.nan
    parts, medians = ts._impute_within_splits(frame, _masks(), ["f1", "f2"])

    # 训练段 f1 = [1.0, NaN] → 中位数 1.0（若误用全局中位数会得到 200 级别）
    assert medians["f1"] == 1.0
    assert medians["f2"] == 1.0
    # 训练段自身被填充
    assert parts["train"]["f1"].isna().sum() == 0
    # val/test 段不受训练段中位数以外的影响：值未被改写
    assert parts["val"]["f1"].tolist() == [100.0, 200.0]
    assert parts["test"]["f1"].tolist() == [1000.0, 2000.0]


# ── AC-2 ────────────────────────────────────────────────────────────────
def test_all_nan_train_column_yields_no_median_key() -> None:
    frame = _frame()
    frame["f1"] = np.nan
    parts, medians = ts._impute_within_splits(frame, _masks(), ["f1", "f2"])

    assert "f1" not in medians, "训练段全缺失的特征不应产出中位数"
    assert medians["f2"] == 1.0
    # 原有行为不变：该列仍为 NaN 进入下游（由调用方决定如何处置）
    assert parts["train"]["f1"].isna().all()


# ── AC-3 ────────────────────────────────────────────────────────────────
def _artifact_kwargs(**over):
    base = dict(
        model=_StubModel(),
        feature_names=["f1", "f2"],
        scaler_params={"mu": [0.0, 0.0], "sigma": [1.0, 1.0]},
        threshold=0.5,
        label_dist={"0": 1, "1": 1, "2": 1},
        num_class=3,
        train_end="2024-01-31",
        val_end="2024-02-28",
        auc_val=0.6,
        auc_test=0.6,
        auc_test_binary=0.6,
        logloss_val=0.5,
        features_n=2,
        n_train=10,
        label_n=10,
        label_x=0.03,
        label_y=-0.05,
    )
    base.update(over)
    return base


def test_artifact_carries_impute_medians_and_count() -> None:
    art = ts.build_training_artifact(
        **_artifact_kwargs(impute_medians={"f1": 1.5, "f2": 2.0, "bad": float("nan")})
    )
    assert art["impute_medians"] == {"f1": 1.5, "f2": 2.0}
    assert art["metadata"]["impute_filled_n"] == 2


def test_artifact_without_medians_is_backward_compatible() -> None:
    art = ts.build_training_artifact(**_artifact_kwargs())
    assert art["impute_medians"] == {}
    assert art["metadata"]["impute_filled_n"] == 0
    # 既有键语义不变
    assert art["feature_names"] == ["f1", "f2"]
    assert art["label_type"] == "ternary"


# ── AC-4 ────────────────────────────────────────────────────────────────
def test_missing_feature_filled_with_median_before_scaling() -> None:
    cache = {"510050.SH": {"2026-08-14": {"f1": np.nan, "f2": 4.0}}}
    # 关键：median(f1)=3.0 ≠ mu[0]=2.0，否则「填中位数」与「填 scaler_mu」不可区分
    strat = _make_strategy(
        ["f1", "f2"], mu=[2.0, 4.0], sigma=[2.0, 1.0], medians={"f1": 3.0}, cache=cache
    )

    seen = {}

    class _Spy:
        classes_ = np.array([0, 1, 2])

        def predict_proba(self, X):  # noqa: N803
            seen["X"] = np.asarray(X)[0]
            return np.array([[0.1, 0.2, 0.7]])

    strat.model = _Spy()
    proba = strat._predict("510050.SH", _dt.date(2026, 8, 14))

    assert proba == 0.7
    # 中位数 3.0 先填充、后标准化 → (3.0 - 2.0) / (2.0 + 1e-8) ≈ 0.5
    # （若误填 scaler_mu=2.0 会得到 0.0；若误填 0.0 会得到 -1.0）
    assert abs(float(seen["X"][0]) - 0.5) < 1e-6
    # 未缺失的特征照常标准化
    assert abs(float(seen["X"][1]) - (4.0 - 4.0) / (1.0 + 1e-8)) < 1e-6


# ── AC-5 ────────────────────────────────────────────────────────────────
def test_legacy_artifact_fills_zero_and_warns_once(caplog) -> None:
    cache = {"510050.SH": {"2026-08-14": {"f1": np.nan, "f2": 4.0}}}
    strat = _make_strategy(["f1", "f2"], mu=[0.0, 0.0], sigma=[1.0, 1.0], cache=cache)

    seen = {}

    class _Spy:
        classes_ = np.array([0, 1, 2])

        def predict_proba(self, X):  # noqa: N803
            seen["X"] = np.asarray(X)[0]
            return np.array([[0.1, 0.2, 0.7]])

    strat.model = _Spy()

    with caplog.at_level("INFO"):
        strat._predict("510050.SH", _dt.date(2026, 8, 14))
        first = list(caplog.messages)
        strat._predict("510050.SH", _dt.date(2026, 8, 14))
        second = list(caplog.messages)  # caplog.messages 是累计快照

    assert float(seen["X"][0]) == 0.0, "旧工件无中位数时必须退回 0.0（改动前行为）"
    notices = [m for m in first if "缺失填充回退 0.0" in m]
    assert len(notices) == 1, "首次回退应提示一次"
    assert [m for m in second if "缺失填充回退 0.0" in m] == notices, "同一实例只提示一次"


def test_new_artifact_with_medians_logs_no_fallback_notice(caplog) -> None:
    cache = {"510050.SH": {"2026-08-14": {"f1": np.nan, "f2": 4.0}}}
    strat = _make_strategy(
        ["f1", "f2"], mu=[0.0, 0.0], sigma=[1.0, 1.0], medians={"f1": 2.5}, cache=cache
    )
    with caplog.at_level("INFO"):
        strat._predict("510050.SH", _dt.date(2026, 8, 14))
    assert [m for m in caplog.messages if "缺失填充回退 0.0" in m] == []


# ── AC-6 ────────────────────────────────────────────────────────────────
def test_sanitize_drops_bad_medians() -> None:
    strat = _make_strategy(["f1", "f2"])
    raw = {
        "f1": 1.5,
        "f2": float("nan"),
        "f3": 9.0,  # 不在 feature_names 内
        "f4": "abc",
        "f5": True,
        "f6": float("inf"),
    }
    assert strat._sanitize_impute_medians(raw) == {"f1": 1.5}


def test_bool_median_inside_feature_names_is_dropped() -> None:
    """bool 必须在白名单之后仍被拒——否则 True 会被当成 1.0 当前缀填进特征。"""
    strat = _make_strategy(["f1", "f2"])
    assert strat._sanitize_impute_medians({"f1": True, "f2": 2.0}) == {"f2": 2.0}


def test_sanitize_tolerates_non_dict() -> None:
    strat = _make_strategy(["f1"])
    assert strat._sanitize_impute_medians(None) == {}
    assert strat._sanitize_impute_medians(["f1"]) == {}
    assert strat._sanitize_impute_medians({"f1": 2}) == {"f1": 2.0}


def test_fill_failure_falls_back_to_zero_and_warns(caplog, monkeypatch) -> None:
    """填充链路自己出错时不得变成「无信号」：回退 0.0 继续预测 + WARNING。"""
    cache = {"510050.SH": {"2026-08-14": {"f1": np.nan, "f2": 4.0}}}
    strat = _make_strategy(
        ["f1", "f2"], mu=[0.0, 0.0], sigma=[1.0, 1.0], medians={"f1": 2.5}, cache=cache
    )

    seen = {}

    class _Spy:
        classes_ = np.array([0, 1, 2])

        def predict_proba(self, X):  # noqa: N803
            seen["X"] = np.asarray(X)[0]
            return np.array([[0.1, 0.2, 0.7]])

    strat.model = _Spy()

    def _boom(features, nmask):
        raise RuntimeError("中位数字典被污染")

    monkeypatch.setattr(type(strat), "_fill_missing", _boom)

    with caplog.at_level("WARNING"):
        proba = strat._predict("510050.SH", _dt.date(2026, 8, 14))

    assert proba == 0.7, "填充失败不能让整根 bar 变成 None（等同无信号）"
    assert float(seen["X"][0]) == 0.0, "失败时回退改动前的 0.0 口径"
    warnings = [m for m in caplog.messages if "缺失填充失败" in m]
    assert len(warnings) == 1
    assert "f1" in warnings[0], "WARNING 必须带上出问题的特征码"

    # 同一实例再次失败不重复刷屏（系统性异常时否则按 bar 打满决策日志）
    with caplog.at_level("WARNING"):
        again = strat._predict("510050.SH", _dt.date(2026, 8, 14))
    assert again == 0.7
    still = [m for m in caplog.messages if "缺失填充失败" in m]
    assert len(still) == 1, "同类失败应只提示一次，实际 %d 条" % len(still)


# ── AC-7 ────────────────────────────────────────────────────────────────
def test_missing_rate_above_half_returns_none() -> None:
    cache = {"510050.SH": {"2026-08-14": {"f1": np.nan, "f2": np.nan, "f3": 1.0}}}
    strat = _make_strategy(
        ["f1", "f2", "f3"], mu=[0.0] * 3, sigma=[1.0] * 3, medians={"f1": 1.0}, cache=cache
    )
    assert strat._predict("510050.SH", _dt.date(2026, 8, 14)) is None


# ── AC-8 ────────────────────────────────────────────────────────────────
def test_smoke_script_uses_median_fill_not_nan_to_num() -> None:
    with io.open(_SCRIPT_PATH, "r", encoding="utf-8") as f:
        src = f.read()
    assert "np.nan_to_num(farr, nan=0.0)" not in src, "冒烟脚本不得再无条件填 0.0"


def test_smoke_script_call_site_wires_medians() -> None:
    """AST 断言调用点真的接线——源码字符串断言会被一行注释骗过（评审 E8）。"""
    import ast

    with io.open(_SCRIPT_PATH, "r", encoding="utf-8") as f:
        src = f.read()
    tree = ast.parse(src)

    assigns = []  # impute_medians = sanitize_impute_medians(artifact.get(...))
    fills = []  # fill_missing(x, names, impute_medians)
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == "impute_medians":
                    assigns.append((node.lineno, node.value))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            if node.func.id == "fill_missing":
                fills.append(node)

    assert assigns, "脚本里没有 impute_medians = ... 的赋值"

    assert len(fills) == 1, "应只有一个 fill_missing 调用点，实际 %d" % len(fills)
    third = fills[0].args[2]
    assert isinstance(third, ast.Name) and third.id == "impute_medians", (
        "fill_missing 的第三个实参必须是刚算出的 impute_medians（否则中位数链路被旁路）"
    )

    # 调用点之前必须有且只有一次赋值，之后不得再覆盖 —— 只验「存在赋值」会被
    # 「先正确赋值、其后追加 impute_medians = {}」旁路（评审 R4）。
    fill_line = fills[0].lineno
    before = [value for lineno, value in assigns if lineno < fill_line]
    after = [lineno for lineno, value in assigns if lineno > fill_line]
    assert not after, "fill_missing 之后不得再覆盖 impute_medians（行号 %s）" % after
    assert len(before) == 1, "fill_missing 之前应恰好一次 impute_medians 赋值"

    value = before[0]
    assert isinstance(value, ast.Call) and isinstance(value.func, ast.Name), (
        "impute_medians 必须来自函数调用（不能是空字典等字面量）"
    )
    assert value.func.id == "sanitize_impute_medians", (
        "impute_medians 必须来自 sanitize_impute_medians(...)，实际 %s" % value.func.id
    )
    assert value.args, "sanitize_impute_medians 缺参数"

    # 第一实参只要「读的是工件的 impute_medians」，等价写法都接受（评审 R5/R6 曾被误杀）：
    #   sanitize_impute_medians(artifact.get("impute_medians"), names)
    #   sanitize_impute_medians(artifact["impute_medians"], names)
    #   _raw = artifact.get("impute_medians"); sanitize_impute_medians(_raw, names)
    def _reads_impute(node):
        seg = ast.get_source_segment(src, node) or ""
        if "impute_medians" in seg:
            return True
        if isinstance(node, ast.Name):
            for other in ast.walk(tree):
                if isinstance(other, ast.Assign) and any(
                    isinstance(t, ast.Name) and t.id == node.id for t in other.targets
                ):
                    if "impute_medians" in (ast.get_source_segment(src, other.value) or ""):
                        return True
        return False

    assert _reads_impute(value.args[0]), (
        "第一实参应读工件的 impute_medians，实际 %r"
        % (ast.get_source_segment(src, value.args[0]),)
    )


def test_smoke_script_helpers_behave_like_strategy() -> None:
    mod = _load_module(_SCRIPT_PATH, "t533_bt_script")
    medians = mod.sanitize_impute_medians({"f1": 2.5, "f2": np.nan, "zz": 1.0}, ["f1", "f2"])
    assert medians == {"f1": 2.5}

    filled = mod.fill_missing(np.array([np.nan, np.nan]), ["f1", "f2"], medians)
    assert filled[0] == 2.5, "有中位数用中位数"
    assert filled[1] == 0.0, "无中位数退回 0.0"

    # 旧工件（空字典）→ 全部 0.0，与改动前逐位一致
    legacy = mod.fill_missing(np.array([np.nan, 7.0]), ["f1", "f2"], {})
    assert legacy.tolist() == [0.0, 7.0]

    # 不改入参（推理侧同款语义：就地改会污染调用方缓存）
    src_arr = np.array([np.nan])
    mod.fill_missing(src_arr, ["f1"], {"f1": 1.0})
    assert np.isnan(src_arr[0])
