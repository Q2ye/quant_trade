# -*- coding: utf-8 -*-
"""T2-2.1：实盘准入门不得被 resume / 重启恢复绕过，且拒绝原因要能透出。

这些用例跑**真实函数**（不是 grep 源码）：``resume_strategy`` 真实走一遍，
``_recovery_blocked_by_admission`` 真实被 ``_recover_running_strategies`` 调用。
"""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock
import importlib

import pytest
from fastapi import HTTPException

from modules.strategy.constants import ErrorCode, RunMode
from modules.strategy.engines import strategy_manager as sm
from modules.strategy.services import admission_gate as ag
from modules.strategy.services import execution_service as es

# 注意：``api.routers.strategy_router`` 在包 __init__ 里被重导出为 APIRouter 对象，
# 要拿**模块**必须走 import_module。
router_module = importlib.import_module("api.routers.strategy_router")

STRATEGY_ID = "4eab20a9-0000-0000-0000-000000000000"


class _FakeAdmission:
    def __init__(self, ok: bool = False, errors=None, path: str = "准入记录/x.json"):
        self.strategy_id = STRATEGY_ID
        self.path = path
        self.ok = ok
        self.errors = (
            list(errors) if errors is not None else ["review.verdict 缺失"]
        )
        self.warnings = []


@pytest.fixture()
def fail_admission(monkeypatch):
    monkeypatch.setattr(es, "check_admission", lambda *a, **k: _FakeAdmission())


@pytest.fixture()
def empty_records(tmp_path, monkeypatch):
    """enforce + 空记录目录：真实 gate 会判"准入记录不存在"。"""
    records = tmp_path / "records"
    records.mkdir()
    monkeypatch.setenv("ADMISSION_ENFORCEMENT", "enforce")
    monkeypatch.setenv("ADMISSION_RECORDS_DIR", str(records))
    return records


def _fake_service(run_mode: str = "live", status: str = "paused"):
    service = object.__new__(es.ExecutionService)
    service.session = SimpleNamespace(
        commit=AsyncMock(), rollback=AsyncMock(), refresh=AsyncMock()
    )
    service.event_engine = None
    strategy = SimpleNamespace(
        id=STRATEGY_ID,
        user_id="u1",
        status=status,
        run_mode=run_mode,
        strategy_type="cta",
        updated_at=None,
    )
    service.strategy_repo = SimpleNamespace(get_by_id=AsyncMock(return_value=strategy))
    return service, strategy


# ---------------- resume_strategy 必须过门 ----------------

async def test_resume_live_blocked_when_enforce(
    monkeypatch, fail_admission
):
    monkeypatch.setenv("ADMISSION_ENFORCEMENT", "enforce")
    monkeypatch.setattr(es, "can_run_live", lambda *a, **k: True)
    service, strategy = _fake_service()

    result = await service.resume_strategy(STRATEGY_ID, "u1")

    assert result["success"] is False
    assert result["error_code"] == ErrorCode.ADMISSION_NOT_READY
    assert "实盘准入" in result["error"]
    assert result["data"]["admission_errors"]
    # 必须"写库前拒绝"：状态没变、没 commit
    assert strategy.status == "paused"
    service.session.commit.assert_not_called()


async def test_resume_live_allowed_when_warn(monkeypatch, fail_admission):
    monkeypatch.setenv("ADMISSION_ENFORCEMENT", "warn")
    monkeypatch.setattr(es, "can_run_live", lambda *a, **k: True)
    service, strategy = _fake_service()

    result = await service.resume_strategy(STRATEGY_ID, "u1")

    assert result["success"] is True
    assert strategy.status == "running"
    service.session.commit.assert_awaited()


async def test_resume_paper_mode_skips_gate(monkeypatch):
    """非 live 恢复不做准入 IO（避免无意义读盘）。"""
    monkeypatch.setenv("ADMISSION_ENFORCEMENT", "enforce")
    monkeypatch.setattr(es, "can_run_live", lambda *a, **k: True)
    monkeypatch.setattr(
        es, "check_admission", lambda *a, **k: pytest.fail("paper 不该查准入")
    )
    service, strategy = _fake_service(run_mode="paper")

    result = await service.resume_strategy(STRATEGY_ID, "u1")

    assert result["success"] is True


# ---------------- 重启恢复必须过门 ----------------

def test_recovery_blocked_helper(monkeypatch):
    monkeypatch.setenv("ADMISSION_ENFORCEMENT", "enforce")
    monkeypatch.setattr(ag, "check_admission", lambda *a, **k: _FakeAdmission())
    blocked, errors = sm._recovery_blocked_by_admission(STRATEGY_ID, "cta")
    assert blocked is True
    assert errors


def test_recovery_allowed_under_warn(monkeypatch):
    monkeypatch.setenv("ADMISSION_ENFORCEMENT", "warn")
    monkeypatch.setattr(ag, "check_admission", lambda *a, **k: _FakeAdmission())
    blocked, _ = sm._recovery_blocked_by_admission(STRATEGY_ID, "cta")
    assert blocked is False


def test_recovery_allowed_when_record_ok(monkeypatch):
    monkeypatch.setenv("ADMISSION_ENFORCEMENT", "enforce")
    monkeypatch.setattr(
        ag, "check_admission", lambda *a, **k: _FakeAdmission(ok=True, errors=[])
    )
    blocked, errors = sm._recovery_blocked_by_admission(STRATEGY_ID, "cta")
    assert blocked is False
    assert errors == []


def test_recovery_gate_failure_does_not_block_boot(monkeypatch):
    """准入模块自身异常时按放行处理——不能让准入 bug 阻止系统启动。"""
    def _boom(*a, **k):
        raise RuntimeError("gate crashed")

    monkeypatch.setattr(ag, "check_admission", _boom)
    blocked, errors = sm._recovery_blocked_by_admission(STRATEGY_ID, "cta")
    assert blocked is False
    assert errors == []


# ---------------- HTTP 409 透出 ----------------

def test_admission_error_detail_shape():
    result = {
        "success": False,
        "error": "策略未通过实盘准入：缺 review",
        "error_code": ErrorCode.ADMISSION_NOT_READY,
        "data": {
            "error": "策略未通过实盘准入：缺 review",
            "admission_errors": ["缺 review", "review.agent 占位"],
            "admission_record": "docs/准入记录/x.json",
        },
    }
    detail = router_module._admission_error_detail(result)
    assert detail["error_code"] == "ADMISSION_NOT_READY"
    assert detail["admission_errors"] == ["缺 review", "review.agent 占位"]
    assert detail["admission_record"].endswith("x.json")


async def test_start_api_maps_admission_to_409(monkeypatch):
    async def _fake_start(**kwargs):
        return {
            "success": False,
            "error": "策略未通过实盘准入：缺 review",
            "error_code": ErrorCode.ADMISSION_NOT_READY,
            "data": {
                "error": "策略未通过实盘准入：缺 review",
                "admission_errors": ["缺 review"],
                "admission_record": "docs/准入记录/x.json",
            },
        }

    monkeypatch.setattr(router_module, "start_strategy", _fake_start)
    request = SimpleNamespace(
        capital=100000.0, run_mode="live", execution_mode="semi_auto", account_id=None,
    )
    with pytest.raises(HTTPException) as exc:
        await router_module.start_strategy_api(
            strategy_id=STRATEGY_ID,
            request=request,
            current_user={"id": "u1", "username": "tester"},
            db_session=None,
            event_engine=None,
        )
    assert exc.value.status_code == 409
    assert exc.value.detail["error_code"] == "ADMISSION_NOT_READY"


async def test_resume_api_maps_admission_to_409(monkeypatch):
    async def _fake_resume(**kwargs):
        return {
            "success": False,
            "error": "策略未通过实盘准入：缺 review",
            "error_code": ErrorCode.ADMISSION_NOT_READY,
            "data": {"admission_errors": ["缺 review"], "admission_record": "x.json"},
        }

    monkeypatch.setattr(router_module, "resume_strategy", _fake_resume)
    with pytest.raises(HTTPException) as exc:
        await router_module.resume_strategy_api(
            strategy_id=STRATEGY_ID,
            current_user={"id": "u1", "username": "tester"},
            db_session=None,
            event_engine=None,
        )
    assert exc.value.status_code == 409


# ---------------- 重启恢复端到端（真实 _recover_running_strategies） ----------------


class _RecoverySession:
    """够用的假 session：execute 返回预置行，支持 async with。"""

    def __init__(self, rows):
        self._rows = rows

    async def execute(self, *args, **kwargs):
        return SimpleNamespace(fetchall=lambda: list(self._rows))

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


def _recovery_row(run_mode: str, sid: str = STRATEGY_ID):
    # (id, name, user_id, strategy_type, code, status, run_mode, execution_mode,
    #  account_id, allocated_capital)
    return (sid, "probe", "u1", "cta", "class X: pass", "running", run_mode,
            "semi_auto", "", 100000.0)


def _fake_manager(rows):
    manager = sm.StrategyManager.__new__(sm.StrategyManager)
    manager.session_factory = lambda: _RecoverySession(rows)
    manager.strategies = {}
    manager.event_engine = None
    manager.load_strategy = AsyncMock(side_effect=RuntimeError("stop-after-load"))
    return manager


async def test_recovery_e2e_skips_live_without_record(monkeypatch, empty_records, caplog):
    """enforce + 无记录：重启不加载该策略，且计入"准入未过跳过"而不是"失败"（F3）。"""
    import logging

    monkeypatch.setattr(sm, "should_restore_strategy", lambda *a, **k: True)
    manager = _fake_manager([_recovery_row("live")])

    with caplog.at_level(logging.INFO):
        await manager._recover_running_strategies()

    manager.load_strategy.assert_not_called()
    summary = [r.getMessage() for r in caplog.records if "重启恢复完成" in r.getMessage()]
    assert summary, "缺少重启恢复汇总日志"
    assert "准入未过跳过 1" in summary[-1]
    assert "失败 0" in summary[-1]


async def test_recovery_e2e_paper_still_loads_under_enforce(monkeypatch, empty_records):
    """enforce 下 paper 策略不受准入门约束（评审 F1：曾把 paper 误拦）。"""
    monkeypatch.setattr(sm, "should_restore_strategy", lambda *a, **k: True)
    manager = _fake_manager([_recovery_row("paper")])

    await manager._recover_running_strategies()

    manager.load_strategy.assert_awaited()
