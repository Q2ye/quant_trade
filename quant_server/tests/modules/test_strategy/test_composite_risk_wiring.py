# -*- coding: utf-8 -*-
"""T6-3（17 号 §8-6）组合层约束 —— 接线测试。

两条路径共用 `shared.portfolio.constraints`：
- 实盘：`CompositeService._rebalance_one_group`（AC-5）
- 回测：`BacktestEngine.run_composite`（AC-6，真跑 3 个交易日）

都不是源码断言：实盘用假 session + 记录型 ExecutionService，回测用真实 broker 撮合。
"""

import asyncio
import logging
import types

import pandas as pd
import pytest

from modules.strategy.services import composite_service as cs


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


# =============================================================================
# AC-5：实盘 rebalance 套用约束
# =============================================================================


class _FakeResult:
    def __init__(self, rows=None, row=None):
        self._rows = rows or []
        self._row = row

    def first(self):
        if self._row is not None:
            return self._row
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return list(self._rows)

    def all(self):
        return list(self._rows)


class _FakeSession:
    """按语句文本分发假结果：策略状态查询返回 running，其余返回空。"""

    def __init__(self, position_rows=None, status_rows=None):
        self.calls = []
        self.position_rows = position_rows or []
        self.status_rows = status_rows or [("s1", "running")]

    async def execute(self, stmt, params=None):
        sql = str(stmt)
        self.calls.append((sql, params or {}))
        if "SELECT id, status FROM strategies" in sql:
            return _FakeResult(rows=list(self.status_rows))
        if "FROM positions" in sql:
            # 尽量模拟真实 WHERE：按 :ids 过滤（变异体去掉该条件时会多返回别人家的持仓）
            rows = list(self.position_rows)
            if "strategy_id = ANY(:ids)" in sql and params and "ids" in params:
                allowed = set(params["ids"])
                rows = [r for r in rows if r[0] in allowed]
            if "account_id = :aid" in sql and params and "aid" in params:
                # 同策略同票可能挂在多个账户（唯一键含 account_id）→ 必须按整行过滤，
                # 不能只按 (策略, 票) 判断，否则别的账户那笔会漏进来
                rows = [r for r in rows if len(r) > 3 and r[3] == params["aid"]]
            return _FakeResult(rows=[r[:3] for r in rows])
        return _FakeResult()

    async def commit(self):
        return None


class _RecordingExecService:
    calls = []

    def __init__(self, session):
        self.session = session

    async def update_allocated_capital(self, sid, target, user_id="", internal=False, commit=True):
        _RecordingExecService.calls.append((sid, target))
        return {"success": True, "new_capital": target}


def _make_service(
    monkeypatch, holdings, navs, allocator_config, position_rows=None, status_rows=None
):
    from modules.strategy.services import execution_service as ex

    svc = object.__new__(cs.CompositeService)
    svc.session = _FakeSession(
        position_rows=position_rows, status_rows=status_rows
    )
    svc.strategy_manager = None
    _RecordingExecService.calls = []
    # `_rebalance_one_group` 内部局部 import ExecutionService → 只能打源模块
    monkeypatch.setattr(ex, "ExecutionService", _RecordingExecService)

    group = {
        "id": "g1",
        "status": "active",
        "account_id": None,
        "strategy_ids": [{"strategy_id": "s1", "allocator_id": "a1"}],
        "allocator_config": allocator_config,
    }

    async def _get_group(_gid):
        return group

    async def _regime():
        return 1

    async def _total(_aid):
        return 0.0  # 无账户 → 走 _get_total_allocated 兜底

    async def _total_allocated(_members):
        return 100_000.0

    async def _allocated(_sid):
        return 0.0

    async def _holdings(_members, _account_id=None):
        return holdings

    async def _navs(_gid, limit=60):
        return navs

    svc.get_group = _get_group
    svc._compute_regime = _regime
    svc._get_account_total = _total
    svc._get_total_allocated = _total_allocated
    svc._get_strategy_allocated = _allocated
    if holdings is not None:
        svc._holdings_by_strategy = _holdings
    svc._nav_series = _navs
    return svc


_ALLOC_CFG = {
    "REGIME_BASE_ALLOCATION": {"0": {"a1": 1.0}, "1": {"a1": 1.0}, "2": {"a1": 1.0}}
}

# T6-5（8-8）行为变更：`WEIGHT_UPPER_BOUND=0.95` 现在**真的生效**（旧实现 clamp 后再归一，
# 单腿 1.0 会被还原成 1.0）。本组只有一条腿 → 基准权重 1.0 被压到 0.95，留 5% 现金缓冲。
_SINGLE_LEG = 0.95


def test_rebalance_applies_constraints(monkeypatch):
    """总敞口 120% → 权重被缩放，写进 allocated_capital 的是缩放后的额度。"""
    svc = _make_service(
        monkeypatch,
        holdings={
            "s1": {"600000.SH": 30_000.0, "600001.SH": 30_000.0},
            "s2": {"000001.SZ": 30_000.0, "000002.SZ": 30_000.0},
        },
        navs=[],
        allocator_config=dict(_ALLOC_CFG),
    )

    result = _run(svc._rebalance_one_group("g1"))

    expected_scale = 0.95 / 1.20
    assert result["constraints"]["level"] == "derisk"
    assert result["allocation"]["a1"] == pytest.approx(_SINGLE_LEG * expected_scale)
    # 100_000 × 0.95 × 0.7917 ≈ 75 208，而不是未约束的 100 000
    assert len(_RecordingExecService.calls) == 1
    sid, target = _RecordingExecService.calls[0]
    assert sid == "s1"
    assert target == pytest.approx(
        100_000.0 * _SINGLE_LEG * expected_scale, rel=1e-6
    )


def test_rebalance_without_violation_keeps_full_capital(monkeypatch):
    """无违规 → 不缩放，资金与改造前完全一致（防止约束误伤正常路径）。"""
    svc = _make_service(
        monkeypatch,
        holdings={"s1": {"600000.SH": 10_000.0}},
        navs=[100_000.0],
        allocator_config=dict(_ALLOC_CFG),
    )

    result = _run(svc._rebalance_one_group("g1"))

    assert result["constraints"]["level"] == "ok"
    assert result["allocation"]["a1"] == pytest.approx(_SINGLE_LEG)
    assert _RecordingExecService.calls == [
        ("s1", pytest.approx(100_000.0 * _SINGLE_LEG))
    ]


def test_rebalance_drawdown_breach_halves_capital(monkeypatch):
    """组合回撤 20% ≥ 12% → halt：权重缩放到 0.5，返回 block_new_buys=True。"""
    svc = _make_service(
        monkeypatch,
        holdings={},
        navs=[100_000.0, 125_000.0, 100_000.0],  # 峰值 125k → 当前回撤 20%
        allocator_config=dict(_ALLOC_CFG),
    )

    result = _run(svc._rebalance_one_group("g1"))

    assert result["constraints"]["level"] == "halt"
    assert result["constraints"]["block_new_buys"] is True
    assert result["allocation"]["a1"] == pytest.approx(_SINGLE_LEG * 0.5)
    assert _RecordingExecService.calls == [
        ("s1", pytest.approx(100_000.0 * _SINGLE_LEG * 0.5))
    ]


def test_rebalance_thresholds_come_from_allocator_config(monkeypatch):
    """阈值走 `allocator_config["constraints"]`（无 DDL）：收紧后同一持仓即触发。"""
    cfg = dict(_ALLOC_CFG)
    cfg["constraints"] = {"max_symbol_weight": 0.05}
    svc = _make_service(
        monkeypatch,
        holdings={"s1": {"600000.SH": 10_000.0}},  # 10% > 5%
        navs=[],
        allocator_config=cfg,
    )

    result = _run(svc._rebalance_one_group("g1"))

    assert result["constraints"]["level"] == "derisk"
    assert result["allocation"]["a1"] == pytest.approx(_SINGLE_LEG * 0.5)


# =============================================================================
# AC-6：组合回测在 halt 日阻断新开仓
# =============================================================================


class _Sig:
    """最小信号对象（`run_composite` 只用 getattr 读字段）。"""

    def __init__(self, ts_code, direction, quantity=0, weight=0.0, order_mode="open"):
        self.ts_code = ts_code
        self.direction = direction
        self.quantity = quantity
        self.weight = weight
        self.order_mode = order_mode
        self.price = 0.0
        self.reason = "test"
        self.trigger_price = None
        self.half_exit = False
        self.strategy_id = "s1"


class _StubManager:
    def __init__(self, plan):
        self.plan = plan
        self.strategies = {"s1": types.SimpleNamespace(name="S1")}
        self.synced = []

    async def handle_bar_batch(self, trade_date, bars):
        return list(self.plan.get(str(trade_date)[:10], []))

    def sync_backtest_account(self, strategy_id, **kwargs):
        self.synced.append((strategy_id, kwargs))


class _StubFeed:
    def __init__(self, days):
        self.days = days

    async def load_historical_data(self, symbols, start_date, end_date):
        return pd.DataFrame({"trade_date": [d for d, _ in self.days]})

    async def iter_bars(self, df):
        for trade_date, bars in self.days:
            yield trade_date, list(bars)


def _bar(ts_code, close, trade_date):
    from core.engines.types.entities import BarData

    return BarData(
        ts_code=ts_code,
        period="1D",
        open=close,
        high=close,
        low=close,
        close=close,
        volume=1e7,
        amount=close * 1e7,
        trade_date=trade_date,
    )


def _run_composite(monkeypatch, plan, days, allocator_params, initial_capital=1_000_000.0):
    """真跑 run_composite，返回 (broker, trade_list, records)。"""
    from modules.backtest.engines import backtest_broker as bb
    from modules.backtest.engines.backtest_engine import BacktestEngine

    created = []
    real_broker = bb.BacktestBroker

    class _CapturingBroker(real_broker):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            created.append(self)

    # `run_composite` 内部局部 import → 只能打源模块
    monkeypatch.setattr(bb, "BacktestBroker", _CapturingBroker)

    symbols = sorted({b.ts_code for _, bars in days for b in bars})
    engine = BacktestEngine(
        data_feed=_StubFeed(days), strategy_manager=_StubManager(plan)
    )

    async def _no_benchmark(*args, **kwargs):
        return pd.DataFrame()

    async def _noop(*args, **kwargs):
        return None

    engine._load_benchmark_data = _no_benchmark
    engine._save_results = _noop
    engine._update_task_progress = _noop

    _run(
        engine.run_composite(
            task_id="t63",
            strategy_configs=[{"strategy_id": "s1", "allocator_id": "a1"}],
            symbols=symbols,
            start_date=str(days[0][0]),
            end_date=str(days[-1][0]),
            initial_capital=initial_capital,
            allocator_params=allocator_params,
            force_regime=1,
        )
    )
    assert created, "run_composite 内部必须创建 broker"
    return created[0]


def test_composite_backtest_blocks_new_buys_on_halt(caplog, monkeypatch):
    """集中度触发 → 次日 halt：新开仓被丢弃，平仓照常成交。"""
    from datetime import date

    from modules.strategy.constants import SignalDirection

    d1, d2, d3 = date(2026, 1, 5), date(2026, 1, 6), date(2026, 1, 7)
    symbol = "000001.SZ"
    days = [
        (d1, [_bar(symbol, 10.0, d1)]),
        (d2, [_bar(symbol, 10.0, d2)]),
        (d3, [_bar(symbol, 10.0, d3)]),
    ]
    # d1 只买 40%（留 60% 现金）→ 若阻断失效，d2/d3 的买单有钱可成交、必定出现
    plan = {
        str(d1): [_Sig(symbol, SignalDirection.LONG, weight=0.4)],
        str(d2): [_Sig(symbol, SignalDirection.LONG, weight=0.4)],  # 应被阻断
        str(d3): [
            _Sig(symbol, SignalDirection.CLOSE_LONG, order_mode="close"),
            _Sig(symbol, SignalDirection.LONG, weight=0.4),  # 应被阻断
        ],
    }
    params = {
        "REGIME_BASE_ALLOCATION": {"1": {"a1": 1.0}},
        "constraints": {"max_symbol_weight": 0.01, "derisk_floor": 1.0},
    }

    with caplog.at_level(logging.WARNING):
        broker = _run_composite(monkeypatch, plan, days, params)
    trades = broker.get_trade_list()

    buys = [t for t in trades if t["direction"] == "LONG"]
    sells = [t for t in trades if t["direction"] == "SHORT"]
    assert len(buys) == 1, f"d2/d3 的新开仓必须被阻断，实际 {len(buys)} 笔买入"
    assert str(buys[0]["trade_date"])[:10] == str(d2)
    assert len(sells) == 1, "平仓信号不受熔断影响，必须照常成交"
    assert str(sells[0]["trade_date"])[:10] == str(d3)

    halt_logs = [r for r in caplog.records if "[组合约束]" in r.message]
    assert halt_logs, "熔断当日必须打组合约束日志"
    assert any("阻断新开仓=True" in r.message for r in halt_logs)


def test_composite_backtest_derisk_scales_order_size(monkeypatch):
    """derisk（非 halt）→ 新开仓照常放行，但**下单股数按缩放后权重**（risk_scale 生效）。"""
    from datetime import date

    from modules.strategy.constants import SignalDirection

    a, b = "000001.SZ", "600000.SH"
    d1, d2, d3, d4 = (
        date(2026, 1, 5),
        date(2026, 1, 6),
        date(2026, 1, 7),
        date(2026, 1, 8),
    )
    days = [
        (d1, [_bar(a, 10.0, d1), _bar(b, 10.0, d1)]),
        (d2, [_bar(a, 10.0, d2), _bar(b, 10.0, d2)]),
        (d3, [_bar(a, 10.0, d3), _bar(b, 10.0, d3)]),
        (d4, [_bar(a, 10.0, d4), _bar(b, 10.0, d4)]),
    ]
    # 订单在**次日开盘**撮合：d4 只为让 d3 那笔买单成交（否则永远停在挂单）
    plan = {
        str(d1): [_Sig(a, SignalDirection.LONG, weight=0.4)],
        str(d2): [_Sig(b, SignalDirection.LONG, weight=0.4)],
        str(d3): [_Sig(a, SignalDirection.LONG, weight=0.4)],  # 敞口已超 → 缩放后下小单
        str(d4): [],
    }
    params = {
        "REGIME_BASE_ALLOCATION": {"1": {"a1": 1.0}},
        "constraints": {
            "max_gross_exposure": 0.5,   # d3 起始敞口 ≈ 0.64 → derisk
            "max_symbol_weight": 0.95,   # 让集中度不干扰本用例
            "derisk_floor": 0.1,         # 保证不转 halt
        },
    }

    broker = _run_composite(monkeypatch, plan, days, params)
    buys = [t for t in broker.get_trade_list() if t["direction"] == "LONG"]
    assert len(buys) == 3, "derisk 不阻断新开仓，三笔买单都应成交"

    q1, q2, q3 = [int(t["quantity"]) for t in buys]
    # d1：0.4 × 0.95 × 100 万 → 3.8 万股；d2：0.4 × 0.95 × 60 万 → 2.28 万股
    assert q1 in (37900, 38000), f"q1={q1}"
    # d2 的单量按「剩余现金 × 权重」而非初始权益，实测 23 500
    assert 23000 <= q2 <= 24000, f"q2={q2}"
    # d3：缩放系数 ≈ 0.5/0.64 ≈ 0.78 → 约 1.12 万股；不缩放会是 ≈1.44 万股
    assert q3 < 13000, f"未按 risk_scale 缩放（q3={q3}）"
    assert q3 > 10000, f"缩放过头（q3={q3}）"





# =============================================================================
# 评审整改补充用例（F2 / F3 / F7 / F11 / F1）
# =============================================================================


def test_rebalance_nav_series_includes_today(monkeypatch):
    """F3：当日权益必须进回撤序列，否则单日暴跌要拖到次日才熔断。

    navs 只在历史快照里（峰值 125k、最新 100k），当日权益也是 100k：
    不补当日 → 回撤 0（漏判）；补当日 → 回撤 20% → halt。
    """
    svc = _make_service(
        monkeypatch,
        holdings={},
        navs=[100_000.0, 125_000.0],
        allocator_config=dict(_ALLOC_CFG),
    )

    result = _run(svc._rebalance_one_group("g1"))

    assert result["constraints"]["level"] == "halt"
    assert result["constraints"]["drawdown"] == pytest.approx(0.20)


def test_rebalance_small_account_halt_not_lifted_by_floor(monkeypatch):
    """F2：小账户 halt 时 `max(1000, 5%)` 下限不得把仓位抬回去。

    账户 1000 元、2 腿各 50%、回撤 20% → halt。期望每腿 250（合计 500 = 账户一半）；
    修复前每腿被下限抬到 1000 → 合计 2000（账户的 2 倍、意图的 4 倍）。
    """
    svc = _make_service(
        monkeypatch,
        holdings={},
        navs=[1_250.0, 1_000.0],
        allocator_config={
            "REGIME_BASE_ALLOCATION": {
                "0": {"a1": 0.5, "a2": 0.5},
                "1": {"a1": 0.5, "a2": 0.5},
                "2": {"a1": 0.5, "a2": 0.5},
            }
        },
        status_rows=[("s1", "running"), ("s2", "running")],
    )
    group = {"strategy_ids": [
        {"strategy_id": "s1", "allocator_id": "a1"},
        {"strategy_id": "s2", "allocator_id": "a2"},
    ]}

    async def _get_group(_gid):
        return {
            "id": "g1", "status": "active", "account_id": None,
            "strategy_ids": group["strategy_ids"],
            "allocator_config": {
                "REGIME_BASE_ALLOCATION": {
                    "0": {"a1": 0.5, "a2": 0.5},
                    "1": {"a1": 0.5, "a2": 0.5},
                    "2": {"a1": 0.5, "a2": 0.5},
                }
            },
        }

    async def _total_allocated(_members):
        return 1_000.0

    async def _allocated(_sid):
        return 1_000.0  # 当前各腿 1000 → 减仓额度虽小也必须落地

    svc.get_group = _get_group
    svc._get_total_allocated = _total_allocated
    svc._get_strategy_allocated = _allocated

    result = _run(svc._rebalance_one_group("g1"))

    assert result["constraints"]["level"] == "halt"
    targets = dict(_RecordingExecService.calls)
    assert targets == {
        "s1": pytest.approx(250.0),
        "s2": pytest.approx(250.0),
    }, f"halt 被下限架空：{targets}"


def test_rebalance_detects_overlap_from_positions_table(monkeypatch):
    """F7/F11：走真实 `_holdings_by_strategy`（真 SQL 分支），两腿同票能被识别并缩放。"""
    svc = _make_service(
        monkeypatch,
        holdings=None,  # 不 stub → 用真实 SQL 路径
        navs=[],
        allocator_config=dict(_ALLOC_CFG),
        position_rows=[
            ("s1", "600000.SH", 20_000.0),
            ("s2", "600000.SH", 20_000.0),
            # 非成员策略的持仓：SQL 若不按 strategy_id 过滤，会被算进敞口（杀变异 M7）
            ("s9", "600000.SH", 100_000.0),
        ],
        status_rows=[("s1", "running"), ("s2", "running")],
    )

    async def _group_two(_gid):
        return {
            "id": "g1", "status": "active", "account_id": None,
            "strategy_ids": [
                {"strategy_id": "s1", "allocator_id": "a1"},
                {"strategy_id": "s2", "allocator_id": "a2"},
            ],
            "allocator_config": {
                "REGIME_BASE_ALLOCATION": {
                    "0": {"a1": 0.5, "a2": 0.5},
                    "1": {"a1": 0.5, "a2": 0.5},
                    "2": {"a1": 0.5, "a2": 0.5},
                }
            },
        }

    svc.get_group = _group_two

    result = _run(svc._rebalance_one_group("g1"))

    overlaps = result["constraints"]["overlaps"]
    assert overlaps, "两腿同票必须被识别为重叠标的"
    assert overlaps[0]["ts_code"] == "600000.SH"
    assert sorted(overlaps[0]["strategies"]) == ["s1", "s2"]
    # 合计 40% > 30% → 缩放 0.75；基础权重 0.5 → 0.375
    assert overlaps[0]["weight"] == pytest.approx(0.40)
    assert result["allocation"]["a1"] == pytest.approx(0.375)


def test_suspended_holding_uses_last_close_not_cost():
    """F1：停牌日（当日无 bar）用最近收盘价重估，不能用成本价。

    浮盈持仓（成本 10、最近收盘 13）停牌一天：用成本价会把权益从 13 打回 10，
    凭空制造 ~23% 回撤 → 假熔断。
    """
    from modules.backtest.engines.backtest_engine import _revalue_portfolio_equity

    class _Broker:
        cash = 0.0
        frozen_cash = 0.0
        positions = {"000001.SZ": types.SimpleNamespace(quantity=89_800, avg_cost=10.0)}

    equity, holdings = _revalue_portfolio_equity(_Broker(), {}, {"000001.SZ": 13.0})

    assert holdings["000001.SZ"] == pytest.approx(89_800 * 13.0)
    assert equity == pytest.approx(89_800 * 13.0)


def test_revalue_falls_back_to_cost_only_without_any_price():
    """F1 边界：从未有过行情（无 bar 且无 last_px）才退化成本价，不能算成 0。"""
    from modules.backtest.engines.backtest_engine import _revalue_portfolio_equity

    class _Broker:
        cash = 1_000.0
        frozen_cash = 0.0
        positions = {"000001.SZ": types.SimpleNamespace(quantity=100, avg_cost=10.0)}

    equity, holdings = _revalue_portfolio_equity(_Broker(), {}, {})

    assert holdings["000001.SZ"] == pytest.approx(1_000.0)
    assert equity == pytest.approx(2_000.0)


def test_composite_backtest_drawdown_halt(monkeypatch, caplog):
    """F7(3)：回测侧由**回撤**（而非集中度）驱动的 halt。

    d1 买入 40%，d3 收盘价从 10 跌到 6.5 → 权益 100 万 → 86 万（回撤 14% ≥ 12%）
    → d3 的新开仓被阻断。
    """
    from datetime import date, timedelta

    from modules.backtest.engines import backtest_broker as bb
    from modules.backtest.engines.backtest_engine import BacktestEngine
    from modules.strategy.constants import SignalDirection

    created = []
    _Real = bb.BacktestBroker

    class _Capturing(_Real):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            created.append(self)

    monkeypatch.setattr(bb, "BacktestBroker", _Capturing)

    d1 = date(2026, 2, 2)
    days = []
    prices = [10.0, 10.0, 6.5, 6.5]
    for offset, px in enumerate(prices):
        d = d1 + timedelta(days=offset)
        days.append((d, [_bar("000001.SZ", px, d)]))
    plan = {
        str(days[0][0]): [_Sig("000001.SZ", SignalDirection.LONG, weight=0.4)],
        str(days[2][0]): [_Sig("000001.SZ", SignalDirection.LONG, weight=0.4)],
    }
    engine = BacktestEngine(data_feed=_StubFeed(days), strategy_manager=_StubManager(plan))

    async def _no_benchmark(*a, **k):
        return pd.DataFrame()

    async def _noop(*a, **k):
        return None

    engine._load_benchmark_data = _no_benchmark
    engine._save_results = _noop
    engine._update_task_progress = _noop

    with caplog.at_level(logging.WARNING):
        _run(engine.run_composite(
            task_id="t63dd",
            strategy_configs=[{"strategy_id": "s1", "allocator_id": "a1"}],
            symbols=["000001.SZ"],
            start_date=str(days[0][0]),
            end_date=str(days[-1][0]),
            initial_capital=1_000_000.0,
            allocator_params={"REGIME_BASE_ALLOCATION": {"1": {"a1": 1.0}}},
            force_regime=1,
        ))

    trades = created[0].get_trade_list()
    assert len([t for t in trades if t["direction"] == "LONG"]) == 1, "回撤熔断日的新开仓必须被阻断"
    halt = [r for r in caplog.records if "[组合约束]" in r.message and "回撤=" in r.message]
    assert halt, "必须打回撤熔断日志"
    assert any("level=halt" in r.message for r in halt)


def test_nav_series_returns_ascending(monkeypatch):
    """评审存活变异 M8：SQL 取 DESC 后必须 `reversed` 成升序，否则回撤峰谷颠倒。"""
    svc = object.__new__(cs.CompositeService)
    svc.session = _FakeSession()
    svc.session.nav_rows = [(120_000.0,), (100_000.0,), (90_000.0,)]  # trade_date DESC

    async def _execute(stmt, params=None):
        return _FakeResult(rows=list(svc.session.nav_rows))

    svc.session.execute = _execute
    series = _run(svc._nav_series("g1"))
    assert series == [90_000.0, 100_000.0, 120_000.0]


def test_rebalance_non_halt_keeps_1000_floor(monkeypatch):
    """评审存活变异 M9：非熔断日必须保留 1000 元绝对下限（小账户不被清零）。"""
    svc = _make_service(
        monkeypatch,
        holdings={},
        navs=[1_000.0],
        allocator_config={
            "REGIME_BASE_ALLOCATION": {
                "0": {"a1": 0.5, "a2": 0.5},
                "1": {"a1": 0.5, "a2": 0.5},
                "2": {"a1": 0.5, "a2": 0.5},
            }
        },
        status_rows=[("s1", "running"), ("s2", "running")],
    )

    async def _get_group(_gid):
        return {
            "id": "g1", "status": "active", "account_id": None,
            "strategy_ids": [
                {"strategy_id": "s1", "allocator_id": "a1"},
                {"strategy_id": "s2", "allocator_id": "a2"},
            ],
            "allocator_config": {
                "REGIME_BASE_ALLOCATION": {
                    "0": {"a1": 0.5, "a2": 0.5},
                    "1": {"a1": 0.5, "a2": 0.5},
                    "2": {"a1": 0.5, "a2": 0.5},
                }
            },
        }

    async def _total_allocated(_members):
        return 1_000.0

    async def _allocated(_sid):
        return 0.0

    svc.get_group = _get_group
    svc._get_total_allocated = _total_allocated
    svc._get_strategy_allocated = _allocated

    result = _run(svc._rebalance_one_group("g1"))

    assert result["constraints"]["level"] == "ok"
    targets = dict(_RecordingExecService.calls)
    # 50% × 1000 = 500 < 绝对下限 1000 → 必须按 1000 落地
    assert targets == {"s1": pytest.approx(1000.0), "s2": pytest.approx(1000.0)}


def test_holdings_by_strategy_filters_account_and_accumulates(monkeypatch):
    """F11：持仓查询必须按本组账户过滤，且同 (策略, 票) 多行要累加。

    评审用它自己的变异证明「把 `if account_id:` 改成 `if False:`」能存活（38 passed）——
    因为没有任何用例真的传非 None 的 account_id。这里第一次走那条分支。
    """
    svc = _make_service(
        monkeypatch,
        holdings=None,  # 不 stub → 走真实 SQL 分支
        navs=[],
        allocator_config=dict(_ALLOC_CFG),
        position_rows=[
            ("s1", "600000.SH", 20_000.0, "acc1"),
            ("s1", "600000.SH", 5_000.0, "acc1"),   # 同账户同票两行 → 累加 = 25 000
            ("s1", "600000.SH", 90_000.0, "acc2"),  # 别的账户 → 不得计入
            ("s2", "600000.SH", 20_000.0, "acc1"),
        ],
        status_rows=[("s1", "running"), ("s2", "running")],
    )

    async def _group_two(_gid):
        return {
            "id": "g1", "status": "active", "account_id": "acc1",
            "strategy_ids": [
                {"strategy_id": "s1", "allocator_id": "a1"},
                {"strategy_id": "s2", "allocator_id": "a2"},
            ],
            "allocator_config": {
                "REGIME_BASE_ALLOCATION": {
                    "0": {"a1": 0.5, "a2": 0.5},
                    "1": {"a1": 0.5, "a2": 0.5},
                    "2": {"a1": 0.5, "a2": 0.5},
                }
            },
        }

    async def _total(_aid):
        return 100_000.0

    svc.get_group = _group_two
    svc._get_account_total = _total

    result = _run(svc._rebalance_one_group("g1"))

    overlaps = result["constraints"]["overlaps"]
    assert overlaps, "两腿同票必须被识别"
    # 本组账户内合计 25 000 + 20 000 = 45 000 → 45%；若漏了账户过滤会是 135%
    assert overlaps[0]["weight"] == pytest.approx(0.45)


def test_revalue_includes_frozen_cash():
    """评审存活变异：`frozen_cash` 是挂单冻结的资金，必须计入权益。

    漏掉它会把权益算低 → 敞口虚高 → 误 derisk（涨停板挂单未成交时最容易踩到）。
    """
    from modules.backtest.engines.backtest_engine import _revalue_portfolio_equity

    class _Broker:
        cash = 100_000.0
        frozen_cash = 50_000.0
        positions = {"000001.SZ": types.SimpleNamespace(quantity=1_000, avg_cost=10.0)}

    equity, holdings = _revalue_portfolio_equity(_Broker(), {}, {"000001.SZ": 12.0})

    assert holdings["000001.SZ"] == pytest.approx(12_000.0)
    assert equity == pytest.approx(162_000.0), "权益必须含挂单冻结资金"


def test_revalue_nan_close_falls_back_to_last_price():
    """评审 N1：当日 close 为 NaN 时不能把权益算成 NaN（约束会 fail-open 失明）。"""
    from modules.backtest.engines.backtest_engine import _revalue_portfolio_equity

    class _Broker:
        cash = 0.0
        frozen_cash = 0.0
        positions = {"000001.SZ": types.SimpleNamespace(quantity=1_000, avg_cost=9.0)}

    bar = types.SimpleNamespace(close=float("nan"))
    equity, holdings = _revalue_portfolio_equity(
        _Broker(), {"000001.SZ": bar}, {"000001.SZ": 11.0}
    )

    assert holdings["000001.SZ"] == pytest.approx(11_000.0), "NaN close 必须回落到 last_px"
    assert equity == pytest.approx(11_000.0)
