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


# T4-5.1.5.2：summary 键集契约。前端 `TrainResult` 只声明 10 个字段，
# 其中 `n_estimators` **不在** summary 里（树数只能取 best_iteration）。
# 这条断言把「前端不能读 n_estimators」这个前提变成可执行约束：
# 一旦有人往 summary 加键，本用例先红，逼迫同步前端类型与文档。
_EXPECTED_SUMMARY_KEYS = frozenset(
    {
        "model_path",
        "auc_val",
        "logloss_val",
        "auc_test",
        "auc_test_binary",
        "label_distribution",
        "label_type",
        "threshold",
        "best_iteration",
        "auc_macro_reliable",
        "val_class_counts",
        "test_class_counts",
        "macro_unreliable_classes",
    "macro_unreliable_kind",
        "features_n",
        "n_samples",
        "n_train",
        "test_signals",
        "test_win_rate",
        "feature_importance",
    }
)


def test_summary_key_set_is_exactly_the_documented_one(summary):
    """AC-5：summary 键集恰为已声明集合，且不含 n_estimators。"""
    actual = set(summary)
    assert actual == set(_EXPECTED_SUMMARY_KEYS), {
        "missing": sorted(_EXPECTED_SUMMARY_KEYS - actual),
        "unexpected": sorted(actual - set(_EXPECTED_SUMMARY_KEYS)),
    }
    assert "n_estimators" not in summary


# T4-5.1.5.2 / 评审 F7：类型闸门只能防「未声明字段」，防不住「声明了但后端不返回」。
# 这里把前端 `TrainResult` 的字段名解析出来，反向约束「前端声明的每个字段都必须真实存在」。
_TRAIN_RESULT_TS = (
    Path(__file__).resolve().parents[3].parent
    / "quant_web"
    / "src"
    / "types"
    / "api-strategy.ts"
)


_ANCHORS = {
    "TrainResult": ("auc_test", "n_samples"),
    "TrainStatus": ("task_id", "status"),
}

# 声明识别：`export interface X {` / `export interface X{` / 多余空格都算
_DECL_RE = {
    name: __import__("re").compile(rf"\bexport\s+interface\s+{name}\s*\{{")
    for name in _ANCHORS
}


def _interface_block(name: str) -> str:
    """取接口块；并要求该接口**恰好声明一次**。

    声明合并是 AC-8 的绕过口（评审二轮 M4）：追加第二个 `export interface TrainResult { ... }`
    即可塞进索引签名而检查仍绿，所以这里先钉死「只允许一个声明」。
    """
    text = _TRAIN_RESULT_TS.read_text(encoding="utf-8")
    # 声明计数用正则：`export interface X {` / `X{` / 多空格都算同一接口的又一次声明
    decls = _DECL_RE[name].findall(text)
    assert len(decls) == 1, f"{name} 声明了 {len(decls)} 次（声明合并会绕过红线）"
    start = _DECL_RE[name].search(text).end()
    end = text.index("\n}", start)
    block = text[start:end]
    for anchor in _ANCHORS[name]:
        assert anchor in block, f"{name} 块疑似被截断（缺锚点 {anchor}）"
    return block


def _train_result_block() -> str:
    return _interface_block("TrainResult")


def _train_result_fields() -> set[str]:
    import re

    block = _train_result_block()
    # 去掉行注释后再抓「可选的/必填的 字段名:」
    stripped = "\n".join(line.split("//", 1)[0] for line in block.splitlines())
    pattern = r"^\s*(?:readonly\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*\??\s*:"
    return set(re.findall(pattern, stripped, flags=re.MULTILINE))


def test_train_result_fields_are_subset_of_summary_keys():
    """前端声明的字段必须真实存在于后端 summary（防契约漂移）。"""
    fields = _train_result_fields()
    assert fields, "未能解析出 TrainResult 字段，检查解析规则是否失效"
    assert fields <= set(_EXPECTED_SUMMARY_KEYS), {
        "declared_but_missing_in_summary": sorted(fields - set(_EXPECTED_SUMMARY_KEYS))
    }


# 任意索引成员：`[key: string]` / `[k: string]` / `readonly [k: number]` /
# 模板字面量 `[key: `${string}`]` / **行内出现**（`auc_test: number | null; [key: string]: any;`）
# 四轮评审实测：行首锚点会让「行内索引成员」漏检，故不锚行首。
_INDEX_SIGNATURE_RE = r"\[\s*\w+\s*:\s*[^\]]+\]"


def test_interfaces_declare_no_index_signature():
    """红线：两个接口都不得带索引签名，否则类型闸门被抹平（评审 F1/M3、二轮建议 1）。

    用正则而非字面量匹配：`[key: string]` / `[key:string]` / `[k: string]` 都算。
    """
    from re import search

    for name in ("TrainResult", "TrainStatus"):
        block = _interface_block(name)
        # 去注释后再判：注释里写 `[key: string]` 是文档说明，不算违规
        stripped = "\n".join(line.split("//", 1)[0] for line in block.splitlines())
        hit = search(_INDEX_SIGNATURE_RE, stripped)
        assert not hit, f"{name} 出现索引成员：{hit.group(0) if hit else ''}"


# ---------------------------------------------------------------------------
# T4-6.4：登记阶段撞锁（`RegistryLockTimeout`）的可诊断行为
# 复用本文件既有的 `_FakeConn` / `_BoundModel` / 帧构造函数，避免再复制一套桩。
# ---------------------------------------------------------------------------


def _run_training_with_registry(monkeypatch, tmp_path, record_impl):
    """跑一次训练；`record_impl` 决定 `model_registry.record` 的行为。"""
    import asyncpg

    async def _connect(**kwargs):
        return _FakeConn()

    monkeypatch.setattr(asyncpg, "connect", _connect)
    monkeypatch.setattr(ts_mod, "MODEL_DIR", tmp_path / "models")
    monkeypatch.setattr(ts_mod.model_registry, "record", record_impl)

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

    return _run(
        svc.run(
            feature_codes=["f0", "f1"],
            etf_pool=["510050.SH", "510051.SH", "510052.SH"],
            data_start=date(2026, 9, 1),
            data_end=date(2026, 12, 31),
            train_end=date(2026, 9, 20),
            val_end=date(2026, 11, 10),
            task_id="task-lock-timeout",
        )
    )


def _raise_lock_timeout(path, meta=None):
    raise ts_mod.model_registry.RegistryLockTimeout(
        "等待模型注册表写锁超时（10.00s）: x.lock"
    )


def test_lock_timeout_logs_warning_with_record_hint(monkeypatch, tmp_path, caplog):
    """AC-5：撞锁 → WARNING，文案点明原因并给出可复制的补登记命令。"""
    import logging

    caplog.set_level(logging.WARNING)
    summary = _run_training_with_registry(monkeypatch, tmp_path, _raise_lock_timeout)

    text = caplog.text
    assert "模型登记跳过" in text
    # 级别也要钉住：撞锁是可自愈的时序问题，必须 WARNING 而不是 ERROR（否则日终日志
    # 会出现需要人工介入的假告警）。
    assert [
        r for r in caplog.records if r.levelno == logging.WARNING and "模型登记跳过" in r.getMessage()
    ], "撞锁必须记 WARNING"
    assert "另一进程正在写入" in text
    assert "--record" in text, "提示里必须给出可执行的补救命令"
    assert str(Path(summary["model_path"])) in text, (
        "补救命令必须带工件路径——否则运维照抄只会报「工件不存在」"
    )
    assert "模型登记失败" not in text, "撞锁不是失败：不能同时出现 ERROR 分支的文案"
    assert summary["n_train"] > 0


def test_lock_timeout_keeps_artifact_and_summary(monkeypatch, tmp_path):
    """AC-6：撞锁不改变训练结果——summary 正常返回、工件已落盘。"""
    summary = _run_training_with_registry(monkeypatch, tmp_path, _raise_lock_timeout)

    model_path = Path(summary["model_path"])
    assert model_path.exists(), "工件必须已落盘（登记失败不能连带丢工件）"
    assert summary["n_train"] == _FIT_ROWS["n_train"]


def test_other_registry_error_still_logs_error(monkeypatch, tmp_path, caplog):
    """AC-7：非锁异常仍走原 ERROR 分支（级别与文案都不能被新分支改掉）。"""
    import logging

    caplog.set_level(logging.WARNING)

    def _boom(path, meta=None):
        raise RuntimeError("disk full")

    summary = _run_training_with_registry(monkeypatch, tmp_path, _boom)

    text = caplog.text
    assert "模型登记失败（工件已落盘，需手工 record）" in text
    assert "另一进程写入" not in text
    assert [r for r in caplog.records if r.levelno == logging.ERROR], "非锁异常必须仍是 ERROR"
    assert summary["n_train"] > 0
