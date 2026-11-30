# -*- coding: utf-8 -*-
"""运维 CLI `--list` 的格式化：历史条目缺 `best_iteration` 时显示 `-`（T4-5.1.4.1）。

被测对象是脚本 `quant_server/scripts/ops/model_registry.py`（不在包里），
故用 importlib 按文件路径加载；只测纯函数，不碰真实注册表文件。
"""

import argparse
import ast
import importlib.util
import json
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "ops" / "model_registry.py"
REAL_REGISTRY = Path(__file__).resolve().parents[2] / "storage" / "models" / "model_registry.json"


def _load_module():
    spec = importlib.util.spec_from_file_location(
        "ops_model_registry_under_test", SCRIPT
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


M = _load_module()

# T4-6.4.39：`--record` 缺文件守卫（`_record_target_message`）会在 `_command` 之前拦下
# 不存在的路径。下面这些用例只验证**参数装配/撞锁文案**，用的是 `a.joblib` 假路径配
# `reg.record` 替身，因此按 marker 逐条绕过守卫；守卫本身由
# `test_ops_model_registry_record_target.py` 覆盖，守卫**顺序**由本文件里未加 marker 的
# 用例（如 `test_main_rejects_misplaced_modifiers`）守住。
@pytest.fixture(autouse=True)
def _skip_record_path_guard(request, monkeypatch):
    if "fake_record_path" not in request.keywords:
        return
    monkeypatch.setattr(M, "_record_target_message", lambda args: None)



def _entry(**extra):
    base = {
        "id": "sha256:abc",
        "file": "m.joblib",
        "recorded_at": "2026-11-27T07:17:05",
        "size": 1024,
    }
    base.update(extra)
    return base


# ------------------------------------------------------------ _best_iteration_text
def test_missing_key_is_dash_not_keyerror():
    """AC-1：历史条目没有该键 → `-`，且不抛 KeyError。"""
    assert M._best_iteration_text(_entry()) == "-"


def test_zero_is_shown_as_zero_not_dash():
    """AC-2：0 是合法值（未启用早停），不得被真值兜底吞成 `-`。"""
    assert M._best_iteration_text(_entry(best_iteration=0)) == "0"


def test_positive_value_is_shown_as_is():
    """AC-2：早停后的真实树数原样显示。"""
    assert M._best_iteration_text(_entry(best_iteration=8)) == "8"


def test_dirty_values_fall_back_to_dash():
    """AC-3：None/字符串/bool/负数/非整数浮点 → `-`，不抛异常。"""
    for dirty in (
        None,
        "8",
        True,
        False,
        -1,
        -1.0,
        -0.5,
        8.7,
        float("nan"),
        float("inf"),
        [],
        {},
    ):
        assert M._best_iteration_text(_entry(best_iteration=dirty)) == "-", dirty


def test_fmt_uses_helper_so_dirty_values_are_sanitized():
    """F3：`_fmt` 必须走 helper——否则脏值会绕过净化直接进 `--list` 的输出。"""
    for dirty in (None, "8", 8.7, -1.0):
        line = M._fmt(_entry(best_iteration=dirty), "sha256:abc")
        assert "best_iteration=-" in line, dirty
    assert "best_iteration=0" in M._fmt(_entry(best_iteration=0), "sha256:abc")


def test_integral_float_is_shown_as_int():
    """JSON 可能把 8 反序列化成 8.0——按整数显示，不当作脏值。"""
    assert M._best_iteration_text(_entry(best_iteration=8.0)) == "8"


# ------------------------------------------------------------------------- _fmt
def test_fmt_appends_best_iteration_for_new_entry():
    """新条目：`_fmt` 输出含 best_iteration=8，且既有字段顺序不变。"""
    line = M._fmt(_entry(best_iteration=8, label_type="ternary", num_class=3), "sha256:abc")
    assert line.startswith("* sha256:abc  ternary  num_class=3  auc_val=None  best_iteration=8  ")
    assert line.endswith("m.joblib  recorded_at=2026-11-27T07:17:05")


def test_fmt_shows_dash_for_legacy_entry_and_keeps_mark():
    """AC-1：历史条目在 `--list` 里显示 `-`；非 approved 不带 `*`。"""
    line = M._fmt(_entry(), "sha256:other")
    assert line.startswith("  sha256:abc  ")
    assert "best_iteration=-" in line


def test_fmt_keeps_legacy_fields_unchanged():
    """既有字段（label_type/num_class/auc_val/file/recorded_at）内容不变。"""
    entry = _entry(label_type="binary", num_class=2, auc_val=0.61)
    line = M._fmt(entry, "sha256:abc")
    assert "binary" in line
    assert "num_class=2" in line
    assert "auc_val=0.61" in line
    assert "m.joblib" in line
    assert "recorded_at=2026-11-27T07:17:05" in line


def test_real_registry_legacy_entries_render_dash():
    """AC-4：现网注册表里 T4-5.1.4 **之前**登记的条目渲染 `best_iteration=-`。

    只断言 legacy 子集，不要求「全部条目都没有该键」——否则下一次正常训练登记
    （写侧会带上正整数）就会让这条用例变红。
    """
    data = json.loads(REAL_REGISTRY.read_text(encoding="utf-8"))
    entries = data["entries"]
    approved = data.get("approved")
    legacy = [e for e in entries.values() if "best_iteration" not in e]
    assert len(legacy) == 4, f"现网应有 4 个历史条目，实际 {len(legacy)}"
    assert all("best_iteration=-" in M._fmt(e, approved) for e in legacy)


def test_real_registry_approved_mark_still_works():
    """approved 行的 `*` 前缀不受新字段影响（用合成条目，不依赖现网是否有 approved）。"""
    line = M._fmt(_entry(id="sha256:x"), "sha256:x")
    assert line.startswith("* sha256:x  ")
    assert "best_iteration=-" in line


# --------------------------------------------------- 坏档：退出码与下一步（T4-6.4.4）
@pytest.fixture()
def corrupt_registry(tmp_path, monkeypatch):
    """把 CLI 指向临时目录里的一份坏档（不碰真实注册表）。"""
    path = tmp_path / "model_registry.json"
    path.write_text('{"version": 1, "approved": "sha256:de', encoding="utf-8")
    monkeypatch.setattr(M.reg, "registry_path", lambda base=None: path)
    return path


def test_cli_approve_on_corrupt_exits_2_with_quarantine_hint(
    corrupt_registry, monkeypatch, capsys
):
    """AC-8：坏档时 `--approve` 不许静默清表 —— exit 2 + 明确下一步命令。"""
    monkeypatch.setattr(sys, "argv", ["model_registry.py", "--approve", "sha256:x"])

    code = M.main()

    err = capsys.readouterr().err
    assert code == 2
    assert "--quarantine" in err
    assert "覆盖" in err  # 说明「为什么不能继续写」
    assert corrupt_registry.read_text(encoding="utf-8").endswith('"sha256:de')


def test_cli_quarantine_on_corrupt_exits_0(corrupt_registry, monkeypatch, capsys):
    """AC-8：`--quarantine` 打印备份路径并以 0 退出。"""
    monkeypatch.setattr(sys, "argv", ["model_registry.py", "--quarantine"])

    code = M.main()

    out = capsys.readouterr().out
    assert code == 0
    assert "已隔离到" in out
    assert not corrupt_registry.exists()
    assert len(list(corrupt_registry.parent.glob("model_registry.json.corrupt-*"))) == 1


def test_cli_list_on_corrupt_still_exits_0(corrupt_registry, monkeypatch, capsys):
    """AC-9：只读路径 `--list` 仍容忍坏档（0 条目、exit 0）。"""
    monkeypatch.setattr(sys, "argv", ["model_registry.py", "--list"])

    code = M.main()

    out = capsys.readouterr().out
    assert code == 0
    assert "工件数：0" in out


# ------------------------------- --wait-replace：区间校验 / 同步放宽 / 失败出口（T4-6.4.5）
@pytest.mark.parametrize("bad", ["-1", "abc", "61", "nan", "inf"])
def test_wait_replace_rejects_out_of_range(bad, monkeypatch, capsys):
    """AC-7：区间外由 argparse 直接拒绝（exit 2），不进业务流程。"""
    monkeypatch.setattr(
        sys, "argv", ["model_registry.py", "--record", "x.joblib", "--wait-replace", bad]
    )
    with pytest.raises(SystemExit) as ei:
        M.main()
    assert ei.value.code == 2
    assert "--wait-replace" in capsys.readouterr().err


@pytest.mark.parametrize(
    "wait, expected_timeout",
    [
        (5, 10.0),  # 5 + 1 = 6 < DEFAULT(10) → max 分支取 DEFAULT
        (15, 16.0),  # 15 + 1 = 16 > DEFAULT(10) → 取预算 + 1
    ],
)
@pytest.mark.fake_record_path
def test_wait_replace_widens_lock_wait_by_budget(
    tmp_path, monkeypatch, wait, expected_timeout
):
    """AC-3：`--record --wait-replace N` → retry_seconds=N，等锁上限 `max(DEFAULT, N+1)`。

    两个分支都要覆盖（评审 M1）：只跑 15 时 `max(...)` 恒取 `N+1`，
    把 `max` 删掉（`timeout = retry + 1.0`）也全绿 —— 用例等于没守住公式。
    """
    path = tmp_path / "model_registry.json"
    monkeypatch.setattr(M.reg, "registry_path", lambda base=None: path)
    captured = {}

    def fake_record(artifact, meta=None, base=None, timeout=None, retry_seconds=None):
        captured.update(timeout=timeout, retry_seconds=retry_seconds)
        return {"id": "sha256:x", "file": Path(artifact).name}

    monkeypatch.setattr(M.reg, "record", fake_record)
    monkeypatch.setattr(
        sys,
        "argv",
        ["model_registry.py", "--record", "a.joblib", "--wait-replace", str(wait)],
    )

    assert M.main() == 0
    assert captured["retry_seconds"] == float(wait)
    assert captured["timeout"] == expected_timeout
    assert M._write_kwargs(
        argparse.Namespace(**{M.WAIT_REPLACE_DEST: wait})
    ) == {"timeout": expected_timeout, "retry_seconds": float(wait)}


@pytest.mark.fake_record_path
def test_no_wait_replace_keeps_old_behaviour(tmp_path, monkeypatch):
    """AC-11：不传 --wait-replace → 调用形状与改动前**逐字一致**（只有位置参）。

    fake 刻意只接 1 个位置参：若 `_write_kwargs` 在缺省时返回
    `{"timeout": None, "retry_seconds": None}`（语义相同、形状不同），这里会直接
    `TypeError` —— 这正是评审 V1 抓到的「看起来没变、其实变了」。
    """
    path = tmp_path / "model_registry.json"
    monkeypatch.setattr(M.reg, "registry_path", lambda base=None: path)
    seen = {}

    def fake_record(artifact):
        seen["artifact"] = Path(artifact).name
        return {"id": "sha256:x", "file": Path(artifact).name}

    monkeypatch.setattr(M.reg, "record", fake_record)
    monkeypatch.setattr(sys, "argv", ["model_registry.py", "--record", "a.joblib"])

    assert M.main() == 0
    assert seen == {"artifact": "a.joblib"}
    # 直接锁住「空 dict」这个实现细节，避免上面那条只靠 TypeError 间接断言
    assert M._write_kwargs(argparse.Namespace(wait_replace=None)) == {}


def test_replace_permission_error_exits_2_without_traceback(
    tmp_path, monkeypatch, capsys
):
    """AC-9：替换预算耗尽 → exit 2 + 可执行提示（含 --wait-replace），不是裸 traceback。"""
    path = tmp_path / "model_registry.json"
    path.write_text('{"version": 1, "entries": {}, "approved": null, "history": []}', encoding="utf-8")
    monkeypatch.setattr(M.reg, "registry_path", lambda base=None: path)
    artifact = tmp_path / "a.joblib"
    artifact.write_bytes(b"AAA")

    def boom(*args, **kwargs):
        raise PermissionError(13, "拒绝访问。", str(path))

    monkeypatch.setattr(M.reg.os, "replace", boom)
    monkeypatch.setattr(
        sys, "argv", ["model_registry.py", "--record", str(artifact), "--wait-replace", "0"]
    )

    code = M.main()

    err = capsys.readouterr().err
    assert code == 2
    assert "预算内未成功" in err
    assert "--wait-replace" in err
    assert "Traceback" not in err


@pytest.mark.parametrize("op", ["approve", "rollback"])
def test_wait_replace_widens_for_approve_and_rollback(tmp_path, monkeypatch, op):
    """AC-6 + AC-8：`--approve` / `--rollback` 也必须把预算与等锁一起放宽（评审 M3）。

    之前只有 `--record` 有 CLI 用例，`approve` 分支丢掉 `**extra` 也能全绿。
    """
    path = tmp_path / "model_registry.json"
    monkeypatch.setattr(M.reg, "registry_path", lambda base=None: path)
    captured = {}

    def fake(aid=None, actor="operator", base=None, timeout=None, retry_seconds=None,
             target=None, strategy_id=None):
        captured.update(
            aid=aid, actor=actor, timeout=timeout, retry_seconds=retry_seconds,
            target=target,
        )
        return {"approved": "sha256:x", "previous": None, "entries": {}}

    monkeypatch.setattr(M.reg, op, fake)
    argv = ["model_registry.py", f"--{op}", "sha256:x", "--wait-replace", "15"]
    if op == "rollback":
        argv = ["model_registry.py", "--rollback", "--wait-replace", "15"]
    monkeypatch.setattr(sys, "argv", argv)

    assert M.main() == 0
    assert captured["retry_seconds"] == 15.0
    assert captured["timeout"] == max(M.reg.DEFAULT_LOCK_TIMEOUT, 16.0)


def test_quarantine_passes_wait_replace_to_retry(tmp_path, monkeypatch, capsys):
    """T4-6.4.7：`--quarantine --wait-replace 5` 现在**合法**，预算透传给改名重试。

    T4-6.4.5 曾拒绝这个组合，理由是「隔离只改名、不涉及替换重试」；T4-6.4.7 给改名加了
    重试后该理由不再成立，故本用例由「拒绝」翻转而来（原 `test_quarantine_rejects_wait_replace`）。
    """
    path = tmp_path / "model_registry.json"
    monkeypatch.setattr(M.reg, "registry_path", lambda base=None: path)
    seen = {}

    def fake_quarantine(base=None, now=None, retry_seconds=None):
        seen["retry_seconds"] = retry_seconds
        return path.with_name(path.name + ".corrupt-x")

    monkeypatch.setattr(M.reg, "quarantine", fake_quarantine)
    monkeypatch.setattr(
        sys, "argv", ["model_registry.py", "--quarantine", "--wait-replace", "5"]
    )

    assert M.main() == 0
    assert seen["retry_seconds"] == 5.0
    out = capsys.readouterr().out
    assert "已隔离到" in out


def test_quarantine_without_wait_replace_keeps_default_budget(
    tmp_path, monkeypatch, capsys
):
    """T4-6.4.7 附带：不传 `--wait-replace` 时调用形状不变（只用 `reg.quarantine()`）。"""
    path = tmp_path / "model_registry.json"
    monkeypatch.setattr(M.reg, "registry_path", lambda base=None: path)
    seen = {}

    def fake_quarantine(*args, **kwargs):
        seen["args"] = args
        seen["kwargs"] = kwargs
        return path.with_name(path.name + ".corrupt-x")

    monkeypatch.setattr(M.reg, "quarantine", fake_quarantine)
    monkeypatch.setattr(sys, "argv", ["model_registry.py", "--quarantine"])

    assert M.main() == 0
    assert seen == {"args": (), "kwargs": {}}


def test_prune_quarantine_reports_removed_backups(tmp_path, monkeypatch, capsys):
    """AC-6：`--prune-quarantine --keep 2` → exit 0，打印删除明细与剩余份数。"""
    path = tmp_path / "model_registry.json"
    monkeypatch.setattr(M.reg, "registry_path", lambda base=None: path)
    backups = [path.with_name(f"{path.name}.corrupt-2026010{i}-000000") for i in range(1, 5)]
    for backup in backups:
        backup.write_text("x", encoding="utf-8")
    seen = {}

    def fake_prune(base=None, *, keep=10):
        seen["keep"] = keep
        return backups[:2]

    monkeypatch.setattr(M.reg, "prune_quarantine", fake_prune)
    monkeypatch.setattr(
        sys, "argv", ["model_registry.py", "--prune-quarantine", "--keep", "2"]
    )

    assert M.main() == 0
    assert seen["keep"] == 2
    out = capsys.readouterr().out
    assert "隔离备份共 4 份，保留最新 2 份" in out
    assert "已删除 " + backups[0].name in out
    assert "剩余 2 份" in out


def test_prune_quarantine_default_keep(tmp_path, monkeypatch):
    """AC-6 附带：不传 `--keep` 时用库内默认份数。"""
    path = tmp_path / "model_registry.json"
    monkeypatch.setattr(M.reg, "registry_path", lambda base=None: path)
    seen = {}
    monkeypatch.setattr(
        M.reg, "prune_quarantine", lambda base=None, keep=0: seen.update(keep=keep) or []
    )
    monkeypatch.setattr(sys, "argv", ["model_registry.py", "--prune-quarantine"])

    assert M.main() == 0
    assert seen["keep"] == M.reg.QUARANTINE_KEEP_DEFAULT


def test_keep_outside_prune_is_usage_error(tmp_path, monkeypatch, capsys):
    """AC-6：`--keep` 离开 `--prune-quarantine` 属用法错误 → exit 2，不进业务流程。"""
    monkeypatch.setattr(M.reg, "registry_path", lambda base=None: tmp_path / "r.json")
    called = {"n": 0}
    monkeypatch.setattr(M.reg, "load", lambda base=None: called.update(n=called["n"] + 1) or {})
    monkeypatch.setattr(sys, "argv", ["model_registry.py", "--list", "--keep", "2"])

    assert M.main() == 2
    assert "只能配合 --prune-quarantine" in capsys.readouterr().err
    assert called["n"] == 0


def test_prune_rejects_keep_zero_and_bad_values(tmp_path, monkeypatch, capsys):
    """AC-6：`--keep 0` / 负数 / 非整数 → argparse 用法错误（exit 2）。"""
    monkeypatch.setattr(M.reg, "registry_path", lambda base=None: tmp_path / "r.json")
    for bad in ("0", "-1", "abc", "2.5"):
        monkeypatch.setattr(
            sys, "argv", ["model_registry.py", "--prune-quarantine", "--keep", bad]
        )
        with pytest.raises(SystemExit) as ei:
            M.main()
        assert ei.value.code == 2, bad
        assert "--keep" in capsys.readouterr().err


def test_prune_conflicts_with_other_actions(tmp_path, monkeypatch, capsys):
    """AC-6：`--prune-quarantine` 与 `--record/--quarantine/--list/--show` 互斥 → exit 2。"""
    monkeypatch.setattr(M.reg, "registry_path", lambda base=None: tmp_path / "r.json")
    artifact = tmp_path / "a.joblib"
    artifact.write_bytes(b"x")
    cases = [
        ["--list"],
        ["--show"],
        ["--quarantine"],
        ["--rollback"],
        ["--record", str(artifact)],
    ]
    for other in cases:
        monkeypatch.setattr(
            sys, "argv", ["model_registry.py", "--prune-quarantine", *other]
        )
        assert M.main() == 2, other
        err = capsys.readouterr().err
        assert "一次只能做一件事" in err and other[0] in err
    # 盘面未被触碰：工件旁边的注册表从未被创建
    assert not (tmp_path / "r.json").exists()


def test_prune_keeps_its_own_wait_replace_message(tmp_path, monkeypatch, capsys):
    """02 兼容性②：`--prune-quarantine --wait-replace` 仍走「对它无意义」的既有文案。

    评审 M2：新加的只读分支若被前移到 `chosen` 判定之前，prune+wait 的文案会被
    悄悄换成「--wait-replace 只能配合 …」，而旧用例（互斥表里没有 wait）照样全绿。
    """
    monkeypatch.setattr(M.reg, "registry_path", lambda base=None: tmp_path / "r.json")
    cases = [
        ["--prune-quarantine", "--wait-replace", "5"],
        ["--prune-quarantine", "--list", "--wait-replace", "5"],
    ]
    for argv in cases:
        monkeypatch.setattr(sys, "argv", ["model_registry.py", *argv])
        assert M.main() == 2, argv
        err = capsys.readouterr().err
        # prune+wait 两种形态都必须是**互斥/无意义**这条，不是只读动作那条
        assert "--wait-replace 对 --prune-quarantine 无意义" in err or (
            "一次只能做一件事" in err
        ), err
        assert "只能配合 --record/--approve/--rollback/--quarantine 使用" not in err, err


def test_read_permission_error_is_not_reported_as_replace(tmp_path, monkeypatch, capsys):
    """评审 S3：读路径（`--show`）的权限错误不能被说成「替换预算内未成功」。"""
    path = tmp_path / "model_registry.json"
    path.write_text('{"version": 1, "entries": {}, "approved": null, "history": []}', encoding="utf-8")
    monkeypatch.setattr(M.reg, "registry_path", lambda base=None: path)
    monkeypatch.setattr(sys, "argv", ["model_registry.py", "--show"])

    def boom_read(self, *args, **kwargs):
        raise PermissionError(13, "拒绝访问。", str(path))

    monkeypatch.setattr(Path, "read_text", boom_read)

    assert M.main() == 2
    err = capsys.readouterr().err
    assert "权限不足" in err
    assert "预算内未成功" not in err


# ------------------------------- --wait-replace 的适用面与 dest 名字（T4-6.4.10）
@pytest.mark.parametrize("action", [["--list"], ["--show"], []])
def test_wait_replace_rejected_for_read_only_actions(
    action, tmp_path, monkeypatch, capsys
):
    """AC-1 / AC-2：只读动作（含无动作）给 `--wait-replace` → exit 2，且不读注册表。

    改动前这类组合**静默退出 0**（开关被丢掉），运维会误以为「已放宽重试并放行」。
    """
    path = tmp_path / "model_registry.json"
    monkeypatch.setattr(M.reg, "registry_path", lambda base=None: path)
    called = {"n": 0}
    monkeypatch.setattr(
        M.reg, "load", lambda base=None: called.update(n=called["n"] + 1) or {}
    )
    monkeypatch.setattr(
        sys, "argv", ["model_registry.py", *action, "--wait-replace", "5"]
    )

    assert M.main() == 2
    err = capsys.readouterr().err
    assert "--wait-replace 只能配合 --record/--approve/--rollback/--quarantine 使用" in err
    # 用法错误必须在读注册表之前就返回：否则 `--show` 也会打印 JSON 全文
    assert called["n"] == 0


def test_wait_replace_dest_is_wired_to_parser():
    """AC-5：开关名由常量单点定义，且确实出现在 parser 的 dest 里。

    `_write_kwargs` 用 `getattr(args, <名字>, None)` 取值——名字与 argparse 的 dest 漂移时，
    取到的永远是 `None`，`--wait-replace 15` 会被静默当成「不放宽」。
    """
    dests = {a.dest for a in M._build_parser()._actions}
    assert M.WAIT_REPLACE_DEST in dests
    assert M._write_kwargs(
        argparse.Namespace(**{M.WAIT_REPLACE_DEST: 15})
    ) == {"timeout": max(M.reg.DEFAULT_LOCK_TIMEOUT, 16.0), "retry_seconds": 15.0}


def test_every_getattr_args_name_exists_on_parser():
    """AC-5：源码里所有 `getattr(args, "<字面量>", …)` 的名字都必须是 parser 的 dest。

    这是「dest 改名 → `getattr` 静默退化」的回归网：把 `--wait-replace` 的 dest 改掉、
    或某处写回裸字面量，本用例立刻红（生产代码运行时不会报错，只能靠测试兜住）。
    """
    tree = ast.parse(SCRIPT.read_text(encoding="utf-8"))
    literals = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if not (isinstance(func, ast.Name) and func.id == "getattr"):
            continue
        if len(node.args) < 2:
            continue
        target, name = node.args[0], node.args[1]
        if not (isinstance(target, ast.Name) and target.id == "args"):
            continue
        if isinstance(name, ast.Constant) and isinstance(name.value, str):
            literals.add(name.value)
    assert literals, "AST 扫描没找到任何 getattr(args, \"...\")，用例本身失效"
    dests = {a.dest for a in M._build_parser()._actions}
    assert literals <= dests, f"这些名字不在 parser 的 dest 里：{sorted(literals - dests)}"



def test_real_parser_always_carries_wait_replace_key():
    """AC-1：正常 CLI 路径（含不传 `--wait-replace`）一定有该键，值不是字符串。

    这条是护栏的**红线**：否则「没给开关」会被误判成「dest 漂移」。
    """
    for argv in ([], ["--record", "a.joblib"], ["--list", "--wait-replace", "5"]):
        ns = M._build_parser().parse_args(argv)
        assert hasattr(ns, M.WAIT_REPLACE_DEST), argv
        assert getattr(ns, M.WAIT_REPLACE_DEST) in (None, 5.0), argv


def test_missing_dest_key_refuses_to_run(monkeypatch, capsys):
    """AC-2：解析结果缺键 → exit 2 + 内部错误文案，且绝不读/写注册表。"""
    broken = argparse.Namespace(list=False, show=True, record=None, approve=None)

    class _BrokenParser:
        def parse_args(self, *_a, **_k):
            return broken

    monkeypatch.setattr(M, "_build_parser", lambda: _BrokenParser())

    def _boom(*_a, **_k):
        raise AssertionError("缺键时不该碰注册表")

    monkeypatch.setattr(M.reg, "load", _boom)
    monkeypatch.setattr(M.reg, "record", _boom)

    assert M.main() == 2
    err = capsys.readouterr().err
    assert "内部错误" in err
    assert M.WAIT_REPLACE_DEST in err
    assert "只能配合" not in err  # 不能落进「用法错误」那条文案
    # 修法必须可照抄：写成常量名而不是渲染后的取值（评审 M7：删掉整句曾无人杀）
    assert "修法" in err
    assert "dest=WAIT_REPLACE_DEST" in err


@pytest.mark.parametrize(
    "namespace, expect_none",
    [
        (argparse.Namespace(**{"wait_replace": None}), True),
        (argparse.Namespace(**{"wait_replace": 5}), True),
        (argparse.Namespace(**{"wait_replace_typos": 5}), False),
        (argparse.Namespace(), False),
    ],
)
def test_missing_dest_message_is_pure(namespace, expect_none):
    """AC-4：有键（None 或数值）→ None；缺键 → 含常量名与 dest 字样的文案。"""
    msg = M._missing_dest_message(namespace)
    if expect_none:
        assert msg is None
    else:
        assert msg is not None
        assert M.WAIT_REPLACE_DEST in msg
        assert "dest" in msg
        assert "修法" in msg
        assert "dest=WAIT_REPLACE_DEST" in msg


# ------------------------------------- _seconds_problem / 取值护栏（T4-6.4.21）
def _namespace(**overrides):
    """完整解析结果（`_usage_conflict` 会读全部动作位，残缺 Namespace 会 AttributeError）。"""
    base = {
        "list": False,
        "show": False,
        "record": None,
        "approve": None,
        "rollback": False,
        "target": None,
        "quarantine": False,
        "prune_quarantine": False,
        "keep": None,
        # T4-6.4.20：`--actor` 用 argparse.SUPPRESS，未给时解析结果里没有这个键；
        # 辅助函数必须照同一形状构造，否则「给了却被忽略」在用例里永远暴露不出来。
        "strategy": None,
        M.WAIT_REPLACE_DEST: None,
    }
    base.update(overrides)
    return argparse.Namespace(**base)


@pytest.mark.parametrize("value", [5, 0, 60])
def test_seconds_problem_accepts_valid_values(value):
    """AC-1：0~60 的有限数字（含端点）合法。"""
    assert M._seconds_problem(value) is None


@pytest.mark.parametrize(
    "value, expect",
    [
        ("abc", "不是数字（秒）"),
        (-1, "取值区间 0~60 秒"),
        (61, "取值区间 0~60 秒"),
        (float("nan"), "必须是有限数字（秒）"),
        (float("inf"), "必须是有限数字（秒）"),
        (True, "不是数字（秒）"),
    ],
)
def test_seconds_problem_rejects_invalid_values(value, expect):
    """AC-2：字符串/负数/超上限/nan/inf/bool → 非空问题描述，且分类正确。

    `True` 必须按「不是数字」处理：`float(True) == 1.0`，放过就会静默变成 1 秒。
    """
    problem = M._seconds_problem(value)
    assert problem is not None, value
    assert expect in problem, (value, problem)
    # 精确渲染：`{value!r}` → `{value}` 会把 `'abc'` 变成 `abc`，这条断言是唯一能杀的
    # （T4-6.4.21 评审 N2 曾以 65 passed 存活）。
    assert repr(value) in problem, (value, problem)


@pytest.mark.parametrize(
    "value",
    [
        pytest.param("abc", id="text"),
        pytest.param(-1, id="negative"),
        pytest.param(61, id="too-large"),
        pytest.param(float("nan"), id="nan"),
        pytest.param(float("inf"), id="inf"),
        pytest.param(True, id="bool"),
        pytest.param(10**309, id="huge-int"),
    ],
)
def test_main_rejects_invalid_wait_replace_value(monkeypatch, capsys, value):
    """AC-3/AC-4：运行期护栏给出非法值 → exit 2 + 「取值非法」，且绝不碰注册表。"""
    ns = _namespace(record="a.joblib", **{M.WAIT_REPLACE_DEST: value})

    class _Parser:
        def parse_args(self, *_a, **_k):
            return ns

    monkeypatch.setattr(M, "_build_parser", lambda: _Parser())

    def _boom(*_a, **_k):
        raise AssertionError("取值非法时不该碰注册表")

    monkeypatch.setattr(M.reg, "record", _boom)
    monkeypatch.setattr(M.reg, "load", _boom)

    assert M.main() == 2
    err = capsys.readouterr().err
    assert "取值非法" in err
    assert "0~60" in err
    # AC-4 的「无 traceback」要有显式证据：`10**309` 曾在此抛未捕获 `OverflowError`（评审 M1）。
    assert "Traceback" not in err


@pytest.mark.parametrize(
    "value, expect_kwargs",
    [
        (5, {"timeout": 10.0, "retry_seconds": 5}),
        (0, {"timeout": 10.0, "retry_seconds": 0}),
        (60, {"timeout": 61.0, "retry_seconds": 60}),
        (None, {}),
    ],
)
@pytest.mark.fake_record_path
def test_valid_wait_replace_reaches_record_unchanged(
    monkeypatch, capsys, value, expect_kwargs
):
    """AC-5：合法值（含端点与「未给」）行为一字不变——透传给 `record` 的 kwargs 不变。"""
    seen: list[dict] = []

    def _fake_record(path, **kwargs):
        seen.append(dict(kwargs))
        return {"id": "sha256:deadbeef", "file": Path(path).name}

    monkeypatch.setattr(M.reg, "record", _fake_record)
    monkeypatch.setattr(M.reg, "registry_path", lambda base=None: Path("a.json"))

    ns = _namespace(record="a.joblib", **{M.WAIT_REPLACE_DEST: value})

    class _Parser:
        def parse_args(self, *_a, **_k):
            return ns

    monkeypatch.setattr(M, "_build_parser", lambda: _Parser())

    assert M.main() == 0
    assert seen == [expect_kwargs]


def test_cli_and_runtime_guard_share_wording(capsys):
    """AC-6：CLI 入口（`_seconds_arg`）与运行期护栏对同一个坏值给出同一措辞。"""
    with pytest.raises(SystemExit) as ei:
        M._build_parser().parse_args(["--list", "--wait-replace", "abc"])
    assert ei.value.code == 2
    # 只有退出码不足以支撑「同措辞」—— argparse 自己也发 2（评审 M2）。
    cli_err = capsys.readouterr().err
    assert "不是数字（秒）：'abc'" in cli_err

    guarded = M._wait_replace_value_message(
        argparse.Namespace(**{M.WAIT_REPLACE_DEST: "abc"})
    )
    assert guarded is not None
    assert "不是数字（秒）：'abc'" in guarded

    with pytest.raises(SystemExit) as ei_range:
        M._build_parser().parse_args(["--list", "--wait-replace", "61"])
    assert ei_range.value.code == 2
    assert "取值区间 0~60 秒，收到 61.0" in capsys.readouterr().err

def test_huge_int_is_rejected_without_repr_blowup():
    """AC-2 补充：`10**5000` 不能因 `repr` 超长而抛 `ValueError`（评审 M1）。

    Python 3.11 起 int→str 有 4300 位上限，文案若插值 `value!r` 会自己炸；
    因此超大整数分支的文案不含数值。
    """
    for value in (10**5000, -(10**5000)):
        problem = M._seconds_problem(value)
        assert problem is not None
        assert "超出浮点范围" in problem


def test_seconds_arg_delegates_to_seconds_problem(monkeypatch):
    """AC-6 补充：`_seconds_arg` 必须**复用** `_seconds_problem`，不许另写一套判定。

    直接钉住委托关系（评审 N10：`_seconds_arg` 独立实现、同决策不同文案 → 65 passed 存活）。
    """
    monkeypatch.setattr(M, "_seconds_problem", lambda value: "sentinel")

    with pytest.raises(argparse.ArgumentTypeError, match="sentinel"):
        M._seconds_arg("5")


def test_value_guard_runs_before_usage_conflict(monkeypatch, capsys):
    """AC-3 补充：非法取值与用法冲突同时存在时，报「取值非法」而不是用法冲突（评审 N1）。

    顺序错了也不会崩，只会给出误导性的修法（让人去删 `--list` 而不是改取值）。
    """
    ns = _namespace(list=True, **{M.WAIT_REPLACE_DEST: "abc"})

    class _Parser:
        def parse_args(self, *_a, **_k):
            return ns

    monkeypatch.setattr(M, "_build_parser", lambda: _Parser())

    assert M.main() == 2
    err = capsys.readouterr().err
    assert "取值非法" in err
    assert "只能配合" not in err


def test_value_guard_tolerates_missing_key():
    """AC-3 补充：缺键不该让取值护栏抛 `AttributeError`（评审 N4：`getattr`→`args.x` 存活）。

    缺键归缺键护栏管（T4-6.4.19）；取值护栏必须对残缺 Namespace 保持沉默。
    """
    assert M._wait_replace_value_message(argparse.Namespace()) is None


# ---------------------------------------------------- main(argv=...) 端到端（T4-6.4.22）
def test_main_uses_injected_argv_and_ignores_sys_argv(monkeypatch, capsys):
    """AC-1：注入的 argv 生效，且完全不读进程级 sys.argv。

    sys.argv 被设成「缺参数」的 --record（真读它会 SystemExit 2）——能返回 0 即证明
    argv 走到了 parse_args，本用例同时也是「测试不再依赖 monkeypatch sys.argv」的证据。
    """
    monkeypatch.setattr(sys, "argv", ["prog", "--record"])
    seen: dict = {}

    def _fake_command(args):
        seen.update(vars(args))
        return 0

    monkeypatch.setattr(M, "_command", _fake_command)

    assert M.main(["--list"]) == 0
    assert seen["list"] is True
    assert seen["record"] is None


def test_main_rejects_bad_wait_replace_end_to_end(monkeypatch, capsys):
    """AC-2：真实 parser → _seconds_arg → exit 2，且一行都没写出去。"""
    calls: list = []

    def _fake_record(*args, **kwargs):
        calls.append((args, kwargs))
        return {"id": "sha256:deadbeef", "file": "a.joblib"}

    monkeypatch.setattr(M.reg, "record", _fake_record)
    monkeypatch.setattr(M.reg, "registry_path", lambda base=None: Path("a.json"))

    with pytest.raises(SystemExit) as ei:
        M.main(["--record", "a.joblib", "--wait-replace", "abc"])
    assert ei.value.code == 2
    assert "不是数字（秒）" in capsys.readouterr().err
    assert calls == []


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["--list"],
        ["--show"],
        ["--record", "a.joblib"],
        ["--record", "a.joblib", "--wait-replace", "15"],
        ["--quarantine"],
        ["--prune-quarantine", "--keep", "2"],
    ],
)
@pytest.mark.fake_record_path
def test_argv_matrix_never_hits_missing_key_guard(monkeypatch, capsys, argv):
    """AC-3：真实 argv 矩阵逐条走完整入口，缺键护栏**从不**触发。

    缺键只能来自源码漂移（dest= 与常量不同名），argv 永远带键；
    这条矩阵把「护栏在真实 parser 下恒不放行」变成可执行结论（取代 T4-6.4.19 的 R4 未覆盖）。
    """
    monkeypatch.setattr(M, "_command", lambda args: 0)

    assert M.main(argv) == 0
    assert "内部错误：解析结果缺少" not in capsys.readouterr().err


def test_main_none_argument_reads_sys_argv(monkeypatch, capsys):
    """AC-4：main() 与 main(None) 等价——都走 sys.argv，解析结果逐键相同。"""
    seen: list[dict] = []

    def _fake_command(args):
        seen.append(vars(args))
        return 0

    monkeypatch.setattr(M, "_command", _fake_command)
    monkeypatch.setattr(sys, "argv", ["prog", "--list"])

    assert M.main() == 0
    assert M.main(None) == 0
    assert len(seen) == 2
    assert seen[0] == seen[1]
    assert seen[0]["list"] is True


def test_main_does_not_rewrite_sys_argv(monkeypatch):
    """评审 N4：注入调用不得改写进程级 sys.argv（此前无用例锁住）。"""
    monkeypatch.setattr(M, "_command", lambda args: 0)
    monkeypatch.setattr(sys, "argv", ["prog", "--show"])

    assert M.main(["--list"]) == 0
    assert sys.argv == ["prog", "--show"]


def test_bare_str_argv_is_rejected(monkeypatch):
    """评审 N5 / S4：裸 str 会被按字符拆开，显式拒绝而不是静默 exit 2。"""
    monkeypatch.setattr(M, "_command", lambda args: 0)

    with pytest.raises(TypeError) as ei:
        M.main("--list")
    assert "不接受裸 str" in str(ei.value)


# ------------------------------------- 修饰参数适用面（T4-6.4.20）

def _flag_of(note: str) -> str:
    """从期望文案里取出参数名，用来断言「点名的就是该参数」。"""
    for flag in ("--target", "--actor", "--strategy"):
        if flag in note:
            return flag
    raise AssertionError(f"期望文案里没有参数名：{note}")
@pytest.mark.parametrize(
    "kwargs",
    [
        {"rollback": True, "target": "sha256:deadbeef"},
        {"approve": "sha256:deadbeef", "actor": "bob"},
        {"rollback": True, "actor": "bob", "strategy": "etf_bottom"},
        {"list": True, "strategy": "etf_bottom"},
        {"strategy": "etf_bottom"},
        {"approve": "sha256:deadbeef", "strategy": "etf_bottom"},
        {"record": "a.joblib"},
    ],
)
def test_modifier_conflict_allows_meaningful_combinations(kwargs):
    """AC-4：修饰参数与动作匹配时不拦。"""
    assert M._modifier_conflict(_namespace(**kwargs)) is None


@pytest.mark.parametrize(
    "kwargs, expect",
    [
        ({"record": "a.joblib", "strategy": "etf_bottom"}, "--strategy 只配合"),
        ({"show": True, "strategy": "etf_bottom"}, "--strategy 只配合"),
        ({"quarantine": True, "strategy": "etf_bottom"}, "--strategy 只配合"),
        ({"prune_quarantine": True, "strategy": "etf_bottom"}, "--strategy 只配合"),
        ({"list": True, "target": "sha256:deadbeef"}, "--target 只能配合 --rollback"),
        ({"record": "a.joblib", "target": "sha256:deadbeef"}, "--target 只能配合"),
        ({"list": True, "actor": "bob"}, "--actor 只对会写 history"),
        ({"show": True, "actor": "bob"}, "--actor 只对会写 history"),
        ({"record": "a.joblib", "actor": "bob"}, "--actor 只对会写 history"),
        ({"target": "sha256:deadbeef"}, "--target 只能配合 --rollback"),
        ({"actor": "bob"}, "--actor 只对会写 history"),
    ],
)
def test_modifier_conflict_rejects_misplaced_flags(kwargs, expect):
    """AC-1/AC-2/AC-3：给了但当前动作用不上 → 文案点名该参数（且只点该参数）。"""
    message = M._modifier_conflict(_namespace(**kwargs))
    assert message is not None
    assert expect in message
    assert "按完整命令核对一次再重跑" in message
    assert _flag_of(expect) in message


@pytest.mark.parametrize(
    "argv",
    [
        ["--record", "a.joblib", "--strategy", "etf_bottom"],
        ["--list", "--target", "sha256:deadbeef"],
        ["--show", "--actor", "bob"],
        ["--record", "a.joblib", "--target", "sha256:deadbeef"],
        ["--target", "sha256:deadbeef"],
        ["--actor", "bob"],
    ],
)
def test_main_rejects_misplaced_modifiers(monkeypatch, capsys, argv):
    """AC-1/AC-2/AC-3：`main()` 在 `_command` 之前拦下，命令零副作用。"""

    def _boom(args):
        raise AssertionError("用法错误不该走到 _command")

    monkeypatch.setattr(M, "_command", _boom)

    assert M.main(argv) == 2
    err = capsys.readouterr().err
    assert "按完整命令核对一次再重跑" in err
    for flag in ("--target", "--actor", "--strategy"):
        if flag in argv:
            assert f"收到 {flag}" in err


def test_parser_omits_actor_unless_given():
    """AC-6：`--actor` 用 SUPPRESS —— 没给就没有键，给了才有（可区分）。"""
    plain = vars(M._build_parser().parse_args(["--list"]))
    assert "actor" not in plain

    explicit = vars(M._build_parser().parse_args(["--list", "--actor", "bob"]))
    assert explicit["actor"] == "bob"


@pytest.mark.parametrize(
    "overrides, expect",
    [
        ({}, "operator"),
        ({"actor": "bob"}, "bob"),
    ],
)
def test_command_passes_effective_actor(monkeypatch, capsys, overrides, expect):
    """AC-5：生效值不变 —— 没给仍是 operator，给了用给的值。"""
    seen: dict = {}

    def _fake_approve(aid=None, actor="operator", strategy_id=None, **kwargs):
        seen["actor"] = actor
        seen["aid"] = aid
        return {"approved": aid, "previous": None, "strategy_id": strategy_id}

    monkeypatch.setattr(M.reg, "approve", _fake_approve)

    assert M._command(_namespace(approve="sha256:deadbeef", **overrides)) == 0
    assert seen["actor"] == expect
    assert seen["aid"] == "sha256:deadbeef"
