# -*- coding: utf-8 -*-
"""T5-4 复审整改后的补充用例：写失败可见、strategy_id 归一、缓存不被异常污染、真跑 check_signal。"""

from __future__ import annotations

import asyncio
from typing import Any, Dict, List, Optional

import pytest

from modules.risk.engines.risk_engine import RiskEngine


class _FakeResult:
    def __init__(self, row: Optional[tuple] = None, rows: Optional[List[tuple]] = None) -> None:
        self._row = row
        self._rows = rows or ([] if row is None else [row])

    def first(self) -> Optional[tuple]:
        return self._row

    def all(self) -> List[tuple]:
        return self._rows


class _FakeSession:
    def __init__(self, owner: "_FakeFactory") -> None:
        self._owner = owner

    async def execute(self, stmt: Any, params: Optional[dict] = None) -> _FakeResult:
        sql = str(stmt)
        self._owner.statements.append((sql, dict(params or {})))
        if self._owner.raise_on_query:
            raise RuntimeError("connection reset")
        if "FROM risk_rules" in sql:
            name = (params or {}).get("n")
            ids = self._owner.rule_ids.get(name) or []
            return _FakeResult(rows=[(i, True) for i in ids])
        if "FROM sys_users" in sql:
            return _FakeResult(row=(self._owner.system_user_id,) if self._owner.system_user_id else None)
        return _FakeResult()

    async def __aenter__(self) -> "_FakeSession":
        return self

    async def __aexit__(self, *exc: Any) -> None:
        return None

    async def commit(self) -> None:
        return None


class _FakeFactory:
    def __init__(
        self,
        rule_ids: Optional[Dict[str, List[str]]] = None,
        system_user_id: Optional[str] = None,
        raise_on_query: bool = False,
    ) -> None:
        self.rule_ids = rule_ids or {}
        self.system_user_id = system_user_id
        self.raise_on_query = raise_on_query
        self.statements: List[tuple] = []

    def __call__(self) -> _FakeSession:
        return _FakeSession(self)


def _run(coro: Any) -> Any:
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def test_resolve_rule_id_does_not_cache_on_error() -> None:
    factory = _FakeFactory({"liquidity": ["rule-1"]}, raise_on_query=True)
    eng = RiskEngine(config={}, session_factory=factory)
    assert _run(eng._resolve_rule_id("liquidity")) is None
    assert "liquidity" not in eng._rule_id_cache, "异常后不得写入缓存（否则一次抖动=永久不落库）"
    factory.raise_on_query = False
    assert _run(eng._resolve_rule_id("liquidity")) == "rule-1", "恢复后应能正确解析"


def test_resolve_rule_id_warns_on_duplicate_rows(caplog: pytest.LogCaptureFixture) -> None:
    factory = _FakeFactory({"price": ["rule-a", "rule-b"]})
    eng = RiskEngine(config={}, session_factory=factory)
    with caplog.at_level("WARNING"):
        assert _run(eng._resolve_rule_id("price")) == "rule-a"
    assert any("同名多行" in r.message for r in caplog.records)


def test_persist_normalizes_unknown_strategy_id(monkeypatch: pytest.MonkeyPatch) -> None:
    factory = _FakeFactory(system_user_id="user-admin")
    eng = RiskEngine(config={}, session_factory=factory)
    captured: List[Dict[str, Any]] = []

    import shared.database.repositories.trading.risk.risk_event_repo as repo_mod

    class _Repo:
        def __init__(self, session: Any) -> None:
            self.session = session

        async def create(self, payload: Dict[str, Any]) -> None:
            captured.append(payload)

    monkeypatch.setattr(repo_mod, "RiskEventRepository", _Repo)
    _run(
        eng._persist_risk_event(
            {
                "rule_name": "liquidity",
                "rule_id": "rule-liq",
                "strategy_id": "unknown",  # signal_engine 的缺失回退值
                "user_id": "u1",
                "message": "degraded",
                "event_type": "risk.signal.violation.detected",
            }
        )
    )
    assert captured and captured[0]["strategy_id"] is None, "unknown 必须归一为 None，否则 FK 违反"


def test_persist_write_failure_is_warning(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    factory = _FakeFactory(system_user_id="user-admin")
    eng = RiskEngine(config={}, session_factory=factory)

    import shared.database.repositories.trading.risk.risk_event_repo as repo_mod

    class _Repo:
        def __init__(self, session: Any) -> None:
            pass

        async def create(self, payload: Dict[str, Any]) -> None:
            raise RuntimeError("insert violates foreign key constraint")

    monkeypatch.setattr(repo_mod, "RiskEventRepository", _Repo)
    with caplog.at_level("WARNING"):
        _run(
            eng._persist_risk_event(
                {
                    "rule_name": "liquidity",
                    "rule_id": "rule-liq",
                    "strategy_id": "s1",
                    "user_id": "u1",
                    "message": "x",
                }
            )
        )
    assert any("风险事件落库失败" in r.message and r.levelname == "WARNING" for r in caplog.records)


def test_check_signal_persists_violation_end_to_end(monkeypatch: pytest.MonkeyPatch) -> None:
    """M2（复审）：真跑 check_signal → _persist_risk_event，而不是只做源码断言。"""

    class _ViolRule:
        def get_name(self) -> str:
            return "liquidity"

        async def check_with_severity(self, data: Dict[str, Any]) -> Any:
            from modules.risk.rules.base_rule import RiskCheckResult

            return RiskCheckResult(passed=False, severity="error", message="流动性不足", action="block")

    factory = _FakeFactory({"liquidity": ["rule-liq"]}, system_user_id="user-admin")
    eng = RiskEngine(config={}, session_factory=factory)
    monkeypatch.setattr(eng, "get_enabled_rules", lambda: [_ViolRule()])

    captured: List[Dict[str, Any]] = []

    import shared.database.repositories.trading.risk.risk_event_repo as repo_mod

    class _Repo:
        def __init__(self, session: Any) -> None:
            pass

        async def create(self, payload: Dict[str, Any]) -> None:
            captured.append(payload)

    monkeypatch.setattr(repo_mod, "RiskEventRepository", _Repo)

    passed, msg = _run(eng.check_signal({"code": "510050.SH", "strategy_id": "s1"}))
    assert passed is False and "流动性" in msg
    assert captured, "check_signal 未把违规写库（接线断了）"
    assert captured[0]["rule_id"] == "rule-liq"
    assert captured[0]["user_id"] == "user-admin", "无 signal user_id 时应回退系统主体"
    assert captured[0]["strategy_id"] == "s1"
