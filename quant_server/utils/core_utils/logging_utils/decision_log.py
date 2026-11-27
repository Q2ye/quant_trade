# -*- coding: utf-8 -*-
"""实盘决策日志：上下文标记 + 过滤器。

## 为什么要独立一路日志

**实盘决策过程在 DB 里没有对应记录。** `strategy_manager._run_live_strategies` 的
「策略每日运行」与「[策略诊断]」只走 `logger.info`（`strategy_manager.py:1785-1791`），
各策略内部的 `[卖出]止损` / `[VETO]` / F9 守卫 / 走弱期等同样只打日志 —— **均不落库**。
DB 只记「决策**结果**」（`signals` / `positions` / `orders` / `account_daily_performance`），
**不记「决策过程」**。

→ 所以**要回答「某天为什么没买 / 为什么选它 / 哪道门把它拒了」，只能查日志。**
   日志因此不是可选产物，而是决策过程的唯一记录，值得独立成文件长期保留。

## 为什么需要 LiveDecisionFilter（不加会怎样）

策略层 logger 在**回测**时同样大量输出。实测 2026-09-13 单日：

    策略层日志 136,786 行 → 其中 135,501 行来自回测/对照实验
    （`[跨市场-R²夹零-终验]` / `[跨市场-问题1-B/C]` 等 draft 实例逐日刷），
    只有 1,285 行是实盘（且那还是「首次启动」的一次性开销，常态仅 22 行/天）。

没有本过滤器，决策日志会被回测淹没（1.6 KB/天 → 85 KB/天，且全是噪音）。

## 分流点（为什么这样就能区分）

`strategy_manager._run_live_strategies` **只驱动 `run_mode ∈ {live, simulation}`**
的策略（`strategy_manager.py:1685` 附近已核实），故在其调用点置位本标志；
回测走 `backtest_engine` 的另一条路径，不会置位 → 天然排除。

## 用法

    from utils.core_utils.logging_utils.decision_log import live_decision_ctx
    _tok = live_decision_ctx.set(True)
    try:
        ...
    finally:
        live_decision_ctx.reset(_tok)
"""
import contextvars
import logging
import os
from typing import Optional

from utils.core_utils.logging_utils.structured_logger import get_logger

#: 实盘/模拟盘驱动期间为 True；回测路径不设置 → 天然排除
live_decision_ctx: contextvars.ContextVar = contextvars.ContextVar(
    "live_decision", default=False
)

#: 决策日志只收「策略层」日志（其余如数据同步/引擎调度不进，避免噪音）
STRATEGY_LOGGER_PREFIX = "modules.strategy"

#: `main.py` 注册决策日志 handler 用的名字（`root_logger.add_handler("decision", ...)`）
DECISION_HANDLER_NAME = "decision"


def decision_log_path() -> Optional[str]:
    """返回实盘决策日志的绝对路径；解析失败返回 None（不抛异常）。

    解析链：root ``StructuredLogger`` 的 ``"decision"`` handler → ``baseFilename``
    → ``os.path.abspath()``。

    返回 None 的情形：日志系统未初始化 / 未注册决策 handler / handler 没有
    ``baseFilename``（例如控制台 handler）/ 路径为空或类型不符（bytes 亦拒，
    含 ``__fspath__`` 返回 bytes 的情形）/ 属性访问抛错 / ``__fspath__`` 抛错。
    **返回值只可能是 ``str`` 或 ``None``**（本函数对上游结果再做一次 ``str`` 校验）。
    **本函数自身不抛出** —— 调用方（策略启动链路）另外还有一层 try/except，
    双重保险不因运维元数据失败而中断。

    ⚠️ 副作用边界：首次调用会在日志系统未初始化时创建 root ``StructuredLogger``，
    这会把 root logger 的 level 置为 INFO（构造函数行为）。生产路径上 ``main.py``
    先初始化日志、后启动策略，故不受影响；独立脚本调用需知悉。

    ⚠️ 语义边界：决策日志是**全局一路**文件（按月轮转），不是「每次运行一个文件」。
    返回的是**启动时**解析到的当前文件名；跨月后历史片段在
    ``logs/archive/decisions/YYYY-MM.log.gz``。
    """
    try:
        base = get_logger("").get_handler_base_filename(DECISION_HANDLER_NAME)
    except Exception:
        return None
    if not isinstance(base, str) or not base:
        return None
    try:
        return os.path.abspath(base)
    except Exception:
        return None


class LiveDecisionFilter(logging.Filter):
    """只放行「实盘驱动期间」产生的**策略层**日志。

    ⚠️ 不要用 `HandlerFactory.create_module_filter` —— 它判的是 `record.module`
    （由文件路径推出的**模块名**，如 `strategy_manager`），**不是** logger 的点分路径，
    按命名空间过滤会全部落空。故此处直接判 `record.name`。
    """

    def filter(self, record: logging.LogRecord) -> bool:
        """True = 写入决策日志。"""
        if not live_decision_ctx.get():
            return False
        return str(record.name).startswith(STRATEGY_LOGGER_PREFIX)


def mark_live_decision() -> object:
    """置位实盘决策上下文，返回 token（供 `reset` 用）。"""
    return live_decision_ctx.set(True)


def unmark_live_decision(token: object) -> None:
    """复位实盘决策上下文。"""
    try:
        live_decision_ctx.reset(token)
    except (ValueError, LookupError):
        # token 已失效（重复 reset / 跨 context）—— 不致命
        pass
