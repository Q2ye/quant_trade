"""T4-6 模型注册表单测：登记/解析/审批/回滚 + 策略侧加载语义。"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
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


# --- T4-6.4.3：save() 的替换窗口（读者持句柄 → PermissionError）----------------


def test_reader_handle_blocks_naive_replace(reg_dir):
    """前提证明：读者持句柄时直接 os.replace 会被系统拒绝（窗口真实存在）。"""
    if os.name != "nt":
        pytest.skip("Windows 共享冲突语义；POSIX 上读者不阻止 rename")
    reg.save(reg._empty())
    path = reg.registry_path()
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text("{}", encoding="utf-8")
    with open(path, "rb"):
        try:
            with pytest.raises(PermissionError):
                os.replace(tmp, path)
        finally:
            tmp.unlink()


def test_save_waits_for_reader_and_lands_content(reg_dir):
    """读者短暂持句柄时 save() 重试到窗口关闭，内容最终是新值。"""
    if os.name != "nt":
        pytest.skip("Windows 共享冲突语义；POSIX 上读者不阻止 rename")
    reg.save(reg._empty())
    path = reg.registry_path()
    handle = open(path, "rb")
    timer = threading.Timer(0.15, handle.close)
    timer.start()
    started = time.time()
    try:
        payload = reg._empty()
        payload["approved"] = "sha256:deadbeef"
        reg.save(payload)
    finally:
        timer.join(timeout=5)
        if not handle.closed:
            handle.close()
    assert time.time() - started >= 0.1  # 确实等了读者窗口，不是一次就过
    assert json.loads(path.read_text(encoding="utf-8"))["approved"] == "sha256:deadbeef"


def test_replace_retries_then_succeeds(reg_dir, monkeypatch, caplog):
    """两次共享冲突后第三次成功：重试次数、落盘内容都要对，且**不留任何日志**。

    T4-6.4.5 的 01 红线：重试成功仍必须零日志（1s 内的正常抖动量不该进决策日志）。
    """
    reg.save(reg._empty())
    path = reg.registry_path()
    real_replace = os.replace
    calls = {"n": 0}

    def flaky(src, dst):
        calls["n"] += 1
        if calls["n"] <= 2:
            raise PermissionError(13, "拒绝访问。", str(dst))
        return real_replace(src, dst)

    monkeypatch.setattr(reg.os, "replace", flaky)
    payload = reg._empty()
    payload["approved"] = "sha256:cafebabe"
    with caplog.at_level(logging.DEBUG, logger=reg.__name__):
        reg.save(payload)
    assert [r.getMessage() for r in caplog.records if r.name == reg.__name__] == []
    assert calls["n"] == 3
    assert json.loads(path.read_text(encoding="utf-8"))["approved"] == "sha256:cafebabe"


def test_persistent_replace_permission_error_raises_original(reg_dir, monkeypatch, caplog):
    """一直占用：抛**同一个**原始异常对象（不包装）、预算内放弃、旧内容不变、tmp 保留且是新内容。

    M1：断言 `ei.value is sentinel`——包装成新 PermissionError("masked") 会让本用例失败；
    对象同一即意味着 `winerror` / traceback 等原生属性原样传给了调用方。
    M2：断言 tmp 仍在盘上且内容就是本次 payload——失败后唯一的人工恢复路径，不能被删。
    """
    reg.save(reg._empty())
    path = reg.registry_path()
    before = path.read_text(encoding="utf-8")
    calls = {"n": 0}
    seen = {"src": None}
    sentinel = PermissionError(13, "拒绝访问。", str(path))

    def always_locked(src, dst):
        calls["n"] += 1
        seen["src"] = Path(src)
        assert Path(dst) == path  # 只拦注册表替换，别拦到别处
        raise sentinel

    monkeypatch.setattr(reg.os, "replace", always_locked)
    monkeypatch.setattr(reg, "REPLACE_RETRY_SECONDS", 0.2)
    payload = reg._empty()
    payload["approved"] = "sha256:newpayload"
    started = time.time()
    # T4-6.4.5：预算耗尽由 WARNING 升为 ERROR（运维告警规则只抓 ERROR）
    # 评审 M2：阈值必须放到 WARNING 以下。若提到 ERROR，「同文案 WARNING」会在进入
    # caplog.records 之前被 logger 过滤掉，下面的唯一性断言就成了空断言。
    with caplog.at_level(logging.WARNING, logger=reg.__name__):
        with pytest.raises(PermissionError) as ei:
            reg.save(payload)
    elapsed = time.time() - started
    assert ei.value is sentinel  # M1：不包装、不新建
    assert str(ei.value.filename) == str(path)  # 目标路径也在原生异常上，未被改写
    assert calls["n"] > 1
    assert 0.15 <= elapsed < 1.0  # 预算 0.2s；若把常量写死成 1.0 会拖到 1s 以上
    assert path.read_text(encoding="utf-8") == before  # 旧内容完好
    tmp = reg.tmp_files(path)[0]  # T4-6.4.9：临时文件名唯一，只能从入口取
    assert seen["src"] == tmp, "被替换的源必须是本次的临时文件"
    assert tmp.exists()  # M2：临时文件保留，可手工改名恢复
    assert json.loads(tmp.read_text(encoding="utf-8"))["approved"] == "sha256:newpayload"
    errors = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert len(errors) == 1, [r.getMessage() for r in errors]
    # 评审二轮 S1：只锁「1 条 ERROR」会被「换到别的 logger 打」绕过，名字必须也是模块 logger
    assert errors[0].name == reg.__name__
    assert "注册表替换被占用" in errors[0].getMessage()
    message = errors[0].getMessage()
    for piece in ("重试", "耗时", "预算", str(tmp), str(path), "--wait-replace"):
        assert piece in message, f"恢复文案缺「{piece}」：{message}"
    assert "不会覆盖" in message  # T4-6.4.9：文件名唯一，后续写入不覆盖
    assert not [
        r for r in caplog.records
        if r.levelno == logging.WARNING and "注册表替换被占用" in r.getMessage()
    ]


def test_uncontended_save_replaces_once(reg_dir, monkeypatch):
    """S1：没有撞车时不许付出重试成本——os.replace 只调用一次，且不引入固定延迟。"""
    reg.save(reg._empty())
    real_replace = os.replace
    calls = {"n": 0}

    def counting(src, dst):
        calls["n"] += 1
        return real_replace(src, dst)

    monkeypatch.setattr(reg.os, "replace", counting)
    started = time.time()
    payload = reg._empty()
    payload["approved"] = "sha256:once"
    reg.save(payload)
    elapsed = time.time() - started
    assert calls["n"] == 1
    assert elapsed < 0.1  # 每次替换前预睡 150ms 会被这里抓住
    assert reg.registry_path().exists()


def test_replace_retry_budget_is_module_constant(reg_dir, monkeypatch):
    """预算取自模块常量：patch 成 0 就只尝试一次。"""
    reg.save(reg._empty())
    calls = {"n": 0}

    def always_locked(src, dst):
        calls["n"] += 1
        raise PermissionError(13, "拒绝访问。", str(dst))

    monkeypatch.setattr(reg.os, "replace", always_locked)
    monkeypatch.setattr(reg, "REPLACE_RETRY_SECONDS", 0.0)
    with pytest.raises(PermissionError):
        reg.save(reg._empty())
    assert calls["n"] == 1


def test_replace_does_not_retry_other_os_errors(reg_dir, monkeypatch):
    """非权限类错误（如临时文件被删）不该被拖成 1s：立即抛、只 1 次。"""
    reg.save(reg._empty())
    calls = {"n": 0}

    def missing(src, dst):
        calls["n"] += 1
        raise FileNotFoundError(2, "系统找不到指定的文件。", str(src))

    monkeypatch.setattr(reg.os, "replace", missing)
    started = time.time()
    with pytest.raises(FileNotFoundError):
        reg.save(reg._empty())
    assert calls["n"] == 1
    assert time.time() - started < 0.5


# ---------------------------------------------------------------- T4-6.4.5：预算入参化
def test_retry_seconds_zero_attempts_once(reg_dir, monkeypatch):
    """AC-1：预算 0 = 不重试，仍抛同一原始异常对象。"""
    path = reg.registry_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text("{}", encoding="utf-8")
    calls = {"n": 0}
    sentinel = PermissionError(13, "拒绝访问。", str(path))

    def always_locked(src, dst):
        calls["n"] += 1
        raise sentinel

    monkeypatch.setattr(reg.os, "replace", always_locked)
    with pytest.raises(PermissionError) as ei:
        reg._replace_with_retry(tmp, path, retry_seconds=0.0)
    assert ei.value is sentinel
    assert calls["n"] == 1


def test_explicit_retry_seconds_beats_module_constant(reg_dir, monkeypatch):
    """AC-3：入参优先于常量——常量 5s 也不该让显式 0s 的调用变慢。"""
    path = reg.registry_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text("{}", encoding="utf-8")
    calls = {"n": 0}

    def always_locked(src, dst):
        calls["n"] += 1
        raise PermissionError(13, "拒绝访问。", str(dst))

    monkeypatch.setattr(reg.os, "replace", always_locked)
    monkeypatch.setattr(reg, "REPLACE_RETRY_SECONDS", 5.0)
    started = time.time()
    with pytest.raises(PermissionError):
        reg.save(reg._empty(), retry_seconds=0.0)
    assert calls["n"] == 1
    assert time.time() - started < 0.5


def test_save_uses_caller_budget(reg_dir, monkeypatch, caplog):
    """AC-2：0.3s 预算既不被常量 1.0 覆盖，也不被忽略成 0。"""
    reg.save(reg._empty())
    calls = {"n": 0}

    def always_locked(src, dst):
        calls["n"] += 1
        raise PermissionError(13, "拒绝访问。", str(dst))

    monkeypatch.setattr(reg.os, "replace", always_locked)
    started = time.time()
    with caplog.at_level(logging.ERROR, logger=reg.__name__):
        with pytest.raises(PermissionError):
            reg.save(reg._empty(), retry_seconds=0.3)
    elapsed = time.time() - started
    assert calls["n"] > 1
    assert 0.25 <= elapsed < 1.0
    message = [
        r.getMessage() for r in caplog.records if "注册表替换被占用" in r.getMessage()
    ][0]
    assert "0.30s" in message  # 预算回显的是调用方给的 0.3，不是常量 1.0


@pytest.mark.parametrize("bad", [-1, float("nan"), float("inf"), "abc", None.__class__])
def test_invalid_retry_seconds_rejected(reg_dir, bad):
    """AC-5：非法预算必须在落盘前失败，且不留 .tmp（参数错不许污染盘面）。"""
    reg.save(reg._empty())
    path = reg.registry_path()
    tmp = path.with_suffix(".json.tmp")
    before = path.read_text(encoding="utf-8")
    with pytest.raises(ValueError):
        reg.save(reg._empty(), retry_seconds=bad)
    assert path.read_text(encoding="utf-8") == before
    assert not tmp.exists()


@pytest.mark.parametrize("op", ["record", "approve", "rollback"])
def test_retry_seconds_plumbed_through_write_ops(reg_dir, monkeypatch, op):
    """AC-6：三个写入口都把预算透传到 save（只调用一次即证明用的是入参 0.0）。"""
    art = _artifact(reg_dir)
    aid = reg.record(art)["id"]
    reg.approve(aid)
    if op == "rollback":
        # 回滚需要「当前 approved 由某次审批产生」且该次 from 指向一个已登记 id
        other = _artifact(reg_dir, "etf_bottom_v4_20261128.joblib", b"BBB")
        reg.approve(reg.record(other)["id"])
    calls = {"n": 0}

    def always_locked(src, dst):
        calls["n"] += 1
        raise PermissionError(13, "拒绝访问。", str(dst))

    monkeypatch.setattr(reg.os, "replace", always_locked)
    with pytest.raises(PermissionError):
        if op == "record":
            reg.record(art, retry_seconds=0.0)
        elif op == "approve":
            reg.approve(aid, retry_seconds=0.0)
        else:
            reg.rollback(retry_seconds=0.0)
    assert calls["n"] == 1


def test_missing_tmp_does_not_claim_recovery(reg_dir, monkeypatch, caplog):
    """预算耗尽时若 tmp 已不在盘上，文案不许谎报「保留在 …、可改名恢复」。"""
    path = reg.registry_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text("{}", encoding="utf-8")

    def locked_and_vanished(src, dst):
        Path(src).unlink()
        raise PermissionError(13, "拒绝访问。", str(dst))

    monkeypatch.setattr(reg.os, "replace", locked_and_vanished)
    with caplog.at_level(logging.ERROR, logger=reg.__name__):
        with pytest.raises(PermissionError):
            reg._replace_with_retry(tmp, path, retry_seconds=0.0)
    message = [
        r.getMessage() for r in caplog.records if "注册表替换被占用" in r.getMessage()
    ][0]
    assert "临时文件已不在盘上" in message
    assert "临时文件保留在" not in message


def test_failure_message_paths_are_absolute(tmp_path, monkeypatch, caplog):
    """01 红线：ERROR 文案里的 tmp 与目标路径必须是绝对路径（运维要能直接复制）。

    评审 S2：实现里原本直接用 `tmp` / `path`，调用方传相对 `base` 时文案就是相对路径；
    现在统一 `.resolve()`，本用例用「相对 base + chdir」把这条锁住。
    """
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(reg, "REPLACE_RETRY_SECONDS", 0.0)
    rel = Path("rel")

    def boom(src, dst):
        raise PermissionError(13, "拒绝访问。", str(dst))

    monkeypatch.setattr(reg.os, "replace", boom)
    with caplog.at_level(logging.WARNING, logger=reg.__name__):
        with pytest.raises(PermissionError):
            reg.save(reg._empty(), rel)

    errors = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert len(errors) == 1
    message = errors[0].getMessage()
    expected_path = (rel / reg.REGISTRY_NAME).resolve()
    leftover = reg.tmp_files(expected_path)
    assert len(leftover) == 1, "失败后应恰好留下一个临时文件"
    assert str(expected_path) in message
    assert str(leftover[0].resolve()) in message
