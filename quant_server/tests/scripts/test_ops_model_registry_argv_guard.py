# -*- coding: utf-8 -*-
"""运维 CLI 的 argv 元素类型护栏（T4-6.4.25）。

被测对象是脚本 `quant_server/scripts/ops/model_registry.py`（不在包里），用 importlib 按路径加载。
背景：`main(argv)` 接受注入序列（T4-6.4.22），但 argparse 只吃 `List[str]`——
传 `None`/`int`/`Path`/`bytes` 时抛 `TypeError: 'int' object is not subscriptable`（traceback，
退出码 1），而 `--record None` 更会被当成「没给值」静默退出 0。本文件锁住「先校验、再解析」。
"""

import importlib.util
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "ops" / "model_registry.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("ops_cli_under_test_argv", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


M = _load_module()


class _Boom(Exception):
    """任何注册表入口被调用都炸 —— 用法错误必须在动手前被拦下。"""


@pytest.fixture
def no_registry_calls(monkeypatch):
    calls = []

    def _boom(*args, **kwargs):
        calls.append((args, kwargs))
        raise AssertionError("护栏应该在任何注册表读写之前返回")

    for name in ("record", "approve", "rollback", "load", "resolve", "quarantine"):
        monkeypatch.setattr(M.reg, name, _boom, raising=False)
    monkeypatch.setattr(M, "_command", _boom)
    return calls


@pytest.mark.parametrize(
    "argv",
    [
        ["--record", None],
        ["--record", 42],
        ["--record", Path("a.joblib")],
        ["--record", b"a.joblib"],
        [None],
    ],
)
def test_non_str_element_is_a_usage_error(argv, capsys, no_registry_calls):
    """AC-1/AC-2：非 str 元素 → 退出码 2 + stderr 说明，且零注册表调用、无 traceback。"""
    rc = M.main(argv)

    err = capsys.readouterr().err
    assert rc == 2
    assert "不是字符串" in err
    assert "argv 第" in err
    assert "Traceback" not in err
    assert no_registry_calls == []


def test_message_names_index_and_type_and_value(capsys):
    """AC-3：说明里带「第几项」「类型」「原值」，便于定位是谁传错的。"""
    rc = M.main(["--list", 7])

    err = capsys.readouterr().err
    assert rc == 2
    assert "第 2 项" in err
    assert "int" in err
    assert "7" in err


def test_string_sequence_still_works(capsys, monkeypatch):
    """AC-4：全是字符串时行为不变（`--list` 照常执行）。"""
    seen = []
    monkeypatch.setattr(M, "_command", lambda args: seen.append(args.list) or 0)

    rc = M.main(["--list"])

    assert rc == 0
    assert seen == [True]


def test_message_is_pure_and_none_safe():
    """AC-5：纯函数口径 —— `None`/全字符串 → `None`；首个元素非法 → 第 1 项。"""
    assert M._argv_element_message(None) is None
    assert M._argv_element_message([]) is None
    assert M._argv_element_message(["--list"]) is None
    assert M._argv_element_message(["a", "b"]) is None

    first = M._argv_element_message([None, "--list"])
    assert first is not None and "第 1 项" in first
    third = M._argv_element_message(["--list", "--show", 5])
    assert third is not None and "第 3 项" in third


def test_empty_strings_are_allowed():
    """AC-5 补充：空字符串是合法 `str`，不属本护栏（由 argparse 自己判缺值）。"""
    assert M._argv_element_message(["--record", ""]) is None


def test_str_subclass_is_accepted():
    """AC-6：`str` 子类（如 `StrEnum`）按 `isinstance` 放行。

    评审变异「`isinstance` 改 `type(item) is str`」当初 118 passed 全绿存活——
    没有这条用例时，误拒子类不会被发现。
    """

    class _Flag(str):
        pass

    assert M._argv_element_message([_Flag("--list")]) is None
    assert M.main([_Flag("--list")]) == 0


def test_generator_argv_is_materialised_once(capsys, monkeypatch):
    """AC-7：一次性迭代器只被消耗一次，参数不会在拆成 list 之前丢掉。

    评审 M1 实测的回归：护栏先 `enumerate(argv)` 把生成器走空，随后 `list(argv)`
    得到 `[]`，于是 `main(iter(["--list"]))` **返回 0 但什么都没做**。
    """
    seen = []
    monkeypatch.setattr(M, "_command", lambda args: seen.append(args.list) or 0)

    rc = M.main(iter(["--list"]))

    assert rc == 0
    assert seen == [True]
    assert capsys.readouterr().err == ""
