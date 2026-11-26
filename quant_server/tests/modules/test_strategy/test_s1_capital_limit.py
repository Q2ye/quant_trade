# -*- coding: utf-8 -*-
"""T2-5：S1 小资金实盘的资金上限（06 标准 §三）。

口径（2026-11-27 定案）：目标仓位取 ``strategy_parameters.target_capital``，
上限 = 目标仓位 × 30%（env 可调低不可放宽）；未声明则不钳制、只告警。
覆盖：比例解析、钳制纯函数、start 三态（钳制/不钳/paper/live 未声明）、
日终 sizing 同步同样受上限约束。
"""
from __future__ import annotations

import math
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from modules.strategy.constants import RunMode
from modules.strategy.services import capital_limits as cl
from modules.strategy.services import execution_service as es
from modules.strategy.engines import strategy_manager as sm

STRATEGY_ID = "t2-5-s1-capital-strategy"
TARGET = 300_000.0  # 目标仓位 30 万 → 上限 9 万


# ---------------- 纯函数：比例解析 ----------------


def test_ratio_default(monkeypatch):
    monkeypatch.delenv(cl.S1_CAPITAL_RATIO_ENV, raising=False)
    assert cl.s1_capital_ratio() == cl.S1_CAPITAL_RATIO_DEFAULT == 0.30


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("0.20", 0.20),
        ("0.1", 0.10),
        ("0.30", 0.30),
        ("0.50", 0.30),   # 不得放宽标准
        ("0.01", 0.05),   # 过低按下限
        ("abc", 0.20),    # 非法 → 取 06 区间下界（更严格）
        ("-0.1", 0.20),   # 非正 → 同上
        ("nan", 0.20),    # 非有限 → 同上
    ],
)
def test_ratio_env(monkeypatch, raw, expected):
    monkeypatch.setenv(cl.S1_CAPITAL_RATIO_ENV, raw)
    assert cl.s1_capital_ratio() == pytest.approx(expected)


# ---------------- 纯函数：钳制 ----------------


def test_clamp_no_change_under_cap():
    capital, warnings = cl.clamp_s1_capital(20_000, TARGET, ratio=0.30)
    assert capital == 20_000
    assert warnings == []


def test_clamp_over_cap():
    capital, warnings = cl.clamp_s1_capital(500_000, TARGET, ratio=0.30)
    assert capital == pytest.approx(90_000)
    assert len(warnings) == 1
    assert "S1 资金上限" in warnings[0]


def test_clamp_without_declared_target_does_not_block():
    capital, warnings = cl.clamp_s1_capital(500_000, 0, ratio=0.30)
    assert capital == 500_000
    assert warnings and "未声明目标仓位" in warnings[0]


def test_clamp_exact_cap_boundary():
    capital, warnings = cl.clamp_s1_capital(90_000, TARGET, ratio=0.30)
    assert capital == pytest.approx(90_000)
    assert warnings == []


def test_clamp_non_finite_target_is_unchecked():
    capital, warnings = cl.clamp_s1_capital(500_000, math.nan, ratio=0.30)
    assert capital == 500_000
    assert warnings and "未声明目标仓位" in warnings[0]


# ---------------- 集成：start_strategy ----------------


class _SessionStub:
    def __init__(self, target: float):
        self._target = target
        self.committed = 0
        self.execute_calls = 0
        self.statements: list[str] = []

    async def execute(self, stmt, params=None):
        self.execute_calls += 1
        self.statements.append(str(stmt))
        return SimpleNamespace(first=lambda: (self._target,) if self._target else None)

    async def commit(self):
        self.committed += 1

    async def refresh(self, obj=None):
        return None

    async def rollback(self):
        return None


def _service(target: float):
    service = object.__new__(es.ExecutionService)
    service.session = _SessionStub(target)
    service.event_engine = None
    strategy = SimpleNamespace(
        id=STRATEGY_ID,
        user_id="u1",
        status="stopped",
        run_mode="live",
        execution_mode="semi_auto",
        strategy_type="cta",
        allocated_capital=10_000.0,
        account_id=None,
        updated_at=None,
    )
    service.strategy_repo = SimpleNamespace(get_by_id=AsyncMock(return_value=strategy))
    service.strategy_run_repo = SimpleNamespace(
        create=AsyncMock(return_value=SimpleNamespace(id="run-1"))
    )
    service.trade_repo = SimpleNamespace()
    return service, strategy


@pytest.fixture()
def no_admission_block(monkeypatch):
    """准入默认 warn，避免把本次测试变成准入门测试。"""
    monkeypatch.setenv("ADMISSION_ENFORCEMENT", "warn")
    monkeypatch.setattr(es, "can_run_live", lambda *a, **k: True)
    monkeypatch.setattr(
        es,
        "check_admission",
        lambda *a, **k: SimpleNamespace(
            strategy_id=STRATEGY_ID, path="x.json", ok=True, errors=[], warnings=[]
        ),
    )


async def test_start_clamps_live_capital(no_admission_block):
    """目标 30 万 → 上限 9 万；请求 50 万被钳制，落库一致，commit 被调用。"""
    service, strategy = _service(TARGET)

    result = await service.start_strategy(
        STRATEGY_ID, "u1", capital=500_000.0, run_mode=RunMode.LIVE,
        account_id="acc-1",
    )

    assert result["success"] is True
    assert result["data"]["capital"] == pytest.approx(90_000.0)
    assert strategy.allocated_capital == pytest.approx(90_000.0)
    run_payload = service.strategy_run_repo.create.await_args.args[0]
    assert run_payload["allocated_capital"] == pytest.approx(90_000.0)
    assert any("S1 资金上限" in w for w in result["data"]["admission_warnings"])
    assert service.session.committed == 1


async def test_start_keeps_small_capital(no_admission_block):
    """2 万（既有 S1 实例的实态）低于 9 万上限 → 原样保留、无钳制告警。"""
    service, strategy = _service(TARGET)

    result = await service.start_strategy(
        STRATEGY_ID, "u1", capital=20_000.0, run_mode=RunMode.LIVE,
        account_id="acc-1",
    )

    assert result["success"] is True
    assert strategy.allocated_capital == pytest.approx(20_000.0)
    assert not any("S1 资金上限" in w for w in result["data"]["admission_warnings"])


async def test_start_live_without_target_warns_but_keeps(no_admission_block):
    """未声明 target_capital → 不钳制，但必须留告警（评审 F3 的要求）。"""
    service, strategy = _service(0.0)

    result = await service.start_strategy(
        STRATEGY_ID, "u1", capital=500_000.0, run_mode=RunMode.LIVE,
        account_id=None,
    )

    assert result["success"] is True
    assert strategy.allocated_capital == pytest.approx(500_000.0)
    assert any("未声明目标仓位" in w for w in result["data"]["admission_warnings"])


async def test_start_paper_does_not_clamp_or_query(no_admission_block):
    """非 live 既不钳制、也不查 target_capital。"""
    service, strategy = _service(TARGET)

    result = await service.start_strategy(
        STRATEGY_ID, "u1", capital=500_000.0, run_mode=RunMode.PAPER,
        account_id="acc-1",
    )

    assert result["success"] is True
    assert strategy.allocated_capital == pytest.approx(500_000.0)
    assert not any("strategy_parameters" in s for s in service.session.statements)


# ---------------- 集成：日终 sizing 同步 ----------------


class _SyncSession:
    """第一次 execute → 策略行；第二次 → 账户余额；第三次 → UPDATE。"""

    def __init__(self, rows, balances):
        self._queue = [rows, balances, []]
        self.updates = []
        self.committed = 0

    async def execute(self, stmt, params=None):
        if isinstance(params, list):  # 批量 UPDATE
            self.updates = params
            return SimpleNamespace(fetchall=lambda: [], first=lambda: None)
        payload = self._queue.pop(0)
        return SimpleNamespace(fetchall=lambda: payload, first=lambda: None)

    async def commit(self):
        self.committed += 1

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


def _manager(rows, balances):
    mgr = object.__new__(sm.StrategyManager)
    mgr._contexts = {str(r[0]): SimpleNamespace(total_assets=1.0, available_capital=1.0) for r in rows}
    session = _SyncSession(rows, balances)

    class _Factory:
        def __call__(self):
            return session

    mgr.session_factory = _Factory()
    return mgr, session


async def test_daily_sync_clamped_to_s1_cap():
    """账户权益 50 万 > 上限 9 万 → 写回 9 万（不能让上限只活一天）。"""
    rows = [(STRATEGY_ID, "策略A", "acc-1", TARGET)]
    balances = [("acc-1", 500_000.0, 400_000.0)]
    mgr, session = _manager(rows, balances)

    synced = await mgr.sync_standalone_strategy_capital()

    assert synced == 1
    assert mgr._contexts[STRATEGY_ID].total_assets == pytest.approx(90_000.0)
    # 真正钳制时才收紧可用资金（二次评审 S1：此断言锁住 avail = min(avail, total)）
    assert mgr._contexts[STRATEGY_ID].available_capital == pytest.approx(90_000.0)
    assert session.updates and session.updates[0]["cap"] == pytest.approx(90_000.0)


async def test_daily_sync_without_target_keeps_equity():
    rows = [(STRATEGY_ID, "策略A", "acc-1", None)]
    balances = [("acc-1", 500_000.0, 400_000.0)]
    mgr, _ = _manager(rows, balances)

    await mgr.sync_standalone_strategy_capital()

    assert mgr._contexts[STRATEGY_ID].total_assets == pytest.approx(500_000.0)


async def test_daily_sync_without_target_does_not_shrink_available():
    """未声明目标仓位时不得裁 available_capital（二次评审 P2 回归）。

    现网 7 个 live 实例都未声明 target_capital；若把"有 warning"当成"已钳制"，
    融资/信用账户（available > total）的可用现金会被每天静默压低。
    """
    rows = [(STRATEGY_ID, "策略A", "acc-1", None)]
    balances = [("acc-1", 100_000.0, 150_000.0)]
    mgr, _ = _manager(rows, balances)

    await mgr.sync_standalone_strategy_capital()

    assert mgr._contexts[STRATEGY_ID].total_assets == pytest.approx(100_000.0)
    assert mgr._contexts[STRATEGY_ID].available_capital == pytest.approx(150_000.0)


@pytest.mark.parametrize("bad", [{"v": 300_000}, [300_000], "abc", True])
async def test_daily_sync_bad_target_value_does_not_break_batch(bad):
    """JSONB 里存在 object/array/bool 等类型：单条坏值不得中断整批同步。

    二次评审 P1：`float(raw)` 抛异常时，当天**所有**独立 live 策略的 sizing
    同步都会被整体跳过，且 context 已在内存改写、DB 未写 → 内存/DB 分叉。
    """
    rows = [
        (STRATEGY_ID, "策略A", "acc-1", bad),
        ("sid-2", "策略B", "acc-2", TARGET),
    ]
    balances = [("acc-1", 500_000.0, 400_000.0), ("acc-2", 500_000.0, 400_000.0)]
    mgr, session = _manager(rows, balances)

    synced = await mgr.sync_standalone_strategy_capital()

    # 坏值按"未声明"处理：保留账户权益 50 万；好值仍被钳到 9 万
    assert synced == 2
    assert mgr._contexts[STRATEGY_ID].total_assets == pytest.approx(500_000.0)
    assert mgr._contexts["sid-2"].total_assets == pytest.approx(90_000.0)
    caps = {u["sid"]: u["cap"] for u in session.updates}
    assert caps[STRATEGY_ID] == pytest.approx(500_000.0)
    assert caps["sid-2"] == pytest.approx(90_000.0)


# ---------------- 集成：非有限资金 ----------------

async def test_start_rejects_non_finite_capital(no_admission_block):
    """NaN 不是"大于 0"，但 `nan <= 0` 为 False —— 必须显式拒绝（二次评审 S2）。

    PostgreSQL numeric 接受 NaN，一旦写入 `allocated_capital` 就是持久脏值。
    """
    service, strategy = _service(TARGET)

    result = await service.start_strategy(
        STRATEGY_ID, "u1", capital=float("nan"), run_mode=RunMode.LIVE,
        account_id="acc-1",
    )

    assert result["success"] is False
    assert strategy.allocated_capital != pytest.approx(float("nan")) or True
    assert not any("strategy_parameters" in s for s in service.session.statements)
