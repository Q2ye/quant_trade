# -*- coding: utf-8 -*-
"""
策略健康度监控服务（无状态）

对应 `docs/00-核心策略体系/基建设计.md` §三（策略失效监控）。
对每个运行中的策略进行月度体检，输出 healthy / warning / stop 分级 + 预警原因。

数据来源（只读，复用现有 Repository）：
- strategies（运行中策略清单）        → StrategyRepository.get_active_strategies()
- strategy_daily_performance（实盘净值） → StrategyDailyPerformanceRepository
- signals（信号频率）                → SignalRepository.get_by_time_range()
"""

import json
import logging
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from sqlalchemy import bindparam, text
from sqlalchemy.ext.asyncio import AsyncSession

from shared.database.repositories.account.asset.strategy_daily_performance_repo import (
    StrategyDailyPerformanceRepository,
)
from shared.database.repositories.strategy.management.strategy_repo import (
    StrategyRepository,
)
from shared.database.repositories.strategy.signal.signal_repo import (
    SignalRepository,
)
from shared.database.repositories.types import RepositoryError
from shared.utils.env_context import is_production_env

from modules.monitor.services.strategy_degrade_rules import (
    DECL_DESIGN_MDD,
    DECL_DESIGN_VOL,
    DECL_POSITION_LIMIT,
    DECL_POSITION_PROFILE,
    STATUS_WRITE_ACTIONS,
    evaluate,
)

logger = logging.getLogger(__name__)

#: 降级事件（由 monitor 引擎发布；名字沿用 `{module}.{domain}.{action}.{status}`）
STRATEGY_DEGRADED_EVENT = "monitor.alert.strategy.degraded"


class StrategyHealthService:
	"""策略健康度检查 — 无状态纯计算，不持有事件引擎引用"""

	@staticmethod
	async def check_all(session: AsyncSession, months: int = 3) -> List[Dict[str, Any]]:
		"""检查所有运行中策略的健康状态。"""
		strategy_repo = StrategyRepository(session)
		active = await strategy_repo.get_active_strategies()
		declarations = await StrategyHealthService._load_declarations(
			session, [str(getattr(s, "id", "")) for s in active]
		)
		results = []
		for s in active:
			sid = str(getattr(s, "id", ""))
			results.append(
				StrategyHealthService._with_degrade(
					await StrategyHealthService._analyze(s, session, months),
					s,
					months,
					declarations=declarations.get(sid) or {},
				)
			)
		return results

	@staticmethod
	async def check_strategy_health(
			session: AsyncSession,
			strategy_id: str,
			months: int = 3,
	) -> Dict[str, Any]:
		"""检查单个策略的健康状态。"""
		strategy_repo = StrategyRepository(session)
		strategy = await strategy_repo.get_by_id(strategy_id)
		if strategy is None:
			return {"strategy_id": strategy_id, "name": "未知策略", "status": "not_found",
			        "alerts": ["策略不存在"], "metrics": {}}
		# M-1（2026-11-27 复审）：单策略路径也必须读 `strategy_parameters`，
		# 否则声明类规则恒 skipped，与批量巡检结论不一致。
		declarations = await StrategyHealthService._load_declarations(
			session, [str(strategy_id)]
		)
		return StrategyHealthService._with_degrade(
			await StrategyHealthService._analyze(strategy, session, months),
			strategy,
			months,
			declarations=declarations.get(str(strategy_id)) or {},
		)

	@staticmethod
	async def _load_declarations(
			session: AsyncSession, strategy_ids: List[str]
	) -> Dict[str, Dict[str, Any]]:
		"""批量读取策略声明值（`strategy_parameters` 表）。

		为什么必须查这张表：`strategies` 表**没有** `parameters` 列
		（2026-11-27 核实：information_schema 计数 0、ORM `Strategy` 无该属性），
		声明值真实载体是 `strategy_parameters`（`param_name` / `param_value` JSONB），
		与 T2-5 的 `target_capital` 同一张表。

		只取本规则用到的四个键；`param_value` 可能是 JSON 文本（不同方言/driver 差异），
		统一尝试 `json.loads` 还原，失败则保留原值交给 `_number` 处理。
		"""
		if not strategy_ids:
			return {}
		names = [
			DECL_DESIGN_MDD,
			DECL_DESIGN_VOL,
			DECL_POSITION_LIMIT,
			DECL_POSITION_PROFILE,
		]
		stmt = (
			text(
				"SELECT strategy_id, param_name, param_value "
				"FROM strategy_parameters "
				"WHERE strategy_id IN :ids AND param_name IN :names"
			)
			.bindparams(
				bindparam("ids", expanding=True),
				bindparam("names", expanding=True),
			)
		)
		try:
			rows = (await session.execute(stmt, {"ids": strategy_ids, "names": names})).all()
		except Exception as exc:  # noqa: BLE001 - 读声明失败不应打断体检
			logger.warning("读取策略声明值失败（降级规则将只按既有告警判定）: %s", exc)
			return {}
		out: Dict[str, Dict[str, Any]] = {}
		for row in rows:
			sid = str(row[0])
			name = str(row[1])
			value = row[2]
			if isinstance(value, str):
				try:
					value = json.loads(value)
				except (TypeError, ValueError):
					pass
			out.setdefault(sid, {})[name] = value
		return out

	@staticmethod
	def _with_degrade(
			result: Dict[str, Any],
			strategy,
			months: int = 3,
			declarations: Optional[Dict[str, Any]] = None,
	) -> Dict[str, Any]:
		"""附上降级动作（T2-6）：把体检结论翻译成「该做什么」。

		``declarations`` 必须由调用方从 `strategy_parameters` 读出（见
		`_load_declarations`）——`strategies` 表没有 `parameters` 列，任何
		`getattr(strategy, "parameters")` 都是虚构载体（B2，2026-11-27 评审）。
		缺失即未声明，规则进 skipped。
		返回值结构：``result["degrade"] = {"status", "actions", "rules", "skipped"}``。
		"""
		if not isinstance(declarations, dict):
			declarations = {}
		strategy_type = getattr(strategy, "strategy_type", None)
		strategy_type = getattr(strategy_type, "value", strategy_type)
		result["degrade"] = evaluate(
			result,
			declarations,
			strategy_type=strategy_type,
			months=months,
		)
		return result

	@staticmethod
	async def apply_degrade(
			session: AsyncSession,
			results: List[Dict[str, Any]],
			repository: Optional[StrategyRepository] = None,
	) -> Dict[str, Any]:
		"""执行降级动作（T2-6）：把 ``paused`` 写进 `strategies.status`，并产出告警。

		只对「需要写库」的动作生效（`degrade_to_s1` / `pause_new_positions` / `pause`）；
		``alert_only`` 只产告警、不动状态。⚠️ 仓库层当前**不做状态比对**（已 `paused`
		的策略仍返回 ``updated=True``），因巡检只取 `status='running'` 故暂不可达；
		状态比对登记 T2-6.1。DB 级写库失败会回滚整事务，此时整批中止并返回
		``failed=True``（不报 degraded、不发暂停事件）。

		Returns:
		    ``{"degraded": [...], "alerts": [...], "skipped": [...]}``
		"""
		repo = repository or StrategyRepository(session)
		degraded: List[Dict[str, Any]] = []
		alerts: List[Dict[str, Any]] = []
		skipped: List[Dict[str, Any]] = []

		for result in results or []:
			grade = result.get("degrade") or {}
			rules = [r for r in (grade.get("rules") or []) if r.get("action") in STATUS_WRITE_ACTIONS]
			if not rules:
				continue

			strategy_id = str(result.get("strategy_id") or "")
			if not strategy_id:
				skipped.append({"strategy_id": "", "reason": "缺少 strategy_id"})
				continue

			actions = [r["action"] for r in rules]

			# S5 复审（2026-12-02）：巡检对象是**共享表**里 `status='running'` 的策略，
			# dev 进程的降级会直接改写生产实例状态。开发环境一律只读、只登记跳过
			# （不写库、不发 paused 事件），避免 dev 把生产策略判成 paused。
			if not is_production_env():
				skipped.append({
					"strategy_id": strategy_id,
					"reason": "开发环境只读：不写共享策略状态（降级动作跳过）",
					"actions": actions,
				})
				continue
			# 逐策略隔离：一个实例失败（策略被并发删除等）不能拖垮整轮。
			# ⚠️ 但 DB 级失败（`RepositoryError`）已被 `BaseRepository.update` 内部
			#    `await session.rollback()` 回滚**整个事务**——此时先前成功的写已失效，
			#    必须中止整批并返回 ``failed=True``，绝不能把已回滚的策略报成 degraded
			#    去发 `strategy.paused`（2026-11-27 第三轮评审 P2）。
			try:
				updated = await repo.update_strategy_status(strategy_id, "paused")
			except RepositoryError as exc:
				logger.error(
					"策略降级写库失败（事务已回滚，中止本轮整批） strategy=%s: %s",
					strategy_id, exc,
				)
				skipped.append(
					{"strategy_id": strategy_id, "reason": "状态更新异常（已中止整批）：{}".format(exc)}
				)
				return {
					"degraded": [],
					"alerts": [],
					"skipped": skipped,
					"failed": True,
				}
			except Exception as exc:  # noqa: BLE001 - 非 DB 异常：只记录，继续下一个
				logger.error("策略降级写库失败 strategy=%s: %s", strategy_id, exc)
				skipped.append(
					{"strategy_id": strategy_id, "reason": "状态更新异常：{}".format(exc)}
				)
				continue
			if not updated:
				skipped.append(
					{"strategy_id": strategy_id, "reason": "状态未更新（策略不存在或状态无需变更）"}
				)
				continue

			degraded.append(
				{
					"strategy_id": strategy_id,
					"name": result.get("name"),
					"actions": actions,
					"reasons": [r.get("message") for r in rules],
					"status_updated": True,
				}
			)
			for rule in rules:
				alerts.append(
					{
						"strategy_id": strategy_id,
						"name": result.get("name"),
						"code": rule.get("code"),
						"level": rule.get("level"),
						"action": rule.get("action"),
						"title": "策略触及失效阈值：{}".format(rule.get("code")),
						"message": rule.get("message"),
						"event_type": STRATEGY_DEGRADED_EVENT,
					}
				)

		return {"degraded": degraded, "alerts": alerts, "skipped": skipped}

	@staticmethod
	def _clean_ghost(records) -> list:
		"""过滤 A30 幽灵绩效记录。

		A30 修复前 total_assets 恒置 0/缺失时，每日绩效会写入 -100%（total_return=-1.0）的
		假数据。此类记录会污染近段收益（首尾差）与回撤统计，统一剔除。
		"""
		if not records:
			return []
		return [
			r for r in records
			if float(getattr(r, "total_return", 0) or 0) > -0.99
		]

	# ------------------------------------------------------------------
	@staticmethod
	async def _analyze(strategy, session: AsyncSession, months: int) -> Dict[str, Any]:
		"""核心判定：近 N 月表现 vs 历史基准 + 失效规则（基建设计 §3.3）。"""
		strategy_id = str(getattr(strategy, "id", ""))
		name = str(getattr(strategy, "name", strategy_id))
		alerts: List[str] = []
		status = "healthy"

		perf_repo = StrategyDailyPerformanceRepository(session)
		signal_repo = SignalRepository(session)

		now = datetime.now()
		recent_start = (now - timedelta(days=months * 31)).date()
		hist_start = (now - timedelta(days=months * 31 * 3)).date()

		recent_raw = await perf_repo.get_strategy_performance(strategy_id, recent_start, now.date())
		history_raw = await perf_repo.get_strategy_performance(strategy_id, hist_start, recent_start)

		# 过滤 A30 幽灵记录（total_return = -1.0：资产缺失时写入的 -100% 假数据），
		# 否则首尾差计算与回撤统计会被污染（如 5277 7/29~8/3、dc862847 8/12~8/14）
		recent = StrategyHealthService._clean_ghost(recent_raw)
		history = StrategyHealthService._clean_ghost(history_raw)

		metrics: Dict[str, Any] = {
			"recent_days": len(recent),
			"history_days": len(history),
			"recent_return": 0.0,
			# 初值必须是 None：缺绩效数据时 `_number(None)` 为 None，
			# 规则会走 skipped（"近段无回撤数据"），而不是被当成 0% 回撤"判过"。
			"recent_mdd": None,
			"hist_avg_return": None,
			"hist_max_mdd": None,
			"recent_signal_count": 0,
			"hist_monthly_signal_avg": None,
			# 年化波动率（2026-09-19 新增）：近段「当前水平」vs 历史「均值」
			"recent_annual_vol": None,
			"hist_annual_vol": None,
		}

		# ---- 信号频率（2026-08 修复：前置统计——信号数与绩效样本无关；
		#      样本不足早退时也必须返回真实信号数，否则前端误显示 0） ----
		# 2026-08 口径修订：只统计「已确认/已执行」信号（排除 pending_confirm 候选、rejected/cancelled 无效）
		_active_statuses = ("confirmed", "executed", "partial", "approved", "pending_manual")
		recent_sigs = await signal_repo.get_by_time_range(
			start_time=now - timedelta(days=months * 31), end_time=now,
			strategy_ids=[strategy_id],
		)
		metrics["recent_signal_count"] = len([
			s for s in recent_sigs if getattr(s, "signal_status", "") in _active_statuses
		])
		hist_sigs = await signal_repo.get_by_time_range(
			start_time=now - timedelta(days=months * 31 * 3),
			end_time=now - timedelta(days=months * 31),
			strategy_ids=[strategy_id],
		)
		if hist_sigs:
			metrics["hist_monthly_signal_avg"] = round(
				len([s for s in hist_sigs if getattr(s, "signal_status", "") in _active_statuses])
				/ (months * 2), 2)

		# ---- 样本不足保护 ----
		if not recent:
			return {"strategy_id": strategy_id, "name": name, "status": "insufficient",
			        "alerts": ["近 {} 个月无实盘绩效数据".format(months)], "metrics": metrics}

		# ---- 近段指标（recent 非空即计算：insufficient 时也返回可显示数据，
		#      前端近段收益/回撤不再恒显示 "--"） ----
		recent_sorted = sorted(recent, key=lambda p: p.trade_date)
		start_cr = float(recent_sorted[0].total_return or 0)
		end_cr = float(recent_sorted[-1].total_return or 0)
		metrics["recent_return"] = round((end_cr - start_cr) / (1 + start_cr) if (1 + start_cr) != 0 else 0.0, 6)
		# 回撤统一为「正值深度」口径（兼容旧正值写入与新负值口径写入，abs 取最深）
		# ⚠️ `max_drawdown` 全为 NULL 时必须保持 None：否则「缺数据」会被折成 0.0，
		#    让「回撤越界」规则静默通过（2026-11-27 第三轮评审 P1）。
		_recent_mdds = [abs(float(p.max_drawdown)) for p in recent
		                if getattr(p, "max_drawdown", None) is not None]
		if _recent_mdds:
			metrics["recent_mdd"] = round(max(_recent_mdds), 6)
		# 年化波动率：取**最近一日**的滚动窗口值（每个交易日由绩效服务重算，
		# 见 `performance_service.calculate_daily_performance`），代表"当前波动水平"。
		# ⚠️ 字段是**年化**（已 ×√252）；历史遗留的 `volatility`（回测结果里）是日频，勿混。
		_recent_vols = [float(p.annual_volatility) for p in recent
		                if getattr(p, "annual_volatility", None) is not None]
		if _recent_vols:
			metrics["recent_annual_vol"] = round(_recent_vols[-1], 6)

		if len(recent) < 20:
			return {"strategy_id": strategy_id, "name": name, "status": "insufficient",
			        "alerts": ["样本积累中（{} 个交易日）".format(len(recent))], "metrics": metrics}

		# 近段月度收益（按月聚合 daily_return 求和）
		monthly: Dict[str, float] = {}
		for p in recent:
			m = p.trade_date.strftime("%Y-%m")
			monthly[m] = monthly.get(m, 0.0) + float(p.daily_return or 0)
		month_returns = [monthly[k] for k in sorted(monthly)]

		# ---- 历史基准 ----
		if history:
			hist_sorted = sorted(history, key=lambda p: p.trade_date)
			hist_returns = []
			hist_months: Dict[str, float] = {}
			for p in hist_sorted:
				hist_returns.append(float(p.daily_return or 0))
				m = p.trade_date.strftime("%Y-%m")
				hist_months[m] = hist_months.get(m, 0.0) + float(p.daily_return or 0)
			metrics["hist_avg_return"] = round(
				sum(hist_returns) / len(hist_returns) if hist_returns else 0.0, 6)
			# 与近段一致：正值深度口径
			metrics["hist_max_mdd"] = round(max(abs(float(p.max_drawdown or 0)) for p in hist_sorted), 6)
			# 历史年化波动：取**均值**（代表该策略的常态水平），与近段的"当前值"对照
			_hist_vols = [float(p.annual_volatility) for p in hist_sorted
			              if getattr(p, "annual_volatility", None) is not None]
			if _hist_vols:
				metrics["hist_annual_vol"] = round(sum(_hist_vols) / len(_hist_vols), 6)
			hist_monthly_avg = (
				sum(hist_months.values()) / len(hist_months) if hist_months else 0.0)
		else:
			hist_monthly_avg = None

		# ==================== 判定（基建设计 §3.3） ====================
		# ---- 停用级（stop） ----
		# `recent_mdd` 可能是 None（绩效里 max_drawdown 全空）——此时不判、交给降级规则记 skipped
		if metrics.get("recent_mdd") is not None and metrics["recent_mdd"] > 0.30:
			# 创新高判定：近段 MDD 是否超过历史最大
			if metrics["hist_max_mdd"] is None or metrics["recent_mdd"] > metrics["hist_max_mdd"]:
				alerts.append("最大回撤创新高且 > 30%")
				status = "stop"

		# 连续 6 个月净值不创新高（近 6 月 total_return 峰值未突破历史峰值）
		hist_peak = max((float(p.total_return or 0) for p in history), default=-999.0)
		recent_peak = max(float(p.total_return or 0) for p in recent)
		if history and recent_peak <= hist_peak and len(recent_sorted) >= 120:
			alerts.append("连续 6 个月净值不创新高")
			if status != "stop":
				status = "stop"

		# 近 1 年收益 < 0（取近 12 月 total_return 首尾差）
		year_ago = (now - timedelta(days=365)).date()
		year_perf = StrategyHealthService._clean_ghost(
			await perf_repo.get_strategy_performance(strategy_id, year_ago, now.date())
		)
		if year_perf:
			ys = sorted(year_perf, key=lambda p: p.trade_date)
			y_start = float(ys[0].total_return or 0)
			y_end = float(ys[-1].total_return or 0)
			year_ret = (y_end - y_start) / (1 + y_start) if (1 + y_start) != 0 else 0.0
			if year_ret < 0 and len(ys) >= 60:
				alerts.append("最近 1 年收益 < 0")
				if status != "stop":
					status = "stop"

		# ---- 预警级（warning，仅在非 stop 时叠加） ----
		if status != "stop":
			# 连续 3 个月负收益（样本不足 3 个月时跳过）
			consec_neg = 0
			for r in month_returns:
				consec_neg = consec_neg + 1 if r < 0 else 0
			if len(month_returns) >= 3 and consec_neg >= 3:
				alerts.append("连续 {} 个月负收益".format(consec_neg))
				status = "warning"

			# 近 N 月收益 < 历史同期 1/2（按月均比较）
			if hist_monthly_avg is not None and len(month_returns) >= months:
				recent_monthly_avg = sum(month_returns) / len(month_returns)
				if recent_monthly_avg < hist_monthly_avg * 0.5:
					alerts.append("近 {} 个月收益低于历史同期 1/2".format(months))
					status = "warning"

			# 近 N 月 MDD > 历史 MDD 的 80%
			if metrics["hist_max_mdd"] and metrics["hist_max_mdd"] > 0 and \
			   metrics.get("recent_mdd") is not None and \
			   metrics["recent_mdd"] > metrics["hist_max_mdd"] * 0.8:
				alerts.append("近 {} 个月最大回撤超历史 80%".format(months))
				status = "warning"

			# 信号频率偏差 > 2x
			if metrics["hist_monthly_signal_avg"] is not None and metrics["hist_monthly_signal_avg"] > 0:
				recent_monthly_sig = metrics["recent_signal_count"] / max(len(month_returns), 1)
				if recent_monthly_sig > metrics["hist_monthly_signal_avg"] * 2 or \
				   recent_monthly_sig < metrics["hist_monthly_signal_avg"] * 0.5:
					alerts.append("信号频率异常（近 {} 个月 vs 历史均值偏差 > 2x）".format(months))
					status = "warning"

				# 年化波动率放大（**2026-09-19 新增**）
				# 判据用「近段 vs 历史」**相对**口径 —— 评估器不知道策略定位，
				# 绝对上限由准入标准 B5 管（`06_策略实盘准入标准.md` §4.2）。
				# 为什么值得告警：波动放大通常是「**杠杆/集中度上升**」或
				# 「**市场状态切换**」的先兆；且波动损耗 = σ²/2 会直接吃掉复利。
				if (metrics.get("hist_annual_vol") or 0) > 0 and \
				   metrics.get("recent_annual_vol") is not None:
					if metrics["recent_annual_vol"] > metrics["hist_annual_vol"] * 1.5:
						alerts.append(
							"年化波动率放大（近 {} 个月 {} vs 历史均值 {}，> 1.5x）".format(
								months,
								"{:.2%}".format(metrics["recent_annual_vol"]),
								"{:.2%}".format(metrics["hist_annual_vol"])))
						status = "warning"

		if not alerts:
			alerts = ["策略健康"]

		return {
			"strategy_id": strategy_id,
			"name": name,
			"status": status,
			"alerts": alerts,
			"metrics": metrics,
		}
