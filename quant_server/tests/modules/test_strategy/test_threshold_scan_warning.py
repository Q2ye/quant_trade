"""T4-5.1.1：阈值扫描全部不可达时必须告警（不得静默回落 0.50）。

覆盖点：
* AC-1/AC-2：val 概率全部低于候选下界 → 1 条 WARNING，含候选个数与概率区间。
* AC-3：存在可达候选 → 不告警，且 best_t 与优化结果一致。
* AC-4：工件契约不变（threshold 为 float，既有键齐全）。
* 候选区间数值未被改动（回归锚点）。
"""

from __future__ import annotations

import asyncio
import importlib.util
import io
import sys
import types
import uuid
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

QS_ROOT = Path(__file__).resolve().parents[3]
MODULE_PATH = QS_ROOT / "modules" / "strategy" / "services" / "training_service.py"


def _load_module():
    name = f"t451w_training_service_{uuid.uuid4().hex[:8]}"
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


class _FakeModel:
    """极简 LGBM 替身：按预设的 val/test 概率返回 predict_proba。"""

    def __init__(self, val_probas, test_probas, **kwargs):
        self._val = np.asarray(val_probas, dtype=float)
        self._test = np.asarray(test_probas, dtype=float)
        self.classes_ = np.array([0, 1, 2])
        self.best_score_ = {"valid_0": {"multi_logloss": 0.98}}
        self.best_iteration_ = 8
        self.n_estimators_ = 8
        self.feature_importances_ = np.ones(2)
        self._n = 0

    def fit(self, X, y, **kwargs):
        return self

    def predict_proba(self, X):
        # 第一次调用是 val（阈值扫描），第二次是 test（评估）
        self._n += 1
        src = self._val if self._n == 1 else self._test
        n = len(X)
        out = np.zeros((n, 3), dtype=float)
        if len(src) == n:
            p = src
        else:  # 长度不匹配时重复/截断，保证形状对齐
            p = np.resize(src, n)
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
    df = pd.DataFrame(frames).set_index(["trade_date", "ts_code"])
    return df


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


@pytest.fixture()
def patched(monkeypatch, tmp_path):
    """把 run() 的外部依赖换成替身；返回 (service, 可调参数)。"""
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
    return svc, recorded


_PENDING: dict = {}


class _BoundModel(_FakeModel):
    """模块级替身类：joblib 需要能 pickle 工件里的 model。"""

    def __init__(self, **kwargs):
        super().__init__(_PENDING["val"], _PENDING["test"], **kwargs)


def _install_model(monkeypatch, val_probas, test_probas):
    import lightgbm as lgb

    _PENDING["val"] = np.asarray(val_probas, dtype=float)
    _PENDING["test"] = np.asarray(test_probas, dtype=float)
    monkeypatch.setattr(lgb, "LGBMClassifier", _BoundModel)


def _kwargs():
    return dict(
        feature_codes=["f0", "f1"],
        etf_pool=["510050.SH"],
        data_start=date(2026, 9, 1),
        data_end=date(2026, 12, 31),
        train_end=date(2026, 9, 20),
        val_end=date(2026, 10, 10),
    )


# ---------------------------------------------------------------- 不可达场景


def test_unreachable_thresholds_emit_single_warning(patched, monkeypatch, caplog):
    svc, _ = patched
    # val 概率全部低于候选下界 0.30（实测现库形态 0.1050~0.1407）
    _install_model(monkeypatch, np.full(20, 0.105039), np.full(10, 0.116559))
    with caplog.at_level("WARNING"):
        out = _run(svc.run(**_kwargs()))
    warns = [r for r in caplog.records if "阈值扫描" in r.getMessage()]
    assert len(warns) == 1, [r.getMessage() for r in caplog.records]
    assert "不可达" in warns[0].getMessage()
    assert out["threshold"] == 0.50


def test_unreachable_warning_carries_candidate_count_and_range(patched, monkeypatch, caplog):
    svc, _ = patched
    _install_model(monkeypatch, np.linspace(0.10, 0.14, 20), np.linspace(0.10, 0.14, 10))
    with caplog.at_level("WARNING"):
        _run(svc.run(**_kwargs()))
    msg = next(r.getMessage() for r in caplog.records if "阈值扫描" in r.getMessage())
    assert "候选 31 个" in msg
    assert "0.30~0.90" in msg
    assert "0.100000" in msg and "0.140000" in msg
    assert "回落 0.50" in msg


# ---------------------------------------------------------------- 可达场景


def test_reachable_thresholds_are_silent_and_pick_best(patched, monkeypatch, caplog):
    svc, _ = patched
    # 前 10 个 val 样本给高概率（class2），后 10 个给低概率
    val = np.concatenate([np.full(10, 0.80), np.full(10, 0.10)])
    _install_model(monkeypatch, val, np.linspace(0.1, 0.2, 10))
    with caplog.at_level("DEBUG"):
        out = _run(svc.run(**_kwargs()))
    msgs = [r.getMessage() for r in caplog.records if "阈值扫描" in r.getMessage()]
    assert msgs == []
    assert 0.30 <= out["threshold"] <= 0.90


def test_candidate_grid_unchanged():
    """回归锚点：候选区间与步长数值必须与改动前逐个相同。

    注意：`np.arange(0.30, 0.90, 0.02)` 的末项是 0.9000000000000006（浮点累积），
    共 31 项、覆盖 0.30~0.90——本 REQ 刻意不动这个既有事实（改它等于改阈值口径）。
    """
    grid = ts_mod.THRESHOLD_CANDIDATES
    assert len(grid) == 31
    assert float(grid[0]) == pytest.approx(0.30)
    assert float(grid[1]) == pytest.approx(0.32)
    assert float(grid[-1]) == pytest.approx(0.90, abs=1e-9)
    assert float(grid[-1]) > 0.90  # 浮点累积导致略超上界


class _CountingGrid(list):
    """可计数的假网格：Python 侧支持 len/index，__iter__ 记次数。"""

    def __init__(self, values):
        super().__init__(values)
        self.iterations = 0

    def __iter__(self):
        for v in super().__iter__():
            self.iterations += 1
            yield v


def test_warning_count_follows_grid_length(patched, monkeypatch, caplog):
    """R5：日志里的「候选 N 个」必须来自网格长度，不能是硬编码常数。"""
    svc, _ = patched
    monkeypatch.setattr(ts_mod, "THRESHOLD_CANDIDATES", [0.30, 0.40, 0.50, 0.60])
    _install_model(monkeypatch, np.full(20, 0.10), np.full(10, 0.10))
    with caplog.at_level("WARNING"):
        _run(svc.run(**_kwargs()))
    msg = next(r.getMessage() for r in caplog.records if "阈值扫描" in r.getMessage())
    assert "候选 4 个" in msg
    assert "0.30~0.60" in msg


def test_loop_iterates_exactly_len_grid(patched, monkeypatch):
    """F4：循环次数必须等于 len(网格)——否则日志个数与真实扫描档位会漂移。"""
    svc, _ = patched
    grid = _CountingGrid([0.30, 0.40, 0.50])
    monkeypatch.setattr(ts_mod, "THRESHOLD_CANDIDATES", grid)
    _install_model(monkeypatch, np.full(20, 0.50), np.full(10, 0.50))
    _run(svc.run(**_kwargs()))
    assert grid.iterations == len(grid) == 3


def test_loop_follows_the_constant_grid(patched, monkeypatch):
    """日志与循环必须同源：改常量后循环也要跟着变（防「日志说 31、循环跑别的」）。"""
    svc, _ = patched
    monkeypatch.setattr(ts_mod, "THRESHOLD_CANDIDATES", np.array([0.10, 0.20]))
    _install_model(monkeypatch, np.full(20, 0.50), np.full(10, 0.50))
    out = _run(svc.run(**_kwargs()))
    # 只有 0.10/0.20 两个候选可达 → 选中的阈值必在其中（若循环用内联 arange 则会出 0.30+）
    assert min(abs(out["threshold"] - 0.10), abs(out["threshold"] - 0.20)) < 1e-9


def test_artifact_contract_unchanged(patched, monkeypatch, tmp_path):
    svc, recorded = patched
    _install_model(monkeypatch, np.full(20, 0.105039), np.full(10, 0.116559))
    out = _run(svc.run(**_kwargs()))
    assert isinstance(out["threshold"], float)
    assert out["label_type"] == "ternary"
    assert out["label_distribution"]["counts"] is not None
    # 工件已落盘且带既有契约键
    import joblib

    art = joblib.load(recorded["path"])
    for key in ("model", "feature_names", "scaler_params", "impute_medians", "threshold",
                "label_type", "num_class", "positive_class", "metadata"):
        assert key in art, key
    assert float(art["threshold"]) == 0.50
