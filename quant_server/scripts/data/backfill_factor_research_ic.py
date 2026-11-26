# -*- coding: utf-8 -*-
"""回填 factor_research 的 IC 证据列（T4-4 / 17 号 §2-8）。

历史研究任务把 IC 只写进 ``result`` JSONB，``ic_mean`` / ``ic_ir`` /
``top_minus_bottom`` / ``sharpe_ratio`` 四列一直是 NULL。本脚本从 JSONB 里
重新提取并补齐这四列；**只补 NULL 列，绝不覆盖已有值**。

用法（CWD = ``quant_server/``）：:

    .venv\\Scripts\\python.exe scripts/data/backfill_factor_research_ic.py          # dry-run
    .venv\\Scripts\\python.exe scripts/data/backfill_factor_research_ic.py --apply  # 写库（先备份）

写库前会把"将被修改的行"的旧值导出到
``docs/09-交付记录/REQ-20261127-t44-ic-persist/assets/`` 下的 JSON 备份。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "quant_server"))
sys.path.insert(0, str(ROOT / "quant_server" / "scripts"))

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")

METRIC_COLUMNS: Tuple[str, ...] = ("ic_mean", "ic_ir", "top_minus_bottom", "sharpe_ratio")
BACKUP_DIR = ROOT / "docs/09-交付记录/REQ-20261127-t44-ic-persist/assets"

SELECT_SQL = """
SELECT id, research_id, ic_mean, ic_ir, top_minus_bottom, sharpe_ratio, result
FROM factor_research
ORDER BY created_at, id
"""

UPDATE_SQL = """
UPDATE factor_research
SET ic_mean = COALESCE(ic_mean, $2),
    ic_ir = COALESCE(ic_ir, $3),
    top_minus_bottom = COALESCE(top_minus_bottom, $4),
    sharpe_ratio = COALESCE(sharpe_ratio, $5),
    updated_at = now()
WHERE id = $1
"""


def extract_metrics(result: Any) -> Dict[str, Any]:
    """复用仓库层同一套提取逻辑（单一来源，避免两处口径漂移）。

    asyncpg 默认把 JSONB 当字符串返回，这里先归一成 dict。
    """
    from shared.database.repositories.operation.task.factor_research_repo import (
        extract_research_metrics,
    )

    if isinstance(result, str):
        try:
            result = json.loads(result)
        except (TypeError, ValueError):
            result = {}
    return extract_research_metrics(result if isinstance(result, dict) else {})


def build_updates(rows: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """把待回填行整理成 ``[{id, research_id, metrics, before}]``。

    只补 NULL 列；四列都已有值、或 JSONB 里提取不到任何值的行直接跳过。
    """
    updates: List[Dict[str, Any]] = []
    for row in rows:
        before = {col: row.get(col) for col in METRIC_COLUMNS}
        extracted = extract_metrics(row.get("result"))
        # 统一成 float：UPDATE 参数与备份 JSON 都不该出现 Decimal
        missing = {
            col: float(extracted[col])
            for col in METRIC_COLUMNS
            if before[col] is None and col in extracted
        }
        if not missing:
            continue
        updates.append(
            {
                "id": row.get("id"),
                "research_id": row.get("research_id"),
                "metrics": missing,
                "before": {col: _jsonable(v) for col, v in before.items()},
            }
        )
    return updates


def _jsonable(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def _metric_or_none(metrics: Dict[str, Any], col: str) -> Optional[float]:
    value = metrics.get(col)
    if value is None:
        return None
    return float(value)


def write_backup(updates: Sequence[Dict[str, Any]], path: Optional[Path] = None) -> Path:
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    if path is None:
        stamp = datetime.now().strftime("%Y%m%dT%H%M%S")
        path = BACKUP_DIR / f"factor_research_ic_before_{stamp}.json"
    payload = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "rows": list(updates),
    }
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, default=str),
        encoding="utf-8",
    )
    return path


async def run(apply: bool) -> int:
    from _db_env import db_kwargs  # noqa: E402  scripts/ 已在 sys.path
    import asyncpg  # noqa: E402

    conn = await asyncpg.connect(**db_kwargs("prod"))
    try:
        db_name = await conn.fetchval("SELECT current_database()")
        role = await conn.fetchval("SELECT current_user")
        raw_rows = await conn.fetch(SELECT_SQL)
        rows = [dict(r) for r in raw_rows]
        updates = build_updates(rows)

        total_ic = sum(1 for r in rows if r.get("ic_mean") is not None)
        print(f"连接 {db_name} as {role}")
        print(f"factor_research 共 {len(rows)} 行，当前 ic_mean 非空 {total_ic} 行")
        print(f"待回填 {len(updates)} 行（只补 NULL 列）")

        for item in updates[:5]:
            cols = ", ".join(sorted(item["metrics"]))
            print(f"  - {item['research_id']}: 将补 {cols}")
        if len(updates) > 5:
            print(f"  ... 其余 {len(updates) - 5} 行同理")

        if not apply:
            print("\n[dry-run] 未写库；加 --apply 执行")
            return 0

        if not updates:
            print("\n无需回填")
            return 0

        backup_path = write_backup(updates)
        print(f"\n已备份旧值 → {backup_path}")

        changed = 0
        for item in updates:
            metrics = item["metrics"]
            await conn.execute(
                UPDATE_SQL,
                item["id"],
                _metric_or_none(metrics, "ic_mean"),
                _metric_or_none(metrics, "ic_ir"),
                _metric_or_none(metrics, "top_minus_bottom"),
                _metric_or_none(metrics, "sharpe_ratio"),
            )
            changed += 1

        after = await conn.fetchrow(
            "SELECT count(ic_mean) AS ic_mean, count(ic_ir) AS ic_ir, "
            "count(top_minus_bottom) AS tmb, count(sharpe_ratio) AS sharpe "
            "FROM factor_research"
        )
        print(f"已更新 {changed} 行")
        print(
            "回填后非空列：ic_mean={ic_mean} ic_ir={ic_ir} top_minus_bottom={tmb} sharpe_ratio={sharpe}".format(
                **dict(after)
            )
        )
        return 0
    finally:
        await conn.close()


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="回填 factor_research 的 IC 证据列（T4-4）")
    parser.add_argument("--apply", action="store_true", help="真正写库（默认 dry-run）")
    args = parser.parse_args(list(argv) if argv is not None else None)
    return asyncio.run(run(apply=args.apply))


if __name__ == "__main__":
    raise SystemExit(main())
