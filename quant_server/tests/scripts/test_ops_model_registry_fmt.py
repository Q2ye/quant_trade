# -*- coding: utf-8 -*-
"""运维 CLI `--list` 的格式化：历史条目缺 `best_iteration` 时显示 `-`（T4-5.1.4.1）。

被测对象是脚本 `quant_server/scripts/ops/model_registry.py`（不在包里），
故用 importlib 按文件路径加载；只测纯函数，不碰真实注册表文件。
"""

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
