"""把 ETF 底部技术因子补注册进 ``factor_definitions``（T4-3 / 17 号 §2-7）。

背景（2026-11-27 实测）
    - ``public.factor_definitions``（应用实际使用的表）有 83 行；``dev.factor_definitions``
      只有 3 行（``PB``/``PE``/``ROE``），是历史残留，别被 ``search_path`` 骗了。
    - ``factor_data`` 有 42 个 distinct ``factor_code``（全小写 snake_case，各 1,050 行），
      其中 **11 个未注册**：``atr_14``/``atr_ratio``/``boll_pct_b``/``boll_width``/
      ``drawdown_accel``/``momentum_3d``/``rsi_6``/``std_20d``/``vol_contraction``/
      ``vol_trend``/``volume_ma20_ratio``。
    - 03_因子研究标准流程.md:54 的红线：未注册的 ``factor_code`` 禁止被策略/回测/ML 引用。

做法
    - 元数据来源单一化：38 个来自 ``factor_calculators`` 注册表（``get_metadata_list()``），
      5 个市场状态因子（``market_regime``/``trend_strength``/``momentum_score``/
      ``breadth_ratio``/``volatility_pct``）不在注册表里，公式按
      ``market_state_classifier.py`` 的**真实实现**写（不是按 docstring 的理想公式）。
    - 追加到 ``docs/sql/seed_factor_definitions.sql`` 的标记区块（``-- >>> T4-3 ADDITIVE``
      … ``-- <<< T4-3 ADDITIVE``），**只做补充**：``ON CONFLICT (factor_code) DO NOTHING``。
      绝不改写既有定义——既有行的 ``category``/``parameters``/``is_active`` 是运维资产，
      早先版本用 ``DO UPDATE`` 曾把 ``rsi_14`` 的 ``{"window": 14}`` 抹成 ``{}``（T4-3 首轮评审 M2）。
    - 不动既有大写遗留行（``PB``/``PE``/``ROE``）：``factor_data`` 无同名大小写变体，
      归一后集合差仍为 0，改名迁移留给 T4-3.1。
    - 写库前先备份现有 ``factor_definitions`` 全表到 REQ 的 ``assets/``，回滚只删本区块
      真正插入的行（id = 确定性 uuid5），既有行用备份还原。

用法
    python scripts/data/seed_factor_definitions_etf.py --emit      # 只重写 SQL 区块
    python scripts/data/seed_factor_definitions_etf.py --check     # 只读核对缺口/重复/区块覆盖
    python scripts/data/seed_factor_definitions_etf.py --apply     # 备份 → 写库 → 再写 SQL 区块
"""

from __future__ import annotations

import argparse
import asyncio
import io
import json
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parents[3]
SEED = ROOT / "docs" / "sql" / "seed_factor_definitions.sql"
BACKUP_DIR = ROOT / "docs" / "09-交付记录" / "REQ-20261127-t43-factor-registry" / "assets"
BEGIN = "-- >>> T4-3 ADDITIVE"
END = "-- <<< T4-3 ADDITIVE"

sys.path.insert(0, str(ROOT / "quant_server"))
sys.path.insert(0, str(ROOT / "quant_server" / "scripts"))

# 5 个不在注册表里的市场状态因子（公式按 market_state_classifier.py 的真实实现）
MARKET_STATE_ROWS: List[Dict[str, Any]] = [
    {
        "factor_code": "market_regime",
        "display_name": "市场状态（0熊/1震/2牛）",
        "category": "market_state",
        "factor_type": "macro",
        "formula": "case: 2 if close>MA20>MA60 and MA20_slope>0; 0 if close<MA20<MA60 and MA20_slope<0; else 1",
        "description": "shared.market_regime.compute_regime 的三态结果，越大越好（2=牛）",
        "parameters": {"indexes": ["000300.SH", "000905.SH"]},
        "data_requirements": {"required": ["close"], "lookback_days": 250},
    },
    {
        "factor_code": "trend_strength",
        "display_name": "趋势强度（越大越好）",
        "category": "market_state",
        "factor_type": "macro",
        # 实现：_calc_trend_strength → min(1, max(0, abs(MA20_slope) / std(returns, 20) * 100))
        "formula": "min(1, max(0, abs(MA20_slope) / std(returns, 20) * 100))",
        "description": "MA20 斜率绝对值 / 20 日波动率 ×100，再截断到 [0, 1]（1 表示趋势最陡）",
        "parameters": {"window": 20, "scale": 100, "clip": [0, 1]},
        "data_requirements": {"required": ["close"], "lookback_days": 60},
    },
    {
        "factor_code": "momentum_score",
        "display_name": "动量分数（越大越好）",
        "category": "market_state",
        "factor_type": "macro",
        # 实现：_calc_momentum 返回 close[i]/close[i-window]-1，直接当 momentum_score（未标准化）
        "formula": "close[i] / close[i - window] - 1",
        "description": "20 日原始收益率（未标准化、未截断，负值表示下跌）",
        "parameters": {"window": 20},
        "data_requirements": {"required": ["close"], "lookback_days": 40},
    },
    {
        "factor_code": "breadth_ratio",
        "display_name": "上涨家数占比（越大越好）",
        "category": "market_state",
        "factor_type": "macro",
        "formula": "advancing_count / total_count",
        "description": "全市场当日上涨家数 / 总家数，市场宽度",
        "parameters": {},
        "data_requirements": {"required": ["pct_chg"], "scope": "all_a_shares"},
    },
    {
        "factor_code": "volatility_pct",
        "display_name": "年化波动率（越大越差）",
        "category": "market_state",
        "factor_type": "macro",
        "formula": "std(returns, 20) * sqrt(252)",
        "description": "20 日收益率标准差年化",
        "parameters": {"window": 20, "annualize": 252},
        "data_requirements": {"required": ["close"], "lookback_days": 40},
    },
]

TECHNICAL_TYPES = {"etf_bottom", "technical", "trend", "momentum", "volatility", "volume"}


def _sql_literal(value: Any) -> str:
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, (int, float)):
        return str(value)
    return "'" + str(value).replace("'", "''") + "'"


def _json_literal(value: Any) -> str:
    return _sql_literal(json.dumps(value, ensure_ascii=False, sort_keys=True)) + "::JSONB"


def _stable_id(code: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"quant_trade:factor_definitions:{code}"))


def build_rows() -> List[Dict[str, Any]]:
    """返回待补充的注册行（注册表小写因子 + 5 个市场状态因子，当前 43 条）。"""
    from modules.data.factor_calculators import get_metadata_list

    registry = {m["factor_name"]: m for m in get_metadata_list()}

    rows: List[Dict[str, Any]] = []
    seen: set = set()

    for m in registry.values():
        code = m["factor_name"]
        if code in seen or not code.islower():
            continue  # 大写遗留由既有 seed 负责，本脚本只管小写技术因子
        seen.add(code)
        category = m.get("category") or "technical"
        rows.append(
            {
                "factor_code": code,
                "display_name": m.get("display_name") or code,
                "category": category,
                "factor_type": "technical" if category in TECHNICAL_TYPES else "custom",
                "formula": m.get("formula") or m.get("description") or code,
                "description": m.get("description") or "",
                # 注册表暂未携带参数元数据（T4-3 评审 S5），保持空对象而不是瞎猜
                "parameters": {},
                "data_requirements": {"required": ["ohlcv"]},
            }
        )

    for row in MARKET_STATE_ROWS:
        if row["factor_code"] in seen:
            continue
        seen.add(row["factor_code"])
        rows.append(dict(row))

    # 注册表的小写因子全部登记（含尚未产出的 turnover_change_5d）：
    # 标准要求"定义先于使用"，且注册表本身就是 factor_code 的单一真相源之一。
    # 大写遗留（PE/PB/ROE…）由既有 seed 区块负责，这里不碰。
    rows.sort(key=lambda r: r["factor_code"])
    return rows


def render_block(rows: List[Dict[str, Any]]) -> str:
    head = [
        BEGIN,
        "-- T4-3（17 号 §2-7）：把 factor_data 中已产出但未注册的小写技术因子补登记。",
        "-- 只补充：ON CONFLICT DO NOTHING，绝不改写既有行（含 rsi_14 的 parameters）。",
        "-- 幂等：重复执行不新增、不修改任何既有元数据；既有行的 is_active 也不会被重置。",
        f"-- 生成器：quant_server/scripts/data/seed_factor_definitions_etf.py（共 {len(rows)} 条）",
        "",
        "INSERT INTO factor_definitions (",
        "    id, factor_code, factor_name, factor_type, category, description, formula,",
        "    parameters, data_requirements, output_type, calculation_frequency, is_public, is_active",
        ") VALUES",
    ]
    body = []
    for i, r in enumerate(rows):
        tail = "" if i == len(rows) - 1 else ","
        body.append(
            "("
            + ", ".join(
                [
                    _sql_literal(_stable_id(r["factor_code"])),
                    _sql_literal(r["factor_code"]),
                    _sql_literal(r["display_name"]),
                    _sql_literal(r["factor_type"]),
                    _sql_literal(r["category"]),
                    _sql_literal(r.get("description") or ""),
                    _sql_literal(r["formula"]),
                    _json_literal(r.get("parameters") or {}),
                    _json_literal(r.get("data_requirements") or {}),
                    _sql_literal("float"),
                    _sql_literal("daily"),
                    "TRUE",
                    "TRUE",
                ]
            )
            + ")"
            + tail
        )
    conflict = [
        "-- 只补缺失；既有定义（category/parameters/is_active…）保持不变。",
        "ON CONFLICT (factor_code) DO NOTHING;",
        END,
    ]
    return "\n".join(head + body + conflict) + "\n"


def write_block(rows: List[Dict[str, Any]]) -> None:
    text = io.open(SEED, encoding="utf-8", newline="").read()
    block = render_block(rows)
    if BEGIN in text and END in text:
        start = text.index(BEGIN)
        stop = text.index(END) + len(END)
        text = text[:start] + block.rstrip("\n") + text[stop:]
    else:
        if not text.endswith("\n"):
            text += "\n"
        text += "\n" + block
    io.open(SEED, "w", encoding="utf-8", newline="").write(text)
    print(f"[ok] 已写入 {SEED.relative_to(ROOT)}（{len(rows)} 条，只补充区块）")


def _connection() -> Dict[str, Any]:
    """复用脚本统一连接守卫（PROD_* 缺失 fail-closed、拒绝 postgres 超管）。"""
    from _db_env import db_kwargs

    return db_kwargs("prod")


async def _backup(conn: Any) -> Path:
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    path = BACKUP_DIR / f"factor_definitions_before_apply_{stamp}.json"
    rows = await conn.fetch(
        "SELECT id::text AS id, factor_code, factor_name, factor_type, category, "
        "description, formula, parameters, data_requirements, output_type, "
        "calculation_frequency, is_public, is_active FROM factor_definitions "
        "ORDER BY factor_code"
    )
    payload = [{k: v for k, v in dict(r).items()} for r in rows]
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
    )
    return path


async def _check_async(expected_codes: List[str]) -> Tuple[int, List[str], List[str], List[str]]:
    import asyncpg

    conn = await asyncpg.connect(**_connection())
    try:
        identity = await conn.fetchrow("SELECT current_database() AS db, current_user AS usr")
        print(f"[check] 连接 {identity['db']} as {identity['usr']}")
        rows = await conn.fetch(
            "SELECT DISTINCT f.factor_code FROM factor_data f "
            "LEFT JOIN factor_definitions d ON lower(d.factor_code) = lower(f.factor_code) "
            "WHERE d.factor_code IS NULL"
        )
        missing = sorted(r["factor_code"] for r in rows)
        dup = await conn.fetch(
            "SELECT lower(factor_code) AS code, count(*) AS n FROM factor_definitions "
            "GROUP BY lower(factor_code) HAVING count(*) > 1 ORDER BY code"
        )
        dups = [f"{r['code']}×{r['n']}" for r in dup]
        have = {
            r["factor_code"]
            for r in await conn.fetch("SELECT factor_code FROM factor_definitions")
        }
        uncovered = sorted(c for c in expected_codes if c not in have)
        print(f"[check] 现有 {len(have)} 行，lower 重复组 {len(dups)} 个")
        return len(missing), missing, dups, uncovered
    finally:
        await conn.close()


async def _apply_async(rows: List[Dict[str, Any]]) -> int:
    import asyncpg

    conn = await asyncpg.connect(**_connection())
    try:
        path = await _backup(conn)
        print(f"[ok] 已备份 {path.relative_to(ROOT)}")
        async with conn.transaction():
            await conn.execute(render_block(rows))
        total = await conn.fetchval("SELECT count(*) FROM factor_definitions")
        print(f"[ok] 已写入 factor_definitions，当前总行数 {total}")
        return total
    finally:
        await conn.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="T4-3 因子补注册")
    parser.add_argument("--emit", action="store_true", help="只重写 seed SQL 的 T4-3 区块")
    parser.add_argument("--check", action="store_true", help="只读核对缺口/重复/区块覆盖")
    parser.add_argument("--apply", action="store_true", help="备份 → 写库 → 再写 SQL 区块")
    args = parser.parse_args()

    if not (args.emit or args.check or args.apply):
        parser.print_help()
        return 0

    rows = build_rows()
    codes = [r["factor_code"] for r in rows]
    print(f"[info] 待注册 {len(rows)} 个 factor_code")
    if args.emit:
        write_block(rows)
    if args.check:
        missing_n, missing, dups, uncovered = asyncio.run(_check_async(codes))
        print(f"[check] 未注册 {missing_n} 个")
        for code in missing:
            print(f"  - {code}")
        for code in uncovered:
            print(f"  - 区块中未落库: {code}")
        ok = missing_n == 0 and not dups and not uncovered
        print(f"[check] 结果 {'OK' if ok else 'FAIL'}")
        return 0 if ok else 1
    if args.apply:
        asyncio.run(_apply_async(rows))
        # 写库成功后才改文件：DB 失败不留半改的 SQL
        write_block(rows)
        missing_n, missing, dups, uncovered = asyncio.run(_check_async(codes))
        print(f"[check] 写库后未注册 {missing_n} 个 {missing}，重复组 {dups}，未落库 {uncovered}")
        return 0 if (missing_n == 0 and not dups and not uncovered) else 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
