# -*- coding: utf-8 -*-
"""`--record` 的路径守卫（T4-6.4.39）。

背景：`--record` 把路径原样交给库层，`artifact_id()` 第一件事就是 `open(path, "rb")`。
于是路径打错时 CLI 抛未捕获 `FileNotFoundError`（traceback + 退出码 1），
而同类用法错误在本 CLI 里统一是「一行提示 + 退出码 2」。传目录更糟：Windows 上
`open(dir, "rb")` 抛 `PermissionError`，会被 `_replace_hint` 误指成「替换预算不足」。

本文件锁住三件事：

1. 守卫的四种判定：缺文件 / 目录 / 未给 / 合法文件；
2. `main()` 在 `_command` 之前拒绝（`reg.record` 零调用）；
3. 真实子进程同样退出码 2 且无 `Traceback`，合法路径仍按原样登记（用临时注册表）。
"""

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from scripts.ops import model_registry as reg

QS_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = QS_ROOT / "scripts" / "ops" / "model_registry.py"
TIMEOUT_SECONDS = 60


def _ns(**overrides):
    return argparse.Namespace(**overrides)


def _run(args):
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        cwd=str(QS_ROOT),
        capture_output=True,
        timeout=TIMEOUT_SECONDS,
        encoding="utf-8",
        errors="strict",
        env=env,
    )


def test_missing_file_is_reported_with_next_step(tmp_path):
    """AC-2：缺文件 → 非空提示，含「不存在」与该路径，并给出下一步。"""
    missing = tmp_path / "nope.joblib"

    msg = reg._record_target_message(_ns(record=str(missing)))

    assert msg
    assert "不存在" in msg
    assert str(missing) in msg
    assert "下一步" in msg


def test_absent_or_existing_file_is_allowed(tmp_path):
    """AC-3：未给 `--record` 与指向已存在普通文件 → `None`（放行）。"""
    artifact = tmp_path / "ok.joblib"
    artifact.write_bytes(b"payload")

    assert reg._record_target_message(_ns()) is None
    assert reg._record_target_message(_ns(record=None)) is None
    assert reg._record_target_message(_ns(record="")) is None
    assert reg._record_target_message(_ns(record=str(artifact))) is None


def test_directory_is_rejected_as_not_a_file(tmp_path):
    """AC-4：指向目录 → 非空提示且含「不是文件」（Windows 上否则会撞 PermissionError）。"""
    msg = reg._record_target_message(_ns(record=str(tmp_path)))

    assert msg
    assert "不是文件" in msg
    assert str(tmp_path) in msg


def test_main_rejects_missing_file_before_touching_registry(monkeypatch):
    """AC-5：`main()` 返回 2 且 `reg.record` 零调用（拒绝发生在库层之前）。"""
    calls = []
    monkeypatch.setattr(reg.reg, "record", lambda *a, **kw: calls.append((a, kw)))

    rc = reg.main(["--record", "missing-artifact.joblib"])

    assert rc == 2
    assert calls == []


def test_missing_file_hint_uses_exception_filename():
    """兜底提示取 `exc.filename`（`str(exc)` 在 Windows 上会把反斜杠再转义）。"""
    # 评审 M2：必须用**真反斜杠**路径 —— `str(exc)` 会把每个反斜杠再转义成两个，
    # 这也是 `_missing_record_hint` 取 `exc.filename` 而不是 `str(exc)` 的原因。
    raw_path = r"storage\models\x.joblib"
    exc = FileNotFoundError(2, "No such file or directory", raw_path)

    hint = reg._missing_record_hint(exc)

    assert raw_path in hint
    assert "不存在" in hint
    # `str(exc)` 形如 `[Errno 2] No such file or directory: 'storage\\models\\x.joblib'`，
    # 反斜杠会被二次转义；提示里必须是用户原样给的单反斜杠路径。
    assert r"\\models" not in hint


def test_main_converts_library_missing_file_to_hint(monkeypatch, capsys, tmp_path):
    """AC-6（兜底）：守卫通过但登记时文件已消失 → 仍是一行提示 + 退出码 2。"""
    artifact = tmp_path / "vanishing.joblib"
    artifact.write_bytes(b"payload")

    def boom(*args, **kwargs):
        raise FileNotFoundError(2, "No such file or directory", str(artifact))

    monkeypatch.setattr(reg.reg, "record", boom)

    rc = reg.main(["--record", str(artifact)])

    assert rc == 2
    err = capsys.readouterr().err
    assert "工件不存在" in err
    assert "Traceback" not in err


def test_subprocess_exits_two_without_traceback():
    """AC-6：真实子进程 → 退出码 2、stderr 含提示、无 `Traceback`。"""
    proc = _run(["--record", "missing-artifact.joblib"])

    assert proc.returncode == 2
    assert "工件不存在" in proc.stderr
    assert "Traceback" not in proc.stderr
    assert "Traceback" not in proc.stdout


def test_valid_path_still_registers(tmp_path, monkeypatch):
    """AC-7：合法路径仍然登记成功（临时注册表，输出以「已登记」开头）。"""
    base = tmp_path / "models"
    base.mkdir()
    artifact = tmp_path / "real.joblib"
    artifact.write_bytes(b"payload-t6439")
    monkeypatch.setattr(reg.reg, "registry_path", lambda base_arg=None: base / "model_registry.json")

    rc = reg.main(["--record", str(artifact)])

    assert rc == 0
    data = reg.reg.load(base)
    assert len(data["entries"]) == 1
    assert list(data["entries"].values())[0]["file"].endswith("real.joblib")


def test_main_output_shape_for_valid_path(tmp_path, monkeypatch, capsys):
    """AC-7（补充）：合法路径的 stdout 仍是「已登记 <id> → <file>（未审批…）」。"""
    base = tmp_path / "models"
    base.mkdir()
    artifact = tmp_path / "real2.joblib"
    artifact.write_bytes(b"payload-t6439-b")
    monkeypatch.setattr(reg.reg, "registry_path", lambda base_arg=None: base / "model_registry.json")

    assert reg.main(["--record", str(artifact)]) == 0

    out = capsys.readouterr().out
    assert re.search(r"^已登记 sha256:[0-9a-f]{12} → ", out, flags=re.MULTILINE), out
    assert "未审批" in out


def test_library_missing_file_without_record_still_raises(monkeypatch):
    """AC-9（评审 M3）：非 `--record` 场景的 `FileNotFoundError` 必须原样抛出。

    设计契约（`02-设计.md` 兜底段）：兜底只把 `--record` 的缺文件转成一行提示，
    其它子命令的缺文件是真实故障，必须保留 traceback，不能被静默吞成退出码 2。
    """
    sentinel = FileNotFoundError(2, "No such file or directory", "storage/models/gone.json")

    def boom(*args, **kwargs):
        raise sentinel

    monkeypatch.setattr(reg.reg, "load", boom)

    with pytest.raises(FileNotFoundError) as excinfo:
        reg.main(["--list"])

    assert excinfo.value is sentinel
