"""T4-6.3 模型注册表写锁：并发登记/审批不互相覆盖，锁超时不静默降级。"""

from __future__ import annotations

import logging
import os
import threading
import time
from pathlib import Path

import pytest

from modules.strategy.services import model_registry as reg


@pytest.fixture()
def reg_dir(tmp_path, monkeypatch):
    """把注册表目录指到临时目录（与 `test_model_registry.py` 同一套桩）。"""
    models = tmp_path / "models"
    models.mkdir()
    monkeypatch.setattr(reg, "model_dir", lambda: models)
    monkeypatch.setattr(
        reg, "registry_path", lambda base=None: Path(base or models) / reg.REGISTRY_NAME
    )
    return models


def _artifact(models: Path, name: str, payload: bytes) -> Path:
    path = models / name
    path.write_bytes(payload)
    return path


def test_lock_file_exists_inside_and_removed_after(reg_dir):
    with reg.registry_lock() as lockfile:
        assert lockfile == reg.lock_path()
        assert lockfile.exists()
        assert lockfile.read_text(encoding="ascii").startswith(str(os.getpid()))
    assert not reg.lock_path().exists()


def test_record_timeout_raises_and_keeps_registry_intact(reg_dir):
    first = _artifact(reg_dir, "a.joblib", b"AAA")
    reg.record(first)
    before = reg.load()

    second = _artifact(reg_dir, "b.joblib", b"BBB")
    with reg.registry_lock():
        started = time.monotonic()
        with pytest.raises(reg.RegistryLockTimeout):
            reg.record(second, timeout=0.05)
        elapsed = time.monotonic() - started
    # S3：请求的 timeout 必须真的生效（忽略入参 → 会等满默认 10s）
    assert 0.05 <= elapsed < 1.0

    after = reg.load()
    assert after["entries"] == before["entries"]  # 没写成半截
    assert reg.artifact_id(second) not in after["entries"]


def test_approve_timeout_raises_and_keeps_pointer(reg_dir):
    a = _artifact(reg_dir, "a.joblib", b"AAA")
    b = _artifact(reg_dir, "b.joblib", b"BBB")
    reg.record(a)
    reg.record(b)
    reg.approve(reg.artifact_id(a))

    with reg.registry_lock():
        started = time.monotonic()
        with pytest.raises(reg.RegistryLockTimeout):
            reg.approve(reg.artifact_id(b), timeout=0.05)
        elapsed = time.monotonic() - started
    assert 0.05 <= elapsed < 1.0

    assert reg.load()["approved"] == reg.artifact_id(a)


def test_stale_lock_is_reclaimed(reg_dir, caplog):
    artifact = _artifact(reg_dir, "a.joblib", b"AAA")
    stale = reg.lock_path()
    stale.write_text("99999 1", encoding="ascii")
    old = time.time() - 3600.0  # N6：硬编码 1 小时，不用常量反推（否则阈值改了也照样绿）
    os.utime(stale, (old, old))

    with caplog.at_level(logging.WARNING, logger=reg.logger.name):
        entry = reg.record(artifact, timeout=0.5)

    assert entry["id"] == reg.artifact_id(artifact)
    assert "陈旧" in caplog.text
    assert not stale.exists()


def test_fresh_lock_is_not_reclaimed(reg_dir):
    """新鲜锁必须等，不能当陈旧锁抢——否则互斥形同虚设。"""
    artifact = _artifact(reg_dir, "a.joblib", b"AAA")
    fresh = reg.lock_path()
    fresh.write_text("99999 1", encoding="ascii")

    with pytest.raises(reg.RegistryLockTimeout):
        reg.record(artifact, timeout=0.05)
    assert fresh.exists()


def test_release_does_not_remove_foreign_lock(reg_dir, caplog):
    """锁被别人当陈旧锁回收并重建后，原持有者不能删掉新锁（否则第三个写者会被放行）。"""
    with caplog.at_level(logging.WARNING, logger=reg.logger.name):
        with reg.registry_lock() as lockfile:
            lockfile.write_text("424242 1", encoding="ascii")
    assert lockfile.exists()
    assert "接管" in caplog.text


def test_reader_does_not_wait_for_lock(reg_dir):
    """读者不加锁：写者持锁期间 `resolve()` 仍应立即返回（`os.replace` 保证原子）。"""
    artifact = _artifact(reg_dir, "a.joblib", b"AAA")
    reg.record(artifact)
    reg.approve(reg.artifact_id(artifact))

    with reg.registry_lock():
        started = time.monotonic()
        path, entry, reason = reg.resolve()
        elapsed = time.monotonic() - started

    assert reason == "ok" and path == artifact and entry is not None
    assert elapsed < 1.0


def test_concurrent_records_do_not_lose_entries(reg_dir):
    """8 线程 × 3 工件并发登记：24 条目一个都不能丢（旧实现会退化成 1~3 条）。"""
    jobs = [(f"m{i}_{j}.joblib", f"payload-{i}-{j}".encode()) for i in range(8) for j in range(3)]
    paths = [_artifact(reg_dir, name, payload) for name, payload in jobs]
    expected = {reg.artifact_id(p) for p in paths}

    errors: list[BaseException] = []

    def worker(chunk):
        try:
            for path in chunk:
                reg.record(path, {"worker": threading.current_thread().name})
        except BaseException as exc:  # noqa: BLE001 - 线程内异常要带回主线程断言
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(paths[i::8],)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)

    assert errors == []
    assert set(reg.load()["entries"]) == expected


def test_concurrent_approves_keep_pointer_consistent(reg_dir):
    a = _artifact(reg_dir, "a.joblib", b"AAA")
    b = _artifact(reg_dir, "b.joblib", b"BBB")
    reg.record(a)
    reg.record(b)
    ids = [reg.artifact_id(a), reg.artifact_id(b)]

    errors: list[BaseException] = []

    def worker(idx):
        try:
            for k in range(6):
                reg.approve(ids[(idx + k) % 2], actor=f"w{idx}")
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)

    assert errors == []
    data = reg.load()
    assert data["approved"] in ids
    assert data["history"] and data["history"][-1]["to"] == data["approved"]
    assert set(data["entries"]) == set(ids)


def test_stale_lock_threshold_is_300s(reg_dir):
    """阈值常量本身必须被钉住：299s 不算陈旧（否则"等 300s"的约定名存实亡）。"""
    assert reg.STALE_LOCK_SECONDS == 300.0
    artifact = _artifact(reg_dir, "a.joblib", b"AAA")
    lock = reg.lock_path()
    lock.write_text("99999 1", encoding="ascii")
    almost = time.time() - 299.0
    os.utime(lock, (almost, almost))

    with pytest.raises(reg.RegistryLockTimeout):
        reg.record(artifact, timeout=0.1)
    assert lock.exists()


def test_rollback_timeout_raises_and_keeps_registry_intact(reg_dir):
    """S2：rollback 也在临界区内——超时后 approved / history / entries 三字段一个不动。"""
    a = _artifact(reg_dir, "a.joblib", b"AAA")
    b = _artifact(reg_dir, "b.joblib", b"BBB")
    reg.record(a)
    reg.record(b)
    reg.approve(reg.artifact_id(a))
    reg.approve(reg.artifact_id(b))
    before = reg.load()

    with reg.registry_lock():
        started = time.monotonic()
        with pytest.raises(reg.RegistryLockTimeout):
            reg.rollback(timeout=0.05)
        elapsed = time.monotonic() - started

    assert 0.05 <= elapsed < 1.0
    after = reg.load()
    assert after["approved"] == before["approved"]
    assert after["history"] == before["history"]
    assert after["entries"] == before["entries"]


def test_rollback_moves_pointer_and_releases_lock(reg_dir):
    a = _artifact(reg_dir, "a.joblib", b"AAA")
    b = _artifact(reg_dir, "b.joblib", b"BBB")
    reg.record(a)
    reg.record(b)
    reg.approve(reg.artifact_id(a))
    reg.approve(reg.artifact_id(b))

    result = reg.rollback(timeout=5.0)

    assert result["approved"] == reg.artifact_id(a)
    assert reg.load()["approved"] == reg.artifact_id(a)
    assert not reg.lock_path().exists()


def test_reclaim_uses_exclusive_claim(reg_dir):
    """B1：另一个进程正在回收（`.break` 声明存在）时，本进程不得再删锁。"""
    lock = reg.lock_path()
    lock.write_text("99999 1", encoding="ascii")
    old = time.time() - 3600.0
    os.utime(lock, (old, old))
    claim = reg._reclaimer_path(lock)
    claim.write_text("111 1", encoding="ascii")

    assert reg._break_if_stale(lock, reg.STALE_LOCK_SECONDS) is False
    assert lock.exists()


def test_reclaim_aborts_when_lock_was_rebuilt(reg_dir, caplog, monkeypatch):
    """B1：判定陈旧后锁被别人重建 → 立刻放弃，绝不删新鲜锁。"""
    lock = reg.lock_path()
    lock.write_text("99999 1", encoding="ascii")
    old = time.time() - 3600.0
    os.utime(lock, (old, old))

    real_acquire = reg._acquire_reclaimer

    def acquire_then_rebuild(path, stale_after):
        claim = real_acquire(path, stale_after)
        lock.write_text("222 2", encoding="ascii")  # 模拟：别人已抢到并重建
        return claim

    monkeypatch.setattr(reg, "_acquire_reclaimer", acquire_then_rebuild)

    with caplog.at_level(logging.WARNING, logger=reg.logger.name):
        assert reg._break_if_stale(lock, reg.STALE_LOCK_SECONDS) is False
    assert lock.exists()
    assert lock.read_text(encoding="ascii") == "222 2"
    assert "放弃本轮回收" in caplog.text


def test_reclaim_tolerates_permission_error(reg_dir, caplog, monkeypatch):
    """B1：Windows 上锁文件仍被占用时 unlink 抛 PermissionError，不能冒泡成非契约异常。"""
    lock = reg.lock_path()
    lock.write_text("99999 1", encoding="ascii")
    old = time.time() - 3600.0
    os.utime(lock, (old, old))

    real_unlink = Path.unlink

    def unlink_but_lock_is_open(self, *args, **kwargs):
        if self.name.endswith(reg.LOCK_SUFFIX):
            raise PermissionError(13, "另一个程序正在使用此文件")
        return real_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", unlink_but_lock_is_open)

    with caplog.at_level(logging.WARNING, logger=reg.logger.name):
        assert reg._break_if_stale(lock, reg.STALE_LOCK_SECONDS) is False
    real_unlink(lock)  # 先恢复真实 unlink 再清理
    assert "仍被占用" in caplog.text


def test_write_failure_removes_own_empty_lock(reg_dir, monkeypatch):
    """S1：写 token 失败时必须删掉自己刚建的空锁，否则全表写被挡满 300s。"""
    def boom(fd, data):
        raise OSError(28, "No space left on device")

    lock = reg.lock_path()
    monkeypatch.setattr(reg.os, "write", boom)
    with pytest.raises(OSError):
        with reg.registry_lock():
            pass
    # 注意：这里不能 monkeypatch.undo()——它会连夹具对 model_dir/registry_path 的
    # 补丁一起撤销，断言就跑到真实 storage/models 上去了（那是恒真的空断言）。
    assert not lock.exists()


def test_write_failure_marks_lock_stale_when_unlink_also_fails(reg_dir, monkeypatch):
    """S1 残余（三轮）：unlink 也失败时，必须把锁 mtime 拨到 0，让下一个写者立刻回收。"""
    lock = reg.lock_path()

    def boom(fd, data):
        raise OSError(28, "No space left on device")

    real_unlink = Path.unlink

    def unlink_but_lock_is_open(self, *args, **kwargs):
        if self.name.endswith(reg.LOCK_SUFFIX):
            raise PermissionError(13, "另一个程序正在使用此文件")
        return real_unlink(self, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(reg.os, "write", boom)
        patch.setattr(Path, "unlink", unlink_but_lock_is_open)
        with pytest.raises(OSError):
            with reg.registry_lock():
                pass

    assert lock.exists()
    assert os.stat(lock).st_mtime <= 1.0  # 被拨到 0

    artifact = _artifact(reg_dir, "a.joblib", b"AAA")
    started = time.monotonic()
    reg.record(artifact, timeout=2.0)  # 不该等满 300s
    assert time.monotonic() - started < 1.0
    assert not lock.exists()


def test_reclaim_releases_claim_after_success(reg_dir):
    """N1：回收成功后 `<lock>.break` 必须消失，否则第二次回收会被自己挡住。"""
    lock = reg.lock_path()
    lock.write_text("99999 1", encoding="ascii")
    old = time.time() - 3600.0
    os.utime(lock, (old, old))

    assert reg._break_if_stale(lock, reg.STALE_LOCK_SECONDS) is True
    assert not lock.exists()
    assert not reg._reclaimer_path(lock).exists()


def test_stale_claim_is_cleaned_and_reclaim_proceeds(reg_dir, caplog):
    """N1：陈旧 claim（持有回收权的进程崩了）必须先被清掉，下一轮才能完成回收。"""
    lock = reg.lock_path()
    lock.write_text("99999 1", encoding="ascii")
    old = time.time() - 3600.0
    os.utime(lock, (old, old))
    claim = reg._reclaimer_path(lock)
    claim.write_text("111 1", encoding="ascii")
    os.utime(claim, (old, old))

    with caplog.at_level(logging.WARNING, logger=reg.logger.name):
        assert reg._break_if_stale(lock, reg.STALE_LOCK_SECONDS) is False  # 本轮只清声明
    assert not claim.exists()
    assert lock.exists()

    assert reg._break_if_stale(lock, reg.STALE_LOCK_SECONDS) is True  # 下一轮真正回收
    assert not lock.exists()


_WORKER_SRC = """
import sys
from pathlib import Path

sys.path.insert(0, sys.argv[1])
from modules.strategy.services import model_registry as reg

base = Path(sys.argv[2])
wid = sys.argv[3]
for i in range(2):
    artifact = base / f"w{wid}_{i}.joblib"
    artifact.write_bytes(f"payload-{wid}-{i}".encode())
    reg.record(artifact, {"worker": wid}, base=base, timeout=60.0)
print("ok")
"""


def test_cross_process_records_do_not_lose_entries(tmp_path):
    """N5：跨进程并发登记 + 预置陈旧锁（评审 B1 的真实场景），条目一个都不能丢。"""
    import subprocess
    import sys

    models = tmp_path / "models"
    models.mkdir()
    worker = tmp_path / "worker.py"
    worker.write_text(_WORKER_SRC, encoding="utf-8")

    lock = models / (reg.REGISTRY_NAME + reg.LOCK_SUFFIX)
    lock.write_text("99999 1", encoding="ascii")
    old = time.time() - 3600.0
    os.utime(lock, (old, old))

    repo_root = str(Path(reg.__file__).resolve().parents[3])
    procs = [
        subprocess.Popen(
            [sys.executable, str(worker), repo_root, str(models), str(i)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        for i in range(3)
    ]
    outs = [p.communicate(timeout=180) for p in procs]

    assert [p.returncode for p in procs] == [0, 0, 0], outs
    entries = reg.load(models)["entries"]
    assert len(entries) == 6
    assert not lock.exists()

# ---------------------------------------------------------------------------
# T4-6.4.2：Windows delete-pending 窗口内 O_CREAT|O_EXCL 会报 PermissionError(13)
# ---------------------------------------------------------------------------


def _patch_open_lock_only(monkeypatch, fake):
    """只拦“.lock”文件的 os.open，其余走真实实现（避免污染读写 JSON 的调用）。"""
    real_open = os.open

    def _open(path, flags, *args, **kwargs):
        if str(path).endswith(reg.LOCK_SUFFIX):
            # S5：seam 只覆盖真正的锁文件，避免误拦别的库的同名后缀文件
            assert str(path) == str(reg.lock_path())
            return fake(path, flags, real_open)
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(reg.os, "open", _open)


def test_permission_error_within_budget_retries_then_succeeds(reg_dir, monkeypatch):
    """delete-pending 竞态：前两次 PermissionError，第三次成功 → 锁照常拿到并释放。"""
    calls = {"n": 0}

    def fake(path, flags, real_open):
        calls["n"] += 1
        if calls["n"] <= 2:
            raise PermissionError(13, "Permission denied", str(path))
        return real_open(path, flags)

    _patch_open_lock_only(monkeypatch, fake)
    with reg.registry_lock() as lockfile:
        assert lockfile.exists()
    assert calls["n"] == 3
    assert not reg.lock_path().exists()


def test_persistent_permission_error_raises_original_not_timeout(reg_dir, monkeypatch):
    """只读目录 / ACL 拒绝：预算耗尽抛原始 PermissionError，不能伪装成等锁超时。"""
    monkeypatch.setattr(reg, "PERMISSION_RETRY_SECONDS", 0.05)

    def fake(path, flags, real_open):
        raise PermissionError(13, "Permission denied", str(path))

    _patch_open_lock_only(monkeypatch, fake)
    started = time.monotonic()
    with pytest.raises(PermissionError, match="Permission denied"):
        with reg.registry_lock(timeout=30):
            pass
    elapsed = time.monotonic() - started
    assert elapsed < 1.0, f"真权限问题必须快速失败，实测 {elapsed:.2f}s"


def test_permission_retry_budget_is_module_constant(reg_dir, monkeypatch):
    """预算可替换：预算设 0.2 → 真权限失败耗时落在 [0.15, 0.8)（有下界才杀得掉写死的数字）。"""
    monkeypatch.setattr(reg, "PERMISSION_RETRY_SECONDS", 0.2)

    def fake(path, flags, real_open):
        raise PermissionError(13, "Permission denied", str(path))

    _patch_open_lock_only(monkeypatch, fake)
    started = time.monotonic()
    with pytest.raises(PermissionError):
        with reg.registry_lock(timeout=30):
            pass
    elapsed = time.monotonic() - started
    assert 0.15 <= elapsed < 0.35, f"预算 0.2s 实测 {elapsed:.3f}s"


def test_live_lock_still_times_out(reg_dir):
    """活锁（token 新鲜）仍走既有轮询 → RegistryLockTimeout（FileExistsError 路径不变）。"""
    lock = reg.lock_path()
    lock.write_text(f"{os.getpid()} {time.time_ns()}", encoding="ascii")
    started = time.monotonic()
    with pytest.raises(reg.RegistryLockTimeout):
        with reg.registry_lock(timeout=0.05):
            pass
    assert time.monotonic() - started < 5.0
    assert lock.exists(), "超时不得删掉别人的锁"


def test_short_timeout_raises_permission_not_lock_timeout(reg_dir, monkeypatch):
    """M2：timeout 比权限预算短时，仍抛原始 PermissionError（不能伪装成「等锁超时」）。"""
    monkeypatch.setattr(reg, "PERMISSION_RETRY_SECONDS", 1.0)

    def fake(path, flags, real_open):
        raise PermissionError(13, "Permission denied", str(path))

    _patch_open_lock_only(monkeypatch, fake)
    started = time.monotonic()
    with pytest.raises(PermissionError, match="Permission denied"):
        with reg.registry_lock(timeout=0.1):
            pass
    elapsed = time.monotonic() - started
    assert elapsed < 0.5, f"timeout=0.1 应≈0.1s 失败，实测 {elapsed:.2f}s"


def test_stale_lock_reclaimed_even_when_open_raises_permission(reg_dir, monkeypatch):
    """S1：PermissionError + 陈旧锁 → 仍走 _break_if_stale 回收，然后成功拿到锁。

    删掉 PermissionError 分支里的 `_break_if_stale` 调用（评审变异 W3）此用例必红。
    """
    lock = reg.lock_path()
    lock.write_text("99999 stale", encoding="ascii")
    os.utime(lock, (0, 0))  # mtime 拨到 1970 → 远超 STALE_LOCK_SECONDS
    calls = {"n": 0}

    def fake(path, flags, real_open):
        calls["n"] += 1
        if os.path.exists(path):  # 锁还在 → 模拟 delete-pending / 占用
            raise PermissionError(13, "Permission denied", str(path))
        return real_open(path, flags)

    _patch_open_lock_only(monkeypatch, fake)
    with reg.registry_lock(timeout=5) as lockfile:
        assert lockfile.exists()
        assert lockfile.read_text(encoding="ascii").startswith(str(os.getpid()))
    assert calls["n"] >= 2, calls
    assert not lock.exists()


def test_release_permission_error_does_not_mask_success(reg_dir, monkeypatch):
    """S2：释放锁时 unlink 抛 PermissionError（别人正 open）→ 不冒泡、把 mtime 拨 0。

    旧代码只捕 FileNotFoundError，此时 finally 会把 PermissionError 抛给调用方，
    块内**已成功**的写盘被误判为失败（重试还会重复登记）。
    """
    real_unlink = Path.unlink

    def fake_unlink(self, *args, **kwargs):
        if str(self) == str(reg.lock_path()):
            raise PermissionError(32, "The process cannot access the file", str(self))
        return real_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", fake_unlink)
    with reg.registry_lock(timeout=2) as lockfile:
        pass  # 块内正常完成
    assert lockfile.exists(), "unlink 失败时锁文件当然还在"
    assert time.time() - lockfile.stat().st_mtime > 1000, "必须被标记为陈旧（mtime≈0）"


def test_late_permission_window_still_raises_permission(reg_dir, monkeypatch):
    """M2 尾部：等了 0.9s 才进权限窗口（timeout=1.0）→ 仍抛 PermissionError。

    只把预算写成 `now + 预算`（不取 min(deadline)）时，perm_deadline 会越过 deadline，
    先撞出「等待写锁超时」——可当时锁已释放，消息误导排障。
    """
    monkeypatch.setattr(reg, "PERMISSION_RETRY_SECONDS", 1.0)
    started = time.monotonic()

    def fake(path, flags, real_open):
        waited = time.monotonic() - started
        if waited < 0.9:
            raise FileExistsError(17, "File exists", str(path))
        raise PermissionError(13, "Permission denied", str(path))

    _patch_open_lock_only(monkeypatch, fake)
    with pytest.raises(PermissionError, match="Permission denied"):
        with reg.registry_lock(timeout=1.0):
            pass
