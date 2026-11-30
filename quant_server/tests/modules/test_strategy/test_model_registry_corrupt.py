# -*- coding: utf-8 -*-
"""注册表坏档的 fail-closed 行为（T4-6.4.4）。

背景：`load()` 在坏档时返回空结构（只读容忍），但 `record/approve/rollback` 是
「读全表 → 改 → 整表覆盖写」，沿用空表会把 entries/history/approved 一次性抹掉
（取证探针：2 条旧条目全丢，日志只有一行 WARNING）。

本文件锁三件事：
1. 写入方在坏档时必须抛 `RegistryCorrupt` 且**不碰原文件**；
2. 只读方（`load`/`resolve`/`get`）行为不变；
3. 恢复路径只有人工 `quarantine()`（改名保留，不删除、不覆盖）。
"""

import json
import logging
from datetime import datetime
from pathlib import Path

import pytest

from modules.strategy.services import model_registry as reg

CORRUPT_TEXT = '{"version": 1, "approved": "sha256:deadbee'  # 截断的 JSON


def _seed(base, n=2):
    """在临时目录里造 n 条已登记工件，返回 (before_json, ids)。"""
    ids = []
    for idx in range(n):
        art = base / f"art{idx}.joblib"
        art.write_bytes(f"artifact-{idx}".encode())
        ids.append(reg.record(art, {"label": f"v{idx}"}, base=base)["id"])
    path = reg.registry_path(base)
    return json.loads(path.read_text(encoding="utf-8")), ids


def _corrupt(base):
    path = reg.registry_path(base)
    path.write_text(CORRUPT_TEXT, encoding="utf-8")
    return path


def _read_bytes(path):
    return path.read_bytes()


# ------------------------------------------------------- 写入方：fail-closed
def test_record_refuses_corrupt_registry_and_leaves_file_untouched(tmp_path):
    """AC-1/AC-2：坏档时 record 抛 RegistryCorrupt，文件字节不变、不留 tmp。"""
    _seed(tmp_path)
    path = _corrupt(tmp_path)
    before = _read_bytes(path)

    art = tmp_path / "new.joblib"
    art.write_bytes(b"artifact-new")
    with pytest.raises(reg.RegistryCorrupt) as ei:
        reg.record(art, {"label": "new"}, base=tmp_path)

    assert ei.value.path == path
    assert str(path) in str(ei.value)
    assert _read_bytes(path) == before, "坏档被覆盖了 —— 这正是本 REQ 要禁止的数据丢失"
    assert not path.with_suffix(".json.tmp").exists(), "失败路径不应留下临时文件"


def test_approve_refuses_corrupt_registry(tmp_path):
    """AC-3：approve 在坏档时同样 fail-closed，文件不变。"""
    _, ids = _seed(tmp_path)
    path = _corrupt(tmp_path)
    before = _read_bytes(path)

    with pytest.raises(reg.RegistryCorrupt):
        reg.approve(ids[0], base=tmp_path)

    assert _read_bytes(path) == before


def test_rollback_refuses_corrupt_registry(tmp_path):
    """AC-3：rollback 在坏档时同样 fail-closed，文件不变。"""
    _, ids = _seed(tmp_path)
    reg.approve(ids[0], base=tmp_path)
    reg.approve(ids[1], base=tmp_path)
    path = _corrupt(tmp_path)
    before = _read_bytes(path)

    with pytest.raises(reg.RegistryCorrupt):
        reg.rollback(base=tmp_path)

    assert _read_bytes(path) == before


def test_corrupt_reason_carries_path_and_cause(tmp_path):
    """AC-1：异常必须带路径与底层原因（训练侧日志要能直接看懂）。"""
    path = _corrupt(tmp_path)

    with pytest.raises(reg.RegistryCorrupt) as ei:
        reg.load_for_write(base=tmp_path)

    assert ei.value.path == path
    assert "JSONDecodeError" in ei.value.reason
    assert isinstance(ei.value, RuntimeError)


@pytest.mark.parametrize(
    "payload, needle",
    [
        ("[]", "顶层不是对象"),
        ('{"version": 1, "entries": []}', "entries 不是对象"),
        ('{"version": 1}', "entries 不是对象"),
    ],
)
def test_structure_invalid_is_corrupt_not_empty(tmp_path, payload, needle):
    """结构非法（非对象 / entries 非对象 / 缺 entries）也算坏档，不许当空表。"""
    path = reg.registry_path(tmp_path)
    path.write_text(payload, encoding="utf-8")

    with pytest.raises(reg.RegistryCorrupt) as ei:
        reg.load_for_write(base=tmp_path)

    assert needle in ei.value.reason


def test_missing_registry_is_not_corrupt(tmp_path):
    """首次使用（文件不存在）是正常状态：写入方可以照常建表。"""
    assert reg.load_for_write(base=tmp_path)["entries"] == {}

    art = tmp_path / "a.joblib"
    art.write_bytes(b"artifact")
    entry = reg.record(art, base=tmp_path)
    assert reg.load(base=tmp_path)["entries"][entry["id"]]["file"] == "a.joblib"


def test_read_failure_is_corrupt_not_empty(tmp_path):
    """AC-1 附带：**读失败**（OSError 分支）也必须 fail-closed，不许当空表。

    本 REQ 的原始缺陷有两类来源：JSON 被写坏、以及读不出来（权限/目录/磁盘）。
    此前 15 条用例只覆盖了「内容坏」，「读失败」分支零用例——删掉它也不会变红
    （T4-6.4.4 评审变异 C 存活）。这里用「注册表路径是个目录」造真实 `PermissionError`
    （`read_text` 对目录抛 `IsADirectoryError`/`PermissionError`，都属 `OSError`）。
    """
    path = reg.registry_path(tmp_path)
    path.mkdir()

    with pytest.raises(reg.RegistryCorrupt) as ei:
        reg.load_for_write(base=tmp_path)

    assert ei.value.path == path
    assert path.is_dir(), "读失败不该顺手删掉占位目录"

    art = tmp_path / "b.joblib"
    art.write_bytes(b"artifact")
    with pytest.raises(reg.RegistryCorrupt):
        reg.record(art, base=tmp_path)
    assert path.is_dir() and not path.with_suffix(".json.tmp").exists()


@pytest.mark.parametrize(
    "payload, needle",
    [
        ('{"version": 1, "entries": {"a": "not-an-object"}}', "不是对象"),
        ('{"version": 1, "entries": {}, "history": "oops"}', "history 不是数组"),
        ('{"version": 1, "entries": {}, "approved": ["x"]}', "approved 不是字符串"),
    ],
)
def test_field_type_dirt_is_corrupt(tmp_path, payload, needle):
    """AC-1 附带：能解析但字段类型脏也算坏档（否则 rollback/approve 抛 AttributeError）。

    评审 S5 实测：`history` 为 str 时 `rollback` → `AttributeError: 'str' object has no
    attribute 'get'`；`approved` 为 list 时 → `TypeError: unhashable`。这些不是
    `RegistryCorrupt`，CLI 会 exit 1 打 traceback，运维看不出「下一步做什么」。
    """
    path = reg.registry_path(tmp_path)
    path.write_text(payload, encoding="utf-8")
    before = _read_bytes(path)

    with pytest.raises(reg.RegistryCorrupt) as ei:
        reg.load_for_write(base=tmp_path)

    assert needle in ei.value.reason
    assert _read_bytes(path) == before
    # 只读方仍容忍（审计/--list 不崩）
    assert reg.load(base=tmp_path)["entries"] == {}


# ------------------------------------------------------- 只读方：容忍不变
def test_load_still_tolerates_corrupt_registry(tmp_path, caplog):
    """AC-4：load 仍返回空结构且不抛（审计 / CLI --list 依赖这条）。"""
    _corrupt(tmp_path)

    with caplog.at_level(logging.WARNING, logger=reg.logger.name):
        data = reg.load(base=tmp_path)

    assert data["entries"] == {} and data["approved"] is None
    assert data["per_strategy"] == {} and data["history"] == []
    assert any("写入方会拒绝覆盖" in rec.getMessage() for rec in caplog.records)


def test_resolve_on_corrupt_registry_reports_not_approved(tmp_path):
    """AC-4 附带：坏档时 resolve 仍走「未审批」而非抛异常（实盘 fail-closed 语义不变）。"""
    _corrupt(tmp_path)

    path, entry, reason = reg.resolve(base=tmp_path)

    assert (path, entry) == (None, None)
    assert "未审批" in reason


# --------------------------------------------------------------- quarantine
def test_quarantine_renames_and_preserves_bytes(tmp_path):
    """AC-5：隔离＝改名保留；内容逐字节一致、原路径空出。"""
    path = _corrupt(tmp_path)
    before = _read_bytes(path)

    target = reg.quarantine(base=tmp_path)

    assert not path.exists()
    assert target.parent == path.parent
    assert target.name.startswith(path.name + reg.CORRUPT_SUFFIX)
    assert _read_bytes(target) == before


def test_record_succeeds_after_quarantine(tmp_path):
    """AC-6：隔离后可在空表上重建，且新表只有本次登记。"""
    _seed(tmp_path, n=3)
    _corrupt(tmp_path)
    reg.quarantine(base=tmp_path)

    art = tmp_path / "fresh.joblib"
    art.write_bytes(b"artifact-fresh")
    entry = reg.record(art, {"label": "fresh"}, base=tmp_path)

    data = reg.load(base=tmp_path)
    assert list(data["entries"]) == [entry["id"]]
    assert data["history"] == [] and data["approved"] is None


def test_quarantine_avoids_existing_target_by_sequence(tmp_path):
    """AC-7：同名隔离文件已存在时按序号避让（`-2`），两份文件都不动（不覆盖）。

    T4-6.4.7 语义升级：此用例原名 `test_quarantine_refuses_existing_target`，断言「同秒第二次
    隔离必须报错」。实际上「拒绝覆盖」与「必须失败」不是一回事——时间戳只到秒，救援路径上让
    运维干等一秒是多余摩擦；改为序号避让后仍满足「永不覆盖」，且同秒多次隔离都能落地。
    「序号全占满时仍然拒绝」由 `test_model_registry_quarantine.py::
    test_sequence_exhausted_raises_and_keeps_everything` 锁住。
    """
    path = _corrupt(tmp_path)
    before = _read_bytes(path)

    stamp = datetime(2026, 11, 30, 2, 45, 0)
    existing = path.with_name(f"{path.name}{reg.CORRUPT_SUFFIX}20261130-024500")
    existing.write_text("older corrupt copy", encoding="utf-8")
    kept = _read_bytes(existing)

    target = reg.quarantine(base=tmp_path, now=stamp)

    assert target.name == f"{path.name}{reg.CORRUPT_SUFFIX}20261130-024500-2"
    assert _read_bytes(target) == before
    assert _read_bytes(existing) == kept
    assert not path.exists()


def test_quarantine_refuses_missing_registry(tmp_path):
    """AC-7 附带：没有注册表时不许「隔离」，避免误建空备份。"""
    with pytest.raises(reg.RegistryCorrupt) as ei:
        reg.quarantine(base=tmp_path)

    assert "注册表不存在" in ei.value.reason
    assert list(tmp_path.glob("*")) == []


def test_quarantine_warns_when_registry_is_readable(tmp_path, caplog):
    """AC-7 附带：对**完好档**隔离不禁止（人可能要先挪走），但必须留一条 WARNING。

    评审 S6 实测：误操作 `--quarantine` 会把好档改名成 `.corrupt-*`、注册表瞬间变空
    （数据没丢，恢复靠人工改名）。加告警把「静默成功」变成「看得见的误操作」。
    """
    _seed(tmp_path)
    before = _read_bytes(reg.registry_path(tmp_path))

    with caplog.at_level(logging.WARNING, logger=reg.logger.name):
        target = reg.quarantine(base=tmp_path)

    assert _read_bytes(target) == before
    assert any("当前可正常解析" in rec.getMessage() for rec in caplog.records)


# ------------------------------------------- BOM 档（T4-6.4.8：BOM 透明）
def _add_bom(path: Path) -> bytes:
    """把现有档案改写成「BOM + 原字节」，返回写入的字节。"""
    raw = path.read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf"), "前置条件：原档不应带 BOM"
    payload = b"\xef\xbb\xbf" + raw
    path.write_bytes(payload)
    return payload


def test_bom_prefixed_registry_loads(tmp_path):
    """AC-1：BOM + 合法 JSON 不再是坏档——写入方能读到 2 条。

    旧实现用 `encoding="utf-8"` 读，首个字符是 U+FEFF → `JSONDecodeError:
    Unexpected UTF-8 BOM` → `RegistryCorrupt`，内容完好的档只能人工隔离。
    """
    _seed(tmp_path)
    path = reg.registry_path(tmp_path)
    _add_bom(path)

    data = reg.load_for_write(base=tmp_path)

    assert len(data["entries"]) == 2, "BOM 档被当成空表/坏档"


def test_record_writes_into_bom_prefixed_registry(tmp_path):
    """AC-2：三个写入口都经同一读入口——record 应成功且不动原有条目。"""
    _, ids = _seed(tmp_path)
    path = reg.registry_path(tmp_path)
    _add_bom(path)
    art = tmp_path / "bom-new.joblib"
    art.write_bytes(b"artifact-bom-new")

    entry = reg.record(art, {"label": "bom-new"}, base=tmp_path)

    after = json.loads(path.read_text(encoding="utf-8-sig"))
    assert set(ids) <= set(after["entries"]), "原有条目被覆盖"
    assert len(after["entries"]) == 3
    assert entry["id"] in after["entries"]


def test_write_strips_bom_from_file(tmp_path):
    """AC-3：写路径固定 `utf-8`，BOM 不传播（否则每次写都把 BOM 往后带）。"""
    _seed(tmp_path)
    path = reg.registry_path(tmp_path)
    _add_bom(path)
    art = tmp_path / "strip.joblib"
    art.write_bytes(b"artifact-strip")

    reg.record(art, {"label": "strip"}, base=tmp_path)

    assert not path.read_bytes().startswith(b"\xef\xbb\xbf"), "写回仍带 BOM"


def test_load_and_load_for_write_agree_on_bom(tmp_path):
    """AC-4：只读方（load）与写入方（load_for_write）对同一 BOM 档给出相同结果。"""
    plain = tmp_path / "plain"
    plain.mkdir()
    _seed(plain)
    raw = reg.registry_path(plain).read_bytes()

    bom_dir = tmp_path / "bom"
    bom_dir.mkdir()
    reg.registry_path(bom_dir).write_bytes(b"\xef\xbb\xbf" + raw)

    assert reg.load(base=bom_dir) == reg.load_for_write(base=bom_dir)
    assert reg.load(base=bom_dir) == reg.load(base=plain)


def test_bom_with_truncated_json_is_still_corrupt(tmp_path):
    """AC-5：BOM 不足以让截断 JSON 变合法——仍 fail-closed、字节不变。"""
    path = reg.registry_path(tmp_path)
    path.write_bytes(b"\xef\xbb\xbf" + CORRUPT_TEXT.encode("utf-8"))
    before = _read_bytes(path)

    with pytest.raises(reg.RegistryCorrupt) as ei:
        reg.load_for_write(base=tmp_path)

    assert "JSONDecodeError" in ei.value.reason
    assert _read_bytes(path) == before
    assert not path.with_suffix(".json.tmp").exists()


def test_bom_with_invalid_utf8_is_still_corrupt(tmp_path):
    """AC-6：换编码不得吞掉解码错——`BOM + 0xFF` 仍是坏档。"""
    path = reg.registry_path(tmp_path)
    path.write_bytes(b"\xef\xbb\xbf\xff{")
    before = _read_bytes(path)

    with pytest.raises(reg.RegistryCorrupt) as ei:
        reg.load_for_write(base=tmp_path)

    assert "UnicodeDecodeError" in ei.value.reason
    assert _read_bytes(path) == before
    assert not path.with_suffix(".json.tmp").exists()


def test_double_bom_is_still_corrupt(tmp_path):
    """S9(a)：`utf-8-sig` 只剥**一个** BOM——双 BOM 的档仍非法，不得被当合法档。

    这条锁的是「不许多剥」：有人在读入口写 `lstrip("\\ufeff")`（剥任意多个）时，
    双 BOM 档会被当成合法档放过去（评审自写变异 R1 正是这样存活的）。
    """
    _seed(tmp_path)
    path = reg.registry_path(tmp_path)
    raw = path.read_bytes()
    path.write_bytes(b"\xef\xbb\xbf\xef\xbb\xbf" + raw)
    before = _read_bytes(path)

    with pytest.raises(reg.RegistryCorrupt) as ei:
        reg.load_for_write(base=tmp_path)

    assert "JSONDecodeError" in ei.value.reason
    assert _read_bytes(path) == before


def test_quarantine_of_bom_file_warns_it_was_readable(tmp_path, caplog):
    """S9(b)：BOM 档现在「可正常解析」，隔离它必须留 WARNING（与契约表一致）。

    修复前 BOM 档读不出 → 隔离时**不**告警；修复后若漏掉这条，运维会以为
    「本来就是个坏档」，看不出自己隔离了一个内容完好的档。
    """
    _seed(tmp_path)
    path = reg.registry_path(tmp_path)
    _add_bom(path)
    before = _read_bytes(path)

    with caplog.at_level(logging.WARNING, logger=reg.logger.name):
        target = reg.quarantine(base=tmp_path)

    assert _read_bytes(target) == before
    assert any("当前可正常解析" in rec.getMessage() for rec in caplog.records)


def test_approve_works_on_bom_prefixed_registry(tmp_path):
    """S9(c)：三个写入口共用读入口——`approve` 在 BOM 档上同样应成功。

    AC-2 只用 `record` 实证；`approve` 走的是 `load_for_write` + `save`，
    若将来某个入口单独退回 `load()`，这里会红。
    """
    _, ids = _seed(tmp_path)
    path = reg.registry_path(tmp_path)
    _add_bom(path)

    reg.approve(ids[0], base=tmp_path)

    data = json.loads(path.read_text(encoding="utf-8-sig"))
    assert data["approved"] == ids[0]
    assert not path.read_bytes().startswith(b"\xef\xbb\xbf"), "approve 写回仍带 BOM"


# ------------------------------------------------- 训练侧的处置与顺序（AC-11）
def _training_service_path():
    return (
        Path(reg.__file__).resolve().parents[1] / "services" / "training_service.py"
    )


def test_training_service_handles_corrupt_before_generic_exception():
    """AC-11：`RegistryCorrupt` 必须在「兜底 Exception」之前被捕获，且分支体只调用提示函数。

    顺序反了不会崩，但会把「数据问题」降级成一句笼统的
    `模型登记失败（工件已落盘，需手工 record）`，运维拿不到 `--quarantine` 这一步；
    用 AST 锁顺序（源码里两个 except 谁在前，是这条契约的唯一事实）。
    同一条契约还要求该分支**只**走 `log_registry_corrupt(...)`——否则把命令删成一句
    `logger.error("损坏")` 也不会让任何用例变红（T4-6.4.4 评审 M2 的变异 E）。
    """
    import ast

    source = _training_service_path().read_text(encoding="utf-8")
    tree = ast.parse(source)
    targets = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Try):
            continue
        calls_record = any(
            isinstance(sub, ast.Call)
            and isinstance(sub.func, ast.Attribute)
            and sub.func.attr == "record"
            for sub in ast.walk(node)
        )
        if not calls_record:
            continue
        handlers = []
        for handler in node.handlers:
            assert handler.type is not None, "不允许裸 except:（会吞掉一切）"
            seg = ast.get_source_segment(source, handler.type) or ""
            handlers.append((seg, handler))
        if any("RegistryCorrupt" in seg for seg, _ in handlers):
            targets.append(handlers)

    assert targets, "training_service 里没找到 record() 的 try/except"
    for handlers in targets:
        names = [seg for seg, _ in handlers]
        corrupt_at = next(i for i, s in enumerate(names) if "RegistryCorrupt" in s)
        generic_at = next((i for i, s in enumerate(names) if s.strip() == "Exception"), None)
        assert generic_at is not None, "找不到兜底 Exception 分支"
        assert corrupt_at < generic_at, (
            f"RegistryCorrupt 必须排在 Exception 之前，实际顺序: {names}"
        )
        body = handlers[corrupt_at][1].body
        assert len(body) == 1 and isinstance(body[0], ast.Expr), (
            f"RegistryCorrupt 分支体应只有一次调用，实际 {len(body)} 条语句"
        )
        call = body[0].value
        assert isinstance(call, ast.Call) and getattr(call.func, "id", "") == (
            "log_registry_corrupt"
        ), "RegistryCorrupt 分支必须调用 log_registry_corrupt()（文案有 caplog 锁）"
        # 实参也要锁：评审 N1 把 `log_registry_corrupt(_corrupt_exc, None)` 改出来时，
        # 日志照样有两条命令，但 `--record` 后面变成 None（不可复制）——35 passed 全绿。
        assert [getattr(arg, "id", "") for arg in call.args] == [
            "_corrupt_exc",
            "model_path",
        ], f"分支必须把真实路径传给提示函数，实际实参 {[ast.dump(a) for a in call.args]}"


def _flags(text: str) -> set[str]:
    """从提示文案里抽出命令行开关（`--quarantine` / `--record` …）。

    必须按「`--` 之后到空白」整词取：首版用 `"--record" in hint` 做子串断言，
    变异把 `--record` 改成 `--record-file` 时仍然命中（子串包含），M13 存活。
    注意：**只支持空格形式**（`--record <path>`）；若将来改成 argparse 的 `--record=<path>`，
    这里会退化成 `record=<path>` 而让用例误红（评审 S5 提示，当前文案是空格形式）。
    """
    out = set()
    for line in text.splitlines():
        for chunk in line.split("--")[1:]:
            token = chunk.split()[0] if chunk.split() else ""
            if token:
                out.add(token.strip("\"'"))
    return out


def test_corrupt_hint_logs_both_commands(caplog):
    """AC-11 后半：日志必须给出 `--quarantine` 与 `--record` 两条可复制命令。"""
    from modules.strategy.services.training_service import log_registry_corrupt

    model_path = Path("storage/models/etf_bottom_v6_20261130.joblib")
    with caplog.at_level(logging.ERROR):
        hint = log_registry_corrupt(reg.RegistryCorrupt(Path("x.json"), "boom"), model_path)

    assert {"quarantine", "record"} <= _flags(hint), f"提示里缺命令，实际 {_flags(hint)}"
    assert str(model_path) in hint
    messages = [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR]
    assert len(messages) == 1, f"应恰好一条 ERROR，实际 {len(messages)}"
    assert {"quarantine", "record"} <= _flags(messages[0])
    # 注意：Windows 上 str(Path) 用反斜杠，别把分隔符写死（首版写成 `storage/models/…` 直接红）
    assert str(model_path) in messages[0]
