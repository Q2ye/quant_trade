"""T4-6 模型注册表单测：登记/解析/审批/回滚 + 策略侧加载语义。"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from modules.strategy.services import model_registry as reg


@pytest.fixture()
def reg_dir(tmp_path, monkeypatch):
    """把注册表目录指到临时目录（模型目录与注册表同处）。"""
    models = tmp_path / "models"
    models.mkdir()
    monkeypatch.setattr(reg, "model_dir", lambda: models)
    monkeypatch.setattr(reg, "registry_path", lambda base=None: Path(base or models) / reg.REGISTRY_NAME)
    return models


def _artifact(models: Path, name: str = "etf_bottom_v3_20261127.joblib", payload: bytes = b"AAA") -> Path:
    path = models / name
    path.write_bytes(payload)
    return path


def test_artifact_id_is_content_hash(reg_dir):
    a = _artifact(reg_dir, "a.joblib", b"AAA")
    b = _artifact(reg_dir, "b.joblib", b"AAA")
    c = _artifact(reg_dir, "c.joblib", b"BBB")
    assert reg.artifact_id(a) == reg.artifact_id(b)  # 内容相同 → 同名 id
    assert reg.artifact_id(a) != reg.artifact_id(c)
    assert reg.artifact_id(a).startswith("sha256:")


def test_record_is_not_approval(reg_dir):
    path = _artifact(reg_dir)
    entry = reg.record(path, {"label_type": "ternary", "num_class": 3})
    assert entry["id"] == reg.artifact_id(path)
    assert entry["label_type"] == "ternary"
    data = reg.load()
    assert data["entries"][entry["id"]]["num_class"] == 3
    assert data["approved"] is None  # 登记 ≠ 审批


def test_resolve_without_registry_returns_sentinel(reg_dir):
    path, entry, reason = reg.resolve()
    assert (path, entry, reason) == (None, None, "no-registry")


def test_resolve_with_registry_but_no_approval_is_refused(reg_dir):
    reg.record(_artifact(reg_dir))
    path, entry, reason = reg.resolve()
    assert path is None and entry is None
    assert "未审批" in reason


def test_approve_then_resolve_returns_path(reg_dir):
    path = _artifact(reg_dir)
    entry = reg.record(path, {"label_type": "ternary"})
    reg.approve(entry["id"], actor="tester")
    resolved, got, reason = reg.resolve()
    assert reason == "ok"
    assert resolved == path.resolve()
    assert got["id"] == entry["id"]


def test_resolve_by_unapproved_id_is_refused_by_default(reg_dir):
    """P1：`model_id` 不能绕过审批——未审批 id 默认拒绝。"""
    first = reg.record(_artifact(reg_dir, "a.joblib", b"AAA"))
    second = reg.record(_artifact(reg_dir, "b.joblib", b"BBB"))
    reg.approve(first["id"])
    resolved, got, reason = reg.resolve(second["id"])
    assert resolved is None and got is None
    assert "未审批 id" in reason and first["id"] in reason


def test_resolve_unapproved_id_allowed_only_with_escape_flag(reg_dir):
    """显式逃生舱：仅 `allow_unapproved=True` 时放行（本地调试用）。"""
    first = reg.record(_artifact(reg_dir, "a.joblib", b"AAA"))
    second = reg.record(_artifact(reg_dir, "b.joblib", b"BBB"))
    reg.approve(first["id"])
    resolved, got, reason = reg.resolve(second["id"], allow_unapproved=True)
    assert reason == "ok" and got["id"] == second["id"]
    assert resolved.name == "b.joblib"


def test_resolve_explicit_id_without_registry_is_refused(reg_dir):
    """注册表不存在 + 显式 pin：无法核验，不得静默回退到 legacy 盘点。"""
    resolved, _, reason = reg.resolve("sha256:deadbeefdead")
    assert resolved is None
    assert "无法核验显式 model_id" in reason


def test_resolve_unknown_id_is_refused(reg_dir):
    reg.record(_artifact(reg_dir))
    reg.approve(next(iter(reg.load()["entries"])))
    path, entry, reason = reg.resolve("sha256:deadbeefdead", allow_unapproved=True)
    assert path is None
    assert "无此 id" in reason


def test_resolve_detects_content_drift(reg_dir):
    path = _artifact(reg_dir, payload=b"AAA")
    entry = reg.record(path)
    reg.approve(entry["id"])
    path.write_bytes(b"TAMPERED")  # 同名文件被替换
    resolved, _, reason = reg.resolve()
    assert resolved is None
    assert "内容与登记不符" in reason


def test_resolve_detects_missing_file(reg_dir):
    path = _artifact(reg_dir)
    entry = reg.record(path)
    reg.approve(entry["id"])
    path.unlink()
    resolved, _, reason = reg.resolve()
    assert resolved is None
    assert "缺失" in reason


def test_approve_records_history_and_rollback_restores(reg_dir):
    a = reg.record(_artifact(reg_dir, "a.joblib", b"AAA"))
    b = reg.record(_artifact(reg_dir, "b.joblib", b"BBB"))
    reg.approve(a["id"], actor="op1")
    reg.approve(b["id"], actor="op2")
    assert reg.load()["approved"] == b["id"]
    result = reg.rollback(actor="op2")
    assert result["approved"] == a["id"]
    assert reg.load()["approved"] == a["id"]
    history = reg.load()["history"]
    assert history[-1]["rollback"] is True


def test_rollback_without_history_raises(reg_dir):
    a = reg.record(_artifact(reg_dir))
    reg.approve(a["id"])
    # 首次审批现在也记 history（from=None），但没有"上一个 approved"可回
    with pytest.raises(KeyError, match="无法推断回滚目标"):
        reg.rollback()


def test_first_approve_records_history(reg_dir):
    """S2：首次审批也要入 history（from=None），否则回滚链断在第一次。"""
    a = reg.record(_artifact(reg_dir))
    reg.approve(a["id"], actor="op0")
    history = reg.load()["history"]
    assert len(history) == 1
    assert history[0]["from"] is None and history[0]["to"] == a["id"]


def test_consecutive_rollbacks_walk_back_step_by_step(reg_dir):
    """P2：A→B→C 后连续两次回滚应得 B→A，而不是回摆到 C。"""
    a = reg.record(_artifact(reg_dir, "a.joblib", b"AAA"))
    b = reg.record(_artifact(reg_dir, "b.joblib", b"BBB"))
    c = reg.record(_artifact(reg_dir, "c.joblib", b"CCC"))
    for entry in (a, b, c):
        reg.approve(entry["id"])
    assert reg.rollback()["approved"] == b["id"]
    assert reg.rollback()["approved"] == a["id"]
    assert reg.load()["approved"] == a["id"]


def test_rollback_to_explicit_target(reg_dir):
    a = reg.record(_artifact(reg_dir, "a.joblib", b"AAA"))
    b = reg.record(_artifact(reg_dir, "b.joblib", b"BBB"))
    reg.approve(a["id"])
    reg.approve(b["id"])
    reg.rollback(target=a["id"])
    assert reg.load()["approved"] == a["id"]


def test_corrupted_registry_falls_back_to_empty(reg_dir):
    path = reg.registry_path()
    path.write_text("{not json", encoding="utf-8")
    data = reg.load()
    assert data["entries"] == {} and data["approved"] is None
    _, _, reason = reg.resolve()
    assert reason == "未审批" in reason or "未审批" in reason


def test_registry_file_shape_is_stable(reg_dir):
    entry = reg.record(_artifact(reg_dir), {"label_type": "ternary", "auc_val": 0.71})
    raw = json.loads(reg.registry_path().read_text(encoding="utf-8"))
    assert raw["version"] == reg.REGISTRY_VERSION
    assert entry["id"] in raw["entries"]
    assert set(raw["entries"][entry["id"]]) >= {"id", "file", "size", "recorded_at"}


# ---------------- 策略侧加载语义 ----------------


class _FakeModel:
    classes_ = [0, 1, 2]

    def predict_proba(self, X):
        return [[0.2, 0.2, 0.6]]


def _strategy(params):
    from modules.strategy.strategies.etf import bottom_strategy as bs

    strat = object.__new__(bs.LightGBMBottomStrategy)
    strat.name = "测试-底部"
    strat.parameters = {**bs.LightGBMBottomStrategy.DEFAULT_PARAMS, **params}
    strat._universe = []
    return strat


def _write_artifact(
    path: Path,
    label_type="ternary",
    num_class=3,
    auc_val=0.7,
    threshold=0.5,
    feature_names=("f1",),
):
    import joblib

    joblib.dump(
        {
            "model": _FakeModel(),
            "feature_names": list(feature_names),
            "scaler_params": {"mu": [0.0] * len(feature_names), "sigma": [1.0] * len(feature_names)},
            "threshold": threshold,
            "label_type": label_type,
            "num_class": num_class,
            "positive_class": 2,
            "metadata": {"auc_val": auc_val},
        },
        path,
    )
    return path


def test_on_init_loads_approved_artifact_from_registry(reg_dir, monkeypatch):
    """P3：approved 正路径必须断言**实际加载的文件**，而不只是"模型非空"。"""
    approved = _write_artifact(
        reg_dir / "etf_bottom_v3_20260101.joblib",
        auc_val=0.71, threshold=0.41, feature_names=["f_approved"],
    )
    newer = _write_artifact(
        reg_dir / "etf_bottom_v9_20260202.joblib",
        auc_val=0.99, threshold=0.99, feature_names=["f_newer"],
    )
    reg.approve(reg.record(approved)["id"])
    reg.record(newer)  # 更新的未审批工件
    strat = _strategy({"etf_pool": []})
    strat.on_init()
    # 加载的是 approved 工件（threshold/feature 都来自它），不是"更新的"v9
    assert strat.model is not None
    assert strat.parameters["threshold"] == pytest.approx(0.41)
    assert strat.feature_names == ["f_approved"]
    resolved, entry, _ = reg.resolve()
    assert resolved.name == "etf_bottom_v3_20260101.joblib"


def test_on_init_fails_closed_when_registry_has_no_approval(reg_dir):
    _write_artifact(reg_dir / "etf_bottom_v3_20260101.joblib")
    reg.save(reg._empty())  # 注册表存在但空
    strat = _strategy({"etf_pool": []})
    with pytest.raises(RuntimeError, match="未审批"):
        strat.on_init()


def test_on_init_model_id_mismatch_is_refused(reg_dir):
    path = _write_artifact(reg_dir / "etf_bottom_v3_20260101.joblib")
    entry = reg.record(path)
    reg.approve(entry["id"])
    path.write_bytes(b"changed")
    strat = _strategy({"etf_pool": [], "model_id": entry["id"]})
    with pytest.raises(RuntimeError, match="内容与登记不符"):
        strat.on_init()


def test_on_init_unapproved_model_id_is_refused(reg_dir):
    """P1：`model_id` 指向未审批工件时启动即失败（不给静默绕过的机会）。"""
    first = _write_artifact(reg_dir / "etf_bottom_v3_20260101.joblib")
    second = _write_artifact(reg_dir / "etf_bottom_v4_20260102.joblib", threshold=0.44)
    reg.approve(reg.record(first)["id"])
    other = reg.record(second)
    strat = _strategy({"etf_pool": [], "model_id": other["id"]})
    with pytest.raises(RuntimeError, match="未审批 id"):
        strat.on_init()


def test_on_init_falls_back_to_disk_scan_without_registry(reg_dir, monkeypatch):
    monkeypatch.setattr(reg, "registry_path", lambda base=None: reg_dir / "missing.json")
    _write_artifact(reg_dir / "etf_bottom_v3_20260101.joblib")
    strat = _strategy({"etf_pool": []})
    strat.on_init()  # 引导期允许
    assert strat.model is not None


def test_explicit_model_path_still_wins(reg_dir):
    explicit = _write_artifact(reg_dir / "explicit.joblib")
    strat = _strategy({"etf_pool": [], "model_path": str(explicit)})
    strat.on_init()
    assert strat.model is not None
