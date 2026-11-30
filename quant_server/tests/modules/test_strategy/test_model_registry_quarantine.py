"""T4-6.4.7：隔离改名重试 + 同秒序号避让 + 备份轮转。

与 `test_model_registry_corrupt.py` 的分工：那边锁「坏档 fail-closed / 隔离只改名不覆盖」的
基本语义（AC-5~AC-7 of T4-6.4.4），这里锁 T4-6.4.7 新增的三件事——
① 读者持句柄导致的 `PermissionError` 可在预算内重试越过；
② 同一秒内多次隔离按 `-2`/`-3` … 避让，永不覆盖；
③ `prune_quarantine` 这个唯一的破坏性入口：只删更旧的备份、保留最新 N 份。
"""

from __future__ import annotations

import json
import logging
import threading
import time
from datetime import datetime

import pytest

from quant_server.modules.strategy.services import model_registry as reg

STAMP = datetime(2026, 11, 30, 8, 15, 0)


def _write_corrupt(tmp_path, body: str = "{") -> "object":
    path = reg.registry_path(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    return path


def _seed_backups(tmp_path, stamps):
    """造若干份隔离备份，返回按时间升序的路径列表。"""
    path = reg.registry_path(tmp_path)
    out = []
    for stamp in stamps:
        backup = path.with_name(f"{path.name}{reg.CORRUPT_SUFFIX}{stamp}")
        backup.write_text(f"backup-{stamp}", encoding="utf-8")
        out.append(backup)
    return out


class _Holder:
    """在后台线程里持有文件句柄，`release()` 才关闭（模拟读者/杀软占用）。"""

    def __init__(self, path, hold_seconds: float = None):
        self.path = path
        self.hold_seconds = hold_seconds
        self.opened = threading.Event()
        self.released = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def _run(self):
        handle = open(self.path, "rb")
        try:
            self.opened.set()
            if self.hold_seconds is None:
                self.released.wait(10.0)
            else:
                time.sleep(self.hold_seconds)
        finally:
            handle.close()
            self.released.set()

    def __enter__(self):
        self._thread.start()
        assert self.opened.wait(5.0), "后台线程未能打开文件"
        return self

    def __exit__(self, *exc_info):
        self.released.set()
        self._thread.join(5.0)
        return False


# ------------------------------------------------------- ① 改名重试
def test_rename_retry_succeeds_after_reader_releases(tmp_path):
    """AC-1：读者 0.20s 后释放，1.0s 预算内改名成功；字节不变、源路径空出。"""
    path = _write_corrupt(tmp_path)
    before = path.read_bytes()

    with _Holder(path, hold_seconds=0.20):
        started = time.monotonic()
        target = reg.quarantine(base=tmp_path, now=STAMP, retry_seconds=1.0)
        elapsed = time.monotonic() - started

    assert elapsed >= 0.15, f"应至少等到读者释放（实测 {elapsed:.3f}s）"
    assert not path.exists()
    assert target.name == f"{path.name}{reg.CORRUPT_SUFFIX}20261130-081500"
    assert target.read_bytes() == before


def test_rename_retry_gives_up_when_reader_holds_forever(tmp_path):
    """AC-2：永久占用 + 0.2s 预算 → 仍 RegistryCorrupt，源在、无备份、不覆盖。"""
    path = _write_corrupt(tmp_path)
    before = path.read_bytes()

    with _Holder(path):
        started = time.monotonic()
        with pytest.raises(reg.RegistryCorrupt) as ei:
            reg.quarantine(base=tmp_path, now=STAMP, retry_seconds=0.2)
        elapsed = time.monotonic() - started

    assert "隔离重命名失败" in ei.value.reason
    assert isinstance(ei.value.__cause__, PermissionError)
    assert elapsed >= 0.15
    assert path.read_bytes() == before
    assert list(tmp_path.glob(f"*{reg.CORRUPT_SUFFIX}*")) == []


def test_quarantine_invalid_budget_rejected_before_touching_disk(tmp_path, monkeypatch):
    """AC-2 附带：非法预算在**任何**读写之前失败（源文件与备份目录都不变，也不去读坏档）。

    只断言「抛 ValueError」不足以锁住这条前置校验：`_rename_with_retry` 内部也会校验预算，
    删掉 `quarantine()` 里的提前校验后，异常同样会抛、盘面同样不变（变异 M5 实测 SURVIVED）。
    因此额外把 `_read_registry` 换成「一调就炸」——提前校验若被删，读档会先发生，用例即红。
    """
    path = _write_corrupt(tmp_path)
    before = path.read_bytes()

    def _boom(*args, **kwargs):
        raise AssertionError("非法预算不该读注册表")

    monkeypatch.setattr(reg, "_read_registry", _boom)

    with pytest.raises(ValueError) as ei:
        reg.quarantine(base=tmp_path, now=STAMP, retry_seconds=-1)

    assert "替换预算不能为负" in str(ei.value)
    assert path.read_bytes() == before
    assert list(tmp_path.glob(f"*{reg.CORRUPT_SUFFIX}*")) == []


def test_rename_with_retry_never_reads_wall_clock(tmp_path):
    """AC-2 附带：重试链路的预算与判定只用单调钟（墙钟跳变不得影响上界）。"""

    class _NoWallClock:
        def __getattr__(self, name):
            if name in ("monotonic", "sleep"):
                return getattr(time, name)
            raise AssertionError(f"隔离重试不应读取 time.{name}")

    class _NoWallDatetime:
        def __call__(self, *args, **kwargs):
            raise AssertionError("隔离重试不应构造 datetime")

        def __getattr__(self, name):
            raise AssertionError(f"隔离重试不应读取 datetime.{name}")

    src = tmp_path / "src.json"
    src.write_text("x", encoding="utf-8")
    dst = tmp_path / "dst.json"

    monkeypatched = reg.time
    try:
        reg.time = _NoWallClock()
        reg.datetime = _NoWallDatetime()
        reg._rename_with_retry(src, dst)
    finally:
        reg.time = monkeypatched
        reg.datetime = datetime

    assert dst.read_text(encoding="utf-8") == "x"
    assert not src.exists()


# ------------------------------------------------------- ② 同秒序号避让
def test_same_second_quarantine_uses_next_sequence(tmp_path):
    """AC-3：同一秒第二次隔离得 `-2`，两份内容各自保留。"""
    first = _write_corrupt(tmp_path, '{"version": 1}')
    first_bytes = first.read_bytes()
    target1 = reg.quarantine(base=tmp_path, now=STAMP)

    second = _write_corrupt(tmp_path, '{"version": 2}')
    second_bytes = second.read_bytes()
    target2 = reg.quarantine(base=tmp_path, now=STAMP)

    assert target1.name == f"{second.name}{reg.CORRUPT_SUFFIX}20261130-081500"
    assert target2.name == f"{second.name}{reg.CORRUPT_SUFFIX}20261130-081500-2"
    assert target1.read_bytes() == first_bytes
    assert target2.read_bytes() == second_bytes


def test_sequence_exhausted_raises_and_keeps_everything(tmp_path, monkeypatch):
    """AC-4：序号用尽 → 报错，源与所有既有备份都不动（绝不覆盖）。"""
    monkeypatch.setattr(reg, "MAX_QUARANTINE_SEQUENCE", 3)
    path = _write_corrupt(tmp_path)
    before = path.read_bytes()
    occupied = _seed_backups(tmp_path, ["20261130-081500", "20261130-081500-2", "20261130-081500-3"])
    kept = [p.read_bytes() for p in occupied]

    with pytest.raises(reg.RegistryCorrupt) as ei:
        reg.quarantine(base=tmp_path, now=STAMP)

    assert "序号已用尽" in ei.value.reason
    assert path.read_bytes() == before
    assert [p.read_bytes() for p in occupied] == kept


# ------------------------------------------------------- ③ 备份轮转
def test_prune_keeps_newest_and_returns_removed(tmp_path):
    """AC-5：保留最新 2 份，返回被删的 2 份；注册表本体与其它文件不动。"""
    path = _write_corrupt(tmp_path, '{"keep": "me"}')
    body = path.read_bytes()
    other = tmp_path / "unrelated.txt"
    other.write_text("not a backup", encoding="utf-8")
    backups = _seed_backups(
        tmp_path,
        ["20260101-000000", "20260102-000000", "20260103-000000", "20260104-000000"],
    )

    removed = reg.prune_quarantine(base=tmp_path, keep=2)

    assert removed == backups[:2]
    assert [p for p in backups if p.exists()] == backups[2:]
    assert path.read_bytes() == body
    assert other.read_text(encoding="utf-8") == "not a backup"


def test_prune_rejects_bad_keep(tmp_path):
    """AC-5 附带：keep 必须是 >= 1 的整数（bool 与字符串都拒），且一份都不删。"""
    backups = _seed_backups(tmp_path, ["20260101-000000", "20260102-000000"])

    for bad in (0, -1, True, "2", 2.0, None):
        with pytest.raises(ValueError):
            reg.prune_quarantine(base=tmp_path, keep=bad)

    assert all(p.exists() for p in backups)


def test_prune_with_fewer_backups_removes_nothing(tmp_path):
    """AC-5 附带：份数不超过 keep 时返回空列表（幂等）。"""
    backups = _seed_backups(tmp_path, ["20260101-000000", "20260102-000000"])

    assert reg.prune_quarantine(base=tmp_path, keep=10) == []
    assert all(p.exists() for p in backups)


def test_prune_skips_undeletable_backup(tmp_path, caplog):
    """AC-5 附带：单份删不掉（目录/占用）只 WARNING 跳过，其余照删。"""
    backups = _seed_backups(tmp_path, ["20260102-000000"])
    stuck = reg.registry_path(tmp_path).with_name(
        f"{reg.registry_path(tmp_path).name}{reg.CORRUPT_SUFFIX}20260101-000000"
    )
    stuck.mkdir()  # 目录 → Path.unlink() 抛 OSError（Windows: PermissionError）

    with caplog.at_level(logging.WARNING, logger=reg.logger.name):
        removed = reg.prune_quarantine(base=tmp_path, keep=1)

    assert removed == []
    assert "隔离备份删除失败" in caplog.text
    assert stuck.exists()
    assert backups[0].exists()


# ------------------------------------------------------- ④ 备份过多告警
def test_many_backups_warns_but_keeps_files(tmp_path, caplog):
    """AC-8：超过阈值时追加 WARNING 并给出清理命令，但**不删**任何备份。"""
    path = _write_corrupt(tmp_path)
    existing = _seed_backups(
        tmp_path,
        [f"2026010{i}-000000" for i in range(1, reg.QUARANTINE_WARN_COUNT + 1)],
    )

    with caplog.at_level(logging.WARNING, logger=reg.logger.name):
        target = reg.quarantine(base=tmp_path, now=STAMP)

    assert target.exists()
    assert all(p.exists() for p in existing)
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert any("--prune-quarantine" in message for message in warnings), warnings
    assert any(str(len(existing) + 1) in message for message in warnings), warnings
    assert path.exists() is False


def test_few_backups_does_not_warn_about_pruning(tmp_path, caplog):
    """AC-8 附带：未超阈值时不得出现清理告警（避免噪声）。"""
    _write_corrupt(tmp_path)

    with caplog.at_level(logging.WARNING, logger=reg.logger.name):
        reg.quarantine(base=tmp_path, now=STAMP)

    assert "--prune-quarantine" not in caplog.text


def test_quarantine_backups_only_matches_registry_siblings(tmp_path):
    """AC-5 附带：匹配范围只有 `<注册表名>.corrupt-*`，别的文件即使带 corrupt 也不碰。"""
    path = reg.registry_path(tmp_path)
    stray = tmp_path / "other_file.corrupt-20260101-000000"
    stray.write_text("not mine", encoding="utf-8")
    mine = _seed_backups(tmp_path, ["20260101-000000"])
    assert path.name != "other_file"

    assert reg._quarantine_backups(tmp_path) == mine

    reg.prune_quarantine(base=tmp_path, keep=1)
    assert stray.exists()


def test_prune_then_quarantine_keeps_names_monotonic(tmp_path):
    """AC-5 附带：先清理再隔离，最新一份始终排在最后（按 `(stamp, seq)` 数值序）。"""
    _seed_backups(tmp_path, ["20260101-000000", "20260102-000000", "20260103-000000"])
    reg.prune_quarantine(base=tmp_path, keep=1)
    _write_corrupt(tmp_path)
    newest = reg.quarantine(base=tmp_path, now=STAMP)

    names = sorted(p.name for p in reg._quarantine_backups(tmp_path))
    assert names[-1] == newest.name
    assert len(names) == 2


def test_prune_orders_by_numeric_sequence(tmp_path):
    """AC-5：同秒 ≥10 份时必须按**序号数值**判新旧（`-10` 比 `-2` 新），不能按字符串序。

    评审 M1 实测：纯字典序里 `…-10` 排在 `…-2` 之前，`keep=10` 会删掉较新的第 10 份、
    反而留下较旧的第 2 份。这里构造 12 份同秒备份，断言被删的恰是「基准名 + `-2`」。
    """
    path = reg.registry_path(tmp_path)
    names = [f"{path.name}{reg.CORRUPT_SUFFIX}20261130-081500"]
    names += [f"{names[0]}-{seq}" for seq in range(2, 13)]
    backups = []
    for name in names:
        backup = path.with_name(name)
        backup.write_text(name, encoding="utf-8")
        backups.append(backup)

    removed = reg.prune_quarantine(base=tmp_path, keep=10)

    assert [p.name for p in removed] == [backups[0].name, backups[1].name]
    assert [p.name for p in reg.quarantine_backups(tmp_path)] == [
        p.name for p in backups[2:]
    ]


def test_prune_skips_unparsable_backup_names(tmp_path):
    """AC-5 附带：前缀相同但名字解析不出时间戳的，**不算备份**（不计数、不删）。"""
    path = reg.registry_path(tmp_path)
    note = path.with_name(f"{path.name}{reg.CORRUPT_SUFFIX}notes")
    note.write_text("手工放置", encoding="utf-8")
    real = _seed_backups(tmp_path, ["20260101-000000"])
    assert reg.quarantine_backups(tmp_path) == real

    removed = reg.prune_quarantine(base=tmp_path, keep=1)

    assert removed == []
    assert note.exists() and real[0].exists()


def test_prune_ignores_valid_stamp_with_extra_suffix(tmp_path):
    """AC-5 附带：时间戳后面带其它尾巴（`.bak`、`.txt`）也不算备份——正则必须锚定结尾。

    首轮复核 S8：`...corrupt-notes` 没有有效时间戳，杀不掉「允许垃圾尾巴」的变异；这里用
    `...corrupt-20260101-000000.bak` 把 `$` 锚定锁住。
    """
    path = reg.registry_path(tmp_path)
    tail = path.with_name(f"{path.name}{reg.CORRUPT_SUFFIX}20260101-000000.bak")
    tail.write_text("同前缀但不是我们生成的", encoding="utf-8")

    assert reg.quarantine_backups(tmp_path) == []
    assert reg.prune_quarantine(base=tmp_path, keep=1) == []
    assert tail.exists()


def test_exactly_threshold_backups_does_not_warn(tmp_path, caplog):
    """AC-8：恰好达到阈值（5 份）时不告警——判据是「超过」而非「达到」。"""
    _write_corrupt(tmp_path)
    _seed_backups(
        tmp_path,
        [f"2026010{i}-000000" for i in range(1, reg.QUARANTINE_WARN_COUNT)],
    )
    assert len(reg.quarantine_backups(tmp_path)) == reg.QUARANTINE_WARN_COUNT - 1

    with caplog.at_level(logging.WARNING, logger=reg.logger.name):
        reg.quarantine(base=tmp_path, now=STAMP)

    assert len(reg.quarantine_backups(tmp_path)) == reg.QUARANTINE_WARN_COUNT
    assert "--prune-quarantine" not in caplog.text


def test_rename_with_retry_fails_fast_on_missing_source(tmp_path):
    """AC-2 附带：源不存在是**真错**，必须立刻抛（不得被当成占用而重试满预算）。"""
    missing = tmp_path / "nope.json"
    dst = tmp_path / "dst.json"

    started = time.monotonic()
    with pytest.raises(FileNotFoundError):
        reg._rename_with_retry(missing, dst, retry_seconds=5.0)
    elapsed = time.monotonic() - started

    assert elapsed < 0.1, f"缺源不该重试（实测 {elapsed:.3f}s）"
    assert not dst.exists()


def test_quarantine_keeps_original_permission_error_as_cause(tmp_path, monkeypatch):
    """AC-2 附带：预算耗尽后包装异常，`__cause__` 必须是**同一个** PermissionError 对象。"""
    _write_corrupt(tmp_path)
    sentinel = PermissionError("held by another process")

    def _boom(src, dst):
        raise sentinel

    monkeypatch.setattr(reg.os, "replace", _boom)

    with pytest.raises(reg.RegistryCorrupt) as ei:
        reg.quarantine(base=tmp_path, now=STAMP, retry_seconds=0.0)

    assert ei.value.__cause__ is sentinel


def test_isolation_keeps_registry_rebuildable(tmp_path):
    """AC-1 附带：隔离成功后注册表可重建（原路径真的空出来了，不是复制）。"""
    _write_corrupt(tmp_path)
    target = reg.quarantine(base=tmp_path, now=STAMP)

    art = tmp_path / "fresh.joblib"
    art.write_bytes(b"artifact-fresh")
    entry = reg.record(art, {"label": "fresh"}, base=tmp_path)

    data = json.loads(reg.registry_path(tmp_path).read_text(encoding="utf-8"))
    assert list(data["entries"]) == [entry["id"]]
    assert target.exists()
