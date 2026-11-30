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
- 写者互斥（T4-6.3）：`record()` / `approve()` / `rollback()` 都是「读全表 → 改 →
  整表覆盖写」，两个写者并发会**互相覆盖**（后写者用自己读到的旧快照，抹掉先写者
  的条目或审批指针——审批记录丢失后 `rollback` 再也推不回去）。因此这三个入口
  都在 `registry_lock()` 内完成读改写；锁是 `model_registry.json.lock` 独占创建，
  `os.replace` 保证落盘原子性。读者（`load`/`get`/`resolve`）不加锁：`replace`
  是原子的，读者看到的要么是旧全量、要么是新全量。
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import re
import time
import uuid
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

REGISTRY_NAME = "model_registry.json"
REGISTRY_VERSION = 1
LEGACY_GLOB = "etf_bottom_v*.joblib"
LOCK_SUFFIX = ".lock"
DEFAULT_LOCK_TIMEOUT = 10.0
STALE_LOCK_SECONDS = 300.0
LOCK_POLL_SECONDS = 0.01
# Windows delete-pending 抢锁失败的容忍预算：窗口在毫秒级，给 1s 足够；
# 超时仍失败则视为真没权限（只读目录 / ACL），抛出原始 PermissionError。
PERMISSION_RETRY_SECONDS = 1.0
# T4-6.4.3：`os.replace` 覆盖注册表时，若读者（`load`/`resolve`/外部工具/杀软）正持有
# 该文件句柄，Windows 会以「共享冲突」（WinError 5 → PermissionError）拒绝替换——
# 与 delete-pending 抢锁是同一类窗口问题，只是发生在**替换目标**而不是创建锁。
# 读窗口通常在毫秒级，给 1s 预算重试；耗尽仍失败则抛**原始** PermissionError
# （真·只读目录 / 永久占用不会被静默吞掉，也不会伪装成别的异常类型）。
REPLACE_RETRY_SECONDS = 1.0
REPLACE_POLL_SECONDS = 0.02
# T4-6.4.4：坏档隔离的后缀。`quarantine()` 只做重命名（`.corrupt-<ts>`），不删除、不改内容。
CORRUPT_SUFFIX = ".corrupt-"
# T4-6.4.7：同一秒内多次隔离时，备份名按 `-2` / `-3` … 序号避让；上限只为「不无限探名」，
# 现实里同秒 99 次隔离不会发生。全部占满时宁可报错也不覆盖任何既有备份。
MAX_QUARANTINE_SEQUENCE = 99
# 备份份数超过这个数就在隔离成功后追加一条 WARNING（只提醒，**不删**）。
QUARANTINE_WARN_COUNT = 5
# `prune_quarantine` 的默认保留份数（显式命令才删，库层绝不隐式清理）。
QUARANTINE_KEEP_DEFAULT = 10
# T4-6.4.9：临时文件名带 `pid` + 随机串（`model_registry.json.<pid>-<8hex>.tmp`）。
# 固定名 `model_registry.json.tmp` 的问题是：替换预算耗尽后 tmp 被保留，但只要再来一次
# 写入就会用同名 tmp 覆盖它 —— 人工来不及改名就永久失去那份可恢复载荷。
TMP_TOKEN_HEX = 8
# 陈旧临时文件的清理阈值（秒）：`save()` 开头顺手清掉「本注册表 + mtime 超过 7 天」的 tmp。
# 只按 mtime（文件系统墙钟语义），与替换预算的 `time.monotonic()` 不混用。
TMP_STALE_SECONDS = 7 * 24 * 3600
# 只认本模块自己造的临时文件名：`<注册表名>.<pid>-<8hex>.tmp`。历史固定名
# `model_registry.json.tmp` 刻意**不**匹配（保守忽略，避免误删别人手工留下的证据）。
# 令牌宽度由 `TMP_TOKEN_HEX` 拼进来：改常量时正则自动跟随，不会出现「生成 16 位、
# 只认 8 位」的静默失效（诊断与清理都会因此变哑）。
_TMP_NAME_RE = re.compile(
    rf"^(?P<stem>.+)\.(?P<pid>\d+)-(?P<token>[0-9a-f]{{{TMP_TOKEN_HEX}}})\.tmp$"
)


class RegistryLockTimeout(RuntimeError):
    """拿不到注册表写锁（另一写者超时未释放，且锁未到陈旧阈值）。"""


class RegistryCorrupt(RuntimeError):
    """注册表文件存在但读不出来 —— **写入方必须拒绝覆盖**。

    为什么单独一个异常（T4-6.4.4）：`load()` 在坏档时返回空结构是为了只读方（审计/CLI
    `--list`）不崩，但 `record`/`approve`/`rollback` 是「读全表 → 改 → 整表覆盖写」，
    沿用空结构会把原有 `entries`/`history`/`approved` 一次性抹掉（探针实测 2 条旧条目
    全丢，日志只有一行 WARNING）。写入方改用 `load_for_write()` 后，坏档一律抛本异常，
    由人决定是隔离重建还是先抢救。
    """

    def __init__(self, path: Path | str, reason: str) -> None:
        self.path = Path(path)
        self.reason = reason
        super().__init__(f"模型注册表不可用（{self.path}）: {reason}")


def model_dir() -> Path:
    """工件目录（与 `TrainingService.MODEL_DIR` 同一处：quant_server/storage/models）。"""
    return Path(__file__).resolve().parents[3] / "storage" / "models"


def registry_path(base: Optional[Path] = None) -> Path:
    return Path(base or model_dir()) / REGISTRY_NAME


def lock_path(base: Optional[Path] = None) -> Path:
    """写锁文件路径（与注册表同目录，便于同机运维一眼看到"谁在写"）。"""
    path = registry_path(base)
    return path.with_name(path.name + LOCK_SUFFIX)


def _reclaimer_path(path: Path) -> Path:
    """回收者声明文件（`<lock>.break`）：同一把陈旧锁同时只允许一个进程回收。"""
    return path.with_name(path.name + ".break")


def _release_claim(claim: Path) -> None:
    try:
        claim.unlink()
    except OSError:
        pass


_WARNED_CLAIMS: set = set()


def _warn_claim_failure(claim: Path, exc: BaseException) -> None:
    """回收声明抢失败只**每个锁路径**告警一次（评审二轮 S3：10ms 轮询会刷屏）。"""
    key = str(claim)
    if key in _WARNED_CLAIMS:
        logger.debug("抢回收者声明仍失败（已告警过）: %s: %s", claim, exc)
        return
    _WARNED_CLAIMS.add(key)
    logger.warning("抢回收者声明失败（本轮不回收陈旧锁）: %s: %s", claim, exc)


def _acquire_reclaimer(path: Path, stale_after: float) -> Optional[Path]:
    """抢"回收者"身份（`O_EXCL`）。抢不到返回 None：别人正在回收，让给他。

    声明文件本身也可能因进程崩溃残留，超过 `stale_after` 就清掉重来。
    """
    claim = _reclaimer_path(path)
    try:
        fd = os.open(claim, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        try:
            age = time.time() - claim.stat().st_mtime
        except OSError:
            return None
        if age > stale_after:
            _release_claim(claim)
        return None
    except OSError as exc:  # 权限/磁盘异常：本轮不回收，但要留痕（评审 S3）
        _warn_claim_failure(claim, exc)
        return None
    try:
        os.close(fd)
    except OSError:
        pass
    return claim


def _break_if_stale(path: Path, stale_after: float) -> bool:
    """锁存在且超过 `stale_after` 秒 → 视为持有者已死（崩溃/断电），回收并返回 True。

    回收是**危险的**（可能删掉别人刚重建的新鲜锁），因此有三道保护：

    1. 先抢 `<lock>.break` 回收者声明（`O_EXCL`）——同一把锁同时只允许一个回收者，
       避免两个进程各自判定陈旧、互相删对方刚建好的锁（T4-6.3 评审 B1）。
    2. 抢到声明后**重新 stat + 读内容**，与判定时不一致立刻放弃：说明这把锁已经
       被真正的持有者重建过，我们手上的是过期快照。
    3. `unlink` 捕 `PermissionError`——Windows 上另一进程正 open 同一文件时会抛
       WinError 5/32；此时视作"已被处理"，本轮返回 False，由调用方继续轮询。
    """
    try:
        st = path.stat()
    except OSError:
        return False
    age = time.time() - st.st_mtime
    if age <= stale_after:
        return False
    try:
        holder = path.read_text(encoding="ascii", errors="replace").strip()
    except OSError:
        holder = ""

    claim = _acquire_reclaimer(path, stale_after)
    if claim is None:
        return False
    try:
        try:
            st2 = path.stat()
            holder2 = path.read_text(encoding="ascii", errors="replace").strip()
        except FileNotFoundError:
            return True  # 已被别人回收
        except OSError:
            return False
        if (st2.st_mtime_ns, holder2) != (st.st_mtime_ns, holder):
            # 锁已被重建（或内容被改写）：放弃回收，绝不删新鲜锁
            logger.warning("陈旧锁判定后锁已被替换，放弃本轮回收: %s", path)
            return False
        logger.warning(
            "模型注册表写锁已存在 %.0f 秒（持有者「%s」），视为陈旧锁并回收: %s",
            age,
            holder or "未知",
            path,
        )
        try:
            path.unlink()
        except FileNotFoundError:
            pass
        except PermissionError:
            logger.warning("回收陈旧锁时文件仍被占用，本轮放弃（下轮重试）: %s", path)
            return False
        return True
    finally:
        _release_claim(claim)


@contextmanager
def registry_lock(
    base: Optional[Path] = None,
    timeout: Optional[float] = None,
    stale_after: float = STALE_LOCK_SECONDS,
):
    """独占写锁（跨进程 + 跨线程，靠 `O_CREAT|O_EXCL` 的文件存在性）。

    - 拿不到就轮询，超过 `timeout`（默认 `DEFAULT_LOCK_TIMEOUT`）抛
      `RegistryLockTimeout`——**不静默降级为无锁写**，否则又会回到互相覆盖。
    - 释放时校验内容仍是自己的 token：若锁已被别人当陈旧锁回收并重建，
      不动别人的锁（否则会放行第三个写者）。
    """
    path = lock_path(base)
    path.parent.mkdir(parents=True, exist_ok=True)
    wait = DEFAULT_LOCK_TIMEOUT if timeout is None else float(timeout)
    deadline = time.monotonic() + max(wait, 0.0)
    perm_deadline: Optional[float] = None
    token = f"{os.getpid()} {time.time_ns()}"
    fd: Optional[int] = None
    while True:
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            break
        except (FileExistsError, PermissionError) as exc:
            if isinstance(exc, PermissionError):
                # Windows 特有：锁文件的**目录项处于待删除态（delete-pending）**时，
                # `CreateFile`（即 os.open）返回 ERROR_ACCESS_DENIED（PermissionError）
                # 而不是 EEXIST。持有待删除目录项的可能是杀软/索引器/以 delete-share
                # 打开文件的进程——**不断言具体持有者**。语义上它就是「此刻拿不到锁」，
                # 按忙等重试（实测窗口毫秒级，最长 78ms / 1152 次登记）。
                # 但真没权限（只读目录 / ACL）也会报同一个 errno，所以给重试一个
                # 小预算：超了就把原始 PermissionError 抛出去，别熬成“等锁超时”。
                now = time.monotonic()
                if perm_deadline is None:
                    # 预算不得越过调用方给的等锁上限：`timeout < PERMISSION_RETRY_SECONDS`
                    # 时也要在 deadline 先到时抛原始 PermissionError（评审 M2）——
                    # 否则短 timeout 会抛「等锁超时」，而当时根本没人持锁，误导排障。
                    # 上限直接取 deadline：权限窗口可能在等了 0.9s 之后才出现，
                    # 那时 `now + 预算` 会越过 deadline，先撞出「等锁超时」的误导消息
                    # （评审二轮 M2 尾部实测）。取 min(…, deadline) 后仍抛原始异常。
                    perm_deadline = min(now + PERMISSION_RETRY_SECONDS, deadline)
                if now >= perm_deadline:
                    raise
            if _break_if_stale(path, stale_after):
                continue
            if time.monotonic() >= deadline:
                raise RegistryLockTimeout(
                    f"等待模型注册表写锁超时（{wait:.2f}s）: {path}"
                )
            time.sleep(LOCK_POLL_SECONDS)
    try:
        try:
            os.write(fd, token.encode("ascii"))
        except OSError:
            # 写 token 失败（磁盘满 / 句柄异常）：必须删掉自己刚建的空锁，
            # 否则它会以"新鲜锁"身份把所有写者挡住整整 STALE_LOCK_SECONDS（评审 S1）。
            try:
                os.close(fd)
            except OSError:
                pass
            fd = None
            try:
                path.unlink()
            except OSError:
                # unlink 也失败（Windows 上文件仍被别的进程 open）：把 mtime 拨到 0，
                # 让下一个写者**立刻**判定陈旧并回收，而不是被挡满 STALE_LOCK_SECONDS。
                try:
                    os.utime(path, (0, 0))
                except OSError:
                    logger.warning(
                        "写 token 失败且无法清理锁文件（可能需要人工删除）: %s", path
                    )
            raise
        os.close(fd)
        fd = None
        yield path
    finally:
        if fd is not None:  # 写入 token 失败（磁盘满等）
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            current = path.read_text(encoding="ascii", errors="replace").strip()
        except OSError:
            current = None
        if current == token:
            try:
                path.unlink()
            except FileNotFoundError:
                pass
            except PermissionError:
                # Windows：别的进程此刻正 open 这个锁文件（例如陈旧锁判定里的
                # read_text），unlink 报 WinError 32。**不能让它从 finally 冒出**——
                # 否则块内已成功的写入会被调用方当成失败（评审 S2）：
                # 把 mtime 拨到 0 让下一个写者立刻判定陈旧并回收，只留一条 WARNING。
                try:
                    os.utime(path, (0, 0))
                except OSError:
                    # utime 也失败：锁会以**新鲜** mtime 留在盘上，下一个写者要等满
                    # STALE_LOCK_SECONDS 才能回收 —— 必须 ERROR 级别，别谎称已标记。
                    logger.error(
                        "释放锁失败且无法标记陈旧（锁残留，需人工删除）: %s", path
                    )
                else:
                    logger.warning(
                        "释放锁时文件仍被占用，已标记为陈旧待回收: %s", path
                    )
        elif current is not None:
            logger.warning(
                "注册表写锁已被他人接管（原 token「%s」，现「%s」），跳过释放: %s",
                token,
                current or "（空）",
                path,
            )


def artifact_id(path: Path | str) -> str:
    """内容哈希 id（sha256 前 12 位）。同一文件内容 → 同一 id。"""
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return f"sha256:{digest.hexdigest()[:12]}"


def _empty() -> Dict[str, Any]:
    return {
        "version": REGISTRY_VERSION,
        "approved": None,
        "per_strategy": {},
        "entries": {},
        "history": [],
    }


def _sanitize_per_strategy(raw: Any) -> Dict[str, str]:
    """只收 str→str 的键值对；脏条目整条丢弃（注册表被手改坏时不让加载期炸）。"""
    if not isinstance(raw, dict):
        return {}
    out: Dict[str, str] = {}
    for key, value in raw.items():
        if isinstance(key, str) and isinstance(value, str) and key and value:
            out[key] = value
    return out


def _effective_approved(
    data: Dict[str, Any], strategy_id: Optional[str] = None
) -> Tuple[Optional[str], str]:
    """生效指针 `(id, scope)`：策略指针优先，缺省回落到全局 `approved`。

    `scope == "strategy"` 表示该策略有自己的覆盖，`"global"` 表示走到全局指针。
    """
    if strategy_id:
        scoped = (data.get("per_strategy") or {}).get(strategy_id)
        if scoped:
            return scoped, "strategy"
    return data.get("approved"), "global"


def _read_registry(path: Path) -> Dict[str, Any]:
    """唯一读入口：文件不存在 → 空结构；存在但读不出/结构非法 → 抛 `RegistryCorrupt`。

    「结构非法」包括字段类型脏（`history` 非 list、`approved` 非 str/None、条目非对象）：
    这类档虽能解析，但 `rollback`/`approve` 会在 `.get()`/`.append()` 上抛
    `AttributeError`/`TypeError`（T4-6.4.4 评审 S5 实测），因此同样按坏档处理。

    **编码用 `utf-8-sig`**（BOM 透明，T4-6.4.8）：Windows 工具（记事本、
    `Set-Content -Encoding utf8`）会在开头写 `EF BB BF`，正文仍是合法 JSON；
    用 `utf-8` 读会让首个字符变成 U+FEFF 而报
    `JSONDecodeError: Unexpected UTF-8 BOM`，把一个内容完好的档判成坏档。
    `utf-8-sig` 只在**开头**剥 BOM，无 BOM 时与 `utf-8` 等价；非法 UTF-8 字节
    与「BOM + 截断 JSON」仍抛 `ValueError` 子类 → 仍按坏档处理（fail-closed）。
    写路径固定 `encoding="utf-8"`，**不写 BOM**，故 BOM 不会传播。
    """
    if not path.exists():
        return _empty()
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise RegistryCorrupt(path, f"{type(exc).__name__}: {exc}") from exc
    if not isinstance(data, dict):
        raise RegistryCorrupt(path, f"顶层不是对象（实际 {type(data).__name__}）")
    if not isinstance(data.get("entries"), dict):
        raise RegistryCorrupt(
            path, f"entries 不是对象（实际 {type(data.get('entries')).__name__}）"
        )
    bad_entry = next(
        (k for k, v in data["entries"].items() if not isinstance(v, dict)), None
    )
    if bad_entry is not None:
        raise RegistryCorrupt(path, f"条目 {bad_entry!r} 不是对象")
    if "history" in data and not isinstance(data["history"], list):
        raise RegistryCorrupt(
            path, f"history 不是数组（实际 {type(data['history']).__name__}）"
        )
    if "approved" in data and not isinstance(data["approved"], (str, type(None))):
        raise RegistryCorrupt(
            path, f"approved 不是字符串（实际 {type(data['approved']).__name__}）"
        )
    out = _empty()
    out.update({k: data[k] for k in ("approved", "entries", "history") if k in data})
    out["per_strategy"] = _sanitize_per_strategy(data.get("per_strategy"))
    return out


def load(base: Optional[Path] = None) -> Dict[str, Any]:
    """读注册表（**只读容忍**）：不存在或损坏时返回空结构，不抛。

    只给只读方用（`resolve`/`get`/审计/CLI `--list`）。**写入方必须用 `load_for_write()`**——
    否则坏档会被当成空表，下一条写入就把整张表覆盖掉（T4-6.4.4）。
    """
    path = registry_path(base)
    try:
        return _read_registry(path)
    except RegistryCorrupt as exc:
        logger.warning("%s（只读方按空表处理；写入方会拒绝覆盖）", exc)
        return _empty()


def load_for_write(base: Optional[Path] = None) -> Dict[str, Any]:
    """读注册表（**fail-closed**）：坏档抛 `RegistryCorrupt`，绝不返回空表让写者覆盖。

    只给「读全表 → 改 → 整表覆盖写」的三个入口（`record`/`approve`/`rollback`）用。
    """
    return _read_registry(registry_path(base))


def _quarantine_target(path: Path, stamp: str) -> Path:
    """选一个**不存在**的隔离目标名：`<name>.corrupt-<stamp>`，占用则 `-2`/`-3` …

    为什么不用固定名（T4-6.4.7）：时间戳只到秒，同一秒内两次隔离会撞名；撞名时宁可报错也
    不能覆盖——但「报错让人干等一秒」在救援路径上是多余摩擦。序号避让让同秒多次隔离都能落地，
    且单进程内不会覆盖既有备份（`exists()` 预检；外部进程恰好同时创建同名目标的极窄窗口见
    T4-6.4.14）。名字以时间戳定宽开头、序号按**数值**排序（见 `_quarantine_sort_key`）——
    **不是**字典序：`-10` 的字典序在 `-2` 之前。
    """
    base_name = f"{path.name}{CORRUPT_SUFFIX}{stamp}"
    for seq in range(1, MAX_QUARANTINE_SEQUENCE + 1):
        candidate = path.with_name(base_name if seq == 1 else f"{base_name}-{seq}")
        if not candidate.exists():
            return candidate
    raise RegistryCorrupt(
        path,
        f"隔离目标序号已用尽（{MAX_QUARANTINE_SEQUENCE} 个），请先清理 {base_name}* 备份",
    )


def _rename_with_retry(
    src: Path, dst: Path, *, retry_seconds: Optional[float] = None
) -> None:
    """`os.replace(src, dst)`（同卷改名），对读者持句柄导致的 PermissionError 在预算内重试。

    为什么不复用 `_replace_with_retry`（T4-6.4.7）：那个函数的语义是「用 tmp 覆盖目标」，
    失败文案讲「临时文件保留在 …，目标 … 未改动」——隔离场景里所谓的「tmp」其实是**源注册表**
    本身，照那条提示运维会去改名一个不存在的 tmp。这里保留源文件的语义，独立一个最小循环。

    `retry_seconds=None` → `REPLACE_RETRY_SECONDS`；非法值抛 `ValueError`（在改名之前）。
    只重试 `PermissionError`：`FileNotFoundError` 等是真错，立刻抛。预算用
    `time.monotonic()`（不读墙钟，与 `_replace_with_retry` 同口径）。
    """
    budget = (
        REPLACE_RETRY_SECONDS
        if retry_seconds is None
        else _checked_retry_seconds(retry_seconds)
    )
    deadline = time.monotonic() + budget
    while True:
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(REPLACE_POLL_SECONDS)


_QUARANTINE_NAME_RE = re.compile(r"^(\d{8}-\d{6})(?:-(\d+))?$")


def _quarantine_sort_key(path: Path) -> Tuple[int, str, int]:
    """把备份名解析成可排序的 `(是否无法解析, 时间戳, 序号)`。

    为什么不能直接用字符串序（评审 M1 实测）：`-10` 的字典序在 `-2` **之前**，同秒 ≥10 份时
    `prune_quarantine` 会把较新的第 10 份当「最旧」删掉、反而留下较旧的第 2 份。故必须把序号
    当数字比较。解析不出来的名字（人工放置的同前缀文件）排到**最后**——即视为「最新」而保留，
    宁可少删也不误删。
    """
    suffix = path.name.split(CORRUPT_SUFFIX, 1)[-1]
    match = _QUARANTINE_NAME_RE.match(suffix)
    if match is None:
        return (1, suffix, 0)
    return (0, match.group(1), int(match.group(2) or 1))


def _quarantine_backups(base: Optional[Path] = None) -> List[Path]:
    """目录内**本模块生成**的隔离备份，按 `(时间戳, 序号)` 升序（= 从旧到新）。

    只认 `<注册表名>.corrupt-<YYYYmmdd-HHMMSS>[-N]` 这一种命名：同前缀的其它名字（例如人工
    放的 `<名>.corrupt-notes.txt`）**不算备份**——既不计数、也不会被轮转删除。宁可少删。
    """
    path = registry_path(base)
    candidates = path.parent.glob(f"{path.name}{CORRUPT_SUFFIX}*")
    return sorted(
        (
            item
            for item in candidates
            if _QUARANTINE_NAME_RE.match(
                item.name.split(CORRUPT_SUFFIX, 1)[-1]
            )
        ),
        key=_quarantine_sort_key,
    )


def quarantine_backups(base: Optional[Path] = None) -> List[Path]:
    """隔离备份列表（公开只读入口，供 CLI/巡检使用；语义同 `_quarantine_backups`）。

    为什么要有公开版本：CLI 与巡检脚本应只依赖库层**公开**入口（01 约束「CLI 只调库层公开
    入口」），直接调私有函数会让重命名私有函数变成静默破坏。
    """
    return _quarantine_backups(base)


def _warn_if_many_backups(base: Optional[Path] = None) -> None:
    """备份过多时提醒运维清理（**只提醒，不删**）。"""
    backups = _quarantine_backups(base)
    if len(backups) > QUARANTINE_WARN_COUNT:
        logger.warning(
            "隔离备份已累积 %d 份（阈值 %d），最早的是 %s。清理："
            "python quant_server/scripts/ops/model_registry.py --prune-quarantine --keep %d",
            len(backups),
            QUARANTINE_WARN_COUNT,
            backups[0].name,
            QUARANTINE_KEEP_DEFAULT,
        )


def prune_quarantine(
    base: Optional[Path] = None, *, keep: int = QUARANTINE_KEEP_DEFAULT
) -> List[Path]:
    """保留最新 `keep` 份隔离备份、删除更旧的，返回**实际删除**的路径列表。

    这是本模块唯一的破坏性入口，必须由人显式调用（`quarantine()` 绝不隐式清理，因为坏档
    可能含可抢救的 `history`）。只匹配 `<注册表名>.corrupt-*`：注册表本体、`.json.tmp` 与
    同目录其它文件都不在匹配范围内。

    排序用**名字**而不是 mtime：时间戳定宽且单调，复制/解压都不会错序；mtime 会。
    单个删除失败（读者占用）只打 WARNING 并继续——清理是批量运维动作，不该被一份备份卡住。
    """
    if isinstance(keep, bool) or not isinstance(keep, int) or keep < 1:
        raise ValueError(f"保留份数必须是 >= 1 的整数，收到 {keep!r}")
    backups = _quarantine_backups(base)
    doomed = backups[: max(0, len(backups) - keep)]
    removed: List[Path] = []
    for backup in doomed:
        try:
            backup.unlink()
        except OSError as exc:
            logger.warning("隔离备份删除失败（已跳过）：%s：%s", backup, exc)
            continue
        removed.append(backup)
    if removed:
        logger.info("已清理 %d 份隔离备份（保留最新 %d 份）", len(removed), keep)
    return removed


def quarantine(
    base: Optional[Path] = None,
    *,
    now: Optional[datetime] = None,
    retry_seconds: Optional[float] = None,
) -> Path:
    """把读不出来的注册表改名隔离（`model_registry.json.corrupt-<ts>[-N]`）并返回新路径。

    只重命名、不删除、不改内容：坏档可能含可抢救的 `history`，是否需要抢救由人判断。
    源文件不存在也报错（避免误建空备份）；目标名冲突时按序号避让，**单进程内不会覆盖**
    既有备份（`exists()` 预检 + 逐候选；外部进程恰好同时创建同名目标的窗口见 T4-6.4.14）。

    改名会重试（T4-6.4.7 ①）：Windows 上读者（`load`/杀软/外部工具）持有句柄时改名会立刻
    `PermissionError`，而读者窗口通常是毫秒到秒级——`retry_seconds` 预算内重试即可越过。
    预算耗尽仍失败则抛 `RegistryCorrupt`（保留原始 `PermissionError` 文本作原因），
    让运维明确知道「文件没动，可以稍后再试」。
    """
    path = registry_path(base)
    if not path.exists():
        raise RegistryCorrupt(path, "注册表不存在，无需隔离")
    # 预算先校验：非法值必须在动盘之前失败（与 record/approve/rollback 同口径）。
    if retry_seconds is not None:
        _checked_retry_seconds(retry_seconds)
    stamp = (now or datetime.now()).strftime("%Y%m%d-%H%M%S")
    target = _quarantine_target(path, stamp)
    try:
        _read_registry(path)
    except RegistryCorrupt:
        pass
    else:
        logger.warning(
            "注意：%s 当前可正常解析，仍按调用方要求隔离（若属误操作，把备份改回原名即可）",
            path,
        )
    try:
        _rename_with_retry(path, target, retry_seconds=retry_seconds)
    except OSError as exc:
        raise RegistryCorrupt(path, f"隔离重命名失败（目标 {target}）: {exc}") from exc
    logger.warning("模型注册表已隔离到 %s（原路径已空出，可重新 record/approve）", target)
    _warn_if_many_backups(base)
    return target


def _checked_retry_seconds(value: Any) -> float:
    """把调用方给的替换预算归一成 `>= 0` 的有限秒数（T4-6.4.5 的唯一口径）。

    为什么严格报错而不回落默认：`retry_seconds` 只有一个用途——**放宽**默认的 1s 预算。
    若把 `-1`/`nan` 静默当成默认值，调用方会以为「已经放宽了」，实际仍是 1s，
    于是把「参数传错」伪装成「放宽无效」，比直接失败更难查。
    """
    try:
        seconds = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"替换预算必须是数字（秒），收到 {value!r}") from exc
    # `math.isfinite` 不用 `seconds >= 0` 单独判：`nan >= 0` 是 False 会被误判成负数报错，
    # 而 `inf` 会让 deadline 变成无穷远（等于永久重试 + 永久持锁），必须显式拒绝。
    if not math.isfinite(seconds):
        raise ValueError(f"替换预算必须是有限数字（秒），收到 {value!r}")
    if seconds < 0:
        raise ValueError(f"替换预算不能为负：{seconds}")
    return seconds


def _lock_wait_limit(
    timeout: Optional[float], retry_seconds: Optional[float]
) -> Optional[float]:
    """本次写操作该等多久才拿锁（`registry_lock` 的 `timeout` 实参）。

    「替换预算」就是「我持锁的最长时间」：默认等锁只给 `DEFAULT_LOCK_TIMEOUT` 时，
    前面若排了几个**替换失败**的写者（各占一个预算），后来者会在等到锁之前先撞
    `RegistryLockTimeout`——与「失败抛原始 PermissionError」的契约不一致，也会把
    「读者占用目标文件」误报成「锁坏了」（T4-6.4.6 ①）。

    因此 `timeout is None` 时把等锁上限抬到 `DEFAULT_LOCK_TIMEOUT + budget`：至少能
    容纳一个完整预算长度的持锁。**显式 `timeout` 原样返回**——调用方对自己的等待时间
    负责，CLI 的 `max(DEFAULT_LOCK_TIMEOUT, 预算 + 1)` 公式（T4-6.4.5 AC-8）依赖这一点。

    预算**先校验再分支**：显式 `timeout` 也会走到这里，若把校验放在 `timeout is None`
    之后，非法预算就要等拿到锁、进 `save()` 才报错——注册表损坏或锁被占时，调用方先
    看到的是 `RegistryCorrupt`/`RegistryLockTimeout`，而不是约定的 `ValueError`。
    """
    budget = (
        REPLACE_RETRY_SECONDS
        if retry_seconds is None
        else _checked_retry_seconds(retry_seconds)
    )
    if timeout is not None:
        return timeout
    return DEFAULT_LOCK_TIMEOUT + budget


def new_tmp_path(path: Path) -> Path:
    """本次写入专用的临时文件路径（与目标同目录、同卷，名字唯一）。

    为什么不用固定名 `model_registry.json.tmp`（T4-6.4.9）：替换失败后 tmp 被保留，
    但下一次任何写入都会用同名 tmp 覆盖它 —— 探针实测第二次失败后第一次的载荷已
    不可恢复。名字里带 pid 与随机串后，每次写入各占一个名字，失败留下的那份不会被
    后来者踩掉。令牌用 `uuid4().hex[:8]`（32 位随机）而非时间戳：同一毫秒内两次
    写入也不会撞名，且名字长度固定。
    """
    return path.with_name(f"{path.name}.{os.getpid()}-{uuid.uuid4().hex[:TMP_TOKEN_HEX]}.tmp")


def tmp_files(path: Path) -> List[Path]:
    """本注册表的临时文件（诊断 / 清理共用），按名字序返回。

    只认 `<注册表名>.<pid>-<8hex>.tmp`：同目录其它 `.tmp`（含历史固定名
    `model_registry.json.tmp`）一律不返回 —— 清理动作宁可保守，也不替别人删文件。
    """
    stem = path.name
    found: List[Path] = []
    for item in path.parent.glob(f"{stem}.*.tmp"):
        matched = _TMP_NAME_RE.match(item.name)
        if matched is None or matched.group("stem") != stem:
            continue
        found.append(item)
    return sorted(found)


def _prune_stale_tmps(path: Path, *, now: Optional[float] = None) -> List[Path]:
    """删掉本注册表「超过 `TMP_STALE_SECONDS` 未改动」的临时文件（best-effort）。

    只在 `save()` 开头调用，作用是给失败留下的载荷一个自动过期的出口：否则 tmp 会
    无限累积（本 REQ 不做队列，失败载荷靠 ERROR 文案里的人工恢复动作处理）。
    任何单文件失败（stat 失败 / 删不掉）都只 WARNING 跳过，绝不让清理妨碍本次写入。
    """
    current = time.time() if now is None else now
    removed: List[Path] = []
    try:
        candidates = tmp_files(path)
    except OSError as exc:
        # 目录不可读（极端 ACL / 网络盘）时连列表都拿不到：清理必须让路给本次写入。
        logger.warning("注册表临时文件列不出来，跳过清理：%s（%s）", path.parent, exc)
        return removed
    for item in candidates:
        try:
            modified = item.stat().st_mtime
        except OSError as exc:
            logger.warning("注册表临时文件读不到状态，跳过清理：%s（%s）", item, exc)
            continue
        if current - modified <= TMP_STALE_SECONDS:
            continue
        try:
            item.unlink()
        except OSError as exc:
            logger.warning("注册表临时文件删不掉，跳过：%s（%s）", item, exc)
            continue
        removed.append(item)
    if removed:
        logger.warning(
            "已清理 %d 个陈旧注册表临时文件（超过 %.1f 天未改动）：%s",
            len(removed),
            TMP_STALE_SECONDS / 86400.0,
            ", ".join(item.name for item in removed),
        )
    return removed


def _replace_with_retry(
    tmp: Path, path: Path, *, retry_seconds: Optional[float] = None
) -> None:
    """`os.replace(tmp, path)`，对读者持句柄导致的 PermissionError 在预算内重试。

    为什么需要（T4-6.4.3）：Windows 上替换目标被任何进程以「不带 delete 共享」
    的方式打开时，`MoveFileEx(REPLACE_EXISTING)` 报 WinError 5（→PermissionError）。
    读者读注册表只要几毫秒（JSON 只有 KB 级），因此重试即可越过窗口；
    预算耗尽则抛**原始**异常并打一条 ERROR（临时文件保留，便于人工改名恢复）。
    只重试 PermissionError：`FileNotFoundError` 之类是真错，不该被拖成 1s 才报。

    时钟一律用 `time.monotonic()`（T4-6.4.6 ②）：预算是「总耗时上限」，用墙钟会被 NTP
    校时 / 休眠唤醒 / 手改系统时间扭曲——往回跳会让预算提前判耗尽（明明还有时间却放弃），
    往前跳会让写者按住写锁远超预算（把并发写者推成 `RegistryLockTimeout`）。
    与 `registry_lock` 内部同一个钟，替换预算这条链路上只有一套时间语义（锁文件 mtime 年龄
    与锁 token 的 `time_ns()` 仍是文件/唯一性语义，不参与预算）。

    T4-6.4.5：预算可由调用方显式指定（`retry_seconds=None` = 模块常量 1.0s）。
    **库代码不许自己加长退避**——预算与「写者持锁时长」是同一个数，默认放大就会让
    并发写者先撞 `DEFAULT_LOCK_TIMEOUT`（详见 REQ 02 的 D1）。长预算只允许由交互式
    CLI 以显式参数请求，并由 CLI 同步放宽自己的等锁上限。
    """
    budget = (
        REPLACE_RETRY_SECONDS
        if retry_seconds is None
        else _checked_retry_seconds(retry_seconds)
    )
    started = time.monotonic()
    deadline = started + budget
    attempts = 0
    while True:
        attempts += 1
        try:
            os.replace(tmp, path)
            return
        except PermissionError as exc:
            now = time.monotonic()
            if now >= deadline:
                elapsed = now - started
                # 文案里的路径必须绝对（01 红线）：调用方可能传相对 base，
                # resolve() 不要求文件存在，纯做路径规范化。
                abs_tmp = tmp.resolve()
                abs_path = path.resolve()
                if tmp.exists():
                    where = f"临时文件保留在 {abs_tmp}（文件名唯一，后续写入不会覆盖它）"
                else:
                    where = f"临时文件已不在盘上（{abs_tmp}），只能重跑本次写入命令"
                logger.error(
                    "注册表替换被占用，已放弃：重试 %d 次 / 耗时 %.2fs（预算 %.2fs）；"
                    "%s，目标 %s 未改动。恢复：① 占用解除后把临时文件改名覆盖目标"
                    "（或重跑本次写入命令）；② 交互式可放宽预算："
                    "python quant_server/scripts/ops/model_registry.py "
                    "--record <工件> --wait-replace 15。原因：%s",
                    attempts,
                    elapsed,
                    budget,
                    where,
                    abs_path,
                    exc,
                )
                raise
            time.sleep(REPLACE_POLL_SECONDS)


def save(
    data: Dict[str, Any],
    base: Optional[Path] = None,
    *,
    retry_seconds: Optional[float] = None,
) -> Path:
    """原子写注册表；`retry_seconds` 透传给 `_replace_with_retry`（None = 模块常量）。

    失败契约（调用方据此判断盘面状态，不必读实现）：

    - **成功**：目标注册表被整体替换为新内容（先写临时文件再 `os.replace`，读者
      要么看到旧版、要么看到新版，不会看到半截）。
    - **替换失败**（读者持句柄超预算）：目标文件**保持原样**（一个字节都不改）；临时文件
      保留在原位且**名字唯一**（`<注册表名>.<pid>-<8hex>.tmp`，后续写入不会覆盖它；
      `_replace_with_retry` 打一条 ERROR 并给出它的绝对路径与恢复动作）；
      抛出的是最后一次 `os.replace` 的**原始 `PermissionError` 对象**，不是包装异常。
    - **非法 `retry_seconds`**（负数 / `nan` / `inf` / 非数值）：在**写盘前**抛 `ValueError`，
      目标与临时文件都不变——盘面不会留下一个没人认领的临时文件。
    - **其它 `OSError`**（临时文件写不进去 / 目录建不出来）：原样抛给调用方，目标不变。

    T4-6.4.9：写盘前会清掉本注册表「mtime 超过 `TMP_STALE_SECONDS`（7 天）」的临时文件
    （只 WARNING 不抛错），给失败留下的载荷一个自动过期的出口。
    """
    # 先校验再落盘：非法预算必须在写 tmp 之前失败，否则盘面会多出一个没人认领的 .json.tmp
    budget = None if retry_seconds is None else _checked_retry_seconds(retry_seconds)
    path = registry_path(base)
    path.parent.mkdir(parents=True, exist_ok=True)
    _prune_stale_tmps(path)
    tmp = new_tmp_path(path)
    tmp.write_text(
        json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    _replace_with_retry(tmp, path, retry_seconds=budget)
    return path


def record(
    path: Path | str,
    meta: Optional[Dict[str, Any]] = None,
    base: Optional[Path] = None,
    timeout: Optional[float] = None,
    retry_seconds: Optional[float] = None,
) -> Dict[str, Any]:
    """登记一个工件（训练侧调用）。登记 ≠ 审批。

    读改写全程持 `registry_lock`：并发登记否则会互相覆盖（后写者抹掉先写者条目）。

    注意：内容哈希 `artifact_id()` 在**锁外**计算（10MB 工件约 100ms，不该占着锁）。
    代价是极端情况下"登记的 sha"与"最终落盘内容"可能不一致——工件在哈希之后被
    覆盖时可复现；`resolve()` 每次加载都会重算并与 id 比对，因此不会加载错内容。
    """
    path = Path(path)
    aid = artifact_id(path)
    with registry_lock(base, _lock_wait_limit(timeout, retry_seconds)):
        data = load_for_write(base)  # 坏档 fail-closed，不拿空表覆盖旧历史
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
        save(data, base, retry_seconds=retry_seconds)
    return entry


def get(aid: str, base: Optional[Path] = None) -> Optional[Dict[str, Any]]:
    return load(base)["entries"].get(aid)


def resolve(
    requested_id: Optional[str] = None,
    base: Optional[Path] = None,
    allow_unapproved: bool = False,
    strategy_id: Optional[str] = None,
) -> Tuple[Optional[Path], Optional[Dict[str, Any]], str]:
    """解析要加载的工件。返回 (path, entry, reason)。

    - 指定 id 但不存在 / 文件缺失 / 内容已变（哈希不符）→ (None, None, 原因)
    - 未指定 id → 用 approved；注册表存在但无 approved → (None, None, 原因)
    - **指定 id 但该 id 不是 approved → 默认拒绝**（`allow_unapproved=True` 才放行，
      仅供本地调试；生产路径永远用默认值，否则审批可被 `model_id` 参数绕过）
    - 注册表不存在 → (None, None, "no-registry")；若同时指定了 id，则**不可回退**
      到 legacy 盘点（无法核验，直接报错）
    - 传了 `strategy_id` → 生效指针先看 `per_strategy[strategy_id]`，没有才回落到
      全局 `approved`（策略没配置覆盖时行为与不传完全一致）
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
    approved, _scope = _effective_approved(data, strategy_id)
    aid = requested_id or approved
    if not aid:
        if strategy_id:
            return (
                None,
                None,
                f"未审批：注册表存在但策略 {strategy_id} 与全局都没有 approved 工件（先 approve）",
            )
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
    timeout: Optional[float] = None,
    strategy_id: Optional[str] = None,
    retry_seconds: Optional[float] = None,
) -> Dict[str, Any]:
    """把某个已登记工件设为线上审批版本（记入 history 以便回滚）。

    传 `strategy_id` 时只写该策略的覆盖指针（`per_strategy[strategy_id]`），
    全局 `approved` 与其他策略的指针都不动；history 条目会带 `"strategy"` 键，
    以便 `rollback(strategy_id=...)` 只在同一作用域里反向扫描。
    """
    with registry_lock(base, _lock_wait_limit(timeout, retry_seconds)):
        data = load_for_write(base)  # 坏档 fail-closed
        if aid not in data["entries"]:
            raise KeyError(f"未登记的工件 id: {aid}")
        if strategy_id:
            scoped = data.setdefault("per_strategy", {})
            old = scoped.get(strategy_id)
            if old != aid:
                # 与全局路径同规矩：首次审批也入 history（`from=None`）
                data.setdefault("history", []).append(
                    {"from": old, "to": aid, "actor": actor, "strategy": strategy_id,
                     "at": datetime.now().isoformat(timespec="seconds")}
                )
            scoped[strategy_id] = aid
            save(data, base, retry_seconds=retry_seconds)
            return {"approved": aid, "previous": old, "strategy": strategy_id}
        old = data.get("approved")
        if old != aid:
            # 首次审批也入 history（`from=None`），否则"审批能被回滚"只在第二次之后才成立
            data.setdefault("history", []).append(
                {"from": old, "to": aid, "actor": actor,
                 "at": datetime.now().isoformat(timespec="seconds")}
            )
        data["approved"] = aid
        save(data, base, retry_seconds=retry_seconds)
    return {"approved": aid, "previous": old}


def rollback(
    actor: str = "operator",
    base: Optional[Path] = None,
    target: Optional[str] = None,
    timeout: Optional[float] = None,
    strategy_id: Optional[str] = None,
    retry_seconds: Optional[float] = None,
) -> Dict[str, Any]:
    """回滚：回到"当前 approved 是由哪一次审批产生的"之前的状态。

    历史里既有审批也有回滚记录，若只取 `history[-1]["from"]`，连续回滚会在
    A→B→C 之后得到 B→C（回摆）。正确做法是**反向扫描最后一条非 rollback、
    且 `to` 等于当前 approved 的审批记录**，取它的 `from`。

    传 `strategy_id` 时只回该策略的指针，且反向扫描只认 `history` 里
    `strategy == strategy_id` 的记录；全局路径只认**没有** `strategy` 键的记录。
    两个作用域互不干扰（AC-8）。
    """
    with registry_lock(base, _lock_wait_limit(timeout, retry_seconds)):
        data = load_for_write(base)  # 坏档 fail-closed
        history: List[Dict[str, Any]] = list(data.get("history") or [])
        if strategy_id:
            old = (data.get("per_strategy") or {}).get(strategy_id)
        else:
            old = data.get("approved")

        def _same_scope(item: Dict[str, Any]) -> bool:
            if strategy_id:
                return item.get("strategy") == strategy_id
            return item.get("strategy") in (None, "")

        if target is None:
            if not history:
                raise KeyError("没有可回滚的历史记录")
            matched = False
            for item in reversed(history):
                if item.get("rollback") or not _same_scope(item):
                    continue
                if item.get("to") == old:
                    target = item.get("from")
                    matched = True
                    break
            if not matched or (target is None and not strategy_id):
                where = f"策略 {strategy_id} " if strategy_id else ""
                raise KeyError(f"没有与当前 {where}approved 对应的历史记录，无法推断回滚目标")
            if strategy_id and target is None:
                # 回滚到「该策略首次审批之前」= 删掉覆盖键 → 该策略回落全局 approved。
                # 全局路径保持原语义（无 approved 不可回滚），避免放宽审批面。
                data.setdefault("per_strategy", {}).pop(strategy_id, None)
                data.setdefault("history", []).append(
                    {"from": old, "to": None, "actor": actor, "rollback": True,
                     "strategy": strategy_id,
                     "at": datetime.now().isoformat(timespec="seconds")}
                )
                save(data, base, retry_seconds=retry_seconds)
                return {"approved": None, "previous": old, "strategy": strategy_id,
                        "cleared": True}
        if target not in data["entries"]:
            raise KeyError(f"目标 id 未登记: {target}")
        record_entry: Dict[str, Any] = {
            "from": old,
            "to": target,
            "actor": actor,
            "rollback": True,
            "at": datetime.now().isoformat(timespec="seconds"),
        }
        if strategy_id:
            record_entry["strategy"] = strategy_id
            data.setdefault("per_strategy", {})[strategy_id] = target
        else:
            data["approved"] = target
        data.setdefault("history", []).append(record_entry)
        save(data, base, retry_seconds=retry_seconds)
    result: Dict[str, Any] = {"approved": target, "previous": old}
    if strategy_id:
        result["strategy"] = strategy_id
    return result
