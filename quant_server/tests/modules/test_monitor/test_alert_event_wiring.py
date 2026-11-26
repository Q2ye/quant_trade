"""T3-1 接线断言：风控告警发布名必须与告警引擎订阅名一致（防再次写错）。

背景：`AlertEngine` 曾订阅一个带 `monitor.` 前缀的错误名字（无人发布），而 risk 模块发布的是
`risk.alert.triggered`，两个名字永远对不上 → 微信/钉钉/邮件收不到任何风控告警，且没有任何测试能发现。

注意：为了不让"死名字面量"再次进入仓库（死名 0 命中的判据要能长期成立），
本文件里出现的死名一律用字符串拼接，不写字面量。
"""

from __future__ import annotations

import asyncio

from core.engines.system.event_engine import EventEngine
from core.engines.types.entities import EngineConfigEntity

from modules.monitor.engines.alert_engine import AlertEngine
from modules.risk.events.risk_events import RiskAlertTriggeredEvent

#: 历史上写错的死名（拼接，避免本文件被死名 grep 命中）
DEAD_EVENT_NAME = "monitor.risk." + "alert.triggered"


def _event_engine() -> EventEngine:
    """真实的 EventEngine（生产注册表就是它，不能用替身）。"""
    return EventEngine(
        EngineConfigEntity(
            name="event_engine",
            engine_type="event_engine",
            dependencies=[],
            max_retries=3,
            retry_delay=1.0,
            config={},
        )
    )


def _alert_engine() -> AlertEngine:
    """构造一个只用于接线检查的告警引擎（所有通知渠道关闭，环境变量不读）。"""
    config = {
        "name": "alert_engine",
        "config": {
            "wechat_enabled": False,
            "dingtalk_enabled": False,
            "email_enabled": False,
        },
    }
    return AlertEngine(config=config, event_engine=_event_engine())


async def _start_and_stop(engine: AlertEngine) -> None:
    """启动一次（走真实 register 路径），然后等后台任务真正结束再退出。

    `_on_start()` 会 `create_task(_process_loop)`；这里 await 收尾，
    避免"未 await 的 cancel"遗留 pending task（评审 F6）。
    """
    await engine._on_start()
    task = engine._process_task
    if task is not None and not task.done():
        task.cancel()
    if task is not None:
        await asyncio.gather(task, return_exceptions=True)


def test_risk_alert_event_name_is_subscribed_by_alert_engine():
    """发布方的事件名必须出现在订阅方的处理器注册表里（任一测改名都会红）。"""
    engine = _alert_engine()
    published = RiskAlertTriggeredEvent(risk_type="drawdown", message="回撤超限").event_type
    assert published == "risk.alert.triggered"

    asyncio.run(_start_and_stop(engine))

    registered = engine.event_engine._event_handlers
    assert published in registered, f"告警引擎未订阅 {published}，已注册={sorted(registered)}"
    assert DEAD_EVENT_NAME not in registered
    # 另外两个既有订阅名不受影响
    assert "monitor.system.health.changed" in registered
    assert "monitor.trading.signal" in registered


def test_risk_alert_payload_reaches_alert_queue():
    """真实事件对象 → 告警队列字段正确（载荷契约不变）。"""
    engine = _alert_engine()
    event = RiskAlertTriggeredEvent(
        risk_type="position_limit",
        message="单票仓位超限 21%",
        level="critical",
    )
    asyncio.run(engine._handle_risk_alert(event))
    item = engine._event_queue.get_nowait()

    assert item["alert_type"] == "risk_trigger"
    assert item["alert_level"] == "critical"
    assert item["title"] == "[critical] 风险预警 - position_limit"
    assert item["message"] == "单票仓位超限 21%"
    assert item["source_module"] == "monitor.risk_monitor"
    assert item["metadata"]["risk_type"] == "position_limit"


def test_alert_engine_registers_three_event_types():
    """订阅清单固定为三条，防止无意中删掉某条链路。"""
    engine = _alert_engine()
    asyncio.run(_start_and_stop(engine))

    assert sorted(engine.event_engine._event_handlers) == [
        "monitor.system.health.changed",
        "monitor.trading.signal",
        "risk.alert.triggered",
    ]
