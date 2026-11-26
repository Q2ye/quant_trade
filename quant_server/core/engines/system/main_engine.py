"""
主引擎
系统的协调中心，负责初始化、管理和协调所有子引擎

核心职责：
1. 系统启动和关闭的流程控制
2. 子引擎的注册和管理
3. 全局配置管理和分发
4. 系统状态监控和报告
5. 异常处理和恢复协调

主引擎是系统的"大脑"，确保所有组件协同工作。
"""

import asyncio
import logging
import re
from typing import Dict, Any, List, Optional, cast, Callable
from datetime import datetime

# 导入统一类型定义
from core.events.engine_events import EngineLifecycleEvent

from ..types.entities import (
    EngineConfigEntity,
    SystemConfig,
)
from ..types.enums import (
    HealthStatus,
    EngineType,
    PriorityLevel,
    EventType,
    SystemMode
)

# 导入引擎基类
from ..base.engine_base import EngineBase
from .event_engine import EventEngine
from .engine_registry import EngineRegistry
from ..utils.engine_factory import EngineFactory
from ..utils.engine_monitor import EngineMonitor

logger = logging.getLogger(__name__)

_DAILY_SYNC_TIME_DEFAULT = "19:20"
_DAILY_SYNC_TIME_PATTERN = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


def resolve_daily_sync_time(
    raw: Any, default: str = _DAILY_SYNC_TIME_DEFAULT
) -> str:
    """把 HH:MM 配置规整为合法值；非法/空回退 default（日终 19:20 / 夜间 00:00）。"""
    value = str(raw or "").strip()
    if _DAILY_SYNC_TIME_PATTERN.match(value):
        return value
    if value:
        logger.warning(
            "system 同步时间=%r 非法（期望 HH:MM，00:00-23:59），回退 %s",
            value, default,
        )
    return default


def should_run_night(prev_day: Any, is_trading_day: bool) -> bool:
    """夜班是否执行：周末跳过；A 股节假日但为工作日仍跑（跨市场数据）。

    00:00 周六跑周五数据；00:00 周日/周一跳过；A 股休市但为工作日
    （如国庆期间）仍需同步港股/美股/全球指数。
    """
    return bool(is_trading_day) or prev_day.weekday() < 5


def hhmm_to_cron(hhmm: Any, default: str = "00:00") -> str:
    """把 HH:MM 转成 APScheduler 的 crontab（分 时 * * *）。

    ``hhmm_to_cron("00:00") -> "0 0 * * *"``。
    """
    value = resolve_daily_sync_time(hhmm, default=default)
    hour, minute = map(int, value.split(":"))
    return f"{minute} {hour} * * *"


class MainEngine(EngineBase):
    """主引擎

    系统的总控制器，负责协调所有子引擎，管理系统状态，处理全局事件。
    采用单例模式确保全局只有一个主引擎实例。

    Attributes:
        _instance: 单例实例
        _system_config: 系统配置实体
        _engine_factory: 引擎工厂
        _engine_registry: 引擎注册表
        _engine_monitor: 引擎监控器
        _web_socket_manager: WebSocket管理器
        _startup_timestamp: 系统启动时间戳
        _system_status: 系统状态
        _module_engines: 模块引擎映射 {module_name: EngineBase}
        _event_handlers: 事件处理器映射
    """

    _instance: Optional['MainEngine'] = None
    _lock = asyncio.Lock()

    def __new__(cls, config: Optional[EngineConfigEntity] = None,
                event_engine: Optional[EventEngine] = None):
        """单例模式实现

        Args:
            config: 引擎配置实体
            event_engine: 事件引擎

        Returns:
            MainEngine: 主引擎实例
        """
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __init__(self, config: Optional[EngineConfigEntity] = None,
                 event_engine: Optional[EventEngine] = None):
        """初始化主引擎

        Args:
            config: 引擎配置实体
            event_engine: 事件引擎
        """
        # 确保只初始化一次
        if hasattr(self, '_initialized') and self._initialized:
            return

        # 默认配置
        if config is None:
            config = EngineConfigEntity(
                name="main_engine",
                engine_type=EngineType.MAIN,
                auto_start=True,
                max_retries=3,
                retry_delay=1.0,
                config={}
            )

        super().__init__(config, event_engine)

        # 设置引擎类型
        self.record.engine_type = EngineType.MAIN

        # 系统配置
        self._system_config: Optional[SystemConfig] = None

        # 系统组件
        self._engine_factory: Optional[EngineFactory] = None
        self._engine_registry: Optional[EngineRegistry] = None
        self._engine_monitor: Optional[EngineMonitor] = None
        self._web_socket_manager = None  # WebSocket管理器

        # 系统状态
        self._startup_timestamp: Optional[datetime] = None
        self._system_status: Dict[str, Any] = {
            "mode": "unknown",
            "uptime": 0,
            "engine_count": 0,
            "module_count": 0,
            "last_check": None
        }

        # 模块引擎映射
        self._module_engines: Dict[str, EngineBase] = {}

        # 日终调度管理器
        self._schedule_manager = None

        # 2026-08 C15：日终任务注册表（依赖反转：模块注册，core 仅调度）
        # 每项 (order, name, fn, required)；pre_gate=门之前（数据准备），post_gate=门之后（驱动）
        # required=True 的任务失败 → 门阻断 post_gate 驱动（2026-11-27 T3-3 / 17 号 §5-7）
        self._pre_gate_tasks: List[tuple] = []
        self._post_gate_tasks: List[tuple] = []
        # 夜间补充同步任务（00:00，独立于日终流水线）
        self._night_tasks: List[tuple] = []
        # 数据门附加校验（模块注入，2026-09-19）：(name, async fn(today) -> (ok, reason))
        self._gate_checks: List[tuple] = []

        # 事件处理器
        self._event_handlers: Dict[str, List[str]] = {}

        self._initialized = True
        logger.info("主引擎初始化完成")

    async def _on_initialize(self):
        """主引擎初始化逻辑"""
        logger.info("初始化主引擎")

    async def _on_start(self) -> None:
        """主引擎启动逻辑"""
        logger.info("启动主引擎")

        # 设置启动时间戳
        self._startup_timestamp = datetime.now()

        try:
            # 初始化系统配置
            await self._initialize_system_config()

            # 初始化核心组件
            await self._initialize_core_components()

            # 注册事件处理器
            await self._register_event_handlers()

            # 启动子引擎
            await self._start_child_engines()

            # 启动监控
            if self._system_config and self._system_config.enable_monitoring:
                await self._start_monitoring()

            # 启动WebSocket
            if self._system_config and self._system_config.enable_web_socket:
                await self._start_web_socket()

            # 发布系统启动事件
            await self._publish_system_event(
                EventType.SYSTEM_STARTED,
                {
                    "system_name": self._system_config.system_name if self._system_config else "unknown",
                    "version": self._system_config.version if self._system_config else "unknown",
                    "mode": self._system_config.mode if self._system_config else "unknown",
                    "startup_time": self._startup_timestamp.isoformat()
                }
            )

            logger.info(
                f"主引擎启动完成，系统: {self._system_config.system_name if self._system_config else 'unknown'}, "
                f"版本: {self._system_config.version if self._system_config else 'unknown'}, "
                f"模式: {self._system_config.mode if self._system_config else 'unknown'}"
            )

            # 启动日终调度器（架构设计：阶段四 盘后处理）
            await self._start_daily_scheduler()

        except Exception as e:
            logger.error(f"主引擎启动失败: {e}")
            raise

    async def register_daily_task(
        self, name: str, fn: Callable, phase: str = "pre_gate", order: int = 0,
        required: bool = False,
    ) -> None:
        """模块注册日终任务（2026-08 C15：依赖反转）。

        Args:
            name: 任务名（日志用）
            fn: 异步回调 fn(today) -> None（闭包内部自行获取 session/engine）
            phase: "pre_gate"（数据准备，门之前）| "post_gate"（驱动，门之后）
            order: 显式执行顺序（同 phase 内升序）——顺序不依赖注册先后，
                   消除模块加载顺序的隐式依赖
            required: 该任务失败是否**阻断后续策略驱动**（2026-11-27 T3-3）。
                   默认 ``False``（保持"非致命"语义不变）；只有"数据准备失败即数据不可信"
                   的任务才应设 ``True``。仅对 ``phase="pre_gate"`` 有意义。
        """
        if required and phase != "pre_gate":
            # 2026-11-27（T3-3 评审 F5）：post_gate 失败不阻断策略驱动，
            # 该参数在此处会被忽略——显式提示，避免被误当成"必需的驱动任务"
            logger.warning(
                "日终任务 %s 声明了 required=True，但 phase=%s 时该标志被忽略"
                "（只有 pre_gate 的失败会阻断策略驱动）",
                name, phase,
            )
        target = self._pre_gate_tasks if phase == "pre_gate" else self._post_gate_tasks
        target.append((order, name, fn, bool(required)))
        target.sort(key=lambda x: x[0])
        logger.info(
            "日终任务已注册: [%s] %s (order=%s, required=%s)",
            phase, name, order, bool(required),
        )

    async def register_night_task(
        self, name: str, fn: Callable, order: int = 0,
    ) -> None:
        """模块注册夜间补充同步任务（00:00，独立于日终流水线）。

        ``fn(prev_day) -> None``：prev_day 为「前一交易日」，由 MainEngine
        在触发时计算并校验；任务内部自行获取 session/engine。
        """
        # 按 name 去重：模块重复 initialize 时不重复跑同一任务
        self._night_tasks = [t for t in self._night_tasks if t[1] != name]
        self._night_tasks.append((order, name, fn))
        self._night_tasks.sort(key=lambda x: x[0])
        logger.info("夜间任务已注册: %s (order=%s)", name, order)

    def register_gate_check(self, name: str, fn: Callable) -> None:
        """模块注册「数据门附加校验」（2026-09-19 新增）。

        用途：让 `modules/*` 向 `core` 的 `_data_integrity_gate` 注入校验，
        **不产生 core→modules 的反向依赖**（与 `register_daily_task` 同为依赖反转）。

        Args:
            name: 校验名（日志用）
            fn: 异步回调 ``fn(today) -> Tuple[bool, str]``。
                返回 ``(ok, reason)``；``ok=False`` 时**阻断** post_gate 策略驱动。

        语义（2026-09-19 决策）：**仅 critical 级问题应返回 ok=False**；
        回调自身抛异常 → 按 `_data_integrity_gate` 既有惯例**保守阻断**并告警。
        """
        self._gate_checks.append((name, fn))
        logger.info("数据门附加校验已注册: %s", name)

    async def _run_daily_pipeline(self, today) -> None:
        """日终流水线（2026-08 C15）：pre_gate 任务 → 数据完整性门 → post_gate 任务。

        每任务独立 try/except：**非必需**任务失败仅告警（与重构前一致）；
        **必需**（``required=True``）任务失败会收集任务名交给门，由门**阻断**驱动
        （2026-11-27 T3-3 / 17 号 §5-7：派生值陈旧时原始表仍新鲜，门看不见）。
        """
        if not self._pre_gate_tasks and not self._post_gate_tasks:
            logger.warning("日终任务注册表为空（相关模块可能被禁用），流水线空转")
            return

        # ---- 阶段 1：数据准备（同步 → market_state → ETF 因子 → 结算）----
        failed_required: List[str] = []
        for _task in self._pre_gate_tasks:
            # 兼容 3 元组（旧注册形态/外部直接 append）
            _order, name, fn, _required = (tuple(_task) + (False,))[:4]
            try:
                await fn(today)
            except Exception as e:
                if _required:
                    failed_required.append(name)
                    logger.error("日终必需任务 %s 失败（将阻断策略驱动）: %s", name, e)
                else:
                    logger.warning("日终任务 %s 失败（非致命）: %s", name, e)

        # ---- 数据完整性门（双保险：内部 try/except + 外层兜底）----
        try:
            gate_ok = await self._data_integrity_gate(today, failed_tasks=failed_required)
        except Exception as e:
            logger.warning("数据完整性门异常: %s → 保守跳过驱动", e)
            gate_ok = False
        if not gate_ok:
            logger.warning("数据完整性校验失败 → 跳过实盘策略驱动（防止旧数据假信号）")
            return

        # ---- 阶段 2：驱动（rebalance → 策略驱动）----
        for _task in self._post_gate_tasks:
            _order, name, fn, _required = (tuple(_task) + (False,))[:4]
            try:
                await fn(today)
            except Exception as e:
                logger.warning("日终任务 %s 失败（非致命）: %s", name, e)

    async def _run_night_pipeline(self, prev_day) -> None:
        """夜间补充同步：只同步、不驱动策略；每任务独立 try/except。"""
        if not self._night_tasks:
            logger.info("夜间任务注册表为空（data 模块可能被禁用），夜班空转")
            return
        for _order, name, fn in self._night_tasks:
            try:
                await fn(prev_day)
            except Exception as e:
                logger.warning("夜间任务 %s 失败（非致命）: %s", name, e)

    async def _is_trading_day(self, day) -> bool:
        """判断指定日期是否交易日；日历不可用时退化为工作日。"""
        try:
            from shared.database.session import get_session_manager
            from sqlalchemy import text as _text

            sm = get_session_manager()
            async with sm.get_session() as s:
                r = await s.execute(_text(
                    "SELECT is_open FROM trade_calendar "
                    "WHERE exchange='SSE' AND cal_date=:d LIMIT 1"), {"d": day})
                row = r.first()
            if row is None:
                logger.warning("交易日历无 %s 记录，退化为工作日判断", day)
                return day.weekday() < 5
            return bool(row[0])
        except Exception as e:
            logger.warning("夜班交易日判断失败，退化为工作日: %s", e)
            return day.weekday() < 5

    async def _data_integrity_gate(self, today, failed_tasks: Optional[List[str]] = None) -> bool:
        """数据完整性校验门（2026-08 C15 抽取；2026-09-19 订正判据 + 附加校验）。

        仅依赖 shared 层（get_session_manager + 文本 SQL），core→shared 合法方向。
        600833 事故根因防护：当日行情未同步完整则跳过策略驱动。

        ⚠️ 2026-09-19 订正：原判据 `MAX(trade_date) == today` 在**非交易日必然失败**
        （周末/节假日 `today` 不是交易日）→ **每个周一开盘前、每个长假后都会误停**。
        改为与**最近交易日**（`trade_calendar` 中 `<= today` 的最后一个 `is_open=true`）比对。

        ⚠️ 2026-11-27（T3-3 / 17 号 §5-7）：新增 ``failed_tasks`` ——
        日终**必需** pre_gate 任务失败时，原始表可能仍然新鲜（如 `market_state_update`
        失败只会让派生值停在昨天），旧判据看不见 → 现在由流水线把失败任务名传进来，
        **非空即阻断**。
        """
        if failed_tasks:
            logger.warning(
                "数据完整性校验失败: 日终必需任务失败 %s → 跳过实盘策略驱动"
                "（派生值可能陈旧，原始表判据看不见）", failed_tasks,
            )
            return False
        try:
            from shared.database.session import get_session_manager
            from sqlalchemy import text as _text

            # ⚠️ 2026-09-21 新增（缺口 20）：**除 stock_daily 外，还须校验策略真正依赖的表**。
            #    反例（2026-09-21 实测）：stock_daily 完好（09-21 有 5553 条），而 `index_daily`
            #    因同步 100% 失败**冻结在 09-18** —— 旧判据只查 stock_daily，**完全无感** →
            #    策略照常驱动、regime 用陈旧指数判走弱期（缺口 18），且质量门仍给 100 分。
            #    本策略（跨市场轮动）的输入是 `index_daily`（regime）+ `etf_daily`（候选打分），
            #    **stock_daily 反而与它无关** —— 这就是"判据覆盖不到实际依赖"的漏洞。
            #    判据与 stock_daily 完全一致：最新日 == 最近交易日，且当日行数 ≥ 下限。
            #    失败即**跳过策略驱动**（保守方向，与既有设计一致），并把原因打进日志。
            _extra_tables = (("index_daily", 300), ("etf_daily", 1000))

            sm = get_session_manager()
            async with sm.get_session() as _ds:
                # 最近交易日（2026-09-19 新增）：非交易日时 today 不是交易日，须回退
                _t = await _ds.execute(_text(
                    "SELECT MAX(cal_date) FROM trade_calendar "
                    "WHERE exchange = 'SSE' AND is_open = true AND cal_date <= :d"),
                    {"d": today})
                _last_td = _t.scalar()
                _r = await _ds.execute(_text("SELECT MAX(trade_date) FROM stock_daily"))
                _max_d = _r.scalar()
                _c = await _ds.execute(_text(
                    "SELECT COUNT(*) FROM stock_daily WHERE trade_date=:d"), {"d": _last_td})
                _n = _c.scalar() or 0

                # 额外关键表：最新日 + 当日行数（2026-09-21 缺口 20）
                # 表名是**硬编码常量**、非用户输入；下限取实测常态的 ~55%
                # （实测 index_daily 536 行/日、etf_daily 1667 行/日）。
                _extras = {}
                for _tbl, _min_rows in _extra_tables:
                    _mx = await _ds.execute(_text(f"SELECT MAX(trade_date) FROM {_tbl}"))
                    _cc = await _ds.execute(_text(
                        f"SELECT COUNT(*) FROM {_tbl} WHERE trade_date=:d"), {"d": _last_td})
                    _extras[_tbl] = (_mx.scalar(), _cc.scalar() or 0, _min_rows)

            if _last_td is None:
                # 交易日历缺失 → 回退旧行为（与 today 比对），并告警
                logger.warning("交易日历无数据，回退为与 today(%s) 比对", today)
                _last_td = today
            if not _max_d or str(_max_d) != str(_last_td):
                logger.warning(
                    f"数据完整性校验失败: stock_daily 最新交易日={_max_d}, "
                    f"最近交易日={_last_td}（today={today}）"
                    f" → 跳过实盘策略驱动（防止旧数据假信号）")
                return False
            if _n < 4000:
                logger.warning(
                    f"数据完整性校验失败: 最近交易日 {_last_td} 仅 {_n} 条行情"
                    f"（A股全市场约5000+） → 跳过实盘策略驱动（数据不完整）")
                return False
            logger.info(
                f"数据完整性校验通过: stock_daily 最新={_max_d}（最近交易日={_last_td}）, "
                f"当日 {_n} 条")

            # ---- 额外关键表（2026-09-21 缺口 20）：陈旧即**阻断**策略驱动 ----
            for _tbl, (_mx, _cnt, _min_rows) in _extras.items():
                if not _mx or str(_mx) != str(_last_td):
                    logger.warning(
                        f"数据完整性校验失败: {_tbl} 最新交易日={_mx}, "
                        f"最近交易日={_last_td}（today={today}）"
                        f" → 跳过实盘策略驱动（防止旧数据假信号）")
                    return False
                if _cnt < _min_rows:
                    logger.warning(
                        f"数据完整性校验失败: {_tbl} 最近交易日 {_last_td} 仅 {_cnt} 条"
                        f"（下限 {_min_rows}） → 跳过实盘策略驱动（数据不完整）")
                    return False
                logger.info(
                    f"数据完整性校验通过: {_tbl} 最新={_mx}（最近交易日={_last_td}）, "
                    f"当日 {_cnt} 条")

            # ---- 附加校验（模块注入，2026-09-19）—— 仅 critical 级应返回 False ----
            for _gname, _gfn in self._gate_checks:
                try:
                    _gok, _greason = await _gfn(_last_td)
                except Exception as _ge:
                    logger.warning("附加校验 [%s] 异常: %s → 保守跳过驱动", _gname, _ge)
                    return False
                if not _gok:
                    logger.warning(
                        "附加校验未通过 [%s]: %s → 跳过实盘策略驱动", _gname, _greason)
                    return False
                logger.info("附加校验通过 [%s]: %s", _gname, _greason)
            return True
        except Exception as _de:
            logger.warning(f"数据完整性校验异常: {_de} → 保守跳过实盘策略驱动")
            return False

    async def _start_daily_scheduler(self) -> None:
        """
        启动日终调度器。

        按架构设计，调度由 MainEngine 通过 ScheduleManager 集中管理。
        交易日 system.daily_sync_time（默认 19:20）触发日终流水线；
        DataSyncService 内部发布 DataSyncCompletedEvent →
        StrategyManager 自动驱动所有 LIVE 策略。
        """
        try:
            from utils.core_utils.time_utils.schedule_manager import (
                ScheduleManager, ScheduleJob, ScheduleType,
            )

            self._schedule_manager = ScheduleManager()

            async def _daily_sync_job():
                """system.daily_sync_time（默认 19:20）日终流水线（2026-08 C15 重构）：

                pre_gate 任务（同步→state→因子→结算）→ 数据完整性门 → post_gate 任务（rebalance→策略驱动）。
                任务由各模块在 initialize 时通过 register_daily_task 注册（依赖反转）。
                """
                from datetime import datetime as _datetime
                from zoneinfo import ZoneInfo

                today = _datetime.now(ZoneInfo("Asia/Shanghai")).date()
                logger.info("日终数据同步开始: %s", today)
                await self._run_daily_pipeline(today)
                logger.info("日终流水线完成: %s", today)

            async def _night_sync_job():
                """00:00 夜间补充同步：只同步非策略数据，不驱动策略。

                用 CRON 每天触发，任务内判断「前一工作日 + A 股交易日」：
                - 周六 00:00 跑周五数据；
                - 周日/周一 00:00 跳过（前一日是周末）；
                - A 股节假日但为工作日时仍跑 —— 港美股/全球指数当天可能开市，
                  不能因为 A 股休市把跨市场数据永久跳过。
                """
                from datetime import datetime as _datetime, timedelta as _timedelta
                from zoneinfo import ZoneInfo

                today = _datetime.now(ZoneInfo("Asia/Shanghai")).date()
                prev_day = today - _timedelta(days=1)
                is_trade = await self._is_trading_day(prev_day)
                if not should_run_night(prev_day, is_trade):
                    logger.info("夜间同步跳过: %s 周末", prev_day)
                    return
                if not is_trade:
                    logger.info(
                        "夜间同步: %s A股休市但为工作日，继续跑（跨市场数据）",
                        prev_day)
                logger.info("夜间数据同步开始: prev_day=%s", prev_day)
                await self._run_night_pipeline(prev_day)
                logger.info("夜间数据同步完成: prev_day=%s", prev_day)

            # 时间由 config.yaml 的 system.daily_sync_time 控制（HH:MM，默认 19:20）
            daily_sync_time = resolve_daily_sync_time(
                self.config.config.get("system", {}).get("daily_sync_time")
            )
            job = ScheduleJob(
                job_id="daily_data_sync",
                name="日终数据同步+策略驱动",
                # 2026-08 修复：POST_MARKET 不校验交易日（周六也跑日终产生候选），改 TRADING_DAY 只在交易日执行
                schedule_type=ScheduleType.TRADING_DAY,
                schedule_config={"time": daily_sync_time},
                func=_daily_sync_job,
                description="盘后（交易日）：同步7类策略必需数据 → 计算ETF因子 → 驱动策略，全自动流水线",
                max_retries=1,
            )
            added = await self._schedule_manager.add_job(job)
            if not added:
                logger.error(
                    "日终调度任务注册失败（时间配置 %s 非法或触发器创建失败）",
                    daily_sync_time,
                )
            else:
                logger.info("日终调度器已注册: 交易日 %s 数据同步+策略驱动", daily_sync_time)

            # ---- 00:00 夜间补充同步（非策略数据；独立于日终流水线）----
            sys_cfg = self.config.config.get("system", {})
            _nse = sys_cfg.get("night_sync_enabled", True)
            night_enabled = (
                _nse if isinstance(_nse, bool)
                else str(_nse).strip().lower() in ("1", "true", "yes", "on")
            )
            night_time = "disabled"
            if night_enabled:
                night_time = resolve_daily_sync_time(
                    sys_cfg.get("night_sync_time"), default="00:00"
                )
                night_job = ScheduleJob(
                    job_id="night_data_sync",
                    name="夜间补充数据同步",
                    schedule_type=ScheduleType.CRON,
                    schedule_config={"cron": hhmm_to_cron(night_time)},
                    func=_night_sync_job,
                    description="每天 00:00（默认）同步非策略数据；任务内判断前一交易日",
                    max_retries=0,
                )
                if await self._schedule_manager.add_job(night_job):
                    logger.info("夜间调度器已注册: %s（前一交易日守卫）", night_time)
                else:
                    logger.error("夜间调度任务注册失败: %s", night_time)
            else:
                logger.info("夜间同步已禁用（system.night_sync_enabled=false）")

            await self._schedule_manager.start()
            logger.info("调度器已启动: 日终 %s / 夜间 %s", daily_sync_time, night_time)
        except Exception as e:
            logger.warning("日终调度器启动失败（非致命）: %s", e)

    async def _on_stop(self) -> None:
        """主引擎停止逻辑"""
        logger.info("停止主引擎")

        try:
            # 停止WebSocket
            if self._web_socket_manager:
                await self._stop_web_socket()

            # 停止监控
            if self._engine_monitor and getattr(self._engine_monitor, 'is_monitoring', False):
                await self._engine_monitor.stop_monitoring()

            # 停止子引擎
            await self._stop_child_engines()

            # 注销事件处理器
            await self._unregister_event_handlers()

            # 停止日终调度器
            if self._schedule_manager and self._schedule_manager.is_running:
                await self._schedule_manager.stop()
                logger.info("日终调度器已停止")

            # 清理资源
            self._module_engines.clear()
            self._event_handlers.clear()

            # 计算运行时长
            uptime = 0.0
            if self._startup_timestamp:
                uptime = (datetime.now() - self._startup_timestamp).total_seconds()

            # 发布系统停止事件
            await self._publish_system_event(
                EventType.SYSTEM_STOPPED,
                {
                    "system_name": self._system_config.system_name if self._system_config else "unknown",
                    "uptime": uptime,
                    "stop_time": datetime.now().isoformat()
                }
            )

            logger.info(f"主引擎停止完成，运行时长: {uptime:.1f}秒")

        except Exception as e:
            logger.error(f"主引擎停止失败: {e}")
            raise

    async def _initialize_system_config(self) -> None:
        """初始化系统配置"""
        # 从配置文件或环境变量加载系统配置
        system_config_data = self.config.config.get("system", {})

        # 创建系统配置实体
        self._system_config = SystemConfig(
            system_name=system_config_data.get("system_name", "量化交易系统"),
            version=system_config_data.get("version", "1.0.0"),
            mode=SystemMode(system_config_data.get("mode", "development")),
            auto_start_engines=system_config_data.get("auto_start_engines", True),
            enable_monitoring=system_config_data.get("enable_monitoring", True),
            enable_web_socket=system_config_data.get("enable_web_socket", True),
            max_concurrent_tasks=system_config_data.get("max_concurrent_tasks", 100),
            shutdown_timeout=system_config_data.get("shutdown_timeout", 30.0),
            engine_configs=system_config_data.get("engine_configs", {})
        )

        # 验证配置
        config_errors = self._system_config.validate()
        if config_errors:
            raise ValueError(f"系统配置验证失败: {config_errors}")

        logger.info(
            f"系统配置加载完成: {self._system_config.system_name} "
            f"v{self._system_config.version}"
        )

        # 加载模块配置（用于动态注册引擎）
        self._modules_config = self.config.config.get("modules", {})
        if isinstance(self._modules_config, dict):
            logger.info(f"加载模块配置: {list(self._modules_config.keys())}")
        else:
            logger.info(f"加载模块配置: {type(self._modules_config)} - {self._modules_config}")

    async def _initialize_core_components(self) -> None:
        """初始化核心组件"""
        # 初始化引擎工厂
        self._engine_factory = EngineFactory()

        # 初始化事件引擎（如果未提供）
        if not self.event_engine:
            # 注意：这里我们需要确保EngineFactory的create_engine返回的是EventEngine
            # 但为了类型安全，我们进行类型转换
            event_engine = await self._engine_factory.create_engine(
                EngineType.EVENT,
                config=self._system_config.engine_configs.get("event_engine", {}) if self._system_config else {},
                instance_name="event_engine"
            )
            # 进行类型转换
            self.event_engine = cast(EventEngine, event_engine)

        # 初始化引擎注册表
        self._engine_registry = EngineRegistry()

        # 初始化引擎监控器
        self._engine_monitor = EngineMonitor(
            engine_registry=self._engine_registry,
            event_engine=cast(EventEngine, self.event_engine)
        )

        # 初始化WebSocket管理器（如果启用）
        if self._system_config and self._system_config.enable_web_socket:
            await self._initialize_web_socket_manager()

        logger.info("核心组件初始化完成")

    async def _initialize_web_socket_manager(self) -> None:
        """初始化WebSocket管理器"""
        try:
            from api.websocket.manager import WebSocketManager, get_ws_manager
            self._web_socket_manager = get_ws_manager(event_engine=self.event_engine)

            # 注册WebSocket事件处理器
            await self._web_socket_manager.initialize()

            logger.info("WebSocket管理器初始化完成")

        except ImportError:
            logger.warning("WebSocket管理器模块未找到，WebSocket功能将被禁用")
        except Exception as e:
            logger.error(f"WebSocket管理器初始化失败: {e}")

    async def _register_event_handlers(self) -> None:
        """注册事件处理器"""
        if self.event_engine:
            # 注册系统事件处理器
            # 注意：这里我们直接调用event_engine的方法，而不是EngineBase的方法
            event_engine = cast(EventEngine, self.event_engine)

            logger.debug("主引擎事件处理器注册完成")

    async def _unregister_event_handlers(self) -> None:
        """注销事件处理器"""
        if self.event_engine:
            event_engine = cast(EventEngine, self.event_engine)
            for event_type, handler_ids in self._event_handlers.items():
                for handler_id in handler_ids:
                    event_engine.unregister(event_type, handler_id)

            self._event_handlers.clear()
            logger.debug("主引擎事件处理器注销完成")

    async def _start_child_engines(self) -> None:
        """启动子引擎"""
        if not self._system_config or not self._system_config.auto_start_engines:
            logger.info("跳过自动启动子引擎（配置为手动启动）")
            return

        # 第一步：根据 modules 配置动态注册引擎
        await self._register_module_engines()

        # 第二步：启动已注册的引擎
        await self._start_registered_engines()

    async def _register_module_engines(self) -> None:
        """根据 modules 配置动态注册引擎"""
        if not self._modules_config:
            logger.info("没有模块配置，跳过动态注册")
            return

        # 模块名称到引擎类型的映射
        module_to_engine_type = {
            "data": EngineType.DATA_SYNC,
            "strategy": EngineType.STRATEGY_MANAGER,
            "trade": EngineType.EXECUTION_ENGINE,
            "backtest": EngineType.BACKTEST_ENGINE,
            "account": EngineType.ACCOUNT_ENGINE,
            "analysis": EngineType.PERFORMANCE_ENGINE,
            "monitor": EngineType.SYSTEM_MONITOR,
            "system": EngineType.SYSTEM,
        }

        for module_name, module_config in self._modules_config.items():
            # 检查模块是否启用
            if not module_config.get("enabled", False):
                logger.info(f"模块 {module_name} 未启用，跳过注册")
                continue

            # 获取对应的引擎类型
            engine_type = module_to_engine_type.get(module_name)
            if not engine_type:
                logger.warning(f"模块 {module_name} 没有对应的引擎类型，跳过")
                continue

            # 动态注册引擎
            try:
                success = self._engine_factory.register_engine_from_module(
                    engine_type=engine_type,
                    module_name=module_name,
                    module_config=module_config
                )
                if success:
                    logger.info(f"模块 {module_name} 引擎注册成功")
            except Exception as e:
                logger.error(f"模块 {module_name} 引擎注册失败: {e}")

    async def _start_registered_engines(self) -> None:
        """启动已注册的引擎（根据配置决定是否启动）"""
        # 跳过事件引擎（已经启动）
        registered_types = self._engine_factory.list_engine_types()
        if EngineType.EVENT in registered_types:
            logger.debug("事件引擎已注册")

        # 获取所有已注册的引擎类型
        registered_types = self._engine_factory.list_engine_types()
        logger.info(f"已注册的引擎类型: {[t.value for t in registered_types]}")

        start_tasks = []
        for engine_type in registered_types:
            # 跳过事件引擎（已经启动）
            if engine_type == EngineType.EVENT:
                continue

            # 跳过主引擎（不需要自动启动）
            if engine_type == EngineType.MAIN:
                continue

            # 获取引擎配置
            engine_config = self._system_config.engine_configs.get(engine_type, {})

            # 检查是否启用（默认启用）
            if not engine_config.get("enabled", True):
                logger.info(f"引擎 {engine_type} 在配置中被禁用，跳过启动")
                continue

            start_tasks.append(self._start_child_engine(engine_type, engine_config))

        # 并行启动引擎
        if start_tasks:
            results = await asyncio.gather(*start_tasks, return_exceptions=True)

            # 统计启动结果
            success_count = sum(1 for r in results if r is True)
            error_count = sum(1 for r in results if isinstance(r, Exception))

            logger.info(f"子引擎启动完成: 成功 {success_count} 个, 失败 {error_count} 个")

    async def _start_child_engine(self,
                                 engine_type: EngineType,
                                 engine_config: Dict[str, Any]) -> bool:
        """启动子引擎

        Args:
            engine_type: 引擎类型
            engine_config: 引擎配置

        Returns:
            bool: 启动是否成功
        """
        try:
            # 创建引擎实例
            engine = await self._engine_factory.create_engine(
                engine_type,
                config=engine_config,
                lazy_init=False  # 立即启动
            )

            # 注册到引擎注册表（传递正确的category参数）
            if self._engine_registry:
                # 获取引擎描述符以获取category信息
                from core.engines.utils.engine_factory import EngineFactory
                factory_instance = EngineFactory()
                descriptor = factory_instance.get_engine_descriptor(engine_type)
                if descriptor:
                    await self._engine_registry.register_engine(engine, descriptor.category)
                else:
                    logger.warning(f"无法获取引擎描述符: {engine_type}, 使用默认分类")
                    from core.engines.types.enums import EngineCategory
                    await self._engine_registry.register_engine(engine, EngineCategory.SYSTEM)

            # 保存到模块映射
            module_name = engine_type.value.replace("_engine", "")
            self._module_engines[module_name] = engine

            logger.info(f"子引擎启动成功: {engine.config.name}")
            return True

        except Exception as e:
            logger.error(f"子引擎启动失败: {engine_type.value}, 错误: {e}")
            return False

    async def _stop_child_engines(self) -> None:
        """停止子引擎"""
        if not self._engine_factory:
            return

        # 按照依赖关系的逆序关闭引擎
        try:
            shutdown_results = await self._engine_factory.shutdown_all_engines(force=False)

            success_count = sum(shutdown_results.values())
            total_count = len(shutdown_results)

            logger.info(f"子引擎停止完成: 成功 {success_count}/{total_count}")

        except Exception as e:
            logger.error(f"停止子引擎失败: {e}")

    async def _start_monitoring(self) -> None:
        """启动监控"""
        if not self._engine_monitor:
            logger.warning("引擎监控器未初始化，无法启动监控")
            return

        try:
            await self._engine_monitor.start_monitoring()
            logger.info("引擎监控已启动")
        except Exception as e:
            logger.error(f"启动引擎监控失败: {e}")

    async def _stop_monitoring(self) -> None:
        """停止监控"""
        if self._engine_monitor and getattr(self._engine_monitor, 'is_monitoring', False):
            await self._engine_monitor.stop_monitoring()
            logger.info("引擎监控已停止")

    async def _start_web_socket(self) -> None:
        """启动WebSocket"""
        if not self._web_socket_manager:
            return

        try:
            # 启动WebSocket服务
            await self._web_socket_manager.start()
            logger.info("WebSocket服务已启动")
        except Exception as e:
            logger.error(f"启动WebSocket服务失败: {e}")

    async def _stop_web_socket(self) -> None:
        """停止WebSocket"""
        if self._web_socket_manager:
            await self._web_socket_manager.stop()
            logger.info("WebSocket服务已停止")

    async def _publish_system_event(self, event_type: EventType, data: Dict[str, Any]) -> None:
        """发布系统事件

        Args:
            event_type: 事件类型
            data: 事件数据
        """
        if self.event_engine:
            try:
                event = EngineLifecycleEvent(
                    engine_name="main_engine",
                    lifecycle_stage=event_type.value,
                    engine_status=self.get_status().value if hasattr(self, 'get_status') else "running",
                    details=data,
                    priority=PriorityLevel.HIGH.value,
                    source="main_engine",
                )

                event_engine = cast(EventEngine, self.event_engine)
                await event_engine.put(event)

                # 通过WebSocket广播（如果启用）
                if self._web_socket_manager:
                    await self._web_socket_manager.broadcast_event(event)

            except Exception as e:
                logger.error(f"发布系统事件失败: {e}")


    async def _update_system_status(self) -> None:
        """更新系统状态"""
        if not self._engine_registry:
            return

        try:
            # 获取所有引擎
            engines = self._engine_registry.get_all_engines()

            # 统计引擎状态
            status_counts = {}
            health_counts = {}

            for engine in engines:
                status = engine.record.status.value
                health = engine.record.health.value

                status_counts[status] = status_counts.get(status, 0) + 1
                health_counts[health] = health_counts.get(health, 0) + 1

            # 计算系统健康度
            total_engines = len(engines)
            healthy_engines = health_counts.get(HealthStatus.HEALTHY.value, 0)
            system_health = (
                HealthStatus.HEALTHY.value if healthy_engines == total_engines
                else HealthStatus.DEGRADED.value
            )

            # 计算运行时长
            uptime = 0.0
            if self._startup_timestamp:
                uptime = (datetime.now() - self._startup_timestamp).total_seconds()

            # 更新系统状态
            self._system_status.update({
                "mode": self._system_config.mode if self._system_config else "unknown",
                "uptime": uptime,
                "engine_count": total_engines,
                "module_count": len(self._module_engines),
                "status_counts": status_counts,
                "health_counts": health_counts,
                "system_health": system_health,
                "last_check": datetime.now().isoformat()
            })

        except Exception as e:
            logger.error(f"更新系统状态失败: {e}")

    async def get_engine(self, engine_name: str) -> Optional[EngineBase]:
        """获取引擎实例

        Args:
            engine_name: 引擎名称

        Returns:
            Optional[EngineBase]: 引擎实例
        """
        # 先检查模块引擎
        if engine_name in self._module_engines:
            return self._module_engines[engine_name]

        # 检查引擎工厂
        if self._engine_factory:
            return await self._engine_factory.get_engine(engine_name)

        # 检查引擎注册表
        if self._engine_registry:
            return self._engine_registry.get_engine(engine_name)

        return None

    def register_engine(self, name: str, engine: EngineBase) -> None:
        """注册模块引擎到主引擎（模块 initialize 阶段调用的便利方法）

        Args:
            name: 引擎名称（如 signal_engine, strategy_manager）
            engine: 引擎实例
        """
        self._module_engines[name] = engine

    async def get_module_engine(self, module_name: str) -> Optional[EngineBase]:
        """获取模块引擎

        Args:
            module_name: 模块名称

        Returns:
            Optional[EngineBase]: 引擎实例
        """
        return self._module_engines.get(module_name)

    def get_async_session(self):
        """
        获取异步数据库会话工厂。

        供各模块（account/data/strategy）的定时任务（APScheduler/Celery）使用。
        这些任务在 FastAPI 请求上下文之外运行，无法使用 Depends(get_db)。
        返回的是 session_manager.get_session 可调用对象（async context manager factory）。

        Returns:
            Callable: 异步会话工厂，用法: async with factory() as session: ...
        """
        from shared.database.session import get_session_manager
        return get_session_manager().get_session

    def get_all_engines(self) -> List[EngineBase]:
        """获取所有引擎实例

        Returns:
            List[EngineBase]: 引擎列表
        """
        engines = []

        # 添加模块引擎
        engines.extend(self._module_engines.values())

        # 添加工厂中的引擎
        if self._engine_factory:
            engine_names = self._engine_factory.list_engine_instances()
            for name in engine_names:
                engine = self._engine_factory.get_engine(name)
                if engine and engine not in engines:
                    engines.append(engine)

        return engines

    async def get_system_status(self) -> Dict[str, Any]:
        """获取系统状态

        Returns:
            Dict[str, Any]: 系统状态信息
        """
        # 更新系统状态
        await self._update_system_status()

        # 获取引擎状态
        engine_status = {}
        if self._engine_factory:
            engine_status = await self._engine_factory.get_all_engine_status()

        # 获取监控状态
        monitor_status = {}
        if self._engine_monitor:
            monitor_status = self._engine_monitor.get_monitor_status()

        # 获取WebSocket状态
        web_socket_active = False
        if self._web_socket_manager and hasattr(self._web_socket_manager, 'is_active'):
            web_socket_active = self._web_socket_manager.is_active()

        return {
            "events": {
                "name": self._system_config.system_name if self._system_config else "unknown",
                "version": self._system_config.version if self._system_config else "unknown",
                "mode": self._system_config.mode if self._system_config else "unknown",
                "startup_time": self._startup_timestamp.isoformat() if self._startup_timestamp else None,
                "status": self._system_status
            },
            "engines": {
                "total": len(self.get_all_engines()),
                "status": engine_status
            },
            "monitoring": monitor_status,
            "web_socket": {
                "enabled": self._system_config.enable_web_socket if self._system_config else False,
                "active": web_socket_active
            },
            "timestamp": datetime.now().isoformat()
        }

    async def broadcast_message(self, message_type: str, data: Dict[str, Any]) -> None:
        """广播消息

        Args:
            message_type: 消息类型
            data: 消息数据
        """
        # 通过事件引擎广播
        try:
            event_type = EventType(f"broadcast_{message_type}")
            await self._publish_system_event(event_type, data)
        except ValueError:
            # 如果EventType枚举中没有该值，使用字符串
            await self._publish_system_event(EventType.SYSTEM_STARTED, {
                "message_type": message_type,
                "data": data
            })


    def get_status_info(self) -> Dict[str, Any]:
        """获取状态信息（扩展基类方法）

        Returns:
            Dict[str, Any]: 状态信息
        """
        base_info = super().get_status_info()

        # 添加主引擎特定信息
        base_info.update({
            "system_name": self._system_config.system_name if self._system_config else "unknown",
            "system_version": self._system_config.version if self._system_config else "unknown",
            "system_mode": self._system_config.mode if self._system_config else "unknown",
            "module_count": len(self._module_engines),
            "startup_time": self._startup_timestamp.isoformat() if self._startup_timestamp else None,
            "web_socket_enabled": self._system_config.enable_web_socket if self._system_config else False,
            "monitoring_enabled": self._system_config.enable_monitoring if self._system_config else False
        })

        return base_info
