# -*- coding: utf-8 -*-
"""T6-5（17 号 §8-9）组合调仓事件 —— 契约与接线测试。

钉住三件事：
1. **载荷契约**：8 个键齐全、全部可 JSON 序列化（不放 ORM/Decimal/NaN）；
2. **接线**：一次成功调仓恰好发 1 个 `PortfolioRebalanceEvent`，且**在 commit 之后**发；
3. **不承载控制流**：`put` 抛错 / 无事件引擎 / 无运行中成员 → 调仓照常，资金照常落地。
"""

import asyncio
import datetime
import json
from decimal import Decimal

import pytest

from modules.strategy.events.portfolio_events import PortfolioRebalanceEvent
from modules.strategy.services import composite_service as cs


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


# =============================================================================
# 事件类契约
# =============================================================================


def test_event_payload_has_all_contract_keys():
    event = PortfolioRebalanceEvent(
        composite_group_id="g1",
        trade_date="2026-11-27",
        regime=1,
        allocation={"a_def": 0.2, "a_atk": 0.8},
        account_total=100_000.0,
        capital_changes={"a_def": {"from": 0.0, "to": 20_000.0}},
        constraints={"level": "ok", "scale": 1.0},
    )

    assert event.data["composite_group_id"] == "g1"
    assert event.data["trade_date"] == "2026-11-27"
    assert event.data["regime"] == 1
    assert event.data["allocation"] == {"a_def": 0.2, "a_atk": 0.8}
    assert event.data["account_total"] == pytest.approx(100_000.0)
    assert event.data["capital_changes"] == {
        "a_def": {"from": 0.0, "to": 20_000.0}
    }
    assert event.data["constraints"] == {"level": "ok", "scale": 1.0}
    assert event.data["source"] == "composite_service"  # 事件发布方标识
    assert "rebalance_time" in event.data
    # 全部可 JSON 序列化（事件要跨线程/跨模块）
    json.dumps(event.data)


def test_event_type_is_portfolio_rebalanced():
    event = PortfolioRebalanceEvent(
        composite_group_id="g1", trade_date="2026-11-27", regime=0
    )

    assert event.event_type == "portfolio.rebalanced"
    assert event.data["allocation"] == {}
    assert event.data["capital_changes"] == {}
    assert event.data["constraints"] == {}


def test_event_source_is_coerced_to_str():
    """`source` 只作发布方标记：脏值不得让事件抛错。"""
    event = PortfolioRebalanceEvent(
        composite_group_id="g1", trade_date="d", regime=1, source=None
    )
    assert event.data["source"] == "composite_service"

    marked = PortfolioRebalanceEvent(
        composite_group_id="g1", trade_date="d", regime=1, source="manual_rebalance"
    )
    assert marked.data["source"] == "manual_rebalance"


def test_event_sanitizes_dirty_values():
    """脏值不得让事件抛错：Decimal/None/NaN/字符串一律转 float，失败按 0.0。"""
    event = PortfolioRebalanceEvent(
        composite_group_id="g1",
        trade_date="2026-11-27",
        regime="1",
        allocation={"a": Decimal("0.5"), "b": None, "c": float("nan"), "d": "bad"},
        account_total=Decimal("100000"),
        capital_changes={"a": {"from": None, "to": Decimal("1.5")}, "bad": "oops"},
    )

    assert event.data["regime"] == 1
    assert event.data["allocation"] == {"a": 0.5, "b": 0.0, "c": 0.0, "d": 0.0}
    assert event.data["account_total"] == pytest.approx(100_000.0)
    assert event.data["capital_changes"] == {"a": {"from": 0.0, "to": 1.5}}
    json.dumps(event.data)

    bad_regime = PortfolioRebalanceEvent(
        composite_group_id="g1", trade_date="x", regime="bad"
    )
    assert bad_regime.data["regime"] == 0


def test_event_is_exported_from_package():
    from modules.strategy.events import PortfolioRebalanceEvent as Exported

    assert Exported is PortfolioRebalanceEvent


# =============================================================================
# 接线：假 session / 记录型事件引擎
# =============================================================================


class _FakeResult:
    def __init__(self, rows=None):
        self._rows = rows or []

    def fetchall(self):
        return list(self._rows)

    def all(self):
        return list(self._rows)


class _FakeSession:
    """按语句文本分发；`order` 记录 commit 与事件发送的相对次序。"""

    def __init__(self, order=None, status_rows=None):
        self.calls = []
        self.order = order if order is not None else []
        self.status_rows = status_rows if status_rows is not None else [
            ("s_def", "running"),
            ("s_atk", "running"),
        ]

    async def execute(self, stmt, params=None):
        sql = str(stmt)
        self.calls.append((sql, params or {}))
        if "SELECT id, status FROM strategies" in sql:
            return _FakeResult(list(self.status_rows))
        return _FakeResult()

    async def commit(self):
        self.order.append("commit")

    async def rollback(self):
        self.order.append("rollback")


class _RecordingEventEngine:
    """真 `EventEngine.put` 是 `async def put(event) -> bool`（评审 F2）。

    - 假引擎必须同签名，否则「未 await」这个真缺陷会被假引擎掩盖；
    - `raise_on_put` 模拟「引擎未运行 → RuntimeError」；
    - `accept=False` 模拟「队列满 → 返回 False」。
    """

    def __init__(self, order=None, raise_on_put=False, accept=True):
        self.events = []
        self.order = order if order is not None else []
        self.raise_on_put = raise_on_put
        self.accept = accept

    async def put(self, event):
        self.order.append("put")
        if self.raise_on_put:
            raise RuntimeError("事件引擎未运行")
        if not self.accept:
            return False
        self.events.append(event)
        return True


class _RecordingExecService:
    calls = []
    fail_ids = set()

    def __init__(self, session):
        self.session = session

    async def update_allocated_capital(self, sid, target, user_id="", internal=False, commit=True):
        if sid in _RecordingExecService.fail_ids:
            return {
                "success": False,
                "error": "开发环境只读",
                "error_code": 1013,
            }
        _RecordingExecService.calls.append((sid, target))
        return {"success": True, "new_capital": target}


_BASE_CFG = {
    "REGIME_BASE_ALLOCATION": {
        "0": {"a_def": 0.9, "a_atk": 0.1},
        "1": {"a_def": 0.2, "a_atk": 0.8},
        "2": {"a_def": 0.0, "a_atk": 1.0},
    }
}


def _make_service(monkeypatch, *, event_engine=None, order=None, status_rows=None,
                  allocated=0.0, total_allocated=100_000.0):
    from modules.strategy.services import execution_service as ex

    order = order if order is not None else []
    svc = object.__new__(cs.CompositeService)
    svc.session = _FakeSession(order=order, status_rows=status_rows)
    svc.strategy_manager = None
    svc.event_engine = event_engine
    _RecordingExecService.calls = []
    _RecordingExecService.fail_ids = set()
    monkeypatch.setattr(ex, "ExecutionService", _RecordingExecService)

    group = {
        "id": "g1",
        "status": "active",
        "account_id": None,
        "strategy_ids": [
            {"strategy_id": "s_def", "allocator_id": "a_def"},
            {"strategy_id": "s_atk", "allocator_id": "a_atk"},
        ],
        "allocator_config": dict(_BASE_CFG),
    }

    async def _get_group(_gid):
        return group

    async def _regime():
        return 1

    async def _total(_aid):
        return 0.0

    async def _total_allocated_fn(_members):
        return total_allocated

    async def _allocated_fn(_sid):
        return allocated

    async def _holdings(_members, _account_id=None):
        return {}

    async def _navs(_gid, limit=250):
        return []

    svc.get_group = _get_group
    svc._compute_regime = _regime
    svc._get_account_total = _total
    svc._get_total_allocated = _total_allocated_fn
    svc._get_strategy_allocated = _allocated_fn
    svc._holdings_by_strategy = _holdings
    svc._nav_series = _navs
    return svc


# =============================================================================
# AC-7：正常调仓 → 恰好 1 个事件，载荷来自本次结果
# =============================================================================


def test_rebalance_emits_single_event(monkeypatch):
    engine = _RecordingEventEngine()
    svc = _make_service(monkeypatch, event_engine=engine)

    result = _run(svc._rebalance_one_group("g1"))

    assert len(engine.events) == 1
    event = engine.events[0]
    assert isinstance(event, PortfolioRebalanceEvent)
    assert event.data["composite_group_id"] == "g1"
    assert event.data["regime"] == 1
    # 评审 F13：不钉 trade_date 会让「硬编码 1970」的变异存活
    assert event.data["trade_date"] == datetime.date.today().isoformat()
    assert event.data["allocation"] == pytest.approx(result["allocation"])
    assert event.data["account_total"] == pytest.approx(result["account_total"])
    assert event.data["constraints"] == result["constraints"]
    # capital_changes 里出现过的腿，事件里都要有 from/to
    for item in result["capital_changes"]:
        leg = item["allocator_id"]
        assert event.data["capital_changes"][leg] == {
            "from": pytest.approx(item["old_capital"]),
            "to": pytest.approx(item["new_capital"]),
        }


def test_event_is_emitted_after_commit(monkeypatch):
    order = []
    engine = _RecordingEventEngine(order=order)
    svc = _make_service(monkeypatch, event_engine=engine, order=order)

    _run(svc._rebalance_one_group("g1"))

    assert order[-2:] == ["commit", "put"], f"事件必须在 commit 之后发出：{order}"


# =============================================================================
# AC-8：事件失败不影响调仓
# =============================================================================


def test_event_put_failure_does_not_break_rebalance(monkeypatch, caplog):
    engine = _RecordingEventEngine(raise_on_put=True)
    svc = _make_service(monkeypatch, event_engine=engine)

    result = _run(svc._rebalance_one_group("g1"))

    assert result["allocation"] == pytest.approx({"a_def": 0.2, "a_atk": 0.8})
    assert _RecordingExecService.calls, "资金必须照常落地"
    assert any("调仓事件发送失败" in rec.message for rec in caplog.records)


# =============================================================================
# AC-9：无事件引擎 / 无运行中成员
# =============================================================================


def test_no_event_engine_is_silent(monkeypatch, caplog):
    svc = _make_service(monkeypatch, event_engine=None)

    with caplog.at_level("WARNING"):
        result = _run(svc._rebalance_one_group("g1"))

    assert result["allocation"] == pytest.approx({"a_def": 0.2, "a_atk": 0.8})
    assert _RecordingExecService.calls
    # 评审 F13：静默必须真的静默（不能靠"结果对"混过去；变异 GM13 因此存活过）
    assert [r for r in caplog.records if "组合事件" in r.message] == []


def test_event_put_queue_full_warns(monkeypatch, caplog):
    """评审 F2：真引擎队列满返回 False —— 必须留一条 WARNING，不能静默丢。"""
    engine = _RecordingEventEngine(accept=False)
    svc = _make_service(monkeypatch, event_engine=engine)

    with caplog.at_level("WARNING"):
        result = _run(svc._rebalance_one_group("g1"))

    assert engine.events == []
    assert result["allocation"] == pytest.approx({"a_def": 0.2, "a_atk": 0.8})
    assert any("队列满" in rec.message for rec in caplog.records)


def test_event_put_not_running_engine_is_swallowed(monkeypatch, caplog):
    """评审 F2：真引擎未运行时 `await put` 抛 RuntimeError → 必须被吞成 WARNING。

    这条用例替代不了「真引擎端到端」，但它钉住了真异常源（RuntimeError 来自 await 处）。
    """
    engine = _RecordingEventEngine(raise_on_put=True)
    svc = _make_service(monkeypatch, event_engine=engine)

    with caplog.at_level("WARNING"):
        result = _run(svc._rebalance_one_group("g1"))

    assert result["allocation"] == pytest.approx({"a_def": 0.2, "a_atk": 0.8})
    assert _RecordingExecService.calls, "资金必须照常落地"
    assert any("事件引擎未运行" in rec.message for rec in caplog.records)


# =============================================================================
# AC-7b（评审 F1）：生产装配路径必须注入 event_engine
# =============================================================================


def test_module_factory_injects_event_engine():
    """日终任务（`_task_rebalance`）构造 CompositeService 的唯一入口。"""
    from modules.strategy import _build_composite_service

    engine = object()
    svc = _build_composite_service(None, None, engine)

    assert svc.event_engine is engine


def test_router_service_injects_event_engine(monkeypatch):
    """API 手动 rebalance 路径（`composite_router._get_service`）。"""
    import importlib
    from types import SimpleNamespace

    # 注意：`from api.routers import composite_router` 拿到的是 APIRouter 对象
    # （包 __init__ 里 re-export 了 router），必须 importlib 取真模块。
    cr = importlib.import_module("api.routers.composite_router")

    fake_engine = SimpleNamespace(event_engine="EV")

    def _fake_get_module_engine(name):
        assert name == "strategy_manager"
        return "MGR"

    fake_engine.get_module_engine = _fake_get_module_engine
    monkeypatch.setattr(cr, "_get_main_engine", lambda: fake_engine)

    svc = cr._get_service(object())

    assert svc.event_engine == "EV"
    assert svc.strategy_manager == "MGR"


def test_no_running_members_emits_no_event(monkeypatch):
    engine = _RecordingEventEngine()
    svc = _make_service(
        monkeypatch,
        event_engine=engine,
        status_rows=[("s_def", "stopped"), ("s_atk", "stopped")],
    )

    result = _run(svc._rebalance_one_group("g1"))

    assert engine.events == []
    assert result["allocation"] == {}


def test_event_payload_is_json_serializable_end_to_end(monkeypatch):
    engine = _RecordingEventEngine()
    svc = _make_service(monkeypatch, event_engine=engine)

    _run(svc._rebalance_one_group("g1"))

    payload = dict(engine.events[0].data)
    encoded = json.dumps(payload)
    assert "g1" in encoded
    assert isinstance(payload["rebalance_time"], str)
    datetime.datetime.fromisoformat(payload["rebalance_time"])


# =============================================================================
# AC-7c（二轮评审 N1）：日终任务必须真的把 event_engine 传进工厂
# =============================================================================


def test_daily_task_passes_event_engine_to_factory(monkeypatch):
    """驱动 `run_composite_rebalance_task`，断言引擎原样到达工厂。"""
    import modules.strategy as strategy_module

    engine = object()
    calls = []

    class _Svc:
        async def run_daily_rebalance(self):
            return {"processed": 2}

    class _Ctx:
        async def __aenter__(self):
            return object()

        async def __aexit__(self, *exc):
            return False

    class _SM:
        def get_session(self):
            return _Ctx()

    class _MainEngine:
        async def get_module_engine(self, name):
            assert name == "strategy_manager"
            return "MGR"

    def _fake_factory(session, strategy_manager, event_engine=None):
        calls.append(event_engine)
        return _Svc()

    monkeypatch.setattr(strategy_module, "_build_composite_service", _fake_factory)
    monkeypatch.setattr("shared.database.session.get_session_manager", lambda: _SM())

    _run(
        strategy_module.run_composite_rebalance_task(
            None, main_engine=_MainEngine(), event_engine=engine
        )
    )

    assert calls == [engine], "日终任务必须把真的事件引擎传进工厂"


def test_daily_task_degrades_without_raising(monkeypatch, caplog):
    """工厂抛错 → 只告警（日终任务非致命）。"""
    import modules.strategy as strategy_module

    class _Ctx:
        async def __aenter__(self):
            return object()

        async def __aexit__(self, *exc):
            return False

    class _SM:
        def get_session(self):
            return _Ctx()

    class _MainEngine:
        async def get_module_engine(self, name):
            return "MGR"

    def _boom(session, strategy_manager, event_engine=None):
        raise RuntimeError("db down")

    monkeypatch.setattr(strategy_module, "_build_composite_service", _boom)
    monkeypatch.setattr("shared.database.session.get_session_manager", lambda: _SM())

    _run(
        strategy_module.run_composite_rebalance_task(
            None, main_engine=_MainEngine(), event_engine=object()
        )
    )

    assert any("组合每日 rebalance 失败" in rec.getMessage() for rec in caplog.records)


def test_daily_task_event_engine_is_required_keyword():
    """注册处漏传 `event_engine` 必须响铃（TypeError），不能静默降级。"""
    import inspect

    import modules.strategy as strategy_module

    params = inspect.signature(
        strategy_module.run_composite_rebalance_task
    ).parameters
    assert params["event_engine"].kind is inspect.Parameter.KEYWORD_ONLY
    assert params["event_engine"].default is inspect.Parameter.empty
    assert params["main_engine"].kind is inspect.Parameter.KEYWORD_ONLY
    assert params["main_engine"].default is inspect.Parameter.empty


def test_daily_task_registration_binds_event_engine():
    """结构性断言：注册处（`initialize` 内）确实绑定了 event_engine。

    说明：`initialize()` 需要完整引擎栈，无法在单测里真跑；此处只能做源码级断言。
    真正的行为覆盖在 `test_daily_task_passes_event_engine_to_factory`（函数体）与
    `test_daily_task_event_engine_is_required_keyword`（漏传必响铃）上。
    """
    import inspect

    import modules.strategy as strategy_module

    src = inspect.getsource(strategy_module.initialize)
    assert "run_composite_rebalance_task," in src
    assert "event_engine=event_engine," in src
    # 三轮评审 R1：光看两段文本杀不掉「注册行被换成别的任务」或「整行删除」，
    # 必须钉住「composite_rebalance 这个名字绑的确实是 _task_rebalance」。
    assert (
        'register_daily_task("composite_rebalance", _task_rebalance' in src
    ), "composite_rebalance 任务必须注册 _task_rebalance"


# =============================================================================
# S5 复审（2026-12-02）：资金写入失败必须中止整组，不得「资本没写、组状态已改」
# =============================================================================


def test_rebalance_aborts_when_capital_write_fails(monkeypatch):
    engine = _RecordingEventEngine()
    svc = _make_service(monkeypatch, event_engine=engine)
    _RecordingExecService.fail_ids = {"s_atk"}

    result = _run(svc._rebalance_one_group("g1"))

    assert result["success"] is False
    assert result["failed_capital_writes"][0]["strategy_id"] == "s_atk"
    assert not any("UPDATE composite_groups" in sql for sql, _ in svc.session.calls)
    assert "commit" not in svc.session.order
    assert engine.events == []

def test_public_rebalance_propagates_failure(monkeypatch):
    """S5 复审三轮：手动 rebalance 包装不得把 success=False 洗成「完成」。"""
    svc = _make_service(monkeypatch)
    _RecordingExecService.fail_ids = {"s_def"}

    out = _run(svc.rebalance("g1"))

    assert out["success"] is False
    assert out["failed_capital_writes"]


def test_daily_rebalance_marks_failed(monkeypatch):
    """S5 复审三轮：日终任务必须按 success 标 failed，不能一律 success。"""
    svc = _make_service(monkeypatch, event_engine=_RecordingEventEngine())
    _RecordingExecService.fail_ids = {"s_atk"}

    async def _groups():
        return [{"id": "g1", "status": "active", "account_id": None}]

    svc.list_groups = _groups
    out = _run(svc.run_daily_rebalance())

    assert out["failed"] == 1
    assert out["results"][0]["status"] == "failed"

class _SnapSession:
    """记录 flush 与查询顺序的最小 session。"""

    def __init__(self):
        self.order = []

    async def flush(self):
        self.order.append("flush")

    async def execute(self, stmt, params=None):
        self.order.append(str(stmt).strip().split()[0].upper())

        class _R:
            def first(self):
                return (0,)

            def fetchall(self):
                return []

        return _R()


def test_nav_snapshot_flushes_pending_capital(monkeypatch):
    """S5 复审四轮发现 1：commit=False 的 pending 资本必须先 flush，快照才读到新值。"""
    svc = object.__new__(cs.CompositeService)
    svc.session = _SnapSession()

    async def _alloc(_sid):
        return 123.0

    svc._get_strategy_allocated = _alloc
    group = {"id": "g1", "strategy_ids": [{"strategy_id": "s1", "allocator_id": "a1"}]}

    err = _run(svc._write_nav_snapshot(group, 100_000.0, 1, {"a1": 1.0}))

    assert err is None
    assert svc.session.order[0] == "flush"


def test_rebalance_router_maps_abort_to_409(monkeypatch):
    """S5 复审四轮发现 1：调仓中止不得回 200「完成」。"""
    from fastapi import HTTPException

    import importlib

    cr = importlib.import_module("api.routers.composite_router")

    class _Svc:
        async def rebalance(self, group_id):
            return {"success": False, "error": "部分策略资金写入失败，已中止组合状态更新"}

    monkeypatch.setattr(cr, "_get_service", lambda _db: _Svc())

    with pytest.raises(HTTPException) as ei:
        _run(cr.rebalance_composite(
            request=type("R", (), {"composite_group_id": "g1"})(),
            current_user={"id": "u1"},
            db=None,
        ))
    assert ei.value.status_code == 409

def test_rebalance_payload_carries_snapshot_error(monkeypatch):
    """S5 复审四轮建议 1：手动 rebalance 也要能看到快照失败。"""
    svc = object.__new__(cs.CompositeService)

    async def _group(_gid):
        return {"success": True, "regime": 1, "allocation": {}, "snapshot_error": "disk full"}

    async def _get(_gid):
        return {"current_allocation": {}}

    svc._rebalance_one_group = _group
    svc.get_group = _get

    payload = _run(svc.rebalance("g1"))

    assert payload["snapshot_error"] == "disk full"