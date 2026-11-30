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
    """AC-4：`"abc"` 从「未捕获 TypeError」变成可读 `ValueError`，文案与 CLI 护栏同一句。"""
    args = _ns(**{reg.WAIT_REPLACE_DEST: "abc"})
    expected = reg._wait_replace_value_message(args)
    assert expected is not None  # 前提：同一参数下护栏确实认为非法

    with pytest.raises(ValueError) as ei:
        reg._write_kwargs(args)

    assert str(ei.value) == expected
    assert not isinstance(ei.value, TypeError)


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
    assert len(exc.args) == 1 and isinstance(exc.args[0], ast.Name)
    assert exc.args[0].id in assigned, "ValueError 的实参不是护栏函数的返回值"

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
