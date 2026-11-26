"""日终 pre_gate 必需任务：失败必须抛出（T3-3 / 17 号 §5-7）。

背景（评审 F1）：T3-3 的管道与门接线本身正确，但四个 ``required=True`` 的
任务体过去把异常吞成 ``logger.warning(... 非致命)``，导致 ``failed_required``
恒为空、``_data_integrity_gate`` 永不因任务失败阻断。这里对**模块级真实任务体**
逐一施加失败输入，锁死"失败即抛出"这一契约；并对注册表做 AST 断言，避免
``required=True`` 被静默删掉（评审变异 M4 曾 21 例全绿）。

注意：这些用例直接调用 ``modules.data.task_*``，不再经过 MainEngine 的收集逻辑
——收集逻辑由 ``tests/core/test_engines/test_daily_pipeline_gate.py`` 覆盖。
"""

from __future__ import annotations

import ast
import typing
from datetime import date
from pathlib import Path

import pytest

import modules.data as data_module


TODAY = date(2026, 11, 27)


def _module_path() -> Path:
    return Path(data_module.__file__).resolve()


# ---------------------------------------------------------------- sync_daily


async def test_sync_daily_raises_when_batch_reports_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _fail(*args: typing.Any, **kwargs: typing.Any) -> bool:
        return False

    monkeypatch.setattr(data_module, "_run_sync_batch", _fail)
    with pytest.raises(RuntimeError) as excinfo:
        await data_module.task_sync_daily(TODAY)
    assert "日终数据同步未全部成功" in str(excinfo.value)


async def test_sync_daily_returns_quietly_when_batch_ok(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _ok(*args: typing.Any, **kwargs: typing.Any) -> bool:
        return True

    monkeypatch.setattr(data_module, "_run_sync_batch", _ok)
    await data_module.task_sync_daily(TODAY)  # 不应抛


# --------------------------------------------------------- coverage_validate


async def test_coverage_validate_raises_when_session_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import shared.database.session as db_session

    def _boom() -> typing.Any:
        raise RuntimeError("db down")

    monkeypatch.setattr(db_session, "get_session_manager", _boom)
    with pytest.raises(RuntimeError):
        await data_module.task_coverage_validate(TODAY)


# ------------------------------------------------------------ market_state


async def test_market_state_raises_when_classifier_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import modules.data.services.market_state_classifier as classifier

    async def _boom(**kwargs: typing.Any) -> None:
        raise RuntimeError("classify failed")

    monkeypatch.setattr(classifier, "classify_and_populate", _boom)
    with pytest.raises(RuntimeError):
        await data_module.task_market_state(TODAY)


# -------------------------------------------------------------- etf_factor


async def test_etf_factor_raises_when_service_reports_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import modules.data.services.etf_factor_daily as etf_daily

    async def _failed(**kwargs: typing.Any) -> typing.Dict[str, typing.Any]:
        return {"success": False, "message": "no factor"}

    monkeypatch.setattr(etf_daily, "compute_etf_factors_daily", _failed)
    with pytest.raises(RuntimeError) as excinfo:
        await data_module.task_etf_factor(TODAY)
    assert "返回失败" in str(excinfo.value)


async def test_etf_factor_raises_on_exception(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import modules.data.services.etf_factor_daily as etf_daily

    async def _boom(**kwargs: typing.Any) -> typing.Any:
        raise RuntimeError("compute crashed")

    monkeypatch.setattr(etf_daily, "compute_etf_factors_daily", _boom)
    with pytest.raises(RuntimeError):
        await data_module.task_etf_factor(TODAY)


async def test_etf_factor_ok_when_service_succeeds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import modules.data.services.etf_factor_daily as etf_daily

    async def _ok(**kwargs: typing.Any) -> typing.Dict[str, typing.Any]:
        return {"success": True, "message": "ok"}

    monkeypatch.setattr(etf_daily, "compute_etf_factors_daily", _ok)
    await data_module.task_etf_factor(TODAY)  # 不应抛


# ------------------------------------------------------ 注册表 required 标志


def _registered_tasks() -> typing.Dict[str, bool]:
    """从源码 AST 取 ``register_daily_task("<name>", ..., required=...)``。"""

    tree = ast.parse(_module_path().read_text(encoding="utf-8"))
    found: typing.Dict[str, bool] = {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if not (isinstance(func, ast.Attribute) and func.attr == "register_daily_task"):
            continue
        if not node.args or not isinstance(node.args[0], ast.Constant):
            continue
        name = node.args[0].value
        required = False
        for kw in node.keywords:
            if kw.arg == "required":
                required = bool(isinstance(kw.value, ast.Constant) and kw.value.value)
        found[name] = required
    return found


def test_required_pre_gate_tasks_are_registered_as_required() -> None:
    tasks = _registered_tasks()
    # 四张派生表的写方：任一失败都会让策略读到陈旧值 → 必须 required
    for name in ("sync_daily", "coverage_validate", "market_state_update", "etf_factor"):
        assert name in tasks, f"{name} 未注册"
        assert tasks[name] is True, f"{name} 必须 required=True"


def test_non_required_tasks_stay_optional() -> None:
    tasks = _registered_tasks()
    # 夜班同步不在 pre_gate，不应被标必需
    assert tasks.get("sync_night", False) is False
