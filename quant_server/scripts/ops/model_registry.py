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


def _fmt(entry: dict, approved: str) -> str:
    mark = "*" if entry.get("id") == approved else " "
    return (
        f"{mark} {entry.get('id')}  {entry.get('label_type') or '-'}  "
        f"num_class={entry.get('num_class')}  auc_val={entry.get('auc_val')}  "
        f"{entry.get('file')}  recorded_at={entry.get('recorded_at')}"
    )


def main() -> int:
    ap = argparse.ArgumentParser(description="模型工件注册表（登记/审批/回滚）")
    ap.add_argument("--list", action="store_true", help="列出全部登记工件（* = 当前 approved）")
    ap.add_argument("--show", action="store_true", help="显示注册表原始内容")
    ap.add_argument("--record", metavar="PATH", help="登记一个工件文件")
    ap.add_argument("--approve", metavar="ID", help="审批某个 id 为线上版本")
    ap.add_argument("--rollback", action="store_true", help="回滚到上一个 approved")
    ap.add_argument("--target", metavar="ID", help="回滚到指定 id（配合 --rollback）")
    ap.add_argument("--actor", default="operator", help="操作人（写入 history）")
    args = ap.parse_args()

    path = reg.registry_path()
    if args.record:
        entry = reg.record(Path(args.record))
        print(f"已登记 {entry['id']} → {entry['file']}（未审批，加载前需 --approve）")
        return 0
    if args.approve:
        result = reg.approve(args.approve, actor=args.actor)
        print(f"approved: {result['approved']}（上一个：{result['previous']}）")
        return 0
    if args.rollback:
        result = reg.rollback(actor=args.actor, target=args.target)
        print(f"rolled back: {result['approved']}（原：{result['previous']}）")
        return 0
    if args.show:
        print(path.read_text(encoding="utf-8") if path.exists() else "（注册表不存在）")
        return 0

    data = reg.load()
    approved = data.get("approved") or ""
    print(f"注册表：{path}")
    print(f"工件数：{len(data['entries'])}   approved：{approved or '（无，策略将 fail-closed）'}")
    for entry in data["entries"].values():
        print(_fmt(entry, approved))
    if data.get("history"):
        print(f"历史：{len(data['history'])} 条（最近：{data['history'][-1]}）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
