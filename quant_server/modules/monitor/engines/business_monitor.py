# -*- coding: utf-8 -*-
"""
业务监控引擎

继承 EngineBase，周期性聚合业务指标（交易量、PnL、策略绩效）。
可通过 session 连接数据库查询，也可接收外部推送的指标数据。

订阅事件：无（主动聚合 + 可接收外部推送）
发布事件：monitor.business.metrics.updated
"""

import asyncio
import logging
from datetime import date
from typing import Any, Dict, Optional

from core.engines.base.engine_base import EngineBase
from core.engines.types.entities import EngineConfigEntity
from core.engines.types.enums import EngineType
from modules.monitor.constants import ModuleConfig
from modules.monitor.services.business_service import BusinessMonitorService
from modules.monitor.services.strategy_health_service import (
	STRATEGY_DEGRADED_EVENT,
	StrategyHealthService,
)

logger = logging.getLogger(__name__)


class BusinessMonitorEngine(EngineBase):
	"""业务监控引擎 — 定时聚合业务指标"""

	def __init__ (
			self,
			config: Optional[Dict[str, Any]] = None,
			event_engine=None,
			db_session_factory=None,
	):
		cfg = config or {}
		config_obj = EngineConfigEntity(
			name=cfg.get("name", "business_monitor"),
			engine_type="business_monitor",
			dependencies=cfg.get("dependencies", []),
			max_retries=cfg.get("max_retries", 3),
			retry_delay=cfg.get("retry_delay", 1.0),
			config=cfg,
		)
		super().__init__(config=config_obj, event_engine=event_engine)

		self._aggregate_interval = cfg.get(
			"business_metrics_interval", ModuleConfig.BUSINESS_METRICS_INTERVAL
		)
		self._db_session_factory = db_session_factory
		self._last_metrics: Dict[str, Any] = {}
		self._aggregate_task: Optional[asyncio.Task] = None
		# 策略健康巡检（T2-6）：每天只跑一次，避免与指标聚合同频空转
		self._last_health_check_date: Optional[date] = None

	@property
	def engine_type (self) -> EngineType:
		return EngineType.CUSTOM

	async def _on_initialize (self) -> None:
		logger.info("业务监控引擎初始化")

	async def _on_start (self) -> None:
		logger.info(f"业务监控引擎启动，聚合间隔: {self._aggregate_interval}s")
		self._aggregate_task = asyncio.create_task(
			self._aggregation_loop(),
			name="business_monitor_aggregate",
		)

	async def _on_stop (self) -> None:
		logger.info("业务监控引擎停止")
		if self._aggregate_task:
			self._aggregate_task.cancel()
			try:
				await self._aggregate_task
			except asyncio.CancelledError:
				pass
			self._aggregate_task = None

	async def _aggregation_loop (self) -> None:
		while self.record.status.value == "running":
			try:
				await self.aggregate_and_publish()
				await asyncio.sleep(self._aggregate_interval)
			except asyncio.CancelledError:
				break
			except Exception as e:
				logger.error(f"业务指标聚合异常: {e}")
				await asyncio.sleep(min(self._aggregate_interval, 30))

	async def aggregate_and_publish (self) -> Dict[str, Any]:
		"""执行一次聚合并发布事件"""
		# 会话契约与 AlertEngine 一致：`async with factory()`（`sm.get_session` 是
		# `@asynccontextmanager`）。早前的 `await factory()` 在注入真实工厂后必抛
		# TypeError，被 `except` 吞成"获取数据库会话失败"（2026-11-27 一并修）。
		if self._db_session_factory:
			try:
				async with self._db_session_factory() as session:
					metrics = await BusinessMonitorService.aggregate_metrics(session=session)
			except Exception as e:
				logger.warning(f"获取数据库会话失败: {e}")
				metrics = await BusinessMonitorService.aggregate_metrics(session=None)
		else:
			metrics = await BusinessMonitorService.aggregate_metrics(session=None)

		self._last_metrics = metrics

		await self._publish_event("monitor.business.metrics.updated", {
			"metrics": metrics,
		})

		# 策略健康巡检 + 降级（T2-6，每天一次；失败不影响指标聚合）
		await self._maybe_check_strategy_health()

		return metrics

	async def run_strategy_health_degrade (self) -> Dict[str, Any]:
		"""执行一次策略健康巡检 + 失效降级，并把告警作为事件发布。

		数据来源：`StrategyHealthService.check_all`（只读绩效/信号）；
		动作：`apply_degrade` 把触及阈值（06 §五）的策略置为 ``paused``，随后对每个
		真正被降级的策略发布 ``strategy.paused`` 事件——**必须发事件**，否则
		`StrategyManager` 的内存 `running_states` 不变，运行中的进程会继续交易
		（它每日入口不重读 `strategies.status`；B-2，2026-11-27 复审）。
		告警：``monitor.alert.strategy.degraded``（无 event_engine 时静默跳过）。

		Returns:
		    带 ``failed`` 标记的结果字典；``failed=True`` 时调用方**不得**标记当日已检查。
		"""
		if not self._db_session_factory:
			logger.warning("策略健康巡检跳过：未注入数据库会话工厂（monitor 模块初始化未传 db_session_factory）")
			return {
				"failed": True,
				"degraded": [],
				"alerts": [],
				"skipped": [{"reason": "无数据库会话工厂"}],
			}

		# 会话契约与 AlertEngine 一致（`alert_engine.py:162`）：`sm.get_session` 是
		# `@asynccontextmanager`，必须 `async with`，退出时才 `commit`。
		# 早前写成 `await self._db_session_factory()` 是错的（B1，2026-11-27 评审）。
		try:
			async with self._db_session_factory() as session:
				results = await StrategyHealthService.check_all(session)
				outcome = await StrategyHealthService.apply_degrade(session, results)
		except Exception as e:
			logger.error("策略健康巡检失败（本轮不置已检查标记，下轮重试）: %s", e)
			return {
				"failed": True,
				"degraded": [],
				"alerts": [],
				"skipped": [{"reason": "巡检异常", "detail": str(e)}],
			}

		# 让降级在运行进程中立即生效：发布 strategy.paused，由 StrategyManager
		# `_on_strategy_pause_requested` → `pause_strategy` 同步内存状态。
		paused_events = 0
		for item in outcome.get("degraded") or []:
			if await self._publish_strategy_paused(item):
				paused_events += 1
		outcome["paused_events"] = paused_events

		if outcome.get("alerts"):
			await self._publish_event(STRATEGY_DEGRADED_EVENT, {
				"degraded": outcome.get("degraded") or [],
				"alerts": outcome.get("alerts") or [],
			})
			logger.warning(
				"策略失效降级：%d 个策略被暂停，%d 条告警",
				len(outcome.get("degraded") or []),
				len(outcome.get("alerts") or []),
			)

		outcome["failed"] = False
		return outcome

	async def _publish_strategy_paused (self, item: Dict[str, Any]) -> bool:
		"""发布 ``strategy.paused`` 事件（跨模块契约类，懒导入，失败只告警）。"""
		if self.event_engine is None:
			logger.warning(
				"策略已写库 paused，但未挂载 EventEngine：进程内状态不会同步"
				"（strategy=%s）", item.get("strategy_id")
			)
			return False
		try:
			from modules.strategy.events.lifecycle_events import StrategyPausedEvent
		except ImportError as e:  # 依赖方向：事件契约类放在 core/strategy events
			logger.warning("无法发布 strategy.paused（导入失败）: %s", e)
			return False

		event = StrategyPausedEvent(
			strategy_id=str(item.get("strategy_id") or ""),
			user_id="system",
			strategy_name=str(item.get("name") or ""),
			reason="health_degrade:" + ",".join(
				str(a) for a in (item.get("actions") or [])
			),
			source="monitor",
		)
		try:
			await self.event_engine.put(event)
			return True
		except Exception as e:  # noqa: BLE001 - 事件发布失败不影响已完成的写库
			logger.error("发布 strategy.paused 失败 strategy=%s: %s", item.get("strategy_id"), e)
			return False

	async def _maybe_check_strategy_health (self) -> None:
		"""每个自然日最多执行一次健康巡检；**失败不标记**，下一轮重试。"""
		today = date.today()
		if self._last_health_check_date == today:
			return
		try:
			outcome = await self.run_strategy_health_degrade()
		except Exception as e:  # noqa: BLE001 - 巡检异常不阻断指标聚合
			logger.error("策略健康巡检异常（不置已检查标记）: %s", e)
			return
		if outcome.get("failed"):
			logger.warning("策略健康巡检未成功，保留当日重试机会")
			return
		self._last_health_check_date = today

	async def get_latest_metrics (self) -> Dict[str, Any]:
		"""获取最新业务指标"""
		return dict(self._last_metrics)
