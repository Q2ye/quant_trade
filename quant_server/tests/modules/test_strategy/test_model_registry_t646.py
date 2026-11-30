"""T4-6.4.6：替换预算 ↔ 等锁上限联动、单调钟、`save()` 失败契约。

对齐 `test_model_registry.py` 的写法：注册表目录一律用 `tmp_path` 显式传入 `base`，
不依赖 `model_dir()` 的 monkeypatch（`record()` 的 `base` 为空时才会读 `model_dir()`）。
"""

from __future__ import annotations

import logging
import threading
import time
from pathlib import Path

import pytest

from modules.strategy.services import model_registry as reg


def _artifact(tmp_path: Path, name: str = "a.joblib", data: bytes = b"payload") -> Path:
    path = tmp_path / name
    path.write_bytes(data)
    return path


def _spy_lock(monkeypatch, seen: list):
    real_lock = reg.registry_lock

    def spy(base=None, timeout=None, stale_after=reg.STALE_LOCK_SECONDS):
        seen.append(timeout)
        return real_lock(base, timeout, stale_after)

    monkeypatch.setattr(reg, "registry_lock", spy)


def _always_locked(sentinel: PermissionError):
    def boom(src, dst):
        raise sentinel

    return boom


def test_lock_wait_limit_links_to_replace_budget():
    """T4-6.4.6 ①：`timeout is None` 时等锁上限 = 默认 + 预算（默认 10 + 1 = 11）。"""
    assert reg._lock_wait_limit(None, None) == (
        reg.DEFAULT_LOCK_TIMEOUT + reg.REPLACE_RETRY_SECONDS
    )
    assert reg._lock_wait_limit(None, 2.0) == reg.DEFAULT_LOCK_TIMEOUT + 2.0
    # 预算 0 仍是「默认 + 0」，不能退化成「默认 + 1」（评审 S6 / 变异 N7）
    assert reg._lock_wait_limit(None, 0.0) == reg.DEFAULT_LOCK_TIMEOUT
    # 显式 timeout 原样（T4-6.4.5 AC-8 的 CLI 公式依赖它，不许被放大）
    assert reg._lock_wait_limit(3.0, 15.0) == 3.0
    assert reg._lock_wait_limit(0.0, 15.0) == 0.0


def test_record_default_lock_wait_includes_budget(tmp_path, monkeypatch):
    """AC-1：`record(path)` 不传 timeout → `registry_lock` 收到 11.0（不是 10.0）。"""
    seen: list = []
    _spy_lock(monkeypatch, seen)
    reg.record(_artifact(tmp_path), base=tmp_path)
    assert seen == [11.0]


def test_record_explicit_budget_widens_lock_wait(tmp_path, monkeypatch):
    """AC-2：预算 2.0 → 等锁上限 12.0（预算变大，上限跟着变大）。"""
    seen: list = []
    _spy_lock(monkeypatch, seen)
    reg.record(_artifact(tmp_path), base=tmp_path, retry_seconds=2.0)
    assert seen == [12.0]


def test_record_explicit_timeout_not_widened(tmp_path, monkeypatch):
    """AC-3：显式 `timeout=3.0` 原样传入，不被预算联动放大。"""
    seen: list = []
    _spy_lock(monkeypatch, seen)
    reg.record(_artifact(tmp_path), base=tmp_path, timeout=3.0, retry_seconds=2.0)
    assert seen == [3.0]


@pytest.mark.parametrize(
    "kwargs, expected",
    [
        ({}, 11.0),
        ({"retry_seconds": 1.5}, 11.5),
        ({"timeout": 3.0}, 3.0),
    ],
)
def test_non_cli_callers_get_budget_aware_lock_wait(
    tmp_path, monkeypatch, kwargs, expected
):
    """AC-6（T4-6.4.10）：非 CLI 调用方也能容纳一个完整的替换预算。

    台账 ③ 曾怀疑「库层不替调用方组合预算与等锁上限」；T4-6.4.6 之后三入口都改成了
    `registry_lock(base, _lock_wait_limit(timeout, retry_seconds))`，本用例把它锁住：
    `training_service.py` 那种「只给路径 + meta」的调用拿到的是 **11.0s**（默认 10 + 默认预算 1），
    而不是 10.0s——否则第 2 个失败写者就会撞 `RegistryLockTimeout` 而不是原始 `PermissionError`。
    """
    seen: list = []
    _spy_lock(monkeypatch, seen)
    reg.record(_artifact(tmp_path), base=tmp_path, **kwargs)
    assert seen == [expected]


def test_invalid_budget_fails_before_taking_lock(tmp_path, monkeypatch):
    """AC-4：非法预算在取锁**之前**抛 ValueError（不占锁、不写盘、不留 tmp）。"""

    def never(base=None, timeout=None, stale_after=None):
        raise AssertionError("非法预算不该走到取锁")

    monkeypatch.setattr(reg, "registry_lock", never)
    with pytest.raises(ValueError):
        reg.record(_artifact(tmp_path), base=tmp_path, retry_seconds=-1)
    assert not reg.registry_path(tmp_path).exists()
    assert reg.tmp_files(reg.registry_path(tmp_path)) == []


def test_invalid_budget_rejected_before_lock_with_explicit_timeout(tmp_path, monkeypatch):
    """AC-4（续）：显式 `timeout` 也先把预算校验完——不该等拿到锁才报错。"""

    def never(base=None, timeout=None, stale_after=None):
        raise AssertionError("非法预算不该走到取锁")

    monkeypatch.setattr(reg, "registry_lock", never)
    with pytest.raises(ValueError) as ei:
        reg.record(_artifact(tmp_path), base=tmp_path, timeout=3.0, retry_seconds=-1)
    assert "替换预算不能为负" in str(ei.value)


def test_invalid_budget_beats_corrupt_registry(tmp_path):
    """AC-4（续）：坏档 + 非法预算 → 仍是 ValueError，不是 `RegistryCorrupt`。"""
    reg.registry_path(tmp_path).write_text("{", encoding="utf-8")
    with pytest.raises(ValueError) as ei:
        reg.record(_artifact(tmp_path), base=tmp_path, timeout=3.0, retry_seconds=-1)
    assert "替换预算不能为负" in str(ei.value)


def test_invalid_budget_beats_held_lock(tmp_path):
    """AC-4（续）：锁被占 + 非法预算 → 立刻 ValueError，不熬成 `RegistryLockTimeout`。"""
    reg.lock_path(tmp_path).write_text("held-by-someone", encoding="ascii")
    started = time.monotonic()
    with pytest.raises(ValueError) as ei:
        reg.record(_artifact(tmp_path), base=tmp_path, timeout=0.3, retry_seconds=-1)
    elapsed = time.monotonic() - started
    assert "替换预算不能为负" in str(ei.value)
    assert elapsed < 0.2, f"非法预算应在取锁前失败，实际等了 {elapsed:.2f}s"


def test_waiting_writer_outlasts_previous_writer_budget(tmp_path, monkeypatch):
    """AC-5：等锁上限随预算联动——能等到「上一个写者持满预算」之后的锁。

    复现方式（评审 M2 要求）：真并发持锁，而不是串行调用。
    `DEFAULT_LOCK_TIMEOUT=0.15`、`retry_seconds=0.35` → 修复后等锁上限 0.5s；
    持锁方按住 0.30s，修复后能拿到锁并抛原始 `PermissionError`，
    修复前（上限固定 0.15s）会在 0.15s 就抛 `RegistryLockTimeout`。
    """
    reg.save(reg._empty(), tmp_path)
    monkeypatch.setattr(reg, "DEFAULT_LOCK_TIMEOUT", 0.15)

    acquired = threading.Event()
    released = threading.Event()

    def holder():
        try:
            with reg.registry_lock(tmp_path, 5.0):
                acquired.set()
                time.sleep(0.30)
        finally:
            released.set()

    thread = threading.Thread(target=holder, daemon=True)
    thread.start()
    try:
        assert acquired.wait(5.0), "持锁方没有拿到锁"
        sentinel = PermissionError(13, "拒绝访问。", str(reg.registry_path(tmp_path)))
        monkeypatch.setattr(reg.os, "replace", _always_locked(sentinel))
        started = time.monotonic()
        with pytest.raises(PermissionError) as ei:
            reg.record(_artifact(tmp_path, "w.joblib"), base=tmp_path, retry_seconds=0.35)
        elapsed = time.monotonic() - started
        assert ei.value is sentinel, "必须抛原始 PermissionError，而不是等锁超时"
        assert not isinstance(ei.value, reg.RegistryLockTimeout)
        assert elapsed >= 0.25, f"没等过旧上限，用例无法区分联动：{elapsed:.2f}s"
    finally:
        thread.join(5.0)
        assert released.is_set(), "持锁方没有退出"


def test_replace_with_retry_never_reads_wall_clock(tmp_path, monkeypatch, caplog):
    """AC-6：预算上界只依赖单调钟——任何墙钟读数都会炸，用例仍全绿。"""
    real_time = time

    class _NoWallClock:
        """只给 model_registry 用的 time 替身：单调钟可用，墙钟一读就炸。

        不能直接 patch `time.time`（那会连 logging 的 `LogRecord.created` 一起打断，
        错误路径自己就崩了），所以只替换 `model_registry` 模块里的名字引用。
        没有显式给出的属性一律拒绝（评审 S5）：`time_ns` / `perf_counter` 也是墙钟派生，
        留着它们会让「预算改读墙钟」的变异逃掉。
        """

        monotonic = staticmethod(real_time.monotonic)
        sleep = staticmethod(real_time.sleep)

        def __getattr__(self, name):  # pragma: no cover - 只在误用时触发
            raise AssertionError(f"替换预算不许用 time.{name} 读墙钟")

    class _NoWallDatetime:
        """`from datetime import datetime` 的替身（评审 S1）：`datetime.now()` 是另一条墙钟通道。

        模块用 `from datetime import datetime` 引入类名，所以只 patch `reg.time` 拦不住
        `datetime.now()`；这里是**实例**替身（类级 `__getattr__` 对类对象不生效），
        任何属性访问与构造都直接失败。
        """

        def __call__(self, *args, **kwargs):  # pragma: no cover - 只在误用时触发
            raise AssertionError("替换预算不许构造 datetime 读墙钟")

        def __getattr__(self, name):  # pragma: no cover - 只在误用时触发
            raise AssertionError(f"替换预算不许用 datetime.{name} 读墙钟")

    monkeypatch.setattr(reg, "time", _NoWallClock)
    monkeypatch.setattr(reg, "datetime", _NoWallDatetime())
    path = reg.registry_path(tmp_path)
    tmp = path.with_suffix(".json.tmp")
    path.write_text("{}\n", encoding="utf-8")

    # 无冲突：一次替换成功，全程只需要 monotonic/sleep
    tmp.write_text('{"ok": 1}\n', encoding="utf-8")
    reg._replace_with_retry(tmp, path, retry_seconds=0.0)
    assert path.read_text(encoding="utf-8") == '{"ok": 1}\n'

    # 恒冲突 + 预算 0：第一次就判耗尽，抛原始异常（判定用的是 monotonic）
    sentinel = PermissionError(13, "拒绝访问。", str(path))
    monkeypatch.setattr(reg.os, "replace", _always_locked(sentinel))
    tmp.write_text('{"ok": 2}\n', encoding="utf-8")
    with caplog.at_level(logging.WARNING, logger=reg.__name__):
        with pytest.raises(PermissionError) as ei:
            reg._replace_with_retry(tmp, path, retry_seconds=0.0)
    assert ei.value is sentinel


def test_approve_and_rollback_also_link_lock_wait(tmp_path, monkeypatch):
    """AC-1（续）：三个写操作同一口径——`approve` / `rollback` 的等锁上限也随预算联动。"""
    seen: list = []
    _spy_lock(monkeypatch, seen)
    first = _artifact(tmp_path, "x.joblib", b"payload-x")
    second = _artifact(tmp_path, "y.joblib", b"payload-y")
    aid_first = reg.record(first, base=tmp_path)["id"]
    aid_second = reg.record(second, base=tmp_path)["id"]
    seen.clear()
    reg.approve(aid_first, base=tmp_path, retry_seconds=2.0)
    reg.approve(aid_second, base=tmp_path, retry_seconds=2.0)
    reg.rollback(base=tmp_path, retry_seconds=2.0)
    assert seen == [12.0, 12.0, 12.0]


def test_save_docstring_documents_failure_contract():
    """AC-7：`save()` 的 docstring 必须写清四条失败契约（不是只含几个词）。"""
    doc = " ".join((reg.save.__doc__ or "").split())
    for clause in (
        "目标文件**保持原样**",
        "临时文件 保留在原位",
        "原始 `PermissionError` 对象",
        "在**写盘前**抛 `ValueError`",
        "其它 `OSError`",
    ):
        assert clause in doc, f"save() docstring 缺契约条款：{clause}"
