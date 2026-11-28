"""T4-5.1.5：`summary` 必须给出训练段行数 `n_train`（与 `n_samples` 区分）。

复用 `test_training_registry_payload.py` 的替身思路：从磁盘加载
`training_service`，DB 换成 `_FakeConn`，模型换成可 pickle 的模块级替身；
用 `fit()` 收到的 `X` 行数作为「训练段行数」的独立事实来源。
"""

import asyncio
import importlib.util
import sys
from datetime import date
from pathlib import Path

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
    spec = importlib.util.spec_from_file_location("_ts_n_train", _TS_PATH)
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


_FIT_ROWS: dict = {}


class _BoundModel:
    """模块级替身（joblib 需可 pickle）；把 fit 的样本行数记进 `_FIT_ROWS`。"""

    def __init__(self, **kwargs):
        self.classes_ = np.array([0, 1, 2])
        self.best_score_ = {"valid_0": {"multi_logloss": 0.98}}
        self.feature_importances_ = np.ones(2)
        self.best_iteration_ = 8
        self.n_estimators_ = 8
        self._n = 0

    def fit(self, X, y, **kwargs):
        _FIT_ROWS["n_train"] = int(len(X))
        return self

    def predict_proba(self, X):
        self._n += 1
        n = len(X)
        out = np.zeros((n, 3), dtype=float)
        out[:, 2] = 0.30
        out[:, 0] = 0.49
        out[:, 1] = 0.21
        return out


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
def summary(monkeypatch, tmp_path):
    import asyncpg

    async def _connect(**kwargs):
        return _FakeConn()

    monkeypatch.setattr(asyncpg, "connect", _connect)
    monkeypatch.setattr(ts_mod, "MODEL_DIR", tmp_path / "models")
    monkeypatch.setattr(
        ts_mod.model_registry, "record", lambda path, meta: {"id": "fake"}
    )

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

    monkeypatch.setattr(lgb, "LGBMClassifier", _BoundModel)
    _FIT_ROWS.clear()

    return _run(
        svc.run(
            feature_codes=["f0", "f1"],
            etf_pool=["510050.SH", "510051.SH", "510052.SH"],
            data_start=date(2026, 9, 1),
            data_end=date(2026, 12, 31),
            train_end=date(2026, 9, 20),
            val_end=date(2026, 11, 10),
            task_id="task-n-train",
        )
    )


def test_summary_contains_n_train_equal_to_fit_rows(summary):
    """AC-1：`summary["n_train"]` 等于 `model.fit` 实际收到的行数。"""
    assert "n_train" in summary, sorted(summary)
    assert summary["n_train"] == _FIT_ROWS["n_train"]
    assert summary["n_train"] > 0


def test_n_train_never_exceeds_n_samples(summary):
    """AC-2：`n_train <= n_samples`（train 是合并样本的子集）。"""
    assert {"n_train", "n_samples"} <= set(summary)
    assert 0 < summary["n_train"] <= summary["n_samples"]
