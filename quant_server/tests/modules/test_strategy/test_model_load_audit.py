"""显式 `model_path` 加载审计（T4-6.2）单元测试。

覆盖两层：
1. 纯函数面 `build_explicit_load_audit` / `_resolve_artifact_id` / `_insert_params`；
2. 落库面 `write_load_audit`（fake db）+ 策略侧两段式接通（`on_init` 记意图、
   `load_live_state` flush、一次启动最多一条）。
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest

from modules.strategy.services import model_load_audit as mla
from modules.strategy.strategies.etf.bottom_strategy import LightGBMBottomStrategy


# --------------------------------------------------------------------------- _run


def _run(coro):
    """项目惯例：不依赖 pytest-asyncio，自己起事件循环跑协程。"""
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


# --------------------------------------------------------------------------- fake db


class _FakeDb:
    """记录 execute 调用；`fail=True` 时抛异常（验证 fail-open）。"""

    def __init__(self, fail: bool = False) -> None:
        self.calls: List[Any] = []
        self.commits = 0
        self.fail = fail

    async def execute(self, sql, params=None):
        if self.fail:
            raise RuntimeError("db down")
        self.calls.append((str(sql), params))
        return None

    async def commit(self) -> None:
        self.commits += 1


# --------------------------------------------------------------------------- 载荷七键


def test_payload_has_exactly_seven_keys():
    payload = mla.build_explicit_load_audit(
        "s1", "/tmp/m.joblib", entries={}, now=datetime(2026, 11, 29, 10, 0, 0)
    )
    assert set(payload) == {
        "strategy",
        "path",
        "file",
        "artifact_id",
        "source",
        "at",
        "description",
    }
    assert payload["strategy"] == "s1"
    assert Path(payload["path"]).is_absolute()
    assert payload["path"].endswith("m.joblib")
    assert payload["file"] == "m.joblib"
    assert payload["source"] == mla.EXPLICIT_MODEL_PATH_SOURCE
    assert payload["at"] == "2026-11-29T10:00:00"
    assert "绕过注册表审批" in payload["description"]


# --------------------------------------------------------------------------- id 反查


def test_artifact_id_resolved_from_registry_entries(tmp_path: Path):
    art = tmp_path / "etf_bottom_v4.joblib"
    art.write_bytes(b"x")
    payload = mla.build_explicit_load_audit(
        "s1",
        art,
        base=tmp_path,
        entries={"sha256:abc": {"id": "sha256:abc", "file": "etf_bottom_v4.joblib"}},
    )
    assert payload["artifact_id"] == "sha256:abc"
    assert "sha256:abc" in payload["description"]


def test_artifact_id_none_when_path_not_in_entries(tmp_path: Path):
    art = tmp_path / "other.joblib"
    art.write_bytes(b"x")
    payload = mla.build_explicit_load_audit(
        "s1", art, base=tmp_path, entries={"sha256:abc": {"file": "etf_bottom_v4.joblib"}}
    )
    assert payload["artifact_id"] is None
    assert "路径未登记在注册表中" in payload["description"]


def test_artifact_id_resolution_tolerates_relative_and_dirty_entries(tmp_path: Path):
    """`.//x.joblib`、缺失 file、非 dict 条目都不该炸；命中仍要命中。"""
    art = tmp_path / "x.joblib"
    art.write_bytes(b"x")
    entries = {
        "bad1": None,
        "bad2": {"nofile": 1},
        "bad3": {"file": ""},
        "sha256:ok": {"file": "./x.joblib"},
    }
    payload = mla.build_explicit_load_audit("s1", art, base=tmp_path, entries=entries)
    assert payload["artifact_id"] == "sha256:ok"


def test_build_reads_registry_when_entries_omitted(tmp_path: Path, monkeypatch):
    art = tmp_path / "y.joblib"
    art.write_bytes(b"x")
    monkeypatch.setattr(
        mla.model_registry,
        "load",
        lambda base=None: {"entries": {"sha256:zz": {"file": "y.joblib"}}},
    )
    payload = mla.build_explicit_load_audit("s1", art, base=tmp_path)
    assert payload["artifact_id"] == "sha256:zz"


def test_build_survives_registry_load_failure(tmp_path: Path, monkeypatch):
    def boom(base=None):
        raise OSError("no registry")

    monkeypatch.setattr(mla.model_registry, "load", boom)
    payload = mla.build_explicit_load_audit("s1", tmp_path / "z.joblib", base=tmp_path)
    assert payload["artifact_id"] is None
    assert payload["strategy"] == "s1"


# --------------------------------------------------------------------------- INSERT 参数


def test_insert_params_mapping():
    payload = {
        "strategy": "防守实盘-1",
        "path": "/m/dir/abc.joblib",
        "file": "abc.joblib",
        "artifact_id": "sha256:deadbeef",
        "source": mla.EXPLICIT_MODEL_PATH_SOURCE,
        "at": "2026-11-29T10:00:00",
        "description": "d",
    }
    params = mla._insert_params(payload)
    assert len(params["id"]) == 36
    assert params["username"] == "防守实盘-1"
    assert params["action_type"] == "execute"
    assert params["resource_type"] == "model_artifact"
    assert params["resource_id"] == "sha256:deadbeef"
    assert params["resource_name"] == "abc.joblib"
    assert params["status"] == "success"
    # 键集相等（S13）：多塞一个 `created_at` 之类的键会被立刻打死
    assert set(params) == {
        "id",
        "username",
        "action_type",
        "resource_type",
        "resource_id",
        "resource_name",
        "new_values",
        "status",
    }
    # new_values 是 JSON 文本（SQL 里 CAST 成 JSONB），七键齐全
    assert json.loads(params["new_values"]) == payload


def test_insert_params_falls_back_to_path_when_no_artifact_id():
    params = mla._insert_params(
        {"strategy": "s", "path": "/m/abc.joblib", "file": "abc.joblib", "artifact_id": None}
    )
    assert params["resource_id"] == "/m/abc.joblib"
    assert params["username"] == "s"


def test_insert_sql_targets_audit_logs_without_created_at():
    sql = str(mla._INSERT_SQL)
    assert "INSERT INTO audit_logs" in sql
    assert "CAST(:new_values AS JSONB)" in sql
    # created_at 交给表默认值，不在 SQL 里写（避免与 DEFAULT CURRENT_TIMESTAMP 打架）
    assert "created_at" not in sql


# --------------------------------------------------------------------------- 落库与 fail-open


def test_write_inserts_one_row_and_commits():
    db = _FakeDb()
    ok = _run(mla.write_load_audit(db, {"strategy": "s", "path": "/m/a.joblib"}))
    assert ok is True
    assert len(db.calls) == 1
    assert db.commits == 1


def test_write_is_fail_open():
    db = _FakeDb(fail=True)
    ok = _run(mla.write_load_audit(db, {"strategy": "s", "path": "/m/a.joblib"}))
    assert ok is False  # 不抛异常


def test_write_rejects_missing_db_or_payload():
    assert _run(mla.write_load_audit(None, {"strategy": "s"})) is False
    assert _run(mla.write_load_audit(_FakeDb(), None)) is False


def test_write_survives_db_without_commit():
    class _NoCommit:
        def __init__(self):
            self.calls = 0

        async def execute(self, sql, params=None):
            self.calls += 1

    db = _NoCommit()
    assert _run(mla.write_load_audit(db, {"strategy": "s", "path": "/m/a.joblib"})) is True
    assert db.calls == 1


# --------------------------------------------------------------------------- 策略侧两段式


def _make_strategy(params: Optional[Dict[str, Any]] = None) -> LightGBMBottomStrategy:
    strat = LightGBMBottomStrategy("测试实例")
    # 基于默认参数叠加，否则 on_init 里的 parameters["threshold"] 之类会 KeyError
    merged = dict(strat.DEFAULT_PARAMS)
    merged.update(params or {})
    strat.parameters = merged
    return strat


@pytest.fixture
def stub_model_load(monkeypatch):
    """on_init 会真的 joblib.load 工件：换成最小工件字典，避免造真模型。"""
    from types import SimpleNamespace

    import modules.strategy.strategies.etf.bottom_strategy as bs

    artifact = {
        "model": SimpleNamespace(classes_=None),
        "feature_names": [],
        "scaler_params": {},
        "impute_medians": None,
        "label_type": "",
        "num_class": None,
    }
    monkeypatch.setattr(bs.joblib, "load", lambda path: dict(artifact))
    monkeypatch.setattr(
        bs.LightGBMBottomStrategy, "_load_csi500_cache", lambda self: None
    )
    return artifact


def test_on_init_sets_pending_intent_for_explicit_path(
    monkeypatch, tmp_path: Path, stub_model_load
):
    art = tmp_path / "m.joblib"
    art.write_bytes(b"x")
    monkeypatch.setattr(mla.model_registry, "model_dir", lambda: tmp_path)
    strat = _make_strategy({"model_path": str(art), "etf_pool": []})
    strat.on_init()
    pending = strat._pending_load_audit
    assert pending is not None
    assert pending["strategy"] == "测试实例"
    assert pending["file"] == "m.joblib"
    assert pending["source"] == mla.EXPLICIT_MODEL_PATH_SOURCE
    assert pending["artifact_id"] is None  # 临时目录里的文件不在注册表


def test_on_init_leaves_no_intent_without_explicit_path(monkeypatch, stub_model_load):
    """走注册表审批的正常路径不该产生审计意图（AC-5）。"""
    from modules.strategy.strategies.etf.bottom_strategy import LightGBMBottomStrategy as _S

    monkeypatch.setattr(
        mla.model_registry,
        "resolve",
        lambda requested=None, strategy_id=None: (None, {}, "no-registry"),
    )
    monkeypatch.setattr(_S, "_find_latest_model", staticmethod(lambda model_dir=None: ""))
    strat = _make_strategy({"etf_pool": []})
    strat.on_init()
    assert strat._pending_load_audit is None


def test_on_init_survives_payload_build_failure(
    monkeypatch, tmp_path: Path, stub_model_load
):
    """载荷构造炸了也不能阻断初始化（fail-open 的初始化侧）。"""

    def boom(*a, **kw):
        raise RuntimeError("bad")

    import modules.strategy.strategies.etf.bottom_strategy as bs

    monkeypatch.setattr(bs, "build_explicit_load_audit", boom)
    strat = _make_strategy({"model_path": str(tmp_path / "m.joblib"), "etf_pool": []})
    strat.on_init()  # 不抛
    assert strat._pending_load_audit is None


def test_load_live_state_flushes_intent_once(monkeypatch, tmp_path: Path):
    art = tmp_path / "m.joblib"
    art.write_bytes(b"x")
    strat = _make_strategy()
    strat._pending_load_audit = {"strategy": "测试实例", "path": str(art)}

    async def _noop(self, db, strategy_id=None, **kwargs):
        return None

    monkeypatch.setattr(
        "modules.strategy.strategies.base.base_strategy.BaseStrategy.load_live_state", _noop
    )
    monkeypatch.setattr(strat, "_restore_candidates_from_db", _noop_async)
    monkeypatch.setattr(strat, "_rebuild_confirmed_active", _noop_async)
    monkeypatch.setattr(strat, "_rebuild_position_state", lambda: None)

    db = _FakeDb()
    _run(strat.load_live_state(db))
    assert len(db.calls) == 1
    assert strat._pending_load_audit is None  # 一次性：落完即清

    _run(strat.load_live_state(db))  # 再调一次不重复插
    assert len(db.calls) == 1


def test_load_live_state_skips_flush_without_intent(monkeypatch):
    strat = _make_strategy()
    strat._pending_load_audit = None

    async def _noop(self, db, strategy_id=None, **kwargs):
        return None

    monkeypatch.setattr(
        "modules.strategy.strategies.base.base_strategy.BaseStrategy.load_live_state", _noop
    )
    monkeypatch.setattr(strat, "_restore_candidates_from_db", _noop_async)
    monkeypatch.setattr(strat, "_rebuild_confirmed_active", _noop_async)
    monkeypatch.setattr(strat, "_rebuild_position_state", lambda: None)

    db = _FakeDb()
    _run(strat.load_live_state(db))
    assert db.calls == []  # 无显式路径 → 不写审计（AC-5）


def test_flush_clears_intent_even_when_write_fails(monkeypatch):
    strat = _make_strategy()
    strat._pending_load_audit = {"strategy": "s", "path": "/m/a.joblib"}
    db = _FakeDb(fail=True)
    _run(strat._flush_load_audit(db))
    assert strat._pending_load_audit is None


async def _noop_async(*args, **kwargs):
    return None


# --------------------------------------------------------------------------- 评审整改（F1/F5/F2/S3）


def test_payload_path_is_absolute_for_relative_input(tmp_path: Path):
    """F1/F7：相对路径必须解析成绝对路径，且**等于 `joblib.load` 实际打开的文件**。

    `joblib.load(model_path)` 是 cwd 相对的，所以审计必须按 `Path.cwd()` 展开；
    按工件目录（`base`）展开会记下一个不存在的路径（评审 F7 实测 `...\\models\\storage\\models\\...`）。
    这条同时杀掉「把 path 改成 path.name」的变异：`"m.joblib".is_absolute()` 为 False。
    """
    rel = "storage/models/m.joblib"
    payload = mla.build_explicit_load_audit("s1", rel, base=tmp_path, entries={})
    path = Path(payload["path"])
    assert path.is_absolute()
    assert path == (Path.cwd() / rel).resolve()
    assert path.name == "m.joblib"
    # 反例锁：绝不能是「相对工件目录」拼出来的那种不存在的路径
    assert path != (tmp_path / rel).resolve()


def test_relative_path_matching_registry_entry_still_resolves_id():
    """F7 回归：cwd 相对写法命中注册表条目 → 仍然要取到 id（改造前能取到，别退回去）。"""
    rel = "storage/models/etf_bottom_v4.joblib"
    payload = mla.build_explicit_load_audit(
        "s1",
        rel,
        base=Path.cwd(),
        entries={"sha256:ce74": {"file": rel}},
    )
    assert payload["artifact_id"] == "sha256:ce74"


def test_dotdot_segments_are_normalized():
    """S10：`..` 必须被 `resolve()` 折叠（否则审计串里留 `..`，难以跨记录比对）。"""
    payload = mla.build_explicit_load_audit(
        "s1", "..\\..\\outside\\m.joblib", entries={}
    )
    assert Path(payload["path"]).is_absolute()
    assert ".." not in payload["path"]


def test_payload_keeps_absolute_input_as_is(tmp_path: Path):
    art = tmp_path / "abs.joblib"
    art.write_bytes(b"x")
    payload = mla.build_explicit_load_audit("s1", art, base=tmp_path, entries={})
    assert Path(payload["path"]) == art.resolve()


def test_resource_id_truncated_to_column_width():
    """F5：`resource_id VARCHAR(100)`，超长会 INSERT 失败被 fail-open 吞掉。

    现成反例：`...\\models\\archive_2026\\etf_bottom_v4_20260915_unapproved.joblib` 实测 116 字符。
    """
    long_path = "E:\\QuantitativeTrading\\quant_trade\\quant_server\\storage\\models\\" + (
        "archive_2026\\etf_bottom_v4_20260915_unapproved.joblib"
    )
    assert len(long_path) > mla.RESOURCE_ID_MAX_LEN  # 前提：确实是超长反例
    params = mla._insert_params(
        {"strategy": "s", "path": long_path, "file": "x.joblib", "artifact_id": None}
    )
    assert len(params["resource_id"]) == mla.RESOURCE_ID_MAX_LEN
    assert params["resource_id"] == long_path[: mla.RESOURCE_ID_MAX_LEN]


def test_artifact_id_not_truncated_when_short():
    params = mla._insert_params(
        {"strategy": "s", "path": "/m/a.joblib", "file": "a.joblib", "artifact_id": "sha256:abc"}
    )
    assert params["resource_id"] == "sha256:abc"


def test_write_failure_emits_exactly_one_warning(caplog):
    """F2：AC-4 的「只打 1 条 WARNING」——多打一条也算违约（会话被毒化后重试只会再炸）。"""
    import logging

    caplog.set_level(logging.WARNING, logger="modules.strategy.services.model_load_audit")
    db = _FakeDb(fail=True)
    assert _run(mla.write_load_audit(db, {"strategy": "s", "path": "/m/a.joblib"})) is False
    warnings = [
        r
        for r in caplog.records
        if r.levelno == logging.WARNING
        and r.name == "modules.strategy.services.model_load_audit"
    ]
    assert len(warnings) == 1
    assert "审计落库失败" in warnings[0].getMessage()


def test_write_success_logs_info_not_warning(caplog):
    import logging

    caplog.set_level(logging.DEBUG, logger="modules.strategy.services.model_load_audit")
    _run(mla.write_load_audit(_FakeDb(), {"strategy": "s", "path": "/m/a.joblib"}))
    records = [
        r for r in caplog.records if r.name == "modules.strategy.services.model_load_audit"
    ]
    assert logging.WARNING not in [r.levelno for r in records]
    # 正向断言（S7）：删掉成功 INFO 也算回归
    assert any(
        r.levelno == logging.INFO and "已留痕" in r.getMessage() for r in records
    )


def test_on_init_keeps_original_warning_for_explicit_path(
    monkeypatch, tmp_path: Path, stub_model_load, caplog
):
    """F2：逃生舱原 WARNING 必须还在（否则运维根本不知道自己在绕过审批）。"""
    import logging

    caplog.set_level(logging.WARNING, logger="modules.strategy.strategies.etf.bottom_strategy")
    monkeypatch.setattr(mla.model_registry, "model_dir", lambda: tmp_path)
    art = tmp_path / "m.joblib"
    art.write_bytes(b"x")
    strat = _make_strategy({"model_path": str(art), "etf_pool": []})
    strat.on_init()
    messages = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert any("使用显式 model_path 加载（绕过模型注册表审批）" in m for m in messages)


def test_flush_runs_after_base_load_live_state(monkeypatch, tmp_path: Path):
    """S3：flush 必须在 `super().load_live_state()` 之后（基类先注入状态，再留痕）。

    变异（把 flush 移到 super 之前）→ super 抛异常时审计已写入 → 本条红。
    """
    strat = _make_strategy()
    strat._pending_load_audit = {"strategy": "测试实例", "path": str(tmp_path / "m.joblib")}

    async def _boom(self, db, strategy_id=None, **kwargs):
        raise RuntimeError("state load failed")

    monkeypatch.setattr(
        "modules.strategy.strategies.base.base_strategy.BaseStrategy.load_live_state", _boom
    )
    db = _FakeDb()
    with pytest.raises(RuntimeError, match="state load failed"):
        _run(strat.load_live_state(db))
    assert db.calls == []  # super 失败 → 一行都没写
    assert strat._pending_load_audit is not None  # 意图保留（未走到 finally）


def test_insert_params_ids_are_unique():
    """S3：`id` 是 `audit_logs` 主键，两次构造不能撞。"""
    payload = {"strategy": "s", "path": "/m/a.joblib", "file": "a.joblib", "artifact_id": None}
    ids = {mla._insert_params(payload)["id"] for _ in range(50)}
    assert len(ids) == 50
    assert all(len(i) == 36 for i in ids)
