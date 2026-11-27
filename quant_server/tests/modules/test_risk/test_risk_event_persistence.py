# -*- coding: utf-8 -*-
"""T5-4 / 5-2：风控事件落库接线（rule_id 解析 + 系统主体兜底 + 失败可见）。"""

from __future__ import annotations

import asyncio
from typing import Any, Dict, List, Optional

import pytest

from modules.risk.engines.risk_engine import RiskEngine


class _FakeResult:
    def __init__(self, row: Optional[tuple]) -> None:
        self._row = row

    def first(self) -> Optional[tuple]:
        return self._row

    def all(self) -> list:
        return [] if self._row is None else [(self._row[0], True)]


class _FakeSession:
    def __init__(self, owner: "_FakeFactory") -> None:
        self._owner = owner

    async def execute(self, stmt: Any, params: Optional[dict] = None) -> _FakeResult:
        sql = str(stmt)
        self._owner.statements.append((sql, dict(params or {})))
        if "FROM risk_rules" in sql:
            name = (params or {}).get("n")
            return _FakeResult((self._owner.rule_ids.get(name),) if self._owner.rule_ids.get(name) else None)
        if "FROM sys_users" in sql:
            return _FakeResult((self._owner.system_user_id,) if self._owner.system_user_id else None)
        return _FakeResult(None)

    async def __aenter__(self) -> "_FakeSession":
        return self

    async def __aexit__(self, *exc: Any) -> None:
        return None


class _FakeFactory:
    def __init__(self, rule_ids: Dict[str, str], system_user_id: Optional[str]) -> None:
        self.rule_ids = rule_ids
        self.system_user_id = system_user_id
        self.statements: List[tuple] = []

    def __call__(self) -> _FakeSession:
        return _FakeSession(self)


def _engine(factory: Optional[_FakeFactory]) -> RiskEngine:
    return RiskEngine(config={}, session_factory=factory)


def _run(coro: Any) -> Any:
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def test_resolve_rule_id_is_cached() -> None:
    factory = _FakeFactory({"position_limit": "rule-1"}, None)
    eng = _engine(factory)
    assert _run(eng._resolve_rule_id("position_limit")) == "rule-1"
    assert _run(eng._resolve_rule_id("position_limit")) == "rule-1"
    hits = [s for s, _ in factory.statements if "FROM risk_rules" in s]
    assert len(hits) == 1, "重复查询说明缓存未生效"


def test_resolve_rule_id_missing_row_is_cached_as_none() -> None:
    factory = _FakeFactory({}, None)
    eng = _engine(factory)
    assert _run(eng._resolve_rule_id("limit_up_down")) is None
    assert _run(eng._resolve_rule_id("limit_up_down")) is None
    assert len([s for s, _ in factory.statements if "FROM risk_rules" in s]) == 1


def test_resolve_system_user_from_db() -> None:
    factory = _FakeFactory({}, "user-admin")
    eng = _engine(factory)
    assert _run(eng._resolve_system_user_id()) == "user-admin"
    sql = [s for s, _ in factory.statements if "FROM sys_users" in s][0]
    assert "role = 'admin'" in sql and "is_active" in sql


def test_resolve_system_user_env_wins(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RISK_EVENT_SYSTEM_USER_ID", "env-user")
    factory = _FakeFactory({}, "user-admin")
    eng = _engine(factory)
    assert _run(eng._resolve_system_user_id()) == "env-user"
    assert not [s for s, _ in factory.statements if "FROM sys_users" in s], "env 命中时不应查库"


def test_persist_uses_system_user_when_signal_has_none(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    factory = _FakeFactory({"liquidity": "rule-liq"}, "user-admin")
    eng = _engine(factory)
    captured: List[Dict[str, Any]] = []

    class _Repo:
        def __init__(self, session: Any) -> None:
            self.session = session

        async def create(self, payload: Dict[str, Any]) -> None:
            captured.append(payload)

    import shared.database.repositories.trading.risk.risk_event_repo as repo_mod

    monkeypatch.setattr(repo_mod, "RiskEventRepository", _Repo)
    _run(
        eng._persist_risk_event(
            {
                "rule_name": "liquidity",
                "rule_id": "rule-liq",
                "message": "流动性不足",
                "signal_data": {"code": "510050.SH"},
                "action": "block",
                "event_type": "risk.signal.violation.detected",
            }
        )
    )
    assert captured and captured[0]["rule_id"] == "rule-liq"
    assert captured[0]["user_id"] == "user-admin"


def test_persist_warns_when_both_ids_unavailable(caplog: pytest.LogCaptureFixture) -> None:
    factory = _FakeFactory({}, None)
    eng = _engine(factory)
    with caplog.at_level("WARNING"):
        _run(
            eng._persist_risk_event(
                {
                    "rule_name": "limit_up_down",
                    "rule_id": None,
                    "message": "一字板",
                    "signal_data": {},
                    "action": "block",
                }
            )
        )
    assert any("风险事件未落库" in r.message and "rule_id/user_id" in str(r.message) for r in caplog.records)


def test_violation_carries_rule_id_user_id_and_strategy_id() -> None:
    """check_signal 产出的 violation 必须带三个键（否则落库守卫恒命中）。"""
    import inspect

    from modules.risk.engines import risk_engine as mod

    src = inspect.getsource(mod.RiskEngine.check_signal)
    for key in ('"rule_id": await self._resolve_rule_id', '"strategy_id": (signal_data or {}).get("strategy_id")',
                '"user_id": (signal_data or {}).get("user_id")'):
        assert key in src, f"violation 缺少 {key}"
