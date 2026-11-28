"""T4-5.1.2：`best_iteration` 必须写进工件 metadata 与 summary。

覆盖点：
* AC-1/AC-2/AC-3：`_best_iteration_of` 的取值与脏值防御。
* AC-4：`run()` 的 summary 与工件 metadata 双写一致，且 `_update_task(result=...)` 收到该键。
* AC-5：训练日志出现一条含 `best_iteration` 的 INFO。
* AC-6：旧工件（无该键）加载不报错，既有 9 个顶层键与 `threshold` 不变。
"""

from __future__ import annotations

import asyncio
import importlib.util
import logging
import sys
import types
import uuid
from datetime import date
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
import pytest

QS_ROOT = Path(__file__).resolve().parents[3]
MODULE_PATH = QS_ROOT / "modules" / "strategy" / "services" / "training_service.py"


def _load_module():
    name = f"t451bi_training_service_{uuid.uuid4().hex[:8]}"
    spec = importlib.util.spec_from_file_location(name, MODULE_PATH)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


ts_mod = _load_module()


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


# ---------------------------------------------------------------- 纯函数（AC-1~AC-3）


def test_best_iteration_of_reads_best_iteration():
    model = types.SimpleNamespace(best_iteration_=8, n_estimators_=2000)
    assert ts_mod._best_iteration_of(model) == 8


def test_best_iteration_of_falls_back_to_n_estimators():
    model = types.SimpleNamespace(n_estimators_=150)
    assert ts_mod._best_iteration_of(model) == 150


@pytest.mark.parametrize(
    "value",
    [True, False, -1, -8, float("nan"), float("inf"), "abc", None, object()],
)
def test_best_iteration_of_rejects_dirty_values(value):
    model = types.SimpleNamespace(best_iteration_=value)
    assert ts_mod._best_iteration_of(model) is None


def test_best_iteration_of_survives_missing_attributes():
    assert ts_mod._best_iteration_of(types.SimpleNamespace()) is None


def test_zero_best_iteration_means_no_early_stopping_and_falls_back():
    """真实 LightGBM 无早停时 `best_iteration_ == 0`（不是缺失），必须回退树数。"""
    model = types.SimpleNamespace(best_iteration_=0, n_estimators_=50)
    assert ts_mod._best_iteration_of(model) == 50


def test_zero_best_iteration_alone_is_none():
    assert ts_mod._best_iteration_of(types.SimpleNamespace(best_iteration_=0)) is None


def test_single_tree_best_iteration_is_kept():
    """早停后最少可能就是 1 棵树（评审 F9）：不能把 1 也当成"无树"。"""
    model = types.SimpleNamespace(best_iteration_=1, n_estimators_=50)
    assert ts_mod._best_iteration_of(model) == 1


# ---------------------------------------------------------------- 工件（AC-1/AC-2/AC-6）


def _artifact_kwargs(**overrides):
    kwargs = dict(
        model=object(),
        feature_names=["f0", "f1"],
        scaler_params={"mu": [0.0, 0.0], "sigma": [1.0, 1.0]},
        threshold=0.5,
        num_class=3,
        train_end="2026-09-20",
        val_end="2026-10-10",
        auc_val=0.6,
        auc_test=0.59,
        auc_test_binary=0.84,
        logloss_val=0.98,
        features_n=2,
        n_train=125,
        label_n=10,
        label_x=0.03,
        label_y=-0.05,
    )
    kwargs.update(overrides)
    return kwargs


def test_artifact_records_best_iteration():
    art = ts_mod.build_training_artifact(best_iteration=8, **_artifact_kwargs())
    assert art["metadata"]["best_iteration"] == 8


def test_artifact_without_best_iteration_is_none_for_old_callers():
    art = ts_mod.build_training_artifact(**_artifact_kwargs())
    assert art["metadata"]["best_iteration"] is None


def test_artifact_cleans_dirty_best_iteration():
    assert (
        ts_mod.build_training_artifact(best_iteration=True, **_artifact_kwargs())["metadata"][
            "best_iteration"
        ]
        is None
    )
    assert (
        ts_mod.build_training_artifact(best_iteration=-5, **_artifact_kwargs())["metadata"][
            "best_iteration"
        ]
        is None
    )
    # 0（LightGBM 无早停）同样不落盘成"零棵树"
    assert (
        ts_mod.build_training_artifact(best_iteration=0, **_artifact_kwargs())["metadata"][
            "best_iteration"
        ]
        is None
    )


def test_old_artifact_without_key_still_loads(tmp_path):
    """AC-6：磁盘上的旧工件没有该键，加载后 `.get()` 为 None、顶层契约不变。"""
    old = ts_mod.build_training_artifact(**_artifact_kwargs())
    old["metadata"].pop("best_iteration", None)
    path = tmp_path / "old_artifact.joblib"
    joblib.dump(old, path)
    loaded = joblib.load(path)
    assert loaded["metadata"].get("best_iteration") is None
    assert loaded["threshold"] == 0.5
    for key in (
        "model",
        "feature_names",
        "scaler_params",
        "impute_medians",
        "threshold",
        "label_type",
        "num_class",
        "positive_class",
        "label_semantics",
        "metadata",
    ):
        assert key in loaded
    assert len(loaded) == 10


# ---------------------------------------------------------------- run()（AC-4/AC-5）


class _FakeModel:
    """极简 LGBM 替身：确认 best_iteration 被真实写入 summary 与工件。"""

    def __init__(self, val_probas, test_probas, **kwargs):
        self._val = np.asarray(val_probas, dtype=float)
        self._test = np.asarray(test_probas, dtype=float)
        self.classes_ = np.array([0, 1, 2])
        self.best_score_ = {"valid_0": {"multi_logloss": 0.98}}
        self.best_iteration_ = kwargs.pop("best_iteration", 8)
        self.n_estimators_ = kwargs.pop("n_estimators", 8)
        self.feature_importances_ = np.ones(2)
        self._n = 0

    def fit(self, X, y, **kwargs):
        return self

    def predict_proba(self, X):
        self._n += 1
        src = self._val if self._n == 1 else self._test
        n = len(X)
        out = np.zeros((n, 3), dtype=float)
        p = src if len(src) == n else np.resize(src, n)
        out[:, 2] = p
        out[:, 0] = (1.0 - p) * 0.7
        out[:, 1] = (1.0 - p) * 0.3
        return out


def _make_features(n_dates=30, n_codes=2, ticker="510050.SH"):
    dates = pd.date_range("2026-09-01", periods=n_dates, freq="B")
    frames = []
    for code in range(n_codes):
        for i, d in enumerate(dates):
            frames.append(
                {
                    "trade_date": d,
                    "ts_code": ticker,
                    "f0": float(i),
                    "f1": float(i + code),
                }
            )
    return pd.DataFrame(frames).set_index(["trade_date", "ts_code"])


def _make_labels(n_dates=30, n_codes=2, ticker="510050.SH"):
    dates = pd.date_range("2026-09-01", periods=n_dates, freq="B")
    rows = []
    for code in range(n_codes):
        for i, d in enumerate(dates):
            rows.append(
                {
                    "trade_date": d,
                    "ts_code": ticker,
                    "target": (i + code) % 3,
                    "label_end_date": d + pd.Timedelta(days=10),
                }
            )
    return pd.DataFrame(rows)


class _FakeConn:
    async def execute(self, *a, **k):
        return "OK"

    async def fetch(self, *a, **k):
        return []

    async def close(self):
        return None


_PENDING: dict = {}


class _NoIterationModel(_FakeModel):
    """两个属性都不存在的模型（评审 F10）：run() 必须仍能跑完并记 None。"""

    def __init__(self, **kwargs):
        super().__init__(_PENDING["val"], _PENDING["test"], **kwargs)
        for attr in ("best_iteration_", "n_estimators_"):
            if hasattr(self, attr):
                delattr(self, attr)


class _BoundModel(_FakeModel):
    """模块级替身类：joblib 需要能 pickle 工件里的 model。"""

    def __init__(self, **kwargs):
        kwargs.setdefault("best_iteration", _PENDING.get("best_iteration", 8))
        super().__init__(_PENDING["val"], _PENDING["test"], **kwargs)


@pytest.fixture()
def patched(monkeypatch, tmp_path):
    import asyncpg

    async def _connect(**kwargs):
        return _FakeConn()

    monkeypatch.setattr(asyncpg, "connect", _connect)
    monkeypatch.setattr(ts_mod, "MODEL_DIR", tmp_path / "models")

    recorded = {}

    def _record(path, meta):
        recorded["path"] = path
        recorded["meta"] = meta
        return {"id": "fake-id"}

    monkeypatch.setattr(ts_mod.model_registry, "record", _record)

    svc = ts_mod.TrainingService(db_config={})

    async def _load_features(conn, feature_codes, etf_pool, data_start, data_end):
        return _make_features()

    async def _load_labels(conn, etf_pool, N, X, Y, data_start, data_end):
        return _make_labels()

    monkeypatch.setattr(svc, "load_features", _load_features)
    monkeypatch.setattr(svc, "load_labels", _load_labels)

    updates = {}

    async def _update_task(conn, task_id, **kwargs):
        updates["kwargs"] = kwargs
        return None

    monkeypatch.setattr(svc, "_update_task", _update_task)
    return svc, recorded, updates


def _install_model(monkeypatch, val_probas, test_probas, best_iteration=8):
    import lightgbm as lgb

    _PENDING["val"] = np.asarray(val_probas, dtype=float)
    _PENDING["test"] = np.asarray(test_probas, dtype=float)
    _PENDING["best_iteration"] = best_iteration
    monkeypatch.setattr(lgb, "LGBMClassifier", _BoundModel)


def _install_no_iteration_model(monkeypatch, val_probas, test_probas):
    import lightgbm as lgb

    _PENDING["val"] = np.asarray(val_probas, dtype=float)
    _PENDING["test"] = np.asarray(test_probas, dtype=float)
    monkeypatch.setattr(lgb, "LGBMClassifier", _NoIterationModel)


def _kwargs(task_id="task-1"):
    return dict(
        feature_codes=["f0", "f1"],
        etf_pool=["510050.SH"],
        data_start=date(2026, 9, 1),
        data_end=date(2026, 12, 31),
        train_end=date(2026, 9, 20),
        val_end=date(2026, 10, 10),
        task_id=task_id,
    )


def test_run_writes_best_iteration_to_summary_artifact_and_task(patched, monkeypatch, caplog):
    svc, recorded, updates = patched
    _install_model(monkeypatch, np.linspace(0.10, 0.14, 20), np.linspace(0.10, 0.14, 10))
    with caplog.at_level("INFO"):
        summary = _run(svc.run(**_kwargs()))

    # AC-4：summary 与落到 model_trainings.result 的是同一个值
    assert summary["best_iteration"] == 8
    assert updates["kwargs"]["result"]["best_iteration"] == 8

    # AC-1：工件 metadata 也是同一个值
    artifact = joblib.load(summary["model_path"])
    assert artifact["metadata"]["best_iteration"] == 8

    # AC-5：有一条 INFO 让人在日志里也能看到
    hits = [r for r in caplog.records if "best_iteration" in r.getMessage()]
    msgs = [r.getMessage() for r in hits]
    assert len(msgs) == 1, msgs
    # AC-5 要求 INFO：WARNING/DEBUG 都算不达标
    assert hits[0].levelno == logging.INFO, hits[0].levelno
    assert "best_iteration=8" in msgs[0]
    # n_estimators 来自 lgb 参数（默认 2000），这里只断言它被打印出来
    assert "n_estimators=" in msgs[0]
    assert "n_train=" in msgs[0]


def test_run_without_any_iteration_attributes_records_none(patched, monkeypatch, caplog):
    """两个属性都缺失时：不抛错、summary 与工件都记 None、日志能格式化 None。"""
    svc, recorded, updates = patched
    _install_no_iteration_model(monkeypatch, np.linspace(0.10, 0.14, 20), np.linspace(0.10, 0.14, 10))
    with caplog.at_level("INFO"):
        summary = _run(svc.run(**_kwargs()))

    assert summary["best_iteration"] is None
    assert updates["kwargs"]["result"]["best_iteration"] is None
    artifact = joblib.load(summary["model_path"])
    assert artifact["metadata"]["best_iteration"] is None
    msgs = [r.getMessage() for r in caplog.records if "模型复杂度" in r.getMessage()]
    assert len(msgs) == 1, msgs
    assert "best_iteration=None" in msgs[0]
