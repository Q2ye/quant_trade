"""T4-6.1：模型注册表 per-strategy 指针（按实例名覆盖全局 approved）。

覆盖 01-需求.md 的 AC-1~AC-11。全部用 `tmp_path`，不读写真 `storage/models`。
"""

from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest

from modules.strategy.services import model_registry as reg

S1 = "防守实盘-1"
S2 = "熊市防守-01-实盘"


@pytest.fixture()
def reg_dir(tmp_path, monkeypatch):
    """注册表与工件同处临时目录（与 test_model_registry.py 同款隔离）。"""
    models = tmp_path / "models"
    models.mkdir()
    monkeypatch.setattr(reg, "model_dir", lambda: models)
    monkeypatch.setattr(
        reg, "registry_path", lambda base=None: Path(base or models) / reg.REGISTRY_NAME
    )
    return models


def _artifact(models: Path, name: str, payload: bytes) -> Path:
    path = models / name
    path.write_bytes(payload)
    return path


def _three(models: Path):
    """登记三个内容不同的工件，返回 id；不审批。"""
    ids = {}
    for key, payload in (("a", b"AAA"), ("b", b"BBB"), ("c", b"CCC")):
        ids[key] = reg.record(_artifact(models, f"{key}.joblib", payload))["id"]
    return ids


# ─────────────────────────── AC-1 结构 / 全局语义不变 ───────────────────────────
def test_empty_structure_has_per_strategy():
    """AC-1 的一部分：空结构自带 `per_strategy`，版本不升（向后兼容）。"""
    data = reg._empty()
    assert data["per_strategy"] == {}
    assert data["version"] == reg.REGISTRY_VERSION == 1


def test_approve_without_strategy_keeps_global_semantics(reg_dir):
    """AC-1：不传 `strategy_id` 时只写 `approved`，`per_strategy` 保持空。"""
    ids = _three(reg_dir)
    reg.approve(ids["a"])
    data = reg.load()
    assert data["approved"] == ids["a"]
    assert data["per_strategy"] == {}
    # 全局审批记录不带 strategy 键（AC-8 的判据）
    assert all("strategy" not in item for item in data["history"])


# ─────────────────────────── AC-2 按策略审批只动该指针 ───────────────────────────
def test_approve_with_strategy_only_touches_that_pointer(reg_dir):
    """AC-2：策略审批写 `per_strategy[name]`，全局 `approved` 不受影响。"""
    ids = _three(reg_dir)
    reg.approve(ids["a"])
    result = reg.approve(ids["b"], strategy_id=S1)

    data = reg.load()
    assert data["approved"] == ids["a"], "全局指针不该被策略审批改动"
    assert data["per_strategy"] == {S1: ids["b"]}
    assert result == {"approved": ids["b"], "previous": None, "strategy": S1}
    # history 里那条策略记录必须带 strategy 键
    scoped = [i for i in data["history"] if i.get("strategy") == S1]
    assert len(scoped) == 1 and scoped[0]["to"] == ids["b"] and scoped[0]["from"] is None


def test_two_strategies_do_not_share_pointer(reg_dir):
    """AC-2/AC-11 的语义面：两个策略各走各的指针。"""
    ids = _three(reg_dir)
    reg.approve(ids["a"])  # 全局
    reg.approve(ids["b"], strategy_id=S1)
    reg.approve(ids["c"], strategy_id=S2)
    assert reg.load()["per_strategy"] == {S1: ids["b"], S2: ids["c"]}


# ─────────────────────────── AC-3 / AC-4 解析优先级与回落 ───────────────────────────
def test_resolve_prefers_strategy_pointer(reg_dir):
    """AC-3：带策略名 → 返回该策略指针的工件；不带 → 全局工件。"""
    ids = _three(reg_dir)
    reg.approve(ids["a"])
    reg.approve(ids["b"], strategy_id=S1)

    path, entry, reason = reg.resolve(strategy_id=S1)
    assert reason == "ok"
    assert entry["id"] == ids["b"]
    assert path == (reg_dir / "b.joblib").resolve()

    path2, entry2, reason2 = reg.resolve()
    assert reason2 == "ok"
    assert entry2["id"] == ids["a"]
    assert path2 == (reg_dir / "a.joblib").resolve()


def test_resolve_falls_back_to_global_when_strategy_unset(reg_dir):
    """AC-4：该实例没有覆盖 → 回落全局 `approved`，原因仍是 `ok`。"""
    ids = _three(reg_dir)
    reg.approve(ids["a"])
    reg.approve(ids["b"], strategy_id=S1)

    path, entry, reason = reg.resolve(strategy_id="没配置过的实例")
    assert reason == "ok"
    assert entry["id"] == ids["a"]
    assert path == (reg_dir / "a.joblib").resolve()


# ─────────────────────────── AC-5 审批面不放宽 ───────────────────────────
def test_resolve_rejects_unapproved_id_even_with_strategy(reg_dir):
    """AC-5：显式 `requested_id` 必须等于**生效指针**（策略指针优先）。"""
    ids = _three(reg_dir)
    reg.approve(ids["a"])
    reg.approve(ids["b"], strategy_id=S1)

    path, entry, reason = reg.resolve(ids["c"], strategy_id=S1)
    assert (path, entry) == (None, None)
    assert "未审批 id" in reason and ids["b"] in reason

    # 显式指定全局 approved，但该策略有自己的指针 → 也算越权（不能绕过策略指针）
    path2, entry2, reason2 = reg.resolve(ids["a"], strategy_id=S1)
    assert (path2, entry2) == (None, None)
    assert "未审批 id" in reason2


def test_resolve_allows_effective_pointer_explicitly(reg_dir):
    """AC-5 的反面：显式传「生效指针」本身仍然放行（运维演练路径）。"""
    ids = _three(reg_dir)
    reg.approve(ids["a"])
    reg.approve(ids["b"], strategy_id=S1)
    path, entry, reason = reg.resolve(ids["b"], strategy_id=S1)
    assert reason == "ok" and entry["id"] == ids["b"]


# ─────────────────────────── AC-6 未登记不可审批 ───────────────────────────
def test_approve_unregistered_id_raises_and_keeps_registry(reg_dir):
    """AC-6：未登记 id → `KeyError`，且注册表文件一个字节都不变。"""
    ids = _three(reg_dir)
    reg.approve(ids["a"])
    before = (reg_dir / reg.REGISTRY_NAME).read_bytes()

    with pytest.raises(KeyError, match="未登记"):
        reg.approve("sha256:deadbeef", strategy_id=S1)

    assert (reg_dir / reg.REGISTRY_NAME).read_bytes() == before, "校验失败不得落盘"
    assert reg.load()["per_strategy"] == {}


# ─────────────────────────── AC-7 按策略回滚只回该指针 ───────────────────────────
def test_rollback_strategy_restores_previous_pointer_and_keeps_global(reg_dir):
    """AC-7：S1 两次审批后回滚 → 回到上一次；全局指针始终不动。"""
    ids = _three(reg_dir)
    reg.approve(ids["a"])            # 全局
    reg.approve(ids["b"], strategy_id=S1)
    reg.approve(ids["c"], strategy_id=S1)

    result = reg.rollback(strategy_id=S1)
    assert result["approved"] == ids["b"] and result["strategy"] == S1
    data = reg.load()
    assert data["per_strategy"][S1] == ids["b"]
    assert data["approved"] == ids["a"], "全局指针不该被策略回滚改动"


def test_rollback_strategy_to_first_approval_clears_override(reg_dir):
    """AC-7 后半：再回滚一次 = 回到「无覆盖」，删键并回落全局。"""
    ids = _three(reg_dir)
    reg.approve(ids["a"])
    reg.approve(ids["b"], strategy_id=S1)
    reg.approve(ids["c"], strategy_id=S1)
    reg.rollback(strategy_id=S1)  # c → b

    result = reg.rollback(strategy_id=S1)  # b → 无覆盖
    assert result["cleared"] is True and result["approved"] is None
    assert S1 not in reg.load()["per_strategy"]

    # 覆盖消失后，该策略回落全局
    _, entry, reason = reg.resolve(strategy_id=S1)
    assert reason == "ok" and entry["id"] == ids["a"]

    # 再回滚就没有可推的了
    with pytest.raises(KeyError, match="没有与当前 策略"):
        reg.rollback(strategy_id=S1)


# ─────────────────────────── AC-8 作用域互不干扰 ───────────────────────────
def test_global_rollback_ignores_scoped_history(reg_dir):
    """AC-8：存在策略历史时，全局回滚仍按「最后一条 to == 当前 approved」推。"""
    ids = _three(reg_dir)
    reg.approve(ids["a"])            # 全局 from=None
    reg.approve(ids["b"])            # 全局 a→b
    reg.approve(ids["c"], strategy_id=S1)  # 策略：None→c（历史里在最后）

    result = reg.rollback()          # 全局：应回 a，而不是被策略记录干扰
    assert result["approved"] == ids["a"]
    data = reg.load()
    assert data["per_strategy"] == {S1: ids["c"]}, "策略指针不该被全局回滚改动"


# ─────────────────────────── AC-9 向后兼容 ───────────────────────────
def test_load_legacy_registry_without_per_strategy_key(reg_dir):
    """AC-9：旧结构（无 `per_strategy`）读进来补空表，解析行为不变。"""
    ids = _three(reg_dir)
    legit = {
        "version": 1,
        "approved": ids["a"],
        "entries": reg.load()["entries"],
        "history": [{"from": None, "to": ids["a"], "actor": "operator", "at": "2026-11-27T07:17:05"}],
    }
    (reg_dir / reg.REGISTRY_NAME).write_text(
        json.dumps(legit, ensure_ascii=False), encoding="utf-8"
    )

    data = reg.load()
    assert data["per_strategy"] == {}
    _, entry, reason = reg.resolve()
    assert reason == "ok" and entry["id"] == ids["a"]
    _, entry2, reason2 = reg.resolve(strategy_id=S1)
    assert reason2 == "ok" and entry2["id"] == ids["a"]


@pytest.mark.parametrize(
    "kind", ["not-a-dict", "empty", "non-str-value", "empty-value"]
)
def test_load_drops_dirty_per_strategy_entries(reg_dir, kind):
    """AC-9 的健壮面：手改坏的 `per_strategy` 不让加载期炸，脏条目被丢弃。"""
    aid = _three(reg_dir)["a"]
    dirty = {
        "not-a-dict": "not-a-dict",
        "empty": {},
        "non-str-value": {"坏键": 123},
        "empty-value": {"": aid},
    }[kind]
    payload = {
        "version": 1,
        "approved": aid,
        "per_strategy": dirty,
        "entries": reg.load()["entries"],
        "history": [],
    }
    (reg_dir / reg.REGISTRY_NAME).write_text(
        json.dumps(payload, ensure_ascii=False), encoding="utf-8"
    )

    data = reg.load()
    assert data["per_strategy"] == {}
    assert reg.resolve()[2] == "ok"


def test_sanitize_per_strategy_rejects_non_str_key_and_value():
    """AC-9 的纯函数面：非 str 键/值、空键、空值一律丢（JSON 表达不了的那几种）。"""
    assert reg._sanitize_per_strategy({1: "x", "ok": "y", "": "z", "k": 3, "e": ""}) == {
        "ok": "y"
    }
    assert reg._sanitize_per_strategy(None) == {}
    assert reg._sanitize_per_strategy(["a"]) == {}


# ─────────────────────────── AC-11 并发写仍互斥 ───────────────────────────
def test_concurrent_scoped_approvals_keep_both_pointers(reg_dir):
    """AC-11：两个策略并发审批，两条指针都要留下（锁没被绕过）。"""
    ids = _three(reg_dir)
    reg.approve(ids["a"])

    errors = []

    def worker(name, aid):
        try:
            reg.approve(aid, strategy_id=name, timeout=10.0)
        except Exception as exc:  # noqa: BLE001 - 线程里记录后统一断言
            errors.append(exc)

    threads = [
        threading.Thread(target=worker, args=(S1, ids["b"])),
        threading.Thread(target=worker, args=(S2, ids["c"])),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors, f"并发审批不应报错: {errors}"
    assert reg.load()["per_strategy"] == {S1: ids["b"], S2: ids["c"]}

# ─────────────────────────── AC-10 策略侧真的传了身份 ───────────────────────────
def test_on_init_passes_strategy_name_to_resolve(monkeypatch):
    """AC-10：`on_init` 必须带 `strategy_id=self.name`，否则 per-strategy 永远不生效。"""
    import modules.strategy.strategies.etf.bottom_strategy as bs

    captured = {}

    def fake_resolve(requested=None, base=None, allow_unapproved=False, strategy_id=None):
        captured["requested"] = requested
        captured["strategy_id"] = strategy_id
        return None, None, "no-registry"

    monkeypatch.setattr(bs.model_registry, "resolve", fake_resolve)
    monkeypatch.setattr(bs.LightGBMBottomStrategy, "_find_latest_model", lambda self: "")

    strat = bs.LightGBMBottomStrategy(name=S1, parameters={})
    strat.on_init()

    assert captured["strategy_id"] == S1, "策略侧没有把自己的实例名传给注册表"
    assert captured["requested"] is None


def test_on_init_still_honours_explicit_model_id(monkeypatch):
    """AC-10 补充：显式 `model_id` 仍照传（身份与显式 id 不冲突）。"""
    import modules.strategy.strategies.etf.bottom_strategy as bs

    captured = {}

    def fake_resolve(requested=None, base=None, allow_unapproved=False, strategy_id=None):
        captured["requested"] = requested
        captured["strategy_id"] = strategy_id
        return None, None, "no-registry"

    monkeypatch.setattr(bs.model_registry, "resolve", fake_resolve)
    monkeypatch.setattr(bs.LightGBMBottomStrategy, "_find_latest_model", lambda self: "")

    strat = bs.LightGBMBottomStrategy(name=S2, parameters={"model_id": "sha256:abc"})
    strat.on_init()

    assert captured == {"requested": "sha256:abc", "strategy_id": S2}


# ─────────────────────────── CLI：--strategy 作用域 ───────────────────────────
def _load_cli():
    import importlib.util
    import sys

    path = Path(__file__).resolve().parents[3] / "scripts" / "ops" / "model_registry.py"
    spec = importlib.util.spec_from_file_location("ops_model_registry_t461", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture()
def cli(reg_dir, monkeypatch):
    """CLI 与注册表指向同一临时目录。"""
    module = _load_cli()
    monkeypatch.setattr(module.reg, "model_dir", lambda: reg_dir)
    monkeypatch.setattr(
        module.reg, "registry_path", lambda base=None: Path(base or reg_dir) / reg.REGISTRY_NAME
    )
    return module


def test_cli_approve_with_strategy_writes_scoped_pointer(cli, reg_dir, monkeypatch, capsys):
    """AC-2/AC-10（CLI 面）：`--approve ID --strategy NAME` 只动该策略指针。"""
    import sys

    ids = _three(reg_dir)
    reg.approve(ids["a"])
    monkeypatch.setattr(
        sys, "argv", ["model_registry.py", "--approve", ids["b"], "--strategy", S1]
    )
    assert cli.main() == 0

    out = capsys.readouterr().out
    assert f"策略 {S1} approved" in out
    data = reg.load()
    assert data["approved"] == ids["a"] and data["per_strategy"] == {S1: ids["b"]}


def test_cli_rollback_with_strategy_only_rolls_that_pointer(cli, reg_dir, monkeypatch):
    """AC-7（CLI 面）：`--rollback --strategy NAME` 回该指针。"""
    import sys

    ids = _three(reg_dir)
    reg.approve(ids["a"])
    reg.approve(ids["b"], strategy_id=S1)
    reg.approve(ids["c"], strategy_id=S1)
    monkeypatch.setattr(sys, "argv", ["model_registry.py", "--rollback", "--strategy", S1])
    assert cli.main() == 0

    data = reg.load()
    assert data["per_strategy"][S1] == ids["b"] and data["approved"] == ids["a"]


def test_cli_list_marks_scoped_pointer_and_prints_table(cli, reg_dir, monkeypatch, capsys):
    """AC-2（CLI 展示面）：`--list --strategy` 用生效指针打星，并打印覆盖表。"""
    import sys

    ids = _three(reg_dir)
    reg.approve(ids["a"])
    reg.approve(ids["b"], strategy_id=S1)
    monkeypatch.setattr(sys, "argv", ["model_registry.py", "--list", "--strategy", S1])
    assert cli.main() == 0

    out = capsys.readouterr().out
    assert f"生效指针（策略 {S1}）：{ids['b']}（来源：strategy）" in out
    assert f"* {ids['b']}" in out
    assert f"  {ids['a']}" in out
    assert f"per_strategy 覆盖：1 条" in out
    assert f"  - {S1} → {ids['b']}" in out
def test_global_rollback_ignores_scoped_record_with_same_to(reg_dir):
    """AC-8 的强形式：策略记录 `to` 恰等于当前全局 approved 时，全局回滚不能被它带偏。

    构造：全局 a → 全局 b → 策略 S1 也审批到 b（`to==b`，`from=None`）。
    不区分作用域的实现在反向扫描时先命中这条策略记录，会误判「上一个 approved 是 None」
    而抛错；正确实现跳过它，回到 a。
    """
    ids = _three(reg_dir)
    reg.approve(ids["a"])
    reg.approve(ids["b"])
    reg.approve(ids["b"], strategy_id=S1)  # to == 当前全局 approved

    result = reg.rollback()  # 全局：应回 a
    assert result["approved"] == ids["a"]
    data = reg.load()
    assert data["per_strategy"] == {S1: ids["b"]}, "策略指针不该被全局回滚改动"
# ───────────────── AC-15 fail-closed：两条守卫必须有用例钉住 ─────────────────
def test_resolve_rejects_explicit_id_when_no_approved(reg_dir):
    """AC-15a：注册表有工件但**无 approved** 时，显式 id 也必须被拒绝。

    变异（删掉守卫里的 `approved and`）会让这里静默放行——评审 N2 变异正是
    25+24 全绿，故本用例专门钉住它。
    """
    ids = _three(reg_dir)  # 只登记，不审批
    path, entry, reason = reg.resolve(ids["a"])

    assert path is None and entry is None
    assert "未审批 id" in reason, reason


def test_resolve_rejects_dangling_strategy_pointer(reg_dir):
    """AC-15b：策略指针指向注册表里不存在的 id 时必须拒绝（不得回落全局）。

    变异（指针条目缺失时回落全局）会让这里返回全局工件——评审 N4 变异 25+24 全绿。
    """
    ids = _three(reg_dir)
    reg.approve(ids["a"])  # 全局有 approved
    data = reg.load()
    data["per_strategy"] = {S1: "sha256:deadbeefdead"}
    reg.save(data)

    path, entry, reason = reg.resolve(strategy_id=S1)

    assert path is None and entry is None
    assert "注册表无此 id" in reason, reason


# ───────── AC-8 反方向：策略回滚不得被全局记录带偏（评审 N3 缺口） ─────────
def test_scoped_rollback_ignores_global_record_with_same_to(reg_dir):
    """AC-8 的另一半：策略回滚只认本策略的记录。

    构造：全局 a → S1 b → S1 c → 全局 d → 全局 c（此时存在一条全局记录 `to == c`
    恰等于策略当前指针）。若 `_same_scope` 也接受 `strategy=None`，反扫会先命中
    这条全局记录，把策略指针错回到 d。
    """
    ids = {}
    for key, payload in (("a", b"AAA"), ("b", b"BBB"), ("c", b"CCC"), ("d", b"DDD")):
        ids[key] = reg.record(_artifact(reg_dir, f"{key}.joblib", payload))["id"]

    reg.approve(ids["a"])              # 全局 a
    reg.approve(ids["b"], strategy_id=S1)   # S1 b
    reg.approve(ids["c"], strategy_id=S1)   # S1 c
    reg.approve(ids["d"])              # 全局 d
    reg.approve(ids["c"])              # 全局 c：留下 to==c 的全局记录

    result = reg.rollback(strategy_id=S1)

    assert result["approved"] == ids["b"], "策略回滚被全局记录带偏了"
    data = reg.load()
    assert data["per_strategy"][S1] == ids["b"]
    assert data["approved"] == ids["c"], "全局 approved 不该被策略回滚改动"