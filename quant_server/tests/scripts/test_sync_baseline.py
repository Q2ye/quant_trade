# -*- coding: utf-8 -*-
"""磁盘↔DB 巡检的豁免清单逻辑（T2-3 / 17 号 §1-8）。

被测对象是脚本 `quant_server/scripts/quality/sync_strategy_code.py`（不在包里），
故用 importlib 按文件路径加载；只测纯函数，不连 DB。
"""

import importlib.util
import json
from datetime import date
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "quality" / "sync_strategy_code.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("sync_strategy_code_under_test", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


M = _load_module()


# ---------------------------------------------------------------- load_baseline
def test_load_baseline_missing_file_means_no_waivers(tmp_path: Path) -> None:
    waivers, err = M.load_baseline(tmp_path / "nope.json")
    assert waivers == []
    assert err is None  # 文件不存在不是错误：安全默认 = 不豁免


def test_load_baseline_parses_waivers(tmp_path: Path) -> None:
    path = tmp_path / "b.json"
    path.write_text(
        json.dumps({"version": 1, "waivers": [
            {"strategy_id": "c64f4700", "reason": "冻结实例", "until": "2027-05-31"}
        ]}, ensure_ascii=False),
        encoding="utf-8",
    )
    waivers, err = M.load_baseline(path)
    assert err is None
    assert len(waivers) == 1
    assert waivers[0]["strategy_id"] == "c64f4700"


def test_load_baseline_bad_json_is_error_not_silent(tmp_path: Path) -> None:
    path = tmp_path / "b.json"
    path.write_text("{not json", encoding="utf-8")
    waivers, err = M.load_baseline(path)
    assert waivers == []
    assert err and "解析" in err


@pytest.mark.parametrize("payload", [
    {"version": 1},                       # 缺 waivers
    {"version": 1, "waivers": {}},         # 不是列表
    {"version": 1, "waivers": [{}]},       # 缺 strategy_id
])
def test_load_baseline_schema_violations_are_errors(tmp_path: Path, payload: dict) -> None:
    path = tmp_path / "b.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    waivers, err = M.load_baseline(path)
    assert waivers == []
    assert err


# ----------------------------------------------------------------- pick_waiver
WAIVERS = [{"strategy_id": "c64f4700", "reason": "冻结", "until": "2027-05-31"}]


def test_pick_waiver_matches_by_id_prefix() -> None:
    waiver, expired = M.pick_waiver("c64f4700-1234-5678-90ab-cdef12345678", WAIVERS,
                                    date(2026, 11, 26))
    assert waiver is not None
    assert expired is False


def test_pick_waiver_no_match() -> None:
    waiver, expired = M.pick_waiver("9233a0b1-dead-beef", WAIVERS, date(2026, 11, 26))
    assert waiver is None
    assert expired is False


def test_pick_waiver_expires_after_until_but_still_valid_on_until_day() -> None:
    on_day, expired_on_day = M.pick_waiver("c64f4700-x", WAIVERS, date(2027, 5, 31))
    assert on_day is not None and expired_on_day is False
    after, expired_after = M.pick_waiver("c64f4700-x", WAIVERS, date(2027, 6, 1))
    assert after is not None and expired_after is True


def test_pick_waiver_missing_or_bad_until_counts_as_expired() -> None:
    for until in ("", None, "2027/05/31"):
        item = [{"strategy_id": "c64f4700", "reason": "冻结", "until": until}]
        waiver, expired = M.pick_waiver("c64f4700-x", item, date(2026, 11, 26))
        assert waiver is not None
        assert expired is True, f"until={until!r} 应视为过期（fail-closed）"


def test_pick_waiver_empty_prefix_never_matches() -> None:
    item = [{"strategy_id": "   ", "reason": "坏条目", "until": "2099-01-01"}]
    waiver, expired = M.pick_waiver("c64f4700-x", item, date(2026, 11, 26))
    assert waiver is None
    assert expired is False


def test_pick_waiver_prefers_fresh_over_expired_wide_prefix() -> None:
    """过期的宽前缀不得遮住有效的窄前缀（评审 S3）。"""
    waivers = [
        {"strategy_id": "4eab", "reason": "宽且过期", "until": "2020-01-01"},
        {"strategy_id": "4eab20a9", "reason": "窄且有效", "until": "2027-05-31"},
    ]
    waiver, expired = M.pick_waiver("4eab20a9-full-id", waivers, date(2026, 11, 26))
    assert waiver is not None
    assert waiver["reason"] == "窄且有效"
    assert expired is False


def test_pick_waiver_prefers_longest_prefix_among_fresh() -> None:
    waivers = [
        {"strategy_id": "4eab20a9", "reason": "短", "until": "2027-05-31"},
        {"strategy_id": "4eab20a9-full", "reason": "长", "until": "2027-05-31"},
    ]
    waiver, expired = M.pick_waiver("4eab20a9-full-id", waivers, date(2026, 11, 26))
    assert waiver is not None
    assert waiver["reason"] == "长"
    assert expired is False


# ------------------------------------------------------- load_baseline 字段硬校验
@pytest.mark.parametrize("waiver, keyword", [
    ({"strategy_id": "4eab20a9", "reason": "ok", "until": "2027-05-31"}, "version"),  # 缺 version
    ({"strategy_id": "4eab20a9", "reason": "  ", "until": "2027-05-31"}, "reason"),
    ({"strategy_id": "4eab", "reason": "ok", "until": "2027-05-31"}, "8 字符"),
    ({"strategy_id": "4eab20a9", "reason": "ok", "until": "2027/05/31"}, "until"),
])
def test_load_baseline_enforces_field_rules(tmp_path: Path, waiver: dict, keyword: str) -> None:
    payload = {"version": 1, "waivers": [waiver]}
    if "version" in keyword:
        payload.pop("version")
    path = tmp_path / "b.json"
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    waivers, err = M.load_baseline(path)
    assert waivers == []
    assert err and keyword in err


# ------------------------------------------------- 仓库里真实交付的清单（契约测试）
def test_repo_baseline_file_is_valid_and_matches_frozen_instance() -> None:
    """防"清单里 id 打错一个字符 → 单测全绿但门禁变红"（评审 S6）。"""
    path = M.BASELINE_PATH
    waivers, err = M.load_baseline(path)
    assert err is None, err
    assert waivers, "仓库清单不应为空（冻结实例必须有据可查）"
    today = date.today()
    for item in waivers:
        assert date.fromisoformat(item["until"]) > today, f"豁免已过期：{item}"
    waiver, expired = M.pick_waiver("4eab20a9-0000-0000-0000-000000000000", waivers, today)
    assert waiver is not None and expired is False, "清单未命中 v1.0 冻结实例（id 前缀写错？）"
