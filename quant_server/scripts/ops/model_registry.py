"""模型工件注册表运维 CLI（T4-6 / 17 号 §3-1）。

用法（仓库根或 quant_server 下都行）：

    python quant_server/scripts/ops/model_registry.py --list
    python quant_server/scripts/ops/model_registry.py --record quant_server/storage/models/etf_bottom_v3_20261127.joblib
    python quant_server/scripts/ops/model_registry.py --approve sha256:ab12cd34ef56 --actor zhangsan
    python quant_server/scripts/ops/model_registry.py --rollback
    python quant_server/scripts/ops/model_registry.py --show

审批语义：只有 `approved` 指向的工件会被策略自动加载；登记不代表审批。
"""

from __future__ import annotations

import argparse
import math
import sys
from pathlib import Path
from typing import Dict, Optional, Sequence, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from modules.strategy.services import model_registry as reg  # noqa: E402

# `--wait-replace` 的 argparse dest（T4-6.4.10）。
# 单点定义的理由：代码里用 `getattr(args, <名字>, None)` 取开关，argparse 的 dest 一旦
# 改名，`getattr` 会静默拿到 `None` → 预算被无声丢弃（写者仍按 1s 重试，人却以为已放宽）。
# 因此名字只能从这里来，并由 `test_ops_model_registry_fmt.py` 的 AST 用例断言
# 「源码里所有 `getattr(args, "<字面量>", …)` 的名字都必须是 parser 的 dest」。
WAIT_REPLACE_DEST = "wait_replace"


def _best_iteration_text(entry: dict) -> str:
    """把登记条目的 `best_iteration` 转成可读文本（T4-5.1.4.1）。

    T4-5.1.4 之前登记的条目**没有这个键**（现网 4 个 legacy 条目都是），
    所以这里一律用 `.get()`：缺键显示 `-`，而不是抛 `KeyError` 或显示 0。

    关于 `0`：LightGBM 未启用早停时 `best_iteration_ == 0`，但训练侧
    `_best_iteration_of` / `_clean_best_iteration` 会把 `<= 0` 视为「没有真实树数」
    并回退到 `n_estimators_` 或 `None`，**所以正常登记不会写入 0**。
    这里仍保留 `0 -> "0"`：一是防御手工/外部写入，二是避免用
    `entry.get(...) or "-"` 这类真值兜底——那会把任何 0 都当成缺失。
    """
    value = entry.get("best_iteration")
    if isinstance(value, bool) or value is None:
        return "-"
    if isinstance(value, int):
        return str(value) if value >= 0 else "-"
    if isinstance(value, float):
        # 整数值的 float（JSON 可能把 8 反序列化成 8.0）按整数显示；其余视为脏值
        if value.is_integer() and value >= 0:
            return str(int(value))
        return "-"
    return "-"


def _fmt(entry: dict, approved: str) -> str:
    mark = "*" if entry.get("id") == approved else " "
    return (
        f"{mark} {entry.get('id')}  {entry.get('label_type') or '-'}  "
        f"num_class={entry.get('num_class')}  auc_val={entry.get('auc_val')}  "
        f"best_iteration={_best_iteration_text(entry)}  "
        f"{entry.get('file')}  recorded_at={entry.get('recorded_at')}"
    )


def _build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="模型工件注册表（登记/审批/回滚）")
    ap.add_argument("--list", action="store_true", help="列出全部登记工件（* = 当前 approved）")
    ap.add_argument("--show", action="store_true", help="显示注册表原始内容")
    ap.add_argument("--record", metavar="PATH", help="登记一个工件文件")
    ap.add_argument("--approve", metavar="ID", help="审批某个 id 为线上版本")
    ap.add_argument("--rollback", action="store_true", help="回滚到上一个 approved")
    ap.add_argument("--target", metavar="ID", help="回滚到指定 id（配合 --rollback）")
    ap.add_argument(
        "--quarantine",
        action="store_true",
        help=(
            "把读不出来的注册表改名隔离（.corrupt-<时间戳>，同秒冲突自动加 -2/-3…），"
            "之后可重新 record/approve"
        ),
    )
    ap.add_argument(
        "--prune-quarantine",
        action="store_true",
        help="清理旧的隔离备份，只保留最新 --keep 份（唯一的删除入口，需显式调用）",
    )
    ap.add_argument(
        "--keep",
        metavar="N",
        type=_keep_arg,
        default=None,
        help=(
            f"配合 --prune-quarantine：保留最新 N 份备份（默认 {reg.QUARANTINE_KEEP_DEFAULT}）"
        ),
    )
    ap.add_argument(
        "--actor",
        default=argparse.SUPPRESS,
        help=(
            "操作人（写入 history；只对 --approve / --rollback 有意义）。"
            "未给时按 operator 记录"
        ),
    )
    ap.add_argument(
        f"--{WAIT_REPLACE_DEST.replace('_', '-')}",
        dest=WAIT_REPLACE_DEST,
        metavar="SECONDS",
        type=_seconds_arg,
        default=None,
        help=(
            f"放宽「替换注册表」的重试预算（秒，{seconds_range_span()}；默认用库内 1s）。"
            "对 --record/--approve/--rollback 生效（等锁上限同步放宽），"
            "也作用于 --quarantine 的改名重试。只读动作（--list/--show）不接受该开关。"
            "长预算会按住写锁同样久：服务端正在写时不要用。"
        ),
    )
    ap.add_argument(
        "--strategy",
        metavar="NAME",
        help="只作用于该策略实例的指针（配合 --approve/--rollback；--list 时按该策略标注 *）",
    )
    return ap


def _lock_timeout_hint(exc: Exception) -> str:
    """把 `RegistryLockTimeout` 翻成运维能照着做的一行提示（T4-6.4）。

    此前该异常直接冒泡到 `__main__`：运维看到的是一段回溯 + 退出码 1，
    与「参数写错」「文件不存在」不可区分，而真正有用的信息只有一条——
    **另一进程正在写注册表，等一下再试**。
    """
    return (
        f"注册表被另一进程占用（{exc}）\n"
        f"稍后重试；若持续存在请检查 {reg.lock_path()} 是否残留"
        f"（陈旧锁会在 {reg.STALE_LOCK_SECONDS:.0f}s 后自动回收）"
    )


# `--wait-replace` 取值错误的文案（T4-6.4.23：单一来源）。
#
# 同一句文案有两处入口：CLI 入参校验（`_seconds_arg`，拿原始字符串）与运行期护栏
# （`_seconds_problem`，拿已解析的数值）。两处各自写字面量时，加个前缀/换个标点就会
# 悄悄变成两套措辞——T4-6.4.10 修过一次同类漂移。故抽成常量，并由
# `tests/scripts/test_ops_model_registry_seconds_msgs.py` 的 AST 守卫锁死「各出现 1 次」。
#
# 常量里**不带开关名**（T4-6.4.40）：开关名由两处入口各自加一次——
#   CLI：argparse 自动前缀 `argument --wait-replace:`；
#   运行期：`_wait_replace_value_message` 的包装句 `--wait-replace 取值非法（…）`。
# 常量自己再带一份前缀，运行期就会出现 `--wait-replace 取值非法（--wait-replace …）`。
#
# 区间也单源（T4-6.4.44）：上下限只在 `SECONDS_MIN` / `SECONDS_MAX` 写一次，
# 区间文字分两种形态，各有唯一产出者：
#   - `seconds_range_span()` → `0~60`（不带单位，用于「（秒，0~60；…）」这类自带单位的句子）；
#   - `seconds_range_text()` → `0~60 秒`（带单位，用于越界句、溢出句、包装句）。
# 三个句子使用者都调 `seconds_range_text()`，改上限只需改 `SECONDS_MAX`——句子与判定同时变。
SECONDS_MIN = 0.0
SECONDS_MAX = 60.0


def seconds_range_span() -> str:
    """`--wait-replace` 区间的纯数字形式（`0~60`，不含单位）。

    单独抽出来是因为 `--help` 的原句已经是「（秒，0~60；…）」，单位在外面——
    直接把带单位的 `seconds_range_text()` 塞进去会渲染成「（秒，0~60 秒；…）」，
    多出一个「秒」（评审 M1 发现，T4-6.4.44）。
    """
    return f"{SECONDS_MIN:g}~{SECONDS_MAX:g}"


def seconds_range_text() -> str:
    """`--wait-replace` 取值区间的人读形式（由 `SECONDS_MIN`/`SECONDS_MAX` 派生）。

    唯一产出「0~60 秒」这段文字的地方：以前 `SECONDS_OUT_OF_RANGE` 与包装句各写一份，
    改上限要同时改两处，漏一处就出现「拒绝 61 却说按 0~60 给」的自相矛盾（T4-6.4.44）。
    """
    return f"{seconds_range_span()} 秒"


# 导入时快照：仅供文档/展示与「默认值」断言；**行为路径一律调 `seconds_range_text()`**
# （快照不跟随 `SECONDS_MAX` 的变更，联动用例须直接调函数）。
SECONDS_RANGE_TEXT = seconds_range_text()

SECONDS_NOT_NUMBER = "不是数字（秒）"
SECONDS_NOT_FINITE = "必须是有限数字（秒）"


def _seconds_problem(value: object) -> str | None:
    """`--wait-replace` 取值的问题描述（`None` = 合法）。T4-6.4.21

    CLI 入口（`_seconds_arg`）与运行期护栏（`_wait_replace_value_message`）共用本函数：
    两处各写一套区间/文案，口径迟早漂移——T4-6.4.10 正是修过一次同类问题。

    `bool` 显式判非法：`float(True) == 1.0`，不拦就会让 `--wait-replace True` 静默变成「1 秒」。
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return f"{SECONDS_NOT_NUMBER}：{value!r}"
    try:
        number = float(value)
    except OverflowError:
        # 超大 int（10**309 起）转 float 会抛 OverflowError：不在这里拦，异常会冒到
        # main() 之外变成 traceback（T4-6.4.21 评审 M1）。文案刻意不插值 value!r ——
        # 10**5000 的十进制表示超过 Python 3.11 的 4300 位上限，插值本身会抛 ValueError。
        return f"取值区间 {seconds_range_text()}，收到超出浮点范围的整数"
    if not math.isfinite(number):
        return f"{SECONDS_NOT_FINITE}：{value!r}"
    if not SECONDS_MIN <= number <= SECONDS_MAX:
        return f"取值区间 {seconds_range_text()}，收到 {value!r}"
    return None


def _seconds_arg(text: str) -> float:
    """`--wait-replace` 的入参校验（CLI 是唯一允许放宽预算的入口，必须显式给对）。

    区间上限见 `SECONDS_MAX`（默认 60s）：再长就等于「让写者按住锁一分钟」，与它想解决的
    「读者长驻」不成比例
    （真实场景是杀软/备份的秒级扫描）。`nan`/`inf` 会被 `math.isfinite` 拦下——
    `inf` 会让重试预算无穷（`_checked_retry_seconds` 也会拒，但这里先给出用法错误更友好）。

    取值判定统一走 `_seconds_problem`（T4-6.4.21）：运行期护栏用同一个函数，
    两条入口的区间与文案因此不可能漂移。
    """
    try:
        value = float(text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"{SECONDS_NOT_NUMBER}：{text!r}") from exc
    problem = _seconds_problem(value)
    if problem is not None:
        raise argparse.ArgumentTypeError(problem)
    return value


def _keep_arg(text: str) -> int:
    """`--keep` 的入参校验（T4-6.4.7）。

    只接受 >= 1 的整数：`0`/负数会让 `prune_quarantine` 删掉全部备份——这是本 CLI 唯一的
    破坏性动作，误敲 `--keep 0` 不该被默默执行。上限 10000 只是防手滑多敲几个零。
    """
    try:
        value = int(text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"不是整数：{text!r}") from exc
    if value < 1:
        raise argparse.ArgumentTypeError(f"--keep 至少为 1，收到 {text!r}")
    if value > 10000:
        raise argparse.ArgumentTypeError(f"--keep 过大（上限 10000），收到 {text!r}")
    return value


def _replace_hint(exc: Exception) -> str:
    """预算内没换成 → 说清「为什么」和「下一步敲什么」（T4-6.4.5）。"""
    return (
        f"注册表替换在预算内未成功（读者仍持有文件句柄）：{exc}\n"
        f"下一步：① 先确认没有别的进程在读/写 {reg.registry_path()}；"
        f"② 交互式重试并放宽替换预算 ——\n"
        f"  python quant_server/scripts/ops/model_registry.py --record <工件> --wait-replace 15\n"
        f"（服务端正同时写注册表时不要放宽：长预算会按住写锁同样久，"
        f"其他写者会撞 {reg.DEFAULT_LOCK_TIMEOUT:.0f}s 的等锁超时）"
    )


def _corrupt_hint(exc: Exception) -> str:
    """把 `RegistryCorrupt` 翻成「发生了什么 / 为什么不能写 / 下一步敲什么」（T4-6.4.4）。"""
    return (
        f"{exc}\n"
        f"写入已拒绝：注册表存在但读不出来，此时继续写会把 entries/history/approved 整表覆盖掉。\n"
        f"下一步：先备份坏档再重建 ——\n"
        f"  python quant_server/scripts/ops/model_registry.py --quarantine\n"
        f"（只改名保留为 {reg.REGISTRY_NAME}{reg.CORRUPT_SUFFIX}<时间戳>，不删除、不改内容；"
        f"如需抢救 history 请先人工查看该文件）"
    )


# T4-6.4.41：内部调用方看到的异常要能区分「用户敲错」与「调用路径漏了护栏」。
# 判定与护栏措辞仍只有一处（`_wait_replace_value_message`），这里只加名牌。
WRITE_KWARGS_CONTRACT_PREFIX = (
    "内部契约违例（_write_kwargs 收到的取值未过 main() 护栏）："
)


def _write_kwargs(args: argparse.Namespace) -> dict:
    """写操作的额外关键字参数（T4-6.4.5）。

    不传 `--wait-replace` 时返回**空 dict**：调用形状与改动前逐字一致（`record(path)`），
    这样任何按位置/固定签名替换 `reg.record` 的老代码与用例都不受影响。

    传了则同时放宽「替换预算」与「本次 CLI 的等锁上限」——只放宽预算时，写者会先撞
    10s 的等锁超时，报出「另一进程正在写注册表」，而真正的原因是自己在重试替换。

    私有契约（T4-6.4.24）：只接受**已校验**的取值。`main()` 的护栏已在 CLI 路径上生效，
    但它是唯一把取值带进 `retry + 1.0` 的入口——直接构造 `Namespace` 调用时，非法值过去会
    traceback（`"abc"`）或静默算出错预算（`-1`/`61`/`nan`/`inf`/`True`）。故这里再校验一次，
    复用 `_wait_replace_value_message` 保证与 CLI 用户看到的是同一句话。

    异常契约（T4-6.4.41）：非法取值抛 `ValueError`，消息是
    `WRITE_KWARGS_CONTRACT_PREFIX` + 护栏整句 —— 前缀说明「这是**内部契约违例**（调用方本该
    先过 `main()` 的护栏）」，整句保证判定与措辞仍单源。CLI 用户在 `main()` 就拿到 `rc=2`，
    永远看不到这条异常，故用户可见文案零变化。
    """
    retry = getattr(args, WAIT_REPLACE_DEST, None)
    if retry is None:
        return {}
    problem = _wait_replace_value_message(args)
    if problem is not None:
        raise ValueError(WRITE_KWARGS_CONTRACT_PREFIX + problem)
    return {
        "timeout": max(reg.DEFAULT_LOCK_TIMEOUT, retry + 1.0),
        "retry_seconds": retry,
    }


def _command(args: argparse.Namespace) -> int:
    path = reg.registry_path()
    extra = _write_kwargs(args)
    # T4-6.4.20：`--actor` 用 SUPPRESS 默认值，「没给」时这里兜底回 operator，
    # 写进 history 的内容与改动前逐字一致。
    actor = getattr(args, "actor", None) or "operator"
    if args.prune_quarantine:
        keep = args.keep if args.keep is not None else reg.QUARANTINE_KEEP_DEFAULT
        # 先报「要保留几份、原有几份」，再执行——删除动作要留下可复查的痕迹。
        existing = reg.quarantine_backups()
        print(f"隔离备份共 {len(existing)} 份，保留最新 {keep} 份")
        removed = reg.prune_quarantine(keep=keep)
        for backup in removed:
            print(f"  已删除 {backup.name}")
        print(f"已清理 {len(removed)} 份，剩余 {len(existing) - len(removed)} 份")
        return 0
    if args.quarantine:
        retry = getattr(args, WAIT_REPLACE_DEST, None)
        target = (
            reg.quarantine()
            if retry is None
            else reg.quarantine(retry_seconds=retry)
        )
        print(f"已隔离到：{target}")
        print("原路径已空出；可重新 --record 登记，或把备份文件人工改回后排查损坏原因。")
        backups = reg.quarantine_backups()
        if len(backups) > reg.QUARANTINE_WARN_COUNT:
            print(
                f"提示：隔离备份已累积 {len(backups)} 份，可清理："
                f"--prune-quarantine --keep {reg.QUARANTINE_KEEP_DEFAULT}"
            )
        return 0
    if args.record:
        entry = reg.record(Path(args.record), **extra)
        print(f"已登记 {entry['id']} → {entry['file']}（未审批，加载前需 --approve）")
        return 0
    if args.approve:
        result = reg.approve(
            args.approve, actor=actor, strategy_id=args.strategy, **extra
        )
        scope = f"策略 {args.strategy} " if args.strategy else ""
        prev = result["previous"] or "（无）"
        print(f"{scope}approved: {result['approved']}（上一个：{prev}）")
        return 0
    if args.rollback:
        result = reg.rollback(
            actor=actor, target=args.target, strategy_id=args.strategy, **extra
        )
        scope = f"策略 {args.strategy} " if args.strategy else ""
        prev = result["previous"] or "（无）"
        print(f"{scope}rolled back: {result['approved']}（原：{prev}）")
        return 0
    if args.show:
        print(path.read_text(encoding="utf-8") if path.exists() else "（注册表不存在）")
        return 0

    data = reg.load()
    approved, scope = reg._effective_approved(data, args.strategy)
    approved = approved or ""
    if args.strategy:
        print(f"注册表：{path}")
        print(f"生效指针（策略 {args.strategy}）：{approved or '（无）'}（来源：{scope}）")
    else:
        print(f"注册表：{path}")
        print(f"工件数：{len(data['entries'])}   approved：{approved or '（无，策略将 fail-closed）'}")
    for entry in data["entries"].values():
        print(_fmt(entry, approved))
    scoped_map = data.get("per_strategy") or {}
    if scoped_map:
        print(f"per_strategy 覆盖：{len(scoped_map)} 条")
        for name, aid in sorted(scoped_map.items()):
            print(f"  - {name} → {aid}")
    if data.get("history"):
        print(f"历史：{len(data['history'])} 条（最近：{data['history'][-1]}）")
    return 0


FILE_PATH_DESTS: Tuple[str, ...] = ("record",)
"""读工件文件的子命令 dest 列表（T4-6.4.42）。

新增一个「读工件文件」的子命令时**只改这里**：
① `_record_target_message()` 会为它做「文件不存在 / 不是文件」的预检；
② `main()` 的 `except FileNotFoundError` 会把它转成 rc=2 的一行提示。

两处都只读这张表，不得再出现 dest 名字面量。用例守的是两件事：
① 表里每一项都是 parser 真实存在、且 `metavar="PATH"` 的参数（把收 id 的 dest 写进来会误拦）；
② 反过来，parser 里所有 `metavar="PATH"` 的参数都必须在表里（新增读文件参数忘了登记会红）。
"""


def _record_target_message(args: argparse.Namespace) -> Optional[str]:
    """工件文件路径守卫（T4-6.4.39 起，T4-6.4.42 起按 `FILE_PATH_DESTS` 表生效）。

    函数名沿用 `_record_target_message`：T4-6.4.39 的 `fake_record_path` marker fixture
    与既有用例按这个名字打桩，改名会让它们一起失效（属另一层重构）。

    为什么在 CLI 层拦：库层 `artifact_id()` 对不存在的路径抛 `FileNotFoundError`
    （traceback + 退出码 1），对目录在 Windows 上抛 `PermissionError`（会被
    `_replace_hint` 误指成「替换预算不足」，指引方向全错）。两者都是用法错误
    （路径打错 / 还没训练完），应给一行下一步 + 退出码 2。
    """
    for dest in FILE_PATH_DESTS:
        raw = getattr(args, dest, None)
        if not raw:
            continue
        path = Path(raw)
        if path.is_file():
            continue
        if path.exists():
            return (
                f"--{dest} 指向的不是文件：{raw}"
                "（目录不能当工件登记）。下一步：给出 .joblib 文件本身的完整路径。"
            )
        return (
            f"--{dest} 指向的工件不存在：{raw}"
            "。下一步：确认路径拼写，或先跑训练让工件落到 storage/models/ 下。"
        )
    return None


def _pending_file_path_dest(args: argparse.Namespace) -> Optional[str]:
    """兜底分支要提示的那个 dest：按 `FILE_PATH_DESTS` 的声明顺序取第一个非空值。

    抽成函数是为了让「多个 dest 同时给值时取哪一个」可被测——顺序本身是契约
    （表里靠前的 dest 先声明、先提示），写成内联 `next(...)` 时无法用用例钉住。
    """
    for dest in FILE_PATH_DESTS:
        if getattr(args, dest, None):
            return dest
    return None


def _missing_record_hint(exc: OSError, dest: str = "record") -> str:
    """读工件文件时找不到文件的兜底提示（T4-6.4.39 起，T4-6.4.42 起带 dest）。

    `dest` 默认 `"record"`：既有调用方与用例按单参调用，行为逐字不变；
    兜底分支会传命中的那个 dest，避免「--approve 缺文件却提示 --record」的误导。
    """
    name = getattr(exc, "filename", None) or "（路径未知）"
    return (
        f"--{dest} 指向的工件不存在：{name}"
        "。下一步：确认路径拼写，或先跑训练让工件落到 storage/models/ 下。"
    )


_WRITE_ATTRS = ("record", "approve", "rollback")
_ACTION_ATTRS = ("list", "show", *_WRITE_ATTRS, "quarantine", "prune_quarantine")
_ACTION_FLAGS = {
    "list": "--list",
    "show": "--show",
    "record": "--record",
    "approve": "--approve",
    "rollback": "--rollback",
    "quarantine": "--quarantine",
    "prune_quarantine": "--prune-quarantine",
}


def _usage_conflict(args: argparse.Namespace) -> str | None:
    """用法层互斥检查（T4-6.4.7）。

    为什么要把「一次只做一件事」显式拦住：`_command` 是按固定顺序 if-return 的，多个动作同时
    给出时**只有排在前面的那个生效**，后面的被静默丢弃。`--quarantine --prune-quarantine`
    这类组合尤其危险——人以为先隔离再清理，实际只隔离了，备份一份没删（或反过来）。
    """
    chosen = [attr for attr in _ACTION_ATTRS if getattr(args, attr, None)]
    if len(chosen) > 1:
        flags = "、".join(_ACTION_FLAGS[attr] for attr in chosen)
        return f"一次只能做一件事，收到：{flags}"
    if getattr(args, "keep", None) is not None and not args.prune_quarantine:
        return "--keep 只能配合 --prune-quarantine 使用"
    if args.prune_quarantine and getattr(args, WAIT_REPLACE_DEST, None) is not None:
        return "--wait-replace 对 --prune-quarantine 无意义（清理备份不涉及注册表替换）"
    if getattr(args, WAIT_REPLACE_DEST, None) is not None and not (
        _is_write_op(args) or args.quarantine
    ):
        # T4-6.4.10：此前 `--list --wait-replace 5` 会正常退出 0（开关被静默丢掉），
        # 运维容易误以为「已经放宽重试并放行」。只读动作没有任何重试可放宽 → 判用法错误。
        return (
            "--wait-replace 只能配合 --record/--approve/--rollback/--quarantine 使用"
            "（--list/--show 不涉及注册表替换或改名，给了也不会被用到）"
        )
    return _modifier_conflict(args)


# 修饰参数 ↔ 动作的适用面（T4-6.4.20）。
# 为什么要有这张表：`--target` / `--actor` / `--strategy` 都只对部分动作有意义，
# 而 `_command()` 是按固定顺序 if-return 的 —— 不适用的组合此前**静默退出 0**，
# 运维会以为「登记进某策略的指针」「审计日志里留了操作人」真的生效了。
_MODIFIER_ACTIONS: Dict[str, Tuple[Optional[str], ...]] = {
    # 回滚目标只对 --rollback 有意义；单独出现（无动作）走默认列表分支，也不用它。
    "target": ("rollback",),
    # 操作人写进 history，只有真正写历史的两条路会落盘。
    "actor": ("approve", "rollback"),
    # 策略指针既可读（--list / 默认列表）也可写（--approve / --rollback）。
    "strategy": ("approve", "rollback", "list", None),
}

_MODIFIER_FLAGS = {
    "target": "--target",
    "actor": "--actor",
    "strategy": "--strategy",
}

_MODIFIER_NOTES = {
    "target": "--target 只能配合 --rollback 使用（其它动作不使用回滚目标）",
    "actor": "--actor 只对会写 history 的动作有意义（--approve / --rollback）",
    "strategy": (
        "--strategy 只配合 --approve / --rollback / --list 使用"
        "（--record 不写策略指针；--show / --quarantine / --prune-quarantine 不读也不写）"
    ),
}


def _modifier_conflict(args: argparse.Namespace) -> Optional[str]:
    """修饰参数给了但当前动作用不上 → 一行用法错误（T4-6.4.20）。"""
    chosen = [attr for attr in _ACTION_ATTRS if getattr(args, attr, None)]
    action = chosen[0] if len(chosen) == 1 else None
    for attr in ("target", "actor", "strategy"):
        if getattr(args, attr, None) is None:
            continue
        if action not in _MODIFIER_ACTIONS[attr]:
            return (
                f"{_MODIFIER_NOTES[attr]}（收到 {_MODIFIER_FLAGS[attr]}；"
                "按完整命令核对一次再重跑）"
            )
    return None


def _is_write_op(args: argparse.Namespace) -> bool:
    """本次调用是否会写注册表（只有写操作才有「替换预算」这回事）。"""
    return any(getattr(args, name, None) for name in _WRITE_ATTRS)


def _missing_dest_message(args: argparse.Namespace) -> str | None:
    """解析结果里缺少「开关键」时的拒绝执行文案（T4-6.4.19）。

    为什么要在 `main()` 里判：`_write_kwargs` / `_usage_conflict` 都用
    `getattr(args, WAIT_REPLACE_DEST, None)` 取值，键不存在时与「没给开关」
    **完全无法区分** —— 于是「放宽替换预算」被静默丢掉，命令照常 exit 0。
    T4-6.4.10 的 AST 用例只在测试期挡 dest 漂移；这里补运行期这一层。

    正常路径不会命中：`argparse` 依 `dest=WAIT_REPLACE_DEST` 必定写入该键
    （`default=None` 也写），所以「不传 `--wait-replace`」仍是键存在、值为 None。
    命中的只可能是「`dest=` 与常量不一致」或「手工拼了残缺 Namespace」。
    """
    if hasattr(args, WAIT_REPLACE_DEST):
        return None
    return (
        f"内部错误：解析结果缺少 {WAIT_REPLACE_DEST} 键"
        f"（--wait-replace 的 dest 与常量 WAIT_REPLACE_DEST 不一致）。"
        "拒绝执行：宁可报错，也不能把「放宽替换预算」静默丢掉。"
        "修法：让 add_argument(..., dest=WAIT_REPLACE_DEST) 与常量同名。"
    )


def _wait_replace_value_message(args: argparse.Namespace) -> str | None:
    """取值护栏：`--wait-replace` 给了就必须是 `SECONDS_MIN`~`SECONDS_MAX` 的有限数字（T4-6.4.21）。

    为什么要在 `main()` 里再拦一次：`_seconds_arg` 只在 `parse_args` 那条路上生效。
    手工拼 `Namespace`、今后改从配置/环境变量注入、或测试替身给出的值都不经过它，
    而 `_write_kwargs` 会直接拿去算 `timeout = retry + 1.0`：
    字符串 → 未捕获 `TypeError`（traceback + exit 1）；`inf` → 等锁上限无穷（永不超时）；
    `61` → 绕过 CLI 的 60s 上限；`True` → 静默当成 1 秒。
    """
    value = getattr(args, WAIT_REPLACE_DEST, None)
    if value is None:
        return None
    problem = _seconds_problem(value)
    if problem is None:
        return None
    return (
        f"--wait-replace 取值非法（{problem}）。拒绝执行：按 {seconds_range_text()}给，"
        "或去掉该开关。"
    )


def _argv_element_message(argv: Optional[Sequence[str]]) -> Optional[str]:
    """argv 里是否混进了非字符串元素（返回给用户看的说明，None = 没问题）。

    argparse 只接受 `List[str]`：`None`/`int`/`Path`/`bytes` 这类元素会让它抛
    `TypeError`（看起来像程序崩溃），而 `None` 甚至会被当成「没给值」静默放过。
    这两种都不是「命令行写错」该有的表现，所以在交给 argparse 之前显式拦下。
    """
    if argv is None:
        return None
    for index, item in enumerate(argv, start=1):
        if isinstance(item, str):
            continue
        return (
            f"argv 第 {index} 项不是字符串（{type(item).__name__}：{item!r}）。"
            "命令行参数必须是字符串，例如 ['--record', 'v5.joblib']；"
            "拒绝执行，避免被 argparse 当成程序崩溃或静默忽略。"
        )
    return None


def main(argv: Optional[Sequence[str]] = None) -> int:
    """CLI 入口（T4-6.4.22：argv 可注入，便于端到端证据）。

    argv=None（默认）= 沿用 sys.argv[1:]（parse_args(None) 的标准库语义），
    脚本入口 raise SystemExit(main()) 因此零改动；传序列则**完全不读** sys.argv，
    让「真实 parser → 真实护栏 → 真实退出码」这条链可以被一条测试驱动，
    而不必再 monkeypatch _build_parser 或进程级 sys.argv。

    注意：本参数只用于注入命令行**字符串**，不注入解析结果 —— 残缺 Namespace
    仍不可构造（那正是 T4-6.4.19 要防的误用）。裸 str（如 "--list"）会被按字符
    拆开，故显式拒绝，要求传 ["--list"] 这样的序列。
    """
    if isinstance(argv, str):
        raise TypeError(
            "argv 必须是字符串序列（如 ['--list']），不接受裸 str"
            "（'--list' 会被按字符拆开）。"
        )
    # T4-6.4.25：元素级也要拦。argparse 遇到非 str 元素抛的是
    # `TypeError: 'int' object is not subscriptable`（traceback、退出码 1），
    # 既不可读也不符合「用法错误 → 2」的约定；`None` 更糟：`--record None`
    # 会被当成「没给参数」静默退出 0。故逐项校验后再交给 argparse。
    # 先物化一次：`argv` 可能是生成器/迭代器，校验会把它遍历掉，
    # 之后再 `list(argv)` 只会得到空列表（评审 M1 实测：`main(iter(["--list"]))`
    # 会静默变成「什么都不做」）。物化后校验与解析共用同一个列表。
    if argv is not None:
        argv = list(argv)
    element_problem = _argv_element_message(argv)
    if element_problem:
        print(element_problem, file=sys.stderr)
        return 2
    args = _build_parser().parse_args(argv)
    # T4-6.4.19：先判「开关键是否解析出来」，再判用法错误 —— 缺键是内部错误，
    # 不能让它落进 `_usage_conflict` 的文案里被误认成「命令行写错」。
    missing = _missing_dest_message(args)
    if missing:
        print(missing, file=sys.stderr)
        return 2
    # T4-6.4.21：键在但值非法也要拦在 `_usage_conflict` / `_command` 之前 ——
    # 取值错误是用法规格问题，不能让它崩在 `_write_kwargs` 里变成 traceback。
    bad_value = _wait_replace_value_message(args)
    if bad_value:
        print(bad_value, file=sys.stderr)
        return 2
    # T4-6.4.7：`--quarantine` 现在也重试（读者持句柄时改名会失败），故 `--wait-replace`
    # 对它**有意义**——T4-6.4.5 的「拒绝组合」理由已不成立，改为透传预算。
    # 真正的用法错误是「多个动作混用」与「--keep 离开 --prune-quarantine」。
    conflict = _usage_conflict(args)
    if conflict:
        print(conflict, file=sys.stderr)
        return 2
    # T4-6.4.39：`--record` 的路径守卫放在**用法判定之后**、`_command` 之前。
    # 评审 M1：早先放在 `_usage_conflict` 之前，会把「动作互斥」（`--list --record x`）
    # 与「修饰参数适用面」（`--record x --strategy s`）的既有文案顶掉 —— 用户先看到的
    # 应该是「命令写错了」，而不是「路径不存在」。仍先于 `_command`，故非法路径下
    # 注册表零调用（04 AC-5）。
    record_problem = _record_target_message(args)
    if record_problem:
        print(record_problem, file=sys.stderr)
        return 2
    try:
        return _command(args)
    except reg.RegistryLockTimeout as exc:
        # 退出码 2：与 argparse 的"用法错误"同值，但文案已说明是"现在不能执行"，
        # 与其它失败（1）区分开，便于脚本据此重试（T4-6.4）。
        print(_lock_timeout_hint(exc), file=sys.stderr)
        return 2
    except reg.RegistryCorrupt as exc:
        # T4-6.4.4：坏档时写入被拒（不再静默清表），退出码 2 + 可执行提示。
        print(_corrupt_hint(exc), file=sys.stderr)
        return 2
    except FileNotFoundError as exc:
        # T4-6.4.39：守卫与登记之间有时间窗（工件被清理/重写），竞态下也要给
        # 一行提示而不是 traceback；其它动作的 FileNotFoundError 继续原样抛。
        # T4-6.4.42：判定改为按 FILE_PATH_DESTS 表派生，新增读工件文件的子命令只改那张表。
        hit = _pending_file_path_dest(args)
        if hit:
            print(_missing_record_hint(exc, hit), file=sys.stderr)
            return 2
        raise
    except PermissionError as exc:
        # T4-6.4.5：替换预算耗尽 → 落成可执行的下一步，而不是裸 traceback（退出码 1
        # 会与「参数写错」混淆，也没告诉运维 --wait-replace 这条路）。
        # 只有写操作才可能是「替换失败」；`--show`/`--list`/`--quarantine` 的权限错误
        # 若也按替换失败提示，会把人引到错误的修法上（评审 S3）。
        if _is_write_op(args):
            print(_replace_hint(exc), file=sys.stderr)
        else:
            print(f"权限不足，无法完成本次操作：{exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
