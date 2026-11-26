# -*- coding: utf-8 -*-
"""
优化引擎

负责:
- 策略参数优化
- 网格搜索
- 遗传算法
- 贝叶斯优化
"""
import asyncio
import logging
import re
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

from core.engines.base.engine_base import EngineBase
from modules.backtest.engines.backtest_engine import BacktestEngine
from modules.backtest.optimizers.bayesian_optimization import BayesianOptimization
from modules.backtest.optimizers.genetic_algorithm import GeneticAlgorithm
from modules.backtest.optimizers.grid_search import GridSearch
from modules.strategy.constants import StrategyType
from sqlalchemy import text
from modules.strategy.strategies.base.strategy_context import StrategyContext

logger = logging.getLogger(__name__)

# 年化收益上限：极短窗口+极高收益时 (1+r)**(365/days) 会溢出，截断避免整轮优化被吞成 -inf。
_ANNUAL_RETURN_CAP = 1.0e4


class OptimizationEngine(EngineBase):
	"""
	优化引擎

	负责策略参数优化
	"""

	def __init__(self, config, event_engine=None, resource_pool=None, db=None):
		"""
		初始化优化引擎

		Args:
			config: 引擎配置
			event_engine: 事件引擎
			resource_pool: 资源池
			db: 数据库会话（用于 DataFeedEngine）
		"""
		super().__init__(config=config, event_engine=event_engine, resource_pool=resource_pool)

		self.db = db

		# 优化器
		self.optimizers = {
			"grid": GridSearch(),
			"genetic": GeneticAlgorithm(),
			"bayesian": BayesianOptimization()
		}

		# 回测引擎
		self.backtest_engine = BacktestEngine(config, event_engine, resource_pool)

		# 数据引擎（延迟初始化）
		self._data_feed = None

		# 优化结果
		self.results: Dict[str, Any] = {}

		# 活跃任务
		self.active_tasks: List[asyncio.Task] = []

	async def _on_initialize(self):
		"""
		引擎初始化逻辑
		"""
		logger.info(f"优化引擎 {self.config.name} 初始化")
		# 初始化优化器
		self.optimizers = {
			"grid": GridSearch(),
			"genetic": GeneticAlgorithm(),
			"bayesian": BayesianOptimization()
		}
		# 初始化回测引擎
		self.backtest_engine = BacktestEngine(self.config, self.event_engine, self.resource_pool)

	async def _on_start(self):
		"""
		引擎启动逻辑
		"""
		logger.info(f"优化引擎 {self.config.name} 启动")

	async def _on_stop (self):
		"""
		引擎停止逻辑
		"""
		logger.info(f"优化引擎 {self.config.name} 停止")
		# 取消所有活跃任务
		for task in self.active_tasks:
			if not task.done():
				task.cancel()
		self.active_tasks.clear()

	async def _on_pause (self):
		"""
		引擎暂停逻辑
		"""
		logger.info(f"优化引擎 {self.config.name} 暂停")

	async def _on_resume (self):
		"""
		引擎恢复逻辑
		"""
		logger.info(f"优化引擎 {self.config.name} 恢复")

	async def _on_force_stop (self):
		"""
		引擎强制停止逻辑
		"""
		logger.warning(f"优化引擎 {self.config.name} 强制停止")
		# 取消所有活跃任务
		for task in self.active_tasks:
			if not task.done():
				task.cancel()
		self.active_tasks.clear()

	async def _on_health_check (self) -> Dict[str, Any]:
		"""
		健康检查逻辑
		"""
		return {
			"optimization_tasks": len(self.active_tasks),
			"backtest_engine_status": self.backtest_engine.record.status.value if hasattr(self.backtest_engine,
			                                                                              'record') else "unknown"
		}

	def _validate_config (self):
		"""
		验证配置
		"""
		if not self.config:
			raise ValueError("优化引擎配置不能为空")
		if hasattr(self.config, 'config') and "max_workers" not in self.config.config:
			self.config.config["max_workers"] = 4
			logger.warning("未配置max_workers，使用默认值4")

	async def optimize (self, strategy_id: str, parameters: Dict[str, Any], method: str = "grid") -> Dict[str, Any]:
		"""
		执行参数优化（v1.2: 补全数据加载 + 参数注入）

		Args:
			strategy_id: 策略ID
			parameters: 参数范围，格式:
				{"param_name": {"min": 1, "max": 10, "step": 1}, ...}
				或 {"param_name": [1, 5, 10], ...}
			method: 优化方法 (grid / genetic / bayesian)

		Returns:
			优化结果 {"best_parameters": {...}, "best_score": ..., "method": ...}
		"""
		try:
			if method not in self.optimizers:
				raise ValueError(f"不支持的优化方法: {method}")
			strategy_class, strategy_type_value = await self._resolve_strategy_class(
				strategy_id
			)
			logger.info(f"开始优化策略 {strategy_id}，方法: {method}")

			optimizer = self.optimizers[method]

			# 延迟初始化 DataFeedEngine
			if self._data_feed is None and self.db is not None:
				from modules.strategy.engines.data_feed_engine import DataFeedEngine
				self._data_feed = DataFeedEngine(self.db)

			# 提取策略元信息（从 parameters 中获取，外部传入）
			# 先复制：避免 pop 修改调用方（API 直传 request.parameters）的 dict（评审 S3）
			parameters = dict(parameters)
			meta_keys = {'_ts_code', '_start_date', '_end_date', '_initial_capital',
			             '_commission_rate', '_slippage'}
			meta = {k: parameters.pop(k) for k in meta_keys if k in parameters}

			ts_code = meta.get('_ts_code', '000001.SZ')
			start_date = meta.get('_start_date', '2024-01-01')
			end_date = meta.get('_end_date', '2024-12-31')
			initial_capital = float(meta.get('_initial_capital', 1_000_000))
			commission_rate = float(meta.get('_commission_rate', 0.0001))
			slippage = float(meta.get('_slippage', 0.001))

			# 预加载历史数据（所有优化迭代共享）
			df = pd.DataFrame()
			if self._data_feed:
				df = await self._data_feed.load_historical_data(
					symbols=[ts_code],
					start_date=start_date,
					end_date=end_date,
				)
			if df.empty:
				logger.warning(f"历史数据为空: {ts_code} {start_date}~{end_date}")
				return {"best_parameters": {}, "best_score": -float('inf'),
				        "method": method, "strategy_id": strategy_id}

			# 每 trial 指标（键=参数组合；并发写入安全，事件循环内键不重复）
			_trial_metrics: Dict[frozenset, Dict[str, float]] = {}

			async def objective(**params):
				"""目标函数：使用给定参数执行回测，返回优化指标"""
				try:
					# 每个 trial 独立策略实例：并发 trial 不能共享参数（见 01 问题 2）
					strategy_obj = strategy_class(
						name="optimization",
						strategy_type=strategy_type_value,
						parameters=dict(params),
					)

					# 每个 trial 独立 Broker：并发 trial 不能共享撮合器/资金曲线（见 01 问题 3）
					from modules.backtest.engines.backtest_broker import (
						BacktestBroker, BacktestBrokerConfig,
					)

					bkr = BacktestBroker(config=BacktestBrokerConfig(
						initial_capital=initial_capital,
						commission_rate=commission_rate,
						slippage=slippage,
					))
					bkr.reset(initial_capital)

					# 逐日迭代
					async for trade_date, bars in self._data_feed.iter_bars(df):
						bar_dict = {b.ts_code: b for b in bars}
						bkr.match_orders(trade_date, bar_dict)

						# 策略生成信号
						signals = []
						for bar in bars:
							try:
								sigs = strategy_obj.on_bar(bar)
								if sigs:
									if isinstance(sigs, list):
										signals.extend(sigs)
									else:
										signals.append(sigs)
							except Exception as exc:
								logger.debug(f"on_bar error: {exc}")

						# v6.2: 批次结束 hook（与 strategy_manager.handle_bar_batch 对齐）
						# 供"当日全部 bar 就绪后统一决策"的策略产生调仓信号
						batch_end = getattr(strategy_obj, "on_bar_batch_end", None)
						if callable(batch_end):
							try:
								end_sigs = batch_end(trade_date)
								if end_sigs:
									if isinstance(end_sigs, list):
										signals.extend(end_sigs)
									else:
										signals.append(end_sigs)
							except Exception as exc:
								logger.debug(f"on_bar_batch_end error: {exc}")

						# 信号转订单
						for sig in signals:
							ts = sig.ts_code if hasattr(sig, 'ts_code') else ts_code
							direction = (
								sig.direction.value
								if hasattr(sig, 'direction') and hasattr(sig.direction, 'value')
								else str(sig.direction)
							)
							price = sig.price if hasattr(sig, 'price') else 0.0
							qty = sig.quantity if hasattr(sig, 'quantity') else 0
							await bkr.submit_order(ts, direction, price, qty)

						bkr.mark_to_market(bar_dict)

					# 计算绩效（口径统一在 _score_equity 内，见 01 问题 4）
					equity_df = bkr.get_equity_curve()
					if equity_df.empty:
						return -float('inf')

					metrics = self._score_equity(equity_df, initial_capital)
					_trial_metrics[frozenset(params.items())] = metrics
					return metrics["score"]

				except Exception as exc:
					logger.debug(f"目标函数执行失败: {exc}")
					return -float('inf')

			# 执行优化
			best_params, best_score = await optimizer.optimize(
				objective=objective,
				parameters=parameters
			)

			best_metrics = _trial_metrics.get(
				frozenset((best_params or {}).items()), {}
			)

			result = {
				"best_parameters": best_params,
				"best_score": best_score,
				"method": method,
				"strategy_id": strategy_id,
				"strategy_class": strategy_class.__name__,
				"strategy_type": strategy_type_value.value,
				"sample_days": int(best_metrics.get("days", 0)),
				"total_return": float(best_metrics.get("total_return", 0.0)),
				"annual_return": float(best_metrics.get("annual_return", 0.0)),
				"sharpe": float(best_metrics.get("sharpe", 0.0)),
			}

			self.results[strategy_id] = result

			logger.info(
				f"策略 {strategy_id} 优化完成: "
				f"最佳参数={best_params}, 最佳得分={best_score:.4f}"
			)

			return result

		except Exception as e:
			logger.error(f"参数优化失败: {str(e)}", exc_info=True)
			raise

	async def _resolve_strategy_class(self, strategy_id: str) -> Tuple[type, StrategyType]:
		"""按 strategy_id 解析唯一策略类（T2-7）。

		读 `strategies.strategy_type`，再从 StrategyRegistry 取该类型的唯一注册类。
		任何不确定都显式失败——历史实现"遍历所有类型取第一个"，会优化错策略。

		Raises:
			ValueError: 无 db 会话 / 策略不存在 / 类型非法 / 该类型 0 个或 >1 个注册类。
		"""
		if self.db is None:
			raise ValueError("优化器缺少数据库会话，无法按 strategy_id 定位策略类")
		row = (await self.db.execute(
			text("SELECT strategy_type, code FROM strategies WHERE id = :sid"),
			{"sid": strategy_id},
		)).first()
		if row is None:
			raise ValueError(f"策略不存在: {strategy_id}")
		raw_type, raw_code = row[0], (row[1] if len(row) > 1 else None)
		if isinstance(raw_type, StrategyType):
			wanted = raw_type
		else:
			try:
				wanted = StrategyType(str(raw_type).strip().lower())
			except ValueError as exc:
				raise ValueError(
					f"策略 {strategy_id} 的 strategy_type 非法: {raw_type!r}"
				) from exc

		from modules.strategy.engines.strategy_registry import StrategyRegistry

		registry = StrategyRegistry()
		if registry.is_empty():
			registry.auto_discover()
		candidates = registry.get(wanted)

		# 声明名：从该策略自己的代码里取 `class Xxx(...)` 的类名（与"正在跑的那份代码"同源，
		# 只读正则、不 exec）。同类型注册多个类时用它消歧；类型下无注册类时用它反查。
		declared = self._declared_class_names(raw_code)
		if declared:
			matched = [c for c in candidates if c.__name__ in declared]
			if len(matched) == 1:
				return matched[0], wanted

		if not candidates:
			raise ValueError(
				f"策略 {strategy_id} 的类型 {wanted.value} 没有已注册的策略类"
			)
		if len(candidates) > 1:
			names = ", ".join(c.__name__ for c in candidates)
			raise ValueError(
				f"策略 {strategy_id} 的类型 {wanted.value} 注册了多个策略类（{names}），"
				f"且代码中的类名（{sorted(declared) or '未识别'}）无法唯一匹配；"
				"请检查 strategies.code 是否为该策略的真实代码"
			)
		return candidates[0], wanted

	@staticmethod
	def _declared_class_names(code: Any) -> set:
		"""从策略代码里取 `class Xxx(...)` 的类名集合（只读，不执行代码）。

		用于同类型多类时消歧：优化器必须优化"该 strategy_id 的代码所定义的那个类"。
		"""
		if not isinstance(code, str) or not code:
			return set()
		return set(re.findall(r"^class\s+([A-Za-z_]\w*)\s*\(", code, flags=re.MULTILINE))

	@staticmethod
	def _score_equity(
		equity_df: pd.DataFrame, initial_capital: float
	) -> Dict[str, float]:
		"""由资金曲线统一算绩效（T2-7）。

		口径：日收益率 = total_assets.pct_change()；年化 = (1+total_return)**(365/days)-1；
		夏普 = mean/std*sqrt(252)；score = sharpe + annual_return*0.5（两个分量同源）。
		"""
		final = float(equity_df["total_assets"].iloc[-1])
		total_return = (
			(final - initial_capital) / initial_capital if initial_capital else 0.0
		)
		if len(equity_df) >= 2:
			days = max(
				(equity_df["trade_date"].iloc[-1] - equity_df["trade_date"].iloc[0]).days,
				1,
			)
		else:
			days = 1
		base = 1.0 + total_return
		if base > 0:
			try:
				annual_return = base ** (365 / days) - 1
			except OverflowError:
				# 极短窗口 + 极高收益时 (1+r)**(365/days) 会溢出；截断并留痕，
				# 不让单个 trial 的异常把整轮优化静默变成 -inf（评审 S1）。
				logger.warning(
					"年化收益溢出（total_return=%s, days=%s），按上限 %s 截断",
					total_return, days, _ANNUAL_RETURN_CAP,
				)
				annual_return = _ANNUAL_RETURN_CAP
			annual_return = float(min(annual_return, _ANNUAL_RETURN_CAP))
		else:
			annual_return = -1.0
		daily_returns = equity_df["total_assets"].pct_change().dropna()
		if len(daily_returns) > 1:
			vol = float(daily_returns.std())
			sharpe = (
				float(daily_returns.mean() / vol * np.sqrt(252)) if vol > 0 else 0.0
			)
		else:
			sharpe = 0.0
		return {
			"total_return": float(total_return),
			"annual_return": float(annual_return),
			"sharpe": float(sharpe),
			"days": int(days),
			"score": float(sharpe + annual_return * 0.5),
		}

	def get_optimization_result (self, strategy_id: str) -> Optional[Dict[str, Any]]:
		"""
		获取优化结果

		Args:
			strategy_id: 策略ID

		Returns:
			优化结果
		"""
		return self.results.get(strategy_id)

	async def run_parallel_optimizations (self, optimization_tasks: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
		"""
		并行执行多个优化任务

		Args:
			optimization_tasks: 优化任务列表

		Returns:
			优化结果列表
		"""
		try:
			async def run_single_optimization (task):
					"""执行单个优化任务"""
					try:
						result = await self.optimize(
							strategy_id=task["strategy_id"],
							parameters=task["parameters"],
							method=task.get("method", "grid")
						)
						return result
					except Exception as exception:
						logger.error(f"优化任务失败: {str(exception)}")
						return {"error": str(exception)}

			# 创建并执行所有优化任务
			tasks = [run_single_optimization(task) for task in optimization_tasks]
			results = await asyncio.gather(*tasks)

			return results
		except Exception as e:
			logger.error(f"并行优化失败: {str(e)}")
			raise