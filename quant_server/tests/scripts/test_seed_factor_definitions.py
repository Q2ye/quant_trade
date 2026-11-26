"""T4-3（17 号 §2-7）：seed_factor_definitions.sql 的 T4-3 区块必须覆盖 ETF 技术因子。

跑不了 DB 的 CI 上也能拦住的回归：区块被删、被改回 ``DO UPDATE``（会改写既有元数据）、
整文件被重新塞进 ``DELETE FROM factor_definitions``、或有人新增了不合规范（大写/超长）
的 ``factor_code``，这里都会红。实际"库里没有缺口"的判定用
``quant_server/scripts/data/seed_factor_definitions_etf.py --check``（需连库）。
"""

from __future__ import annotations

import io
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SEED = ROOT / "docs" / "sql" / "seed_factor_definitions.sql"
BEGIN = "-- >>> T4-3 ADDITIVE"
END = "-- <<< T4-3 ADDITIVE"
CODE_MAX_LEN = 50  # DDL: factor_code VARCHAR(50)

sys.path.insert(0, str(ROOT / "quant_server"))

# 大小写不敏感地抓每行第一个字段之后的 code：('uuid', '<code>', ...
# 注意不能写成 [a-z0-9_]+——那样"新增大写 code"会被静默跳过（T4-3 首轮评审 M4）。
_ROW_CODE_RE = re.compile(r"\(\s*'[0-9a-fA-F-]{36}'\s*,\s*'([^']*)'")


def _seed_text() -> str:
    return io.open(SEED, encoding="utf-8").read()


def _block(text: str | None = None) -> str:
    text = _seed_text() if text is None else text
    assert BEGIN in text, "seed_factor_definitions.sql 缺少 T4-3 区块起始标记"
    assert END in text, "seed_factor_definitions.sql 缺少 T4-3 区块结束标记"
    return text[text.index(BEGIN) : text.index(END)]


def _codes(block: str) -> list:
    return _ROW_CODE_RE.findall(block)


def _violations(codes: list) -> list:
    bad = []
    for code in codes:
        if not re.fullmatch(r"[a-z][a-z0-9_]*", code):
            bad.append(code)
        elif len(code) > CODE_MAX_LEN:
            bad.append(code)
    return bad


def test_block_markers_and_insert_present():
    block = _block()
    assert "INSERT INTO factor_definitions" in block
    assert _codes(block), "T4-3 区块没有可解析的记录行"


def test_block_is_additive_only():
    """只补充：必须是 DO NOTHING，绝不能 DO UPDATE（会抹掉既有 parameters/is_active）。"""
    block = _block()
    assert "ON CONFLICT (factor_code) DO NOTHING" in block
    assert "DO UPDATE" not in block, "T4-3 区块不得改写既有定义"


def test_whole_seed_file_never_wipes_table():
    """M1：整文件回放过 DELETE 会净丢既有小写定义，守卫必须覆盖整个文件。"""
    text = _seed_text()
    assert "DELETE FROM factor_definitions" not in text


def test_block_codes_are_lowercase_snake_case_and_bounded():
    codes = _codes(_block())
    assert codes
    assert not _violations(codes), f"违反命名规范/超长：{_violations(codes)}"


def test_guard_detects_new_uppercase_code():
    """把守卫本身钉死：新增大写 code 必须被判违规（否则 M4 会复活）。"""
    synthetic = (
        "('12345678-1234-1234-1234-1234567890ab', 'NEW_BAD_CODE', 'x', 'technical')"
    )
    codes = _codes(synthetic)
    assert codes == ["NEW_BAD_CODE"]
    assert _violations(codes) == ["NEW_BAD_CODE"]


def test_guard_detects_overlong_code():
    long_code = "a" * (CODE_MAX_LEN + 1)
    assert _violations([long_code]) == [long_code]


def test_block_covers_market_state_factors():
    from modules.data.services.etf_factor_daily import MARKET_STATE_FACTORS

    codes = set(_codes(_block()))
    missing = [c for c in MARKET_STATE_FACTORS if c not in codes]
    assert not missing, f"市场状态因子未登记：{missing}"


def test_block_covers_all_lowercase_registry_factors():
    from modules.data.factor_calculators import get_metadata_list

    codes = set(_codes(_block()))
    expected = {
        m["factor_name"] for m in get_metadata_list() if m["factor_name"].islower()
    }
    missing = sorted(expected - codes)
    assert not missing, f"注册表中的小写因子未登记：{missing}"


def test_block_has_no_unexpected_or_duplicate_codes():
    from modules.data.factor_calculators import get_metadata_list
    from modules.data.services.etf_factor_daily import MARKET_STATE_FACTORS

    codes = _codes(_block())
    assert len(codes) == len(set(codes)), "T4-3 区块存在重复 factor_code"
    expected = {
        m["factor_name"] for m in get_metadata_list() if m["factor_name"].islower()
    } | set(MARKET_STATE_FACTORS)
    assert set(codes) <= expected, f"区块含注册表外因子：{sorted(set(codes) - expected)}"


def test_market_state_formulas_match_implementation():
    """M5：momentum_score 是原始 20 日收益（未标准化）；trend_strength 带 [0,1] 截断。"""
    block = _block()
    assert "normalized" not in block, "momentum_score 实际未标准化，公式不得写 normalized"
    assert "min(1" in block, "trend_strength 实现含 min(1, max(0, ...)) 截断"


def test_generator_rows_use_deterministic_ids():
    import importlib.util
    import uuid

    spec = importlib.util.spec_from_file_location(
        "seed_factor_definitions_etf",
        ROOT / "quant_server" / "scripts" / "data" / "seed_factor_definitions_etf.py",
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    rows = module.build_rows()
    codes = [r["factor_code"] for r in rows]
    assert len(codes) == len(set(codes))
    assert all(re.fullmatch(r"[a-z][a-z0-9_]*", c) for c in codes)
    for code in codes:
        expected = str(uuid.uuid5(uuid.NAMESPACE_URL, f"quant_trade:factor_definitions:{code}"))
        assert module._stable_id(code) == expected
