"""T4-5.1.4：训练登记载荷带 best_iteration。

复用 `test_training_auc_note.py` 的替身思路：从磁盘加载 `training_service`，
把 DB 换成 `_FakeConn`、模型换成可 pickle 的模块级替身，只观察
`model_registry.record(path, meta)` 收到的载荷。
"""

import asyncio
import importlib.util
import logging
import sys
from datetime import date
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
import pytest

_TS_PATH = (
    Path(__file__).resolve().parents[3]
    / "modules"
    / "strategy"
    / "services"
    / "training_service.py"
)


def _load_module():
    spec = importlib.util.spec_from_file_location("_ts_registry_payload", _TS_PATH)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


ts_mod = _load_module()


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


_PENDING: dict = {}


class _FakeModel:
    """极简 LGBM 替身；`best_iteration_` / `n_estimators_` 由 `_PENDING` 决定。"""

    def __init__(self, val_probas, test_probas, **kwargs):
        self._val = np.asarray(val_probas, dtype=float)
        self._test = np.asarray(test_probas, dtype=float)
        self.classes_ = np.array([0, 1, 2])
        self.best_score_ = {"valid_0": {"multi_logloss": 0.98}}
        self.feature_importances_ = np.ones(2)
        self._n = 0
        bi = _PENDING.get("best_iteration", 8)
        ne = _PENDING.get("n_estimators", 8)
        if bi is not _MISSING:
            self.best_iteration_ = bi
        if ne is not _MISSING:
            self.n_estimators_ = ne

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


_MISSING = object()


class _BoundModel(_FakeModel):
    """模块级替身：joblib 需要能 pickle。"""

    def __init__(self, **kwargs):
        super().__init__(_PENDING["val"], _PENDING["test"], **kwargs)


class _FakeConn:
    async def execute(self, *a, **k):
        return "OK"

    async def fetch(self, *a, **k):
        return []

    async def close(self):
        return None


def _features_frame(n_dates: int, n_codes: int):
    dates = pd.date_range("2026-09-01", periods=n_dates, freq="B")
    frames = []
    for code in range(n_codes):
        for i, d in enumerate(dates):
            frames.append(
                {
                    "trade_date": d,
                    "ts_code": f"51005{code}.SH",
                    "f0": float(i),
                    "f1": float(i + code),
                }
            )
    return pd.DataFrame(frames).set_index(["trade_date", "ts_code"])


def _labels_frame(n_dates: int, n_codes: int, pattern):
    dates = pd.date_range("2026-09-01", periods=n_dates, freq="B")
    rows = []
    for code in range(n_codes):
        for i, d in enumerate(dates):
            rows.append(
                {
                    "trade_date": d,
                    "ts_code": f"51005{code}.SH",
                    "target": pattern(i, code),
                    "label_end_date": d + pd.Timedelta(days=10),
                }
            )
    return pd.DataFrame(rows)


@pytest.fixture()
def captured(monkeypatch, tmp_path):
    """跑一次训练，返回 (record 载荷列表, run 结果, 工件路径列表)。"""
    import asyncpg

    async def _connect(**kwargs):
        return _FakeConn()

    monkeypatch.setattr(asyncpg, "connect", _connect)
    monkeypatch.setattr(ts_mod, "MODEL_DIR", tmp_path / "models")

    _PENDING["best_iteration"] = 8
    _PENDING["n_estimators"] = 37
    calls = []

    def _record(path, meta):
        calls.append({"path": Path(path), "meta": dict(meta)})
        return {"id": "fake-id"}

    monkeypatch.setattr(ts_mod.model_registry, "record", _record)

    svc = ts_mod.TrainingService(db_config={})

    async def _update_task(conn, task_id, **kwargs):
        return None

    monkeypatch.setattr(svc, "_update_task", _update_task)

    async def _load_features(conn, feature_codes, etf_pool, data_start, data_end):
        return _features_frame(60, 3)

    async def _load_labels(conn, etf_pool, N, X, Y, data_start, data_end):
        return _labels_frame(
            60, 3, lambda i, c: 1 if (i + c) % 12 == 0 else (2 if (i + c) % 2 else 0)
        )

    monkeypatch.setattr(svc, "load_features", _load_features)
    monkeypatch.setattr(svc, "load_labels", _load_labels)

    import lightgbm as lgb

    _PENDING["val"] = np.linspace(0.10, 0.40, 60)
    _PENDING["test"] = np.linspace(0.10, 0.40, 27)
    monkeypatch.setattr(lgb, "LGBMClassifier", _BoundModel)

    kwargs = dict(
        feature_codes=["f0", "f1"],
        etf_pool=["510050.SH", "510051.SH", "510052.SH"],
        data_start=date(2026, 9, 1),
        data_end=date(2026, 12, 31),
        train_end=date(2026, 9, 20),
        val_end=date(2026, 11, 10),
        task_id="task-registry",
    )
    result = _run(svc.run(**kwargs))
    return calls, result, sorted((tmp_path / "models").glob("*.joblib"))


def test_payload_carries_best_iteration_from_artifact(captured):
    """AC-1：载荷的 best_iteration 与工件 metadata 同值。"""
    calls, result, files = captured
    assert len(calls) == 1, calls
    meta = calls[0]["meta"]
    assert meta["best_iteration"] == 8
    assert len(files) == 1
    artifact = joblib.load(files[0])
    assert meta["best_iteration"] == artifact["metadata"]["best_iteration"]
    assert result["best_iteration"] == 8
    # 夹具刻意让 n_estimators_=37：载荷若误读 n_estimators_ 会立即失败
    assert meta["best_iteration"] != 37


def test_payload_falls_back_to_n_estimators_when_best_iteration_is_zero(
    monkeypatch, tmp_path
):
    """AC-1b：LightGBM 未早停时 `best_iteration_=0`，载荷须与工件同样回退到 37。"""
    import asyncpg

    async def _connect(**kwargs):
        return _FakeConn()

    monkeypatch.setattr(asyncpg, "connect", _connect)
    monkeypatch.setattr(ts_mod, "MODEL_DIR", tmp_path / "models")
    calls = []
    monkeypatch.setattr(
        ts_mod.model_registry,
        "record",
        lambda path, meta: calls.append({"path": Path(path), "meta": dict(meta)})
        or {"id": "fake"},
    )
    svc = ts_mod.TrainingService(db_config={})

    async def _update_task(conn, task_id, **kwargs):
        return None

    monkeypatch.setattr(svc, "_update_task", _update_task)
    monkeypatch.setattr(
        svc, "load_features", lambda *a, **k: _async(_features_frame(60, 3))
    )
    monkeypatch.setattr(
        svc,
        "load_labels",
        lambda *a, **k: _async(
            _labels_frame(
                60,
                3,
                lambda i, c: 1 if (i + c) % 12 == 0 else (2 if (i + c) % 2 else 0),
            )
        ),
    )

    import lightgbm as lgb

    _PENDING["val"] = np.linspace(0.10, 0.40, 60)
    _PENDING["test"] = np.linspace(0.10, 0.40, 27)
    _PENDING["best_iteration"] = 0
    _PENDING["n_estimators"] = 37
    try:
        monkeypatch.setattr(lgb, "LGBMClassifier", _BoundModel)
        result = _run(
            svc.run(
                feature_codes=["f0", "f1"],
                etf_pool=["510050.SH", "510051.SH", "510052.SH"],
                data_start=date(2026, 9, 1),
                data_end=date(2026, 12, 31),
                train_end=date(2026, 9, 20),
                val_end=date(2026, 11, 10),
                task_id="task-zero",
            )
        )
    finally:
        _PENDING["best_iteration"] = 8
        _PENDING["n_estimators"] = 37

    assert len(calls) == 1
    meta = calls[0]["meta"]
    files = sorted((tmp_path / "models").glob("*.joblib"))
    assert len(files) == 1
    artifact = joblib.load(files[0])
    assert meta["best_iteration"] == 37
    assert meta["best_iteration"] == artifact["metadata"]["best_iteration"] == 37
    assert result["best_iteration"] == 37


def test_payload_keeps_existing_eight_keys(captured):
    """AC-4：既有 8 键一个不少（新增只有 best_iteration）。"""
    calls, _, _ = captured
    meta = calls[0]["meta"]
    for key in (
        "label_type",
        "num_class",
        "positive_class",
        "auc_val",
        "auc_test",
        "threshold",
        "train_end",
        "val_end",
    ):
        assert key in meta, key
    assert set(meta) == {
        "label_type",
        "num_class",
        "positive_class",
        "auc_val",
        "auc_test",
        "threshold",
        "train_end",
        "val_end",
        "best_iteration",
    }


def test_payload_none_for_model_without_attributes(monkeypatch, tmp_path):
    """AC-2（独立跑）：两个属性都缺失 → None。"""
    import asyncpg

    async def _connect(**kwargs):
        return _FakeConn()

    monkeypatch.setattr(asyncpg, "connect", _connect)
    monkeypatch.setattr(ts_mod, "MODEL_DIR", tmp_path / "models")
    calls = []
    monkeypatch.setattr(
        ts_mod.model_registry,
        "record",
        lambda path, meta: calls.append(dict(meta)) or {"id": "fake"},
    )
    svc = ts_mod.TrainingService(db_config={})

    async def _update_task(conn, task_id, **kwargs):
        return None

    monkeypatch.setattr(svc, "_update_task", _update_task)
    monkeypatch.setattr(
        svc,
        "load_features",
        lambda *a, **k: _async(_features_frame(60, 3)),
    )
    monkeypatch.setattr(
        svc,
        "load_labels",
        lambda *a, **k: _async(
            _labels_frame(
                60,
                3,
                lambda i, c: 1 if (i + c) % 12 == 0 else (2 if (i + c) % 2 else 0),
            )
        ),
    )

    import lightgbm as lgb

    _PENDING["val"] = np.linspace(0.10, 0.40, 60)
    _PENDING["test"] = np.linspace(0.10, 0.40, 27)
    _PENDING["best_iteration"] = _MISSING
    _PENDING["n_estimators"] = _MISSING
    try:
        monkeypatch.setattr(lgb, "LGBMClassifier", _BoundModel)
        _run(
            svc.run(
                feature_codes=["f0", "f1"],
                etf_pool=["510050.SH", "510051.SH", "510052.SH"],
                data_start=date(2026, 9, 1),
                data_end=date(2026, 12, 31),
                train_end=date(2026, 9, 20),
                val_end=date(2026, 11, 10),
                task_id="task-none",
            )
        )
    finally:
        _PENDING["best_iteration"] = 8
        _PENDING["n_estimators"] = 8

    assert len(calls) == 1
    assert "best_iteration" in calls[0]
    assert calls[0]["best_iteration"] is None


def test_registry_failure_keeps_artifact_and_run(monkeypatch, tmp_path, caplog):
    """AC-3：登记抛错 → run 不抛、工件仍在、日志含提示。"""
    import asyncpg

    async def _connect(**kwargs):
        return _FakeConn()

    monkeypatch.setattr(asyncpg, "connect", _connect)
    monkeypatch.setattr(ts_mod, "MODEL_DIR", tmp_path / "models")

    def _boom(path, meta):
        raise RuntimeError("registry down")

    monkeypatch.setattr(ts_mod.model_registry, "record", _boom)
    svc = ts_mod.TrainingService(db_config={})

    async def _update_task(conn, task_id, **kwargs):
        return None

    monkeypatch.setattr(svc, "_update_task", _update_task)
    monkeypatch.setattr(
        svc, "load_features", lambda *a, **k: _async(_features_frame(60, 3))
    )
    monkeypatch.setattr(
        svc,
        "load_labels",
        lambda *a, **k: _async(
            _labels_frame(
                60,
                3,
                lambda i, c: 1 if (i + c) % 12 == 0 else (2 if (i + c) % 2 else 0),
            )
        ),
    )

    import lightgbm as lgb

    _PENDING["val"] = np.linspace(0.10, 0.40, 60)
    _PENDING["test"] = np.linspace(0.10, 0.40, 27)
    monkeypatch.setattr(lgb, "LGBMClassifier", _BoundModel)

    with caplog.at_level(logging.ERROR):
        result = _run(
            svc.run(
                feature_codes=["f0", "f1"],
                etf_pool=["510050.SH", "510051.SH", "510052.SH"],
                data_start=date(2026, 9, 1),
                data_end=date(2026, 12, 31),
                train_end=date(2026, 9, 20),
                val_end=date(2026, 11, 10),
                task_id="task-boom",
            )
        )

    assert result["best_iteration"] == 8
    assert list((tmp_path / "models").glob("*.joblib"))
    assert any("模型登记失败" in r.getMessage() for r in caplog.records)


def _async(value):
    async def _coro():
        return value

    return _coro()
