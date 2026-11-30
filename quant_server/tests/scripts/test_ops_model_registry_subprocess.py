# -*- coding: utf-8 -*-
"""运维 CLI 的真实子进程端到端（T4-6.4.26）。

被测对象是 `quant_server/scripts/ops/model_registry.py`。此前的护栏用例都在**同一进程内**
调 `main(argv)` 并断言返回值（T4-6.4.19/6.4.20/6.4.21/6.4.22/6.4.25），测不到三件事：

1. 退出码是否真的由 `raise SystemExit(main())` 落到进程上（返回 2 ≠ 进程退出 2）；
2. 中文文案在 `sys.stdout.encoding`（本机 `cp936`/GBK）下能否正常写出；
3. 未捕获异常是否会在真实进程里变成 traceback。

所以这里起真实子进程，用 `sys.executable`（跑测试的解释器）而不是硬编码 venv 路径。
"""

import locale
import os
import subprocess
import sys
from pathlib import Path

import pytest

QS_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = QS_ROOT / "scripts" / "ops" / "model_registry.py"
TIMEOUT_SECONDS = 60


def _run(args, *, encoding="utf-8", with_io_encoding=True):
    """在 quant_server/ 下起一个真实 CLI 子进程，返回 (rc, stdout, stderr)。"""
    env = dict(os.environ)
    if with_io_encoding:
        env["PYTHONIOENCODING"] = encoding
    else:
        env.pop("PYTHONIOENCODING", None)
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        cwd=str(QS_ROOT),
        env=env,
        capture_output=True,
        timeout=TIMEOUT_SECONDS,
    )
    return (
        proc.returncode,
        proc.stdout.decode(encoding, errors="strict"),
        proc.stderr.decode(encoding, errors="strict"),
    )


def test_list_exits_zero_in_real_process():
    """AC-1：`--list` 在真实子进程里退出码 0，stdout 有工件行。"""
    rc, out, err = _run(["--list"])

    assert rc == 0
    assert "工件数：" in out
    assert "Traceback" not in out + err


@pytest.mark.parametrize(
    "args, expect",
    [
        (["--list", "--wait-replace", "abc"], "不是数字（秒）"),
        (["--list", "--target", "x"], "--target"),
        (["--prune-quarantine", "--keep", "0"], "--keep"),
    ],
)
def test_usage_error_exits_two_without_traceback(args, expect):
    """AC-2/3/4：用法错误 → 真实退出码 2，stderr 有可读文案，且不是 traceback。"""
    rc, out, err = _run(args)

    assert rc == 2
    assert expect in err
    assert "Traceback" not in out + err
    assert "工件数：" not in out


def test_default_console_encoding_still_decodes():
    """AC-5：不设 `PYTHONIOENCODING` 时，stdout 按本机控制台编码可解、退出码仍 0。

    本机 `locale.getpreferredencoding(False)` 为 `cp936`；子进程按 GBK 写控制台，
    父进程必须用同一编码解码（按 UTF-8 读会得到乱码，这正是本用例要防的）。
    """
    native = locale.getpreferredencoding(False) or "utf-8"
    rc, out, err = _run(["--list"], encoding=native, with_io_encoding=False)

    assert rc == 0
    assert "工件数：" in out
    assert "Traceback" not in out + err
