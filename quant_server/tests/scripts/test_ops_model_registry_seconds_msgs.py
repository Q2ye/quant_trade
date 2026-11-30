# -*- coding: utf-8 -*-
"""`--wait-replace` 取值文案：单一来源 + 整句断言（T4-6.4.23）。

改前同一句中文在两处各有一份字面量（运行期护栏与 CLI 入参），用例只断言子串，
任一处加前缀/换标点都不会红。此文件用三层断言锁死：

1. 四个模块常量逐字；
2. 两处入口的**整句**（不是子串）；
3. AST 扫描源码：四个前缀字面量各出现 1 次，且都在模块级常量赋值里。
"""

import argparse
import ast
from pathlib import Path

import pytest

from scripts.ops import model_registry as reg

SRC = Path(reg.__file__)


def _namespace(**overrides):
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
        "actor": None,
        "strategy": None,
    }
    base[reg.WAIT_REPLACE_DEST] = None
    base.update(overrides)
    return argparse.Namespace(**base)


@pytest.mark.parametrize(
    "name, expected",
    [
        ("SECONDS_NOT_NUMBER", "不是数字（秒）"),
        ("SECONDS_NOT_FINITE", "必须是有限数字（秒）"),
        ("SECONDS_OUT_OF_RANGE", "--wait-replace 取值区间 0~60 秒"),
        ("SECONDS_OVERFLOW", "取值区间 0~60 秒，收到超出浮点范围的整数"),
    ],
)
def test_message_constants_are_exact(name, expected):
    """AC-2：四个常量逐字（改文案必须同时改这里，属于可见变更）。"""
    assert getattr(reg, name) == expected


@pytest.mark.parametrize(
    "value, expected",
    [
        (True, f"{reg.SECONDS_NOT_NUMBER}：True"),
        ("abc", f"{reg.SECONDS_NOT_NUMBER}：'abc'"),
        (-1, f"{reg.SECONDS_OUT_OF_RANGE}，收到 -1"),
        (61.0, f"{reg.SECONDS_OUT_OF_RANGE}，收到 61.0"),
        (float("nan"), f"{reg.SECONDS_NOT_FINITE}：nan"),
        (float("inf"), f"{reg.SECONDS_NOT_FINITE}：inf"),
        (10**309, reg.SECONDS_OVERFLOW),
    ],
)
def test_runtime_guard_full_sentence(value, expected):
    """AC-3/4/5：运行期护栏返回**整句**（逐字相等，不是子串）。"""
    assert reg._seconds_problem(value) == expected


@pytest.mark.parametrize(
    "text, expected",
    [
        ("abc", f"{reg.SECONDS_NOT_NUMBER}：'abc'"),
        ("-1", f"{reg.SECONDS_OUT_OF_RANGE}，收到 -1.0"),
        ("61", f"{reg.SECONDS_OUT_OF_RANGE}，收到 61.0"),
        ("nan", f"{reg.SECONDS_NOT_FINITE}：nan"),
    ],
)
def test_cli_arg_full_sentence(text, expected):
    """AC-6：CLI 入参校验抛出的整句（argv 层文案与运行期护栏同源）。"""
    with pytest.raises(argparse.ArgumentTypeError) as ei:
        reg._seconds_arg(text)

    assert str(ei.value) == expected


def test_both_entries_build_from_same_constant():
    """AC-6 的另一半：两处的「不是数字」前缀必须来自同一个常量对象的值。"""
    cli_prefix = str(
        pytest.raises(argparse.ArgumentTypeError, reg._seconds_arg, "abc").value
    ).split("：", 1)[0]
    runtime_prefix = reg._seconds_problem(True).split("：", 1)[0]

    assert cli_prefix == runtime_prefix == reg.SECONDS_NOT_NUMBER


def test_value_message_wraps_the_shared_problem():
    """包装句只做包装，`problem` 部分来自同一常量。"""
    msg = reg._wait_replace_value_message(
        _namespace(**{reg.WAIT_REPLACE_DEST: "abc"})
    )

    assert msg == (
        f"--wait-replace 取值非法（{reg.SECONDS_NOT_NUMBER}：'abc'）。"
        "拒绝执行：按 0~60 秒给，或去掉该开关。"
    )


def test_prefix_literals_appear_exactly_once_in_source():
    """AC-7：AST 守卫 —— 四个前缀字面量在源码里各出现 1 次且是模块级常量赋值。

    这条用例防的是「把文案重新内联回某个函数」：内联会让计数变 2。
    """
    expected = {
        "SECONDS_NOT_NUMBER": "不是数字（秒）",
        "SECONDS_NOT_FINITE": "必须是有限数字（秒）",
        "SECONDS_OUT_OF_RANGE": "--wait-replace 取值区间 0~60 秒",
        "SECONDS_OVERFLOW": "取值区间 0~60 秒，收到超出浮点范围的整数",
    }
    tree = ast.parse(SRC.read_text(encoding="utf-8-sig"))

    literal_owners = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target = node.targets[0]
            if isinstance(target, ast.Name) and isinstance(node.value, ast.Constant):
                if isinstance(node.value.value, str):
                    literal_owners.setdefault(node.value.value, []).append(target.id)

    literals = [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    ]
    counts = {}
    for text in literals:
        counts[text] = counts.get(text, 0) + 1

    for name, text in expected.items():
        assert counts.get(text, 0) == 1, f"{name} 的字面量出现 {counts.get(text, 0)} 次"
        assert literal_owners.get(text) == [name], (
            f"{text!r} 不是由模块级常量 {name} 定义的（owners="
            f"{literal_owners.get(text)}）"
        )
        # 重新内联的形态通常是 `f"{前缀}：{x}"` —— 前缀成了另一个字符串常量的**子串**，
        # 精确计数看不见它，所以这里额外禁止「别处再出现同一前缀」。
        inlined = [v for v in literals if v != text and text in v]
        assert inlined == [], f"{name} 的文案被内联到了别处：{inlined}"
