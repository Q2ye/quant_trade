# -*- coding: utf-8 -*-
"""T4-5：三分类标签契约（训练目标 / 产物 / 消费侧取概率）的回归测试。

这些用例不依赖 DB 与 LightGBM，只锁"标签语义"和"概率列取法"两件事——
它们正是历史上被 `y = (target >= 1)` 与 `proba[:, 1]` 硬编码破坏的地方。
"""

import asyncio
import inspect

import numpy as np
import pandas as pd
import pytest

from modules.strategy.services import label_contract
from modules.strategy.services import training_service as ts
from modules.strategy.strategies.etf.bottom_strategy import LightGBMBottomStrategy
from modules.strategy.services.training_service import (
    _binary_auc,
    _test_auc,
    build_training_artifact,
)
from modules.strategy.services.label_contract import (
    LABEL_LOW_QUALITY_BOTTOM,
    LABEL_NOT_BOTTOM,
    LABEL_QUALITY_BOTTOM,
    LABEL_SEMANTICS,
    LABEL_TYPE_TERNARY,
    POSITIVE_CLASS,
    build_targets,
    label_distribution,
    label_type_of,
    positive_probability,
)


def test_default_params_are_true_multiclass():
    assert ts.DEFAULT_MULTICLASS_PARAMS["objective"] == "multiclass"
    assert ts.DEFAULT_MULTICLASS_PARAMS["num_class"] == 3
    assert ts.DEFAULT_MULTICLASS_PARAMS["metric"] == "multi_logloss"


def test_build_targets_keeps_third_class():
    y = build_targets([LABEL_NOT_BOTTOM, LABEL_LOW_QUALITY_BOTTOM, LABEL_QUALITY_BOTTOM] * 4)
    dist = label_distribution(y)
    assert set(dist["counts"]) == {0, 1, 2}
    assert dist["counts"][LABEL_LOW_QUALITY_BOTTOM] == 4  # 第三类没有被并成二分类
    assert dist["positive_class"] == LABEL_QUALITY_BOTTOM


def test_build_targets_reads_target_column_from_frame():
    import pandas as pd

    frame = pd.DataFrame({"ts_code": ["A"] * 3, "target": [2, 1, 0]})
    assert build_targets(frame).tolist() == [2, 1, 0]
    assert build_targets(pd.DataFrame({"target": []})).size == 0


def test_build_targets_rejects_undefined_class():
    with pytest.raises(ValueError):
        build_targets([0, 1, 3])
    with pytest.raises(ValueError):
        build_targets([-1, 2])


def test_build_targets_requires_target_column():
    import pandas as pd

    with pytest.raises(ValueError):
        build_targets(pd.DataFrame({"other": [1, 2]}))


def test_label_distribution_reports_shares_and_semantics():
    dist = label_distribution([2, 2, 1, 0])
    assert dist["total"] == 4
    assert dist["shares"][LABEL_QUALITY_BOTTOM] == pytest.approx(0.5)
    assert dist["semantics"] is LABEL_SEMANTICS
    assert LABEL_SEMANTICS[LABEL_LOW_QUALITY_BOTTOM].startswith("低质量底")


def test_positive_probability_picks_quality_bottom_for_multiclass():
    # 三分类：class2 的概率在第三列
    proba = np.array([[0.7, 0.2, 0.1], [0.1, 0.3, 0.6]])
    got = positive_probability(proba)
    assert got.tolist() == pytest.approx([0.1, 0.6])


def test_positive_probability_keeps_binary_artifacts_working():
    proba = np.array([[0.4, 0.6]])
    assert positive_probability(proba).tolist() == pytest.approx([0.6])
    # 一维输入原样返回（部分工件直接给 1 列概率）
    assert positive_probability(np.array([0.42])).tolist() == [0.42]


def test_positive_probability_rejects_single_column_matrix():
    with pytest.raises(ValueError):
        positive_probability(np.array([[0.3], [0.5]]))


def test_label_type_of():
    assert label_type_of(3) == LABEL_TYPE_TERNARY
    assert label_type_of(2) == "binary_merged"


def test_training_service_keeps_ternary_target_in_source():
    src = inspect.getsource(ts)
    assert "y = build_targets(merged)" in src
    assert "(merged[\"target\"].values >= 1)" not in src  # 旧的二分压缩必须消失
    # 产物必须经 build_training_artifact 组装（契约单点），且类别数取自模型输出
    assert "build_training_artifact(" in src
    assert "num_class=int(proba_te_full.shape[1])" in src
    assert "etf_bottom_v3_" in src
    # 阈值寻优必须用"高质量底"做正类
    assert "y_va[pred] == POSITIVE_CLASS" in src


def test_bottom_strategy_uses_contract_not_hardcoded_column():
    from modules.strategy.strategies.etf import bottom_strategy as bs

    src = inspect.getsource(bs.LightGBMBottomStrategy._predict)
    assert "positive_probability(" in src
    # 旧的硬编码取列必须消失（注释里提到 [0, 1] 不算）
    assert "predict_proba(proba_input)[0, 1]" not in src


# ---------- 评审后补充：AUC 口径、产物契约、消费侧行为 ----------


def test_test_auc_uses_ovr_macro_when_three_classes():
    y = np.array([0, 0, 1, 1, 2, 2])
    proba_full = np.array([[0.7, 0.2, 0.1], [0.6, 0.3, 0.1],
                           [0.2, 0.6, 0.2], [0.1, 0.7, 0.2],
                           [0.1, 0.2, 0.7], [0.2, 0.1, 0.7]])
    overall, binary = _test_auc(y, proba_full, proba_full[:, 2])
    assert 0.0 <= overall <= 1.0 and overall > 0.5
    assert 0.0 <= binary <= 1.0


def test_test_auc_degrades_when_test_set_has_two_classes():
    # 只有 {0,2} 两类：OVR 宏平均会抛 ValueError，必须退化为二值 AUC
    y = np.array([0, 0, 2, 2])
    proba_full = np.array([[0.8, 0.1, 0.1], [0.7, 0.2, 0.1],
                           [0.1, 0.2, 0.7], [0.1, 0.1, 0.8]])
    overall, binary = _test_auc(y, proba_full, proba_full[:, 2])
    assert overall == 0.0
    assert binary > 0.5


def test_binary_auc_returns_zero_for_single_class():
    assert _binary_auc(np.array([2, 2, 2]), np.array([0.9, 0.8, 0.7])) == 0.0


def test_build_artifact_locks_contract():
    art = build_training_artifact(
        model=object(), feature_names=["f1"], scaler_params={"mu": [0.0], "sigma": [1.0]},
        threshold=0.5, label_dist={"counts": {2: 3}}, num_class=3,
        train_end="2024-01-01", val_end="2025-01-01", auc_val=0.61,
        auc_test=0.62, auc_test_binary=0.63, logloss_val=0.55,
        features_n=1, n_train=10, label_n=40, label_x=0.1, label_y=-0.05,
    )
    assert art["label_type"] == "ternary"
    assert art["num_class"] == 3
    assert art["positive_class"] == POSITIVE_CLASS
    assert art["metadata"]["label_type"] == art["label_type"]
    assert art["metadata"]["logloss_val"] == 0.55
    assert "未超过" in art["label_semantics"][POSITIVE_CLASS]


def test_build_artifact_rejects_binary_artifact():
    with pytest.raises(RuntimeError):
        build_training_artifact(
            model=object(), feature_names=[], scaler_params={"mu": [], "sigma": []},
            threshold=0.5, label_dist={}, num_class=2,
            train_end="", val_end="", auc_val=0.0, auc_test=0.0,
            auc_test_binary=0.0, logloss_val=0.0, features_n=0, n_train=0,
            label_n=0, label_x=0.0, label_y=0.0,
        )


def test_build_targets_rejects_float_labels():
    with pytest.raises(ValueError):
        build_targets([0, 1.9, 2])


def test_semantics_marks_low_quality_as_deeper_drawdown():
    assert "超过" in label_contract.LABEL_SEMANTICS[LABEL_LOW_QUALITY_BOTTOM]
    assert "未超过" in label_contract.LABEL_SEMANTICS[LABEL_QUALITY_BOTTOM]


def test_run_rejects_binary_objective_before_touching_db():
    svc = ts.TrainingService()
    with pytest.raises(ValueError) as exc:
        asyncio.run(svc.run(feature_codes=["pb"], lgb_params={"objective": "binary", "num_class": 1}))
    assert "三分类" in str(exc.value)


class _FakeModel:
    def __init__(self, proba):
        self._proba = np.array([proba], dtype=float)

    def predict_proba(self, X):
        return self._proba


@pytest.mark.parametrize(
    "proba,expected",
    [([0.4, 0.6], 0.6), ([0.1, 0.2, 0.7], 0.7)],
)
def test_predict_returns_positive_probability_for_both_shapes(proba, expected):
    strat = LightGBMBottomStrategy.__new__(LightGBMBottomStrategy)
    strat.model = _FakeModel(proba)
    strat.feature_names = ["f1"]
    strat.scaler_mu = [0.0]
    strat.scaler_sigma = [1.0]
    strat._factor_cache = {"510300.SH": {"2026-11-27": {"f1": 1.0}}}
    strat.parameters = {"etf_pool": ["510300.SH"]}
    assert strat._predict("510300.SH", "2026-11-27") == pytest.approx(expected)


# ---------- T4-5 第三轮：补齐评审指出的四处无牙测试 ----------

def test_find_latest_model_prefers_ternary_over_newer_binary(tmp_path):
    """历史遗留 `etf_bottom_v5_20260816` 是二分类；新训练的 v3 三分类必须优先。

    若只按版本号排序，新工件会被 v5 压住、永远不会被自动加载（第一轮 M5 未闭环）。
    """
    import joblib

    ternary = tmp_path / "etf_bottom_v3_20261127.joblib"
    legacy = tmp_path / "etf_bottom_v5_20260816.joblib"
    joblib.dump({"label_type": "ternary", "num_class": 3, "model": object()}, ternary)
    joblib.dump({"label_type": "binary_merged", "num_class": 2, "model": object()}, legacy)

    picked = LightGBMBottomStrategy._find_latest_model(model_dir=tmp_path)
    assert picked == str(ternary)


def test_find_latest_model_falls_back_to_version_order_without_ternary(tmp_path):
    import joblib

    v2 = tmp_path / "etf_bottom_v2_20260101.joblib"
    v5 = tmp_path / "etf_bottom_v5_20260816.joblib"
    joblib.dump({"label_type": "binary_merged", "num_class": 2}, v2)
    joblib.dump({"label_type": "binary_merged", "num_class": 2}, v5)

    assert LightGBMBottomStrategy._find_latest_model(model_dir=tmp_path) == str(v5)


def test_router_params_merge_multiclass_defaults():
    """产品入口必须把 objective=multiclass/num_class=3 传到训练服务。"""
    import importlib

    router = importlib.import_module("api.routers.strategy_router")

    class _Req:
        num_leaves = 31
        max_depth = 5
        learning_rate = 0.05
        n_estimators = 100
        reg_alpha = 0.1
        reg_lambda = 0.1

    params = router._lgb_params_from_request(_Req())
    assert params["objective"] == "multiclass"
    assert params["num_class"] == 3
    assert params["metric"] == "multi_logloss"
    # 请求参数仍然生效
    assert params["num_leaves"] == 31 and params["learning_rate"] == 0.05


@pytest.mark.parametrize(
    "lgb_params",
    [
        {"objective": "binary", "num_class": 3},      # 只错 objective
        {"objective": "multiclass", "num_class": 2},  # 只错 num_class
    ],
)
def test_run_rejects_each_wrong_field_separately(lgb_params):
    svc = ts.TrainingService()
    with pytest.raises(ValueError) as exc:
        asyncio.run(svc.run(feature_codes=["pb"], lgb_params=lgb_params))
    assert "三分类" in str(exc.value)


def test_test_auc_matches_sklearn_ovr_macro():
    from sklearn.metrics import roc_auc_score

    y = np.array([0, 0, 1, 1, 2, 2])
    proba_full = np.array(
        [
            [0.7, 0.2, 0.1],
            [0.6, 0.3, 0.1],
            [0.2, 0.6, 0.2],
            [0.1, 0.7, 0.2],
            [0.1, 0.2, 0.7],
            [0.2, 0.1, 0.7],
        ]
    )
    overall, binary = _test_auc(y, proba_full, proba_full[:, 2])
    expected = roc_auc_score(y, proba_full, multi_class="ovr", average="macro")
    assert overall == pytest.approx(expected, abs=1e-12)
    assert binary == pytest.approx(_binary_auc(y, proba_full[:, 2]), abs=1e-12)


@pytest.mark.parametrize("classes", [[], [0, 1]])
def test_on_init_rejects_ternary_artifact_without_three_classes(monkeypatch, tmp_path, classes):
    """声明 ternary 但模型类数不足 3（含未暴露 classes_）：必须启动即报错。"""
    from modules.strategy.strategies.etf import bottom_strategy as bs

    class _BadModel:
        classes_ = np.array(classes)

        def predict_proba(self, X):  # pragma: no cover - 不应被调用
            raise AssertionError("不应在此阶段预测")

    artifact = {
        "label_type": "ternary",
        "num_class": 3,
        "model": _BadModel(),
        "feature_names": ["f1"],
        "scaler_params": {"mu": [0.0], "sigma": [1.0]},
    }
    # 不落盘：joblib 无法 pickle 局部类，直接让 loader 返回工件
    monkeypatch.setattr(bs.joblib, "load", lambda _path: artifact)

    path = tmp_path / "etf_bottom_v3_broken.joblib"
    path.write_bytes(b"placeholder")

    strat = LightGBMBottomStrategy.__new__(LightGBMBottomStrategy)
    strat.name = "t"
    strat.parameters = dict(LightGBMBottomStrategy.DEFAULT_PARAMS)
    strat.parameters["model_path"] = str(path)
    strat._universe = []
    strat._csi500_cache = {}
    with pytest.raises(RuntimeError) as exc:
        LightGBMBottomStrategy.on_init(strat)
    assert "三分类" in str(exc.value)

# ---------- T4-5 第四轮：B3 / 端点参数一致性 / 校验分支 ----------

def test_assert_three_classes_accepts_numpy_classes():
    """LightGBM 的 classes_ 是 numpy 数组：`or []` 判空会抛 ValueError（B3）。"""
    class _Model:
        classes_ = np.array([0, 1, 2])

    ts._assert_three_classes(_Model())  # 不抛即通过


@pytest.mark.parametrize("classes", [np.array([0, 1]), np.array([]), None, [0, 1, 2, 3]])
def test_assert_three_classes_rejects_wrong_class_count(classes):
    class _Model:
        classes_ = classes

    with pytest.raises(RuntimeError):
        ts._assert_three_classes(_Model())


def test_assert_three_classes_rejects_unmeasurable_classes():
    class _Model:
        classes_ = 3  # 不可 len()

    with pytest.raises(RuntimeError):
        ts._assert_three_classes(_Model())


def test_train_endpoint_params_come_from_single_builder():
    """端点只允许通过 `_lgb_params_from_request` 构造训练参数。"""
    import importlib

    router = importlib.import_module("api.routers.strategy_router")
    src = inspect.getsource(router.train_lgb_model_api)
    assert "lgb_params=_lgb_params_from_request(request)" in src
    assert "objective" not in src  # 端点内不得再硬编码训练目标
    # 后台任务必须走同一构造函数（行为测试见下）
    assert "_run_training_task" in src


class _FakeSvc:
    def __init__(self):
        self.kwargs = None

    async def run(self, **kwargs):
        self.kwargs = kwargs
        return {"model_path": "x.joblib", "auc_test": 0.5}


def _fake_request(**overrides):
    from types import SimpleNamespace

    base = dict(
        feature_set_ids=["fs1"],
        feature_codes=None,
        etf_pool=None,
        label_N=5,
        label_X=0.05,
        label_Y=0.10,
        num_leaves=31,
        max_depth=5,
        learning_rate=0.05,
        n_estimators=200,
        reg_alpha=0.1,
        reg_lambda=0.1,
    )
    base.update(overrides)
    return SimpleNamespace(**base)


def test_run_training_task_passes_multiclass_params_to_service():
    """行为测试：端点真正调用 `svc.run` 时，lgb_params 必须是三分类。"""
    import importlib

    router = importlib.import_module("api.routers.strategy_router")
    svc = _FakeSvc()
    asyncio.run(router._run_training_task(svc, _fake_request(), "t-1"))

    assert svc.kwargs is not None
    params = svc.kwargs["lgb_params"]
    assert params["objective"] == "multiclass"
    assert params["num_class"] == 3
    assert params["metric"] == "multi_logloss"
    assert svc.kwargs["label_N"] == 5


def test_resolve_lgb_params_keeps_multiclass_when_legal():
    """合法参数（只带正则超参）必须被补成三分类并继续训练。"""
    params = ts._resolve_lgb_params({"num_leaves": 15, "learning_rate": 0.03})
    assert params["objective"] == "multiclass"
    assert params["num_class"] == 3
    assert params["num_leaves"] == 15
    assert "n_estimators" in params  # 默认值已并入


@pytest.mark.parametrize(
    "bad",
    [{"objective": "binary", "num_class": 3}, {"objective": "multiclass", "num_class": 1}],
)
def test_resolve_lgb_params_rejects_binary(bad):
    with pytest.raises(ValueError):
        ts._resolve_lgb_params(bad)


def test_run_calls_assert_three_classes_before_persist():
    """断言必须存在，且必须在 `joblib.dump` 之前（顺序错了等于没拦）。"""
    src = inspect.getsource(ts.TrainingService.run)
    assert "_assert_three_classes(model)" in src
    assert src.index("_assert_three_classes(model)") < src.index("joblib.dump(")


def test_run_uses_resolve_lgb_params():
    """`run()` 必须走 `_resolve_lgb_params`（合并默认值 + 单点校验）。

    回退成 `lgb_params or DEFAULT_MULTICLASS_PARAMS` 必须让本用例转红。
    """
    src = inspect.getsource(ts.TrainingService.run)
    assert "_resolve_lgb_params(lgb_params)" in src
    # 不允许在 run() 内重复实现同一校验（单点校验原则，F5）
    assert 'str(merged_params.get("objective"' not in src


def test_assert_three_classes_rejects_wrong_label_set():
    """类数 3 但标签集合被篡改（[0,1,3]）必须拒绝。"""

    class _Model:
        classes_ = np.array([0, 1, 3])

    with pytest.raises(RuntimeError):
        ts._assert_three_classes(_Model())



@pytest.mark.parametrize(
    "artifact_overrides",
    [
        {"label_type": "ternary", "num_class": 2, "classes": np.array([0, 1, 2])},
        {"label_type": "ternary", "num_class": 3, "classes": None},
        {"label_type": "ternary", "num_class": 3, "classes": np.array([0, 1, 3])},
    ],
)
def test_on_init_rejects_inconsistent_ternary_contract(monkeypatch, tmp_path, artifact_overrides):
    from modules.strategy.strategies.etf import bottom_strategy as bs

    class _Model:
        def __init__(self):
            if artifact_overrides["classes"] is not None:
                self.classes_ = artifact_overrides["classes"]

        def predict_proba(self, X):  # pragma: no cover
            raise AssertionError("不应在此阶段预测")

    artifact = {
        "label_type": artifact_overrides["label_type"],
        "num_class": artifact_overrides["num_class"],
        "model": _Model(),
        "feature_names": ["f1"],
        "scaler_params": {"mu": [0.0], "sigma": [1.0]},
    }
    monkeypatch.setattr(bs.joblib, "load", lambda _p: artifact)
    path = tmp_path / "broken.joblib"
    path.write_bytes(b"x")

    strat = LightGBMBottomStrategy.__new__(LightGBMBottomStrategy)
    strat.name = "t"
    strat.parameters = dict(LightGBMBottomStrategy.DEFAULT_PARAMS)
    strat.parameters["model_path"] = str(path)
    strat._universe = []
    strat._csi500_cache = {}
    with pytest.raises(RuntimeError):
        LightGBMBottomStrategy.on_init(strat)
