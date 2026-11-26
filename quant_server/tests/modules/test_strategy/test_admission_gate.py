# quant_server/tests/modules/test_strategy/test_admission_gate.py
# -*- coding: utf-8 -*-
"""实盘准入门（T2-2 / 17 号 §1-2）单测。

覆盖：记录缺失/坏 JSON/缺项/①层判定 fail 或 na 无理由、执行方式优先级、
默认记录目录、模板故意不合格、``admission_outcome`` 三态矩阵，以及**真实调用
``start_strategy``** 时 enforce 拒绝、create 未被调用（行为测试，非源码文本断言）。
"""
import asyncio
import json
from pathlib import Path

import pytest

from modules.strategy.constants import ErrorCode, RunMode, StrategyLifecycleStatus
from modules.strategy.services import admission_gate as ag
from modules.strategy.services.execution_service import ExecutionService

STRATEGY_ID = "11111111-2222-3333-4444-555555555555"


def _valid_record(strategy_id: str = STRATEGY_ID) -> dict:
    return {
        "schema": ag.SCHEMA_VERSION,
        "strategy_id": strategy_id,
        "strategy_name": "跨市场动量避险轮动-实盘-2.0",
        "strategy_type": "cta",
        "position": "rotation",
        "declared_at": "2026-11-26",
        "reviewer": "strategy-reviewer 2026-11-26 有条件通过",
        "accuracy": {
            "window": {"start": "2021-01-04", "end": "2026-11-20"},
            "cost": {
                "commission": 0.00025,
                "slippage": 0.0002,
                "stamp_tax": 0.0005,
            },
            "stats": {"median": True, "lower_quartile": True, "worst": True},
            "near5y_reported": True,
            "no_cross_window_mix": True,
        },
        "gates": {
            "B1": {"verdict": "pass", "evidence": "滚动起始日下四分位年化 +14.2%"},
            "B2": {"verdict": "pass", "evidence": "最差起始日 MDD 24.8% ≤ 30%"},
            "B3": {"verdict": "pass", "evidence": "夏普 1.23 > 1.0"},
            "B4": {"verdict": "pass", "evidence": "大赢家占比 7.1% > 5%"},
            "B5": {"verdict": "na", "reason": "避险型上限 30%，本条按 ③ 层专项复核"},
        },
        "review": {
            "agent": "strategy-reviewer",
            "reviewed_at": "2026-11-26",
            "verdict": "conditional",
            "findings": 8,
            "blocking": 0,
            "disposition": "阻断 0 / 主要 3 / 次要 6 全部修复后复验全绿",
        },
    }


def _write(directory: Path, record: dict, name: str = f"{STRATEGY_ID}.json") -> Path:
    path = directory / name
    path.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
    return path


def test_missing_record_is_rejected(tmp_path):
    result = ag.check_admission(STRATEGY_ID, directory=tmp_path)
    assert result.ok is False
    assert any("准入记录不存在" in e for e in result.errors)


def test_valid_record_passes(tmp_path):
    _write(tmp_path, _valid_record())
    result = ag.check_admission(STRATEGY_ID, directory=tmp_path)
    assert result.ok is True, result.errors
    assert result.errors == []


def test_broken_json_is_reported(tmp_path):
    (tmp_path / f"{STRATEGY_ID}.json").write_text("{not json", encoding="utf-8")
    result = ag.check_admission(STRATEGY_ID, directory=tmp_path)
    assert result.ok is False
    assert any("不是合法 JSON" in e for e in result.errors)


def test_schema_and_strategy_id_mismatch(tmp_path):
    record = _valid_record()
    record["schema"] = 99
    record["strategy_id"] = "someone-else"
    _write(tmp_path, record)
    result = ag.check_admission(STRATEGY_ID, directory=tmp_path)
    assert result.ok is False
    assert any("schema 必须是" in e for e in result.errors)
    assert any("strategy_id 不匹配" in e for e in result.errors)


def test_gate_fail_blocks_and_na_needs_reason(tmp_path):
    record = _valid_record()
    record["gates"]["B2"] = {"verdict": "fail", "evidence": "最差起始日 MDD 41%"}
    record["gates"]["B5"] = {"verdict": "na"}
    _write(tmp_path, record)
    result = ag.check_admission(STRATEGY_ID, directory=tmp_path)
    assert result.ok is False
    assert any("B2 判定 fail" in e for e in result.errors)
    assert any("B5 判定 na 必须给出" in e for e in result.errors)


def test_pass_without_evidence_and_missing_gate(tmp_path):
    record = _valid_record()
    record["gates"]["B1"] = {"verdict": "pass"}
    del record["gates"]["B4"]
    _write(tmp_path, record)
    result = ag.check_admission(STRATEGY_ID, directory=tmp_path)
    assert result.ok is False
    assert any("B1 判定 pass 必须给出 evidence" in e for e in result.errors)
    assert any("①层缺 B4" in e for e in result.errors)


def test_accuracy_declaration_incomplete(tmp_path):
    record = _valid_record()
    record["accuracy"]["stats"]["worst"] = False
    record["accuracy"]["no_cross_window_mix"] = False
    del record["accuracy"]["cost"]["slippage"]
    _write(tmp_path, record)
    result = ag.check_admission(STRATEGY_ID, directory=tmp_path)
    assert result.ok is False
    assert any("缺统计量 worst" in e for e in result.errors)
    assert any("no_cross_window_mix" in e for e in result.errors)
    assert any("cost.slippage" in e for e in result.errors)


def test_missing_reviewer_and_bad_position(tmp_path):
    record = _valid_record()
    record["reviewer"] = ""
    record["position"] = "mystery"
    _write(tmp_path, record)
    result = ag.check_admission(STRATEGY_ID, directory=tmp_path)
    assert result.ok is False
    assert any("缺 reviewer" in e for e in result.errors)
    assert any("不在已知定位" in e for e in result.errors)


def test_unknown_db_strategy_type_is_allowed(tmp_path):
    """库内 type 是 cta/ml/dl/custom 这套枚举，不在 06 定位白名单里也应通过。"""
    record = _valid_record()
    record["strategy_type"] = "ml"
    _write(tmp_path, record)
    result = ag.check_admission(STRATEGY_ID, strategy_type="ml", directory=tmp_path)
    assert result.ok is True, result.errors


def test_strategy_type_mismatch_only_warns(tmp_path):
    _write(tmp_path, _valid_record())
    result = ag.check_admission(STRATEGY_ID, strategy_type="ml", directory=tmp_path)
    assert result.ok is True
    assert result.warnings and "不一致" in result.warnings[0]


@pytest.mark.parametrize(
    ("env", "force", "expected"),
    [
        (None, False, "warn"),
        ("enforce", False, "enforce"),
        ("enforce", True, "warn"),
        ("ENFORCE", False, "enforce"),
        ("nonsense", False, "warn"),
        ("off", False, "off"),
    ],
)
def test_enforcement_mode(monkeypatch, env, force, expected):
    if env is None:
        monkeypatch.delenv("ADMISSION_ENFORCEMENT", raising=False)
    else:
        monkeypatch.setenv("ADMISSION_ENFORCEMENT", env)
    assert ag.enforcement_mode(force) == expected


def test_default_records_dir(monkeypatch):
    monkeypatch.delenv("ADMISSION_RECORDS_DIR", raising=False)
    path = ag.records_dir()
    assert path.name == "准入记录"
    assert path.parent.name == "00-核心策略体系"
    assert path.parent.parent.name == "docs"


def test_template_is_intentionally_invalid(tmp_path):
    template = ag.render_template(
        STRATEGY_ID, "某策略", "attack", "2026-11-26", strategy_type="cta"
    )
    _write(tmp_path, template)
    result = ag.check_admission(STRATEGY_ID, directory=tmp_path)
    assert result.ok is False
    joined = "".join(result.errors)
    assert all(gate in joined for gate in ag.ADMISSION_GATES)
    assert "review.verdict" in joined  # 复审结论仍是 pending
    assert len(result.errors) >= 5


# ---------------- 独立复审记录进闸门（T2-4） ----------------

def test_missing_review_is_rejected(tmp_path):
    record = _valid_record()
    record.pop("review")
    _write(tmp_path, record)
    result = ag.check_admission(STRATEGY_ID, directory=tmp_path)
    assert result.ok is False
    assert "缺少对象字段 'review'（独立复审记录，T2-4）" in result.errors


def test_empty_review_object_is_rejected(tmp_path):
    """``review={}`` 曾被真值判定整体跳过（评审 B1：必填形同虚设）。"""
    record = _valid_record()
    record["review"] = {}
    _write(tmp_path, record)
    result = ag.check_admission(STRATEGY_ID, directory=tmp_path)
    assert result.ok is False
    joined = "".join(result.errors)
    assert "review.agent" in joined
    assert "review.reviewed_at" in joined
    assert "review.verdict" in joined


def test_empty_gates_and_accuracy_are_rejected(tmp_path):
    """同类 truthiness 漏洞：空对象不得让 B1–B5 / 〇层口径整体跳过。"""
    for key in ("gates", "accuracy"):
        # 空对象
        record = _valid_record()
        record[key] = {}
        _write(tmp_path, record)
        result = ag.check_admission(STRATEGY_ID, directory=tmp_path)
        assert result.ok is False, key
        assert result.errors, key
        # 非对象（数字/字符串）也必须显式判死，而不是被真值判定静默跳过
        record[key] = "x"
        _write(tmp_path, record)
        result = ag.check_admission(STRATEGY_ID, directory=tmp_path)
        assert result.ok is False, key
        assert any(f"缺少对象字段 '{key}'" in e for e in result.errors), key


def test_review_fail_verdict_blocks_live(tmp_path):
    record = _valid_record()
    record["review"]["verdict"] = "fail"
    _write(tmp_path, record)
    result = ag.check_admission(STRATEGY_ID, directory=tmp_path)
    assert result.ok is False
    assert any("复审未通过" in e for e in result.errors)


def test_review_conditional_requires_disposition(tmp_path):
    record = _valid_record()
    record["review"]["disposition"] = "   "
    _write(tmp_path, record)
    result = ag.check_admission(STRATEGY_ID, directory=tmp_path)
    assert result.ok is False
    assert any("disposition" in e for e in result.errors)


@pytest.mark.parametrize("blocking", [1, 2, True])
def test_review_blocking_items_block_live(tmp_path, blocking):
    record = _valid_record()
    record["review"]["blocking"] = blocking
    _write(tmp_path, record)
    result = ag.check_admission(STRATEGY_ID, directory=tmp_path)
    assert result.ok is False
    assert any("blocking" in e for e in result.errors)


@pytest.mark.parametrize("findings", [-1, 1.5, "3"])
def test_review_findings_must_be_non_negative_int(tmp_path, findings):
    record = _valid_record()
    record["review"]["findings"] = findings
    _write(tmp_path, record)
    result = ag.check_admission(STRATEGY_ID, directory=tmp_path)
    assert result.ok is False
    assert any("findings" in e for e in result.errors)


@pytest.mark.parametrize(
    "reviewed_at", ["2026/11/26", "20261126", "2026-W48-3", "2026-13-01"]
)
def test_review_bad_date_is_rejected(tmp_path, reviewed_at):
    record = _valid_record()
    record["review"]["reviewed_at"] = reviewed_at
    _write(tmp_path, record)
    result = ag.check_admission(STRATEGY_ID, directory=tmp_path)
    assert result.ok is False
    assert any("reviewed_at" in e for e in result.errors)


def test_review_unknown_verdict_is_rejected(tmp_path):
    record = _valid_record()
    record["review"]["verdict"] = "pending"
    _write(tmp_path, record)
    result = ag.check_admission(STRATEGY_ID, directory=tmp_path)
    assert result.ok is False
    assert any("review.verdict" in e for e in result.errors)


def test_review_agent_placeholder_is_rejected(tmp_path):
    """模板骨架的 agent 原样保留 + verdict 改成 pass，不能过关（评审 M1）。"""
    for agent in ("TODO 独立复审（strategy-reviewer）", "（TODO）", "待填"):
        record = _valid_record()
        record["review"]["agent"] = agent
        _write(tmp_path, record)
        result = ag.check_admission(STRATEGY_ID, directory=tmp_path)
        assert result.ok is False, agent
        assert any("review.agent" in e for e in result.errors), agent


def test_reviewer_placeholder_forms_are_rejected(tmp_path):
    for reviewer in ("TODO 申报人", "（TODO）", "待填 TODO", "占位", "  ToDo "):
        record = _valid_record()
        record["reviewer"] = reviewer
        _write(tmp_path, record)
        result = ag.check_admission(STRATEGY_ID, directory=tmp_path)
        assert result.ok is False, reviewer
        assert any("reviewer" in e for e in result.errors), reviewer


def test_review_report_must_be_file_inside_repo(tmp_path):
    """report 必须是**仓库内的真实文件**：不存在 / 目录 / 仓外 → 判死（评审 S4）。"""
    record = _valid_record()
    record["review"]["report"] = ""
    _write(tmp_path, record)
    result = ag.check_admission(STRATEGY_ID, directory=tmp_path)
    assert result.ok is False
    assert any("review.report" in e for e in result.errors)

    record = _valid_record()
    record["review"]["report"] = str(tmp_path / "外部报告.md")
    (tmp_path / "外部报告.md").write_text("# x\n", encoding="utf-8")
    _write(tmp_path, record)
    result = ag.check_admission(STRATEGY_ID, directory=tmp_path)
    assert result.ok is False
    assert any("必须位于仓库内" in e for e in result.errors)

    record["review"]["report"] = "docs"
    _write(tmp_path, record)
    result = ag.check_admission(STRATEGY_ID, directory=tmp_path)
    assert result.ok is False
    assert any("不是文件" in e for e in result.errors)


def test_review_report_anchor_is_repo_root_not_cwd(tmp_path):
    """相对路径锚在仓库根：``AGENTS.md`` 命中，``config.yaml``（只在 quant_server 下）不命中。"""
    record = _valid_record()
    record["review"]["report"] = "AGENTS.md"
    _write(tmp_path, record)
    assert ag.check_admission(STRATEGY_ID, directory=tmp_path).ok is True

    record["review"]["report"] = "config.yaml"
    _write(tmp_path, record)
    result = ag.check_admission(STRATEGY_ID, directory=tmp_path)
    assert result.ok is False
    assert any("report" in e for e in result.errors)


# ---------------- admission_outcome：启动路径唯一判定点 ----------------

def _result(ok: bool, errors=None):
    return ag.AdmissionResult(
        strategy_id=STRATEGY_ID,
        path=Path("x"),
        ok=ok,
        errors=list(errors or []),
        warnings=["w"],
    )


@pytest.mark.parametrize(
    ("env", "force", "ok", "expected_action"),
    [
        ("enforce", False, False, "block"),
        ("enforce", True, False, "warn"),
        ("warn", False, False, "warn"),
        ("off", False, False, "skip"),
        ("enforce", False, True, "skip"),
    ],
)
def test_admission_outcome_matrix(monkeypatch, env, force, ok, expected_action):
    monkeypatch.setenv("ADMISSION_ENFORCEMENT", env)
    action, warnings = ag.admission_outcome(
        _result(ok, ["缺记录"]), RunMode.LIVE, force
    )
    assert action == expected_action
    if expected_action == "block":
        assert warnings == []
    if expected_action == "warn" and not ok:
        assert any("缺记录" in w for w in warnings)


def test_admission_outcome_skips_non_live():
    action, _ = ag.admission_outcome(_result(False, ["缺"]), RunMode.BACKTEST)
    assert action == "skip"
    action, _ = ag.admission_outcome(_result(False, ["缺"]), "simulation")
    assert action == "skip"


# ---------------- 真实调用 start_strategy（行为测试） ----------------

class _Strategy:
    id = STRATEGY_ID
    user_id = "u1"
    status = StrategyLifecycleStatus.STOPPED.value
    allocated_capital = 10000
    run_mode = "live"
    name = "x"
    strategy_type = "cta"


def _service(monkeypatch, records_dir: Path):
    class _Repo:
        async def get_by_id(self, sid):
            return _Strategy()

    class _RunRepo:
        called = 0

        async def create(self, data):
            _RunRepo.called += 1

            class _Run:
                id = "run-1"

            return _Run()

    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("ADMISSION_RECORDS_DIR", str(records_dir))

    class _Session:
        async def commit(self):
            return None

        async def rollback(self):
            return None

        async def refresh(self, obj):
            return None

    svc = object.__new__(ExecutionService)
    svc.strategy_repo = _Repo()
    svc.strategy_run_repo = _RunRepo()
    svc.session = _Session()
    svc.event_engine = None
    return svc, _RunRepo


def test_start_strategy_blocks_live_when_enforce(monkeypatch, tmp_path):
    monkeypatch.setenv("ADMISSION_ENFORCEMENT", "enforce")
    svc, run_repo = _service(monkeypatch, tmp_path)

    result = asyncio.run(
        svc.start_strategy(STRATEGY_ID, "u1", capital=10000, run_mode=RunMode.LIVE)
    )
    assert result["success"] is False
    assert result["error_code"] == ErrorCode.ADMISSION_NOT_READY
    assert result["admission_errors"]
    # data 里也要带，供 HTTP 层透出（评审 M5 最小修法）
    assert result["data"]["error_code"] == ErrorCode.ADMISSION_NOT_READY
    assert run_repo.called == 0


def test_start_strategy_records_are_not_read_for_non_live(monkeypatch, tmp_path):
    """非 live 启动不应读准入记录（避免无效 IO）。"""
    monkeypatch.setenv("ADMISSION_ENFORCEMENT", "enforce")
    svc, _ = _service(monkeypatch, tmp_path)
    result = asyncio.run(
        svc.start_strategy(
            STRATEGY_ID, "u1", capital=10000, run_mode=RunMode.BACKTEST
        )
    )
    # 非 live 跳过准入后继续走流程，最终因 session=None 失败——但绝不能是准入错误
    assert result.get("error_code") != ErrorCode.ADMISSION_NOT_READY
