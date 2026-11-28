import asyncio
import importlib.util
import re
import sys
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
    name = f"t451auc_training_service_{uuid.uuid4().hex[:8]}"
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


def _msg(record) -> str:
    """日志正文（兼容延迟格式化与已格式化两种记录）。"""
    try:
        return record.getMessage()
    except Exception:  # noqa: BLE001 - 仅测试辅助
        return str(record.msg)


# ---------------------------------------------------------------- 纯函数（AC-1/AC-3）


def test_macro_reliability_flags_rare_class():
    reliable, rare = ts_mod._macro_reliability({0: 70, 1: 11, 2: 44})
    assert reliable is False
    assert rare == (1,)


def test_macro_reliability_all_above_threshold():
    reliable, rare = ts_mod._macro_reliability({0: 30, 1: 30, 2: 30})
    assert reliable is True
    assert rare == ()


def test_boundary_equal_to_threshold_is_reliable():
    """恰好等于阈值算可信（`<` 而非 `<=`）——改边界必须让这条转红。"""
    assert ts_mod._macro_reliability({0: 20, 1: 20, 2: 20}) == (True, ())


def test_boundary_one_below_threshold_is_unreliable():
    reliable, rare = ts_mod._macro_reliability({0: 19, 1: 20, 2: 20})
    assert reliable is False
    assert rare == (0,)


def test_missing_classes_count_as_zero():
    """缺类按 0 计（保守：宁可标不可靠）。"""
    assert ts_mod._macro_reliability({}) == (False, (0, 1, 2))
    assert ts_mod._macro_reliability({0: 20, 2: 20}) == (False, (1,))


@pytest.mark.parametrize(
    "counts",
    [
        {0: "abc", 1: None, 2: True},
        {0: -1, 1: 20, 2: 20},
        {0: float("nan"), 1: 20, 2: 20},
        None,
    ],
)
def test_dirty_or_absent_counts_are_unreliable(counts):
    reliable, rare = ts_mod._macro_reliability(counts)
    assert reliable is False
    assert rare != ()


def test_threshold_constant_is_single_source():
    """阈值必须来自模块常量（函数默认值即该常量），禁止两处各写字面量。"""
    assert ts_mod.MIN_CLASS_COUNT_FOR_MACRO == 20
    # keyword-only 参数的默认值在 __kwdefaults__（不是 __defaults__）
    kwargs = ts_mod._macro_reliability.__kwdefaults__
    assert kwargs == {"min_count": ts_mod.MIN_CLASS_COUNT_FOR_MACRO}


def test_string_keys_are_normalized_not_dropped():
    """JSONB/pickle 读回来的类频键是字符串——必须归一，不能当成「全类缺计数」。"""
    assert ts_mod._macro_reliability({"0": 30, "1": 30, "2": 30}) == (True, ())
    assert ts_mod._macro_reliability({"0": 30, "1": 3, "2": 30}) == (False, (1,))


def test_bool_count_is_treated_as_zero_not_one():
    """bool 是 int 子类：`int(True) == 1`，若不过滤会让「有无」蒙混成「1 个样本」。

    用 min_count=1 区分：按 0 计 → class0 稀少（unreliable且含 0）；按 1 计 → 三类都够。
    """
    assert ts_mod._macro_reliability({0: True, 1: 1, 2: 1}, min_count=1) == (
        False,
        (0,),
    )

def test_kind_is_none_when_all_classes_reach_threshold():
    """AC-1：三类都达标 → 成因 `None`。"""
    assert ts_mod._macro_unreliable_kind({0: 30, 1: 30, 2: 30}) is None
    assert ts_mod._macro_unreliable_kind({0: 20, 1: 20, 2: 20}) is None


def test_kind_is_sample_size_when_total_cannot_cover_all_classes():
    """AC-2：总量 < 3×阈值 → `sample_size`（与哪几类稀无关）。"""
    assert ts_mod._macro_unreliable_kind({0: 9, 1: 9, 2: 9}) == "sample_size"
    # 只有两个稀类，但总量 59 < 60，仍属结构性不足
    assert ts_mod._macro_unreliable_kind({0: 20, 1: 19, 2: 20}) == "sample_size"


def test_kind_is_class_imbalance_when_total_sufficient():
    """AC-3：总量够（≥60）但存在稀类 → `class_imbalance`。"""
    assert ts_mod._macro_unreliable_kind({0: 30, 1: 8, 2: 30}) == "class_imbalance"
    assert ts_mod._macro_unreliable_kind({0: 60, 1: 0, 2: 60}) == "class_imbalance"


def test_kind_threshold_comes_from_argument():
    """`min_count` 参数必须同时影响判据与成因（挡住写死 20）。"""
    counts = {0: 12, 1: 12, 2: 12}  # 总量 36
    assert ts_mod._macro_unreliable_kind(counts, min_count=20) == "sample_size"
    assert ts_mod._macro_unreliable_kind(counts, min_count=10) is None


def test_kind_ignores_dirty_counts_like_reliability():
    """脏计数与 `_macro_reliability` 同口径：bool 丢弃、不可解析跳过。"""
    assert ts_mod._macro_unreliable_kind(None) == "sample_size"
    # bool 值按「缺失」丢弃：{0: True, 1: 5, 2: 5} 总量 10 < 60 → 样本量不足
    assert ts_mod._macro_unreliable_kind({0: True, 1: 5, 2: 5}) == "sample_size"
    # 同一规则在边界上：丢弃 bool 后总量恰为 60 → 属类失衡，不属样本量不足
    assert ts_mod._macro_unreliable_kind({0: True, 1: 30, 2: 30}) == "class_imbalance"
    assert ts_mod._macro_unreliable_kind({"0": 30, "1": 30, "2": 30}) is None


def test_min_count_argument_overrides_constant():
    assert ts_mod._macro_reliability({0: 5, 1: 5, 2: 5}, min_count=5) == (True, ())


# ---------------------------------------------------------------- 工件（AC-4/AC-5）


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
        n_train=32,
        label_n=10,
        label_x=0.03,
        label_y=-0.05,
    )
    kwargs.update(overrides)
    return kwargs


def test_artifact_records_macro_fields():
    art = ts_mod.build_training_artifact(
        auc_macro_reliable=False,
        val_class_counts={0: 42, 1: 3, 2: 45},
        **_artifact_kwargs(),
    )
    meta = art["metadata"]
    assert meta["auc_macro_reliable"] is False
    assert meta["val_class_counts"] == {0: 42, 1: 3, 2: 45}
    # 隔离：没传 test 计数时不能被回退成 val（否则消费者分不清哪组是判据）
    assert meta["test_class_counts"] is None


def test_artifact_defaults_to_none_for_old_callers():
    meta = ts_mod.build_training_artifact(**_artifact_kwargs())["metadata"]
    assert meta["auc_macro_reliable"] is None
    assert meta["val_class_counts"] is None
    assert meta["test_class_counts"] is None


def test_artifact_keeps_test_and_val_counts_independent():
    """只传 test 时 `val_class_counts` 必须是 None（反向隔离）。"""
    meta = ts_mod.build_training_artifact(
        auc_macro_reliable=False,
        test_class_counts={0: 106, 1: 8, 2: 114},
        **_artifact_kwargs(),
    )["metadata"]
    assert meta["test_class_counts"] == {0: 106, 1: 8, 2: 114}
    assert meta["val_class_counts"] is None


def test_artifact_cleans_dirty_counts_without_raising():
    """工件侧清洗：布尔/不可转/字符串键都不能让组装抛错。"""
    art = ts_mod.build_training_artifact(
        auc_macro_reliable=True,
        val_class_counts={0: True, 1: 20, "2": 21, "x": 5, 3: None},
        test_class_counts={0: "abc", 1: 20.0},
        **_artifact_kwargs(),
    )
    meta = art["metadata"]
    assert meta["auc_macro_reliable"] is True
    assert meta["val_class_counts"] == {1: 20, 2: 21}
    assert meta["test_class_counts"] == {1: 20}


def test_artifact_rejects_unknown_kind():
    """AC-7：非法成因数按 None 落盘，合法值原样保留（评审 P3-1 的 M4 缺口）。"""
    bogus = ts_mod.build_training_artifact(
        auc_macro_reliable=False,
        macro_unreliable_kind="bogus",
        **_artifact_kwargs(),
    )["metadata"]
    assert bogus["macro_unreliable_kind"] is None

    for kind in ("sample_size", "class_imbalance"):
        kept = ts_mod.build_training_artifact(
            auc_macro_reliable=False,
            macro_unreliable_kind=kind,
            **_artifact_kwargs(),
        )["metadata"]
        assert kept["macro_unreliable_kind"] == kind


def test_sample_size_note_follows_threshold_constant(patched, monkeypatch, caplog):
    """AC-4：`3×N` 中的 N 必须取自模块常量（评审 P3-1 的 M7 缺口）。"""
    svc = patched
    # 阈值提到 10：27 行 < 3×10 = 30 → 仍属样本量不足，但文案必须写 3×10 而不是 3×20
    monkeypatch.setattr(ts_mod, "MIN_CLASS_COUNT_FOR_MACRO", 10)
    _prepare(svc, monkeypatch, pattern=lambda i, c: (i + c) % 3)
    _install_model(monkeypatch, n_val=90, n_test=27)
    with caplog.at_level("INFO"):
        summary = _run(svc.run(**_kwargs()))

    lines = [_msg(r) for r in caplog.records if "测试集: AUC(ovr-macro)" in r.getMessage()]
    assert len(lines) == 1, lines
    assert "test 仅 27 行 < 3×10，样本量不足" in lines[0]
    assert "3×20" not in lines[0]
    assert summary["macro_unreliable_kind"] == "sample_size"


def test_kind_total_branch_uses_min_count_argument():
    """AC-3：总量分支必须用传入的 `min_count`，不能写死模块常量（M8 缺口）。"""
    ts_mod = _load_module()
    # 总量 40，三类都 < 20，但按 min_count=7 已达标 → 类失衡（写死 60 会误判 sample_size）
    assert ts_mod._macro_unreliable_kind({0: 30, 1: 5, 2: 5}, min_count=7) == (
        "class_imbalance"
    )
    # 同数据在默认阈值下总量 40 < 60 → 样本量不足
    assert ts_mod._macro_unreliable_kind({0: 30, 1: 5, 2: 5}) == "sample_size"


def test_kind_counts_only_classes_zero_to_two():
    """AC-2：总量只统计 class0/1/2，越界键不得补足总量（M9 缺口）。"""
    ts_mod = _load_module()
    # 0..2 合计 59 < 60 → 样本量不足；若按 .values() 求和会得 159 → 误判类失衡
    assert ts_mod._macro_unreliable_kind({0: 20, 1: 19, 2: 20, 3: 100}) == "sample_size"
    assert ts_mod._macro_reliability({0: 20, 1: 19, 2: 20, 3: 100}) == (False, (1,))


def test_artifact_macro_fields_survive_roundtrip_for_readers(tmp_path):
    """AC-5 消费侧：从磁盘读回后用 `.get()` 取，缺失也不炸（旧工件无这些键）。"""
    old = ts_mod.build_training_artifact(**_artifact_kwargs())
    new_path = tmp_path / "new.joblib"
    joblib.dump(
        ts_mod.build_training_artifact(
            auc_macro_reliable=False,
            test_class_counts={0: 42, 1: 2, 2: 45},
            **_artifact_kwargs(),
        ),
        new_path,
    )
    loaded = joblib.load(new_path)["metadata"]
    assert loaded.get("test_class_counts") == {0: 42, 1: 2, 2: 45}
    assert old["metadata"].get("test_class_counts") is None


# ---------------------------------------------------------------- run()（AC-1/AC-2/AC-4）


class _FakeModel:
    """极简 LGBM 替身：val 与 test 两次 `predict_proba` 分别返回不同分布。"""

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
        self._n += 1
        src = self._val if self._n == 1 else self._test
        n = len(X)
        out = np.zeros((n, 3), dtype=float)
        p = src if len(src) == n else np.resize(src, n)
        out[:, 2] = p
        out[:, 0] = (1.0 - p) * 0.7
        out[:, 1] = (1.0 - p) * 0.3
        return out


class _BoundModel(_FakeModel):
    """模块级替身：joblib 需要能 pickle 工件里的 model。"""

    def __init__(self, **kwargs):
        super().__init__(_PENDING["val"], _PENDING["test"], **kwargs)


_PENDING: dict = {}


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
def patched(monkeypatch, tmp_path):
    import asyncpg

    async def _connect(**kwargs):
        return _FakeConn()

    monkeypatch.setattr(asyncpg, "connect", _connect)
    monkeypatch.setattr(ts_mod, "MODEL_DIR", tmp_path / "models")

    def _record(path, meta):
        return {"id": "fake-id"}

    monkeypatch.setattr(ts_mod.model_registry, "record", _record)

    svc = ts_mod.TrainingService(db_config={})

    async def _update_task(conn, task_id, **kwargs):
        return None

    monkeypatch.setattr(svc, "_update_task", _update_task)
    return svc


def _prepare(svc, monkeypatch, *, pattern, n_codes: int = 3, n_dates: int = 60):
    """把 features/labels 换成可控分布：`pattern(i, code)` 决定 target。"""

    async def _load_features(conn, feature_codes, etf_pool, data_start, data_end):
        return _features_frame(n_dates, n_codes)

    async def _load_labels(conn, etf_pool, N, X, Y, data_start, data_end):
        return _labels_frame(n_dates, n_codes, pattern)

    monkeypatch.setattr(svc, "load_features", _load_features)
    monkeypatch.setattr(svc, "load_labels", _load_labels)


def _install_model(monkeypatch, n_val: int, n_test: int):
    import lightgbm as lgb

    _PENDING["val"] = np.linspace(0.10, 0.40, n_val)
    _PENDING["test"] = np.linspace(0.10, 0.40, n_test)
    monkeypatch.setattr(lgb, "LGBMClassifier", _BoundModel)


def _kwargs(val_end=date(2026, 11, 10)):
    return dict(
        feature_codes=["f0", "f1"],
        etf_pool=["510050.SH", "510051.SH", "510052.SH"],
        data_start=date(2026, 9, 1),
        data_end=date(2026, 12, 31),
        train_end=date(2026, 9, 20),
        val_end=val_end,
        task_id="task-auc",
    )


def test_run_flags_unreliable_macro_in_log_and_summary(patched, monkeypatch, caplog):
    """AC-1/AC-4：test 中 class1 只有 8 例 → 日志点名 + summary/工件同源。

    判据是 **test** 类频（宏平均算在 test 上）；val 的 `{32,3,34}` 只作对照留档。
    """
    svc = patched
    # 120 个交易日 + val_end=10/31 → test {106, 8, 114}：只有 class1 不足 20，能隔离单类稀
    _prepare(
        svc,
        monkeypatch,
        pattern=lambda i, c: 1 if (i + c) % 30 == 0 else (2 if (i + c) % 2 else 0),
        n_dates=120,
    )
    _install_model(monkeypatch, n_val=69, n_test=228)
    with caplog.at_level("INFO"):
        summary = _run(svc.run(**_kwargs(val_end=date(2026, 10, 31))))

    wr_pct = summary["test_win_rate"] * 100
    # 判定与 summary 一致（判据=test 计数）；两组计数必须是完整字典、互不串位
    assert summary["test_class_counts"] == {0: 106, 1: 8, 2: 114}
    assert summary["val_class_counts"] == {0: 32, 1: 3, 2: 34}
    assert summary["auc_macro_reliable"] is False
    assert summary["macro_unreliable_classes"] == [1]

    # 日志同一行里点名 class1 与其 test 例数
    lines = [_msg(r) for r in caplog.records if "测试集: AUC(ovr-macro)" in r.getMessage()]
    assert len(lines) == 1, lines
    assert "宏平均不可靠" in lines[0]
    assert "test 中 class1 仅 8 例" in lines[0]
    assert "< 20" in lines[0]
    # 整行相等：字段名、精度、分隔符、不可靠说明（含标点与结尾）都要锁死，
    # 否则「说明里换行」「尾部追加内容」「冒号改感叹号」都能逃逸。
    assert "\n" not in lines[0]
    expected = (
        f"测试集: AUC(ovr-macro)={summary['auc_test']:.4f} / "
        f"AUC(class2)={summary['auc_test_binary']:.4f}, "
        f"signals={summary['test_signals']}, win_rate={wr_pct:.1f}%"
        "（宏平均不可靠：test 中 class1 仅 8 例 < 20）"
    )
    assert lines[0] == expected, (lines[0], expected)

    # 工件 metadata 与 summary 同源（两组计数都在）
    meta = joblib.load(summary["model_path"])["metadata"]
    assert meta["auc_macro_reliable"] is False
    assert meta["test_class_counts"] == {0: 106, 1: 8, 2: 114}
    assert meta["val_class_counts"] == {0: 32, 1: 3, 2: 34}


#: 改动前的日志格式（逐字锁定：字段名、分隔符、精度、结尾）。AC-2 要的就是「可靠时完全不变」。
LEGACY_LOG_RE = re.compile(
    r"^测试集: AUC\(ovr-macro\)=\d\.\d{4} / AUC\(class2\)=\d\.\d{4}, "
    r"signals=\d+, win_rate=\d+\.\d%$"
)


def test_run_keeps_log_clean_when_macro_reliable(patched, monkeypatch, caplog):
    """AC-2/AC-4：test 三类都 ≥ 阈值时日志**逐字**与改动前一致，判定为 True。"""
    svc = patched
    # 150 个交易日 → val 90 行 {30,30,30}、test 297 行 {99,99,99}，两类都够
    _prepare(svc, monkeypatch, pattern=lambda i, c: (i + c) % 3, n_dates=150)
    _install_model(monkeypatch, n_val=90, n_test=297)
    with caplog.at_level("INFO"):
        summary = _run(svc.run(**_kwargs()))

    wr_pct = summary["test_win_rate"] * 100
    # 完整字典：任一类的计数被污染/错位都要红
    assert summary["test_class_counts"] == {0: 99, 1: 99, 2: 99}
    assert summary["auc_macro_reliable"] is True
    assert summary["macro_unreliable_classes"] == []

    lines = [_msg(r) for r in caplog.records if "测试集: AUC(ovr-macro)" in r.getMessage()]
    assert len(lines) == 1, lines
    line = lines[0]
    # 逐字一致（1/2）：形状与旧格式一致
    assert LEGACY_LOG_RE.match(line), line
    # 逐字一致（2/2）：数值必须等于 summary 里的同名字段——杀掉「格式对、数值错」
    expected = (
        f"测试集: AUC(ovr-macro)={summary['auc_test']:.4f} / "
        f"AUC(class2)={summary['auc_test_binary']:.4f}, "
        f"signals={summary['test_signals']}, win_rate={wr_pct:.1f}%"
    )
    assert line == expected, (line, expected)
    # 单行：说明没有被拆到第二行
    assert "\n" not in line


def test_val_sparse_but_test_healthy_does_not_warn(patched, monkeypatch, caplog):
    """反向回归（评审二轮必须项 4）：判据是 test——val 稀但 test 健康时**不得**告警。"""
    svc = patched
    # 420 个交易日：val {42,3,45}（class1=3 稀）、test {515,38,554}（class1=38 ≥ 20 健康）
    _prepare(
        svc,
        monkeypatch,
        pattern=lambda i, c: 1 if (i + c) % 30 == 0 else (2 if (i + c) % 2 else 0),
        n_dates=420,
    )
    _install_model(monkeypatch, n_val=90, n_test=594)
    with caplog.at_level("INFO"):
        summary = _run(svc.run(**_kwargs()))

    # 前置：val 确实稀（class1=3），test 三类都 ≥ 阈值（完整字典，不只钉最小值）
    assert summary["val_class_counts"] == {0: 42, 1: 3, 2: 45}
    assert summary["test_class_counts"] == {0: 515, 1: 38, 2: 554}
    # 结论：不告警（旧版按 val 判会误报）
    assert summary["auc_macro_reliable"] is True
    assert summary["macro_unreliable_classes"] == []
    assert summary["macro_unreliable_kind"] is None
    lines = [_msg(r) for r in caplog.records if "测试集: AUC(ovr-macro)" in r.getMessage()]
    assert len(lines) == 1, lines
    assert "不可靠" not in lines[0]


def test_log_threshold_comes_from_constant(patched, monkeypatch, caplog):
    """日志阈值与判据必须同用常量（挡住写死字面量 20、也挡住「显示 7 判据仍 20」）。"""
    svc = patched
    _prepare(
        svc,
        monkeypatch,
        pattern=lambda i, c: 1 if (i + c) % 30 == 0 else (2 if (i + c) % 2 else 0),
        n_dates=120,
    )
    _install_model(monkeypatch, n_val=69, n_test=228)
    # 改常量后，run() 显式传 min_count=常量 → 判据与文案**一起**变。
    # class1=8：阈值 20 时稀、阈值 7 时（8 >= 7）不稀 → 断言两者同时成立，避免「8 < 7」这种自相矛盾的日志。
    monkeypatch.setattr(ts_mod, "MIN_CLASS_COUNT_FOR_MACRO", 7)
    with caplog.at_level("INFO"):
        summary = _run(svc.run(**_kwargs(val_end=date(2026, 10, 31))))

    assert summary["auc_macro_reliable"] is True, summary["macro_unreliable_classes"]
    lines = [_msg(r) for r in caplog.records if "测试集: AUC(ovr-macro)" in r.getMessage()]
    assert len(lines) == 1, lines
    assert "不可靠" not in lines[0]

    # 阈值抬到 9（> 8）→ 文案必须说「< 9」，判据也必须转成不可信
    monkeypatch.setattr(ts_mod, "MIN_CLASS_COUNT_FOR_MACRO", 9)
    caplog.clear()
    with caplog.at_level("INFO"):
        summary2 = _run(svc.run(**_kwargs(val_end=date(2026, 10, 31))))
    assert summary2["auc_macro_reliable"] is False
    lines2 = [
        _msg(r) for r in caplog.records if "测试集: AUC(ovr-macro)" in r.getMessage()
    ]
    assert len(lines2) == 1, lines2
    assert "< 9）" in lines2[0], lines2[0]


def test_run_reports_sample_size_when_test_too_small(patched, monkeypatch, caplog):
    """AC-2/AC-4（T4-5.1.3.1）：test 总量 < 3×阈值 → 只说样本量不足，不逐个点名。

    test 27 行时「每类都 ≥20」结构性不可能（3×20=60），把结构性不足拆成
    「class0/1/2 各 9 例」会把一个原因说成三个问题。
    """
    svc = patched
    _prepare(svc, monkeypatch, pattern=lambda i, c: (i + c) % 3)
    _install_model(monkeypatch, n_val=90, n_test=27)
    with caplog.at_level("INFO"):
        summary = _run(svc.run(**_kwargs()))

    assert summary["macro_unreliable_classes"] == [0, 1, 2]
    assert summary["macro_unreliable_kind"] == "sample_size"
    assert summary["test_class_counts"] == {0: 9, 1: 9, 2: 9}
    lines = [_msg(r) for r in caplog.records if "测试集: AUC(ovr-macro)" in r.getMessage()]
    assert len(lines) == 1, lines
    assert "test 仅 27 行 < 3×20，样本量不足" in lines[0]
    assert "class0" not in lines[0]
    assert "class1 仅" not in lines[0]
    assert "class2 仅" not in lines[0]
    meta = joblib.load(summary["model_path"])["metadata"]
    assert meta["macro_unreliable_kind"] == "sample_size"


def test_run_lists_rare_class_when_sample_size_is_sufficient(patched, monkeypatch, caplog):
    """AC-3/AC-5：总量够（228 ≥ 60）但有稀类 → 归为类失衡，仍逐类点名。"""
    svc = patched
    _prepare(
        svc,
        monkeypatch,
        pattern=lambda i, c: 1 if (i + c) % 30 == 0 else (2 if (i + c) % 2 else 0),
        n_dates=120,
    )
    _install_model(monkeypatch, n_val=69, n_test=228)
    with caplog.at_level("INFO"):
        summary = _run(svc.run(**_kwargs(val_end=date(2026, 10, 31))))

    assert summary["macro_unreliable_kind"] == "class_imbalance"
    lines = [_msg(r) for r in caplog.records if "测试集: AUC(ovr-macro)" in r.getMessage()]
    assert len(lines) == 1, lines
    assert "class1 仅 8 例 < 20" in lines[0]
    meta = joblib.load(summary["model_path"])["metadata"]
    assert meta["macro_unreliable_kind"] == "class_imbalance"
