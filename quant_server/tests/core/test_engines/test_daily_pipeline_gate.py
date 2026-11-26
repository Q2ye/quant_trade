# -*- coding: utf-8 -*-
"""日终流水线：**必需 pre_gate 任务失败 → 阻断策略驱动**（2026-11-27 T3-3 / 17 号 §5-7）。

## 被修的漏洞

`_run_daily_pipeline` 对每个 pre_gate 任务一视同仁地"失败仅告警"，而
`_data_integrity_gate` 只看**原始表**（`stock_daily`/`index_daily`/`etf_daily`）的
新鲜度与行数。于是 `market_state_update` / `etf_factor` 这类**写派生值**的任务失败时：

- 原始表仍然新鲜 → 门 PASS
- post_gate 策略照常驱动 → 读到**上一日的派生值**

## 本文件守住的六件事

1. `required=True` 的任务失败 → 门被调用时**带上任务名**，且 post_gate **不执行**
2. `required=False`（默认）的任务失败 → 与今日一致：只 WARNING，post_gate 照常
3. 全部成功 → 门拿到空列表，post_gate 照常
4. 门自身收到 `failed_tasks` 时**在访问 DB 之前**就返回 False（不白跑 SQL）
5. 兼容 3 元组任务（旧注册形态/外部直接 append）
6. 门返回 False（哪怕任务都成功）→ 同样不驱动

测试用 `SimpleNamespace` 当 self + 手写门/任务桩，不连 DB、不启引擎
（与 `test_data_integrity_gate.py` 的替身风格一致）。
"""
import logging
from types import SimpleNamespace

import pytest

from core.engines.system.main_engine import MainEngine

TD = "2026-09-21"


def _engine(pre_tasks, post_tasks, gate_result=True, gate_calls=None):
    """构造一个只带流水线所需属性的 self。"""

    async def _fake_gate(today, failed_tasks=None):
        if gate_calls is not None:
            gate_calls.append((today, list(failed_tasks or [])))
        # 与真实门一致：failed_tasks 非空必然 False（真实判据由
        # test_gate_blocks_on_failed_tasks_before_touching_db 单独覆盖）
        if failed_tasks:
            return False
        return gate_result

    return SimpleNamespace(
        _pre_gate_tasks=list(pre_tasks),
        _post_gate_tasks=list(post_tasks),
        _data_integrity_gate=_fake_gate,
    )


async def _run(engine):
    await MainEngine._run_daily_pipeline(engine, TD)


def _recorder(name, calls, exc=None):
    async def _fn(today):
        calls.append(name)
        if exc is not None:
            raise exc

    return _fn


def _has_error(caplog, needle):
    return any(
        needle in (r.getMessage() if hasattr(r, "getMessage") else str(r.message))
        for r in caplog.records
    )


# ---------------------------------------------------------------- 阻断语义


async def test_required_failure_blocks_post_gate():
    """必需任务失败 → post_gate 一个都不跑，门拿到失败任务名。"""
    pre_calls, post_calls, gate_calls = [], [], []
    engine = _engine(
        [(10, "sync_daily", _recorder("sync_daily", pre_calls, RuntimeError("api down")), True)],
        [(10, "strategy_cap", _recorder("strategy_cap", post_calls), False)],
        gate_calls=gate_calls,
    )

    await _run(engine)

    assert pre_calls == ["sync_daily"]
    assert post_calls == [], "必需任务失败后不应驱动策略"
    assert gate_calls == [(TD, ["sync_daily"])]


async def test_required_failure_logs_error_with_task_name(caplog):
    pre_calls = []
    engine = _engine(
        [(20, "market_state_update",
          _recorder("market_state_update", pre_calls, ValueError("boom")), True)],
        [],
    )

    with caplog.at_level(logging.ERROR):
        await _run(engine)

    assert _has_error(caplog, "日终必需任务 market_state_update 失败"), \
        "必需任务失败必须带任务名并以 ERROR 记录"


async def test_optional_failure_still_drives(caplog):
    """非必需（默认）任务失败 → 只告警，post_gate 照常执行。"""
    pre_calls, post_calls, gate_calls = [], [], []
    engine = _engine(
        [(30, "etf_factor", _recorder("etf_factor", pre_calls, RuntimeError("factor boom")), False)],
        [(20, "strategy_drive", _recorder("strategy_drive", post_calls), False)],
        gate_calls=gate_calls,
    )

    with caplog.at_level(logging.WARNING):
        await _run(engine)

    assert pre_calls == ["etf_factor"] and post_calls == ["strategy_drive"]
    assert gate_calls == [(TD, [])], "非必需失败不应把任务名交给门"
    assert _has_error(caplog, "日终任务 etf_factor 失败（非致命）"), "非必需失败仍是 warning 文案"


async def test_all_success_passes_empty_failed_list():
    pre_calls, post_calls, gate_calls = [], [], []
    engine = _engine(
        [(10, "sync_daily", _recorder("sync_daily", pre_calls), True),
         (20, "market_state_update", _recorder("market_state_update", pre_calls), True)],
        [(20, "strategy_drive", _recorder("strategy_drive", post_calls), False)],
        gate_calls=gate_calls,
    )

    await _run(engine)

    assert pre_calls == ["sync_daily", "market_state_update"]
    assert gate_calls == [(TD, [])]
    assert post_calls == ["strategy_drive"]


async def test_gate_false_blocks_even_without_failures():
    """门自己返回 False（如表陈旧）时仍阻断——既有语义不回归。"""
    post_calls, gate_calls = [], []
    engine = _engine(
        [(10, "sync_daily", _recorder("sync_daily", []), True)],
        [(20, "strategy_drive", _recorder("strategy_drive", post_calls), False)],
        gate_result=False,
        gate_calls=gate_calls,
    )

    await _run(engine)

    assert gate_calls == [(TD, [])]
    assert post_calls == []


async def test_legacy_three_tuple_is_treated_as_optional():
    """3 元组（旧注册形态）按非必需处理，不应误阻断。"""
    pre_calls, post_calls, gate_calls = [], [], []
    engine = _engine(
        [(40, "daily_settlement", _recorder("daily_settlement", pre_calls, RuntimeError("x")))],
        [(20, "strategy_drive", _recorder("strategy_drive", post_calls), False)],
        gate_calls=gate_calls,
    )

    await _run(engine)

    assert gate_calls == [(TD, [])]
    assert post_calls == ["strategy_drive"]


# ------------------------------------------------------ 门自身的入参契约


async def test_gate_blocks_on_failed_tasks_before_touching_db(monkeypatch):
    """`failed_tasks` 非空 → 立即 False，**不访问 DB**（SQL 一句都不该发）。"""
    calls = []

    def _boom():  # 若被调用就说明去了 DB
        calls.append(1)
        raise AssertionError("failed_tasks 非空时不应访问数据库")

    import shared.database.session as _sess_mod
    monkeypatch.setattr(_sess_mod, "get_session_manager", _boom)

    self = SimpleNamespace(_gate_checks=[])
    ok = await MainEngine._data_integrity_gate(self, TD, failed_tasks=["sync_daily"])

    assert ok is False
    assert calls == []


async def test_gate_without_failed_tasks_keeps_old_behaviour(monkeypatch):
    """不传 `failed_tasks` → 走既有判据（这里只验证"没有提前返回"）。"""
    touched = []

    class _Res:
        def scalar(self):
            return None

    class _Session:
        async def execute(self, clause, params=None):
            touched.append(str(clause))
            return _Res()

    class _Ctx:
        async def __aenter__(self):
            return _Session()

        async def __aexit__(self, *exc):
            return False

    class _SM:
        def get_session(self):
            return _Ctx()

    import shared.database.session as _sess_mod
    monkeypatch.setattr(_sess_mod, "get_session_manager", lambda: _SM())

    self = SimpleNamespace(_gate_checks=[])
    ok = await MainEngine._data_integrity_gate(self, TD)

    assert touched, "未传 failed_tasks 时必须走既有 SQL 判据"
    assert ok is False  # 桩返回 None → 判定为不可用，保守阻断（既有语义）
