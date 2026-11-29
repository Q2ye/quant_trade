"""显式 `model_path` 加载的审计载荷与落库（T4-6.2 / 清单 `3-1` 延展）。

背景：`bottom_strategy.on_init` 允许运维用 `parameters["model_path"]` 绕过模型注册表
直接指定工件文件。即使路径写错、指向未审批工件或指向别的策略的模型，也照常加载成功
——这正是「静默换模型」最危险的入口。此前只有一行 `logger.warning`，日志轮转后不可查。

本模块把「绕过审批加载」变成一条可查询的审计记录（`audit_logs` 表，前端审计页可见）：

- `build_explicit_load_audit()`：纯函数，产出载荷（谁 / 何时 / 哪个工件）；
- `write_load_audit()`：把载荷写成 1 行 `audit_logs`，**任何异常都不抛**（fail-open）。

为什么分两段：`on_init` 是同步的（`BaseStrategy.initialize()` 直接调），而 DB 会话是异步的；
真正的异步钩子是实盘装配时的 `load_live_state(db)`。故 `on_init` 只记「意图」，
`load_live_state` 里一次性落库。

已知边界（刻意不覆盖，见 01-需求 U 项与余项单）：

- 基类 `initialize()` 有 `_is_initialized` 守卫，同一对象二次装配不再跑 `on_init`
  → 对象复用/热重载期间**不重复审计**（只在新进程新对象下「每次启动 1 行」）；
- 落库失败也只清空意图、不重试 —— 一次 DB 抖动 = 永久缺这一行（宁可缺也不重复写）。
"""

from __future__ import annotations

import json
import logging
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Mapping, Optional

from sqlalchemy import text

from . import model_registry

logger = logging.getLogger(__name__)

#: 载荷里的来源标识（运维改 `parameters["model_path"]` 是当前唯一的绕过入口）
EXPLICIT_MODEL_PATH_SOURCE = "explicit_model_path"
#: `audit_logs.action_type`：沿用既有枚举值，不新增取值（前端筛选按此过滤）
AUDIT_ACTION_TYPE = "execute"
#: `audit_logs.resource_type`：审计对象是「模型工件」
AUDIT_RESOURCE_TYPE = "model_artifact"
#: `audit_logs.resource_id` 是 `VARCHAR(100)`（`docs/sql/create_table.sql`）——
#: 超长会 INSERT 失败，被 fail-open 吞掉 → 审计行静默消失。故按列宽截断。
RESOURCE_ID_MAX_LEN = 100

_INSERT_SQL = text(
    """
    INSERT INTO audit_logs
        (id, username, action_type, resource_type, resource_id,
         resource_name, new_values, status)
    VALUES
        (:id, :username, :action_type, :resource_type, :resource_id,
         :resource_name, CAST(:new_values AS JSONB), :status)
    """
)


def _entries_of(data: Any) -> Dict[str, Any]:
    """从注册表快照里取 `entries`；结构不对就当没有（不抛）。"""
    if not isinstance(data, Mapping):
        return {}
    entries = data.get("entries")
    return dict(entries) if isinstance(entries, Mapping) else {}


def _resolve_artifact_id(
    path: Path, base: Path, entries: Mapping[str, Any]
) -> Optional[str]:
    """按文件路径反查注册表条目 id：`base/entry["file"]` 与目标 `resolve()` 后逐条比较。

    `resolve()` 比较而非字符串相等，是为了容忍 `./x`、`x`、绝对/相对混写等写法差异。
    读不到/结构坏掉的条目直接跳过（审计不能因注册表脏数据而失败）。
    """
    try:
        target = path.resolve()
    except OSError:  # pragma: no cover - 极端路径（超长/无权限）
        return None
    for aid, entry in entries.items():
        if not isinstance(aid, str) or not isinstance(entry, Mapping):
            continue
        name = entry.get("file")
        if not isinstance(name, str) or not name:
            continue
        try:
            candidate = (base / name).resolve()
        except OSError:  # pragma: no cover
            continue
        if candidate == target:
            return aid
    return None


def build_explicit_load_audit(
    strategy_name: str,
    model_path: Any,
    *,
    base: Optional[Path] = None,
    entries: Optional[Mapping[str, Any]] = None,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """构造一条「显式路径加载」审计载荷（纯函数，仅读注册表快照，不写任何东西）。

    Args:
        strategy_name: 策略实例名（`self.name`），同时作为 `audit_logs.username`。
        model_path: 运维指定的工件路径（`str` 或 `Path`）。相对路径按**进程 cwd**
            展开——与 `joblib.load(model_path)` 的语义一致，保证审计记的是实际打开的文件。
        base: 工件目录（仅用于反查注册表条目），缺省 `model_registry.model_dir()`。
        entries: 注册表条目快照；缺省现场读 `model_registry.load()`（读失败则空）。
        now: 注入时间（测试用），缺省 `datetime.now()`。

    Returns:
        七键载荷：`strategy` / `path` / `file` / `artifact_id` / `source` / `at` / `description`。
    """
    root = Path(base) if base is not None else model_registry.model_dir()
    path = Path(str(model_path))
    if not path.is_absolute():
        # 相对路径按**进程工作目录**解析：`joblib.load(model_path)` 就是 cwd 相对的，
        # 审计要记的必须是「实际被打开的那个文件」，而不是「相对工件目录的文件」——
        # 两者不同（评审 F7：按工件目录拼会记下不存在的路径，并让 id 反查回归失败）。
        path = Path.cwd() / path
    try:
        path = path.resolve()
    except OSError:  # pragma: no cover - 极端路径（超长/无权限）
        pass

    if entries is None:
        try:
            entries = _entries_of(model_registry.load(root))
        except Exception as exc:  # 注册表读不到不该阻断加载，缺 id 也要留痕
            logger.warning("[audit] 读取模型注册表失败，本次审计缺 artifact_id: %s", exc)
            entries = {}

    aid = _resolve_artifact_id(path, root, entries)
    at = (now or datetime.now()).isoformat(timespec="seconds")
    description = (
        f"策略 {strategy_name} 以显式 model_path 加载工件（绕过注册表审批）"
        f"；{'注册表条目 ' + aid if aid else '路径未登记在注册表中'}"
    )
    return {
        "strategy": strategy_name,
        "path": str(path),
        "file": path.name,
        "artifact_id": aid,
        "source": EXPLICIT_MODEL_PATH_SOURCE,
        "at": at,
        "description": description,
    }


def _insert_params(payload: Mapping[str, Any]) -> Dict[str, Any]:
    """载荷 → INSERT 绑定参数（`id` 现生成；`created_at` 交给表默认值）。"""
    aid = payload.get("artifact_id")
    path = str(payload.get("path") or "")
    name = str(payload.get("file") or "") or Path(path).name
    return {
        "id": str(uuid.uuid4()),
        "username": str(payload.get("strategy") or "") or "unknown",
        "action_type": AUDIT_ACTION_TYPE,
        "resource_type": AUDIT_RESOURCE_TYPE,
        # 有工件 id 就以 id 为准（前端按 id 追踪），否则退化成路径；
        # 列宽 100（评审 F5：归档目录下的长路径实测 116 字符会 INSERT 失败并被 fail-open 吞掉）
        "resource_id": str(aid or path)[:RESOURCE_ID_MAX_LEN],
        "resource_name": name,
        "new_values": json.dumps(dict(payload), ensure_ascii=False, sort_keys=True),
        "status": "success",
    }


async def write_load_audit(db: Any, payload: Mapping[str, Any]) -> bool:
    """把审计载荷写成 1 行 `audit_logs`，成功返回 True。

    fail-open：审计是旁路留痕，任何异常只 WARNING 不抛——否则一个审计故障就能让实盘
    策略起不来，等于用审计把自己锁死。

    落库后立即 `commit()`：调用方（`strategy_manager` 的只读会话）不会替我们提交，
    不提交则整条记录随会话回收消失，等于白写。

    **commit 契约**：调用方传入的 session 必须没有未提交的业务写。本函数会提交整个
    事务，若调用方在同一 session 里攒了半成品，会被一并提交。当前唯一生产调用点
    （`strategy_manager` 装配 `load_live_state`）用的是一次性新 session，安全；
    `backtest_service` 的长生命周期 `self.db` 若将来接本函数，须先改为自开 session。
    """
    if db is None or not isinstance(payload, Mapping):
        return False
    try:
        await db.execute(_INSERT_SQL, _insert_params(payload))
        commit = getattr(db, "commit", None)
        if commit is not None:
            await commit()
    except Exception as exc:
        logger.warning(
            "[audit] 显式 model_path 审计落库失败（不影响加载）: strategy=%s path=%s err=%s",
            payload.get("strategy"),
            payload.get("path"),
            exc,
        )
        return False
    logger.info(
        "[audit] 显式 model_path 加载已留痕: strategy=%s artifact_id=%s",
        payload.get("strategy"),
        payload.get("artifact_id") or "(未登记)",
    )
    return True
