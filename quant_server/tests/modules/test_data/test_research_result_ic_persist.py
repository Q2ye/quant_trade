# -*- coding: utf-8 -*-
"""T4-4：研究结果保存时把 IC 证据落到结构化列（不只是存进 JSONB）。"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from datetime import datetime

from modules.data.services import research_service as svc_module
from shared.database.repositories.operation.task.factor_research_repo import (
    FactorResearchRepository,
    _metric_decimal,
    extract_research_metrics,
)
from shared.database.repositories.types import RepositoryResult


def _result_with(ic_mean=0.0231, ic_ir=0.61, tmb=0.0456, sharpe=1.12):
    return {
        "factor_name": "PB",
        "analysis_results": {
            "ic_analysis": {"ic_mean": ic_mean, "ic_ir": ic_ir, "ic_std": 0.038},
            "quantile_analysis": {"top_minus_bottom": tmb},
            "sharpe_ratio": sharpe,
        },
        "summary": {"factor_name": "PB", "overall_assessment": "good"},
        "completed_at": "2026-11-27T10:00:00",
    }


# ---------- 提取逻辑 ----------


def test_extract_metrics_reads_ic_and_quantile():
    metrics = extract_research_metrics(_result_with())
    assert float(metrics["ic_mean"]) == pytest.approx(0.0231)
    assert float(metrics["ic_ir"]) == pytest.approx(0.61)
    assert float(metrics["top_minus_bottom"]) == pytest.approx(0.0456)
    assert float(metrics["sharpe_ratio"]) == pytest.approx(1.12)


def test_extract_metrics_falls_back_to_summary_sharpe():
    result = _result_with()
    del result["analysis_results"]["sharpe_ratio"]
    result["summary"]["sharpe_ratio"] = 0.87
    metrics = extract_research_metrics(result, result["summary"])
    assert float(metrics["sharpe_ratio"]) == pytest.approx(0.87)


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), "0.5", None, {"v": 1}, True])
def test_extract_metrics_drops_bad_values(bad):
    metrics = extract_research_metrics(_result_with(ic_mean=bad))
    # 坏值必须"不出现该键"，而不是写 None / 0
    assert "ic_mean" not in metrics
    assert float(metrics["ic_ir"]) == pytest.approx(0.61)


def test_extract_metrics_rejects_out_of_range():
    assert _metric_decimal(1_000_000) is None
    assert _metric_decimal(-1_000_000) is None
    # 边界：round(4) 后正好 1000000.0 的必须拒绝（numeric(10,4) 装不下）
    assert _metric_decimal(999_999.99996) is None
    assert _metric_decimal(-999_999.99996) is None
    assert _metric_decimal(999_999.9) is not None
    assert float(_metric_decimal(0.123456)) == pytest.approx(0.1235)


def test_extract_metrics_tolerates_non_dict_result():
    assert extract_research_metrics(None) == {}
    assert extract_research_metrics([1, 2]) == {}


# ---------- 服务层落库 ----------


class _FakeRepo:
    def __init__(self, task_found=True, save_success=True):
        self.calls = []
        self._task_found = task_found
        self._save_success = save_success

    async def get_by_research_id(self, research_id):
        if not self._task_found:
            return RepositoryResult(success=False, error="not found")
        return RepositoryResult(
            success=True, data=SimpleNamespace(id="task-1", research_id=research_id)
        )

    async def save_research_result(self, **kwargs):
        self.calls.append(kwargs)
        return RepositoryResult(
            success=self._save_success,
            error=None if self._save_success else "db down",
        )


def _run_save(repo, research_id, result):
    service = SimpleNamespace(research_repo=repo)
    asyncio.run(
        svc_module.FactorResearchService._save_research_result(service, research_id, result)
    )


def test_save_fills_metrics_and_status_in_one_call():
    repo = _FakeRepo()
    _run_save(repo, "RID-1", _result_with())

    assert len(repo.calls) == 1
    kwargs = repo.calls[0]
    assert kwargs["research_id"] == "RID-1"
    assert kwargs["status"] == "completed"
    assert kwargs["completed_at"] is not None
    assert kwargs["summary"]["factor_name"] == "PB"
    # 结果本身也写进去了（证据不丢）
    assert kwargs["result"]["analysis_results"]["ic_analysis"]["ic_mean"] == pytest.approx(0.0231)


def test_save_logs_error_when_repo_fails(caplog):
    repo = _FakeRepo(save_success=False)
    with caplog.at_level("ERROR"):
        _run_save(repo, "RID-2", _result_with())
    assert any("落库失败" in rec.message for rec in caplog.records)


def test_save_skips_when_task_missing(caplog):
    repo = _FakeRepo(task_found=False)
    with caplog.at_level("WARNING"):
        _run_save(repo, "RID-3", _result_with())
    assert repo.calls == []
    assert any("not found" in rec.message for rec in caplog.records)


# ---------- 仓库层：写库契约（锁定 update_data 内容） ----------


def test_repo_save_writes_metrics_and_status_into_update_payload(monkeypatch):
    captured = {}

    async def fake_get(self, research_id):
        return RepositoryResult(success=True, data=SimpleNamespace(id="task-1"))

    async def fake_update(self, task_id, update_data):
        captured["task_id"] = task_id
        captured["data"] = dict(update_data)
        return RepositoryResult(success=True, data=True)

    monkeypatch.setattr(FactorResearchRepository, "get_by_research_id", fake_get)
    monkeypatch.setattr(FactorResearchRepository, "update", fake_update)

    repo = FactorResearchRepository.__new__(FactorResearchRepository)
    done_at = datetime(2026, 11, 27, 10, 0, 0)
    saved = asyncio.run(
        repo.save_research_result(
            research_id="RID-X",
            result=_result_with(),
            summary={"factor_name": "PB"},
            status="completed",
            completed_at=done_at,
        )
    )

    assert saved.success is True
    assert captured["task_id"] == "task-1"
    data = captured["data"]
    for col in ("ic_mean", "ic_ir", "top_minus_bottom", "sharpe_ratio"):
        assert col in data, f"update_data 缺 {col}（提取未接线）"
    assert float(data["ic_mean"]) == pytest.approx(0.0231)
    assert data["status"] == "completed"
    assert data["completed_at"] == done_at
    assert data["summary"] == {"factor_name": "PB"}
    assert "result" in data
