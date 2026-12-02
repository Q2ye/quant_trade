# -*- coding: utf-8 -*-
"""
策略执行服务
负责策略的启动、停止、暂停、恢复等运行控制

v2.0: 接入 EventEngine，通过事件通知 StrategyManager 引擎执行实际策略生命周期。
      ExecutionService 负责 DB 操作 + 事件发布，StrategyManager 负责策略加载和运行。
"""
import logging
import math
from datetime import datetime
from typing import Dict, List, Any, Optional, Tuple

from sqlalchemy.ext.asyncio import AsyncSession

from modules.strategy.services.strategy_service import StrategyService
from modules.strategy.services.admission_gate import (
    admission_outcome,
    check_admission,
)
from modules.strategy.services.capital_limits import TARGET_CAPITAL_PARAM, clamp_s1_capital
from modules.strategy.constants import (
    StrategyLifecycleStatus,
    RunMode,
    ExecutionMode,
    ErrorCode,
)
from modules.strategy.models import StrategyState
from modules.strategy.utils.env_guard import can_run_live
from utils.core_utils.logging_utils.decision_log import decision_log_path
from shared.database.repositories.strategy.management import (
    StrategyRepository,
    StrategyRunRepository,
)
from shared.database.repositories import TradeRepository

logger = logging.getLogger(__name__)


def _dev_lifecycle_guard(strategy) -> Optional[Dict[str, Any]]:
    """F2（S5 评审）：dev 环境禁止对「生产在跑」实例做生命周期写操作。

    只认 `status == running`：`start/stop/pause/resume` 都会直接改写共享
    `strategies.status`，dev 一停就把生产实例的状态写歪。

    `run_mode=live` 的草稿/停止态**不在这里拦** —— 那条由
    `env_guard.can_run_live` 走 `LIVE_PRODUCTION_ONLY`（403），
    两套判据不抢同一语义（否则 dev 里正常的 live 冒烟会被改成 409）。
    """
    from modules.strategy.services.strategy_service import _is_dev_env

    if not _is_dev_env():
        return None
    if str(getattr(strategy, "status", "") or "") != "running":
        return None
    logger.warning(
        f"[dev 守卫] 拒绝对生产在跑策略的生命周期写操作: {getattr(strategy, 'id', '?')}"
    )
    return {
        "success": False,
        "error": "生产在跑策略在开发环境为只读，不可启动/停止/暂停/恢复",
        "error_code": ErrorCode.DEV_PROD_READONLY,
    }


class ExecutionService:
    """
    策略执行服务

    负责：
    - 策略启动/停止（DB 操作 + 事件发布）
    - 策略暂停/恢复
    - 运行状态管理
    - 持仓和资金管理

    注意：实际策略加载/初始化/运行由 StrategyManager 引擎负责。
    ExecutionService 通过 EventEngine 发布事件通知引擎执行。
    """

    def __init__(
        self,
        session: AsyncSession,
        event_engine=None,
    ):
        """
        初始化服务

        Args:
            session: 数据库会话
            event_engine: 事件引擎（可选，用于通知 StrategyManager）
        """
        self.session = session
        self.event_engine = event_engine
        self.strategy_repo = StrategyRepository(session)
        self.strategy_run_repo = StrategyRunRepository(session)
        self.trade_repo = TradeRepository(session)

    async def _get_target_capital(self, strategy_id: str) -> float:
        """策略声明的目标仓位（``strategy_parameters.target_capital``，元；T2-5）。

        未声明/查询失败一律返回 ``0.0`` —— 走"未校验"分支，不让 S1 上限变成
        启动前置条件（口径定案见 capital_limits 模块 docstring）。
        """
        try:
            from sqlalchemy import text

            row = (
                await self.session.execute(
                    text(
                        "SELECT param_value FROM strategy_parameters "
                        "WHERE strategy_id = :sid AND param_name = :name"
                    ),
                    {"sid": strategy_id, "name": TARGET_CAPITAL_PARAM},
                )
            ).first()
            return float(row[0]) if row and row[0] is not None else 0.0
        except Exception as exc:  # 非致命：未声明就只告警不钳制
            logger.warning("读取目标仓位失败（S1 上限未校验）%s: %s", strategy_id, exc)
            return 0.0

    def _check_live_admission(
        self,
        strategy: Any,
        run_mode: RunMode,
        force_admission: bool,
        user_id: str,
    ) -> Tuple[List[str], Optional[Dict[str, Any]]]:
        """实盘准入门唯一判定点（T2-2 / T2-2.1）。

        ``start_strategy`` 与 ``resume_strategy`` 共用：**任何**进入 running 的
        live 路径都必须过这道门，否则"暂停再恢复"就能绕过准入（评审 T2-2.1 M4）。

        Returns:
            (warnings, block_response)：``block_response`` 非 None 时调用方直接返回它。
        """
        if run_mode != RunMode.LIVE:
            return [], None

        strategy_id = getattr(strategy, "id", "") or ""
        admission = check_admission(
            strategy_id,
            strategy_type=getattr(strategy, "strategy_type", None),
        )
        action, warnings = admission_outcome(admission, run_mode, force_admission)

        if action == "block":
            detail = "；".join(admission.errors[:5])
            logger.error("实盘准入未通过，拒绝 %s：%s", strategy_id, detail)
            return warnings, {
                "success": False,
                "error": f"策略未通过实盘准入：{detail}",
                "error_code": ErrorCode.ADMISSION_NOT_READY,
                # 顶层字段供 service 层调用方；data 供 HTTP 层透出
                "admission_errors": admission.errors,
                "admission_record": str(admission.path),
                "data": {
                    "error": f"策略未通过实盘准入：{detail}",
                    "error_code": ErrorCode.ADMISSION_NOT_READY,
                    "admission_errors": admission.errors,
                    "admission_record": str(admission.path),
                },
            }

        if action == "warn":
            if force_admission:
                logger.error(
                    "[ADMISSION-FORCED] 实盘准入未通过，按 force_admission "
                    "强制放行 strategy=%s user=%s 详情：%s",
                    strategy_id,
                    user_id,
                    "；".join(admission.errors[:5]),
                )
            else:
                logger.warning(
                    "实盘准入未通过（warn 模式放行，切换 enforce 前须补齐记录）"
                    "%s：%s",
                    strategy_id,
                    "；".join(admission.errors[:5]),
                )
        return warnings, None

    async def start_strategy(
            self,
            strategy_id: str,
            user_id: str,
            capital: Optional[float] = None,
            parameters: Optional[Dict[str, Any]] = None,
            run_mode: RunMode = RunMode.LIVE,
            execution_mode: ExecutionMode = ExecutionMode.SEMI_AUTO,
            account_id: Optional[str] = None,
            force_admission: bool = False,
    ) -> Dict[str, Any]:
        """
        启动策略

        1. 校验策略状态、权限、账户资金
        2. 更新 DB: status=RUNNING, run_mode, execution_mode, account_id, allocated_capital
        3. 创建 strategy_runs 记录（含 account_id）
        4. 发布 StrategyStartedEvent → StrategyManager 响应并真正加载执行

        Args:
            strategy_id: 策略ID
            user_id: 用户ID
            capital: 初始资金/分配额度
            parameters: 运行参数
            run_mode: 运行模式
            execution_mode: 执行模式（半自动/全自动）
            account_id: 绑定的交易账户ID（实盘必选）
            force_admission: 实盘准入二次确认（ADMISSION_ENFORCEMENT=enforce 时
                仍允许启动，但会在日志与返回体中留下告警）

        Returns:
            启动结果
        """
        try:
            # 获取策略
            strategy = await self.strategy_repo.get_by_id(strategy_id)
            if not strategy:
                return {
                    "success": False,
                    "error": f"策略 {strategy_id} 不存在",
                    "error_code": ErrorCode.STRATEGY_NOT_FOUND,
                }

            # F2（S5 评审）：dev 环境不得对生产在跑实例做生命周期写操作
            # —— 共享 `strategies.status`，start/stop/pause/resume 都会直接写它。
            _guard = _dev_lifecycle_guard(strategy)
            if _guard:
                return _guard

            if strategy.user_id != user_id:
                return {
                    "success": False,
                    "error": "无权操作此策略",
                    "error_code": ErrorCode.STRATEGY_NOT_FOUND,
                }

            # 检查状态：仅阻止重复启动
            if strategy.status == StrategyLifecycleStatus.RUNNING:
                logger.warning(f"策略 {strategy_id} 已在运行中，跳过启动")
                return {
                    "success": False,
                    "error": "策略已在运行中",
                    "error_code": ErrorCode.STRATEGY_ALREADY_RUNNING,
                }

            # v2.1: 使用状态转换矩阵校验
            if StrategyLifecycleStatus.RUNNING not in StrategyLifecycleStatus.allowed_transitions(
                StrategyLifecycleStatus(strategy.status)
            ):
                return {
                    "success": False,
                    "error": f"当前状态 {strategy.status} 不允许启动",
                    "error_code": ErrorCode.STRATEGY_INVALID_PARAMETER,
                }

            # 2026-11-08：live 只在 production 启动（写库前拒绝；
            # 不创建 strategy_runs、不写 running、不发事件）
            if not can_run_live(run_mode):
                logger.warning("非生产环境拒绝启动 live 策略: %s", strategy_id)
                return {
                    "success": False,
                    "error": "live 策略仅允许在 production 环境启动",
                    "error_code": ErrorCode.LIVE_PRODUCTION_ONLY,
                }

            # 2026-11-26（T2-2），2026-11-27（T2-2.1）：实盘准入门——结构校验
            # 06 标准 §四 的申报与 ①层 B1–B5 结论。默认 warn 只告警；
            # ADMISSION_ENFORCEMENT=enforce 时拒绝未达标的 live 启动
            # （除非调用方 force_admission=True 二次确认，留 [ADMISSION-FORCED] 痕迹）。
            admission_warnings, _blocked = self._check_live_admission(
                strategy, run_mode, force_admission, user_id
            )
            if _blocked is not None:
                return _blocked

            # 获取或设置初始资金（v6.13: 默认用 DB allocated_capital，而非硬编码 100 万。
            # 原 bug：实盘策略 allocated_capital=1万，但未传 capital 时默认 100 万 →
            # 策略按 100 万算仓位，10k 账户下仓位过大无法成交。）
            if capital is None:
                _db_cap = float(getattr(strategy, "allocated_capital", 0) or 0)
                capital = _db_cap if _db_cap > 0 else 1000000.0

            if capital <= 0 or not math.isfinite(capital):
                return {
                    "success": False,
                    "error": "初始资金必须是大于0的有限数值",
                    "error_code": ErrorCode.STRATEGY_INSUFFICIENT_CAPITAL,
                }

            # 2026-11-27（T2-5 / 17 号 §1-6）：06 标准 §三要求 S1 小资金实盘
            # 「资金 ≤ 目标仓位的 20–30%」。目标仓位取策略声明的
            # strategy_parameters.target_capital（未声明则不钳制，只告警）。
            if run_mode == RunMode.LIVE:
                _target = await self._get_target_capital(strategy_id)
                capital, _cap_warnings = clamp_s1_capital(capital, _target)
                if _cap_warnings:
                    admission_warnings = list(admission_warnings) + list(_cap_warnings)
                    for _w in _cap_warnings:
                        logger.warning("S1 资金上限: %s", _w)

            # v3.3: 获取当前策略版本用于溯源
            strategy_version_id = None
            try:
                from shared.database.repositories.strategy.management.strategy_version_repo import (
                    StrategyVersionRepository
                )
                version_repo = StrategyVersionRepository(self.session)
                current_version = await version_repo.get_current_version(strategy_id)
                if current_version:
                    strategy_version_id = current_version.id
            except Exception:
                pass

            # 创建策略运行记录
            # T7-4：把「本次运行去哪查决策日志」一并记下来。决策过程不落库
            # （见 CLAUDE.md「日志」节），排障时只能靠日志；此前该列无人写入。
            # 解析不到就写 NULL —— 不猜、不编路径。
            try:
                log_path = decision_log_path()
            except Exception as exc:  # 红线：日志路径问题不得阻断启动
                log_path = None
                logger.warning(f"解析决策日志路径失败（不影响启动）: {exc}")
            run_data = {
                "strategy_id": strategy_id,
                "run_mode": run_mode.value,
                "execution_mode": execution_mode.value,
                "account_id": account_id,
                "allocated_capital": capital,
                "status": "running",
                "started_at": datetime.now(),
                "strategy_version_id": strategy_version_id,
                "log_path": log_path,
            }
            run_record = await self.strategy_run_repo.create(run_data)
            if log_path:
                logger.info(f"策略 {strategy_id} 运行记录已关联决策日志: {log_path}")
            else:
                logger.info(
                    f"策略 {strategy_id} 运行记录未关联决策日志"
                    "（决策日志 handler 未就绪或非文件型）"
                )

            # v3.3: 实盘启动前校验回测验证状态（仅告警，不阻塞）
            if run_mode == RunMode.LIVE and strategy.status not in (
                StrategyLifecycleStatus.BACKTESTED.value,
                StrategyLifecycleStatus.STOPPED.value,
            ):
                logger.warning(
                    f"策略 {strategy_id} 未回测验证 (status={strategy.status})，建议先运行回测"
                )

            # 更新策略状态 + 绑定账户 + 记录分配资金
            strategy.status = StrategyLifecycleStatus.RUNNING.value
            strategy.run_mode = run_mode.value
            strategy.execution_mode = execution_mode.value
            strategy.account_id = account_id if account_id else None
            strategy.allocated_capital = capital
            strategy.updated_at = datetime.now()

            await self.session.commit()
            await self.session.refresh(strategy)

            logger.info(
                f"策略启动成功(DB): {strategy_id}, status={strategy.status}, "
                f"run_mode={strategy.run_mode}, execution_mode={getattr(strategy, 'execution_mode', 'N/A')}, "
                f"资金: {capital}, account_id={account_id}"
            )

            # v2.0: 发布事件通知 StrategyManager 引擎加载并执行策略
            if self.event_engine:
                try:
                    from modules.strategy.events.lifecycle_events import StrategyStartedEvent
                    event = StrategyStartedEvent(
                        strategy_id=strategy_id,
                        user_id=user_id,
                        initial_capital=capital,
                        parameters=parameters or {},
                        run_mode=run_mode.value,
                        execution_mode=execution_mode.value,
                        account_id=account_id or "",
                    )
                    await self.event_engine.put(event)
                    logger.info(f"已发布 StrategyStartedEvent: {strategy_id}")
                except Exception as e:
                    logger.error(f"发布 StrategyStartedEvent 失败: {e}")
                    # 事件发布失败不阻塞 HTTP 响应

            return {
                "success": True,
                "data": {
                    "strategy_id": strategy_id,
                    "run_id": run_record.id if run_record else None,
                    "status": "running",
                    "run_mode": run_mode.value,
                    "execution_mode": execution_mode.value,
                    "account_id": account_id,
                    "capital": capital,
                    "started_at": datetime.now().isoformat(),
                    "admission_warnings": admission_warnings,
                },
            }
        except Exception as e:
            logger.error(f"启动策略失败: {e}")
            await self.session.rollback()
            return {"success": False, "error": str(e)}

    async def update_allocated_capital(
            self, strategy_id: str, new_capital: float, user_id: str = "",
            internal: bool = False, commit: bool = True,
    ) -> Dict[str, Any]:
        """运行时调整策略的 allocated_capital。

        ``commit=False`` 供组合调仓使用：多笔资本写入 + 组合状态/净值在同一事务内
        统一提交，任一失败可整体回滚（S5 复审三轮发现 2）。
        """
        try:
            strategy = await self.strategy_repo.get_by_id(strategy_id)
            if not strategy:
                return {"success": False, "error": f"策略不存在: {strategy_id}"}

            # 2026-08 修复：移除固定 1 万下限。rebalance 已按账户比例动态下限
            # （max(1000, 账户×5%)，weight=0 时置 0），此处旧 1 万下限会架空 rebalance
            # 的小权重分配（如 2 万账户 attack 10% → 2055 被拒），致 allocated_capital
            # 长期虚高、合计 > 账户总资产。仅保留非负校验。
            if new_capital < 0:
                return {"success": False, "error": "allocated_capital 不能为负数"}

            # F2 补充（S5 复审 2026-12-02）：allocated_capital 与 status 同属共享三表，
            # dev 同样不得改「生产在跑」实例。
            # 归属校验用显式 `internal` 标记，不再用「user_id 为空」当哨兵 ——
            # 哨兵会让未来漏传 user_id 的调用方直接越权（S5 复审二轮发现 3）。
            _guard = _dev_lifecycle_guard(strategy)
            if _guard:
                return _guard
            # 归属：非 internal 时 user_id 必须非空且与策略属主一致 ——
            # 「两边都为空」不再放行（S5 复审四轮发现 3）。
            if not internal and (
                not user_id or getattr(strategy, "user_id", None) != user_id
            ):
                return {
                    "success": False,
                    "error": "无权修改此策略",
                    "error_code": ErrorCode.STRATEGY_NOT_FOUND,
                }

            old_capital = float(getattr(strategy, "allocated_capital", 0) or 0)
            strategy.allocated_capital = new_capital
            strategy.updated_at = datetime.now()
            if commit:
                await self.session.commit()

            logger.info(
                f"策略 {strategy_id} allocated_capital: {old_capital:,.0f} -> {new_capital:,.0f}"
            )
            return {"success": True, "old_capital": old_capital, "new_capital": new_capital}
        except Exception as e:
            logger.error(f"更新 allocated_capital 失败: {e}")
            await self.session.rollback()
            return {"success": False, "error": str(e)}

    async def stop_strategy(
            self,
            strategy_id: str,
            user_id: str,
            force: bool = False,
    ) -> Dict[str, Any]:
        """
        停止策略

        Args:
            strategy_id: 策略ID
            user_id: 用户ID
            force: 是否强制停止

        Returns:
            停止结果
        """
        try:
            # 获取策略
            strategy = await self.strategy_repo.get_by_id(strategy_id)
            if not strategy:
                return {
                    "success": False,
                    "error": f"策略 {strategy_id} 不存在",
                    "error_code": ErrorCode.STRATEGY_NOT_FOUND,
                }

            # F2（S5 评审）：dev 环境不得对生产在跑实例做生命周期写操作
            # —— 共享 `strategies.status`，start/stop/pause/resume 都会直接写它。
            _guard = _dev_lifecycle_guard(strategy)
            if _guard:
                return _guard

            if strategy.user_id != user_id:
                return {
                    "success": False,
                    "error": "无权操作此策略",
                    "error_code": ErrorCode.STRATEGY_NOT_FOUND,
                }

            # 检查状态：允许 RUNNING、PAUSED、ERROR 状态下停止
            if strategy.status not in (
                StrategyLifecycleStatus.RUNNING.value,
                StrategyLifecycleStatus.PAUSED.value,
                StrategyLifecycleStatus.ERROR.value,
            ):
                return {
                    "success": False,
                    "error": f"策略状态为 {strategy.status}，无法停止",
                    "error_code": ErrorCode.STRATEGY_NOT_RUNNING,
                }

            # 获取运行记录
            runs = await self.strategy_run_repo.get_by_strategy_id(strategy_id)
            active_run = None
            for run in runs:
                if run.status == "running":
                    active_run = run
                    break

            # 更新运行记录
            if active_run:
                await self.strategy_run_repo.update(active_run.id, {
                    "status": "stopped",
                    "stopped_at": datetime.now(),
                })

            # 计算绩效
            performance = await self._calculate_performance(strategy_id)

            # 直接修改 ORM 对象
            strategy.status = StrategyLifecycleStatus.STOPPED.value
            strategy.updated_at = datetime.now()

            await self.session.commit()
            await self.session.refresh(strategy)

            # v2.0: 发布事件通知 StrategyManager 停止策略
            if self.event_engine:
                try:
                    from modules.strategy.events.lifecycle_events import StrategyStoppedEvent
                    event = StrategyStoppedEvent(
                        strategy_id=strategy_id,
                        user_id=user_id,
                        reason="manual" if not force else "force",
                        performance_summary=performance,
                    )
                    await self.event_engine.put(event)
                    logger.info(f"已发布 StrategyStoppedEvent: {strategy_id}")
                except Exception as e:
                    logger.error(f"发布 StrategyStoppedEvent 失败: {e}")

            logger.info(f"策略停止成功: {strategy_id}")

            return {
                "success": True,
                "data": {
                    "strategy_id": strategy_id,
                    "status": "stopped",
                    "performance": performance,
                    "stopped_at": datetime.now().isoformat(),
                },
            }
        except Exception as e:
            logger.error(f"停止策略失败: {e}")
            await self.session.rollback()
            return {"success": False, "error": str(e)}

    async def pause_strategy(
            self,
            strategy_id: str,
            user_id: str,
    ) -> Dict[str, Any]:
        """
        暂停策略

        Args:
            strategy_id: 策略ID
            user_id: 用户ID

        Returns:
            暂停结果
        """
        try:
            strategy = await self.strategy_repo.get_by_id(strategy_id)
            if not strategy:
                return {
                    "success": False,
                    "error": f"策略 {strategy_id} 不存在",
                }

            # F2（S5 评审）：dev 环境不得对生产在跑实例做生命周期写操作
            # —— 共享 `strategies.status`，start/stop/pause/resume 都会直接写它。
            _guard = _dev_lifecycle_guard(strategy)
            if _guard:
                return _guard

            if strategy.user_id != user_id:
                return {
                    "success": False,
                    "error": "无权操作此策略",
                }

            # v2.1: 检查转换合法性
            from_status = StrategyLifecycleStatus(strategy.status)
            if StrategyLifecycleStatus.PAUSED not in StrategyLifecycleStatus.allowed_transitions(from_status):
                return {
                    "success": False,
                    "error": f"当前状态 {strategy.status} 不允许暂停",
                }

            # 直接修改 ORM 对象
            strategy.status = StrategyLifecycleStatus.PAUSED.value
            strategy.updated_at = datetime.now()

            await self.session.commit()
            await self.session.refresh(strategy)

            # v2.0: 发布暂停事件
            if self.event_engine:
                try:
                    from modules.strategy.events.lifecycle_events import StrategyPausedEvent
                    event = StrategyPausedEvent(
                        strategy_id=strategy_id,
                        user_id=user_id,
                        reason="manual",
                    )
                    await self.event_engine.put(event)
                except Exception as e:
                    logger.error(f"发布 StrategyPausedEvent 失败: {e}")

            return {
                "success": True,
                "data": {
                    "strategy_id": strategy_id,
                    "status": "paused",
                },
            }
        except Exception as e:
            logger.error(f"暂停策略失败: {e}")
            await self.session.rollback()
            return {"success": False, "error": str(e)}

    async def resume_strategy(
            self,
            strategy_id: str,
            user_id: str,
            force_admission: bool = False,
    ) -> Dict[str, Any]:
        """
        恢复策略

        Args:
            strategy_id: 策略ID
            user_id: 用户ID
            force_admission: 准入未达标时是否强制放行（与 start_strategy 同义，
                留 ``[ADMISSION-FORCED]`` ERROR 痕迹）

        Returns:
            恢复结果
        """
        try:
            strategy = await self.strategy_repo.get_by_id(strategy_id)
            if not strategy:
                return {
                    "success": False,
                    "error": f"策略 {strategy_id} 不存在",
                }

            # F2（S5 评审）：dev 环境不得对生产在跑实例做生命周期写操作
            # —— 共享 `strategies.status`，start/stop/pause/resume 都会直接写它。
            _guard = _dev_lifecycle_guard(strategy)
            if _guard:
                return _guard

            if strategy.user_id != user_id:
                return {
                    "success": False,
                    "error": "无权操作此策略",
                }

            # 2026-11-08：live 只在 production 恢复（写库前拒绝）
            if not can_run_live(getattr(strategy, "run_mode", "live")):
                logger.warning("非生产环境拒绝恢复 live 策略: %s", strategy_id)
                return {
                    "success": False,
                    "error": "live 策略仅允许在 production 环境恢复",
                    "error_code": ErrorCode.LIVE_PRODUCTION_ONLY,
                }

            # T2-2.1：恢复 live 同样要过实盘准入门 —— 否则"启动被拒 → 改一下状态 →
            # 恢复"就能绕过准入门（评审 M4）。门与 start_strategy 共用同一判定点。
            _resume_mode = getattr(strategy, "run_mode", "live")
            try:
                _resume_run_mode = (
                    RunMode(_resume_mode) if isinstance(_resume_mode, str) else _resume_mode
                )
            except ValueError:
                # DB 脏值/手工改写：旧路径（can_run_live）对未知 run_mode 按 live 处理，
                # 这里保持一致并留痕，避免返回不可读的 "'LIVE' is not a valid RunMode"
                # （评审 F4）。
                logger.warning(
                    "恢复策略: run_mode=%r 无法识别，按 live 处理 %s",
                    _resume_mode,
                    strategy_id,
                )
                _resume_run_mode = RunMode.LIVE
            _admission_warnings, _blocked = self._check_live_admission(
                strategy, _resume_run_mode, force_admission, user_id
            )
            if _blocked is not None:
                return _blocked

            # v2.1: 检查转换合法性
            from_status = StrategyLifecycleStatus(strategy.status)
            if StrategyLifecycleStatus.RUNNING not in StrategyLifecycleStatus.allowed_transitions(from_status):
                return {
                    "success": False,
                    "error": f"当前状态 {strategy.status} 不允许恢复",
                }

            # 直接修改 ORM 对象
            strategy.status = StrategyLifecycleStatus.RUNNING.value
            strategy.updated_at = datetime.now()

            await self.session.commit()
            await self.session.refresh(strategy)

            # v2.0: 发布恢复事件
            if self.event_engine:
                try:
                    from modules.strategy.events.lifecycle_events import StrategyResumedEvent
                    event = StrategyResumedEvent(
                        strategy_id=strategy_id,
                        user_id=user_id,
                        run_mode=getattr(strategy, "run_mode", "live"),
                    )
                    await self.event_engine.put(event)
                except Exception as e:
                    logger.error(f"发布 StrategyResumedEvent 失败: {e}")

            return {
                "success": True,
                "data": {
                    "strategy_id": strategy_id,
                    "status": "running",
                },
            }
        except Exception as e:
            logger.error(f"恢复策略失败: {e}")
            await self.session.rollback()
            return {"success": False, "error": str(e)}

    async def get_strategy_status(
            self,
            strategy_id: str,
            user_id: str,
    ) -> Dict[str, Any]:
        """
        获取策略状态

        Args:
            strategy_id: 策略ID
            user_id: 用户ID

        Returns:
            策略状态
        """
        try:
            strategy = await self.strategy_repo.get_by_id(strategy_id)
            if not strategy:
                return {
                    "success": False,
                    "error": f"策略 {strategy_id} 不存在",
                }

            if strategy.user_id != user_id:
                return {
                    "success": False,
                    "error": "无权访问此策略",
                }

            # 获取运行信息
            runs = await self.strategy_run_repo.get_by_strategy_id(strategy_id)
            active_run = None
            for run in runs:
                if run.status == "running":
                    active_run = run
                    break

            return {
                "success": True,
                "data": {
                    "strategy_id": strategy_id,
                    "name": strategy.name,
                    "status": strategy.status,
                    "run_mode": getattr(strategy, "run_mode", None),
                    "execution_mode": getattr(strategy, "execution_mode", None),
                    "is_running": strategy.status == StrategyLifecycleStatus.RUNNING,
                    "run_id": active_run.id if active_run else None,
                    "started_at": (
                        active_run.started_at.isoformat()
                        if active_run and active_run.started_at
                        else None
                    ),
                },
            }
        except Exception as e:
            logger.error(f"获取策略状态失败: {e}")
            return {
                "success": False,
                "error": str(e),
            }

    async def _calculate_performance(self, strategy_id: str) -> Dict[str, Any]:
        """
        计算策略绩效

        Args:
            strategy_id: 策略ID

        Returns:
            绩效数据
        """
        # 获取运行记录
        runs = await self.strategy_run_repo.get_by_strategy_id(strategy_id)
        if not runs:
            return {}

        # 从成交记录计算实际绩效
        trades = await self.trade_repo.get_by_strategy_id(
            strategy_id, limit=100000,
        )

        total_trades = len(trades)
        winning_trades = 0
        losing_trades = 0
        total_pnl = 0.0

        for trade in trades:
            pnl = float(trade.pnl) if hasattr(trade, 'pnl') else 0.0
            total_pnl += pnl
            if pnl > 0:
                winning_trades += 1
            elif pnl < 0:
                losing_trades += 1

        return {
            "total_trades": total_trades,
            "winning_trades": winning_trades,
            "losing_trades": losing_trades,
            "total_pnl": round(total_pnl, 4),
        }
