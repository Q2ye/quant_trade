# -*- coding: utf-8 -*-
"""1-1 回测版本绑定（REQ-20261126-strategy-version-binding）单测。

不连数据库：仓库层用记录语句的假 session，服务层用 AsyncMock 替换三个仓库。
覆盖 4 个故障点：两个方法缺失、快照非幂等、绑定顺序错、失败静默。
"""
import logging
import re
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import inspect

from modules.backtest.services.backtest_service import BacktestService
from modules.strategy.services.strategy_service import StrategyService
from shared.database.repositories.strategy.management.strategy_version_repo import (
    StrategyVersionRepository,
)


class _FakeResult:
    """最小 Result 替身：只实现本仓库用到的三个方法。"""

    def __init__(self, scalar=None, rows=None):
        self._scalar = scalar
        self._rows = list(rows or [])
        self.rowcount = len(self._rows)

    def scalar_one_or_none(self):
        return self._scalar

    def scalars(self):
        return self

    def all(self):
        return self._rows


class _FakeSession:
    """记录执行过的语句，不连库。"""

    def __init__(self, scalar=None, rows=None):
        self.statements = []
        self._result = _FakeResult(scalar=scalar, rows=rows)

    async def execute(self, stmt):
        self.statements.append(stmt)
        return self._result


# ---------------------------------------------------------------- 仓库层


def test_repo_exposes_version_binding_methods():
    """缺方法会让 snapshot_strategy_version 抛 AttributeError（本次修复的故障点 1）。"""
    assert hasattr(StrategyVersionRepository, "get_latest_version_number")
    assert hasattr(StrategyVersionRepository, "unset_current_except")


def test_get_latest_version_number_orders_recent_first():
    session = _FakeSession(scalar="1.3")
    repo = StrategyVersionRepository(session)

    assert _run(repo.get_latest_version_number("s1")) == "1.3"
    sql = str(session.statements[0])
    assert "strategy_versions.created_at DESC" in sql
    assert "strategy_versions.id DESC" in sql


def test_unset_current_except_emits_single_statement():
    """单条 UPDATE 同时完成"其余置否 + 目标置是"，保证唯一 current。"""
    session = _FakeSession(rows=[1, 1])
    repo = StrategyVersionRepository(session)

    affected = _run(repo.unset_current_except("s1", "v2"))

    assert affected == 2
    assert len(session.statements) == 1
    sql = str(session.statements[0])
    assert sql.startswith("UPDATE strategy_versions")
    assert "is_current=(strategy_versions.id = " in sql


def test_clear_current_version_is_single_statement():
    session = _FakeSession(rows=[1])
    repo = StrategyVersionRepository(session)

    assert _run(repo.clear_current_version("s1")) == 1
    assert len(session.statements) == 1
    sql = str(session.statements[0])
    assert sql.startswith("UPDATE strategy_versions")
    assert "SET is_current=" in sql


# ---------------------------------------------------------------- 服务层


def _service() -> StrategyService:
    svc = StrategyService(session=MagicMock())
    svc.strategy_repo = MagicMock()
    svc.strategy_repo.get_by_id = AsyncMock(
        return_value=SimpleNamespace(code="class X: pass")
    )
    svc.param_repo = MagicMock()
    svc.param_repo.get_by_strategy_id = AsyncMock(
        return_value=[SimpleNamespace(param_name="n", param_value=5)]
    )
    svc.version_repo = MagicMock()
    svc.version_repo.get_by_strategy_id = AsyncMock(return_value=[])
    svc.version_repo.get_latest_version_number = AsyncMock(return_value=None)
    svc.version_repo.create_version = AsyncMock(return_value=SimpleNamespace(id="v-new"))
    svc.version_repo.unset_current_except = AsyncMock(return_value=1)
    return svc


def test_snapshot_reuses_latest_when_code_and_params_unchanged():
    """幂等：代码与参数都没变 → 复用最近版本，不新建（防版本爆炸）。"""
    svc = _service()
    svc.version_repo.get_by_strategy_id = AsyncMock(
        return_value=[
            SimpleNamespace(
                id="v-old",
                version_number="1.3",
                code_content="class X: pass",
                parameters={"n": 5},
            )
        ]
    )

    assert _run(svc.snapshot_strategy_version("s1", "backtest")) == "v-old"
    svc.version_repo.create_version.assert_not_awaited()
    svc.version_repo.unset_current_except.assert_not_awaited()


def test_snapshot_creates_new_version_when_code_changed():
    svc = _service()
    svc.version_repo.get_by_strategy_id = AsyncMock(
        return_value=[
            SimpleNamespace(
                id="v-old",
                version_number="1.3",
                code_content="class Y: pass",
                parameters={"n": 5},
            )
        ]
    )
    svc.version_repo.get_latest_version_number = AsyncMock(return_value="1.3")

    assert _run(svc.snapshot_strategy_version("s1", "backtest")) == "v-new"

    kwargs = svc.version_repo.create_version.await_args.kwargs
    assert kwargs["version_number"] == "1.4"
    assert kwargs["is_current"] is False  # 由 unset_current_except 统一置唯一 current
    assert kwargs["code_content"] == "class X: pass"
    assert kwargs["parameters"] == {"n": 5}
    svc.version_repo.unset_current_except.assert_awaited_once_with("s1", "v-new")


def test_snapshot_failure_logs_error_not_silent(caplog):
    """故障点 4：快照失败必须 ERROR 级（原为 warning，生产里等于静默）。"""
    svc = _service()
    svc.version_repo.get_by_strategy_id = AsyncMock(side_effect=RuntimeError("boom"))

    with caplog.at_level(logging.ERROR, logger="modules.strategy.services.strategy_service"):
        assert _run(svc.snapshot_strategy_version("s1", "backtest")) is None

    errors = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert errors, "快照失败必须产生 ERROR 日志"
    assert "策略版本快照失败" in errors[0].getMessage()


def test_backtest_binds_snapshot_before_lookup():
    """故障点 3：接线顺序——先快照拿 id 并绑定，再（无快照时）回退 current 版本。"""
    src = inspect.getsource(BacktestService.create_backtest_task)

    assert "StrategyService(self.db)" in src, "必须单参数构造（原 (self.db, None) 会 TypeError）"
    snap_pos = src.index("snapshot_strategy_version")
    lookup_pos = src.index("get_current_version")
    assert snap_pos < lookup_pos, "必须先快照再读 current 版本，否则执行上一版代码"
    assert "strategy_version_id = await snap.snapshot_strategy_version" in src, (
        "必须绑定快照返回的 id，而不是 current 版本 id"
    )
    assert "logger.error" in src and "logger.debug" not in src, (
        "快照/版本失败不得用 debug 静默"
    )


def test_create_task_payload_binds_snapshot_id(monkeypatch):
    """绑定不变量：快照 id 必须真的写进 backtest_tasks payload（评审发现项 2）。

    只断言源码字符串无法发现"快照算了但没写进 payload"，故这里跑真实
    create_backtest_task，捕获 task_repo.create 的入参。
    """
    import modules.strategy.services.strategy_service as ss_mod
    import shared.database.repositories.strategy.backtest.parameter_repo as pr_mod

    snap_calls = []

    class _SnapStrategyService:
        def __init__(self, db):
            self.db = db

        async def snapshot_strategy_version(self, strategy_id, change_reason):
            snap_calls.append((strategy_id, change_reason))
            return "v-snap-id"

    class _NoopParamRepo:
        def __init__(self, db):
            pass

        async def create(self, payload):
            return None

    monkeypatch.setattr(ss_mod, "StrategyService", _SnapStrategyService)
    monkeypatch.setattr(pr_mod, "BacktestParameterRepository", _NoopParamRepo)

    svc = BacktestService(db=MagicMock())
    svc.param_repo = MagicMock()
    svc.param_repo.get_by_strategy_id = AsyncMock(return_value=[])
    svc.task_repo = MagicMock()
    svc.task_repo.create = AsyncMock(
        return_value=SimpleNamespace(id="t1", status="pending")
    )
    svc.db.commit = AsyncMock()
    svc.db.rollback = AsyncMock()

    request = SimpleNamespace(
        name="bt", strategy_id="s1", start_date="2024-01-01", end_date="2024-06-30",
        initial_capital=1_000_000, commission_rate=0.0001, slippage_rate=0.0001,
        symbols=[], parameters={}, benchmark="000905.SH",
    )

    result = _run(svc.create_backtest_task(request, "u1"))

    assert result["task_id"] == "t1"
    assert snap_calls == [("s1", "backtest")]
    payload = svc.task_repo.create.await_args.args[0]
    assert payload["strategy_version_id"] == "v-snap-id"


def test_execution_prefers_snapshot_parameters():
    """执行期必须复用快照参数，而不只是快照代码（评审发现项 1）。

    只复用代码时，改动 strategy_parameters 会静默改变历史回测结果。
    """
    src = inspect.getsource(BacktestService.run_backtest)

    assert "version.parameters" not in src  # 实际用局部变量，防止误改
    assert "_snap_params = dict(_ver_params)" in src, "必须从版本快照取出参数"
    assert "if _snap_params:" in src and "parameters.update(_snap_params)" in src, (
        "快照参数必须覆盖实时 strategy_parameters"
    )
    # 叠加顺序：快照 → 任务级覆写（请求级优先）
    assert src.index("parameters.update(_snap_params)") < src.index(
        "parameters.update(_strategy_overrides)"
    )


# ---------------------------------------------------------------- 小工具


def _run(coro):
    """跑一个协程（避免依赖 pytest-asyncio 的 event loop 配置）。"""
    import asyncio

    return asyncio.get_event_loop_policy().new_event_loop().run_until_complete(coro)
