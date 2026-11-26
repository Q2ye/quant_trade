"""模型工件注册表：让"线上加载的模型"与"验证过的模型"是同一个 id，并支持回滚。

背景（17 号 §3-1）：`bottom_strategy._find_latest_model()` 按文件名版本号 + mtime
挑"最新"工件，因此**重新训练一次就可能让线上换成从未验证过的新模型**，且没有
审批与回滚手段（`model_registry` / `rollback` 在全仓 0 命中）。

设计要点：
- 注册表是 `storage/models/model_registry.json`，由训练侧 `record()` 追加条目，
  由运维侧 `approve()/rollback()` 改审批指针；策略只读，不写。
- 条目 id 是**内容哈希**（`sha256:<12>`），不是文件名——同 id 必然同内容，
  文件被覆盖或改名不会造成"以为加载的是 A、实际是 B"。
- 加载优先级：显式 `model_path` > 注册表 `approved` > 版本盘点（legacy，告警）。
  注册表存在但没有 approved 时**不静默回退**到最新工件，而是 fail-closed 报错，
  否则"审批"形同虚设。
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

REGISTRY_NAME = "model_registry.json"
REGISTRY_VERSION = 1
LEGACY_GLOB = "etf_bottom_v*.joblib"


def model_dir() -> Path:
    """工件目录（与 `TrainingService.MODEL_DIR` 同一处：quant_server/storage/models）。"""
    return Path(__file__).resolve().parents[3] / "storage" / "models"


def registry_path(base: Optional[Path] = None) -> Path:
    return Path(base or model_dir()) / REGISTRY_NAME


def artifact_id(path: Path | str) -> str:
    """内容哈希 id（sha256 前 12 位）。同一文件内容 → 同一 id。"""
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return f"sha256:{digest.hexdigest()[:12]}"


def _empty() -> Dict[str, Any]:
    return {"version": REGISTRY_VERSION, "approved": None, "entries": {}, "history": []}


def load(base: Optional[Path] = None) -> Dict[str, Any]:
    """读注册表；不存在或损坏时返回空结构（不抛，加载方自行决定策略）。"""
    path = registry_path(base)
    if not path.exists():
        return _empty()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        logger.warning("模型注册表不可读（%s）: %s", path, exc)
        return _empty()
    if not isinstance(data, dict) or not isinstance(data.get("entries"), dict):
        logger.warning("模型注册表结构非法（%s），按空表处理", path)
        return _empty()
    out = _empty()
    out.update({k: data[k] for k in ("approved", "entries", "history") if k in data})
    return out


def save(data: Dict[str, Any], base: Optional[Path] = None) -> Path:
    path = registry_path(base)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(
        json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    os.replace(tmp, path)
    return path


def record(
    path: Path | str,
    meta: Optional[Dict[str, Any]] = None,
    base: Optional[Path] = None,
) -> Dict[str, Any]:
    """登记一个工件（训练侧调用）。登记 ≠ 审批。"""
    path = Path(path)
    aid = artifact_id(path)
    data = load(base)
    entries = data["entries"]
    prev = entries.get(aid, {})
    entry = {
        "id": aid,
        "file": path.name,
        "size": path.stat().st_size,
        "recorded_at": prev.get("recorded_at")
        or datetime.now().isoformat(timespec="seconds"),
    }
    for key, value in (meta or {}).items():
        entry[key] = value
    entries[aid] = entry
    save(data, base)
    return entry


def get(aid: str, base: Optional[Path] = None) -> Optional[Dict[str, Any]]:
    return load(base)["entries"].get(aid)


def resolve(
    requested_id: Optional[str] = None,
    base: Optional[Path] = None,
    allow_unapproved: bool = False,
) -> Tuple[Optional[Path], Optional[Dict[str, Any]], str]:
    """解析要加载的工件。返回 (path, entry, reason)。

    - 指定 id 但不存在 / 文件缺失 / 内容已变（哈希不符）→ (None, None, 原因)
    - 未指定 id → 用 approved；注册表存在但无 approved → (None, None, 原因)
    - **指定 id 但该 id 不是 approved → 默认拒绝**（`allow_unapproved=True` 才放行，
      仅供本地调试；生产路径永远用默认值，否则审批可被 `model_id` 参数绕过）
    - 注册表不存在 → (None, None, "no-registry")；若同时指定了 id，则**不可回退**
      到 legacy 盘点（无法核验，直接报错）
    """
    data = load(base)
    path = registry_path(base)
    if not path.exists():
        if requested_id:
            return (
                None,
                None,
                f"注册表不存在，无法核验显式 model_id: {requested_id}",
            )
        return None, None, "no-registry"
    approved = data.get("approved")
    aid = requested_id or approved
    if not aid:
        return None, None, "未审批：注册表存在但没有 approved 工件（先 approve）"
    if requested_id and requested_id != approved and not allow_unapproved:
        return (
            None,
            None,
            f"未审批 id: {requested_id}（只允许加载 approved={approved or '（无）'}）",
        )
    entry = data["entries"].get(aid)
    if not entry:
        return None, None, f"注册表无此 id: {aid}"
    file = (Path(base or model_dir()) / str(entry.get("file", ""))).resolve()
    if not file.exists():
        return None, None, f"工件文件缺失: {file.name}"
    now = artifact_id(file)
    if now != aid:
        return None, None, f"工件内容与登记不符（期望 {aid}，实际 {now}）"
    return file, entry, "ok"


def approve(
    aid: str,
    actor: str = "operator",
    base: Optional[Path] = None,
) -> Dict[str, Any]:
    """把某个已登记工件设为线上审批版本（记入 history 以便回滚）。"""
    data = load(base)
    if aid not in data["entries"]:
        raise KeyError(f"未登记的工件 id: {aid}")
    old = data.get("approved")
    if old != aid:
        # 首次审批也入 history（`from=None`），否则"审批能被回滚"只在第二次之后才成立
        data.setdefault("history", []).append(
            {"from": old, "to": aid, "actor": actor,
             "at": datetime.now().isoformat(timespec="seconds")}
        )
    data["approved"] = aid
    save(data, base)
    return {"approved": aid, "previous": old}


def rollback(
    actor: str = "operator",
    base: Optional[Path] = None,
    target: Optional[str] = None,
) -> Dict[str, Any]:
    """回滚：回到"当前 approved 是由哪一次审批产生的"之前的状态。

    历史里既有审批也有回滚记录，若只取 `history[-1]["from"]`，连续回滚会在
    A→B→C 之后得到 B→C（回摆）。正确做法是**反向扫描最后一条非 rollback、
    且 `to` 等于当前 approved 的审批记录**，取它的 `from`。
    """
    data = load(base)
    history: List[Dict[str, Any]] = list(data.get("history") or [])
    old = data.get("approved")
    if target is None:
        if not history:
            raise KeyError("没有可回滚的历史记录")
        for item in reversed(history):
            if item.get("rollback"):
                continue
            if item.get("to") == old:
                target = item.get("from")
                break
        if target is None:
            raise KeyError("没有与当前 approved 对应的历史记录，无法推断回滚目标")
    if target not in data["entries"]:
        raise KeyError(f"目标 id 未登记: {target}")
    data["approved"] = target
    data.setdefault("history", []).append(
        {"from": old, "to": target, "actor": actor, "rollback": True,
         "at": datetime.now().isoformat(timespec="seconds")}
    )
    save(data, base)
    return {"approved": target, "previous": old}
