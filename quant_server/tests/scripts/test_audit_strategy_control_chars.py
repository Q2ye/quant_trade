# -*- coding: utf-8 -*-
"""质量门 G 项：源码控制字符扫描（T4-6.4.27）。

被测对象是脚本 `quant_server/scripts/quality/audit_strategy.py`（不在包里），
故用 importlib 按文件路径加载；测试全部在 `tmp_path` 里造文件，不碰真实仓库。

背景：T4-6.4.22 的交付在 `ops/model_registry.py` 的 docstring 里混入 3 个 BEL（`0x07`），
当时四道门 + 1696 条用例全绿，只有人眼扫描才发现——本文件锁住「从此由机器拦」。
"""

import importlib.util
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "quality" / "audit_strategy.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("audit_strategy_under_test", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


M = _load_module()

BEL = "\x07"
ESC = "\x1b"
NUL = "\x00"

#: 期望的码位集合 —— **独立于被测常量写成字面口径**：若直接 parametrize over
#: `M.CONTROL_CHARS`，那么「把某码位从集合里删掉」的变异会同时缩小覆盖（评审 M9 存活
#: 就是这个原因），用例必须能证明「集合里该有的都得有」。
EXPECTED_CONTROL_CODES = sorted(
    [code for code in range(0x20) if code not in (0x09, 0x0A, 0x0D)] + [0x7F]
)


def _write(path: Path, text: str) -> Path:
    path.write_text(text, encoding="utf-8", newline="")
    return path


def _g_issues(path: Path) -> list:
    return [i for i in M._audit_file(path, path.parent) if i.code == "G"]


def test_bel_is_reported_once_with_position(tmp_path):
    """AC-1：1 处 BEL → 恰 1 条 🔴 G，含行列与码位。"""
    target = _write(tmp_path / "mod.py", 'X = 1\nMSG = "ok' + BEL + '"\n')

    issues = _g_issues(target)

    assert len(issues) == 1
    issue = issues[0]
    assert issue.level == "🔴" and issue.code == "G"
    assert issue.line == 2
    assert "控制字符 1 处" in issue.message
    assert "第2行第10列" in issue.message
    assert "0x07" in issue.message
    assert issue.message.endswith("—— 会静默破坏字符串/docstring")


def test_clean_file_has_no_g(tmp_path):
    """AC-2：干净文件不误报。"""
    target = _write(tmp_path / "clean.py", "def f(a):\n    return a + 1\n")

    assert _g_issues(target) == []


def test_whitespace_controls_are_allowed(tmp_path):
    """AC-3：TAB/LF/CR 是正常空白，不算控制字符。"""
    text = "def f():\r\n\tif True:\r\n\t\treturn 1\r\n\r\n"
    target = _write(tmp_path / "ws.py", text)

    assert _g_issues(target) == []
    # 同文件不经 G 也必须能被正常解析（不产生语法错阻断）
    assert [i for i in M._audit_file(target, target.parent) if i.code == "A"] == []


@pytest.mark.parametrize(
    ("body", "total", "shown"),
    [
        (f'X = "{BEL}"\nY = "{ESC}{BEL}"\n', 3, ["第1行第6列 0x07", "第2行第6列 0x1B"]),
        (
            f'X = "{BEL}{ESC}{NUL}"\nY = "{BEL}"\nZ = "{ESC}"\nW = "{NUL}"\n',
            6,
            ["第1行第6列 0x07", "第1行第7列 0x1B", "第1行第8列 0x00"],
        ),
    ],
)
def test_multiple_hits_collapse_to_one_issue(tmp_path, body, total, shown):
    """AC-4：多处控制字符合并成 1 条，只列前 3 处位置但总数准确。"""
    target = _write(tmp_path / "many.py", body)

    issues = _g_issues(target)

    assert len(issues) == 1
    message = issues[0].message
    assert issues[0].line == 1, "Issue.line 必须指向首处命中行"
    assert f"控制字符 {total} 处" in message
    for position in shown:
        assert position in message
    assert message.count("列 0x") == 3
    if total > 3:
        assert message.rstrip().endswith("）—— 会静默破坏字符串/docstring")
        assert " 等）" in message, "超过 3 处必须给出「等」提示，否则读者以为只有 3 处"


def test_del_is_also_control(tmp_path):
    """AC-1 的补充：DEL（0x7F）同属必须为 0 的码位，不吃「只查 C0 段」的漏。"""
    target = _write(tmp_path / "del.py", 'X = "a' + "\x7f" + 'b"\n')

    issues = _g_issues(target)

    assert len(issues) == 1
    assert "0x7F" in issues[0].message


def test_control_char_set_matches_spec():
    """AC-4 补充：常量集合必须与「C0 去 09/0A/0D 再加 0x7F」逐元素相等（30 个）。"""
    assert sorted(M.CONTROL_CHARS) == EXPECTED_CONTROL_CODES
    assert len(M.CONTROL_CHARS) == 30
    assert 0x7F in M.CONTROL_CHARS
    assert {0x09, 0x0A, 0x0D}.isdisjoint(M.CONTROL_CHARS)
    assert 0x80 not in M.CONTROL_CHARS


@pytest.mark.parametrize("code", EXPECTED_CONTROL_CODES)
def test_every_control_char_code_is_reported(tmp_path, code):
    """AC-4 补充：30 个码位逐个都要报。

    评审 M1 的教训：`str.splitlines()` 把 `0x0B`/`0x0C`/`0x1C`-`0x1E` 当行边界，
    这 5 个码位曾永不报（5/30 盲区）。逐码位用例把「集合里有的都必须报」锁死，
    任何实现层的切行方式退化都会在这里变红。
    """
    target = _write(tmp_path / f"code_{code:02x}.py", f'X = "a{chr(code)}b"\n')

    issues = _g_issues(target)

    assert len(issues) == 1
    assert f"0x{code:02X}" in issues[0].message
    assert "会静默破坏字符串/docstring" in issues[0].message


def test_syntax_error_keeps_both_findings(tmp_path):
    """AC-5：语法错 + BEL → A 与 G 都要报（G 不能被提前 return 吞掉）。"""
    target = _write(tmp_path / "broken.py", f'MSG = "{BEL}"\ndef f(:\n')

    codes = sorted({i.code for i in M._audit_file(target, target.parent)})

    assert codes == ["A", "G"]


def test_main_reports_blocker_for_bel_dir(tmp_path, capsys):
    """AC-6：CLI 端到端——含 BEL 的目录让 main 返回 1 并在报告里出现 [G]。"""
    _write(tmp_path / "dirty.py", f'MSG = "{BEL}"\n')

    rc = M.main(["audit_strategy.py", str(tmp_path)])

    out = capsys.readouterr().out
    assert rc == 1
    assert "[G]" in out
    assert "存在 1 项阻断" in out


def test_default_target_is_clean():
    """AC-7：现网默认目录（策略代码）0 处控制字符——门不是靠豁免过关。"""
    root = Path(__file__).resolve().parents[2]
    files = M._collect_targets([M.DEFAULT_TARGET], root)

    assert files, "默认目标目录不应为空"
    offenders = {
        str(f.relative_to(root)): _g_issues(f) for f in files if _g_issues(f)
    }
    assert offenders == {}
