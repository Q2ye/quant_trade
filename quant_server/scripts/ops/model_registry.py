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
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from modules.strategy.services import model_registry as reg  # noqa: E402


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
        help="把读不出来的注册表改名隔离（.corrupt-<时间戳>），之后可重新 record/approve",
    )
    ap.add_argument("--actor", default="operator", help="操作人（写入 history）")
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


def _command(args: argparse.Namespace) -> int:
    path = reg.registry_path()
    if args.quarantine:
        target = reg.quarantine()
        print(f"已隔离到：{target}")
        print("原路径已空出；可重新 --record 登记，或把备份文件人工改回后排查损坏原因。")
        return 0
    if args.record:
        entry = reg.record(Path(args.record))
        print(f"已登记 {entry['id']} → {entry['file']}（未审批，加载前需 --approve）")
        return 0
    if args.approve:
        result = reg.approve(
            args.approve, actor=args.actor, strategy_id=args.strategy
        )
        scope = f"策略 {args.strategy} " if args.strategy else ""
        prev = result["previous"] or "（无）"
        print(f"{scope}approved: {result['approved']}（上一个：{prev}）")
        return 0
    if args.rollback:
        result = reg.rollback(
            actor=args.actor, target=args.target, strategy_id=args.strategy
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


def main() -> int:
    args = _build_parser().parse_args()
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


if __name__ == "__main__":
    raise SystemExit(main())
