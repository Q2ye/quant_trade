# quant_server/modules/strategy/services/admission_gate.py
# -*- coding: utf-8 -*-
"""策略实盘准入门（17 号 §1-2 / T2-2）。

设计边界
--------
本门只做**结构校验**：准入记录是否存在、字段是否齐全、①层 B1–B5 是否显式
给出 ``pass`` / ``na``（na 必须带理由）。数值重算（滚动起始日收益、MDD、
夏普、盈亏比……）**不在此处**——那是回测产出的证据，记录里只引用结论。

执行方式（环境变量 ``ADMISSION_ENFORCEMENT``）
---------------------------------------------
- ``warn``（默认）：只告警，不拦启动。
- ``enforce``：不达标的 live 启动被拒，除非调用方显式 ``force``（二次确认）。
- ``off``：完全不检查。

为什么默认 ``warn``
-------------------
2026-11-26 实测：库内 7 个 live 策略的 ``backtest_tasks`` / ``strategy_versions``
/ ``strategy_daily_performance`` 全为 0 行，策略表也没有任何准入相关列。此时
若直接 ``enforce``，等于"没有数据可判 → 拒绝一切 live 启动"，会连带拒掉正在
运行的 7.1。故先落框架，待准入记录补齐后把 ``ADMISSION_ENFORCEMENT`` 改成
``enforce`` 即可，无需再改代码。

记录格式（v2）
--------------
``docs/00-核心策略体系/准入记录/<strategy_id>.json``，字段见
:func:`render_template` 与 ``docs/06-标准规范/06_策略实盘准入标准.md`` §四。

v2 相对 v1 的唯一变化：新增必填的 ``review``（独立复审记录，T2-4），
用来回答"谁、什么时候、以什么结论复审过这份申报"。**复审未 pass（或
conditional 未写 disposition）的记录不得启动 live**——否则准入记录只是自证。
"""
from __future__ import annotations

import json
import logging
import os
import re
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 2

# ①层 4 条底线（06 标准 §四 B1–B5，B3 为单一判定，故共 5 个键）
ADMISSION_GATES = ("B1", "B2", "B3", "B4", "B5")
GATE_TITLES = {
    "B1": "滚动起始日下四分位年化 > 0",
    "B2": "最差起始日 MDD ≤ 设计容忍（默认 30%）",
    "B3": "进攻/防守型夏普 > 1.0 或 赔率型单笔期望 > 0 且盈亏比 ≥ 2",
    "B4": "大赢家占比 > 5%",
    "B5": "年化波动 ≤ 定位上限（进攻/赔率 40%、避险 30%、防守 15%、组合 25%）",
}

_ENFORCEMENT_VALUES = ("off", "warn", "enforce")
_DEFAULT_ENFORCEMENT = "warn"

# 06 标准 §四 的「定位」（决定 B5 波动上限）；注意它与库里
# `strategies.strategy_type`（cta/alpha/ml/dl/custom…）是两套枚举，不能混用：
# 定位由申报人按策略实质选，库内类型只要求如实登记。
POSITION_TYPES = (
    "attack",
    "defense",
    "arbitrage",
    "rotation",
    "hedge",
    "satellite",
)

# 库内 strategy_type → 06 定位的**建议映射**（--init 用，需人工确认）
SUGGESTED_POSITION = {
    "cta": "rotation",
    "alpha": "arbitrage",
    "ml": "attack",
    "dl": "attack",
    "custom": "rotation",
    "rotation": "rotation",
    "trend": "rotation",
    "arbitrage": "arbitrage",
}


# 独立复审判定（T2-4）。``conditional`` 必须写 disposition（条件已如何完成），
# ``fail`` 直接判死 —— 这两条是"复审记录进闸门"的全部意义。
REVIEW_VERDICTS = ("pass", "conditional", "fail")

# 模板占位标记：``reviewer`` 与 ``review.agent`` 命中即判死（评审 M1/M2：
# 只拦 "TODO" 前缀时，``（TODO）``/``待填 TODO`` 可绕过）。
_PLACEHOLDER_MARKERS = ("TODO", "待填", "待补", "占位")

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def is_placeholder(value: Any) -> bool:
    """判断字段是否仍是模板占位（非字符串一律视为占位）。"""
    if not isinstance(value, str):
        return True
    text = value.strip().upper()
    return any(marker.upper() in text for marker in _PLACEHOLDER_MARKERS)


def repo_root() -> Path:
    """仓库根目录（quant_server 的上一级）。"""
    return Path(__file__).resolve().parents[4]


def records_dir() -> Path:
    """准入记录目录，可用 ``ADMISSION_RECORDS_DIR`` 覆盖（测试用）。"""
    override = os.getenv("ADMISSION_RECORDS_DIR")
    if override:
        return Path(override)
    return repo_root() / "docs" / "00-核心策略体系" / "准入记录"


def enforcement_mode(force: bool = False) -> str:
    """解析执行方式；``force=True``（二次确认）时降级为 warn。"""
    raw = (os.getenv("ADMISSION_ENFORCEMENT") or _DEFAULT_ENFORCEMENT).strip().lower()
    if raw not in _ENFORCEMENT_VALUES:
        logger.warning(
            "ADMISSION_ENFORCEMENT=%r 非法，按 %s 处理", raw, _DEFAULT_ENFORCEMENT
        )
        raw = _DEFAULT_ENFORCEMENT
    if force and raw == "enforce":
        return "warn"
    return raw


@dataclass
class AdmissionResult:
    """准入检查结果。``ok=False`` 时 ``errors`` 必有内容。"""

    strategy_id: str
    path: Path
    ok: bool
    errors: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)


def _require_mapping(record: Dict[str, Any], key: str, errors: List[str]) -> Dict[str, Any]:
    value = record.get(key)
    if not isinstance(value, dict):
        errors.append(f"缺少对象字段 {key!r}")
        return {}
    return value


def _validate_accuracy(accuracy: Dict[str, Any], errors: List[str]) -> None:
    window = _require_mapping(accuracy, "window", errors)
    for key in ("start", "end"):
        if not window.get(key):
            errors.append(f"〇层口径申报缺 window.{key}")

    cost = _require_mapping(accuracy, "cost", errors)
    for key in ("commission", "slippage", "stamp_tax"):
        if key not in cost:
            errors.append(f"〇层口径申报缺 cost.{key}")

    stats = _require_mapping(accuracy, "stats", errors)
    for key in ("median", "lower_quartile", "worst"):
        if stats.get(key) is not True:
            errors.append(f"〇层口径申报缺统计量 {key}（须显式 true）")

    if accuracy.get("near5y_reported") is not True:
        errors.append("〇层口径申报缺 near5y_reported（近 5 年至今必报）")
    if accuracy.get("no_cross_window_mix") is not True:
        errors.append("〇层口径申报缺 no_cross_window_mix（禁止跨窗口互换）")


def _validate_gates(gates: Dict[str, Any], errors: List[str]) -> None:
    for key in ADMISSION_GATES:
        entry = gates.get(key)
        if not isinstance(entry, dict):
            errors.append(f"①层缺 {key}（{GATE_TITLES[key]}）")
            continue
        verdict = entry.get("verdict")
        if verdict not in ("pass", "na", "fail"):
            errors.append(f"{key}.verdict 必须是 pass/na/fail，实际 {verdict!r}")
            continue
        if verdict == "fail":
            errors.append(f"{key} 判定 fail：{GATE_TITLES[key]}")
        elif verdict == "na" and not (entry.get("reason") or entry.get("evidence")):
            errors.append(f"{key} 判定 na 必须给出 reason 或 evidence")
        elif verdict == "pass" and not entry.get("evidence"):
            errors.append(f"{key} 判定 pass 必须给出 evidence")


def _validate_review(review: Dict[str, Any], errors: List[str]) -> None:
    """校验独立复审记录（T2-4）。纯结构校验，不读报告文件。"""
    agent = review.get("agent")
    if is_placeholder(agent):
        errors.append("review.agent 必填且不得是模板占位（复审执行者，如 strategy-reviewer）")

    reviewed_at = review.get("reviewed_at")
    if not reviewed_at:
        errors.append("review.reviewed_at 必填（复审日期 YYYY-MM-DD）")
    elif not (isinstance(reviewed_at, str) and _DATE_RE.match(reviewed_at.strip())):
        errors.append(f"review.reviewed_at 必须是 YYYY-MM-DD，实际 {reviewed_at!r}")
    else:
        try:
            date.fromisoformat(reviewed_at.strip())
        except ValueError:
            errors.append(f"review.reviewed_at 不是合法日期：{reviewed_at!r}")

    verdict = review.get("verdict")
    if verdict not in REVIEW_VERDICTS:
        errors.append(
            f"review.verdict 必须是 {'/'.join(REVIEW_VERDICTS)}，实际 {verdict!r}"
        )
    elif verdict == "fail":
        errors.append("review.verdict=fail：复审未通过，不得标 live")
    elif verdict == "conditional" and not str(review.get("disposition") or "").strip():
        errors.append("review.verdict=conditional 必须写 disposition（条件已如何完成）")

    blocking = review.get("blocking", 0)
    if not isinstance(blocking, int) or isinstance(blocking, bool):
        errors.append(f"review.blocking 必须是整数，实际 {blocking!r}")
    elif blocking != 0:
        errors.append(f"review.blocking={blocking}：仍有阻断项，不得标 live")

    findings = review.get("findings")
    if findings is not None and (
        not isinstance(findings, int) or isinstance(findings, bool) or findings < 0
    ):
        errors.append(f"review.findings 必须是非负整数，实际 {findings!r}")

    report = review.get("report")
    if report is not None and not (isinstance(report, str) and report.strip()):
        errors.append("review.report 若给出必须是非空字符串（评审报告路径）")


def validate_record(record: Dict[str, Any], expected_strategy_id: str) -> List[str]:
    """校验准入记录结构，返回错误列表（空=通过）。纯函数，无 I/O。"""
    errors: List[str] = []

    if record.get("schema") != SCHEMA_VERSION:
        errors.append(f"schema 必须是 {SCHEMA_VERSION}，实际 {record.get('schema')!r}")
    if record.get("strategy_id") != expected_strategy_id:
        errors.append(
            f"strategy_id 不匹配：记录 {record.get('strategy_id')!r} "
            f"vs 期望 {expected_strategy_id!r}"
        )
    if not record.get("strategy_name"):
        errors.append("缺 strategy_name")
    if not record.get("declared_at"):
        errors.append("缺 declared_at（申报日期）")
    if not record.get("reviewer"):
        errors.append("缺 reviewer（申报来源；与 review.agent 不同，这是申报人自述）")
    elif is_placeholder(record.get("reviewer")):
        errors.append("reviewer 仍是模板占位（TODO/待填）：必须先由独立复审判定再填")
    strategy_type = record.get("strategy_type")
    if strategy_type is not None and not strategy_type:
        errors.append("strategy_type 存在但为空（与库内 strategies.strategy_type 如实一致即可）")
    position = record.get("position")
    if not position:
        errors.append("缺 position（06 标准 §四 的定位，B5 波动上限按此取值）")
    elif position not in POSITION_TYPES:
        errors.append(
            f"position={position!r} 不在已知定位 {POSITION_TYPES} 内"
        )

    # 注意：这里一律用 isinstance 判定，不能用真值判定 —— 空对象 ``{}`` 为假，
    # 会让"必填"整体被跳过（评审 T2-4 B1 / T2：``review={}``、``gates={}``、
    # ``accuracy={}`` 都曾可直接过关）。
    accuracy = record.get("accuracy")
    if isinstance(accuracy, dict):
        _validate_accuracy(accuracy, errors)
    else:
        errors.append("缺少对象字段 'accuracy'")

    gates = record.get("gates")
    if isinstance(gates, dict):
        _validate_gates(gates, errors)
    else:
        errors.append("缺少对象字段 'gates'")

    review = record.get("review")
    if isinstance(review, dict):
        _validate_review(review, errors)
    else:
        errors.append("缺少对象字段 'review'（独立复审记录，T2-4）")

    return errors


def load_record(path: Path) -> Dict[str, Any]:
    """读取记录文件；不可解析时抛 ``ValueError``（带文件名）。"""
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ValueError(f"准入记录不可读：{path}（{exc}）") from exc
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"准入记录不是合法 JSON：{path}（{exc}）") from exc
    if not isinstance(data, dict):
        raise ValueError(f"准入记录顶层必须是对象：{path}")
    return data


def check_admission(
    strategy_id: str,
    strategy_type: Optional[str] = None,
    directory: Optional[Path] = None,
) -> AdmissionResult:
    """检查某策略的实盘准入记录。

    Args:
        strategy_id: strategies.id
        strategy_type: 库里登记的策略定位；与记录不一致只告警（记录是申报口径）
        directory: 记录目录覆盖（测试用）
    """
    base = Path(directory) if directory is not None else records_dir()
    path = base / f"{strategy_id}.json"
    result = AdmissionResult(strategy_id=strategy_id, path=path, ok=False)

    if not path.exists():
        result.errors.append(
            f"准入记录不存在：{path}（先按 06 标准 §四 申报，再启动 live）"
        )
        return result

    try:
        record = load_record(path)
    except ValueError as exc:
        result.errors.append(str(exc))
        return result

    errors = validate_record(record, strategy_id)
    if strategy_type and record.get("strategy_type") and (
        record["strategy_type"] != strategy_type
    ):
        result.warnings.append(
            f"记录 strategy_type={record['strategy_type']} 与库里 {strategy_type} 不一致"
            f"（应如实登记库内类型；06 定位看 position={record.get('position')}）"
        )

    # 复审报告若被引用，必须是**仓库内的真实文件** —— "写了个路径但文件不在"、
    # 指向目录、或指到仓库外，都等于没有可追溯的复审记录（评审 S4）。
    review = record.get("review")
    if isinstance(review, dict):
        report = review.get("report")
        if isinstance(report, str) and report.strip():
            raw_path = Path(report.strip())
            target = raw_path if raw_path.is_absolute() else repo_root() / raw_path
            try:
                target = target.resolve()
                root = repo_root().resolve()
            except OSError:
                errors.append(f"review.report 路径无法解析：{report}")
            else:
                if not target.is_relative_to(root):
                    errors.append(f"review.report 必须位于仓库内：{report}")
                elif not target.is_file():
                    errors.append(
                        f"review.report 指向的报告不存在或不是文件：{report}"
                    )

    result.errors.extend(errors)
    result.ok = not errors
    return result


def admission_outcome(
    admission: AdmissionResult,
    run_mode: Any,
    force: bool = False,
) -> tuple:
    """把"准入结果 + 运行模式 + 二次确认"归结为 ``(action, warnings)``。

    action 取值：

    - ``skip``：不需要处置（非 live / 已达标 / 执行方式 off）；
    - ``warn``：放行但留告警（warn 模式，或 enforce 下的 force 二次确认）；
    - ``block``：拒绝启动（enforce 且未 force）。

    这是启动路径上唯一的判定点，可脱离数据库直接单测。
    """
    mode_value = getattr(run_mode, "value", run_mode)
    if str(mode_value).strip().lower() != "live":
        return ("skip", list(admission.warnings))
    if admission.ok:
        return ("skip", list(admission.warnings))

    enforcement = enforcement_mode(force)
    if enforcement == "off":
        return ("skip", list(admission.warnings))
    if enforcement == "enforce":
        return ("block", [])
    return ("warn", list(admission.errors) + list(admission.warnings))


def render_template(
    strategy_id: str,
    strategy_name: str,
    position: str,
    declared_at: str,
    strategy_type: str = "",
) -> Dict[str, Any]:
    """生成一份**故意不合格**的申报骨架（数值全部待填），供人工填写。

    生成的骨架过不了 :func:`validate_record`（verdict 为 ``pending``），
    这是刻意为之：准入申报必须由人填实，不能让脚本代填。

    ``position`` 是 06 定位（attack/defense/…），``strategy_type`` 是库内
    枚举（cta/ml/…）；后者可留空由申报人补。
    """
    return {
        "schema": SCHEMA_VERSION,
        "strategy_id": strategy_id,
        "strategy_name": strategy_name,
        "strategy_type": strategy_type,
        "position": position,
        "declared_at": declared_at,
        "reviewer": "TODO 申报人；复审结论填在 review",
        "accuracy": {
            "window": {"start": "TODO", "end": "TODO"},
            "cost": {
                "commission": 0.00025,
                "slippage": 0.0002,
                "stamp_tax": 0.0005,
            },
            "stats": {"median": False, "lower_quartile": False, "worst": False},
            "near5y_reported": False,
            "no_cross_window_mix": False,
        },
        "gates": {
            key: {"verdict": "pending", "evidence": "TODO"}
            for key in ADMISSION_GATES
        },
        "review": {
            "agent": "TODO 独立复审（strategy-reviewer）",
            "reviewed_at": "TODO",
            "verdict": "pending",
            "findings": 0,
            "blocking": 0,
            "disposition": "",
            "report": "",
        },
    }
