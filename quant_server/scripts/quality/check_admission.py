# quant_server/scripts/quality/check_admission.py
# -*- coding: utf-8 -*-
"""实盘准入记录只读巡检（T2-2 配套工具，17 号 §1-2）。

用法::

    cd quant_server
    .venv/Scripts/python.exe scripts/quality/check_admission.py            # 巡检
    .venv/Scripts/python.exe scripts/quality/check_admission.py --init <strategy_id>
    .venv/Scripts/python.exe scripts/quality/check_admission.py --warn-only  # 恒返回 0

行为：
- 只读库里 ``run_mode='live'`` 的策略，逐个检查
  ``docs/00-核心策略体系/准入记录/<strategy_id>.json``；
- ``--init`` 生成一份**故意不合格**的申报骨架（数值全待填），不会替你申报；
- 默认在有策略未通过时返回 1（便于将来接 check_all / 日终），``--warn-only`` 恒 0。

注意：本脚本**尚未**接入 ``check_all.py`` 与日终任务；接入前需先补齐 7 份准入
记录，否则一旦接入会让 check_all 长期红灯（见 18 号 §1-2 / §1-3）。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path
from typing import Any, Dict, List

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import asyncpg

from _db_env import db_kwargs
from modules.strategy.services import admission_gate as ag


async def _live_strategies(conn: asyncpg.Connection) -> List[Dict[str, Any]]:
    rows = await conn.fetch(
        """
        SELECT id, name, status, strategy_type
          FROM strategies
         WHERE run_mode = 'live'
         ORDER BY status DESC, name
        """
    )
    return [dict(r) for r in rows]


def _init_record(row: Dict[str, Any], directory: Path, force: bool = False) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    strategy_type = str(row.get("strategy_type") or "")
    position = ag.SUGGESTED_POSITION.get(strategy_type, "attack")
    template = ag.render_template(
        strategy_id=str(row["id"]),
        strategy_name=row["name"],
        position=position,
        declared_at="2026-11-26",
        strategy_type=strategy_type,
    )
    path = directory / f"{row['id']}.json"
    if path.exists() and not force:
        raise FileExistsError(str(path))
    path.write_text(
        json.dumps(template, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return path


async def main() -> int:
    parser = argparse.ArgumentParser(description="实盘准入记录巡检（只读）")
    parser.add_argument("--init", metavar="STRATEGY_ID", help="生成申报骨架（故意不合格）")
    parser.add_argument("--force", action="store_true", help="--init 时覆盖已存在的记录")
    parser.add_argument("--warn-only", action="store_true", help="恒返回 0，只打印")
    args = parser.parse_args()

    directory = ag.records_dir()
    conn = await asyncpg.connect(**db_kwargs())
    try:
        if args.init:
            row = await conn.fetchrow(
                "SELECT id, name, strategy_type FROM strategies WHERE id = $1",
                args.init,
            )
            if not row:
                print(f"[错误] 策略不存在：{args.init}")
                return 2
            try:
                path = _init_record(dict(row), directory, force=args.force)
            except FileExistsError as exc:
                print(f"[跳过] 记录已存在，未覆盖：{exc}（确需重建请加 --force）")
                return 3
            print(f"[已生成申报骨架] {path}")
            print("  提示：骨架故意不合格（verdict=pending），请按 06 标准 §四 填实；")
            print("        position 由库内 strategy_type 映射而来，需人工确认。")
            return 0

        rows = await _live_strategies(conn)
    finally:
        await conn.close()

    print(f"[准入记录目录] {directory}")
    print(f"[live 策略] 共 {len(rows)} 个\n")

    failures = 0
    for row in rows:
        result = ag.check_admission(
            str(row["id"]), strategy_type=row.get("strategy_type"), directory=directory
        )
        flag = "PASS" if result.ok else "FAIL"
        if not result.ok:
            failures += 1
        print(f"{flag}  {row['name']}  ({row['status']})  id={row['id']}")
        for warning in result.warnings:
            print(f"      [warn] {warning}")
        for error in result.errors:
            print(f"      - {error}")

    print()
    if failures:
        print(
            f"结论：{failures}/{len(rows)} 个 live 策略未通过准入结构校验。"
            f"补齐记录：`check_admission.py --init <id>` 生成骨架后填实。"
        )
        return 0 if args.warn_only else 1
    print("结论：全部 live 策略准入记录结构合格（数值结论仍需人工复核）。")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
