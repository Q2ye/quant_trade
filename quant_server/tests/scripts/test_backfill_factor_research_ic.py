# -*- coding: utf-8 -*-
"""T4-4：IC 证据回填脚本的纯函数契约（不连库）。"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parents[3] / "quant_server/scripts/data/backfill_factor_research_ic.py"


def _load():
    spec = importlib.util.spec_from_file_location("backfill_factor_research_ic", _SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


backfill = _load()


def _row(rid="RID-1", **cols):
    base = {
        "id": f"id-{rid}",
        "research_id": rid,
        "ic_mean": None,
        "ic_ir": None,
        "top_minus_bottom": None,
        "sharpe_ratio": None,
        "result": {
            "analysis_results": {
                "ic_analysis": {"ic_mean": 0.0133, "ic_ir": 0.41},
                "quantile_analysis": {"top_minus_bottom": 0.0201},
                "sharpe_ratio": 0.9,
            }
        },
    }
    base.update(cols)
    return base


def test_build_updates_fills_all_missing_columns():
    updates = backfill.build_updates([_row()])
    assert len(updates) == 1
    metrics = updates[0]["metrics"]
    assert set(metrics) == {"ic_mean", "ic_ir", "top_minus_bottom", "sharpe_ratio"}
    assert float(metrics["ic_mean"]) == pytest.approx(0.0133)
    assert float(metrics["top_minus_bottom"]) == pytest.approx(0.0201)


def test_build_updates_never_overwrites_existing_value():
    updates = backfill.build_updates([_row(ic_mean=0.5)])
    assert len(updates) == 1
    assert "ic_mean" not in updates[0]["metrics"]
    assert set(updates[0]["metrics"]) == {"ic_ir", "top_minus_bottom", "sharpe_ratio"}


def test_build_updates_skips_row_without_json_values():
    row = _row()
    row["result"] = {"analysis_results": {}}
    assert backfill.build_updates([row]) == []


def test_build_updates_skips_fully_populated_row():
    updates = backfill.build_updates(
        [_row(ic_mean=0.1, ic_ir=0.2, top_minus_bottom=0.3, sharpe_ratio=0.4)]
    )
    assert updates == []


def test_build_updates_records_before_values_as_json_safe():
    row = _row(ic_ir=0.41)
    updates = backfill.build_updates([row])
    before = updates[0]["before"]
    json.dumps(before)  # 必须可 JSON 序列化（Decimal/日期都不能漏）
    assert before["ic_ir"] == 0.41
    assert before["ic_mean"] is None


def test_write_backup_dumps_rows(tmp_path):
    updates = backfill.build_updates([_row()])
    path = tmp_path / "backup.json"
    backfill.write_backup(updates, path)
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["rows"][0]["research_id"] == "RID-1"
    assert "generated_at" in payload


def test_update_sql_never_overwrites_with_coalesce():
    # 第二道防线：即使 build_updates 传了 None，SQL 也必须 COALESCE 住既有值
    assert backfill.UPDATE_SQL.count("COALESCE") == 4
    for col in ("ic_mean", "ic_ir", "top_minus_bottom", "sharpe_ratio"):
        assert f"{col} = COALESCE({col}," in backfill.UPDATE_SQL
