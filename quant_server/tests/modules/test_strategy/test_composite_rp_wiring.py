# -*- coding: utf-8 -*-
"""T6-4（17 号 §8-5）风险平价 —— 实盘喂入接线测试。

钉住三件事：
1. **关闭时零 SQL**：`risk_parity_enabled` 未开，`_rebalance_one_group` 不得查
   `strategy_daily_performance`，且权重与接线前一致；
2. **开启时真的改变分配**：低波腿被加权；
3. **`_recent_strategy_returns` 契约**：键是 `allocator_id`（不是 strategy_id）、
   按时间升序、缺数据的腿不出现。
"""

import asyncio
import datetime

import pytest

from modules.strategy.services import composite_service as cs


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


# =============================================================================
# 假的 session / 执行服务
# =============================================================================


class _FakeResult:
    def __init__(self, rows=None):
        self._rows = rows or []

    def fetchall(self):
        return list(self._rows)

    def all(self):
        return list(self._rows)


class _FakeSession:
    """按语句文本分发：状态查询返回 running，日收益返回注入的行。"""

    def __init__(self, status_rows=None, perf_rows=None):
        self.calls = []
        self.status_rows = status_rows if status_rows is not None else [
            ("s_def", "running"),
            ("s_atk", "running"),
        ]
        self.perf_rows = perf_rows or []

    async def execute(self, stmt, params=None):
        sql = str(stmt)
        self.calls.append((sql, params or {}))
        if "SELECT id, status FROM strategies" in sql:
            return _FakeResult(list(self.status_rows))
        if "strategy_daily_performance" in sql:
            rows = list(self.perf_rows)
            if params and "ids" in params:
                allowed = set(params["ids"])
                rows = [r for r in rows if r[0] in allowed]
            lim = (params or {}).get("lim")
            if lim is not None:
                # 模拟 rn <= lim：每腿按出现顺序（= 最新在前）保留前 lim 行
                kept, seen = [], {}
                for r in rows:
                    seen[r[0]] = seen.get(r[0], 0) + 1
                    if seen[r[0]] <= lim:
                        kept.append(r)
                rows = kept
            # 模拟 SQL 的 `ORDER BY strategy_id, rn DESC`：注入行是 rn 升序（最新在前），
            # 真实结果按 rn 降序返回（最旧在前）→ 每腿反转，服务端无需再翻转
            groups = {}
            for r in rows:
                groups.setdefault(r[0], []).append(r)
            rows = [x for g in groups.values() for x in reversed(g)]
            return _FakeResult(rows)
        if "FROM positions" in sql:
            return _FakeResult([])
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


def _make_service(monkeypatch, allocator_config, perf_rows=None, returns=None):
    from modules.strategy.services import execution_service as ex

    svc = object.__new__(cs.CompositeService)
    svc.session = _FakeSession(perf_rows=perf_rows)
    svc.strategy_manager = None
    _RecordingExecService.calls = []
    monkeypatch.setattr(ex, "ExecutionService", _RecordingExecService)

    group = {
        "id": "g1",
        "status": "active",
        "account_id": None,
        "strategy_ids": [
            {"strategy_id": "s_def", "allocator_id": "a_def"},
            {"strategy_id": "s_atk", "allocator_id": "a_atk"},
        ],
        "allocator_config": allocator_config,
    }

    async def _get_group(_gid):
        return group

    async def _regime():
        return 1  # RANGE：防守 0.2 / 进攻 0.8

    async def _total(_aid):
        return 0.0

    async def _total_allocated(_members):
        return 100_000.0

    async def _allocated(_sid):
        return 0.0

    async def _holdings(_members, _account_id=None):
        return {}

    async def _navs(_gid, limit=250):
        return []

    svc.get_group = _get_group
    svc._compute_regime = _regime
    svc._get_account_total = _total
    svc._get_total_allocated = _total_allocated
    svc._get_strategy_allocated = _allocated
    svc._holdings_by_strategy = _holdings
    svc._nav_series = _navs
    if returns is not None:

        async def _returns(_members, _days=60):
            return returns

        svc._recent_strategy_returns = _returns
    return svc


_BASE_CFG = {
    "REGIME_BASE_ALLOCATION": {
        "0": {"a_def": 0.9, "a_atk": 0.1},
        "1": {"a_def": 0.2, "a_atk": 0.8},
        "2": {"a_def": 0.0, "a_atk": 1.0},
    }
}


def _flat_returns(vol_daily: float, n: int = 40):
    half = n // 2
    return [vol_daily] * half + [-vol_daily] * (n - half)


# =============================================================================
# AC-6：关闭时不查日收益表
# =============================================================================


def test_disabled_does_not_query_daily_performance(monkeypatch):
    svc = _make_service(monkeypatch, dict(_BASE_CFG))

    result = _run(svc._rebalance_one_group("g1"))

    assert not any(
        "strategy_daily_performance" in sql for sql, _ in svc.session.calls
    ), "关闭风险平价时不应查 strategy_daily_performance"
    assert result["allocation"] == pytest.approx({"a_def": 0.2, "a_atk": 0.8})


def test_enabled_queries_daily_performance_once(monkeypatch):
    """开启时走真实 `_recent_strategy_returns` → 恰好 1 条日收益 SQL。"""
    svc = _make_service(
        monkeypatch,
        {**_BASE_CFG, "risk_parity_enabled": True, "vol_lookback": 60},
        perf_rows=[
            ("s_def", 0.005), ("s_atk", 0.02),
        ],
    )

    _run(svc._rebalance_one_group("g1"))

    perf_calls = [sql for sql, _ in svc.session.calls if "strategy_daily_performance" in sql]
    assert len(perf_calls) == 1, f"应只查一次日收益，实际 {len(perf_calls)} 次"
    # 限行在服务端：SQL 里必须带窗口函数与 rn 过滤（决策 D6）
    assert "ROW_NUMBER()" in perf_calls[0]
    assert "rn <= :lim" in perf_calls[0]


def test_lookback_parameter_is_exactly_vol_lookback(monkeypatch):
    """评审 F19（二轮 M24 变异存活）：拉取行数必须等于归一后的 `vol_lookback`。

    这条链路此前只有「SQL 文本含 `rn <= :lim`」的字符串断言，把 `max(lookback, 20)`
    改回去也不会转红；这里钉死真实绑定值。
    """
    svc = _make_service(
        monkeypatch,
        {**_BASE_CFG, "risk_parity_enabled": True, "vol_lookback": 5},
        perf_rows=[("s_def", 0.005)],
    )

    _run(svc._rebalance_one_group("g1"))

    perf_calls = [
        (sql, params)
        for sql, params in svc.session.calls
        if "strategy_daily_performance" in sql
    ]
    assert len(perf_calls) == 1
    assert perf_calls[0][1]["lim"] == 5, (
        f"拉取行数应等于 vol_lookback=5，实际 {perf_calls[0][1]['lim']}"
    )


def test_lookback_parameter_uses_normalized_value(monkeypatch):
    """脏配置（字符串 `"8"`）也必须按归一后的整数拉取，且超过上限时钳到上限。"""
    svc = _make_service(
        monkeypatch,
        {**_BASE_CFG, "risk_parity_enabled": True, "vol_lookback": "8"},
        perf_rows=[("s_def", 0.005)],
    )
    _run(svc._rebalance_one_group("g1"))
    lim = [
        params["lim"]
        for sql, params in svc.session.calls
        if "strategy_daily_performance" in sql
    ]
    assert lim == [8]

    svc2 = _make_service(
        monkeypatch,
        {**_BASE_CFG, "risk_parity_enabled": True, "vol_lookback": 100000},
        perf_rows=[("s_def", 0.005)],
    )
    _run(svc2._rebalance_one_group("g1"))
    lim2 = [
        params["lim"]
        for sql, params in svc2.session.calls
        if "strategy_daily_performance" in sql
    ]
    assert lim2 == [5000], f"超上限应钳到 5000，实际 {lim2}"


# =============================================================================
# AC-6：开启时喂数、关闭时不查
# =============================================================================


def test_rebalance_feeds_strategy_returns_when_enabled(monkeypatch):
    """开启 → 分配器真的收到日收益且权重改变；关闭 → 一条日收益 SQL 都不发。"""
    fed = []
    real_allocator = cs.CapitalAllocator

    class _SpyAllocator(real_allocator):
        def update_volatility(self, strategy_id, daily_return):
            ok = super().update_volatility(strategy_id, daily_return)
            if ok:
                fed.append((strategy_id, daily_return))
            return ok

    monkeypatch.setattr(cs, "CapitalAllocator", _SpyAllocator)

    on = _make_service(
        monkeypatch,
        {**_BASE_CFG, "risk_parity_enabled": True, "rp_blend_strength": 0.5},
        perf_rows=[
            ("s_def", r) for r in _flat_returns(0.005)
        ] + [
            ("s_atk", r) for r in _flat_returns(0.02)
        ],
    )
    on_result = _run(on._rebalance_one_group("g1"))

    assert fed, "开启时分配器必须收到日收益样本"
    assert {sid for sid, _ in fed} == {"a_def", "a_atk"}
    assert on_result["allocation"]["a_def"] > 0.2, "低波腿权重必须高于基准"
    assert sum(1 for sql, _ in on.session.calls if "strategy_daily_performance" in sql) == 1

    fed.clear()
    off = _make_service(monkeypatch, dict(_BASE_CFG), perf_rows=[
        ("s_def", 0.005), ("s_def", -0.005),
        ("s_atk", 0.02), ("s_atk", -0.02),
    ])
    off_result = _run(off._rebalance_one_group("g1"))

    assert fed == [], "关闭时不应喂入任何样本"
    assert off_result["allocation"] == pytest.approx({"a_def": 0.2, "a_atk": 0.8})
    assert not any(
        "strategy_daily_performance" in sql for sql, _ in off.session.calls
    ), "关闭时不得查 strategy_daily_performance"


def test_failed_feeding_degrades_to_base_without_raising(monkeypatch):
    """评审 F1：查日收益失败（DB 抖动）必须降级为基准权重，不能把整条 rebalance 打掉。"""

    async def _boom(_members, _days=60):
        raise RuntimeError("simulated db outage")

    svc = _make_service(
        monkeypatch,
        {**_BASE_CFG, "risk_parity_enabled": True},
        returns=None,
    )
    svc._recent_strategy_returns = _boom

    result = _run(svc._rebalance_one_group("g1"))

    assert result["allocation"] == pytest.approx({"a_def": 0.2, "a_atk": 0.8})
    # 资金照常落地（不是空跑）
    assert len(_RecordingExecService.calls) == 2


def test_risk_parity_enabled_string_false_is_disabled(monkeypatch):
    """评审 F5：JSONB 里 `"false"` 是常见形态，不能被当成真值启用 RP。"""
    svc = _make_service(
        monkeypatch,
        {**_BASE_CFG, "risk_parity_enabled": "false"},
        perf_rows=[("s_def", r) for r in _flat_returns(0.005)],
    )

    result = _run(svc._rebalance_one_group("g1"))

    assert result["allocation"] == pytest.approx({"a_def": 0.2, "a_atk": 0.8})
    assert not any(
        "strategy_daily_performance" in sql for sql, _ in svc.session.calls
    )


@pytest.mark.parametrize(
    "raw,expected",
    [
        (True, True), (False, False), (None, False), (0, False), (1, True),
        ("true", True), ("TRUE", True), ("1", True), ("yes", True),
        ("false", False), ("0", False), ("", False), ("random", False),
    ],
)
def test_truthy_helper(raw, expected):
    assert cs._truthy(raw) is expected


# =============================================================================
# AC-3：开启后低波腿被加权
# =============================================================================


def test_enabled_tilts_allocation_to_low_vol_leg(monkeypatch):
    """进攻腿波动 4 倍于防守腿 → 防守权重明显高于基准 0.2。"""
    svc = _make_service(
        monkeypatch,
        {**_BASE_CFG, "risk_parity_enabled": True, "rp_blend_strength": 0.5},
        returns={"a_def": _flat_returns(0.005), "a_atk": _flat_returns(0.02)},
    )

    result = _run(svc._rebalance_one_group("g1"))

    assert result["allocation"]["a_def"] > 0.2, "低波腿必须被加权"
    assert result["allocation"]["a_atk"] < 0.8
    assert sum(result["allocation"].values()) == pytest.approx(1.0, abs=1e-6)


def test_enabled_without_returns_keeps_base(monkeypatch):
    """开启但库里没有日收益 → 退回基准，不抛异常。"""
    svc = _make_service(
        monkeypatch,
        {**_BASE_CFG, "risk_parity_enabled": True},
        returns={},
    )

    result = _run(svc._rebalance_one_group("g1"))

    assert result["allocation"] == pytest.approx({"a_def": 0.2, "a_atk": 0.8})


# =============================================================================
# _recent_strategy_returns 契约
# =============================================================================


def test_recent_returns_keyed_by_allocator_id_and_ascending(monkeypatch):
    """SQL 返回按 rn 降序（最新在前），本方法必须翻成升序，且键换成 allocator_id。"""
    svc = _make_service(
        monkeypatch,
        dict(_BASE_CFG),
        perf_rows=[
            ("s_def", 0.03),   # 最新
            ("s_def", 0.01),
            ("s_def", 0.02),   # 最旧
            ("s_atk", -0.01),
        ],
    )
    members = [
        {"strategy_id": "s_def", "allocator_id": "a_def"},
        {"strategy_id": "s_atk", "allocator_id": "a_atk"},
    ]

    got = _run(svc._recent_strategy_returns(members, days=3))

    assert got["a_def"] == pytest.approx([0.02, 0.01, 0.03]), "必须按时间升序"
    assert got["a_atk"] == pytest.approx([-0.01])
    assert "s_def" not in got


def test_recent_returns_skips_legs_without_data(monkeypatch):
    svc = _make_service(
        monkeypatch, dict(_BASE_CFG), perf_rows=[("s_def", 0.01)]
    )
    members = [
        {"strategy_id": "s_def", "allocator_id": "a_def"},
        {"strategy_id": "s_atk", "allocator_id": "a_atk"},
    ]

    got = _run(svc._recent_strategy_returns(members, days=60))

    assert set(got) == {"a_def"}


def test_recent_returns_empty_members_returns_empty(monkeypatch):
    svc = _make_service(monkeypatch, dict(_BASE_CFG))

    assert _run(svc._recent_strategy_returns([], days=60)) == {}
    assert svc.session.calls == []
