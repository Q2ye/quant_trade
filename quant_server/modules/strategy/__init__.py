# -*- coding: utf-8 -*-
"""
策略模块
负责策略管理、策略执行、信号生成等核心功能

模块结构：
- constants: 常量定义
- models: 数据模型
- events: 事件定义
- engines: 策略引擎
- services: 业务服务
- strategies: 策略实现
- tasks: 异步任务
- handlers: API处理函数
"""

import functools
import logging

# 导入子模块
from . import constants
from . import engines
from . import events
from . import handlers
from . import models
from . import services
from . import strategies
from . import tasks
# 导入常量
from .constants import (
	StrategyType,
	StrategyLifecycleStatus,
	RunMode,
	ErrorCode,
)

# 模块元数据
__version__ = "1.0.0"
__author__ = "量化交易系统团队"
__description__ = "量化交易系统策略管理模块"

logger = logging.getLogger(__name__)

# T5-4(5-6)：pending_manual 信号的保留天数（超期未确认即置 expired）
SIGNAL_PENDING_TTL_DAYS = 3


# 导出主要接口
async def shutdown () -> None:
	"""策略模块关闭函数"""
	logger.info("策略模块已关闭")


__all__ = [
	# 子模块
	"constants",
	"models",
	"events",
	"engines",
	"services",
	"strategies",
	"tasks",
	"handlers",
	# 常量
	"StrategyType",
	"StrategyLifecycleStatus",
	"RunMode",
	"ErrorCode",
	# 初始化函数
	"initialize",
	"shutdown",
]


# 模块初始化函数 - 符合主启动文件期望的接口
def _build_composite_service(session, strategy_manager, event_engine=None):
    """构造 `CompositeService` 的唯一入口（生产路径走这里）。

    17 号 §8-9 / T6-5：调仓事件必须拿到真的事件引擎 —— 早前两处生产构造点都没传
    `event_engine`，导致 `PortfolioRebalanceEvent` 永远不会发出（评审 F1）。
    """
    from modules.strategy.services.composite_service import CompositeService

    return CompositeService(
        session=session,
        strategy_manager=strategy_manager,
        event_engine=event_engine,
    )


async def run_composite_rebalance_task(today=None, *, main_engine, event_engine):
    """日终组合 rebalance（模块级函数，便于单测直接驱动）。

    17 号 §8-9 / T6-5：`event_engine` 是**必填关键字实参** —— 早前它由 `initialize`
    里的闭包捕获，漏传时不会有任何报错，只是事件永远发不出去（二轮评审 N1 指出这种
    回退无法被任何用例捕获）。改为模块级函数 + `functools.partial` 绑定后：
    ① 函数体可被单测直接驱动；② 注册处漏传 `event_engine` 会在任务运行时抛
    `TypeError`（响铃）而不是静默降级。
    """
    from shared.database.session import get_session_manager

    strategy_mgr = await main_engine.get_module_engine("strategy_manager")
    sm = get_session_manager()
    try:
        async with sm.get_session() as _cs:
            svc = _build_composite_service(_cs, strategy_mgr, event_engine)
            result = await svc.run_daily_rebalance()
            # S5 复审三轮发现 1：有组合失败时不能打「完成」。
            if result.get("failed"):
                logger.error(
                    "组合每日 rebalance 部分失败: %s 个失败 / %s 个处理",
                    result["failed"], result.get("processed", 0),
                )
            else:
                logger.info("组合每日 rebalance 完成: %s", result.get("processed", 0))
    except Exception as e:
        logger.warning("组合每日 rebalance 失败（非致命）: %s", e)


async def initialize (
        main_engine=None,
        event_engine=None,
        config=None
) -> bool:
    """
    策略模块初始化函数（Eager Manager + Lazy Engine 模式）

    策略管理器（StrategyManager）常驻运行，订阅数据事件；
    具体策略引擎（CTA/Alpha/AI）按需由 EngineFactory 创建。

    Args:
        main_engine: 主引擎实例
        event_engine: 事件引擎实例
        config: 模块配置

    Returns:
        bool: 初始化是否成功
    """
    # 初始化变量
    success = False
    init_result = {}

    try:
        logger.info("开始初始化策略模块...")

        # 获取数据库会话 - 使用正确的上下文管理器方式
        if main_engine and hasattr(main_engine, 'get_async_session'):
            factory = main_engine.get_async_session()
            async with factory() as session:
                init_result = await _initialize_strategy_module(
                    session, main_engine, event_engine, config or {}
                )
            success = init_result.get('status') != 'failed'
        else:
            from shared.database.session import get_session_manager

            session_manager = get_session_manager()
            async with session_manager.get_session() as session:
                init_result = await _initialize_strategy_module(
                    session, main_engine, event_engine, config or {}
                )
                success = init_result.get('status') != 'failed'

        # 记录初始化结果
        if success:
            print(f"✅ 策略模块初始化成功: {init_result.get('message', '完成')}")
        else:
            print(f"⚠️  策略模块初始化警告: {init_result.get('message', '存在警告')}")

        # ===== 2026-08 C15：注册日终驱动任务（依赖反转，闭包捕获 main_engine）=====
        if main_engine and hasattr(main_engine, "register_daily_task"):
            # 依赖反转：把 main_engine / event_engine 绑成关键字实参，函数体在
            # run_composite_rebalance_task 里（可被单测直接驱动）。
            _task_rebalance = functools.partial(
                run_composite_rebalance_task,
                main_engine=main_engine,
                event_engine=event_engine,
            )

            async def _task_drive(today):
                strategy_mgr = await main_engine.get_module_engine("strategy_manager")
                try:
                    if strategy_mgr and hasattr(strategy_mgr, "run_daily_strategies"):
                        signals = await strategy_mgr.run_daily_strategies(today)
                        logger.info("日终策略驱动完成: %d 个信号", len(signals) if signals else 0)
                    else:
                        logger.warning("StrategyManager 未就绪，跳过策略驱动")
                except Exception as e:
                    logger.exception("日终策略驱动失败: %s", e)

            async def _task_capital_sync(today):
                """B1: 非组合 live 策略的 sizing 基准，每日按绑定账户权益同步。

                必须排在日终结算（daily_settlement, pre_gate order=40）之后，故用
                phase=post_gate；order=5 早于 composite_rebalance(10)，保证组合内外
                互不覆盖（两类策略由 composite_group_id IS NULL 硬隔离）。
                """
                strategy_mgr = await main_engine.get_module_engine("strategy_manager")
                try:
                    if strategy_mgr and hasattr(strategy_mgr, "sync_standalone_strategy_capital"):
                        _n = await strategy_mgr.sync_standalone_strategy_capital()
                        if _n:
                            logger.info("独立策略 sizing 基准同步完成: %d 个策略", _n)
                except Exception as e:
                    logger.warning("独立策略 sizing 基准同步失败（非致命）: %s", e)

            async def _task_signal_expiry(today):
                """T5-4(5-6)：把超过保留期的 pending_manual 信号标记为 expired。

                此前 `expire_stale_signals` 只有定义、全仓零调用 → 人工待办列表只增不减。
                只动 pending_manual，不触碰 confirmed/executed。
                """
                from datetime import date as _date, timedelta as _timedelta

                from shared.database.session import get_session_manager
                from shared.database.repositories.strategy.signal.signal_repo_v2 import (
                    expire_stale_signals,
                )

                cutoff = (today if isinstance(today, _date) else _date.today()) - _timedelta(
                    days=SIGNAL_PENDING_TTL_DAYS
                )
                try:
                    async with get_session_manager().get_session() as _s:
                        n = await expire_stale_signals(_s, cutoff)
                        if n:
                            logger.info("过期信号清理完成: %d 条（截止 %s）", n, cutoff)
                except Exception as e:
                    logger.warning("过期信号清理失败（非致命）: %s", e)

            await main_engine.register_daily_task("strategy_capital_sync", _task_capital_sync, phase="post_gate", order=5)
            await main_engine.register_daily_task("signal_expiry", _task_signal_expiry, phase="post_gate", order=15)
            await main_engine.register_daily_task("composite_rebalance", _task_rebalance, phase="post_gate", order=10)
            await main_engine.register_daily_task("strategy_drive", _task_drive, phase="post_gate", order=20)
        return success

    except Exception as e:
        print(f"❌ 策略模块初始化失败: {str(e)}")
        logger.exception("策略模块初始化失败")
        return False

async def _initialize_strategy_module(session, main_engine, event_engine, config: dict) -> dict:
    """
    策略模块内部初始化逻辑（Eager Manager + Lazy Engine 模式）

    StrategyManager 常驻运行，订阅数据同步事件，驱动策略执行；
    EngineFactory 按策略类型懒加载创建 CTA/Alpha/AI 引擎。

    Args:
        session: 数据库会话
        main_engine: 主引擎实例
        event_engine: 事件引擎实例
        config: 模块配置

    Returns:
        dict: 初始化结果
    """
    from sqlalchemy import text

    try:
        # 1. 检查必要的表
        from sqlalchemy import inspect
        tables = await session.run_sync(
            lambda sync_session: inspect(sync_session.connection()).get_table_names()
        )

        required_tables = [
            "strategies",
            "strategy_runs",
            "strategy_templates",
            "positions"
        ]

        missing_tables = [t for t in required_tables if t not in tables]

        if missing_tables:
            logger.warning(f"策略模块缺少表: {missing_tables}")
            return {
                "status": "degraded",
                "missing_tables": missing_tables,
                "message": "策略模块初始化完成，但缺少必要的表"
            }

        # 2. 检查数据库连接
        await session.execute(text("SELECT 1"))

        # 3. 创建 Eager Manager — StrategyManager（常驻运行，订阅数据事件）
        from modules.strategy.engines.strategy_manager import StrategyManager
        from modules.strategy.engines.performance_tracker import PerformanceTrackerEngine

        # v2.0: 传入 session_factory 使 StrategyManager 能加载策略详情
        from shared.database.session.session_manager import get_session_manager
        session_factory = get_session_manager().get_session

        strategy_manager = StrategyManager(
            event_engine=event_engine,
            session_factory=session_factory,
        )

        # v3.3: 绩效追踪引擎 — 订阅日终事件，自动计算每日绩效
        performance_tracker = PerformanceTrackerEngine(
            event_engine=event_engine,
        )
        # 注入 session_factory（EngineBase 子类通过 _session_factory 属性访问）
        performance_tracker._session_factory = session_factory

        # 注册到主引擎（供其他模块通过 main_engine 获取）
        if main_engine:
            main_engine.register_engine("strategy_manager", strategy_manager)
            main_engine.register_engine("performance_tracker", performance_tracker)

        # 启动 StrategyManager（触发 _on_start → 订阅 DataSyncCompletedEvent 等）
        await strategy_manager.start()
        # 启动绩效追踪（订阅 settlement.completed 事件）
        await performance_tracker.start()

        # 4. 加载可用策略类型
        logger.info("策略模块初始化完成（Eager Manager + Lazy Engine 模式 + 绩效追踪）")

        return {
            "status": "success",
            "message": "策略模块初始化完成（Manager常驻 + Engine按需）",
            "loaded_strategies": ["cta", "alpha", "ai", "technical"],
            "manager_status": strategy_manager.get_status_info()
        }

    except Exception as e:
        logger.error(f"策略模块初始化失败: {str(e)}")
        return {
            "status": "failed",
            "message": f"策略模块初始化失败: {str(e)}"
        }
