"""T4-6.4.9：注册表临时文件唯一化 + 陈旧 tmp 清理。

锁的是「替换失败后留下的可恢复载荷不会被下一次写入覆盖」这一件事，以及清理动作的
三条边界：只清本注册表的、只清超过 7 天未改动的、删不掉只 WARNING 不抛错。
"""

from __future__ import annotations

import logging
import os
import re
import time
from pathlib import Path

import pytest

from modules.strategy.services import model_registry as reg

TMP_RE = re.compile(r"^model_registry\.json\.(\d+)-([0-9a-f]{8})\.tmp$")


def _payload(tag: str) -> dict:
    data = reg._empty()
    data["entries"] = {
        f"sha256:{tag}": {
            "artifact": f"/tmp/{tag}.joblib",
            "recorded_at": "2026-11-30T00:00:00",
            "meta": {},
        }
    }
    return data


class _Holder:
    """以不带 delete 共享的方式持住目标文件，使 `os.replace` 撞 WinError 5。"""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._handle = None

    def __enter__(self):
        self._handle = open(self.path, "rb")
        return self

    def __exit__(self, *exc_info):
        self._handle.close()
        return False


def _failing_save(path: Path, base: Path, tag: str) -> Path:
    with _Holder(path):
        with pytest.raises(PermissionError):
            reg.save(_payload(tag), base, retry_seconds=0.05)
    files = reg.tmp_files(path)
    return files


def _touch_old(path: Path, *, age_seconds: float) -> None:
    stamp = time.time() - age_seconds
    os.utime(path, (stamp, stamp))


def _write_tmp(path: Path, body: str = "{}\n") -> Path:
    tmp = reg.new_tmp_path(path)
    tmp.write_text(body, encoding="utf-8")
    return tmp


@pytest.fixture()
def registry(tmp_path: Path) -> Path:
    path = reg.registry_path(tmp_path)
    reg.save(reg._empty(), tmp_path)
    assert path.exists()
    return path


def test_constants_are_pinned() -> None:
    """常量取值是契约的一部分（清理阈值变化必须显式改这里）。"""
    assert reg.TMP_TOKEN_HEX == 8
    assert reg.TMP_STALE_SECONDS == 7 * 24 * 3600 == 604800


def test_tmp_name_shape_pid_and_location(tmp_path: Path) -> None:
    """AC-1/AC-7：名字含 pid 与 8 位十六进制随机串，且与目标同目录（同卷才原子）。"""
    path = reg.registry_path(tmp_path)
    first = reg.new_tmp_path(path)
    second = reg.new_tmp_path(path)

    matched = TMP_RE.match(first.name)
    assert matched is not None, first.name
    assert matched.group(1) == str(os.getpid())
    assert first.parent == path.parent
    assert first != second, "两次写入必须拿到不同名字"


def test_tmp_files_only_lists_own_registry(tmp_path: Path) -> None:
    """AC-7：只返回本注册表的 `<名>.<pid>-<8hex>.tmp`。"""
    path = reg.registry_path(tmp_path)
    own = _write_tmp(path)
    (tmp_path / "notes.tmp").write_text("x", encoding="utf-8")
    (tmp_path / "model_registry.json.tmp").write_text("legacy", encoding="utf-8")
    other = tmp_path / "other.json"
    other.write_text("{}", encoding="utf-8")

    assert reg.tmp_files(path) == [own]

    # 同前缀但令牌形状不对：不算本模块的临时文件
    (tmp_path / "model_registry.json.123-notahex.tmp").write_text("x", encoding="utf-8")
    (tmp_path / "model_registry.json.1-0123456789.tmp").write_text("x", encoding="utf-8")
    # 同前缀但主干多一段（`stem` 不一致）：是别人的同名前缀档，不是本注册表的 tmp
    (tmp_path / "model_registry.json.bak.1-deadbeef.tmp").write_text("x", encoding="utf-8")
    assert reg.tmp_files(path) == [own]


def test_failed_save_keeps_payload_under_unique_name(registry: Path, tmp_path: Path) -> None:
    """AC-1：失败后恰有 1 个唯一名临时文件，内容就是本次 payload，注册表字节不变。"""
    before = registry.read_bytes()
    files = _failing_save(registry, tmp_path, "AAAA")

    assert len(files) == 1
    assert TMP_RE.match(files[0].name) is not None
    assert "AAAA" in files[0].read_text(encoding="utf-8")
    assert registry.read_bytes() == before


def test_second_failure_does_not_overwrite_first_payload(
    registry: Path, tmp_path: Path
) -> None:
    """AC-2：第二次失败换了个名字，第一次的载荷仍在盘上（本 REQ 的核心断言）。"""
    _failing_save(registry, tmp_path, "AAAA")
    files = _failing_save(registry, tmp_path, "BBBB")

    assert len(files) == 2
    bodies = [item.read_text(encoding="utf-8") for item in files]
    assert any("AAAA" in body for body in bodies), "第一次的可恢复载荷被覆盖了"
    assert any("BBBB" in body for body in bodies)


def test_successful_save_consumes_tmp(registry: Path, tmp_path: Path) -> None:
    """AC-3：成功路径的临时文件被 `os.replace` 消费，注册表内容为新 payload。"""
    reg.save(_payload("CCCC"), tmp_path)

    assert reg.tmp_files(registry) == []
    assert "CCCC" in registry.read_text(encoding="utf-8")


def test_stale_tmp_pruned_with_warning(
    registry: Path, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """AC-4：超过 7 天的临时文件在下次 `save()` 时被删，并留下 1 条 WARNING。"""
    stale = _write_tmp(registry)
    _touch_old(stale, age_seconds=reg.TMP_STALE_SECONDS + 3600)
    fresh = _write_tmp(registry)

    with caplog.at_level(logging.WARNING, logger=reg.__name__):
        reg.save(reg._empty(), tmp_path)

    assert not stale.exists(), "超过阈值的临时文件应被清理"
    assert fresh.exists(), "未到阈值的临时文件不许动"
    warnings = [
        record.getMessage()
        for record in caplog.records
        if record.name == reg.__name__ and record.levelno == logging.WARNING
    ]
    joined = " ".join(warnings)
    assert "陈旧" in joined
    assert stale.name in joined
    # 份数是运维判断「要不要人工介入」的依据：必须恰 1 条汇总、且写的是真实份数。
    summary = [message for message in warnings if "已清理" in message]
    assert len(summary) == 1, summary
    assert "已清理 1 个" in summary[0]
    assert fresh.name not in summary[0]


def test_fresh_tmp_is_never_pruned(registry: Path, tmp_path: Path) -> None:
    """AC-4 反面：刚写的临时文件（并发写者正在用）不许被清理。"""
    fresh = _write_tmp(registry)
    _touch_old(fresh, age_seconds=3600)

    reg.save(reg._empty(), tmp_path)

    assert fresh.exists()


def test_prune_ignores_foreign_names(registry: Path, tmp_path: Path) -> None:
    """AC-5：历史固定名、同目录其它 `.tmp`、注册表本体、`.corrupt-*` 一律不碰。"""
    legacy = tmp_path / "model_registry.json.tmp"
    legacy.write_text("legacy payload", encoding="utf-8")
    notes = tmp_path / "notes.tmp"
    notes.write_text("notes", encoding="utf-8")
    backup = tmp_path / "model_registry.json.corrupt-20260101-000000"
    backup.write_text("{}", encoding="utf-8")
    for item in (legacy, notes, backup):
        _touch_old(item, age_seconds=reg.TMP_STALE_SECONDS * 4)

    reg.save(reg._empty(), tmp_path)

    assert legacy.exists() and legacy.read_text(encoding="utf-8") == "legacy payload"
    assert notes.exists() and backup.exists()


def test_prune_uses_mtime_not_ctime(registry: Path, tmp_path: Path) -> None:
    """AC-4：判据是 mtime（`os.utime` 只改 mtime，ctime 仍是刚刚）—— 必须被清理。"""
    stale = _write_tmp(registry)
    _touch_old(stale, age_seconds=reg.TMP_STALE_SECONDS + 60)
    assert stale.stat().st_ctime > time.time() - 600, "前提：ctime 是新的"

    reg.save(reg._empty(), tmp_path)

    assert not stale.exists()


def test_prune_threshold_boundary(registry: Path, tmp_path: Path) -> None:
    """AC-4：恰好等于阈值（7 天）保留，超过 60s 才清理。"""
    exactly = _write_tmp(registry)
    _touch_old(exactly, age_seconds=reg.TMP_STALE_SECONDS - 5)
    beyond = _write_tmp(registry)
    _touch_old(beyond, age_seconds=reg.TMP_STALE_SECONDS + 60)

    reg.save(reg._empty(), tmp_path)

    assert exactly.exists()
    assert not beyond.exists()


def test_undeletable_stale_tmp_only_warns(
    registry: Path, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """AC-6：陈旧临时文件删不掉（这里用同名目录）→ 只 WARNING，`save()` 仍成功。"""
    stuck = reg.new_tmp_path(registry)
    stuck.mkdir()
    _touch_old(stuck, age_seconds=reg.TMP_STALE_SECONDS + 60)

    with caplog.at_level(logging.WARNING, logger=reg.__name__):
        path = reg.save(_payload("DDDD"), tmp_path)

    assert path == registry
    assert "DDDD" in registry.read_text(encoding="utf-8")
    assert stuck.is_dir(), "删不掉的东西不许被强行处理"
    messages = [record.getMessage() for record in caplog.records]
    assert any("删不掉" in message for message in messages), "跳过清理必须留痕"
    assert not any("已清理" in message for message in messages), "没删成就不许报已清理"


def test_failure_message_states_no_overwrite(
    registry: Path, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """AC-8：失败文案仍含绝对路径，并明确「后续写入不会覆盖它」。"""
    with caplog.at_level(logging.WARNING, logger=reg.__name__):
        with _Holder(registry):
            with pytest.raises(PermissionError):
                reg.save(_payload("EEEE"), tmp_path, retry_seconds=0.05)

    tmp = reg.tmp_files(registry)[0]
    message = [
        record.getMessage()
        for record in caplog.records
        if "注册表替换被占用" in record.getMessage()
    ][0]
    assert str(tmp.resolve()) in message
    assert str(registry.resolve()) in message
    assert "不会覆盖" in message


def test_prune_runs_before_replace_so_failure_still_cleans(
    registry: Path, tmp_path: Path
) -> None:
    """AC-4 边界：清理发生在写 tmp 之前，因此替换失败也照样清掉陈旧 tmp。

    变异「把 `_prune_stale_tmps()` 挪到 `_replace_with_retry()` 之后」只在失败路径
    暴露：成功路径上刚写的 tmp 是新鲜的、删不到，失败路径则完全不清。
    """
    stale = _write_tmp(registry)
    _touch_old(stale, age_seconds=reg.TMP_STALE_SECONDS + 60)

    with _Holder(registry):
        with pytest.raises(PermissionError):
            reg.save(_payload("FFFF"), tmp_path, retry_seconds=0.05)

    assert not stale.exists(), "失败路径也必须先清理陈旧临时文件"
    remaining = reg.tmp_files(registry)
    assert len(remaining) == 1, "本次失败的载荷要留下（与清理互不影响）"
    assert "FFFF" in remaining[0].read_text(encoding="utf-8")


def test_prune_threshold_is_inclusive_at_seven_days(registry: Path) -> None:
    """AC-4 精确边界：恰好 7 天（`<=`）保留，多 1 秒才清理。

    用 `_prune_stale_tmps(now=...)` 固定「当前时间」，避免用真实时钟时
    1 天量级的 mtime 与 `time.time()` 之间的漂移把边界判断测成随机结果。
    """
    base = 1_800_000_000.0
    exactly = _write_tmp(registry)
    os.utime(exactly, (base - reg.TMP_STALE_SECONDS,) * 2)
    beyond = _write_tmp(registry)
    os.utime(beyond, (base - reg.TMP_STALE_SECONDS - 1,) * 2)

    removed = reg._prune_stale_tmps(registry, now=base)

    assert removed == [beyond]
    assert exactly.exists(), "恰好等于阈值属于「未超过」，不许删"
    assert not beyond.exists()


def test_tmp_files_sorted_by_name(registry: Path) -> None:
    """AC-7：诊断入口按名字序返回（`02` 契约）—— 派发顺序稳定，便于比对与脚本消费。"""
    names = [
        "model_registry.json.1-0000000c.tmp",
        "model_registry.json.1-0000000a.tmp",
        "model_registry.json.1-0000000b.tmp",
    ]
    for name in names:
        (registry.parent / name).write_text("{}", encoding="utf-8")

    listed = reg.tmp_files(registry)

    assert [item.name for item in listed] == sorted(names)


def test_prune_never_blocks_when_listing_fails(
    registry: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """AC-6 扩展：连「列出临时文件」都失败（目录不可读）也只需 WARNING，写入照常。"""

    def boom(_path: Path) -> list[Path]:
        raise OSError("directory unreadable")

    monkeypatch.setattr(reg, "tmp_files", boom)

    with caplog.at_level(logging.WARNING, logger=reg.__name__):
        reg.save(_payload("GGGG"), tmp_path)

    assert "GGGG" in registry.read_text(encoding="utf-8")
    assert any("列不出来" in record.getMessage() for record in caplog.records)


def test_token_width_constant_drives_regex() -> None:
    """AC-7：正则的令牌宽度由 `TMP_TOKEN_HEX` 拼出来，改常量不会再出现「生成与识别不一致」。"""
    width = reg.TMP_TOKEN_HEX
    accepted = f"model_registry.json.1-{'0' * width}.tmp"
    rejected = f"model_registry.json.1-{'0' * (width + 2)}.tmp"

    assert reg._TMP_NAME_RE.match(accepted) is not None
    assert reg._TMP_NAME_RE.match(rejected) is None

