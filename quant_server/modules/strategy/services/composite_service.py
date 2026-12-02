# -*- coding: utf-8 -*-
"""
CompositeService — 组合实盘服务

职责:
  - 组合分组 CRUD（composite_groups 表）
  - 组合触发（依次 trigger 各策略 → 信号汇总）
  - Rebalance（CapitalAllocator 计算权重 → 落地 allocated_capital）
"""
import json
import logging
import uuid
from datetime import date, datetime
from typing import Dict, List, Any, Optional

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from modules.strategy.engines.capital_allocator import CapitalAllocator
from modules.strategy.engines.composite_weights import (
    default_allocator_params,
    looks_defensive,
    scale_in_member,
    split_by_role,
)
from shared.portfolio.constraints import apply_scale, evaluate_portfolio

logger = logging.getLogger(__name__)

#: 开关类配置的真值解析用词（JSONB 里常见 `"false"` 字符串，直接用 `if` 会当成真）。
_TRUTHY_WORDS = ("1", "true", "yes", "on", "y", "t")


def _truthy(raw: object) -> bool:
    """把 JSONB 里的开关值解析成 bool（`"false"` / `"0"` / `None` / `0` → False）。

    语义（有意非对称，评审 F22）：字符串只有 `_TRUTHY_WORDS` 白名单为真
    （`"false"` / `"0"` / `"2"` 均为假）；数值非 0 即真（`1` / `2` → 真）。
    """
    if isinstance(raw, bool):
        return raw
    if raw is None:
        return False
    if isinstance(raw, (int, float)):
        return raw != 0
    return str(raw).strip().lower() in _TRUTHY_WORDS


class CompositeService:
    """组合实盘服务"""

    def __init__(
        self,
        session: AsyncSession,
        event_engine=None,
        strategy_manager=None,
    ):
        self.session = session
        self.event_engine = event_engine
        self.strategy_manager = strategy_manager

    # =========================================================================
    # 组合分组 CRUD
    # =========================================================================

    async def create_group(self, data: dict, user_id: str) -> dict:
        """创建组合分组"""
        gid = str(uuid.uuid4())
        strategy_ids = []
        for cfg in data.get("strategy_configs", []):
            sid = cfg["strategy_id"]
            aid = cfg.get("allocator_id") or sid
            # 校验策略存在
            stmt = text("SELECT id FROM strategies WHERE id = :sid")
            row = (await self.session.execute(stmt, {"sid": sid})).first()
            if not row:
                raise ValueError(f"策略不存在: {sid}")
            strategy_ids.append({"strategy_id": sid, "allocator_id": aid})

        if len(strategy_ids) < 2:
            raise ValueError("组合至少需要 2 个策略")

        # 2026-08：未传 allocator_config 时按策略角色生成默认（与回测一致：牛市防守让位）。
        # 此前用默认 REGIME_BASE_ALLOCATION(etf_bottom/stock_low_high) 与策略 UUID 不匹配 → 等权 fallback。
        if data.get("allocator_config"):
            allocator_config = data["allocator_config"]
        else:
            allocator_config = await self._default_group_allocator_config(strategy_ids)

        stmt = text("""
            INSERT INTO composite_groups (id, name, account_id, strategy_ids, allocator_config,
                current_regime, status, created_at, updated_at)
            VALUES (:id, :name, :account_id, :strategy_ids, :allocator_config,
                :regime, :status, :now, :now)
        """)
        await self.session.execute(stmt, {
            "id": gid,
            "name": data.get("name", "组合"),
            "account_id": data.get("account_id"),
            "strategy_ids": json.dumps(strategy_ids),
            "allocator_config": json.dumps(allocator_config),
            "regime": 1,
            "status": "active",
            "now": datetime.now(),
        })

        # 反向引用
        for cfg in strategy_ids:
            await self.session.execute(
                text("UPDATE strategies SET composite_group_id = :gid WHERE id = :sid"),
                {"gid": gid, "sid": cfg["strategy_id"]},
            )

        await self.session.commit()
        logger.info(f"创建组合成功: {gid} {data.get('name')}, 策略={strategy_ids}")
        return {"id": gid, "name": data.get("name"), "strategy_ids": strategy_ids}

    async def _default_group_allocator_config(
        self, strategy_ids: list
    ) -> dict:
        """按策略角色生成默认组合分配（与回测一致：牛市防守让位进攻）。

        权重：熊 防守0.9/进攻0.1（进攻熊市空仓）、震 0.2/0.8（进攻动量主场）、牛 0/1。
        key 用 allocator_id（与 CapitalAllocator 查表一致，避免等权 fallback）。
        """
        members = [
            (cfg["allocator_id"], await self._is_defense_strategy(cfg["strategy_id"]))
            for cfg in strategy_ids
        ]
        defense_ids, attack_ids = split_by_role(members)
        # 口径统一定义在 composite_weights（T6-2）；同角色多成员均分。
        return default_allocator_params(defense_ids, attack_ids)

    @staticmethod
    def _scale_in_member(
        base: dict, allocator_id: str, weights: tuple
    ) -> dict:
        """加成员时的权重重缩放（唯一接线点，供单测 spy 断言真的委托）。"""
        return scale_in_member(base, allocator_id, weights)

    async def _is_defense_strategy(self, sid: str) -> bool:
        """按策略类名/名称判断是否为防守策略（ETF底部等）。"""
        try:
            stmt = text("SELECT class_name, name FROM strategies WHERE id = :sid")
            row = (await self.session.execute(stmt, {"sid": sid})).first()
            if not row:
                return False
            return looks_defensive(row[0], row[1])
        except Exception:
            return False

    async def get_group(self, group_id: str) -> dict:
        """获取组合详情"""
        stmt = text("SELECT * FROM composite_groups WHERE id = :id")
        row = (await self.session.execute(stmt, {"id": group_id})).first()
        if not row:
            raise ValueError(f"组合不存在: {group_id}")
        return self._row_to_dict(row)

    async def list_groups(self) -> list:
        """列出所有组合"""
        stmt = text("SELECT * FROM composite_groups ORDER BY created_at DESC")
        rows = (await self.session.execute(stmt)).all()
        return [self._row_to_dict(r) for r in rows]

    async def update_group(self, group_id: str, data: dict) -> dict:
        """更新组合"""
        row = (await self.session.execute(
            text("SELECT id FROM composite_groups WHERE id = :id"),
            {"id": group_id}
        )).first()
        if not row:
            raise ValueError(f"组合不存在: {group_id}")

        updates = {"updated_at": datetime.now()}
        if "name" in data:
            updates["name"] = data["name"]
        if "allocator_config" in data:
            updates["allocator_config"] = json.dumps(data["allocator_config"])
        if "strategy_configs" in data:
            updates["strategy_ids"] = json.dumps([
                {"strategy_id": c["strategy_id"], "allocator_id": c.get("allocator_id") or c["strategy_id"]}
                for c in data["strategy_configs"]
            ])

        set_parts = []
        params = {"id": group_id}
        for k, v in updates.items():
            set_parts.append(f"{k} = :{k}")
            params[k] = v

        await self.session.execute(
            text(f"UPDATE composite_groups SET {', '.join(set_parts)} WHERE id = :id"),
            params,
        )
        await self.session.commit()
        return await self.get_group(group_id)

    async def delete_group(self, group_id: str) -> None:
        """删除组合"""
        # 清除反向引用
        await self.session.execute(
            text("UPDATE strategies SET composite_group_id = NULL WHERE composite_group_id = :gid"),
            {"gid": group_id},
        )
        await self.session.execute(
            text("DELETE FROM composite_groups WHERE id = :id"),
            {"id": group_id},
        )
        await self.session.commit()

    # =========================================================================
    # v6.13: 组合成员管理 + 净值查询
    # =========================================================================

    async def add_strategy(self, group_id: str, strategy_id: str,
                           allocator_id: str, w0: float, w1: float, w2: float) -> dict:
        """组合添加策略：加成员 + 权重缩放 + 初始化 allocated_capital。"""
        group = await self.get_group(group_id)
        if group["status"] != "active":
            raise ValueError(f"组合状态异常: {group['status']}")

        strategy_ids = list(group.get("strategy_ids") or [])
        if any(c["strategy_id"] == strategy_id for c in strategy_ids):
            raise ValueError(f"策略 {strategy_id} 已在组合中")

        # 校验策略存在
        row = (await self.session.execute(
            text("SELECT id FROM strategies WHERE id = :sid"), {"sid": strategy_id})).first()
        if not row:
            raise ValueError(f"策略不存在: {strategy_id}")

        aid = allocator_id or strategy_id
        alloc_config = dict(group.get("allocator_config") or {})
        base = dict(alloc_config.get("REGIME_BASE_ALLOCATION") or {})

        # 权重缩放口径统一在 composite_weights（T6-2），与 ops 脚本同一份实现。
        base = self._scale_in_member(base, aid, (w0, w1, w2))
        alloc_config["REGIME_BASE_ALLOCATION"] = base

        strategy_ids.append({"strategy_id": strategy_id, "allocator_id": aid})

        # 更新组合
        await self.session.execute(
            text("""
                UPDATE composite_groups
                SET strategy_ids = :sids, allocator_config = :cfg, updated_at = :now
                WHERE id = :id
            """),
            {"id": group_id, "sids": json.dumps(strategy_ids),
             "cfg": json.dumps(alloc_config), "now": datetime.now()},
        )
        # 策略反向引用
        await self.session.execute(
            text("UPDATE strategies SET composite_group_id = :gid WHERE id = :sid"),
            {"gid": group_id, "sid": strategy_id},
        )
        # 初始化 allocated_capital = 账户余额 × 震荡权重
        account_total = await self._get_account_total(group.get("account_id"))
        init_cap = max(10000.0, account_total * float(w1))
        await self.session.execute(
            text("UPDATE strategies SET allocated_capital = :cap, updated_at = :now WHERE id = :sid"),
            {"cap": init_cap, "now": datetime.now(), "sid": strategy_id},
        )
        await self.session.commit()

        logger.info(f"组合 {group_id} 添加策略 {strategy_id} (allocator={aid}, 权重 {w0}/{w1}/{w2})")
        return {"strategy_id": strategy_id, "allocator_id": aid,
                "weights": {"0": w0, "1": w1, "2": w2}, "initial_capital": init_cap}

    async def remove_strategy(self, group_id: str, strategy_id: str) -> dict:
        """组合移除策略：移除成员 + 移除权重 + 清反向引用。

        移除最后一个策略时，组合无成员 → 自动删除整个组合（复用 delete_group，
        清反向引用 + 删组 + 快照级联删除）。
        """
        group = await self.get_group(group_id)
        strategy_ids = [c for c in group.get("strategy_ids") or [] if c["strategy_id"] != strategy_id]
        if len(strategy_ids) == len(group.get("strategy_ids") or []):
            raise ValueError(f"策略 {strategy_id} 不在组合中")

        # 最后一个策略被移除 → 组合无成员，直接删除整个组合（复用 delete_group）
        if len(strategy_ids) < 1:
            await self.delete_group(group_id)
            logger.info(f"组合 {group_id} 移除最后一个策略 {strategy_id}，组合已删除")
            return {"strategy_id": strategy_id, "composite_deleted": True}

        alloc_config = dict(group.get("allocator_config") or {})
        base = dict(alloc_config.get("REGIME_BASE_ALLOCATION") or {})
        for regime in ("0", "1", "2"):
            m = dict(base.get(regime) or {})
            # 找到该策略的 allocator_id 并移除
            for c in group["strategy_ids"]:
                if c["strategy_id"] == strategy_id:
                    m.pop(c.get("allocator_id"), None)
                    break
            base[regime] = m
        alloc_config["REGIME_BASE_ALLOCATION"] = base

        await self.session.execute(
            text("""
                UPDATE composite_groups
                SET strategy_ids = :sids, allocator_config = :cfg, updated_at = :now
                WHERE id = :id
            """),
            {"id": group_id, "sids": json.dumps(strategy_ids),
             "cfg": json.dumps(alloc_config), "now": datetime.now()},
        )
        await self.session.execute(
            text("UPDATE strategies SET composite_group_id = NULL WHERE id = :sid"),
            {"sid": strategy_id},
        )
        await self.session.commit()
        logger.info(f"组合 {group_id} 移除策略 {strategy_id}")
        return {"strategy_id": strategy_id}

    async def get_nav(self, group_id: str) -> List[Dict]:
        """组合净值序列（composite_account_snapshots）。"""
        stmt = text("""
            SELECT trade_date, total_nav, daily_return, cash, market_value,
                   regime, allocation, per_strategy
            FROM composite_account_snapshots
            WHERE composite_group_id = :gid
            ORDER BY trade_date
        """)
        rows = (await self.session.execute(stmt, {"gid": group_id})).fetchall()
        navs = []
        for r in rows:
            navs.append({
                "trade_date": str(r[0]),
                "total_nav": float(r[1] or 0),
                "daily_return": float(r[2] or 0),
                "cash": float(r[3] or 0),
                "market_value": float(r[4] or 0),
                "regime": int(r[5] or 1),
                "allocation": self._safe_json(r[6]),
                "per_strategy": self._safe_json(r[7]),
            })
        return navs

    # =========================================================================
    # 组合触发
    # =========================================================================

    async def trigger(self, group_id: str, trade_date_str: str,
                      end_date_str: Optional[str] = None,
                      symbols: Optional[List[str]] = None) -> dict:
        """
        组合触发：依次 trigger 组合中所有策略，汇总信号。

        与独立 trigger 的区别：
        - 收集所有策略信号后再统一写入 DB（而非各自 publish）
        - 可选启用信号协调（同标的合并/冲突消解）——P2 实现
        """
        group = await self.get_group(group_id)
        if group["status"] != "active":
            raise ValueError(f"组合状态异常: {group['status']}")

        if not self.strategy_manager:
            raise RuntimeError("StrategyManager 未注入")

        trade_date = date.fromisoformat(trade_date_str)
        end_date = date.fromisoformat(end_date_str) if end_date_str else trade_date

        all_raw_signals = []
        triggered = []
        skipped = []

        for cfg in group["strategy_ids"]:
            sid = cfg["strategy_id"]
            # 检查今天是否已触发
            if await self._was_triggered_today(sid, trade_date_str):
                skipped.append(sid)
                continue

            try:
                result = await self.strategy_manager.trigger_strategy(
                    strategy_id=sid,
                    trade_date=trade_date,
                    end_date=end_date,
                    symbols=symbols,
                )
                if result.get("success") and result.get("data"):
                    sigs = result["data"].get("signals", [])
                    for s in sigs:
                        s["source_strategy_id"] = sid
                    all_raw_signals.extend(sigs)
                triggered.append(sid)
            except Exception as e:
                logger.error(f"组合触发 {sid} 失败: {e}")

        # P2: CompositeSignalCoordinator.process(all_raw_signals) — 信号合并/冲突消解
        # P0: 直接返回原始信号列表

        logger.info(
            f"组合触发完成: {group_id} {trade_date}, "
            f"触发={triggered}, 跳过={skipped}, 信号={len(all_raw_signals)}"
        )

        return {
            "composite_group_id": group_id,
            "trade_date": trade_date_str,
            "regime": group.get("current_regime", 1),
            "allocation": group.get("current_allocation", {}),
            "strategies_triggered": triggered,
            "skipped_strategies": skipped,
            "total_signals": len(all_raw_signals),
            "signals": all_raw_signals,
            "conflicts": [],
        }

    # =========================================================================
    # Rebalance
    # =========================================================================

    async def rebalance(self, group_id: str) -> dict:
        """
        触发 rebalance：与每日自动 rebalance 共用同一实现（_rebalance_one_group）。

        统一两套逻辑（原手动版有独立资本落地/渐进限幅，行为不一致）：
        - regime 用最新 CSI500 判定（不再依赖缓存 current_regime）
        - 写净值快照 + 同步运行中策略 context
        """
        prev_allocation = (await self.get_group(group_id)).get("current_allocation") or {}
        result = await self._rebalance_one_group(group_id)
        payload = {
            "composite_group_id": group_id,
            "regime": result.get("regime", 1),
            "previous_allocation": prev_allocation,
            "new_allocation": result.get("allocation") or {},
            "capital_changes": result.get("capital_changes", []),
            "account_total": result.get("account_total", 0),
            # 手动 rebalance 也要能看到熔断/缩放原因（评审 F9）
            "constraints": result.get("constraints"),
        }
        # S5 复审三轮发现 1：失败必须向上传播，不能包装成“Rebalance 完成”。
        if result.get("success") is False:
            payload["success"] = False
            payload["error"] = result.get("error")
            payload["failed_capital_writes"] = result.get("failed_capital_writes", [])
        # S5 复审四轮建议 1：快照失败也要让手动 HTTP 路径看得见（否则只回 200「完成」）。
        if result.get("snapshot_error"):
            payload["snapshot_error"] = result["snapshot_error"]
        return payload

    # =========================================================================
    # v6.13: 组合每日自动 rebalance（共享账户资金池 + CSI500 regime + 同步 context）
    # =========================================================================

    async def run_daily_rebalance(self) -> Dict:
        """对每个活跃组合执行每日 rebalance。"""
        groups = await self.list_groups()
        active = [g for g in groups if g.get("status") == "active"]
        if not active:
            logger.info("无活跃组合，跳过每日 rebalance")
            return {"processed": 0}

        # 跨组合超配校验（2026-09-12）：多个活跃组合共用同一 account_id 时，各自按
        # `account_total × 权重` 独立分配（权重在组内归一化），合计会超过账户权益，
        # 且原实现无任何校验。此处只告警不阻断，避免影响既有配置，仅用于暴露失误。
        _by_account = {}
        for _g in active:
            _aid = _g.get("account_id")
            if _aid:
                _by_account.setdefault(str(_aid), []).append(_g.get("name") or _g.get("id"))
        for _aid, _names in _by_account.items():
            if len(_names) > 1:
                logger.warning(
                    "⚠️ 账户 %s 被 %d 个活跃组合共用 %s —— 各组合独立按账户总资产分配，"
                    "合计将超过账户权益（超配）。请确保同一账户任一时刻只有一个活跃组合。",
                    str(_aid)[:8], len(_names), _names,
                )

        results = []
        for group in active:
            try:
                r = await self._rebalance_one_group(group["id"])
                entry = {"composite_group_id": group["id"], **r}
                # S5 复审三轮发现 1：_rebalance_one_group 返回 success=False 时必须标 failed。
                entry["status"] = "failed" if r.get("success") is False else "success"
                results.append(entry)
            except Exception as e:
                logger.error(f"组合 {group['id']} rebalance 失败: {e}", exc_info=True)
                # S5 复审四轮发现 2：异常后必须 rollback，否则外部 session 正常退出
                # 会把残留的 pending 资本/组状态 commit 掉。
                await self.session.rollback()
                results.append({"composite_group_id": group["id"], "status": "failed", "error": str(e)})

        _failed = [r for r in results if r.get("status") == "failed"]
        if _failed:
            logger.error(
                "组合每日 rebalance：%d 个组合成功、%d 个失败 %s",
                len(results) - len(_failed), len(_failed),
                [r.get("composite_group_id") for r in _failed],
            )
        else:
            logger.info(f"组合每日 rebalance 完成: {len(results)} 个组合")
        return {"processed": len(results), "failed": len(_failed), "results": results}

    async def _rebalance_one_group(self, group_id: str) -> Dict:
        """单个组合 rebalance：
        1. regime = CSI500 vs MA250 自动判定
        2. CapitalAllocator 权重
        3. 共享账户总资产 × 权重 → 各策略 allocated_capital
        4. 落地 DB + 同步运行中策略 context.initial_capital
        5. 更新组状态 + 写组合净值快照
        """
        from modules.strategy.services.execution_service import ExecutionService

        group = await self.get_group(group_id)
        if group["status"] != "active":
            raise ValueError(f"组合状态异常: {group['status']}")

        # 1. regime 自动判定
        regime = await self._compute_regime()

        # 2. 过滤运行中策略：停止/暂停的策略不参与权重分配，资金及时让给运行中策略
        _sids = [c["strategy_id"] for c in group["strategy_ids"]]
        _status_map = {}
        if _sids:
            _rows = (await self.session.execute(
                text("SELECT id, status FROM strategies WHERE id = ANY(:ids)"),
                {"ids": _sids},
            )).fetchall()
            _status_map = {r[0]: r[1] for r in _rows}
        running_members = [c for c in group["strategy_ids"] if _status_map.get(c["strategy_id"]) == "running"]
        if not running_members:
            logger.info(f"组合 {group_id} 无运行中策略，跳过资金分配")
            return {"regime": regime, "allocation": {}, "account_total": 0.0, "capital_changes": []}

        # 3. 权重（仅运行中策略参与，权重在运行中策略间归一化）
        alloc_config = group.get("allocator_config") or {}
        alloc_ids = [c["allocator_id"] for c in running_members]
        allocator = CapitalAllocator(
            strategy_ids=alloc_ids,
            allocator_params=alloc_config,
            force_regime=regime,
        )
        # 3.5 风险平价喂数（17 号 §8-5 / T6-4）：只在开启时查库，关闭时零 SQL、输出逐位不变。
        # 分配器本身不查库（决策 D3），喂数由调用方负责；样本不足的腿由分配器内部退回基准。
        # 喂数失败（DB 抖动等）**只降级不抛错**：本条 rebalance 按基准权重继续走，
        # 否则整组当日权重都不落地（评审 F1，01 红线 / 02 §风险）。
        if _truthy(alloc_config.get("risk_parity_enabled")):
            try:
                # 窗口长度以分配器归一后的值为准（配置里的字符串/负数已在构造时纠偏）
                lookback = int(allocator._vol_lookback)
                returns_by_leg = await self._recent_strategy_returns(
                    running_members, lookback
                )
                for leg_id, returns in returns_by_leg.items():
                    for daily_return in returns:
                        allocator.update_volatility(leg_id, daily_return)
            except Exception as exc:  # noqa: BLE001 —— 降级路径，不能让 rebalance 抛
                logger.warning(
                    f"[风险平价] 组合 {group_id} 喂数失败，本轮退回 Regime 基准权重: {exc}"
                )
        allocator.rebalance(date.today(), {})
        new_allocation = allocator.allocation

        # 4. 资金池基数 = 共享账户总资产（无则用运行中策略 allocated 之和）
        account_id = group.get("account_id")
        account_total = await self._get_account_total(account_id) if account_id else 0.0
        if account_total <= 0:
            account_total = await self._get_total_allocated(running_members)

        # 4.5 组合层约束（17 号 §8-6）：总敞口 / 单标的集中度 / 回撤熔断。
        # 与回测共用 shared.portfolio.constraints 的同一份判定；触发后权重等比缩放，
        # 缩放留下的差额即现金缓冲（不再归一化，见 constraints 模块 docstring）。
        constraint_params = alloc_config.get("constraints") if alloc_config else None
        # 当日权益必须进序列：`_nav_series` 只含历史快照（快照在本次 rebalance 末尾才写），
        # 不补当日值会让单日暴跌拖到次日才熔断，且与回测口径不一致（评审 F3）。
        nav_series = list(await self._nav_series(group_id))
        if account_total > 0:
            nav_series.append(float(account_total))
        verdict = evaluate_portfolio(
            equity=account_total,
            holdings_by_strategy=await self._holdings_by_strategy(
                running_members, account_id
            ),
            nav_series=nav_series,
            params=constraint_params,
        )
        if verdict.breached:
            new_allocation = apply_scale(new_allocation, verdict.scale)
            logger.warning(
                f"[组合约束] 组合 {group_id} level={verdict.level} "
                f"scale={verdict.scale:.2f} 敞口={verdict.gross_exposure:.2%} "
                f"回撤={verdict.drawdown:.2%} 阻断新开仓={verdict.block_new_buys} "
                f"原因={'；'.join(verdict.reasons)} → 缩放后 allocation={new_allocation}"
            )

        # 5. 落地运行中策略 allocated_capital + 同步 context
        exec_svc = ExecutionService(self.session)
        capital_changes = []
        # S5 复审（2026-12-02）：资金写入失败必须中止本轮，否则会出现
        # 「资本没写、组合状态已改、净值快照已落、事件已发」的半执行。
        failed_writes: list[dict] = []
        for cfg in running_members:
            sid = cfg["strategy_id"]
            aid = cfg["allocator_id"]
            weight = new_allocation.get(aid, 0.0)
            # 2026-08 修复：固定 1 万最低保障对小账户超分配（2万账户防守20%被抬到1万→合计>total）。
            # 改为按账户比例的动态下限（5%，绝对下限 1000），weight=0 保持 0（牛市防守让位）。
            # ⚠ halt（回撤熔断）时下限会架空熔断：实测 1000 元账户 2 腿 → 每腿被抬到 1000，
            #   合计 2000 = 账户的 2 倍、halt 意图(500)的 4 倍（评审 F2）→ 熔断日不设下限。
            if verdict.block_new_buys:
                min_cap = 0.0
            else:
                min_cap = max(1000.0, account_total * 0.05)
            target = max(min_cap, account_total * weight) if weight > 0 else 0.0
            current = await self._get_strategy_allocated(sid)

            # halt 日即使减仓额度不足 1000 也必须落地（否则熔断只是日志）
            write_floor = 0.0 if verdict.block_new_buys else 1000.0
            if abs(target - current) >= write_floor and (
                write_floor > 0 or abs(target - current) > 0
            ):
                write_res = await exec_svc.update_allocated_capital(
                    sid, target, internal=True, commit=False,
                )
                if not write_res.get("success"):
                    failed_writes.append({
                        "strategy_id": sid,
                        "allocator_id": aid,
                        "target_capital": target,
                        "error": write_res.get("error", "资金写入失败"),
                        "error_code": write_res.get("error_code"),
                    })
                    logger.error(
                        "组合 %s 调仓：策略 %s 资金写入失败（%s），本轮将中止",
                        group_id, sid, write_res.get("error"),
                    )
                    continue
                capital_changes.append({
                    "strategy_id": sid, "allocator_id": aid,
                    "old_capital": current, "new_capital": target, "weight": weight,
                })

        # 5. 更新组合状态
        # S5 复审：任一策略资金没落地 → 不改组状态、不写净值、不发事件，直接如实返回失败。
        if failed_writes:
            await self.session.rollback()
            return {
                "success": False,
                "error": "部分策略资金写入失败，已中止组合状态更新",
                "failed_capital_writes": failed_writes,
                "regime": regime,
                "allocation": new_allocation,
                "account_total": account_total,
            }

        await self.session.execute(text("""
            UPDATE composite_groups
            SET current_regime = :regime, current_allocation = :alloc,
                last_rebalance_at = :now, updated_at = :now
            WHERE id = :id
        """), {"id": group_id, "regime": regime, "alloc": json.dumps(new_allocation),
               "now": datetime.now()})

        # 6. 写组合净值快照
        snapshot_error = await self._write_nav_snapshot(
            group, account_total, regime, new_allocation,
        )

        await self.session.commit()
        # 资金、组状态、净值一次性提交成功后，才同步 manager 内存
        #（提前同步会在回滚后留下“内存已改、库里没改”的漂移）。
        if self.strategy_manager:
            for _chg in capital_changes:
                self.strategy_manager.update_strategy_capital(
                    _chg["strategy_id"], _chg["new_capital"],
                )
        logger.info(f"组合 {group_id} rebalance: regime={regime}, alloc={new_allocation}, total={account_total:,.0f}")

        # 7. 组合调仓事件广播（17 号 §8-9 / T6-5）：资金已落库之后才发，
        # 这样事件里的 from/to 是"已生效"的值。异常会被吞掉（评审要求：事件不得影响调仓）。
        await self._emit_portfolio_event(
            group_id=group_id,
            trade_date=date.today().isoformat(),
            regime=regime,
            allocation=new_allocation,
            account_total=account_total,
            capital_changes=capital_changes,
            verdict=verdict,
        )

        _payload = {"regime": regime, "allocation": new_allocation,
                    "account_total": account_total, "capital_changes": capital_changes,
                    "constraints": verdict.to_dict()}
        if snapshot_error:
            # 显式暴露，不假装成功（快照失败不阻塞资金与组状态落地）
            _payload["snapshot_error"] = snapshot_error
        return _payload

    async def _emit_portfolio_event(
        self,
        *,
        group_id: str,
        trade_date: str,
        regime: int,
        allocation: Dict[str, float],
        account_total: float,
        capital_changes: List[Dict],
        verdict=None,
    ) -> None:
        """发出 `PortfolioRebalanceEvent`（广播，不承载控制流）。

        - 无事件引擎 → 静默跳过（`getattr` 容错：手工装配的实例未必有该属性）；
        - `put` 抛错 → WARNING 后继续，绝不影响资金落地（8-9 的边界）。
        """
        engine = getattr(self, "event_engine", None)
        if engine is None:
            return
        try:
            changes_by_leg: Dict[str, Dict[str, float]] = {}
            for item in capital_changes or []:
                leg = str(item.get("allocator_id", ""))
                if not leg:
                    continue
                changes_by_leg[leg] = {
                    "from": item.get("old_capital", 0.0),
                    "to": item.get("new_capital", 0.0),
                }
            from modules.strategy.events.portfolio_events import (
                PortfolioRebalanceEvent,
            )

            event = PortfolioRebalanceEvent(
                composite_group_id=str(group_id),
                trade_date=trade_date,
                regime=regime,
                allocation=allocation,
                account_total=account_total,
                capital_changes=changes_by_leg,
                constraints=verdict.to_dict() if verdict is not None else None,
            )
            # 评审 F2：EventEngine.put 是 `async def put(...) -> bool`，
            # 不 await 会让协程永不执行（事件静默丢失），也拿不到"队列满"的 False。
            accepted = await engine.put(event)
            if not accepted:
                logger.warning(
                    f"[组合事件] 组合 {group_id} 调仓事件因队列满被丢弃（不影响调仓）"
                )
        except Exception as exc:  # noqa: BLE001 —— 事件失败不能影响调仓
            logger.warning(f"[组合事件] 组合 {group_id} 调仓事件发送失败（不影响调仓）: {exc}")

    async def _compute_regime(self) -> int:
        """统一 regime：CSI500 vs MA250 ±3%带（与策略年线门、回测 CapitalAllocator 同源）。

        2026-08-27 修订：此前改读 market_state_daily（广度/情绪口径），与策略年线门
        （CSI500 vs MA250）分叉——实测 08-27 CSI500 站上年线（年线门=牛）但
        market_state_daily=BEAR，导致组合按熊市资金饿死策略的牛市信号。
        改回 CSI500 vs MA250，回测/实盘/策略三方对齐。
        """
        from shared.market_regime import compute_regime
        try:
            rows = (await self.session.execute(text(
                "SELECT trade_date, close FROM index_daily "
                "WHERE ts_code='000905.SH' ORDER BY trade_date DESC LIMIT 260"
            ))).all()
            if not rows:
                logger.warning("CSI500 无数据，默认 RANGE")
                return 1
            closes = {str(r[0])[:10]: float(r[1]) for r in rows}
            latest = max(closes.keys())
            return compute_regime(closes, latest)  # band 吃 REGIME_GATE_BAND 默认，单一来源
        except Exception as e:
            logger.warning(f"regime 判定失败(默认RANGE): {e}")
            return 1

    async def _get_account_total(self, account_id: str) -> float:
        try:
            stmt = text("SELECT total_balance FROM accounts WHERE id = :aid")
            row = (await self.session.execute(stmt, {"aid": account_id})).first()
            return float(row[0]) if row and row[0] else 0.0
        except Exception:
            return 0.0

    async def _get_total_allocated(self, strategy_ids: list) -> float:
        ids = [cfg["strategy_id"] for cfg in strategy_ids]
        if not ids:
            return 0.0
        stmt = text("SELECT COALESCE(SUM(allocated_capital), 0) FROM strategies WHERE id = ANY(:ids)")
        row = (await self.session.execute(stmt, {"ids": ids})).first()
        return float(row[0]) if row and row[0] else 0.0

    async def _get_strategy_allocated(self, sid: str) -> float:
        stmt = text("SELECT allocated_capital FROM strategies WHERE id = :sid")
        row = (await self.session.execute(stmt, {"sid": sid})).first()
        return float(row[0]) if row and row[0] else 0.0

    async def _holdings_by_strategy(
        self, members: list, account_id: Optional[str] = None
    ) -> Dict[str, Dict[str, float]]:
        """当前持仓（按策略隔离）→ `{strategy_id: {ts_code: market_value}}`。

        组合层重叠标检测的输入：`positions` 表按 `(account_id, ts_code, strategy_id)`
        隔离（`docs/sql/create_table.sql:955`），同一票可被多腿各持一份，只有按策略
        取明细才能识别「重叠」；单一 broker 聚合口径做不到（回测侧即如此，见 04 登记）。
        """
        ids = [c["strategy_id"] for c in members]
        if not ids:
            return {}
        # 组合绑定单一共享账户；不过滤 account_id 时，同一策略挂多账户会把同一票的
        # 两笔持仓互相覆盖（唯一键是 account_id+ts_code+strategy_id，评审 F11）。
        sql = (
            "SELECT strategy_id, ts_code, COALESCE(market_value, 0) "
            "FROM positions WHERE strategy_id = ANY(:ids)"
        )
        params: Dict[str, Any] = {"ids": ids}
        if account_id:
            sql += " AND account_id = :aid"
            params["aid"] = account_id
        rows = (await self.session.execute(text(sql), params)).fetchall()
        holdings: Dict[str, Dict[str, float]] = {}
        for sid, ts_code, market_value in rows:
            bucket = holdings.setdefault(sid, {})
            bucket[ts_code] = bucket.get(ts_code, 0.0) + float(market_value or 0.0)
        return holdings

    async def _recent_strategy_returns(
        self, members: List[Dict[str, Any]], days: int = 60
    ) -> Dict[str, List[float]]:
        """各腿最近 `days` 个交易日的日收益（升序）→ 风险平价的波动率输入。

        来源：`strategy_daily_performance.daily_return`（决策 D5）。限行在服务端做
        （窗口函数 ROW_NUMBER，决策 D6），避免把整段历史拉到进程里再切。

        返回键是 **allocator_id**（与 `CapitalAllocator` 的键一致），不是 strategy_id；
        某腿查不到数据就不出现在返回值里（交由分配器退回基准，决策 D4）。
        """
        if not members:
            return {}

        sid_to_leg = {c["strategy_id"]: c["allocator_id"] for c in members}
        ids = list(sid_to_leg)
        sql = text(
            "WITH ranked AS ("
            "  SELECT strategy_id, trade_date, daily_return,"
            "         ROW_NUMBER() OVER ("
            "           PARTITION BY strategy_id ORDER BY trade_date DESC"
            "         ) AS rn"
            "  FROM strategy_daily_performance"
            "  WHERE strategy_id = ANY(:ids) AND daily_return IS NOT NULL"
            ") "
            "SELECT strategy_id, daily_return FROM ranked "
            "WHERE rn <= :lim ORDER BY strategy_id, rn DESC"
        )
        rows = (await self.session.execute(
            sql, {"ids": ids, "lim": int(days)}
        )).fetchall()

        out: Dict[str, List[float]] = {}
        for strategy_id, daily_return in rows:
            leg_id = sid_to_leg.get(strategy_id)
            if leg_id is None or daily_return is None:
                continue
            out.setdefault(leg_id, []).append(float(daily_return))
        return out

    async def _nav_series(self, group_id: str, limit: int = 250) -> List[float]:
        """组合净值序列（升序，最多 `limit` 个快照）→ 回撤判定输入。

        来源：`composite_account_snapshots.total_nav`（每次 rebalance 写一行，
        `_write_nav_snapshot`）。此前该表无任何消费者。

        窗口语义：每行对应一次 rebalance（通常是每个交易日），默认取 **250** 个快照
        （≈1 年）。早期取 60 会让「峰值在 3 个月前」的回撤看不见，与回测传全量
        权益曲线的口径不一致（评审 F4）。
        """
        rows = (await self.session.execute(
            text(
                "SELECT total_nav FROM composite_account_snapshots "
                "WHERE composite_group_id = :gid AND total_nav IS NOT NULL "
                "ORDER BY trade_date DESC LIMIT :lim"
            ),
            {"gid": group_id, "lim": int(limit)},
        )).fetchall()
        return [float(r[0]) for r in reversed(rows) if r and r[0] is not None]

    async def _write_nav_snapshot(self, group, account_total, regime, allocation):
        """写组合净值快照（composite_account_snapshots）。

        返回 `None` 表示成功，否则返回错误字符串（调用方放进 `snapshot_error`，
        不再静默吞掉 —— S5 复审四轮发现 4）。
        """
        try:
            # S5 复审四轮发现 1：资金是 ORM pending 变更（commit=False），
            # 连接池 autoflush=False，不 flush 的话下面读到的 per_strategy 是旧值。
            await self.session.flush()
            per_strategy = {}
            for cfg in group["strategy_ids"]:
                per_strategy[cfg["strategy_id"]] = await self._get_strategy_allocated(cfg["strategy_id"])
            # 持仓市值 = 组内策略所有持仓 market_value 之和；cash = 总资产 - 市值
            _ids = [cfg["strategy_id"] for cfg in group["strategy_ids"]]
            mv = 0.0
            if _ids:
                _mv = (await self.session.execute(
                    text("SELECT COALESCE(SUM(market_value), 0) FROM positions WHERE strategy_id = ANY(:ids)"),
                    {"ids": _ids},
                )).first()
                if _mv and _mv[0]:
                    mv = float(_mv[0])
            cash = max(0.0, float(account_total) - mv)
            # 真实日收益：对比上一交易日快照（首日无前值则为 0）
            daily_return = 0.0
            _today = date.today()
            prev = (await self.session.execute(
                text("""
                    SELECT total_nav FROM composite_account_snapshots
                    WHERE composite_group_id = :gid AND trade_date < :d
                    ORDER BY trade_date DESC LIMIT 1
                """),
                {"gid": group["id"], "d": _today},
            )).first()
            if prev and prev[0]:
                prev_nav = float(prev[0])
                if prev_nav > 0:
                    daily_return = (float(account_total) - prev_nav) / prev_nav
            stmt = text("""
                INSERT INTO composite_account_snapshots
                (id, composite_group_id, trade_date, total_nav, daily_return,
                 cash, market_value, per_strategy, regime, allocation, created_at)
                VALUES (:id, :gid, :d, :nav, :dr, :cash, :mv, :ps, :regime, :alloc, :now)
                ON CONFLICT (composite_group_id, trade_date) DO UPDATE SET
                    total_nav = EXCLUDED.total_nav,
                    daily_return = EXCLUDED.daily_return,
                    cash = EXCLUDED.cash,
                    market_value = EXCLUDED.market_value,
                    per_strategy = EXCLUDED.per_strategy,
                    regime = EXCLUDED.regime,
                    allocation = EXCLUDED.allocation,
                    created_at = EXCLUDED.created_at
            """)
            await self.session.execute(stmt, {
                "id": str(uuid.uuid4()),
                "gid": group["id"],
                "d": _today,
                "nav": float(account_total),
                "dr": daily_return,
                "cash": cash,
                "mv": mv,
                "ps": json.dumps(per_strategy),
                "regime": regime,
                "alloc": json.dumps(allocation),
                "now": datetime.now(),
            })
        except Exception as e:
            logger.warning(f"组合净值快照写入失败(非致命): {e}")
            return str(e)
        return None

    # =========================================================================
    # Helpers
    # =========================================================================

    async def _was_triggered_today(self, strategy_id: str, trade_date_str: str) -> bool:
        """检查策略今天是否已触发过"""
        stmt = text("""
            SELECT 1 FROM signals
            WHERE strategy_id = :sid
              AND created_at::date = :d::date
              AND signal_status = 'pending_manual'
            LIMIT 1
        """)
        row = (await self.session.execute(stmt, {"sid": strategy_id, "d": trade_date_str})).first()
        return row is not None

    @staticmethod
    def _safe_json(v):
        """兼容 jsonb 列（返回 dict/list）与 text 列（JSON 字符串）的取值。

        jsonb 列经 asyncpg 反序列化后已是 dict/list，再 json.loads 会抛
        "JSON object must be str, bytes or bytearray"。统一按类型安全解析。
        """
        if v is None:
            return None
        if isinstance(v, (dict, list)):
            return v
        try:
            return json.loads(v)
        except (json.JSONDecodeError, TypeError):
            return v

    def _row_to_dict(self, row) -> dict:
        """将 DB row 转为 dict"""
        r = dict(row._mapping)
        for k in ("strategy_ids", "allocator_config", "current_allocation"):
            if k in r and isinstance(r[k], str):
                try:
                    r[k] = json.loads(r[k])
                except (json.JSONDecodeError, TypeError):
                    pass
        result = {
            "id": r.get("id"),
            "name": r.get("name"),
            "account_id": r.get("account_id"),
            "strategy_ids": r.get("strategy_ids") or [],
            "allocator_config": r.get("allocator_config") or {},
            "current_regime": r.get("current_regime", 1),
            "current_allocation": r.get("current_allocation"),
            "status": r.get("status", "active"),
            "last_rebalance_at": str(r.get("last_rebalance_at")) if r.get("last_rebalance_at") else None,
            "created_at": str(r.get("created_at")) if r.get("created_at") else None,
        }
        return result
