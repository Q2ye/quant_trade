# -*- coding: utf-8 -*-
"""T5-4 / 5-6：pending_manual 信号过期清理必须接线到日终。"""

from __future__ import annotations

import asyncio
import inspect
import re
from datetime import date
from typing import Any, List, Optional

import pytest

import modules.strategy as strategy_mod
from shared.database.repositories.strategy.signal.signal_repo_v2 import expire_stale_signals


class _FakeResult:
    rowcount = 4


class _FakeSession:
    def __init__(self, statements: List[tuple]) -> None:
        self._statements = statements

    async def execute(self, stmt: Any, params: Optional[dict] = None) -> _FakeResult:
        self._statements.append((stmt, dict(params or {})))
        return _FakeResult()

    async def commit(self) -> None:
        return None


def _run(coro: Any) -> Any:
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def test_expire_stale_signals_only_touches_pending_manual() -> None:
    statements: List[tuple] = []
    n = _run(expire_stale_signals(_FakeSession(statements), date(2026, 11, 20)))
    assert n == 4
    stmt, _params = statements[0]
    compiled = str(stmt.compile(compile_kwargs={"literal_binds": True}))
    lowered = compiled.lower()
    assert lowered.startswith("update signal"), compiled
    # 过滤条件与写入值都必须可断言（不能靠 `or True` 蒙混）
    assert "'pending_manual'" in compiled, compiled
    assert "'expired'" in compiled, compiled
    # 不得触碰已确认/已执行的信号
    for other in ("'confirmed'", "'executed'", "'planned'"):
        assert other not in compiled, compiled


def test_expire_is_wired_into_daily_pipeline() -> None:
    src = inspect.getsource(strategy_mod)
    assert "expire_stale_signals" in src, "日终未调用 expire_stale_signals"
    assert 'register_daily_task("signal_expiry"' in src, "未注册 signal_expiry 日终任务"
    assert re.search(r"SIGNAL_PENDING_TTL_DAYS\s*=\s*3", src), "缺少保留期常量"


def test_ttl_constant_and_cutoff_math() -> None:
    ttl = strategy_mod.SIGNAL_PENDING_TTL_DAYS
    assert ttl == 3
    src = inspect.getsource(strategy_mod)
    assert "SIGNAL_PENDING_TTL_DAYS" in src and "_timedelta" in src
