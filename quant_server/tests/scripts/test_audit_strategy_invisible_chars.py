# -*- coding: utf-8 -*-
"""质量门 H 项：不可见 Unicode 扫描（T4-6.4.33）。

被测对象是脚本 `quant_server/scripts/quality/audit_strategy.py`（不在包里），
故用 importlib 按文件路径加载；测试全部在 `tmp_path` 里造文件，不碰真实仓库。

背景：G 项（T4-6.4.27）只堵了 C0 段与 DEL。零宽与双向控制字符在编辑器里不可见——
`U+202E` 能把显示顺序反转（看见的代码不是真代码），`U+200B` 混进标识符会让搜索/替换失效。
`U+FEFF`（BOM）只在文件首字节合法，中途出现必须报。
"""

import importlib.util
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "quality" / "audit_strategy.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("audit_strategy_under_test_h", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


M = _load_module()

RLO = "\u202e"      # 双向覆盖：显示顺序反转
ZWSP = "\u200b"     # 零宽空格
BOM = "\ufeff"      # 只在首字节合法

#: 期望码位 —— **独立于被测常量写成字面口径**。若直接 parametrize over
#: `M.INVISIBLE_CHARS`，「把某码位从集合里删掉」的变异会同时缩小覆盖范围。
EXPECTED_INVISIBLE_CODES = sorted(
    [0x200B, 0x200C, 0x200D, 0x2060]
    + list(range(0x202A, 0x202F))
    + list(range(0x2066, 0x206A))
)

TAIL = "零宽/双向控制会隐藏真实代码"


def _write(path: Path, text: str) -> Path:
    path.write_text(text, encoding="utf-8", newline="")
    return path


def _h_issues(path: Path) -> list:
    return [i for i in M._audit_file(path, path.parent) if i.code == "H"]


def test_bidi_override_is_reported_once_with_position(tmp_path):
    """AC-1：1 处 `U+202E` → 恰 1 条 🔴 H，含行列、码位、总数与固定尾句。"""
    target = _write(tmp_path / "mod.py", 'X = 1\nMSG = "ok' + RLO + '"\n')

    issues = _h_issues(target)

    assert len(issues) == 1
    issue = issues[0]
    assert issue.level == "🔴" and issue.code == "H"
    assert issue.line == 2
    assert "不可见字符 1 处" in issue.message
    assert "第2行第10列 U+202E" in issue.message
    assert TAIL in issue.message


@pytest.mark.parametrize("code", EXPECTED_INVISIBLE_CODES)
def test_every_invisible_code_is_reported(tmp_path, code):
    """AC-2：13 个码位逐个落盘 → 每个都恰好 1 条 H，消息带 `U+XXXX`。"""
    target = _write(tmp_path / "one.py", 'X = "a' + chr(code) + 'b"\n')

    issues = _h_issues(target)

    assert len(issues) == 1
    assert issues[0].line == 1
    assert f"U+{code:04X}" in issues[0].message


def test_invisible_set_matches_spec(tmp_path):
    """AC-7：集合口径 = 13 个码位，且不含 BOM/全角空格/不换行空格。"""
    assert sorted(M.INVISIBLE_CHARS) == EXPECTED_INVISIBLE_CODES
    assert len(M.INVISIBLE_CHARS) == 13
    for code in (0xFEFF, 0x3000, 0x00A0):
        assert code not in M.INVISIBLE_CHARS


def test_leading_bom_is_exempt(tmp_path):
    """AC-3：首字节 BOM 属合法编码标记，不报。"""
    target = _write(tmp_path / "bom.py", BOM + "import os\nX = 1\n")

    assert _h_issues(target) == []


def test_bom_in_the_middle_is_reported(tmp_path):
    """AC-3：中途出现的 `U+FEFF` 必须报（标签带 BOM，便于区分首字节那一份）。"""
    target = _write(tmp_path / "mid.py", "import os\nX = 1\nY = '" + BOM + "'\n")

    issues = _h_issues(target)

    assert len(issues) == 1
    assert issues[0].line == 3
    assert "U+FEFF/BOM" in issues[0].message


def test_bom_at_line_head_is_reported_unless_first_byte(tmp_path):
    """AC-3：第二行行首的 BOM（列 1）不享受豁免 —— 豁免只认 `text[0]`。"""
    target = _write(tmp_path / "line2.py", "import os\n" + BOM + "X = 1\n")

    issues = _h_issues(target)

    assert len(issues) == 1
    assert issues[0].line == 2
    assert "第2行第1列 U+FEFF/BOM" in issues[0].message


def test_bom_after_first_column_on_line_one_is_reported(tmp_path):
    """AC-3：首行的 BOM 若不在第 1 列（如字符串里）也必须报 —— 豁免只认 `text[0]`。"""
    target = _write(tmp_path / "col.py", "X = '" + BOM + "'\n")

    issues = _h_issues(target)

    assert len(issues) == 1
    assert "第1行第6列 U+FEFF/BOM" in issues[0].message


def test_split_on_newline_not_splitlines(tmp_path):
    """切行契约：`split("\\n")` 而不是 `splitlines()` —— `U+2028` 不算行界。

    评审 M1：设计写明 `text.split("\\n")`，但没有用例钉住它，把实现换成
    `splitlines()` 时全部用例照样绿。`U+2028` 是 LINE SEPARATOR，`str.splitlines()`
    会把它当行界，行列随之漂移（本用例：正确实现给 `第1行第8列`，`splitlines()` 给 `第2行第1列`）。
    """
    target = _write(tmp_path / "sep.py", "A = 'x\u2028" + ZWSP + "'\n")

    issues = _h_issues(target)

    assert len(issues) == 1
    assert issues[0].line == 1
    assert "第1行第8列 U+200B" in issues[0].message


@pytest.mark.parametrize(
    "body",
    [
        "短信 = '账户余额不足'\n",
        "emoji = '🚀🔥'\n",
        "全角 = '　'\n",
        "nbsp = '\u00a0'\n",
        "em_dash = '\u2014'\n",
        "plain = 1\n",
    ],
)
def test_visible_text_has_no_h(tmp_path, body):
    """AC-4：中文/emoji/全角空格/不换行空格/破折号/纯 ASCII 都不误报。

    `U+2014`（破折号）不在 13 个码位里 —— 评审 S1：若不显式列在这里，
    「集合改成 0x200B–0x2069 区间」这类误报变异只能靠现网内容（507 处破折号）才被杀。
    """
    target = _write(tmp_path / "ok.py", body)

    assert _h_issues(target) == []


@pytest.mark.parametrize(
    "content, count, has_ellipsis",
    [
        ("A = 'a" + ZWSP + "b'\nB = 'c" + RLO + "d'\nC = 'e" + "\u200d" + "f'\n", 3, False),
        (
            "A = '" + ZWSP + ZWSP + ZWSP + ZWSP + ZWSP + ZWSP + "'\n",
            6,
            True,
        ),
    ],
)
def test_multiple_hits_collapse_to_one_issue(tmp_path, content, count, has_ellipsis):
    """AC-5：同一文件多处 → 仍恰 1 条，总数准确，超 3 处带「等」。"""
    target = _write(tmp_path / "many.py", content)

    issues = _h_issues(target)

    assert len(issues) == 1
    message = issues[0].message
    assert f"不可见字符 {count} 处" in message
    assert message.count("列 U+") == 3
    assert (" 等）" in message) is has_ellipsis
    assert issues[0].line == 1, "Issue.line 必须是首处命中行，不是最后一处"


def test_syntax_error_keeps_both_findings(tmp_path):
    """AC-6：语法错 + 不可见字符 → A 与 H 都报（H 不被 `ast.parse` 早退吞掉）。"""
    target = _write(tmp_path / "broken.py", "def f(:\n    X = '" + ZWSP + "'\n")

    codes = [i.code for i in M._audit_file(target, target.parent)]

    assert "A" in codes
    assert "H" in codes


def test_control_and_invisible_are_independent(tmp_path):
    """G 与 H 互不干扰：BEL + 零宽各报一条，编码不同。"""
    target = _write(tmp_path / "both.py", 'X = "\x07' + ZWSP + '"\n')

    codes = sorted(i.code for i in M._audit_file(target, target.parent) if i.code in {"G", "H"})

    assert codes == ["G", "H"]


def test_main_reports_blocker_for_invisible_char_dir(tmp_path, capsys):
    """H 是阻断级：目录里只有该文件时 `main` 退出码为 1 并打印 [H]。"""
    _write(tmp_path / "suspect.py", "X = '" + RLO + "'\n")

    rc = M.main(["audit_strategy.py", str(tmp_path)])

    out = capsys.readouterr().out
    assert rc == 1
    assert "[H]" in out


def test_default_target_is_clean():
    """AC-8：现网默认目录（策略代码）0 处不可见字符 —— 门不是靠豁免过关。"""
    root = Path(__file__).resolve().parents[2]
    files = M._collect_targets([M.DEFAULT_TARGET], root)

    assert files, "默认目标目录不应为空"
    offenders = {str(f.relative_to(root)): _h_issues(f) for f in files if _h_issues(f)}
    assert offenders == {}
