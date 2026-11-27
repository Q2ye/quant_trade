"""
结构化日志记录器 - 提供结构化、可搜索、可分析的日志功能

职责：
1. 结构化日志格式（JSON格式，便于解析和分析）
2. 上下文感知日志（自动添加请求ID、用户ID、模块名等上下文信息）
3. 日志级别管理（DEBUG, INFO, WARNING, ERROR, CRITICAL）
4. 异步日志记录（避免阻塞主线程）
5. 日志缓冲和批量写入（提高性能）
6. 日志过滤和采样（控制日志量）

设计原则：
1. 结构化：所有日志输出为结构化格式（JSON）
2. 可配置：日志级别、格式、输出目标可动态配置
3. 高性能：异步写入，避免阻塞业务逻辑
4. 可扩展：支持自定义处理器和过滤器
5. 上下文感知：自动跟踪和记录上下文信息
"""

import hashlib
import inspect
import json
import logging
import os
import queue
import re
import sys
import threading
import time
import traceback
import warnings
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
# 默认导入Python标准日志模块
from logging.handlers import RotatingFileHandler, TimedRotatingFileHandler
from typing import Dict, List, Any, Optional, Union, Callable, Tuple

# 尝试导入第三方结构化日志库
try:
    import structlog

    STRUCTLOG_AVAILABLE = True
except ImportError:
    structlog = None
    STRUCTLOG_AVAILABLE = False


class LogLevel(Enum):
    """日志级别枚举"""
    DEBUG = "DEBUG"
    INFO = "INFO"
    WARNING = "WARNING"
    ERROR = "ERROR"
    CRITICAL = "CRITICAL"

    @classmethod
    def from_string(cls, level_str: str) -> 'LogLevel':
        """从字符串转换为日志级别"""
        level_str = level_str.upper()
        for level in cls:
            if level.value == level_str:
                return level
        return cls.INFO

    def to_int(self) -> int:
        """转换为Python logging级别整数"""
        level_map = {
            "DEBUG": logging.DEBUG,
            "INFO": logging.INFO,
            "WARNING": logging.WARNING,
            "ERROR": logging.ERROR,
            "CRITICAL": logging.CRITICAL
        }
        return level_map.get(self.value, logging.INFO)


class LogFormat(Enum):
    """日志格式枚举"""
    JSON = "json"  # JSON格式（结构化日志）
    TEXT = "text"  # 文本格式（人类可读）
    GELF = "gelf"  # Graylog扩展日志格式
    CSV = "csv"  # CSV格式


@dataclass
class LogRecord:
    """日志记录数据结构"""
    timestamp: str  # ISO格式时间戳
    level: str  # 日志级别
    message: str  # 日志消息
    logger_name: str  # 记录器名称
    module: str  # 模块名
    function: str  # 函数名
    line_number: int  # 行号
    process_id: int  # 进程ID
    thread_id: int  # 线程ID
    thread_name: str  # 线程名
    request_id: Optional[str] = None  # 请求ID
    user_id: Optional[str] = None  # 用户ID
    session_id: Optional[str] = None  # 会话ID
    correlation_id: Optional[str] = None  # 关联ID
    duration_ms: Optional[float] = None  # 操作持续时间（毫秒）
    extra: Dict[str, Any] = field(default_factory=dict)  # 额外字段
    exception: Optional[Dict[str, Any]] = None  # 异常信息

    def to_dict(self) -> Dict[str, Any]:
        """转换为字典格式"""
        result: Dict[str, Any] = {
            "timestamp": self.timestamp,
            "level": self.level,
            "message": self.message,
            "logger_name": self.logger_name,
            "module": self.module,
            "function": self.function,
            "line_number": self.line_number,
            "process_id": self.process_id,
            "thread_id": self.thread_id,
            "thread_name": self.thread_name
        }

        # 添加可选字段
        if self.request_id:
            result["request_id"] = self.request_id
        if self.user_id:
            result["user_id"] = self.user_id
        if self.session_id:
            result["session_id"] = self.session_id
        if self.correlation_id:
            result["correlation_id"] = self.correlation_id
        if self.duration_ms is not None:
            result["duration_ms"] = self.duration_ms

        # 添加额外字段
        if self.extra:
            result.update(self.extra)

        # 添加异常信息
        if self.exception:
            result["exception"] = self.exception

        return result

    def to_json(self, indent: Optional[int] = None) -> str:
        """转换为JSON字符串"""
        return json.dumps(self.to_dict(), indent=indent, ensure_ascii=False, default=str)

    def to_text(self, colorize: bool = False) -> str:
        """转换为文本格式"""
        timestamp = datetime.fromisoformat(self.timestamp.replace('Z', '+00:00')).strftime('%Y-%m-%d %H:%M:%S,%f')[:-3]

        if colorize:
            # 根据级别添加颜色
            color_codes = {
                "DEBUG": "\033[36m",  # 青色
                "INFO": "\033[32m",  # 绿色
                "WARNING": "\033[33m",  # 黄色
                "ERROR": "\033[31m",  # 红色
                "CRITICAL": "\033[35m"  # 紫色
            }
            reset = "\033[0m"
            level_color = color_codes.get(self.level, "")
            level_text = f"{level_color}{self.level:8}{reset}"
        else:
            level_text = f"{self.level:8}"

        base_msg = f"{timestamp} | {level_text} | {self.logger_name} | {self.module}:{self.function}:{self.line_number} | {self.message}"

        # 添加上下文信息
        context_parts = []
        if self.request_id:
            context_parts.append(f"req:{self.request_id[:8]}")
        if self.user_id:
            context_parts.append(f"usr:{self.user_id[:8]}")
        if self.duration_ms is not None:
            context_parts.append(f"dur:{self.duration_ms:.2f}ms")

        if context_parts:
            base_msg += f" [{' '.join(context_parts)}]"

        # 添加额外字段
        if self.extra:
            extra_str = " ".join([f"{k}={v}" for k, v in self.extra.items()])
            base_msg += f" {{{extra_str}}}"

        # 添加异常信息
        if self.exception:
            exc_msg = f"\nException: {self.exception.get('type')}: {self.exception.get('message')}"
            if self.exception.get('traceback'):
                exc_msg += f"\n{self.exception['traceback']}"
            base_msg += exc_msg

        return base_msg


class LogContext:
    """日志上下文管理器"""

    def __init__(self):
        self._context = {}
        self._stack = []

    def set(self, key: str, value: Any):
        """设置上下文值"""
        self._context[key] = value

    def get(self, key: str, default: Any = None) -> Any:
        """获取上下文值"""
        return self._context.get(key, default)

    def update(self, **kwargs):
        """批量更新上下文"""
        self._context.update(kwargs)

    def remove(self, key: str):
        """移除上下文值"""
        if key in self._context:
            del self._context[key]

    def clear(self):
        """清除所有上下文"""
        self._context.clear()

    def get_all(self) -> Dict[str, Any]:
        """获取所有上下文"""
        return self._context.copy()

    def push_context(self, **kwargs):
        """推入新的上下文层"""
        self._stack.append(self._context.copy())
        self.update(**kwargs)

    def pop_context(self):
        """弹出上下文层"""
        if self._stack:
            self._context = self._stack.pop()
        else:
            self.clear()

    def as_context_manager(self, **kwargs):
        """作为上下文管理器使用"""
        return LogContextManager(self, **kwargs)


class LogContextManager:
    """日志上下文管理器（with语句支持）"""

    def __init__(self, context: LogContext, **kwargs):
        self.context = context
        self.kwargs = kwargs

    def __enter__(self):
        self.context.push_context(**self.kwargs)
        return self.context

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.context.pop_context()


class StructuredLogger:
    """
    结构化日志记录器

    基于Python标准logging模块，提供结构化日志功能
    """

    def __init__(self, name: str, level: LogLevel = LogLevel.INFO,
                 format: LogFormat = LogFormat.JSON,
                 context: Optional[LogContext] = None):
        """
        初始化结构化日志记录器

        Args:
            name: 记录器名称
            level: 日志级别
            format: 日志格式
            context: 日志上下文
        """
        self.name = name
        self.level = level
        self.format = format
        self.context = context or LogContext()

        # 创建Python标准记录器
        # ⚠️ 2026-09-19 行为订正（两处）：
        #   ① **不再自建无 formatter 的 `StreamHandler(sys.stdout)`** ——
        #      它会绕过统一格式，让本 logger 的输出与其余模块**形状不同**。
        #   ② `propagate` 由 `False` 改为 **`True`** ——
        #      原来 `propagate=False` + 只有自建的 stdout handler，导致本 logger 的
        #      记录**永远到不了 root 的 file handler**。实测：`main.py` 的日志
        #      （含 `已启动模块`、`量化交易系统启动成功` 等关键启动信息）
        #      在 `logs/quant_server.log` 里 **一条都没有**（`grep '| __main__ |'` = 0）。
        #    现在交由 root 统一输出，形状由 `UnifiedLogFormatter` 决定。
        self._logger = logging.getLogger(name)
        self._logger.setLevel(level.to_int())
        self._logger.propagate = True

        # 存储处理器映射
        self._handlers: Dict[str, logging.Handler] = {}
        self._filters: List[Callable] = []

        # 性能统计
        self._stats = {
            "total_logs": 0,
            "by_level": defaultdict(int),
            "dropped_logs": 0,
            "last_reset": time.time()
        }

        # 异步日志队列
        self._async_queue = queue.Queue(maxsize=10000)
        self._async_worker = None
        self._async_running = False

        # 缓存调用者信息以减少开销
        self._caller_cache = {}

    def add_handler(self, name: str, handler: logging.Handler):
        """添加日志处理器"""
        handler.setLevel(self.level.to_int())
        self._handlers[name] = handler
        self._logger.addHandler(handler)

    def remove_handler(self, name: str):
        """移除日志处理器"""
        if name in self._handlers:
            handler = self._handlers.pop(name)
            self._logger.removeHandler(handler)

    def get_handler_base_filename(self, name: str) -> Optional[str]:
        """按名称返回已注册**文件型**处理器的文件路径；其余情形返回 None。

        只读快照，**不返回 handler 对象本身** —— 返回可变 handler 等于把
        `setLevel` / `addFilter` 的开关交给调用方（会改全局日志行为），
        故这里只把「文件在哪」这一条信息摘出来。

        用途（T7-4）：`main.py` 以 `add_handler("decision", ...)` 注册实盘决策日志，
        上层要把「本次运行去哪查日志」写进 `strategy_runs.log_path`，需要这个路径。

        返回 None 的情形：未注册该名 / 非文件型（控制台 handler 无 `baseFilename`）/
        路径为空 / 类型不是 str 或 os.PathLike（bytes 也拒）/ 属性访问抛错 /
        `__fspath__` 抛错 / **`__fspath__` 返回 bytes**（`os.fspath` 会合法地放行
        bytes，故对结果再做一次 `str` 校验，保证返回值只可能是 `str`）。
        """
        handler = self._handlers.get(name)
        if handler is None:
            return None
        try:
            base = getattr(handler, "baseFilename", None)
        except Exception:
            return None
        if not isinstance(base, (str, os.PathLike)):
            return None
        try:
            path = os.fspath(base)
        except Exception:
            return None
        if not isinstance(path, str) or not path:
            return None
        return path

    def add_filter(self, filter_func: Callable[[LogRecord], bool]):
        """添加日志过滤器"""
        self._filters.append(filter_func)

    def _get_caller_info(self, depth: int = 3) -> Tuple[str, str, int]:
        """
        获取调用者信息

        Args:
            depth: 调用栈深度

        Returns:
            Tuple[模块名, 函数名, 行号]
        """
        # 生成缓存键
        frame = inspect.currentframe()
        for _ in range(depth):
            if frame:
                frame = frame.f_back

        if not frame:
            return "unknown", "unknown", 0

        # 使用帧信息作为缓存键
        cache_key = (frame.f_code.co_filename, frame.f_lineno)

        if cache_key in self._caller_cache:
            return self._caller_cache[cache_key]

        # 获取调用者信息
        module = inspect.getmodule(frame)
        module_name = module.__name__ if module else "unknown"
        function_name = frame.f_code.co_name
        line_number = frame.f_lineno

        # 缓存结果
        self._caller_cache[cache_key] = (module_name, function_name, line_number)

        return module_name, function_name, line_number

    def _create_log_record(self, level: LogLevel, message: str,
                           extra: Dict[str, Any] = None,
                           exception: Optional[Exception] = None) -> LogRecord:
        """
        创建日志记录

        Args:
            level: 日志级别
            message: 日志消息
            extra: 额外字段
            exception: 异常对象

        Returns:
            LogRecord: 日志记录对象
        """
        # 获取调用者信息
        module, function, line_number = self._get_caller_info(depth=4)

        # 获取当前线程信息
        current_thread = threading.current_thread()

        # 构建日志记录
        log_record = LogRecord(
            timestamp=datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z'),
            level=level.value,
            message=str(message),
            logger_name=self.name,
            module=module,
            function=function,
            line_number=line_number,
            process_id=os.getpid(),
            thread_id=current_thread.ident or 0,
            thread_name=current_thread.name,
            extra=extra or {},
        )

        # 添加上下文信息
        context_data = self.context.get_all()
        if "request_id" in context_data:
            log_record.request_id = context_data["request_id"]
        if "user_id" in context_data:
            log_record.user_id = context_data["user_id"]
        if "session_id" in context_data:
            log_record.session_id = context_data["session_id"]
        if "correlation_id" in context_data:
            log_record.correlation_id = context_data["correlation_id"]

        # 添加异常信息
        if exception:
            log_record.exception = {
                "type": type(exception).__name__,
                "message": str(exception),
                "traceback": traceback.format_exc()
            }

        # 合并额外字段（避免覆盖关键字段）
        if extra:
            for key, value in extra.items():
                if not hasattr(log_record, key) and key not in ["timestamp", "level", "message"]:
                    log_record.extra[key] = value

        return log_record

    def _should_log(self, log_record: LogRecord) -> bool:
        """
        检查是否应该记录日志（应用过滤器）

        Args:
            log_record: 日志记录

        Returns:
            bool: 是否记录
        """
        # 检查日志级别
        current_level_int = self.level.to_int()
        log_level_int = LogLevel.from_string(log_record.level).to_int()

        if log_level_int < current_level_int:
            return False

        # 应用自定义过滤器
        for filter_func in self._filters:
            try:
                if not filter_func(log_record):
                    return False
            except Exception:
                # 过滤器异常不应影响日志记录
                pass

        return True

    def _message_with_context(self, log_record: LogRecord) -> str:
        """TEXT 模式下发给处理器的消息：**原文 + 上下文/额外字段后缀**。

        形状里的「时间 | 进程 | 线程 | 级别 | logger」由 `UnifiedLogFormatter`
        统一添加；本方法只补它拿不到的部分（上下文与额外字段）。
        —— 这样 TEXT 模式下 `main.py` 与其余 156 个模块的输出形状一致。
        """
        msg = log_record.message

        parts = []
        if log_record.request_id:
            parts.append(f"req:{log_record.request_id[:8]}")
        if log_record.user_id:
            parts.append(f"usr:{log_record.user_id[:8]}")
        if log_record.duration_ms is not None:
            parts.append(f"dur:{log_record.duration_ms:.2f}ms")
        if parts:
            msg += f" [{' '.join(parts)}]"

        if log_record.extra:
            msg += " {" + " ".join(f"{k}={v}" for k, v in log_record.extra.items()) + "}"

        # 异常不在此拼装 —— 由 `exc_info` 交给 logging 统一处理（含 traceback）
        return msg

    def _format_log_record(self, log_record: LogRecord) -> str:
        """格式化日志记录。

        ⚠️ 2026-09-19：**仅非 TEXT 模式（JSON / GELF / CSV）使用**。
        TEXT 模式已改为把裸消息交给处理器（`UnifiedLogFormatter`），见 `_log`。
        """
        if self.format == LogFormat.JSON:
            return log_record.to_json()
        elif self.format == LogFormat.TEXT:
            # 检查是否输出到终端以决定是否着色
            colorize = sys.stdout.isatty() if hasattr(sys.stdout, 'isatty') else False
            return log_record.to_text(colorize=colorize)
        elif self.format == LogFormat.GELF:
            # Graylog扩展日志格式
            gelf_dict = {
                "version": "1.1",
                "host": os.uname().nodename if hasattr(os, 'uname') else "unknown",
                "short_message": log_record.message,
                "full_message": log_record.message,
                "timestamp": time.time(),
                "level": log_record.level,
                "_logger": log_record.logger_name,
                "_module": log_record.module,
                "_function": log_record.function,
                "_line": log_record.line_number,
            }

            # 添加上下文和额外字段作为GELF附加字段
            if log_record.request_id:
                gelf_dict["_request_id"] = log_record.request_id
            if log_record.user_id:
                gelf_dict["_user_id"] = log_record.user_id

            for key, value in log_record.extra.items():
                gelf_dict[f"_{key}"] = value

            return json.dumps(gelf_dict)
        elif self.format == LogFormat.CSV:
            # CSV格式（简化版）
            fields = [
                log_record.timestamp,
                log_record.level,
                log_record.logger_name,
                log_record.module,
                log_record.function,
                str(log_record.line_number),
                log_record.message.replace('"', '""')  # 转义引号
            ]
            return ','.join([f'"{f}"' for f in fields])
        else:
            # 默认使用文本格式
            return log_record.to_text()

    def _log(self, level: LogLevel, message: str,
             extra: Dict[str, Any] = None,
             exception: Optional[Exception] = None):
        """
        内部日志方法

        Args:
            level: 日志级别
            message: 日志消息
            extra: 额外字段
            exception: 异常对象
        """
        # 创建日志记录
        log_record = self._create_log_record(level, message, extra, exception)

        # 检查是否应该记录
        if not self._should_log(log_record):
            self._stats["dropped_logs"] += 1
            return

        # 使用Python logging记录
        log_method = getattr(self._logger, level.value.lower())

        # ⚠️ 2026-09-19：**TEXT 模式改为发「裸消息 + 上下文后缀」**，把时间/级别/logger
        #    这些前缀交给处理器（`UnifiedLogFormatter`）统一加 ——
        #    这样本 logger 与其余 156 个标准 logging 模块的输出**形状完全一致**。
        #    （原先一律预格式化，处理器再透传，导致 `main.py` 的日志形状与全仓不同。）
        #    非 TEXT（JSON / GELF / CSV）仍走 `_format_log_record` 预格式化，
        #    并打 `_PREFORMATTED_ATTR` 标记让处理器**原样透传**。
        if self.format == LogFormat.TEXT:
            _msg = self._message_with_context(log_record)
            _extra = None
        else:
            _msg = self._format_log_record(log_record)
            _extra = {_PREFORMATTED_ATTR: True}

        # 如果是异常日志，使用exc_info参数
        if exception:
            log_method(_msg, exc_info=exception, extra=_extra)
        else:
            log_method(_msg, exc_info=None, extra=_extra)

        # 更新统计信息
        self._stats["total_logs"] += 1
        self._stats["by_level"][level.value] += 1

    def debug(self, message: str, **kwargs):
        """记录DEBUG级别日志"""
        self._log(LogLevel.DEBUG, message, kwargs.get('extra'))

    def info(self, message: str, **kwargs):
        """记录INFO级别日志"""
        self._log(LogLevel.INFO, message, kwargs.get('extra'))

    def warning(self, message: str, **kwargs):
        """记录WARNING级别日志"""
        self._log(LogLevel.WARNING, message, kwargs.get('extra'))

    def error(self, message: str, **kwargs):
        """记录ERROR级别日志"""
        exception = kwargs.get('exception')
        self._log(LogLevel.ERROR, message, kwargs.get('extra'), exception)

    def critical(self, message: str, **kwargs):
        """记录CRITICAL级别日志"""
        exception = kwargs.get('exception')
        self._log(LogLevel.CRITICAL, message, kwargs.get('extra'), exception)

    def exception(self, message: str, exception: Exception, **kwargs):
        """记录异常日志（自动包含异常信息）"""
        self._log(LogLevel.ERROR, message, kwargs.get('extra'), exception)

    def log_with_level(self, level: Union[str, LogLevel], message: str, **kwargs):
        """使用指定级别记录日志"""
        if isinstance(level, str):
            level = LogLevel.from_string(level)
        self._log(level, message, kwargs.get('extra'), kwargs.get('exception'))

    # 性能计时方法
    def time_it(self, operation: str):
        """计时上下文管理器"""
        return TimerContext(self, operation)

    def start_timer(self, operation: str) -> 'Timer':
        """开始计时器"""
        return Timer(self, operation)

    # 异步日志方法
    def start_async_logging(self):
        """启动异步日志记录"""
        if self._async_running:
            return

        self._async_running = True
        self._async_worker = threading.Thread(
            target=self._async_log_worker,
            daemon=True,
            name=f"AsyncLogger-{self.name}"
        )
        self._async_worker.start()

    def stop_async_logging(self):
        """停止异步日志记录"""
        self._async_running = False
        if self._async_worker:
            self._async_worker.join(timeout=5)
            self._async_worker = None

    def _async_log_worker(self):
        """异步日志工作线程"""
        while self._async_running or not self._async_queue.empty():
            try:
                # 从队列获取日志任务
                task = self._async_queue.get(timeout=1)
                if task is None:  # 停止信号
                    break

                level, message, extra, exception = task
                self._log(level, message, extra, exception)
                self._async_queue.task_done()
            except queue.Empty:
                continue
            except Exception as e:
                # 异步日志错误不应影响主程序
                warnings.warn(f"Async logger error: {e}")

    def async_debug(self, message: str, **kwargs):
        """异步记录DEBUG级别日志"""
        self._async_queue.put((LogLevel.DEBUG, message, kwargs.get('extra'), None))

    def async_info(self, message: str, **kwargs):
        """异步记录INFO级别日志"""
        self._async_queue.put((LogLevel.INFO, message, kwargs.get('extra'), None))

    def async_error(self, message: str, **kwargs):
        """异步记录ERROR级别日志"""
        exception = kwargs.get('exception')
        self._async_queue.put((LogLevel.ERROR, message, kwargs.get('extra'), exception))

    # 上下文管理
    def bind(self, **kwargs):
        """绑定上下文值"""
        self.context.update(**kwargs)
        return self

    def push_context(self, **kwargs):
        """推入新的上下文层"""
        self.context.push_context(**kwargs)

    def pop_context(self):
        """弹出上下文层"""
        self.context.pop_context()

    # 统计信息
    def get_stats(self, reset: bool = False) -> Dict[str, Any]:
        """获取统计信息"""
        stats: Dict[str, Any] = self._stats.copy()
        stats["by_level"] = dict(stats["by_level"])

        if reset:
            self._stats = {
                "total_logs": 0,
                "by_level": defaultdict(int),
                "dropped_logs": 0,
                "last_reset": time.time()
            }

        return stats


class Timer:
    """计时器类"""

    def __init__(self, logger: StructuredLogger, operation: str):
        """
        初始化计时器

        Args:
            logger: 日志记录器
            operation: 操作名称
        """
        self.logger = logger
        self.operation = operation
        self.start_time = time.time()
        self.stopped = False

    def stop(self, level: LogLevel = LogLevel.INFO, **kwargs):
        """停止计时并记录日志"""
        if self.stopped:
            return

        duration_ms = (time.time() - self.start_time) * 1000

        # 添加持续时间到额外字段
        extra = kwargs.get('extra', {})
        extra['duration_ms'] = duration_ms
        extra['operation'] = self.operation

        # 记录日志
        self.logger.log_with_level(
            level,
            f"Operation '{self.operation}' completed in {duration_ms:.2f}ms",
            extra=extra,
            **{k: v for k, v in kwargs.items() if k != 'extra'}
        )

        self.stopped = True
        return duration_ms

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        # 根据是否有异常决定日志级别
        level = LogLevel.ERROR if exc_type else LogLevel.INFO
        self.stop(level=level, exception=exc_val)


class TimerContext:
    """计时上下文管理器"""

    def __init__(self, logger: StructuredLogger, operation: str):
        self.logger = logger
        self.operation = operation

    def __enter__(self):
        self.timer = Timer(self.logger, self.operation)
        return self.timer

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.timer.__exit__(exc_type, exc_val, exc_tb)


# 全局日志管理器
class LogManager:
    """日志管理器（单例模式）"""

    _instance = None
    _lock = threading.Lock()

    def __new__(cls):
        with cls._lock:
            if cls._instance is None:
                cls._instance = super().__new__(cls)
                cls._instance._initialized = False
            return cls._instance

    def __init__(self):
        if self._initialized:
            return

        self._loggers: Dict[str, StructuredLogger] = {}
        self._default_config = {
            "level": LogLevel.INFO,
            "format": LogFormat.JSON,
            "handlers": [],
            "filters": []
        }
        self._global_context = LogContext()
        self._async_enabled = False

        self._initialized = True

    def get_logger(self, name: str, **kwargs) -> StructuredLogger:
        """
        获取或创建日志记录器

        Args:
            name: 记录器名称
            **kwargs: 配置参数

        Returns:
            StructuredLogger: 日志记录器
        """
        if name not in self._loggers:
            # 合并配置
            config = self._default_config.copy()
            config.update(kwargs)

            # 创建日志记录器
            logger = StructuredLogger(
                name=name,
                level=config.get("level", LogLevel.INFO),
                format=config.get("format", LogFormat.JSON),
                context=self._global_context
            )

            # 添加处理器
            for handler in config.get("handlers", []):
                logger.add_handler(handler.name, handler)

            # 添加过滤器
            for filter_func in config.get("filters", []):
                logger.add_filter(filter_func)

            # 如果启用了异步日志，启动异步记录
            if self._async_enabled:
                logger.start_async_logging()

            self._loggers[name] = logger

        return self._loggers[name]

    def configure(self, config: Dict[str, Any]):
        """
        配置日志管理器

        Args:
            config: 配置字典
        """
        if "default_level" in config:
            self._default_config["level"] = LogLevel.from_string(config["default_level"])

        if "default_format" in config:
            self._default_config["format"] = LogFormat(config["default_format"])

        # 配置现有记录器
        for logger in self._loggers.values():
            if "default_level" in config:
                logger.level = LogLevel.from_string(config["default_level"])

            if "default_format" in config:
                logger.format = LogFormat(config["default_format"])

    def enable_async_logging(self):
        """启用异步日志记录"""
        self._async_enabled = True
        for logger in self._loggers.values():
            logger.start_async_logging()

    def disable_async_logging(self):
        """禁用异步日志记录"""
        self._async_enabled = False
        for logger in self._loggers.values():
            logger.stop_async_logging()

    def get_global_context(self) -> LogContext:
        """获取全局上下文"""
        return self._global_context

    def set_global_context(self, **kwargs):
        """设置全局上下文"""
        self._global_context.update(**kwargs)

    def get_all_stats(self) -> Dict[str, Dict[str, Any]]:
        """获取所有记录器的统计信息"""
        stats: Dict[str, Dict[str, Any]] = {}
        for name, logger in self._loggers.items():
            stats[name] = logger.get_stats()
        return stats

    def shutdown(self):
        """关闭日志管理器"""
        self.disable_async_logging()

        # 刷新所有处理器
        for logger in self._loggers.values():
            for handler in logger._logger.handlers:
                handler.flush()
                handler.close()


# 便捷函数
_log_manager = LogManager()


def get_logger(name: str = "app", **kwargs) -> StructuredLogger:
    """获取日志记录器（便捷函数）"""
    return _log_manager.get_logger(name, **kwargs)


def configure_logging(config: Dict[str, Any]):
    """配置日志系统（便捷函数）"""
    _log_manager.configure(config)


def enable_async_logging():
    """启用异步日志记录（便捷函数）"""
    _log_manager.enable_async_logging()


def disable_async_logging():
    """禁用异步日志记录（便捷函数）"""
    _log_manager.disable_async_logging()


def get_global_context() -> LogContext:
    """获取全局日志上下文（便捷函数）"""
    return _log_manager.get_global_context()


# 预定义的处理器工厂
#: 标记：该 LogRecord 已由 `StructuredLogger` 完整格式化过，处理器必须**原样透传**
_PREFORMATTED_ATTR = "_sf_preformatted"


class UnifiedLogFormatter(logging.Formatter):
	"""统一日志格式（2026-09-19 新增）。

	## 为什么需要

	本项目有**两类日志来源**，此前输出的**形状不同、且混在同一处**：

	  ① `StructuredLogger`（全仓仅 `main.py` 使用）：在 `_log` 里先把 record
	     完整格式化成最终字符串，再交给 `logging` → 处理器必须**透传**，
	     否则前缀会叠加两次；
	  ② 其余 **156 个模块**：用标准 `logging.getLogger(__name__)` → 消息是**裸文本**，
	     经 root 传播过来 → 处理器必须**补前缀**，否则时间/级别/模块名全丢。

	而 `setup_logging` 在生产模式下把 console 的 formatter 设为 `'%(message)s'`
	（只对 ① 正确）→ **② 全部输出裸文本**。实测表现为同一段启动日志里
	既有 JSON 行、又有无前缀的裸文本行。

	## 形状

	与既有日志文件（`quant_server.log`）**完全一致**，便于连续归档比对：

	    2026-09-19 20:47:58 | 18068  | MainThread | INFO     | modules.account | 消息
	"""

	def format (self, record: logging.LogRecord) -> str:
		if getattr(record, _PREFORMATTED_ATTR, False):
			# ① StructuredLogger 已完整格式化 → 原样透传
			msg = record.getMessage()
		else:
			# ② 标准 logging 的裸文本 → 补统一前缀
			msg = (
				f"{self.formatTime(record, '%Y-%m-%d %H:%M:%S')} | "
				f"{record.process:<6d} | {record.threadName:<20s} | "
				f"{record.levelname:<8s} | {record.name} | {record.getMessage()}"
			)

		# ⚠️ 必须自行补异常/堆栈：上面**绕过了 `logging.Formatter.format` 的默认拼装**，
		#    若不补，`logger.exception(...)` 与 exc_info 的 **traceback 会静默丢失**。
		if record.exc_info and not record.exc_text:
			record.exc_text = self.formatException(record.exc_info)
		if record.exc_text:
			msg = f"{msg}\n{record.exc_text}"
		if record.stack_info:
			msg = f"{msg}\n{self.formatStack(record.stack_info)}"
		return msg


class MonthlyRotatingFileHandler(TimedRotatingFileHandler):
    """按月轮转的日志处理器（标准库无 ``monthly``，故扩展）。

    - 当前文件：``<name>.log``（**当月**持续追加，一个月内不改名）
    - 轮转文件：``<name>.log.YYYY-MM``（跨月首次写入时产生，**按内容所属月命名**）

    为什么不能"``when='midnight'`` + 只改 suffix 为 ``%Y-%m``"：
        基类会在**每天**首次写入时轮转，而目标名 ``%Y-%m`` 当月恒定 → 第二天
        ``doRollover`` 发现该名字已存在 → **直接 return**（CPython 3.11 原文：
        ``if os.path.exists(dfn): # Already rolled over. return``）→ 本次轮转被跳过，
        且 ``rolloverAt`` 不再推进 → **此后永不轮转**，单文件无限增长（不丢数据，但
        按月分档失效）。

    ⚠️ 同一条标准库行为也给本 handler 带来一个**使用约束**：
        ``<name>.YYYY-MM`` 一旦已存在，该月的轮转会**被跳过**。故
        **不要手工把内容搬进 ``logs/…YYYY-MM``**（会挡住月末轮转、导致两个月串档）；
        要提前归档请走 `scripts/ops/archive_logs.py`（gzip 到 ``archive/``，handler 不碰）。
        （进程重启可自愈：``_initial_rollover_at`` 会按当前文件 mtime 重算轮转点。）

    实现只覆盖三处，其余复用标准库：

    1. ``computeRollover`` → 返回**下月 1 日 00:00**。基类 ``doRollover`` 用
       ``rolloverAt - interval``（``when='midnight'`` 时 ``interval=86400``）反推
       命名时刻，恰好落在**上月最后一天** → 文件名天然就是上月的 ``YYYY-MM``，
       无需复制标准库的改名逻辑。
    2. ``__init__`` → 改 ``suffix`` / ``extMatch``，并按**当前文件 mtime 所在月**
       定首个 ``rolloverAt``（见 ``_initial_rollover_at``）。
    3. ``doRollover`` → 收尾时抹掉基类针对 ``MIDNIGHT`` 的 ±1h 夏令时校正。

    ⚠️ 依赖「``doRollover`` 用 ``rolloverAt - interval`` 反推命名」这一标准库实现
    细节（CPython 3.11 ``logging/handlers.py``）。`tests/core/test_utils/test_log_rotation.py`
    把它钉住：若未来 Python 改实现，测试会红，而不是静默串月。
    """

    def __init__(self, filename, when: str = 'midnight', interval: int = 1,
                 backupCount: int = 0, encoding: str = 'utf-8',
                 delay: bool = False, utc: bool = False, **kwargs):
        # ⚠️ 必须在 super().__init__ **之前**取 mtime：基类 delay=False 时会立刻以
        #    追加模式打开文件；先取可彻底避免「打开动作是否更新 mtime」的文件系统假设。
        prior_mtime = os.path.getmtime(filename) if os.path.exists(filename) else None

        super().__init__(filename=filename, when='midnight', interval=1,
                         backupCount=backupCount, encoding=encoding,
                         delay=delay, utc=utc, **kwargs)

        self.suffix = "%Y-%m"
        # `match` 带 `$` 锚定 → 只匹配 `YYYY-MM`；历史日文件（`…log.2026-09-18`）
        # **不匹配**，故本 handler 的 getFilesToDelete 永远不会碰到它们（那批由
        # `scripts/ops/archive_logs.py` 负责归档）。
        self.extMatch = re.compile(r"^\d{4}-\d{2}$")
        self.rolloverAt = self._initial_rollover_at(prior_mtime)

    # ---------------- 月份边界工具 ----------------
    @staticmethod
    def _month_start(ts: float) -> float:
        """``ts`` 所在月的 1 日 00:00（本地时区）。"""
        t = time.localtime(ts)
        return time.mktime((t.tm_year, t.tm_mon, 1, 0, 0, 0, 0, 0, -1))

    @classmethod
    def _next_month_start(cls, ts: float) -> float:
        """``ts`` 所在月的**下月** 1 日 00:00（本地时区）。"""
        t = time.localtime(ts)
        year, month = t.tm_year, t.tm_mon + 1
        if month > 12:
            year, month = year + 1, 1
        return time.mktime((year, month, 1, 0, 0, 0, 0, 0, -1))

    def computeRollover(self, currentTime: int) -> int:
        """下月 1 日 00:00（基类 ``shouldRollover``/``doRollover`` 都经由此方法）。"""
        return int(self._next_month_start(currentTime))

    def _initial_rollover_at(self, prior_mtime: Optional[float]) -> int:
        """首个轮转点：按**当前文件最后写入所在月**定，而非按当前时间。

        为什么必须看文件（**跨月停机自愈**）：进程若在月末停机、次月初才启动，
        只按当前时间算会得到"下月 1 日"→ 上月的日志被继续追加进当前文件、
        **永不改名 → 两个月内容串在一个文件里**。改为「文件属于更早的月 → 轮转点
        设为该月的下月 1 日（已过期）」→ 首次写入即轮转，并按基类规则**命名成那个月**。
        """
        now = time.time()
        if prior_mtime is not None:
            try:
                file_month = self._month_start(prior_mtime)
            except (OSError, ValueError, OverflowError):
                file_month = self._month_start(now)
            if file_month < self._month_start(now):
                return int(self._next_month_start(file_month))
        return int(self._next_month_start(now))

    def doRollover(self) -> None:
        super().doRollover()
        # 基类对 when='MIDNIGHT' 会做 ±1h 夏令时校正；本 handler 按本地月边界轮转，
        # 不需要该校正（Asia/Shanghai 无夏令时，此覆盖只是把行为钉死、不依赖时区假设）。
        self.rolloverAt = self.computeRollover(int(time.time()))


class HandlerFactory:
    """处理器工厂类"""

    @staticmethod
    def create_console_handler(level: LogLevel = LogLevel.INFO,
                               format: LogFormat = LogFormat.TEXT) -> logging.Handler:
        """创建控制台处理器

        ⚠️ 2026-09-19：**不再按 `format` 分叉**，控制台统一用 `UnifiedLogFormatter`
        （与日志文件同一形状）。原来的非 TEXT 分支用 `'%(message)s'` 透传 ——
        那只对 `StructuredLogger` 正确，而全仓 **156/157 个文件**用标准 logging
        → 它们的时间戳/级别/模块名**全部丢失**，表现为「同一段输出两种格式」。

        `format` 参数**保留以兼容调用方**（`init_logging` 仍会传），但不再影响控制台形状。
        """
        handler = logging.StreamHandler(sys.stdout)
        handler.setLevel(level.to_int())
        handler.setFormatter(UnifiedLogFormatter())
        handler.name = "console"
        return handler

    @staticmethod
    def create_file_handler(filename: str,
                            level: LogLevel = LogLevel.INFO,
                            max_bytes: int = 10 * 1024 * 1024,  # 10MB
                            backup_count: int = 5) -> logging.Handler:
        """创建文件处理器（按大小轮转）"""
        os.makedirs(os.path.dirname(filename), exist_ok=True)

        handler = RotatingFileHandler(
            filename=filename,
            maxBytes=max_bytes,
            backupCount=backup_count,
            encoding='utf-8'
        )
        handler.setLevel(level.to_int())
        handler.setFormatter(logging.Formatter('%(message)s'))
        handler.name = "file"
        return handler

    @staticmethod
    def create_timed_file_handler(filename: str,
                                  level: LogLevel = LogLevel.INFO,
                                  when: str = 'midnight',
                                  interval: int = 1,
                                  backup_count: int = 30) -> logging.Handler:
        """创建文件处理器（按时间轮转）"""
        os.makedirs(os.path.dirname(filename), exist_ok=True)

        handler = TimedRotatingFileHandler(
            filename=filename,
            when=when,
            interval=interval,
            backupCount=backup_count,
            encoding='utf-8'
        )
        handler.setLevel(level.to_int())
        handler.setFormatter(logging.Formatter('%(message)s'))
        handler.name = "timed_file"
        return handler

    @staticmethod
    def create_monthly_file_handler(filename: str,
                                    level: LogLevel = LogLevel.INFO,
                                    backup_count: int = 0) -> logging.Handler:
        """创建文件处理器（**按月**轮转：``<name>.log`` → ``<name>.log.YYYY-MM``）。

        Args:
            filename: 当前月文件路径（如 ``logs/strategy_decision.log``）
            level: 处理器级别
            backup_count: 保留的**月**文件数。默认为 **0 = 本 handler 不删任何文件**
                —— 保留策略交给 `scripts/ops/archive_logs.py`（非当月文件按月 gzip 进
                ``logs/archive/decisions/``，永久保留）。与 ``quant_server.log`` 的既定
                约定一致：**handler 删文件会抢在归档之前毁掉它们**（见 ``main.py`` 注释）。
        """
        os.makedirs(os.path.dirname(filename), exist_ok=True)

        handler = MonthlyRotatingFileHandler(
            filename=filename,
            backupCount=backup_count,
            encoding='utf-8'
        )
        handler.setLevel(level.to_int())
        handler.setFormatter(logging.Formatter('%(message)s'))
        handler.name = "monthly_file"
        return handler

    @staticmethod
    def create_syslog_handler(address: Tuple[str, int] = ('localhost', 514),
                              level: LogLevel = LogLevel.INFO) -> logging.Handler:
        """创建Syslog处理器"""
        from logging.handlers import SysLogHandler

        handler = SysLogHandler(address=address)
        handler.setLevel(level.to_int())
        handler.setFormatter(logging.Formatter('%(message)s'))
        handler.name = "syslog"
        return handler


# 预定义的过滤器
class LogFilter:
    """日志过滤器类"""

    @staticmethod
    def create_level_filter(min_level: LogLevel, max_level: Optional[LogLevel] = None):
        """创建级别过滤器"""

        def filter_func(record: LogRecord) -> bool:
            record_level = LogLevel.from_string(record.level)
            if record_level.to_int() < min_level.to_int():
                return False
            if max_level and record_level.to_int() > max_level.to_int():
                return False
            return True

        return filter_func

    @staticmethod
    def create_module_filter(include_modules: List[str] = None,
                             exclude_modules: List[str] = None):
        """创建模块过滤器"""

        def filter_func(record: LogRecord) -> bool:
            if include_modules and record.module not in include_modules:
                return False
            if exclude_modules and record.module in exclude_modules:
                return False
            return True

        return filter_func

    @staticmethod
    def create_sampling_filter(sample_rate: float = 1.0):
        """创建采样过滤器"""

        def filter_func(record: LogRecord) -> bool:
            # 使用消息哈希决定是否采样
            message_hash = hashlib.md5(record.message.encode()).hexdigest()
            hash_int = int(message_hash[:8], 16)
            return (hash_int % 10000) < (sample_rate * 10000)

        return filter_func


# 使用示例
if __name__ == "__main__":
    print("=== 结构化日志记录器示例 ===")

    # 1. 基本使用
    logger = get_logger("example")

    logger.info("系统启动")
    logger.debug("调试信息", extra={"key": "value"})
    logger.warning("警告信息")

    # 2. 添加上下文
    with get_global_context().as_context_manager(request_id="req_123", user_id="user_456"):
        logger.info("处理请求")
        logger.error("处理错误", exception=ValueError("测试错误"))

    # 3. 计时功能
    with logger.time_it("数据库查询"):
        time.sleep(0.1)  # 模拟耗时操作

    # 4. 异步日志
    enable_async_logging()
    for i in range(10):
        logger.async_info(f"异步日志消息 {i}")
    time.sleep(1)  # 等待异步日志处理

    # 5. 获取统计信息
    stats = logger.get_stats()
    print(f"日志统计: {stats}")

    # 6. 使用文件处理器
    file_handler = HandlerFactory.create_file_handler("logs/app.log")
    file_logger = get_logger("file_logger")
    file_logger.add_handler("file", file_handler)
    file_logger.info("这条日志会写入文件")

    # 7. 关闭日志系统
    disable_async_logging()

    print("示例完成")
