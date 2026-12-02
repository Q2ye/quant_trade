# -*- coding: utf-8 -*-
"""T2-6 策略失效降级：规则表 + 动作落地 + 告警事件。

覆盖：
- `strategy_degrade_rules.evaluate`：06 §五 的每条可执行规则、缺声明时进 skipped、
  ``alert_only`` 不动状态。
- `StrategyHealthService.apply_degrade`：写 ``paused`` + 产出告警、失败/缺 id 进 skipped。
- `BusinessMonitorEngine.run_strategy_health_degrade`：发布
  ``monitor.alert.strategy.degraded`` 事件；``_maybe_check_strategy_health`` 每日去重。
"""

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest

from modules.monitor.engines.business_monitor import BusinessMonitorEngine
from modules.monitor.services import strategy_degrade_rules as rules
from modules.monitor.services import strategy_health_service as _shs
from modules.monitor.services.strategy_health_service import (
    STRATEGY_DEGRADED_EVENT,
    StrategyHealthService,
)


@pytest.fixture(autouse=True)
def _as_production(monkeypatch):
    """降级写库默认按生产语义验证（dev 只读行为由 `test_apply_degrade_skips_write_in_dev` 覆盖）。

    S5 复审（2026-12-02）加入「dev 不写共享 strategies.status」守卫后，
    测试进程默认 `ENVIRONMENT` 为空 → 归一为 development，会把写库用例全部跳过；
    故此处显式钉成生产，保持既有用例语义不变。
    """
    monkeypatch.setattr(_shs, "is_production_env", lambda: True)


def _health(**metrics):
    return {"strategy_id": "s1", "name": "测试策略", "status": "healthy", "alerts": [], "metrics": metrics}


# ---------------------------------------------------------------------------
# 规则表
# ---------------------------------------------------------------------------
def test_mdd_over_design_degrades_to_s1():
    grade = rules.evaluate(
        _health(recent_mdd=0.25),
        {rules.DECL_DESIGN_MDD: 0.20},
    )
    codes = [r["code"] for r in grade["rules"]]
    assert codes == ["MDD_OVER_DESIGN"]
    assert grade["status"] == "degraded"
    assert grade["actions"] == [rules.DEGRADE_TO_S1]
    rule = grade["rules"][0]
    assert rule["level"] == rules.LEVEL_CRITICAL
    assert rule["threshold"] == pytest.approx(0.24)


def test_mdd_below_threshold_is_not_flagged():
    grade = rules.evaluate(_health(recent_mdd=0.20), {rules.DECL_DESIGN_MDD: 0.20})
    assert grade["rules"] == []
    # 其余三条规则没有声明/数据 → 全部 skipped → 状态是 unknown（"未评估"≠"已通过"）
    assert grade["status"] == "unknown"


def test_mdd_exactly_at_threshold_is_flagged():
    """06 原文是「≥ 设计 MDD × 1.2」，等值必须触发（边界）。"""
    grade = rules.evaluate(_health(recent_mdd=0.24), {rules.DECL_DESIGN_MDD: 0.20})
    assert [r["code"] for r in grade["rules"]] == ["MDD_OVER_DESIGN"]
    assert grade["status"] == "degraded"


def test_mdd_just_below_threshold_is_not_flagged():
    grade = rules.evaluate(_health(recent_mdd=0.2399), {rules.DECL_DESIGN_MDD: 0.20})
    assert grade["rules"] == []


def test_insufficient_health_is_not_graded():
    """样本不足（3 个交易日也能算出"回撤 40%"）不得降级。"""
    health = _health(recent_mdd=0.45, recent_annual_vol=0.90)
    health["status"] = "insufficient"
    health["alerts"] = ["样本积累中（3 个交易日）"]
    grade = rules.evaluate(health, {rules.DECL_DESIGN_MDD: 0.20, rules.DECL_DESIGN_VOL: 0.30})
    assert grade["status"] == "insufficient"
    assert grade["rules"] == []
    assert grade["actions"] == []
    assert grade["skipped"][0]["code"] == "INSUFFICIENT_SAMPLE"


def test_missing_mdd_data_is_skipped_not_passed():
    """缺绩效数据（recent_mdd=None）必须 skipped，不能当 0% 回撤"判过"。"""
    grade = rules.evaluate(
        _health(recent_mdd=None, recent_annual_vol=0.10),
        {rules.DECL_DESIGN_MDD: 0.20},
    )
    assert [r["code"] for r in grade["rules"]] == []
    reasons = {s["code"]: s["reason"] for s in grade["skipped"]}
    assert "无回撤数据" in reasons["MDD_OVER_DESIGN"]


@pytest.mark.parametrize(
    "strategy_type,expected",
    [
        ("rotation", 0.30),      # 06：避险/轮动 ≤30%
        ("arbitrage", 0.40),     # 赔率型
        ("cta", 0.40),           # 进攻
        ("custom", 0.40),        # 未知类型按最宽上限，避免误停
        ("defense", 0.15),       # 兼容直接传 06 定位词
    ],
)
def test_position_limit_by_real_strategy_type(strategy_type, expected):
    assert rules.position_vol_limit(strategy_type) == pytest.approx(expected)


def test_position_profile_declaration_overrides_type_default():
    assert rules.position_vol_limit("rotation", profile="defense") == pytest.approx(0.15)


def test_rotation_limit_is_30_percent_not_25():
    """现网 live 全是 rotation：按 30% 判，波动 28% 不应被停。"""
    grade = rules.evaluate(
        _health(recent_annual_vol=0.28),
        None,
        strategy_type="rotation",
    )
    assert grade["rules"] == []


def test_rotation_at_31_percent_is_paused():
    grade = rules.evaluate(_health(recent_annual_vol=0.31), None, strategy_type="rotation")
    assert [r["code"] for r in grade["rules"]] == ["VOL_OVER_POSITION"]
    assert grade["rules"][0]["threshold"] == pytest.approx(0.30)


def test_vol_over_position_limit_pauses_new_positions():
    grade = rules.evaluate(
        _health(recent_annual_vol=0.20),
        None,
        strategy_type="defense",
    )
    assert [r["code"] for r in grade["rules"]] == ["VOL_OVER_POSITION"]
    assert grade["actions"] == [rules.PAUSE_NEW_POSITIONS]
    assert grade["rules"][0]["threshold"] == pytest.approx(0.15)


def test_vol_over_design_is_alert_only():
    grade = rules.evaluate(
        _health(recent_annual_vol=0.50),
        {rules.DECL_DESIGN_VOL: 0.30},
    )
    assert [r["action"] for r in grade["rules"]] == [rules.ALERT_ONLY]
    assert grade["status"] == "warning"
    assert rules.ALERT_ONLY not in rules.STATUS_WRITE_ACTIONS


def test_signal_frequency_deviation_pauses():
    grade = rules.evaluate(
        _health(recent_signal_count=3, hist_monthly_signal_avg=4.0),
        None,
        months=3,
    )
    assert [r["code"] for r in grade["rules"]] == ["SIGNAL_FREQ_DEV"]
    assert grade["actions"] == [rules.PAUSE]
    assert grade["rules"][0]["observed"] == pytest.approx(0.75)


def test_health_stop_becomes_pause_action():
    health = _health(recent_mdd=0.35)
    health["status"] = "stop"
    health["alerts"] = ["最大回撤创新高且 > 30%"]
    grade = rules.evaluate(health, {rules.DECL_DESIGN_MDD: 0.20})
    assert [r["code"] for r in grade["rules"]] == ["HEALTH_STOP", "MDD_OVER_DESIGN"]
    assert grade["status"] == "degraded"


def test_missing_declarations_are_skipped_not_guessed():
    grade = rules.evaluate(_health(recent_mdd=0.10), {}, strategy_type="custom")
    assert grade["rules"] == []
    assert grade["actions"] == []
    skipped = {item["code"]: item["reason"] for item in grade["skipped"]}
    assert set(skipped) == {
        "MDD_OVER_DESIGN",
        "VOL_OVER_DESIGN",
        "VOL_OVER_POSITION",
        "SIGNAL_FREQ_DEV",
        "BENCH_UNDERPERF_3M",
        "BACKTEST_2SIGMA",
    }
    assert "未声明" in skipped["MDD_OVER_DESIGN"]
    assert "暂不可执行" in skipped["BACKTEST_2SIGMA"]


def test_malformed_declarations_are_ignored():
    grade = rules.evaluate(
        _health(recent_mdd=0.25, recent_annual_vol=0.30),
        {rules.DECL_DESIGN_MDD: "abc", rules.DECL_DESIGN_VOL: {"v": 0.3}},
        strategy_type="attack",
    )
    skipped = {item["code"] for item in grade["skipped"]}
    assert {"MDD_OVER_DESIGN", "VOL_OVER_DESIGN"} <= skipped
    # attack 上限 0.40 > 0.30，不触发
    assert grade["rules"] == []


def test_position_vol_limit_prefers_explicit_declaration():
    assert rules.position_vol_limit("defense", 0.50) == pytest.approx(0.50)
    assert rules.position_vol_limit("defense", None) == pytest.approx(0.15)
    assert rules.position_vol_limit("unknown", None) is None
    assert rules.position_vol_limit("defense", -0.1) == pytest.approx(0.15)


# ---------------------------------------------------------------------------
# 动作落地
# ---------------------------------------------------------------------------
class _FakeRepo:
    def __init__(self, ok=True):
        self.ok = ok
        self.calls = []

    async def update_strategy_status(self, strategy_id, status):
        self.calls.append((strategy_id, status))
        return self.ok


def _degraded_result(**overrides):
    result = {
        "strategy_id": "s1",
        "name": "测试策略",
        "status": "healthy",
        "alerts": [],
        "metrics": {"recent_mdd": 0.30},
        "degrade": {
            "status": "degraded",
            "actions": [rules.DEGRADE_TO_S1],
            "rules": [
                {
                    "code": "MDD_OVER_DESIGN",
                    "level": rules.LEVEL_CRITICAL,
                    "action": rules.DEGRADE_TO_S1,
                    "message": "近段回撤 30.00% ≥ 设计 MDD 20.00% × 1.2（24.00%）",
                }
            ],
            "skipped": [],
        },
    }
    result.update(overrides)
    return result


def test_apply_degrade_pauses_and_builds_alert():
    repo = _FakeRepo()
    outcome = asyncio.run(StrategyHealthService.apply_degrade(None, [_degraded_result()], repository=repo))
    assert repo.calls == [("s1", "paused")]
    assert outcome["degraded"][0]["actions"] == [rules.DEGRADE_TO_S1]
    assert outcome["degraded"][0]["status_updated"] is True
    assert outcome["alerts"][0]["event_type"] == STRATEGY_DEGRADED_EVENT
    assert outcome["alerts"][0]["level"] == rules.LEVEL_CRITICAL
    assert outcome["skipped"] == []


def test_apply_degrade_skips_write_in_dev(monkeypatch):
    """S5 复审：dev 进程巡检的是共享表里的生产 running 实例，不得写 paused。"""
    monkeypatch.setattr(_shs, "is_production_env", lambda: False)
    repo = _FakeRepo()
    outcome = asyncio.run(
        StrategyHealthService.apply_degrade(None, [_degraded_result()], repository=repo)
    )
    assert repo.calls == []
    assert outcome["degraded"] == []
    assert outcome["alerts"] == []
    assert outcome["skipped"][0]["strategy_id"] == "s1"
    assert "开发环境只读" in outcome["skipped"][0]["reason"]
    assert outcome["skipped"][0]["actions"] == [rules.DEGRADE_TO_S1]


def test_apply_degrade_ignores_alert_only():
    result = _degraded_result()
    result["degrade"] = {
        "status": "warning",
        "actions": [rules.ALERT_ONLY],
        "rules": [
            {
                "code": "VOL_OVER_DESIGN",
                "level": rules.LEVEL_WARNING,
                "action": rules.ALERT_ONLY,
                "message": "波动放大",
            }
        ],
        "skipped": [],
    }
    repo = _FakeRepo()
    outcome = asyncio.run(StrategyHealthService.apply_degrade(None, [result], repository=repo))
    assert repo.calls == []
    assert outcome["degraded"] == []
    assert outcome["alerts"] == []


def test_apply_degrade_reports_update_failure():
    repo = _FakeRepo(ok=False)
    outcome = asyncio.run(StrategyHealthService.apply_degrade(None, [_degraded_result()], repository=repo))
    # 没写成功就不能算"已降级"，否则计数方会把失败当成功
    assert outcome["degraded"] == []
    assert outcome["alerts"] == []
    assert outcome["skipped"][0]["strategy_id"] == "s1"
    assert "未更新" in outcome["skipped"][0]["reason"]


def test_apply_degrade_isolates_repository_exception():
    """单条写库异常不能拖垮整轮（M-8）。"""
    class _BoomRepo:
        def __init__(self):
            self.calls = []

        async def update_strategy_status(self, strategy_id, status):
            self.calls.append((strategy_id, status))
            if strategy_id == "s1":
                raise RuntimeError("db down")
            return True

    repo = _BoomRepo()
    results = [_degraded_result(strategy_id="s1"), _degraded_result(strategy_id="s2")]
    outcome = asyncio.run(StrategyHealthService.apply_degrade(None, results, repository=repo))
    assert [d["strategy_id"] for d in outcome["degraded"]] == ["s2"]
    assert outcome["skipped"][0]["strategy_id"] == "s1"
    assert "db down" in outcome["skipped"][0]["reason"]
    assert len(repo.calls) == 2


def _real_strategy(strategy_type="rotation", **params):
    return SimpleNamespace(
        id="s1",
        name="测试策略",
        strategy_type=SimpleNamespace(value=strategy_type),
        parameters=params,
    )


def test_with_degrade_uses_declarations_from_strategy_parameters():
    """声明值由 check_all 从 strategy_parameters 读出后传入（B2）。"""
    health = _health(recent_mdd=0.30)
    strategy = _real_strategy()
    out = StrategyHealthService._with_degrade(
        health, strategy, declarations={rules.DECL_DESIGN_MDD: 0.20}
    )
    assert out["degrade"]["status"] == "degraded"
    assert [r["code"] for r in out["degrade"]["rules"]][0] == "MDD_OVER_DESIGN"


def test_with_degrade_without_declarations_does_not_guess():
    out = StrategyHealthService._with_degrade(_health(recent_mdd=0.30), _real_strategy())
    assert out["degrade"]["rules"] == []
    reasons = {s["code"]: s["reason"] for s in out["degrade"]["skipped"]}
    assert "未声明" in reasons["MDD_OVER_DESIGN"]


def test_apply_degrade_skips_result_without_strategy_id():
    result = _degraded_result(strategy_id="")
    repo = _FakeRepo()
    outcome = asyncio.run(StrategyHealthService.apply_degrade(None, [result], repository=repo))
    assert repo.calls == []
    assert outcome["skipped"][0]["reason"] == "缺少 strategy_id"


# ---------------------------------------------------------------------------
# 引擎接线
# ---------------------------------------------------------------------------
@asynccontextmanager
async def _fake_session_factory():
    """与生产契约一致：`sm.get_session` 是 asynccontextmanager（B1）。"""
    yield SimpleNamespace()


def _make_engine(monkeypatch, collected, check_results, outcome):
    async def fake_check_all(session, months=3):
        return check_results

    async def fake_apply_degrade(session, results, repository=None):
        return outcome

    monkeypatch.setattr(StrategyHealthService, "check_all", staticmethod(fake_check_all))
    monkeypatch.setattr(StrategyHealthService, "apply_degrade", staticmethod(fake_apply_degrade))

    engine = BusinessMonitorEngine(
        config={"name": "business_monitor"},
        event_engine=None,
        db_session_factory=_fake_session_factory,
    )

    async def fake_publish(event_type, data):
        collected.append((event_type, data))

    monkeypatch.setattr(engine, "_publish_event", fake_publish)
    return engine


def test_engine_publishes_degrade_event(monkeypatch):
    collected = []
    outcome = {"degraded": [{"strategy_id": "s1"}], "alerts": [{"strategy_id": "s1"}], "skipped": []}
    engine = _make_engine(monkeypatch, collected, [_degraded_result()], outcome)
    result = asyncio.run(engine.run_strategy_health_degrade())
    assert result is outcome
    assert len(collected) == 1
    event_type, data = collected[0]
    assert event_type == STRATEGY_DEGRADED_EVENT
    assert data["alerts"][0]["strategy_id"] == "s1"


def test_engine_does_not_publish_when_no_alerts(monkeypatch):
    collected = []
    outcome = {"degraded": [], "alerts": [], "skipped": []}
    engine = _make_engine(monkeypatch, collected, [], outcome)
    asyncio.run(engine.run_strategy_health_degrade())
    assert collected == []


def test_engine_publishes_strategy_paused_for_degraded(monkeypatch):
    """降级必须发 `strategy.paused`，否则运行中的进程不会停（B-2）。"""

    class _FakeEventEngine:
        def __init__(self):
            self.events = []

        async def put(self, event):
            self.events.append(event)

    collected = []
    outcome = {
        "degraded": [
            {"strategy_id": "s1", "name": "测试策略", "actions": [rules.DEGRADE_TO_S1]}
        ],
        "alerts": [{"strategy_id": "s1"}],
        "skipped": [],
    }
    fake_engine = _FakeEventEngine()
    engine = _make_engine(monkeypatch, collected, [_degraded_result()], outcome)
    engine.event_engine = fake_engine

    result = asyncio.run(engine.run_strategy_health_degrade())
    assert result["paused_events"] == 1
    assert len(fake_engine.events) == 1
    event = fake_engine.events[0]
    assert event.metadata.event_type == "strategy.paused"
    assert event.data["strategy_id"] == "s1"
    assert event.data["reason"].startswith("health_degrade:")
    assert event.metadata.source == "monitor"


def test_engine_warns_when_no_event_engine(monkeypatch, caplog):
    """没有 EventEngine 时不能假装已生效：只写库 + 告警日志。"""
    outcome = {
        "degraded": [{"strategy_id": "s1", "name": "测试策略", "actions": [rules.DEGRADE_TO_S1]}],
        "alerts": [{"strategy_id": "s1"}],
        "skipped": [],
    }
    engine = _make_engine(monkeypatch, [], [_degraded_result()], outcome)
    result = asyncio.run(engine.run_strategy_health_degrade())
    assert result["paused_events"] == 0
    assert "进程内状态不会同步" in caplog.text


def test_maybe_check_runs_at_most_once_per_day(monkeypatch):
    collected = []
    outcome = {"degraded": [], "alerts": [], "skipped": []}
    engine = _make_engine(monkeypatch, collected, [], outcome)

    calls = []

    async def fake_run():
        calls.append(1)
        return outcome

    monkeypatch.setattr(engine, "run_strategy_health_degrade", fake_run)
    asyncio.run(engine._maybe_check_strategy_health())
    asyncio.run(engine._maybe_check_strategy_health())
    assert len(calls) == 1


def test_maybe_check_failure_does_not_mark_day_done():
    """真实失败路径：工厂抛错 → 不置"今日已检查"，下一轮仍会重试（B-1）。"""
    attempts = []

    @asynccontextmanager
    async def boom_factory():
        attempts.append(1)
        raise RuntimeError("session factory down")
        yield  # pragma: no cover - 不可达，仅为生成器语法

    engine = BusinessMonitorEngine(
        config={"name": "business_monitor"},
        event_engine=None,
        db_session_factory=boom_factory,
    )
    asyncio.run(engine._maybe_check_strategy_health())
    asyncio.run(engine._maybe_check_strategy_health())
    assert len(attempts) == 2
    assert engine._last_health_check_date is None


def test_without_session_factory_is_reported_as_failed():
    """未注入工厂 → failed=True（调用方据此不置已检查标记），且不抛。"""
    engine = BusinessMonitorEngine(config={"name": "business_monitor"}, event_engine=None)
    outcome = asyncio.run(engine.run_strategy_health_degrade())
    assert outcome["failed"] is True
    assert outcome["skipped"][0]["reason"] == "无数据库会话工厂"
    asyncio.run(engine._maybe_check_strategy_health())
    assert engine._last_health_check_date is None


def test_check_all_attaches_degrade(monkeypatch):
    """`check_all` 必须真的把降级结论挂到结果上（M16 变异点）。"""
    from shared.database.repositories.strategy.management.strategy_repo import StrategyRepository

    strategy = _real_strategy()

    async def fake_active(self):
        return [strategy]

    async def fake_analyze(s, session, months):
        return _health(recent_mdd=0.30)

    async def fake_load(session, ids):
        return {"s1": {rules.DECL_DESIGN_MDD: 0.20}}

    monkeypatch.setattr(StrategyRepository, "get_active_strategies", fake_active)
    monkeypatch.setattr(StrategyHealthService, "_analyze", staticmethod(fake_analyze))
    monkeypatch.setattr(StrategyHealthService, "_load_declarations", staticmethod(fake_load))

    results = asyncio.run(StrategyHealthService.check_all(session=SimpleNamespace()))
    assert len(results) == 1
    assert results[0]["degrade"]["status"] == "degraded"
    assert results[0]["degrade"]["actions"] == [rules.DEGRADE_TO_S1]


def test_aggregate_and_publish_triggers_health_check(monkeypatch):
    """聚合循环必须调到健康巡检（M18 变异点），且巡检失败不影响指标事件。"""
    from modules.monitor.services.business_service import BusinessMonitorService

    engine = BusinessMonitorEngine(config={"name": "business_monitor"}, event_engine=None)
    calls = []

    async def fake_metrics(session=None, start_date=None, end_date=None):
        return {"strategy": {"active_strategies": 1}}

    async def fake_health():
        calls.append(1)
        raise RuntimeError("health down")

    published = []

    async def fake_publish(event_type, data):
        published.append(event_type)

    monkeypatch.setattr(BusinessMonitorService, "aggregate_metrics", staticmethod(fake_metrics))
    monkeypatch.setattr(engine, "run_strategy_health_degrade", fake_health)
    monkeypatch.setattr(engine, "_publish_event", fake_publish)

    metrics = asyncio.run(engine.aggregate_and_publish())
    assert metrics["strategy"]["active_strategies"] == 1
    assert calls == [1]
    assert published == ["monitor.business.metrics.updated"]


# ---------------------------------------------------------------------------
# 复审补测（B-2 / M-1 / M-2 / M-3 边界）
# ---------------------------------------------------------------------------
def test_vol_exactly_at_position_limit_is_not_paused():
    """06 写「≤30%」：恰好 30.0% 不应触发（否则边界会误停）。"""
    grade = rules.evaluate(
        _health(recent_annual_vol=0.30),
        None,
        strategy_type="rotation",
    )
    assert grade["rules"] == []


def test_signal_frequency_exactly_50_percent_is_not_paused():
    """「偏离 >50%」：恰好 50%（4.5/月 vs 3.0/月）不触发。"""
    grade = rules.evaluate(
        _health(recent_annual_vol=0.10, recent_signal_count=4.5, hist_monthly_signal_avg=1.0),
        None,
        strategy_type="rotation",
        months=3,
    )
    assert grade["rules"] == []


def test_pause_action_is_written_to_status():
    """`pause` 动作（信号频率偏离）也必须真的落库（M4 变异点）。"""
    result = _degraded_result()
    result["degrade"] = {
        "status": "warning",
        "actions": [rules.PAUSE],
        "rules": [
            {
                "code": "SIGNAL_FREQ_DEV",
                "level": rules.LEVEL_WARNING,
                "action": rules.PAUSE,
                "message": "信号频率偏离 60%",
            }
        ],
        "skipped": [],
    }
    repo = _FakeRepo()
    outcome = asyncio.run(StrategyHealthService.apply_degrade(None, [result], repository=repo))
    assert repo.calls == [("s1", "paused")]
    assert outcome["degraded"][0]["actions"] == [rules.PAUSE]


def test_check_strategy_health_loads_declarations(monkeypatch):
    """单策略查询路径也必须读声明（M-1），否则声明类规则恒 skipped。"""
    from shared.database.repositories.strategy.management.strategy_repo import StrategyRepository

    strategy = _real_strategy()
    loaded = []

    async def fake_get_by_id(self, strategy_id):
        return strategy

    async def fake_analyze(s, session, months):
        return _health(recent_mdd=0.30)

    async def fake_load(session, ids):
        loaded.append(list(ids))
        return {"s1": {rules.DECL_DESIGN_MDD: 0.20}}

    monkeypatch.setattr(StrategyRepository, "get_by_id", fake_get_by_id)
    monkeypatch.setattr(StrategyHealthService, "_analyze", staticmethod(fake_analyze))
    monkeypatch.setattr(StrategyHealthService, "_load_declarations", staticmethod(fake_load))

    result = asyncio.run(
        StrategyHealthService.check_strategy_health(SimpleNamespace(), "s1")
    )
    assert loaded == [["s1"]]
    assert result["degrade"]["status"] == "degraded"


class _SqliteSession:
    """把同步 sqlite 连接包成 `_load_declarations` 需要的 `async execute`。"""

    def __init__(self, engine):
        self._engine = engine

    async def execute(self, stmt, params=None):
        with self._engine.connect() as conn:
            result = conn.execute(stmt, params or {})
            return SimpleNamespace(all=lambda: result.all())


def test_load_declarations_reads_real_sql():
    """真实 SQL 路径（表名/列名/expanding IN/JSON 文本），锁住 B2 的载体（M-2）。"""
    from sqlalchemy import create_engine, text

    engine = create_engine("sqlite://")
    with engine.begin() as conn:
        conn.execute(
            text(
                "CREATE TABLE strategy_parameters ("
                "strategy_id VARCHAR(36), param_name VARCHAR(64), param_value TEXT)"
            )
        )
        conn.execute(
            text(
                "INSERT INTO strategy_parameters (strategy_id, param_name, param_value) VALUES "
                "('s1', 'design_max_drawdown', '0.15'), "
                "('s1', 'design_annual_vol', '0.30'), "
                "('s1', 'position_profile', 'defense'), "
                "('s2', 'design_max_drawdown', '0.25'), "
                "('s1', 'unrelated_param', '9.9')"
            )
        )

    out = asyncio.run(
        StrategyHealthService._load_declarations(_SqliteSession(engine), ["s1", "s2"])
    )
    assert out["s1"] == {
        "design_max_drawdown": pytest.approx(0.15),
        "design_annual_vol": pytest.approx(0.30),
        "position_profile": "defense",
    }, "只应取四个声明键，且 JSON 文本要还原"
    assert out["s2"] == {"design_max_drawdown": pytest.approx(0.25)}


def test_load_declarations_returns_empty_on_bad_session():
    """读声明失败不能抛——巡检要能继续跑（fail-open 到"未声明"）。"""

    class _BoomSession:
        async def execute(self, stmt):
            raise RuntimeError("relation does not exist")

    assert asyncio.run(StrategyHealthService._load_declarations(_BoomSession(), ["s1"])) == {}


# ---------------------------------------------------------------------------
# 第三轮评审补测（P1 缺 MDD / P1 巡检异常 / P2 事务回滚）
# ---------------------------------------------------------------------------
def test_analyze_keeps_recent_mdd_none_when_all_missing(monkeypatch):
    """20+ 日绩效但 `max_drawdown` 全 NULL：`recent_mdd` 必须保持 None，
    让 MDD 规则显式 skipped，而不是被折成 0.0 静默通过（P1 / 变异 M-d）。"""
    import datetime as dt

    from shared.database.repositories.account.asset.strategy_daily_performance_repo import (
        StrategyDailyPerformanceRepository,
    )
    from shared.database.repositories.strategy.signal.signal_repo import SignalRepository

    base = dt.date(2026, 1, 1)

    def _rows(n, mdd):
        return [
            SimpleNamespace(
                trade_date=base + dt.timedelta(days=i),
                total_return=0.001 * i,
                max_drawdown=mdd,
                annual_volatility=0.10,
                daily_return=0.001,
            )
            for i in range(n)
        ]

    async def fake_perf(self, strategy_id, start_date, end_date):
        # `_analyze` 依次取 recent / history / year_ago 三段
        self.calls = getattr(self, "calls", 0) + 1
        return _rows(25, None)

    async def fake_sigs(self, start_time=None, end_time=None, strategy_ids=None):
        return []

    monkeypatch.setattr(
        StrategyDailyPerformanceRepository, "get_strategy_performance", fake_perf
    )
    monkeypatch.setattr(SignalRepository, "get_by_time_range", fake_sigs)

    out = asyncio.run(
        StrategyHealthService._analyze(_real_strategy(), SimpleNamespace(), 3)
    )
    assert out["metrics"]["recent_mdd"] is None

    grade = rules.evaluate(out, {rules.DECL_DESIGN_MDD: 0.10})
    assert [r["code"] for r in grade["rules"] if r["code"] == "MDD_OVER_DESIGN"] == []
    assert any(s["code"] == "MDD_OVER_DESIGN" for s in grade["skipped"])


def test_engine_reports_failed_when_check_all_raises(monkeypatch):
    """`check_all` 抛异常时 `run_strategy_health_degrade` 必须返回 failed=True
    （否则失败当天被标记完成、不再重试；变异 M-h）。"""

    async def fake_session_factory():
        yield SimpleNamespace()

    engine = BusinessMonitorEngine(
        config={"name": "business_monitor"},
        event_engine=None,
        db_session_factory=fake_session_factory,
    )

    async def boom(session=None):
        raise RuntimeError("db down")

    monkeypatch.setattr(StrategyHealthService, "check_all", staticmethod(boom))
    outcome = asyncio.run(engine.run_strategy_health_degrade())
    assert outcome["failed"] is True
    assert any("巡检异常" in s.get("reason", "") for s in outcome["skipped"])


def test_apply_degrade_aborts_batch_on_db_error():
    """DB 级失败（`RepositoryError` 已 rollback 整个事务）时不能把先前的策略
    报成 degraded —— 必须中止整批并返回 failed=True（P2）。"""
    from shared.database.repositories.types import RepositoryError

    class _RollbackRepo:
        def __init__(self):
            self.calls = []

        async def update_strategy_status(self, strategy_id, status):
            self.calls.append(strategy_id)
            if strategy_id == "s2":
                raise RepositoryError("serialization failure")
            return True

    results = [dict(_degraded_result(), strategy_id="s1"),
               dict(_degraded_result(), strategy_id="s2")]
    repo = _RollbackRepo()
    outcome = asyncio.run(
        StrategyHealthService.apply_degrade(None, results, repository=repo)
    )
    assert repo.calls == ["s1", "s2"]
    assert outcome["failed"] is True
    assert outcome["degraded"] == [], "s1 的写已被回滚，不能报成 degraded"
    assert outcome["alerts"] == []
