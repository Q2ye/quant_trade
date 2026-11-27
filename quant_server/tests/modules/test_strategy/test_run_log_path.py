# -*- coding: utf-8 -*-
"""T7-4：`strategy_runs.log_path` 死字段落地（AC-1~AC-5）。

钉住四件事：

1. `StructuredLogger.get_handler_base_filename` 只返回**文件型** handler 的路径字符串，
   未注册/非文件型/空值/bytes/属性抛错一律 `None`，且**不把 handler 对象交出去**；
2. `decision_log_path()` 只在上述条件成立时返回绝对路径，其余情形一律 `None` 且不抛；
3. `ExecutionService.start_strategy` 把该值写进 `run_data["log_path"]`，
   并且这个 dict **能被真实的 `StrategyRunRepository` 接受**（键名与 ORM 列对齐）；
4. 解析出任何问题都**不阻断启动**（01 红线）。

⚠️ 用例一律用 `monkeypatch` 把 `decision_log.get_logger` 换成**独立的具名
`StructuredLogger` 实例**（名字带随机后缀），不碰真实 root logger。
"""

import asyncio
import logging
import os
import pathlib
import uuid

import pytest

from utils.core_utils.logging_utils import decision_log as dl
from utils.core_utils.logging_utils.structured_logger import StructuredLogger

DECISION_LOG = os.path.join("logs", "strategy_decision.log")


def _run(coro):
    """仓库未启用 pytest-asyncio：用独立事件循环跑协程（与既有测试一致）。"""
    return asyncio.new_event_loop().run_until_complete(coro)


class _FileHandler(logging.Handler):
    """带 `baseFilename` 的文件型 handler 替身（不真开文件）。"""

    def __init__(self, base):
        super().__init__()
        self.baseFilename = base

    def emit(self, record):  # pragma: no cover - 不需要真的写日志
        pass


class _ExplodingHandler(logging.Handler):
    """访问 `baseFilename` 就抛错的 handler。"""

    def emit(self, record):  # pragma: no cover
        pass

    @property
    def baseFilename(self):
        raise RuntimeError("handler 已关闭")


class _ExplodingFspath:
    """`__fspath__` 抛错的 PathLike（评审 F3：早期实现会把它漏到 try 外）。"""

    def __fspath__(self):
        raise RuntimeError("fspath 炸了")


class _BytesFspath:
    """`__fspath__` 返回 bytes 的 PathLike（二轮评审 F1：`os.fspath` 会合法放行 bytes）。"""

    def __fspath__(self):
        return b"logs/strategy_decision.log"


def _install_logger(monkeypatch, handler=None):
    """建一个独立具名 `StructuredLogger`，可选注册 decision handler，并让 `dl` 用它。"""
    logger = StructuredLogger(f"t74-{uuid.uuid4().hex}")
    if handler is not None:
        logger.add_handler(dl.DECISION_HANDLER_NAME, handler)
    monkeypatch.setattr(dl, "get_logger", lambda name="app", **kw: logger)
    return logger


# ============================ AC-1 解析成功 ============================
def test_returns_absolute_path_when_file_handler_registered(monkeypatch):
    """AC-1a：注册文件型 decision handler → 返回该路径的绝对形式。"""
    _install_logger(monkeypatch, _FileHandler(DECISION_LOG))

    got = dl.decision_log_path()

    assert got is not None
    assert os.path.isabs(got)
    assert got == os.path.abspath(DECISION_LOG)


def test_absolute_base_is_returned_unchanged(monkeypatch):
    """AC-1b：base 本来就是绝对路径 → 原样返回（等价于 abspath，不额外改写）。"""
    base = os.path.join(os.getcwd(), "logs", "strategy_decision.log")
    _install_logger(monkeypatch, _FileHandler(base))

    assert dl.decision_log_path() == os.path.abspath(base)


def test_pathlike_base_is_supported(monkeypatch):
    """AC-1c：`baseFilename` 为 PathLike 时也解析（标准库给 str，防御性支持）。"""
    _install_logger(monkeypatch, _FileHandler(pathlib.Path("logs/x.log")))

    got = dl.decision_log_path()

    assert got is not None
    assert got.endswith("x.log")


# ============================ AC-2 解析失败 ============================
def test_returns_none_when_handler_not_registered(monkeypatch):
    """AC-2a：未注册 decision handler → None。"""
    _install_logger(monkeypatch)

    assert dl.decision_log_path() is None


def test_returns_none_for_console_handler(monkeypatch):
    """AC-2b：注册的是控制台 handler（无 baseFilename）→ None。"""
    _install_logger(monkeypatch, logging.StreamHandler())

    assert dl.decision_log_path() is None


def test_returns_none_for_empty_base(monkeypatch):
    """AC-2c：baseFilename 为空串 → None（不得退化成 cwd）。"""
    _install_logger(monkeypatch, _FileHandler(""))

    assert dl.decision_log_path() is None


def test_returns_none_when_logger_unavailable(monkeypatch):
    """AC-2d：日志系统未初始化（get_logger 抛错）→ None，不向外抛。"""

    def _boom(*args, **kwargs):
        raise RuntimeError("logger 未初始化")

    monkeypatch.setattr(dl, "get_logger", _boom)

    assert dl.decision_log_path() is None


def test_returns_none_when_base_attribute_raises(monkeypatch):
    """AC-2e：访问 `baseFilename` 抛错 → None（运维元数据问题不外抛）。"""
    _install_logger(monkeypatch, _ExplodingHandler())

    assert dl.decision_log_path() is None


def test_returns_none_for_bytes_base(monkeypatch):
    """AC-2f：baseFilename 为 bytes → None（`os.fspath` 会放行 bytes，需自己拒）。"""
    _install_logger(monkeypatch, _FileHandler(b"logs/strategy_decision.log"))

    assert dl.decision_log_path() is None


def test_returns_none_when_fspath_raises(monkeypatch):
    """AC-2g：`__fspath__` 抛错 → None（不能漏到保护圈外）。"""
    _install_logger(monkeypatch, _FileHandler(_ExplodingFspath()))

    assert dl.decision_log_path() is None


def test_returns_none_when_fspath_returns_bytes(monkeypatch):
    """AC-2h：`__fspath__` 返回 bytes → None（返回值只能是 str，不能漏出 bytes）。"""
    _install_logger(monkeypatch, _FileHandler(_BytesFspath()))

    got = dl.decision_log_path()

    assert got is None
    assert not isinstance(got, bytes)


# ============================ AC-3 只读快照 ============================
def test_handler_base_filename_returns_path_for_file_handler(monkeypatch):
    """AC-3a：`get_handler_base_filename` 返回注册时的路径字符串。"""
    logger = _install_logger(monkeypatch, _FileHandler(DECISION_LOG))

    got = logger.get_handler_base_filename(dl.DECISION_HANDLER_NAME)

    assert got == DECISION_LOG
    assert isinstance(got, str)


def test_handler_base_filename_returns_none_for_unknown_name(monkeypatch):
    """AC-3b：未注册的名字 → None。"""
    logger = _install_logger(monkeypatch)

    assert logger.get_handler_base_filename("不存在") is None
    assert logger.get_handler_base_filename(dl.DECISION_HANDLER_NAME) is None


def test_handler_base_filename_returns_none_for_non_file_handler(monkeypatch):
    """AC-3c：控制台 handler 没有 baseFilename → None（不是返回 handler 本身）。"""
    logger = _install_logger(monkeypatch, logging.StreamHandler())

    got = logger.get_handler_base_filename(dl.DECISION_HANDLER_NAME)

    assert got is None


def test_handler_base_filename_does_not_expose_handler(monkeypatch):
    """AC-3d：不把可变 handler 交出去 —— 调用方拿不到 `setLevel` 的开关。"""
    handler = _FileHandler(DECISION_LOG)
    logger = _install_logger(monkeypatch, handler)

    got = logger.get_handler_base_filename(dl.DECISION_HANDLER_NAME)

    assert not isinstance(got, logging.Handler)
    assert got is not handler
    assert handler.level == logger.level.to_int()  # 查询不改变 handler 级别


def test_handler_base_filename_returns_none_for_empty_base(monkeypatch):
    """AC-3e：空 baseFilename → None（方法自身就收敛，不依赖调用方再判空）。"""
    logger = _install_logger(monkeypatch, _FileHandler(""))

    assert logger.get_handler_base_filename(dl.DECISION_HANDLER_NAME) is None


def test_handler_base_filename_swallows_fspath_error(monkeypatch):
    """AC-3f：`__fspath__` 抛错时方法自身不外抛（保护圈在方法内）。"""
    logger = _install_logger(monkeypatch, _FileHandler(_ExplodingFspath()))

    assert logger.get_handler_base_filename(dl.DECISION_HANDLER_NAME) is None


def test_handler_base_filename_returns_none_for_bytes_from_fspath(monkeypatch):
    """AC-3g：`__fspath__` 返回 bytes → None（`os.fspath` 自己不会拒 bytes）。"""
    logger = _install_logger(monkeypatch, _FileHandler(_BytesFspath()))

    got = logger.get_handler_base_filename(dl.DECISION_HANDLER_NAME)

    assert got is None
    assert not isinstance(got, bytes)


# ============================ AC-4 接线（含真实仓储） ============================
class _FakeStrategy:
    id = "s-1"
    user_id = "u-1"
    status = "stopped"
    run_mode = "backtest"
    execution_mode = "semi_auto"
    account_id = None
    allocated_capital = 100000.0
    updated_at = None


class _FakeRunRecord:
    id = "run-1"


class _FakeStrategyRepo:
    async def get_by_id(self, strategy_id):
        return _FakeStrategy()


class _CapturingRunRepo:
    def __init__(self):
        self.created = []

    async def create(self, data):
        self.created.append(data)
        return _FakeRunRecord()


class _FakeSession:
    def __init__(self):
        self.committed = 0
        self.added = []
        self.flushed = 0

    def add(self, obj):
        self.added.append(obj)

    async def flush(self):
        self.flushed += 1

    async def commit(self):
        self.committed += 1

    async def refresh(self, obj):
        return None

    async def rollback(self):  # pragma: no cover - 正常路径不触发
        return None


def _make_service(run_repo=None, session=None):
    from modules.strategy.services.execution_service import ExecutionService

    svc = object.__new__(ExecutionService)
    svc.session = session or _FakeSession()
    svc.strategy_repo = _FakeStrategyRepo()
    svc.strategy_run_repo = run_repo or _CapturingRunRepo()
    svc.event_engine = None
    return svc


def _start(svc):
    from modules.strategy.constants import ExecutionMode, RunMode

    return _run(
        svc.start_strategy(
            strategy_id="s-1",
            user_id="u-1",
            capital=100000.0,
            run_mode=RunMode.BACKTEST,
            execution_mode=ExecutionMode.SEMI_AUTO,
        )
    )


def test_start_strategy_records_decision_log_path(monkeypatch):
    """AC-4a：`start_strategy` 把解析到的路径写进 `run_data["log_path"]`。"""
    expected = os.path.join(os.getcwd(), "logs", "strategy_decision.log")
    monkeypatch.setattr(
        "modules.strategy.services.execution_service.decision_log_path",
        lambda: expected,
    )

    svc = _make_service()
    result = _start(svc)

    assert result["success"] is True, result
    assert len(svc.strategy_run_repo.created) == 1
    assert svc.strategy_run_repo.created[0]["log_path"] == expected
    assert result["data"]["run_id"] == "run-1"


def test_start_strategy_writes_none_when_unresolved(monkeypatch):
    """AC-4b：解析不到时明确写 None（列写 NULL），启动照常成功。"""
    monkeypatch.setattr(
        "modules.strategy.services.execution_service.decision_log_path",
        lambda: None,
    )

    svc = _make_service()
    result = _start(svc)

    assert result["success"] is True, result
    run_data = svc.strategy_run_repo.created[0]
    assert "log_path" in run_data
    assert run_data["log_path"] is None


def test_start_strategy_logs_bound_and_unbound_path(monkeypatch, caplog):
    """AC-4c：启动时按是否解析到路径给出不同提示（排障即时可读）。"""
    caplog.set_level(logging.INFO)

    for path, expect in ((DECISION_LOG, "已关联决策日志"), (None, "未关联决策日志")):
        caplog.clear()
        svc = _make_service()
        monkeypatch.setattr(
            "modules.strategy.services.execution_service.decision_log_path",
            lambda p=path: p,
        )
        assert _start(svc)["success"] is True
        assert expect in caplog.text, (path, caplog.text)


def test_run_data_is_accepted_by_real_strategy_run_repository(monkeypatch):
    """AC-4d：`run_data` 的键能被**真实** `StrategyRunRepository.create` 接受。

    替身仓库只记录 dict，钉不住「键名与 ORM 列一致」这件事；这里用真实仓储 +
    假 session（`add`/`flush` 记录），确认 `StrategyRun` 实例上的 `log_path` 真被赋值。
    """
    from shared.database.repositories.strategy.management.strategy_run_repo import (
        StrategyRunRepository,
    )

    expected = os.path.join(os.getcwd(), "logs", "strategy_decision.log")
    monkeypatch.setattr(
        "modules.strategy.services.execution_service.decision_log_path",
        lambda: expected,
    )
    session = _FakeSession()
    svc = _make_service(run_repo=StrategyRunRepository(session), session=session)

    result = _start(svc)

    assert result["success"] is True, result
    # 评审 F4：service 与仓储共用同一个 session，才能覆盖「创建 + 提交」同一事务
    assert svc.session is session
    assert session.committed == 1
    assert len(session.added) == 1
    instance = session.added[0]
    assert instance.log_path == expected
    assert instance.strategy_id == "s-1"
    assert session.flushed == 1


# ============================ AC-5 红线 ============================
def test_start_strategy_survives_resolver_exception(monkeypatch, caplog):
    """AC-5：解析函数本身抛错也不阻断启动（写 None + WARNING，启动成功）。"""

    def _boom():
        raise RuntimeError("解析炸了")

    monkeypatch.setattr(
        "modules.strategy.services.execution_service.decision_log_path",
        _boom,
    )

    svc = _make_service()
    result = _start(svc)

    assert result["success"] is True, result
    assert svc.strategy_run_repo.created[0]["log_path"] is None
    assert "解析决策日志路径失败" in caplog.text
    assert "解析炸了" in caplog.text
