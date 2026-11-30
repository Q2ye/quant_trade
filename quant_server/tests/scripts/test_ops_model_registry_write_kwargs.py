# -*- coding: utf-8 -*-
"""`_write_kwargs` 私有入口自校验（T4-6.4.24）。

背景：`main()` 的两道护栏只在 CLI 路径上生效；直接构造 `Namespace` 调
`_write_kwargs` 时，非法取值过去会 traceback（`"abc"`）或静默算出错预算
（`-1` / `61` / `nan` / `inf` / `True`）。本文件锁住三件事：

1. 「未给 / 缺键」仍返回空 dict（T4-6.4.5 的调用形状契约）；
2. 合法取值的算式逐字不变；
3. 非法取值抛 `ValueError`，且文案与 CLI 护栏**逐字相同**（同一个函数），
   并且拒绝发生在算式之前（`_command` 不会先写盘）。
"""

import argparse
import ast
import inspect

import pytest

from pathlib import Path

from scripts.ops import model_registry as reg


def _ns(**overrides):
    return argparse.Namespace(**overrides)


@pytest.mark.parametrize("args", [argparse.Namespace(), _ns(**{reg.WAIT_REPLACE_DEST: None})])
def test_absent_or_none_returns_empty_dict(args):
    """AC-2：缺键与显式 None 都返回空 dict（调用形状与改动前逐字一致）。"""
    assert reg._write_kwargs(args) == {}


@pytest.mark.parametrize("value, expected_retry", [(0, 0), (5, 5), (60, 60)])
def test_valid_values_keep_formula(value, expected_retry):
    """AC-3：`timeout = max(DEFAULT_LOCK_TIMEOUT, value + 1.0)`，`retry_seconds` 原样。"""
    got = reg._write_kwargs(_ns(**{reg.WAIT_REPLACE_DEST: value}))

    assert got == {
        "timeout": max(reg.reg.DEFAULT_LOCK_TIMEOUT, value + 1.0),
        "retry_seconds": expected_retry,
    }


def test_text_value_raises_value_error_with_cli_wording():
    """AC-4：`"abc"` 从「未捕获 TypeError」变成可读 `ValueError`，文案含 CLI 护栏同一句。

    T4-6.4.41 起消息前面多一层「内部契约违例」名牌（`reg.WRITE_KWARGS_CONTRACT_PREFIX`），
    护栏整句仍是 `_wait_replace_value_message` 的返回值 —— 判定与措辞仍单源。
    """
    args = _ns(**{reg.WAIT_REPLACE_DEST: "abc"})
    expected = reg._wait_replace_value_message(args)
    assert expected is not None  # 前提：同一参数下护栏确实认为非法

    with pytest.raises(ValueError) as ei:
        reg._write_kwargs(args)

    message = str(ei.value)
    assert message == reg.WRITE_KWARGS_CONTRACT_PREFIX + expected
    assert message.startswith("内部契约违例")
    assert expected in message
    assert not isinstance(ei.value, TypeError)


@pytest.mark.parametrize(
    "value",
    ["abc", -1, 61, 10**309],
)
def test_error_is_marked_as_contract_violation(value):
    """AC-2/AC-3（T4-6.4.41）：四类非法取值都带「内部契约违例」名牌，且护栏整句逐字在内。

    断言口径：消息 = 常量 + `_wait_replace_value_message` 的返回值（逐字拼接），
    因此前缀不含开关名、整句只出现一次；不复制任何判定条件。
    """
    args = _ns(**{reg.WAIT_REPLACE_DEST: value})
    expected = reg._wait_replace_value_message(args)
    assert expected is not None

    with pytest.raises(ValueError) as ei:
        reg._write_kwargs(args)

    message = str(ei.value)
    assert message == reg.WRITE_KWARGS_CONTRACT_PREFIX + expected
    assert message.count("--wait-replace") == expected.count("--wait-replace")


@pytest.mark.parametrize(
    "value, fragment",
    [
        (-1, "0~60"),
        (61, "0~60"),
        (float("nan"), "必须是有限数字"),
        (float("inf"), "必须是有限数字"),
        (True, "不是数字"),
        (10**309, "超出浮点范围"),
    ],
)
def test_invalid_values_raise_value_error(value, fragment):
    """AC-5：六个非法值逐个拒绝，文案含对应片段（不再静默算出错预算）。"""
    with pytest.raises(ValueError) as ei:
        reg._write_kwargs(_ns(**{reg.WAIT_REPLACE_DEST: value}))

    assert fragment in str(ei.value)


def test_command_rejects_before_touching_registry(monkeypatch):
    """AC-6：`_command` 走到 `_write_kwargs` 就抛错，`reg.record` 零调用。"""
    calls = []
    monkeypatch.setattr(reg.reg, "registry_path", lambda: "unused.json")
    monkeypatch.setattr(reg.reg, "record", lambda *a, **kw: calls.append((a, kw)))

    args = _ns(record="a.joblib", **{reg.WAIT_REPLACE_DEST: "abc"})
    with pytest.raises(ValueError):
        reg._command(args)

    assert calls == []


def _write_kwargs_body():
    """返回 `_write_kwargs` 的 AST 函数体（用于结构断言，不受注释/docstring 影响）。"""
    module = ast.parse(Path(reg.__file__).read_text(encoding="utf-8"))
    for node in ast.walk(module):
        if isinstance(node, ast.FunctionDef) and node.name == "_write_kwargs":
            return node
    raise AssertionError("源码里找不到 _write_kwargs 的定义")


def _docstring_of(func):
    body = func.body
    if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
        if isinstance(body[0].value.value, str):
            return body[0].value.value
    return None


def test_source_reuses_the_single_wording_function():
    """AC-7：拒绝再写一套判定/文案——必须以 `_wait_replace_value_message` 的结果抛出。

    只看函数体、只看可执行节点：注释里写函数名或手抄同一句文案都不算复用。
    """
    func = _write_kwargs_body()

    assigned = {}
    for node in ast.walk(func):
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
            callee = node.value.func
            if isinstance(callee, ast.Name) and callee.id == "_wait_replace_value_message":
                for target in node.targets:
                    if isinstance(target, ast.Name):
                        assigned[target.id] = node.lineno

    assert assigned, "函数体里没有调用 _wait_replace_value_message 并保存结果"

    raises = [n for n in ast.walk(func) if isinstance(n, ast.Raise)]
    assert len(raises) == 1, f"期望恰 1 处 raise，实际 {len(raises)}"

    exc = raises[0].exc
    assert isinstance(exc, ast.Call), "raise 的不是一个调用"
    assert isinstance(exc.func, ast.Name) and exc.func.id == "ValueError"
    assert len(exc.args) == 1
    # T4-6.4.41 起实参形态是 `WRITE_KWARGS_CONTRACT_PREFIX + problem`：
    # 左侧必须引用护栏函数的返回值，右侧必须是那个名牌常量（不允许手抄任何文案）。
    arg = exc.args[0]
    assert isinstance(arg, ast.BinOp) and isinstance(arg.op, ast.Add), (
        "ValueError 的实参不是「契约前缀 + 护栏整句」的拼接"
    )
    assert isinstance(arg.left, ast.Name) and isinstance(arg.right, ast.Name), (
        "拼接的两侧都必须是对名字的引用（不允许内联字面量）"
    )
    operands = (arg.left.id, arg.right.id)
    assert "WRITE_KWARGS_CONTRACT_PREFIX" in operands, (
        "拼接里没有出现 WRITE_KWARGS_CONTRACT_PREFIX 常量"
    )
    assert any(name in assigned for name in operands), (
        "拼接里没有护栏函数 (_wait_replace_value_message) 的返回值"
    )

    prefix = reg.WRITE_KWARGS_CONTRACT_PREFIX
    assert prefix.startswith("内部契约违例")
    # 前缀的「实质内容」也要锁：删掉「（…未过 main() 护栏）」这段上下文即红。
    # 不硬编码函数名 `_write_kwargs`（避免 R4 的改名脆性），只要求点出 main() 这道护栏。
    assert "main()" in prefix, (
        f"契约前缀丢了「未过 main() 护栏」这一上下文，等于只剩一个不解释的名牌：{prefix!r}"
    )
    assert len(prefix) >= 30, f"契约前缀被截短：{prefix!r}"
    for banned in ("不是数字", "取值区间", "--wait-replace"):
        assert banned not in prefix, (
            f"契约前缀里出现了护栏措辞 {banned!r}，会让「单源」失效：{prefix!r}"
        )

    # 判定不得复制：函数体里只允许 `is None` / `is not None` 这两种比较，
    # 且不得出现 isinstance / isnan / isfinite / float / int 这类「再判定一遍」的调用。
    compare_ops = {
        type(node.ops[0]) for node in ast.walk(func) if isinstance(node, ast.Compare)
    }
    assert compare_ops <= {ast.Is, ast.IsNot}, (
        f"函数体里出现了数值/区间比较，说明判定被复制了第二份：{compare_ops}"
    )
    called = {
        node.func.id
        for node in ast.walk(func)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    }
    banned_calls = called & {"isinstance", "isnan", "isfinite", "float", "int", "abs"}
    assert banned_calls == set(), (
        f"函数体里出现了「再判定一遍」的调用 {sorted(banned_calls)}，判定应只有 _seconds_problem 一处"
    )

    docstring = _docstring_of(func) or ""
    inline = [
        n.value
        for n in ast.walk(func)
        if isinstance(n, ast.Constant)
        and isinstance(n.value, str)
        and n.value != docstring
        and ("不是数字" in n.value or "取值区间" in n.value)
    ]
    assert inline == [], f"函数体里出现了第二套内联文案：{inline}"
