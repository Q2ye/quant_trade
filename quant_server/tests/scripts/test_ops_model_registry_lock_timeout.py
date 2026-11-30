"""T4-6.4：运维 CLI 撞锁时的可诊断行为（退出码 2 + 一行提示）。

此前 `RegistryLockTimeout` 直接冒泡到 `__main__`：运维看到的是回溯 + 退出码 1，
与「参数写错」「文件不存在」不可区分。本文件钉住三件事：
1. 锁超时 → 退出码 **2**、stdout 为空、stderr 含「另一进程」与「稍后重试」；
2. `record`/`approve`/`rollback` 三条写路径行为一致；
3. 非锁异常**不被**吞成 2（否则真正的登记错误会被降级成"重试就好"）。
"""

import importlib.util
import sys
from pathlib import Path

import pytest

_CLI_PATH = (
    Path(__file__).resolve().parents[2] / "scripts" / "ops" / "model_registry.py"
)


def _load_cli():
    spec = importlib.util.spec_from_file_location("_cli_registry_lock_timeout", _CLI_PATH)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


cli = _load_cli()

# 同 fmt 文件：这些用例用 `a.joblib` 假路径配 `reg.record` 替身，只验证撞锁文案。
@pytest.fixture(autouse=True)
def _skip_record_path_guard(request, monkeypatch):
    if "fake_record_path" not in request.keywords:
        return
    monkeypatch.setattr(cli, "_record_target_message", lambda args: None)



def _boom(*args, **kwargs):
    raise cli.reg.RegistryLockTimeout("等待模型注册表写锁超时（10.00s）: /tmp/x.lock")


@pytest.mark.fake_record_path
def test_record_lock_timeout_exits_2(monkeypatch, capsys):
    """AC-1：record 撞锁 → 退出码 2，stderr 给出原因与下一步。"""
    monkeypatch.setattr(cli.reg, "record", _boom)
    monkeypatch.setattr(sys, "argv", ["model_registry.py", "--record", "a.joblib"])

    rc = cli.main()

    out, err = capsys.readouterr()
    assert rc == 2
    assert out == ""
    assert "另一进程" in err
    assert "稍后重试" in err
    assert str(cli.reg.lock_path()) in err
    assert "300s" in err, "提示里应给出陈旧锁自动回收的时长"


@pytest.mark.parametrize("argv", [["--approve", "sha256:abc"], ["--rollback"]])
def test_other_write_paths_also_exit_2(monkeypatch, capsys, argv):
    """AC-2：approve / rollback 撞锁同样返回 2（三条写路径一致）。"""
    monkeypatch.setattr(cli.reg, "approve", _boom)
    monkeypatch.setattr(cli.reg, "rollback", _boom)
    monkeypatch.setattr(sys, "argv", ["model_registry.py", *argv])

    assert cli.main() == 2
    _, err = capsys.readouterr()
    assert "另一进程" in err


@pytest.mark.fake_record_path
def test_non_lock_error_is_not_swallowed(monkeypatch):
    """AC-3：非锁异常照常冒泡（不被转成 2，避免把真失败说成"重试就好"）。"""

    def _bad(*args, **kwargs):
        raise ValueError("bad artifact")

    monkeypatch.setattr(cli.reg, "record", _bad)
    monkeypatch.setattr(sys, "argv", ["model_registry.py", "--record", "a.joblib"])

    with pytest.raises(ValueError, match="bad artifact"):
        cli.main()


@pytest.mark.fake_record_path
def test_success_path_still_exits_0(monkeypatch, capsys):
    """AC-4：成功登记退出码仍为 0，文案逐字不变。"""
    monkeypatch.setattr(
        cli.reg, "record", lambda path, meta=None: {"id": "sha256:abc", "file": "a.joblib"}
    )
    monkeypatch.setattr(sys, "argv", ["model_registry.py", "--record", "a.joblib"])

    rc = cli.main()

    out, _ = capsys.readouterr()
    assert rc == 0
    assert "已登记 sha256:abc" in out
