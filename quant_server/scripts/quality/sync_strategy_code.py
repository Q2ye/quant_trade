# -*- coding: utf-8 -*-
"""策略代码 磁盘↔DB 一致性巡检 / 同步（长期资产）。

**为什么需要**：策略运行时从 DB `strategies.code` 加载（`exec()`），回测引擎同样如此 ——
**改磁盘 `.py` 不影响实盘/回测**。而磁盘与 DB 会**静默分叉**：
实盘实例可能跑着数周前的代码，开发者却以为刚改完已生效（`docs/review/17` §1-8 实测 3/7 分叉）。

**用法**：

    cd quant_server
    # ① 巡检：列出全部 live 实例的磁盘↔DB 一致性（默认，只读）
    .venv/Scripts/python.exe scripts/quality/sync_strategy_code.py

    # ② 看某个实例的差异明细（只读）
    .venv/Scripts/python.exe scripts/quality/sync_strategy_code.py --diff dc862847

    # ③ 同步：把磁盘写入指定实例的 DB code（**先自动备份**原 code 到 scripts/_bak/）
    .venv/Scripts/python.exe scripts/quality/sync_strategy_code.py --apply dc862847

    # ④ 环境自证：--env dev|prod 只「校验」实连库，**不切换**
    #    （切库由 .env 的 ENVIRONMENT 决定；不符则拒绝执行，避免以为在写 dev 其实连了 prod）
    .venv/Scripts/python.exe scripts/quality/sync_strategy_code.py --env dev

    # ⑤ 豁免清单（默认 scripts/quality/sync_baseline.json）：冻结实例可登记，但必须带到期日
    .venv/Scripts/python.exe scripts/quality/sync_strategy_code.py --baseline <path>
    .venv/Scripts/python.exe scripts/quality/sync_strategy_code.py --no-baseline   # 看真实分叉数

📌 **已接入收工检查**：`scripts/quality/check_all.py` 的「④ 巡检门」调用本脚本（只读），
   有未豁免分叉即 FAIL。豁免必须写 `reason` 与 `until`，**到期自动失效并转红**（豁免不许变成永久绿灯）。


⚠️ **同步前三问**（本脚本会提示，但不会替你判断）：
    1. 该实例的 `strategy_parameters` 是否有覆盖？若覆盖里含**磁盘已删除的键**，
       同步后那些键会静默失效（回落到 DEFAULT_PARAMS）。
    2. DB 是否有**磁盘没有的独有修复**？有 → **不要覆盖**（先 diff 人工合并）。
    3. 实例名字里的版本号（如 `v1.0-实盘`、`7.1-实盘`）是否与磁盘版本一致？
       **版本不同 = 覆盖会改变实例身份**（例：`跨市场 v1.0-实盘` 不可用当前 2.x 文件覆盖）。
"""

import asyncio
import difflib
import hashlib
import json
import re
import shutil
import sys
from datetime import date, datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

try:  # Windows 控制台/管道默认 GBK：中文与 ↔ 会 UnicodeEncodeError（check_all 用管道捕获）
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:  # pragma: no cover - 非 Windows 或已被重定向
    pass

#: 策略类名 → 磁盘文件（相对 quant_server/）
CLASS_TO_FILE: Dict[str, str] = {
    "HighVolMomentumStrategy": "modules/strategy/strategies/rotation/high_vol_momentum_strategy.py",
    "CrossMarketMomentumStrategy": "modules/strategy/strategies/rotation/cross_market_momentum_strategy.py",
    "LightGBMBottomStrategy": "modules/strategy/strategies/etf/bottom_strategy.py",
    "PanicBottomStrategy": "modules/strategy/strategies/panic/panic_bottom_strategy.py",
    "MicrocapStrategy": "modules/strategy/strategies/microcap/microcap_strategy.py",
    "StockLowHighStrategy": "modules/strategy/strategies/reference/stock_low_high_strategy.py",
    "DeepDropReboundStrategy": "modules/strategy/strategies/reference/deep_drop_rebound_strategy.py",
}

# 2026-09-15 移入 quality/ 后指向 scripts/_bak（保持与既有备份同处；.gitignore 已忽略 _bak/）
BAK_DIR = Path(__file__).resolve().parent.parent / "_bak"

#: 豁免清单（冻结实例允许分叉，但必须带到期日；见 --baseline / --no-baseline）
BASELINE_PATH = Path(__file__).resolve().parent / "sync_baseline.json"


def load_baseline(path: Path) -> Tuple[List[Dict[str, Any]], Optional[str]]:
    """读取并**结构校验**豁免清单，返回 (waivers, error)。

    - 文件不存在 → ([], None)：不豁免任何实例（安全默认，不是错误）。
    - 解析失败 / 结构不符 → ([], "原因")：调用方据此拒绝继续（fail-closed）。

    逐条硬校验（防"一个手误把一大批实例全豁免"，见 02-设计 §契约）：
    ``version == 1``、``strategy_id`` 为字符串且 **≥8 字符**、``reason`` 非空、``until`` 可被
    ``date.fromisoformat`` 解析。任一不满足 → 整体不可用。
    """
    if not path.exists():
        return [], None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001 - 坏 JSON 必须显式报错而不是静默无豁免
        return [], f"无法解析 {path.name}：{exc}"
    if not isinstance(data, dict):
        return [], f"{path.name} 顶层必须是对象"
    if data.get("version") != 1:
        return [], f"{path.name} 缺 version=1（当前 {data.get('version')!r}）"
    waivers = data.get("waivers")
    if not isinstance(waivers, list):
        return [], f"{path.name} 缺 waivers 列表"
    out: List[Dict[str, Any]] = []
    for idx, item in enumerate(waivers):
        where = f"{path.name} 第 {idx + 1} 条"
        if not isinstance(item, dict):
            return [], f"{where}必须是对象"
        sid = item.get("strategy_id")
        if not isinstance(sid, str) or len(sid.strip()) < 8:
            return [], f"{where} strategy_id 必须是 ≥8 字符的字符串（收到 {sid!r}）"
        reason = item.get("reason")
        if not isinstance(reason, str) or not reason.strip():
            return [], f"{where} reason 必须是非空字符串"
        try:
            date.fromisoformat(str(item.get("until") or ""))
        except ValueError:
            return [], f"{where} until 必须是 YYYY-MM-DD（收到 {item.get('until')!r}）"
        out.append(item)
    return out, None


def pick_waiver(
    strategy_id: str, waivers: List[Dict[str, Any]], today: date
) -> Tuple[Optional[Dict[str, Any]], bool]:
    """返回 (命中的豁免条目, 是否已过期)。未命中 → (None, False)。

    匹配规则：实例 id **前缀**；多条命中时**优先未过期**、同等再取**最长前缀**
    （避免一条过期的宽前缀遮住有效的窄前缀）。
    到期判断：``until < today`` 即过期（当天仍有效）；缺/坏 ``until`` 视为过期（fail-closed）。
    """
    fresh: Optional[Tuple[Dict[str, Any], int]] = None
    stale: Optional[Tuple[Dict[str, Any], int]] = None
    for item in waivers:
        prefix = str(item.get("strategy_id") or "").strip()
        if not prefix or not strategy_id.startswith(prefix):
            continue
        try:
            expired = date.fromisoformat(str(item.get("until") or "").strip()) < today
        except ValueError:
            expired = True
        slot = stale if expired else fresh
        if slot is None or len(prefix) > slot[1]:
            if expired:
                stale = (item, len(prefix))
            else:
                fresh = (item, len(prefix))
    if fresh is not None:
        return fresh[0], False
    if stale is not None:
        return stale[0], True
    return None, False



def norm(text: str) -> str:
    """归一化后取哈希（忽略空白差异）。"""
    return hashlib.md5(re.sub(r"\s+", " ", text or "").strip().encode("utf-8")).hexdigest()


def diff_stats(disk: str, db: str) -> Tuple[int, int]:
    """返回 (磁盘独有行数, DB 独有行数)。"""
    d = list(difflib.unified_diff(
        disk.splitlines(), db.splitlines(), lineterm="", n=0))
    return (sum(1 for x in d if x.startswith("-") and not x.startswith("---")),
            sum(1 for x in d if x.startswith("+") and not x.startswith("+++")))


def has_unique_fix(disk: str, db: str) -> bool:
    """DB 独有行里是否含"修复类"内容（有 → 禁止覆盖）。"""
    d = list(difflib.unified_diff(
        disk.splitlines(), db.splitlines(), lineterm="", n=0))
    db_only = [x for x in d if x.startswith("+") and not x.startswith("+++")]
    return any(re.search(r"修复|竞态|守卫|guard|hotfix", x, re.I) for x in db_only)


async def load_targets(sess) -> List[Tuple[str, str, str, str, str]]:
    """取全部 live 实例 (id, name, status, class_name, code)。"""
    from sqlalchemy import text
    rows = (await sess.execute(text(
        "SELECT id, name, status, class_name, code FROM strategies "
        "WHERE run_mode='live' ORDER BY status, name"
    ))).fetchall()
    return [(r[0], r[1], r[2], r[3], r[4]) for r in rows]


async def main() -> int:
    """巡检或同步。"""
    from sqlalchemy import text

    from shared.database.session.connection_pool import get_connection_pool

    if "-h" in sys.argv or "--help" in sys.argv:
        print(__doc__ or "sync_strategy_code.py")
        return 0

    # 未知长参数必须报错：否则拼错的 --aply / 文档里的 --env 会被静默忽略，
    # 结果在「以为是 A 模式」下跑了 B 模式（甚至写错库）。
    allowed = {"--apply", "--diff", "--class", "--env", "--baseline", "--no-baseline"}
    unknown = [a for a in sys.argv[1:] if a.startswith("--") and a not in allowed]
    if unknown:
        print(f"❌ 未知参数：{' '.join(unknown)}")
        print("可用：--apply [ID|名称片段] / --diff [ID|名称片段] / "
              "--class <策略类名> [--apply] / --env dev|prod / "
              "--baseline <path> / --no-baseline")
        return 2

    env_expect = None
    if "--env" in sys.argv:
        idx = sys.argv.index("--env")
        if idx + 1 >= len(sys.argv) or sys.argv[idx + 1].startswith("--"):
            print("用法：--env dev|prod")
            return 2
        env_expect = sys.argv[idx + 1].lower()
        if env_expect not in ("dev", "prod"):
            print(f"❌ --env 只接受 dev / prod（收到 {env_expect}）")
            return 2

    # 位置参数（供 --apply / --diff 使用）：必须跳过"取值的选项"后面那个值，
    # 否则 `--baseline X --diff 4eab` 会把路径当成实例片段（评审 S2）。
    value_opts = {"--baseline", "--env", "--class"}
    args: List[str] = []
    skip_next = False
    for tok in sys.argv[1:]:
        if skip_next:
            skip_next = False
            continue
        if tok in value_opts:
            skip_next = True
            continue
        if tok.startswith("--"):
            continue
        args.append(tok)
    apply_mode = "--apply" in sys.argv
    show_diff = "--diff" in sys.argv

    if "--baseline" in sys.argv and "--no-baseline" in sys.argv:
        print("❌ --baseline 与 --no-baseline 互斥（要么指定清单，要么禁用豁免）")
        return 2
    baseline_path = BASELINE_PATH
    if "--baseline" in sys.argv:
        idx = sys.argv.index("--baseline")
        if idx + 1 >= len(sys.argv) or sys.argv[idx + 1].startswith("--"):
            print("用法：--baseline <path>")
            return 2
        baseline_path = Path(sys.argv[idx + 1])
    use_baseline = "--no-baseline" not in sys.argv

    root = Path(__file__).resolve().parents[2]  # 2026-09-15 移入 quality/ 后 +1 级

    pool = get_connection_pool()
    try:
        sf = pool.get_session_factory()
    except RuntimeError:
        await pool.initialize()
        sf = pool.get_session_factory()

    # 目标库自证（每次都打，便于确认在哪个库上动手）
    from shared.config.config_manager import config as app_config
    db = app_config.settings.DATABASE
    env_name = getattr(app_config.settings.ENVIRONMENT, "value", None) or str(
        app_config.settings.ENVIRONMENT)
    print(f"DB：{db.HOST}:{db.PORT}/{db.NAME}（ENVIRONMENT={env_name}）")
    if env_expect:
        is_dev = "dev" in (db.NAME or "").lower() or "test" in (db.NAME or "").lower()
        if (env_expect == "dev") != is_dev:
            print(f"❌ --env {env_expect} 与实连库 {db.NAME} 不符 —— 拒绝执行")
            print("   切库请改 .env 的 ENVIRONMENT（本脚本只校验，不替你切换）")
            await pool.close()
            return 2

    async with sf() as sess:
        targets = await load_targets(sess)

        # ---- 按策略类全量同步模式（含所有 run_mode 的实例 + strategy_templates）----
        if "--class" in sys.argv:
            idx = sys.argv.index("--class")
            if idx + 1 >= len(sys.argv):
                print("用法：--class <策略类名> [--apply]")
                await pool.close()
                return 2
            cls = sys.argv[idx + 1]
            rel = CLASS_TO_FILE.get(cls)
            if not rel:
                print(f"❌ 未知策略类 {cls}，请先补 CLASS_TO_FILE")
                await pool.close()
                return 2
            disk = (root / rel).read_text(encoding="utf-8")
            disk_hash = norm(disk)
            print(f"策略类：{cls}\n磁盘：{rel}（{len(disk)} 字符）")
            print(f"模式：{'【APPLY 真写】' if apply_mode else '【dry-run 只查】'}\n")

            rows = (await sess.execute(text(
                "SELECT id, name, status, run_mode, code FROM strategies "
                "WHERE class_name = :c ORDER BY created_at DESC"), {"c": cls})).fetchall()
            tpl_rows = (await sess.execute(text(
                "SELECT id, template_name, code_template FROM strategy_templates "
                "WHERE code_template LIKE :m"), {"m": f"%{cls}%"})).fetchall()

            print(f"strategies 副本 {len(rows)} 个 + templates 副本 {len(tpl_rows)} 个")
            todo: List[Tuple[str, str, str]] = []
            for sid, name, status, run_mode, code in rows:
                same = norm(code) == disk_hash
                print(f"  {'✅' if same else '⚠️ '} {name[:32]:<34}{status}/{run_mode}")
                if not same:
                    todo.append(("strategies", sid, name))
            for tid, tname, tcode in tpl_rows:
                same = norm(tcode) == disk_hash
                print(f"  {'✅' if same else '⚠️ '} [模板] {tname[:30]:<30}")
                if not same:
                    todo.append(("strategy_templates", tid, tname))

            print(f"\n需更新：{len(todo)} 个")
            if not apply_mode:
                print("（dry-run 结束。确认无误后加 --apply 执行）")
                await pool.close()
                return 0

            BAK_DIR.mkdir(parents=True, exist_ok=True)
            for kind, rid, name in todo:
                if kind == "strategies":
                    old = (await sess.execute(text(
                        "SELECT code FROM strategies WHERE id = :i"), {"i": rid})).scalar()
                    (BAK_DIR / f"{rid[:8]}_{datetime.now():%Y%m%d_%H%M%S}_db_before.py"
                     ).write_text(old or "", encoding="utf-8")
                    await sess.execute(text(
                        "UPDATE strategies SET code = :c WHERE id = :i"), {"c": disk, "i": rid})
                else:
                    old = (await sess.execute(text(
                        "SELECT code_template FROM strategy_templates WHERE id = :i"),
                        {"i": rid})).scalar()
                    (BAK_DIR / f"tpl{rid[:8]}_{datetime.now():%Y%m%d_%H%M%S}_db_before.py"
                     ).write_text(old or "", encoding="utf-8")
                    await sess.execute(text(
                        "UPDATE strategy_templates SET code_template = :c WHERE id = :i"),
                        {"c": disk, "i": rid})
                print(f"  ✓ 已更新 {name}")
            await sess.commit()
            print("✅ 全部提交完成（原 code 已备份到 scripts/_bak/）")
            await pool.close()
            return 0

        # ---- 同步模式 ----
        if apply_mode or show_diff:
            if not args:
                print("用法：--apply <策略ID或名称片段> / --diff <策略ID或名称片段>")
                await pool.close()
                return 2
            key = args[0]
            hits = [t for t in targets if key in t[0] or key in t[1]]
            if len(hits) != 1:
                print(f"匹配到 {len(hits)} 个实例，需唯一：")
                for h in hits:
                    print(f"  {h[0]}  {h[1]}")
                await pool.close()
                return 2
            sid, name, status, cls, code = hits[0]
            rel = CLASS_TO_FILE.get(cls or "")
            if not rel:
                print(f"❌ 未知策略类 {cls}，请先补 CLASS_TO_FILE")
                await pool.close()
                return 2
            disk = (root / rel).read_text(encoding="utf-8")
            d_only, b_only = diff_stats(disk, code)
            print(f"实例：{name} [{status}]  id={sid[:8]}")
            print(f"磁盘：{rel}  {len(disk)} 字符")
            print(f"DB  ：{len(code)} 字符")
            print(f"差异：磁盘独有 {d_only} 行 / DB 独有 {b_only} 行")
            print(f"一致性：{'✅ 一致' if norm(disk) == norm(code) else '⚠️ 分叉'}")

            if has_unique_fix(disk, code):
                print("\n🔴 DB 独有行含『修复类』内容 —— **禁止直接覆盖**，先人工合并！")
                await pool.close()
                return 3

            if show_diff:
                print("\n--- diff（- 磁盘 / + DB）---")
                for line in list(difflib.unified_diff(
                        disk.splitlines(), code.splitlines(),
                        "disk", "db", lineterm=""))[:120]:
                    print(line)
                await pool.close()
                return 0

            # 备份 → 写入
            BAK_DIR.mkdir(parents=True, exist_ok=True)
            bak = BAK_DIR / f"{sid[:8]}_{datetime.now():%Y%m%d_%H%M%S}_db_before.py"
            bak.write_text(code, encoding="utf-8")
            print(f"\n已备份原 DB code → {bak}")
            await sess.execute(text(
                "UPDATE strategies SET code = :c WHERE id = :i"), {"c": disk, "i": sid})
            await sess.commit()
            print(f"✅ 已同步 {name}")
            await pool.close()
            return 0

        # ---- 巡检模式 ----
        waivers: List[Dict[str, Any]] = []
        if use_baseline:
            waivers, base_err = load_baseline(baseline_path)
            if base_err:
                print(f"❌ 豁免清单不可用：{base_err}")
                await pool.close()
                return 2
        today = date.today()
        print("=" * 78)
        print("磁盘 ↔ DB code 一致性巡检（live 实例）")
        if use_baseline:
            print(f"豁免清单：{baseline_path.name}（{len(waivers)} 条，到期自动失效）")
        else:
            print("豁免清单：已禁用（--no-baseline）—— 按真实分叉统计")
        print("=" * 78)
        disk_cache: Dict[str, str] = {}
        bad = 0
        waived_n = 0
        unchecked = 0
        for sid, name, status, cls, code in targets:
            rel = CLASS_TO_FILE.get(cls or "")
            if not rel:
                # 未知策略类 = 巡检**没看过**这个实例，不能算通过（评审 M1：fail-open）
                unchecked += 1
                print(f"  ⚪ 未知策略类 {name[:30]:<32}{status:<9}"
                      f"class={cls!r}（无法巡检，按失败计）")
                continue
            if rel not in disk_cache:
                disk_cache[rel] = (root / rel).read_text(encoding="utf-8")
            disk = disk_cache[rel]
            if norm(disk) == norm(code):
                print(f"  ✅ {name[:30]:<32}{status:<9}一致")
                continue
            d_only, b_only = diff_stats(disk, code)
            waiver, expired = pick_waiver(sid, waivers, today)
            if waiver is not None and not expired:
                waived_n += 1
                print(f"  ⚏ 豁免 {name[:30]:<32}{status:<9}"
                      f"磁盘独有 {d_only} 行 / DB 独有 {b_only} 行")
                print(f"      原因：{waiver.get('reason')}")
                print(f"      到期：{waiver.get('until')}（到期后自动计入分叉）")
                continue
            bad += 1
            flag = "🔴 DB 含独有修复" if has_unique_fix(disk, code) else "⚠️ 分叉"
            if expired:
                flag = "⚠️ 豁免过期"
            print(f"  {flag} {name[:30]:<32}{status:<9}"
                  f"磁盘独有 {d_only} 行 / DB 独有 {b_only} 行")

        print("-" * 78)
        extra = f"，{unchecked} 个无法巡检" if unchecked else ""
        if waived_n:
            print(f"共 {len(targets)} 个 live 实例，{bad} 个分叉{extra}，{waived_n} 个豁免")
        else:
            print(f"共 {len(targets)} 个 live 实例，{bad} 个分叉{extra}")
        if not targets:
            print("⚠️ 0 个 live 实例：巡检未实际生效（连错库？），按失败处理")
            await pool.close()
            return 2
        if bad or unchecked:
            print("⚠️ 分叉不等于都要同步：**实例名带版本号的（如 v1.0-实盘）**"
                  "用当前磁盘文件覆盖会改变其身份 —— 先判断该实例是否还应存在。")
            if waived_n:
                print("   确实不该同步的，登记到 scripts/quality/sync_baseline.json"
                      "（必须写 reason 与 until）。")
        await pool.close()
        return 1 if (bad or unchecked) else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
