# -*- coding: utf-8 -*-
"""T2-7：参数优化器的身份绑定与 trial 隔离。

对应 REQ-20261127-t27-optimizer-identity：
- `_resolve_strategy_class` 必须由 `strategies.strategy_type` 唯一确定策略类，歧义即失败；
- 每个 trial 独立策略实例与独立 Broker（并发不串参数、不共享资金曲线）；
- 年化收益与夏普统一用 `total_assets.pct_change()`；
- 返回体带 `strategy_class` / `strategy_type` / `sample_days` 等可核验字段。
"""
from __future__ import annotations

import datetime as dt
import inspect
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from modules.backtest.engines.optimization_engine import OptimizationEngine
from modules.strategy.constants import StrategyType


# ---------------------------------------------------------------------------
# 测试替身
# ---------------------------------------------------------------------------
class _FakeResult:
    def __init__(self, row):
        self._row = row

    def first(self):
        return self._row


class _FakeDB:
    """只回一行的伪会话：记录被查询的 SQL（断言用）。"""

    def __init__(self, row):
        self._row = row
        self.statements = []

    async def execute(self, stmt, params=None):
        self.statements.append((str(stmt), params))
        return _FakeResult(self._row)


class _FakeStrategy:
    """最小策略替身：记录每个实例自己的参数，证明 trial 之间不共享。

    `threshold == 3` 时产出一笔买单——这样"最优 trial 的指标"与"最优参数"可互相验证。
    """

    instances: list = []

    def __init__(self, name="x", strategy_type=None, parameters=None):
        self.name = name
        self.strategy_type = strategy_type
        self.parameters = dict(parameters or {})
        _FakeStrategy.instances.append(self)

    def on_bar(self, bar):  # noqa: D401 - 测试替身
        if self.parameters.get("threshold") == 3:
            return [SimpleNamespace(ts_code=bar.ts_code, direction="buy", price=10.0, quantity=100)]
        return []


class _FakeBar:
    def __init__(self, ts_code="600000.SH"):
        self.ts_code = ts_code


class _FakeDataFeed:
    def __init__(self, days=2):
        self.days = days

    async def load_historical_data(self, symbols=None, start_date=None, end_date=None):
        base = dt.date(2026, 1, 5)
        return pd.DataFrame(
            [
                {
                    "trade_date": base + dt.timedelta(days=i),
                    "ts_code": "600000.SH",
                    "open": 10.0,
                    "high": 10.0,
                    "low": 10.0,
                    "close": 10.0,
                    "volume": 1.0,
                    "amount": 1.0,
                }
                for i in range(self.days)
            ]
        )

    async def iter_bars(self, df):
        for trade_date in sorted(df["trade_date"].unique()):
            yield trade_date, [_FakeBar()]


class _FakeBroker:
    """每个实例独立记资金曲线：曲线收益由**本 trial 自己的成单数**决定。

    真实 `BacktestBroker.match_orders` 是同步方法（`backtest_broker.py:596`），替身保持同步，
    否则引擎不 await 时会静默跑出 "coroutine was never awaited" 并掩盖真实契约。
    """

    created = 0

    def __init__(self, config=None):
        type(self).created += 1
        self.config = config
        self.orders = []

    def reset(self, capital):
        self._capital = capital
        self.orders = []

    def match_orders(self, trade_date, bars):
        return None

    async def submit_order(self, ts_code, direction, price, qty):
        self.orders.append((ts_code, direction, price, qty))

    def mark_to_market(self, bars):
        return None

    def get_equity_curve(self):
        base = dt.date(2026, 1, 5)
        step = 0.01 * len(self.orders)
        total = self._capital
        rows = []
        for i in range(3):
            total = total * (1.0 + step)
            rows.append({"trade_date": base + dt.timedelta(days=i), "total_assets": total})
        return pd.DataFrame(rows)


def _engine(db=None, feed=None):
    """不走 EngineBase.__init__（那需要完整 config），只装本次用到的状态。"""
    from modules.backtest.optimizers.bayesian_optimization import BayesianOptimization
    from modules.backtest.optimizers.genetic_algorithm import GeneticAlgorithm
    from modules.backtest.optimizers.grid_search import GridSearch

    engine = object.__new__(OptimizationEngine)
    engine.db = db
    engine._data_feed = feed or _FakeDataFeed()
    engine.optimizers = {
        "grid": GridSearch(),
        "genetic": GeneticAlgorithm(),
        "bayesian": BayesianOptimization(),
    }
    engine.results = {}
    return engine


async def _fake_resolve(strategy_id):
    """绕过 DB 的身份解析替身（隔离测试只关心 trial 行为）。"""
    return _FakeStrategy, StrategyType.ROTATION


def _registry_stub(monkeypatch, by_type):
    """把 StrategyRegistry 换成返回指定映射的替身（避免依赖自动发现）。"""

    class _Registry:
        def is_empty(self):
            return False

        def auto_discover(self):
            return None

        def get(self, strategy_type):
            return list(by_type.get(strategy_type, []))

        def get_first(self, strategy_type):
            classes = self.get(strategy_type)
            return classes[0] if classes else None

    monkeypatch.setattr(
        "modules.strategy.engines.strategy_registry.StrategyRegistry", _Registry
    )


# ---------------------------------------------------------------------------
# 身份绑定
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_resolve_strategy_class_by_db_type(monkeypatch):
    db = _FakeDB(("rotation",))
    _registry_stub(monkeypatch, {StrategyType.ROTATION: [_FakeStrategy]})
    cls, stype = await _engine(db)._resolve_strategy_class("sid-1")
    assert cls is _FakeStrategy
    assert stype is StrategyType.ROTATION
    # 必须按 strategy_id 查（不是"遍历所有类型取第一个"）
    sql, params = db.statements[0]
    assert "FROM strategies" in sql and "strategy_type" in sql
    assert params == {"sid": "sid-1"}


@pytest.mark.asyncio
async def test_resolve_strategy_class_disambiguates_by_declared_class_in_code(monkeypatch):
    """同类型多类时，用该策略自己的代码里 `class Xxx(...)` 的类名消歧（只读正则）。"""

    class _Other(_FakeStrategy):
        pass

    _registry_stub(monkeypatch, {StrategyType.ROTATION: [_FakeStrategy, _Other]})
    code = "import x\n\nclass _Other(BaseStrategy):\n    def on_bar(self, bar): ...\n"
    cls, stype = await _engine(_FakeDB(("rotation", code)))._resolve_strategy_class("sid-1")
    assert cls is _Other
    assert stype is StrategyType.ROTATION


@pytest.mark.asyncio
async def test_resolve_strategy_class_rejects_unmatched_code(monkeypatch):
    class _Other(_FakeStrategy):
        pass

    _registry_stub(monkeypatch, {StrategyType.ROTATION: [_FakeStrategy, _Other]})
    code = "class NotRegisteredAnywhere(BaseStrategy):\n    pass\n"
    with pytest.raises(ValueError, match="无法唯一匹配"):
        await _engine(_FakeDB(("rotation", code)))._resolve_strategy_class("sid-1")


def test_declared_class_names_only_matches_line_start():
    code = (
        "# class InComment(Base):\n"
        "class RealOne(BaseStrategy):\n"
        "    pass\n"
        "class Second(RealOne):\n"
        "    pass\n"
        "x = 'class NotAClass('\n"
    )
    assert OptimizationEngine._declared_class_names(code) == {"RealOne", "Second"}
    assert OptimizationEngine._declared_class_names(None) == set()
    assert OptimizationEngine._declared_class_names("") == set()


@pytest.mark.asyncio
async def test_resolve_strategy_class_rejects_ambiguous_type(monkeypatch):
    class _Other(_FakeStrategy):
        pass

    _registry_stub(monkeypatch, {StrategyType.ROTATION: [_FakeStrategy, _Other]})
    with pytest.raises(ValueError, match="多个策略类"):
        await _engine(_FakeDB(("rotation",)))._resolve_strategy_class("sid-1")


@pytest.mark.asyncio
async def test_resolve_strategy_class_rejects_empty_type(monkeypatch):
    _registry_stub(monkeypatch, {})
    with pytest.raises(ValueError, match="没有已注册的策略类"):
        await _engine(_FakeDB(("rotation",)))._resolve_strategy_class("sid-1")


@pytest.mark.asyncio
async def test_resolve_strategy_class_rejects_missing_strategy(monkeypatch):
    _registry_stub(monkeypatch, {StrategyType.ROTATION: [_FakeStrategy]})
    with pytest.raises(ValueError, match="策略不存在"):
        await _engine(_FakeDB(None))._resolve_strategy_class("nope")


@pytest.mark.asyncio
async def test_resolve_strategy_class_requires_db(monkeypatch):
    _registry_stub(monkeypatch, {StrategyType.ROTATION: [_FakeStrategy]})
    with pytest.raises(ValueError, match="缺少数据库会话"):
        await _engine(db=None)._resolve_strategy_class("sid-1")


@pytest.mark.asyncio
async def test_resolve_strategy_class_rejects_invalid_type(monkeypatch):
    _registry_stub(monkeypatch, {StrategyType.ROTATION: [_FakeStrategy]})
    with pytest.raises(ValueError, match="strategy_type 非法"):
        await _engine(_FakeDB(("not_a_type",)))._resolve_strategy_class("sid-1")


# ---------------------------------------------------------------------------
# 口径统一
# ---------------------------------------------------------------------------
def test_score_equity_uses_total_assets_pct_change():
    base = dt.date(2025, 1, 1)
    offsets = [0, 100, 200, 400]  # 跨度 400 自然日，年化不触发上限截断
    total = [100.0, 110.0, 99.0, 120.0]
    df = pd.DataFrame(
        {
            "trade_date": [base + dt.timedelta(days=o) for o in offsets],
            "total_assets": total,
        }
    )
    out = OptimizationEngine._score_equity(df, 100.0)

    expect_total = (120.0 - 100.0) / 100.0
    days = 400
    expect_annual = (1 + expect_total) ** (365 / days) - 1
    expect_ret = pd.Series(total).pct_change().dropna()
    expect_sharpe = float(expect_ret.mean() / expect_ret.std() * np.sqrt(252))

    assert out["total_return"] == pytest.approx(expect_total)
    assert out["annual_return"] == pytest.approx(expect_annual)
    assert out["sharpe"] == pytest.approx(expect_sharpe)
    assert out["days"] == days
    assert out["score"] == pytest.approx(expect_sharpe + expect_annual * 0.5)


def test_score_equity_handles_single_row():
    df = pd.DataFrame(
        {"trade_date": [dt.date(2026, 1, 5)], "total_assets": [100.0]}
    )
    out = OptimizationEngine._score_equity(df, 100.0)
    assert out["days"] == 1
    assert out["sharpe"] == 0.0
    assert out["total_return"] == pytest.approx(0.0)


def test_score_equity_caps_absurd_short_window_return():
    """极短窗口 + 极高收益不能让年化溢出（评审 S1）。"""
    df = pd.DataFrame(
        {
            "trade_date": [dt.date(2026, 1, 5), dt.date(2026, 1, 6)],
            "total_assets": [100.0, 1100.0],
        }
    )
    out = OptimizationEngine._score_equity(df, 100.0)
    assert out["total_return"] == pytest.approx(10.0)
    assert np.isfinite(out["annual_return"])
    assert out["annual_return"] <= 1.0e4


@pytest.mark.asyncio
async def test_optimize_does_not_mutate_caller_parameters(monkeypatch):
    """meta 键从前是 pop 掉的（会改调用方 dict），现在必须不残留副作用（评审 S3）。"""
    import modules.backtest.engines.backtest_broker as broker_mod

    monkeypatch.setattr(broker_mod, "BacktestBroker", _FakeBroker)
    monkeypatch.setattr(broker_mod, "BacktestBrokerConfig", SimpleNamespace)

    engine = _engine(feed=_FakeDataFeed(days=2))
    engine._resolve_strategy_class = _fake_resolve  # type: ignore[assignment]

    caller_params = {"threshold": [1], "_ts_code": "600000.SH"}
    await engine.optimize(strategy_id="sid-1", parameters=caller_params, method="grid")
    assert caller_params["_ts_code"] == "600000.SH"


# ---------------------------------------------------------------------------
# trial 隔离（端到端，走 grid 并发）
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_optimize_isolates_trials_and_reports_identity(monkeypatch):
    import modules.backtest.engines.backtest_broker as broker_mod

    _FakeStrategy.instances = []
    _FakeBroker.created = 0
    monkeypatch.setattr(broker_mod, "BacktestBroker", _FakeBroker)
    monkeypatch.setattr(broker_mod, "BacktestBrokerConfig", SimpleNamespace)

    engine = _engine(db=None, feed=_FakeDataFeed(days=3))
    monkeypatch.setattr(engine, "_resolve_strategy_class", _fake_resolve)

    result = await engine.optimize(
        strategy_id="sid-1", parameters={"threshold": [1, 2, 3]}, method="grid"
    )

    # 1) 每个 trial 一个独立实例、Broker 也一个（并发不共享）
    assert len(_FakeStrategy.instances) == 3
    assert _FakeBroker.created == 3
    assert len({id(s) for s in _FakeStrategy.instances}) == 3
    # 2) 每个实例只带自己那一组参数（不串）
    seen = sorted(s.parameters["threshold"] for s in _FakeStrategy.instances)
    assert seen == [1, 2, 3]
    # 3) 返回体可核验
    assert result["strategy_id"] == "sid-1"
    assert result["strategy_class"] == "_FakeStrategy"
    assert result["strategy_type"] == "rotation"
    assert result["sample_days"] == 2
    # 成单的那一组（threshold=3）必然最优 → 指标与参数互相印证
    assert result["best_parameters"]["threshold"] == 3
    assert result["best_score"] == pytest.approx(
        result["sharpe"] + result["annual_return"] * 0.5
    )
    assert result["best_score"] > -float("inf")
    # 4) 公共方法仍在（本 REQ 不删接口），且结果被缓存
    assert engine.get_optimization_result("sid-1")["best_score"] == result["best_score"]


def test_optimize_no_longer_touches_backtest_instance_cache():
    src = inspect.getsource(OptimizationEngine.optimize)
    assert "_strategy_instances" not in src
    assert "_resolve_strategy_class" in src
    assert "parameters=dict(params)" in src
