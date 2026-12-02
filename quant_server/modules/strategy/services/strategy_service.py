# -*- coding: utf-8 -*-
"""
策略管理服务
负责策略的CRUD操作和基本管理
"""
import logging
from datetime import datetime
from typing import Dict, Any, Optional

from sqlalchemy.ext.asyncio import AsyncSession

from modules.strategy.constants import (
	StrategyType,
	StrategyLifecycleStatus,
	ErrorCode,
)
from shared.database.repositories.strategy.management import (
	StrategyRepository,
	StrategyVersionRepository,
	StrategyParameterRepository,
)
from shared.database.repositories.trading.position import PositionRepository


def _dev_readonly_guard(strategy) -> Optional[Dict[str, Any]]:
	"""W1：dev 环境禁止修改/删除生产在跑实例（`status=running` 或 `run_mode=live`）。

	生产环境返回 None（不介入，行为不变）。
	"""
	if not _is_dev_env():
		return None
	_status = str(getattr(strategy, "status", "") or "")
	_run_mode = str(getattr(strategy, "run_mode", "") or "")
	if _status == "running" or _run_mode == "live":
		logging.getLogger(__name__).warning(
			f"[dev 守卫] 拒绝对生产在跑策略的写操作: {getattr(strategy, 'id', '?')} "
			f"status={_status} run_mode={_run_mode}"
		)
		return {
			"success": False,
			"error": "生产在跑策略在开发环境为只读，不可修改或删除",
			"error_code": ErrorCode.DEV_PROD_READONLY,
		}
	return None


def _dev_force_backtest(run_mode: str) -> str:
	"""F4：dev 环境把任何 run_mode 强制为 backtest（共享策略表，防误建 live）。"""
	return "backtest" if (_is_dev_env() and run_mode != "backtest") else run_mode


def _is_dev_env() -> bool:
	"""当前进程是否 development 环境（REQ-20261122-share-strategy-config 写守卫用）。

	F3（S5 评审）：与 `modules.strategy.utils.env_guard.can_run_live` **同一判据**
	（`ENVIRONMENT`，由 `main.py --mode` 对齐写入），不再另读 `config.settings`，
	避免两处判定分歧导致守卫被静默关闭。非 production（含未知/测试值）一律按
	开发处理 —— 共享策略表下宁可只读，也不放过一次写。
	"""
	from modules.strategy.utils.env_guard import normalize_environment

	return normalize_environment() != "production"

logger = logging.getLogger(__name__)


class StrategyService:
	"""
	策略管理服务

	负责：
	- 策略的增删改查
	- 策略版本管理
	- 策略参数管理
	- 策略编译和验证
	"""

	def __init__ (self, session: AsyncSession):
		"""
		初始化服务

		Args:
			session: 数据库会话
		"""
		self.session = session
		self.strategy_repo = StrategyRepository(session)
		self.version_repo = StrategyVersionRepository(session)
		self.param_repo = StrategyParameterRepository(session)
		self.position_repo = PositionRepository(session)

	def _get_strategy_defaults(self, class_name: str):
		"""从 StrategyRegistry 获取策略类的默认参数"""
		from modules.strategy.engines.strategy_registry import StrategyRegistry
		registry = StrategyRegistry()
		for st, classes in registry._registry.items():
			for cls in classes:
				if cls.__name__ == class_name:
					if hasattr(cls, 'DEFAULT_PARAMS'):
						return dict(getattr(cls, 'DEFAULT_PARAMS', {}))
		return {}

	async def get_strategy_list (
			self,
			user_id: str,
			status: Optional[StrategyLifecycleStatus] = None,
			strategy_type: Optional[StrategyType] = None,
			page: int = 1,
			page_size: int = 20,
			is_admin: bool = False,
	) -> Dict[str, Any]:
		"""
		获取策略列表

		Args:
			user_id: 用户ID
			status: 状态筛选
			strategy_type: 策略类型筛选
			page: 页码
			page_size: 每页数量

		Returns:
			策略列表和分页信息
		"""
		try:
			# 确保分页参数有默认值
			page = page or 1
			page_size = page_size or 20

			# 构建过滤条件
			# REQ-20261122-share-strategy-config：admin 不过滤 user_id。
			# 共享策略配置后，dev 的 current_user 是 dev 种子账号、而策略行归属 superAdmin，
			# 按 user_id 过滤会让两边都"看不到别人的策略"。admin 视角应看全量。
			filters = {} if is_admin else {"user_id": user_id}
			if status:
				filters["status"] = status.value # type: ignore
			if strategy_type:
				filters["strategy_type"] = strategy_type.value # type: ignore

			# 使用 get_many 方法进行分页查询
			skip = (page - 1) * page_size

			# get_many 使用 **filters 关键字参数方式传递过滤条件
			strategies = await self.strategy_repo.get_many(
				skip=skip,
				limit=page_size,
				**filters
			)
			total = await self.strategy_repo.count(**filters)

			return {
				"success": True,
				"data": [self._to_dict(s) for s in strategies],
				"pagination": {
					"page": page,
					"page_size": page_size,
					"total": total,
					"total_pages": (total + page_size - 1) // page_size,
				}
			}
		except Exception as e:
			logger.error(f"获取策略列表失败: {e}")
			return {
				"success": False,
				"error": str(e),
				"data": [],
				"pagination": {"page": page, "page_size": page_size, "total": 0}
			}

	async def get_strategy_detail (
			self,
			strategy_id: str,
			user_id: str,
			include_positions: Optional[bool] = None,
	) -> Dict[str, Any]:
		"""
		获取策略详情

		Args:
			strategy_id: 策略ID
			user_id: 用户ID
			include_positions: 是否包含持仓信息

		Returns:
			策略详情
		"""
		try:
			strategy = await self.strategy_repo.get_by_id(strategy_id)
			if not strategy:
				return {
					"success": False,
					"error": f"策略 {strategy_id} 不存在",
					"error_code": ErrorCode.STRATEGY_NOT_FOUND
				}

			# 检查权限
			if strategy.user_id != user_id:
				return {
					"success": False,
					"error": "无权访问此策略",
					"error_code": ErrorCode.STRATEGY_NOT_FOUND
				}

			# 获取参数
			parameters = await self.param_repo.get_by_strategy_id(strategy_id)

			# 获取版本信息
			versions = await self.version_repo.get_by_strategy_id(strategy_id)

			# 构建返回数据
			result = {
				"id": strategy.id,
				"name": strategy.name,
				"description": strategy.description,
				"strategy_type": strategy.strategy_type,
				"status": strategy.status,
				"code": strategy.code,
				"parameters": {p.param_name: p.param_value for p in parameters},
				"versions": [self._version_to_dict(v) for v in versions],
				"created_at": strategy.created_at.isoformat() if strategy.created_at else None,
				"updated_at": strategy.updated_at.isoformat() if strategy.updated_at else None,
			}

			# 获取持仓信息
			if include_positions:
				try:
					# 获取用户的所有持仓（策略关联用户的持仓）
					positions = await self.position_repo.get_user_positions(
						user_id=user_id,
						include_zero=True
					)
					result["positions"] = [
						{
							"ts_code": p.ts_code,
							"volume": p.volume,
							"available_volume": p.available_volume,
							"frozen_volume": p.frozen_volume,
							"cost_price": float(p.cost_price) if p.cost_price else 0,
							"market_value": float(p.market_value) if p.market_value else 0,
							"last_price": float(p.last_price) if p.last_price else 0,
							"pnl": float(p.pnl) if p.pnl else 0,
							"pnl_rate": float(p.pnl_rate) if p.pnl_rate else 0,
							"last_update": p.last_update.isoformat() if p.last_update else None,
						}
						for p in positions
					]
				except Exception as pos_err:
					logger.warning(f"获取持仓信息失败: {pos_err}")
					result["positions"] = []

			return {
				"success": True,
				"data": result
			}
		except Exception as e:
			logger.error(f"获取策略详情失败: {e}")
			return {
				"success": False,
				"error": str(e)
			}

	async def create_strategy (
			self,
			name: str,
			strategy_type: StrategyType,
			code: str,
			description: str = "",
			parameters: Optional[Dict[str, Any]] = None,
			user_id: str = "0",
	) -> Dict[str, Any]:
		"""
		创建策略

		Args:
			name: 策略名称
			strategy_type: 策略类型
			code: 策略代码
			description: 策略描述
			parameters: 策略参数
			user_id: 用户ID

		Returns:
			创建结果
		"""
		try:
			# 验证策略代码
			validation_result = await self._validate_strategy_code(code)
			if not validation_result["valid"]:
				return {
					"success": False,
					"error": validation_result["error"],
					"error_code": ErrorCode.STRATEGY_COMPILE_ERROR,
				}

			# 收集验证警告（依赖白名单检查），传给前端展示
			_warnings = validation_result.get("warnings", [])
			_unknown = validation_result.get("unknown_imports", [])
			if _warnings:
				logger.warning(f"策略代码依赖警告: {'; '.join(_warnings)}")

			# 从代码中提取类名
			class_name = self._extract_class_name_from_code(code)

			# 创建策略
			strategy_data = {
				"name": name,
			"description": description,
			"strategy_type": strategy_type.value,
			"code": code,
			"class_name": class_name,
			"module_path": f"strategies.user_{user_id}.{class_name.lower()}",
			"status": StrategyLifecycleStatus.DRAFT.value,
				"user_id": user_id,
				"created_at": datetime.now(),
				"updated_at": datetime.now(),
			}
			# W2（REQ-20261122-share-strategy-config）：dev 环境新建策略强制为回测草稿，
			# 防止在开发环境误建 live/running 实例污染共享的策略配置表。
			if _is_dev_env():
				strategy_data["run_mode"] = "backtest"

			strategy = await self.strategy_repo.create(strategy_data)

			# 保存参数
			if parameters:
				for key, value in parameters.items():
					# 根据值类型推断 param_type
					param_type = type(value).__name__
					if param_type == "int":
						param_type = "int"
					elif param_type == "float":
						param_type = "float"
					elif param_type == "bool":
						param_type = "bool"
					elif param_type == "str":
						param_type = "string"
					elif param_type == "list":
						param_type = "list"
					elif param_type == "dict":
						param_type = "dict"
					else:
						param_type = "string"

					await self.param_repo.create({
						"strategy_id": strategy.id,
						"param_name": key,
						"param_type": param_type,
						"param_value": value,
						"created_at": datetime.now(),
					})

			# 保存初始版本
			await self.version_repo.create({
				"strategy_id": strategy.id,
				"version_number": "1.0.0",
				"code_content": code,
				"description": "初始版本",
				"is_current": True,
				"created_at": datetime.now(),
			})

			await self.session.commit()

			logger.info(f"创建策略成功: {strategy.id}, {name}")

			return {
				"success": True,
				"data": {
					"id": strategy.id,
					"name": strategy.name,
					"status": strategy.status,
				},
				"warnings": _warnings if _warnings else None,
				"unknown_imports": _unknown if _unknown else None,
			}
		except Exception as e:
			logger.error(f"创建策略失败: {e}")
			await self.session.rollback()
			return {
				"success": False,
				"error": str(e)
			}

	async def update_strategy (
			self,
			strategy_id: str,
			user_id: str,
			name: Optional[str] = None,
			description: Optional[str] = None,
			code: Optional[str] = None,
			parameters: Optional[Dict[str, Any]] = None,
			status: Optional[StrategyLifecycleStatus] = None,
	) -> Dict[str, Any]:
		"""
		更新策略

		Args:
			strategy_id: 策略ID
			user_id: 用户ID
			name: 策略名称
			description: 策略描述
			code: 策略代码
			parameters: 策略参数
			status: 状态

		Returns:
			更新结果
		"""
		try:
			strategy = await self.strategy_repo.get_by_id(strategy_id)
			if not strategy:
				return {
					"success": False,
					"error": f"策略 {strategy_id} 不存在",
					"error_code": ErrorCode.STRATEGY_NOT_FOUND
				}

			# W1（REQ-20261122-share-strategy-config）：dev 环境不得改生产在跑实例。
			# 必须先于归属校验 —— 共享配置后 dev 当前用户与策略 owner 不同，
			# 若先判归属会退化成 404，掩盖「生产在跑」这个真正原因。
			_guard = _dev_readonly_guard(strategy)
			if _guard:
				return _guard

			if strategy.user_id != user_id:
				return {
					"success": False,
					"error": "无权修改此策略",
					"error_code": ErrorCode.STRATEGY_NOT_FOUND
				}

			# 检查状态
			if strategy.status in [StrategyLifecycleStatus.RUNNING]:
				return {
					"success": False,
					"error": "策略运行中，无法修改",
					"error_code": ErrorCode.STRATEGY_NOT_RUNNING
				}

			# 更新字段
			update_data = {"updated_at": datetime.now()}
			if name:
				update_data["name"] = name # type: ignore
			if description is not None:
				update_data["description"] = description # type: ignore
			if code:
				# 验证代码
				validation_result = await self._validate_strategy_code(code)
				if not validation_result["valid"]:
					return {
						"success": False,
						"error": validation_result["error"],
						"error_code": ErrorCode.STRATEGY_COMPILE_ERROR
					}
				update_data["code"] = code # type: ignore

			if status:
				# F2 补充（S5 复审 2026-12-02）：dev 直接 PUT status 会绕过 start/stop 的
				# 准入校验、strategy_runs 记录与事件发布，且能把生产 paused 实例翻成
				# running —— 开发环境拒绝**变更**，生命周期只走四个专用端点。
				# ⚠️ 只拦「真的变了」：前端保存表单时每次都会把当前 status 一起回传
				#    （`quant_web/src/composables/useStrategyWorkspace.ts:226`），按「传了就拒」
				#    会把 dev 正常保存名称/代码误判成 409。
				_current_status = getattr(strategy, "status", None)
				_current_status = getattr(_current_status, "value", _current_status)
				if status.value != _current_status:
					# 只有真的变更才落库：未变化时连写入都不做，避免 dev 保存名称/代码
					# 顺手把共享 status 写回去（TOCTOU：读到 paused 后生产启动为 running，
					# dev 保存会覆盖成 paused —— S5 复审三轮发现 3）。
					if _is_dev_env():
						return {
							"success": False,
							"error": "开发环境不支持直接修改策略状态，请用启动/停止/暂停/恢复接口",
							"error_code": ErrorCode.DEV_PROD_READONLY
						}
					update_data["status"] = status.value # type: ignore

			await self.strategy_repo.update(strategy_id, update_data)

			# 更新参数
			if parameters:
				# 删除旧参数
				await self.param_repo.delete_by_strategy_id(strategy_id)
				# 添加新参数
				for key, value in parameters.items():
					# 根据值类型推断 param_type
					param_type = type(value).__name__
					if param_type == "int":
						param_type = "int"
					elif param_type == "float":
						param_type = "float"
					elif param_type == "bool":
						param_type = "bool"
					elif param_type == "str":
						param_type = "string"
					elif param_type == "list":
						param_type = "list"
					elif param_type == "dict":
						param_type = "dict"
					else:
						param_type = "string"

					await self.param_repo.create({
						"strategy_id": strategy_id,
						"param_name": key,
						"param_type": param_type,
						"param_value": value,
						"created_at": datetime.now(),
					})

			await self.session.commit()

			logger.info(f"更新策略成功: {strategy_id}")

			return {
				"success": True,
				"data": {"id": strategy_id}
			}
		except Exception as e:
			logger.error(f"更新策略失败: {e}")
			await self.session.rollback()
			return {
				"success": False,
				"error": str(e)
			}

	async def delete_strategy (
			self,
			strategy_id: str,
			user_id: str,
	) -> Dict[str, Any]:
		"""
		删除策略

		Args:
			strategy_id: 策略ID
			user_id: 用户ID

		Returns:
			删除结果
		"""
		try:
			strategy = await self.strategy_repo.get_by_id(strategy_id)
			if not strategy:
				return {
					"success": False,
					"error": f"策略 {strategy_id} 不存在",
					"error_code": ErrorCode.STRATEGY_NOT_FOUND
				}

			# W1：先于归属校验（原因同上）
			_guard = _dev_readonly_guard(strategy)
			if _guard:
				return _guard

			if strategy.user_id != user_id:
				return {
					"success": False,
					"error": "无权删除此策略",
					"error_code": ErrorCode.STRATEGY_NOT_FOUND
				}

			if strategy.status == StrategyLifecycleStatus.RUNNING:
				return {
					"success": False,
					"error": "策略运行中，无法删除",
					"error_code": ErrorCode.STRATEGY_NOT_RUNNING
				}

			# 删除参数（策略参数 ORM 未设 cascade，需手动逐表清理）
			await self.param_repo.delete_by_strategy_id(strategy_id)

			# 用 ORM session.delete() 触发 cascade，删除策略及关联的 versions/backtest_tasks/signals/orders/runs
			await self.session.delete(strategy)
			await self.session.flush()

			await self.session.commit()

			logger.info(f"删除策略成功: {strategy_id}")

			return {
				"success": True,
				"data": {"id": strategy_id}
			}
		except Exception as e:
			logger.error(f"删除策略失败: {e}")
			await self.session.rollback()
			return {
				"success": False,
				"error": str(e)
			}

	async def clone_strategy(
			self, strategy_id: str, user_id: str, new_name: str = None,
	) -> Dict[str, Any]:
		"""克隆策略为独立副本，用于调优而不影响原策略的实盘运行。"""
		try:
			original = await self.strategy_repo.get_by_id(strategy_id)
			if not original:
				return {"success": False, "error": f"策略 {strategy_id} 不存在"}
			if original.user_id != user_id:
				return {"success": False, "error": "无权克隆此策略"}

			params = await self.param_repo.get_by_strategy_id(strategy_id)
			param_dict = {p.param_name: p.param_value for p in params} if params else {}

			clone_data = {
				"name": new_name or f"{original.name}_副本",
				"description": f"克隆自 {original.name}",
				"code": original.code,
				"strategy_type": original.strategy_type,
				"class_name": getattr(original, "class_name", "") or "",
				"module_path": getattr(original, "module_path", "") or "",
				"user_id": user_id,
				"status": "draft",
			}
			clone = await self.strategy_repo.create(clone_data)
			await self.session.flush()

			for pname, pval in param_dict.items():
				await self.param_repo.create({
					"strategy_id": clone.id,
					"param_name": pname,
					"param_type": type(pval).__name__,
					"param_value": str(pval) if not isinstance(pval, (int, float, str)) else pval,
				})

			await self.session.commit()
			logger.info("策略 %s 已克隆为 %s", strategy_id, clone.id)
			return {"success": True, "data": {"id": str(clone.id), "name": clone_data["name"]}}
		except Exception as e:
			logger.error("克隆策略失败: %s", e)
			await self.session.rollback()
			return {"success": False, "error": str(e)}


	async def find_or_create_from_builtin(
			self,
			name: str,
			strategy_type: StrategyType,
			code: str,
			class_name: str,
			parameters: Dict[str, Any],
			user_id: str = "0",
			module_path: str = "",
	) -> Dict[str, Any]:
		"""查找或创建内置策略。v3.0: 合并策略类完整默认参数。"""
		try:
			# auto-fill code from module if empty (v3.4)
			if not code and module_path:
				import importlib, inspect, os as _os
				try:
					mod = importlib.import_module(module_path)
					src_file = getattr(mod, '__file__', '')
					if src_file and src_file.endswith('__init__.py'):
						# Package init — read the main strategy file instead
						pkg_dir = _os.path.dirname(src_file)
						for fname in _os.listdir(pkg_dir):
							if fname.endswith('.py') and fname != '__init__.py':
								fpath = _os.path.join(pkg_dir, fname)
								with open(fpath, 'r', encoding='utf-8') as _f:
									code = _f.read()
								break
					elif src_file and src_file.endswith('.py'):
						with open(src_file, 'r', encoding='utf-8') as _f:
							code = _f.read()
					if not code:
						code = inspect.getsource(mod)
				except Exception:
					pass
			full_params = dict(self._get_strategy_defaults(class_name))
			if parameters:
				full_params.update(parameters)

			rowcount = await self.strategy_repo.update_by(
				filters={"user_id": user_id, "class_name": class_name},
				data={"code": code},
			)
			if rowcount > 0:
				# 查出策略 ID 用于参数 upsert
				strategy_list = await self.strategy_repo.get_many(
					user_id=user_id, class_name=class_name, limit=1,
				)
				strategy = strategy_list[0]
				for key, value in full_params.items():
						await self.param_repo.batch_upsert(
							match_fields=["strategy_id", "param_name"],
							data_list=[{"strategy_id": strategy.id, "param_name": key,
								"param_type": type(value).__name__,
								"param_value": str(value) if not isinstance(value, (int, float, str)) else value,
								"created_at": datetime.now()}],
						)
				await self.session.commit()
				logger.info("内置策略已更新: %s (id=%s)", strategy.name, strategy.id)
				return {"success": True, "data": {"id": strategy.id, "name": strategy.name, "is_new": False}}
			result = await self.create_strategy(
				name=name, strategy_type=strategy_type, code=code,
				parameters=full_params, user_id=user_id,
			)
			if result.get("success"):
				result["is_new"] = True
			return result
		except Exception as e:
			logger.error("find_or_create 失败: %s", e)
			await self.session.rollback()
			return {"success": False, "error": str(e)}


	async def validate_strategy_code(
			self,
			strategy_id: str,
			user_id: str,
	) -> Dict[str, Any]:
		"""
		验证策略代码（v2.1: 不再改变状态，仅做语法检查和依赖审计）

		Args:
			strategy_id: 策略ID
			user_id: 用户ID

		Returns:
			验证结果（含 warnings/unknown_imports）
		"""
		try:
			strategy = await self.strategy_repo.get_by_id(strategy_id)
			if not strategy:
				return {
					"success": False,
					"error": f"策略 {strategy_id} 不存在"
				}

			if strategy.user_id != user_id:
				return {
					"success": False,
					"error": "无权操作此策略"
				}

			validation_result = await self._validate_strategy_code(strategy.code)
			if not validation_result["valid"]:
				return {
					"success": False,
					"error": validation_result["error"]
				}

			return {
				"success": True,
				"data": {
					"id": strategy_id,
					"status": strategy.status,
					"warnings": validation_result.get("warnings"),
					"unknown_imports": validation_result.get("unknown_imports"),
				},
			}
		except Exception as e:
			logger.error(f"验证策略代码失败: {e}")
			return {"success": False, "error": str(e)}

	# ---- 策略运行环境白名单 ----
	# 不在白名单中的 import 会在保存时给出警告，但仍允许保存
	ALLOWED_IMPORTS = {
		# Python 标准库（常用）
		"abc", "collections", "copy", "datetime", "decimal", "enum",
		"functools", "itertools", "json", "logging", "math", "operator",
		"os.path", "pathlib", "re", "statistics", "string", "time",
		"typing", "uuid", "warnings",
		# 数据处理
		"numpy", "pandas", "scipy", "scipy.stats", "scipy.optimize",
		"polars", "pandas_ta", "talib",
		# 本项目模块
		"core", "shared", "modules", "utils",
		"modules.strategy", "modules.strategy.strategies",
		"modules.strategy.strategies.base",
		"modules.strategy.strategies.base.base_strategy",
		"modules.strategy.constants", "modules.strategy.models",
		"core.engines.types.entities",
	}
	# 明确不可用的第三方 SDK（保存时直接拒绝）
	BLOCKED_IMPORTS = {
		"jqdata": "聚宽专有 SDK，不可在本地使用。请用 BaseStrategy.on_bar(bar) 替代。",
		"rqdatac": "米筐专有 SDK，不可在本地使用。",
		"xtquant": "迅投 QMT SDK，请确认环境配置。",
	}

	@staticmethod
	@staticmethod
	async def _validate_strategy_code(code: str) -> Dict[str, Any]:
		"""
		验证策略代码：语法检查 + 依赖白名单

		返回格式:
		    {"valid": True/False, "error": "...", "warnings": [...],
		     "unknown_imports": [...], "blocked_imports": [...]}
		"""
		try:
			# 1. 语法检查
			compile(code, "<string>", "exec")
		except SyntaxError as e:
			return {"valid": False, "error": f"代码语法错误: {e}"}
		except Exception as e:
			return {"valid": False, "error": f"验证失败: {e}"}

		# 2. 依赖检查（AST 提取 import 语句）
		import ast
		try:
			tree = ast.parse(code)
		except SyntaxError:
			return {"valid": True, "warnings": ["无法解析 AST，跳过依赖检查"]}

		imports = []
		for node in ast.walk(tree):
			if isinstance(node, ast.Import):
				for alias in node.names:
					imports.append(alias.name)
			elif isinstance(node, ast.ImportFrom):
				if node.module:
					imports.append(node.module)

		unknown = []
		blocked = []
		warnings = []

		for name in imports:
			# 精确匹配
			if name in StrategyService.ALLOWED_IMPORTS:
				continue
			# 前缀匹配（如 core.xxx.xxx 匹配 "core"）
			if any(name == p or name.startswith(p + ".") for p in StrategyService.ALLOWED_IMPORTS):
				continue

			# 阻塞列表
			if name in StrategyService.BLOCKED_IMPORTS:
				blocked.append(name)
			else:
				unknown.append(name)

		# 阻塞的导入 → 拒绝保存
		if blocked:
			details = "; ".join(
				f"{n}: {StrategyService.BLOCKED_IMPORTS.get(n, '不可用')}"
				for n in blocked
			)
			return {"valid": False, "error": f"代码引用了不支持的模块: {details}"}

		# 未知导入 → 警告但不阻塞
		if unknown:
			warnings.append(
				f"代码引用了未在白名单中的模块: {', '.join(unknown)}。"
				f"若回测时提示 ModuleNotFoundError，说明该模块未安装。"
			)

		result: Dict[str, Any] = {"valid": True}
		if warnings:
			result["warnings"] = warnings
		if unknown:
			result["unknown_imports"] = unknown
		return result

	async def snapshot_strategy_version(
		self, strategy_id: str, change_reason: str = "manual"
	) -> Optional[str]:
		"""
		v3.3: 为当前策略创建版本快照（代码 + 参数）。

		回测和启动策略前自动调用，确保每次回测/运行的参数可追溯。

		Returns:
			新版本 ID，失败时返回 None
		"""
		try:
			strategy = await self.strategy_repo.get_by_id(strategy_id)
			if not strategy:
				return None
			params = await self.param_repo.get_by_strategy_id(strategy_id)
			param_dict = {p.param_name: p.param_value for p in params}
			code = strategy.code or ""

			# 幂等：与最近一次快照的代码+参数完全一致时直接复用。
			# 理由：strategy_versions 有 UNIQUE(strategy_id, version_number)，
			# 而回测每次都会调本方法；不幂等会让重复回测把版本表撑爆并触发唯一冲突。
			recent = await self.version_repo.get_by_strategy_id(
				strategy_id, include_code=True, limit=1
			)
			if recent:
				latest = recent[0]
				if (latest.code_content or "") == code and (latest.parameters or {}) == param_dict:
					logger.info(
						f"策略版本复用: {strategy_id} v{latest.version_number} "
						f"(代码与参数未变化, {change_reason})"
					)
					return latest.id

			last_ver = await self.version_repo.get_latest_version_number(strategy_id)
			new_ver = self._increment_version(last_ver)

			version = await self.version_repo.create_version(
				strategy_id=strategy_id,
				version_number=new_ver,
				code_content=code,
				parameters=param_dict,
				description=f"Auto-snapshot: {change_reason}",
				is_current=False,
			)
			# 唯一 current 不变量：本次版本置当前、其余全置否（单条 UPDATE）
			await self.version_repo.unset_current_except(strategy_id, version.id)
			logger.info(f"策略版本快照: {strategy_id} v{new_ver} ({change_reason})")
			return version.id
		except Exception as e:
			# 快照失败不阻断回测，但必须 ERROR 级留痕（此前为 warning，生产里等于静默）
			logger.error(f"策略版本快照失败（回测将回退当前代码）: {e}")
			return None

	@staticmethod
	def _increment_version(last_ver: Optional[str]) -> str:
		"""版本号递增: '1.3' → '1.4', None → '1.0'"""
		if not last_ver:
			return "1.0"
		try:
			parts = last_ver.split(".")
			minor = int(parts[-1]) + 1
			return ".".join(parts[:-1] + [str(minor)])
		except (ValueError, IndexError):
			return "1.0"

	@staticmethod
	def _extract_class_name_from_code (code: str) -> str:
		"""
		从策略代码中提取类名

		Args:
			code: 策略代码

		Returns:
			类名
		"""
		import re
		# 匹配 class Xxx: 格式
		match = re.search(r'class\s+(\w+)\s*[(:]', code)
		if match:
			return match.group(1)
		# 如果没有找到类，默认使用 Strategy
		return "Strategy"

	@staticmethod
	def _to_dict (strategy) -> Dict[str, Any]:
		"""转换为字典 — v2.0: 包含 execution_mode"""
		return {
			"id": strategy.id,
			"name": strategy.name,
			"description": strategy.description,
			"class_name": getattr(strategy, "class_name", ""),
			"strategy_type": strategy.strategy_type,
			"status": strategy.status,
			"run_mode": getattr(strategy, "run_mode", "backtest"),
			"execution_mode": getattr(strategy, "execution_mode", None),
			"account_id": getattr(strategy, "account_id", None),
			"allocated_capital": float(strategy.allocated_capital) if getattr(strategy, "allocated_capital", None) else 0,

			"created_at": strategy.created_at.isoformat() if strategy.created_at else None,
			"updated_at": strategy.updated_at.isoformat() if strategy.updated_at else None,
		}

	@staticmethod
	def _version_to_dict (version) -> Dict[str, Any]:
		"""版本转换为字典"""
		return {
			"id": version.id,
			"version": version.version_number,
			"description": version.description,
			"code_content": version.code_content,
			"is_current": version.is_current,
			"created_at": version.created_at.isoformat() if version.created_at else None,
		}