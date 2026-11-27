# -*- coding: utf-8 -*-
"""
CapitalAllocator — 多策略资金分配器

================================================================================
职责
================================================================================
按市场 Regime + 可选风险平价动态分配多策略之间的资金权重。

- Regime 基准权重：熊市 ETF 多、牛市股票多
- 风险平价微调（P1）：按各策略 Universe 的逆波动率调整
- 信号权重缩放：每个策略的信号 weight × alloc_ratio → Broker 统一资金池

================================================================================
与现有系统的关系
================================================================================
- 不是 Engine（不继承 EngineBase），不响应事件
- 不是 Service（持有状态：滚动波动率缓冲区）
- 放在 modules/strategy/engines/，作为 StrategyManager 的同级编排组件
- 不改 StrategyManager / Broker / 策略代码

================================================================================
版本历史
================================================================================
P0: 固定 Regime + 固定比例分配（无风险平价）
P1: 动态 Regime（CSI500 MA）+ 策略日收益波动率 + 风险平价（可选，默认关闭）
P2: pause/resume 休眠 + resume 预热 + 主动再平衡
"""
import logging
import math
from collections import deque
from datetime import date
from typing import Dict, List, Optional

import numpy as np

from shared.market_regime import REGIME_GATE_BAND

from modules.strategy.engines.composite_weights import (
    LEGACY_TWO_MEMBER_ALLOCATION,
    RP_MIN_OBSERVATIONS,
    WEIGHT_LOWER_BOUND,
    WEIGHT_UPPER_BOUND,
    annualized_volatility,
    blend_allocation,
    constrained_normalize,
    inverse_volatility_weights,
)

logger = logging.getLogger(__name__)


class CapitalAllocator:
    """
    多策略资金分配器。

    使用方式:
        allocator = CapitalAllocator(
            strategy_ids=["etf_bottom", "stock_low_high"],
            force_regime=1,  # 0=BEAR 1=RANGE 2=BULL
        )
        # 每日回测循环中：
        allocator.rebalance(trade_date, bar_dict)
        # 信号缩放：sig.weight *= allocator.get_weight(sig.strategy_id)
    """

    # ------------------------------------------------------------------
    # Regime → strategy_id → 基准权重
    # strategy_id 映射: etf_bottom=ETF底部策略, stock_low_high=低吸轮动策略
    # ------------------------------------------------------------------
    # 单一来源：`modules/strategy/engines/composite_weights.py`（T6-2 组合公共化）。
    # 注意这是 **legacy 两成员口径**，仅作"allocator_id 与配置完全对不上"时的兜底常量；
    # 真实组合/回测一律由 `build_default_allocation()` 按角色生成并写入 allocator_config。
    REGIME_BASE_ALLOCATION: Dict[int, Dict[str, float]] = {
        int(regime): dict(weights)
        for regime, weights in LEGACY_TWO_MEMBER_ALLOCATION.items()
    }

    # ------------------------------------------------------------------
    # 默认参数
    # ------------------------------------------------------------------
    DEFAULT_PARAMS = {
        "risk_parity_enabled": False,     # P1: 是否启用风险平价微调
        "vol_lookback": 60,               # 波动率回溯窗口（交易日）
        "vol_floor": 0.01,                # 年化波动率下限
        "vol_cap": 2.0,                   # 年化波动率上限
        "rp_blend_strength": 0.3,         # 风险平价混合强度: 0=纯 Regime, 1=纯 RP
        "rp_rebalance_freq": "monthly",   # RP 重算频率: daily/weekly/monthly
        # 波动率最少样本数：低于此数视为「无有效波动率」→ 该腿退回基准（见 T6-4 决策 D4）
        "rp_min_observations": RP_MIN_OBSERVATIONS,
        # CSI500 vs MA250 偏离阈值（±3% 带，全系统单一来源 shared.market_regime.REGIME_GATE_BAND）。
        # 2026-11-26 修正：原为 0.0（二元门），与高波动 annual_gate_band=0.03 并不对齐，
        # 实测 2023-01~2026-11 共 940 个交易日中两口径 regime 不一致 164 天（17.45%），
        # 且 band=0 时 RANGE 恒为 0 天 → 组合层从未走过 50/50 均衡分支。
        "regime_gate_band": REGIME_GATE_BAND,
    }

    def __init__(
        self,
        strategy_ids: List[str],
        allocator_params: Optional[Dict] = None,
        force_regime: Optional[int] = None,
        csi500_closes: Optional[Dict] = None,
    ):
        """
        Args:
            strategy_ids: 参与分配的策略 ID 列表，如 ["etf_bottom", "stock_low_high"]
            allocator_params: 分配器参数字典（覆盖 DEFAULT_PARAMS）
            force_regime: P0 固定 Regime 值。合法值 0/1/2，超出钳制为 1。
                          None 时默认 RANGE=1。
            csi500_closes: {trade_date: close} — 回测/实盘传入 CSI500 历史，
                           force_regime 为 None 时据此动态判定 regime（P1）。
        """
        self._strategy_ids = list(strategy_ids)
        self._params = {**self.DEFAULT_PARAMS, **(allocator_params or {})}

        # v6.13: 支持组合分组配置自定义 REGIME_BASE_ALLOCATION（覆盖类常量）。
        # 这样新增策略时只需改 composite_groups.allocator_config，无需改代码。
        # 注意 JSON 存储的 key 是字符串，需归一化为 int。
        _cfg_base = (allocator_params or {}).get("REGIME_BASE_ALLOCATION")
        if _cfg_base:
            try:
                self._base_allocation = {
                    int(k): dict(v) for k, v in _cfg_base.items()
                }
            except Exception:
                logger.warning("allocator_config.REGIME_BASE_ALLOCATION 解析失败，用类常量")
                self._base_allocation = self.REGIME_BASE_ALLOCATION
        else:
            self._base_allocation = self.REGIME_BASE_ALLOCATION

        # Regime 状态
        if force_regime is not None and force_regime not in (0, 1, 2):
            logger.warning(
                f"force_regime={force_regime} 不在 [0,2] 范围内，钳制为 RANGE=1"
            )
            force_regime = 1
        self._force_regime = force_regime
        self._csi500_closes = csi500_closes or {}
        self._regime = force_regime if force_regime is not None else 1
        self._prev_regime: Optional[int] = None

        # 当前分配权重 {strategy_id: weight}
        self._allocation: Dict[str, float] = {}
        self._last_rebalance_date: Optional[date] = None
        self._rebalance_counter = 0

        # ---- 风险平价状态（T6-4） ----
        # 波动率窗口与最小样本数做一次归一（配置来自 JSONB，可能是字符串/浮点/负数）：
        # 直接进 `deque(maxlen=…)` 会抛 ValueError/TypeError，等于把配置错误变成运行期崩溃
        # （评审 F3）。这里统一成整数并给下限，`rp_min_observations` 不得超过窗口长度，
        # 否则该腿永远拿不到波动率且静默退回基准（评审 F4）。
        self._vol_lookback = self._normalize_lookback(self._params.get("vol_lookback"))
        self._rp_min_observations = self._normalize_min_observations(
            self._params.get("rp_min_observations"), self._vol_lookback
        )
        self._params["vol_lookback"] = self._vol_lookback
        self._params["rp_min_observations"] = self._rp_min_observations

        # 每个策略的日收益滚动缓冲 {allocator_id: deque(maxlen=vol_lookback)}。
        # 由调用方通过 `update_volatility()` 喂入（分配器本身不查库，保持纯计算）。
        self._vol_buffers: Dict[str, deque] = {
            sid: deque(maxlen=self._vol_lookback) for sid in self._strategy_ids
        }
        # 已警告过的未知 allocator_id（同一个 id 只刷一次 WARNING）
        self._warned_vol_ids: set = set()

    #: `vol_lookback` 上限：每次 rebalance 要按「每腿 N 行」拉库 + 分配 deque，
    #: 无上限时一个错配置（如 100000）就能打爆内存与数据库（评审 F18）。
    MAX_VOL_LOOKBACK: int = 5000

    @staticmethod
    def _normalize_lookback(raw: object) -> int:
        """`vol_lookback` → int（2 ≤ N ≤ MAX_VOL_LOOKBACK），非法值回落默认并 WARNING。"""
        try:
            value = int(float(raw))  # type: ignore[arg-type]
        except (TypeError, ValueError, OverflowError):
            logger.warning(
                f"CapitalAllocator: vol_lookback={raw!r} 无法转为整数，"
                f"回落到默认 {CapitalAllocator.DEFAULT_PARAMS['vol_lookback']}"
            )
            return int(CapitalAllocator.DEFAULT_PARAMS["vol_lookback"])
        if value < 2:
            logger.warning(
                f"CapitalAllocator: vol_lookback={value} 小于下限 2（至少要有 2 个"
                f"样本才能算 std），回落到默认 {CapitalAllocator.DEFAULT_PARAMS['vol_lookback']}"
            )
            return int(CapitalAllocator.DEFAULT_PARAMS["vol_lookback"])
        if value > CapitalAllocator.MAX_VOL_LOOKBACK:
            logger.warning(
                f"CapitalAllocator: vol_lookback={value} 超过上限 "
                f"{CapitalAllocator.MAX_VOL_LOOKBACK}（每腿要按此拉库并分配缓冲），"
                f"已钳到上限"
            )
            return CapitalAllocator.MAX_VOL_LOOKBACK
        return value

    @staticmethod
    def _normalize_min_observations(raw: object, lookback: int) -> int:
        """`rp_min_observations` → int，且不得大于窗口长度（否则永远不生效）。"""
        try:
            value = int(float(raw))  # type: ignore[arg-type]
        except (TypeError, ValueError, OverflowError):
            logger.warning(
                f"CapitalAllocator: rp_min_observations={raw!r} 无法转为整数，"
                f"回落到默认 {RP_MIN_OBSERVATIONS}"
            )
            value = RP_MIN_OBSERVATIONS
        if value < 2:
            value = 2
        if value < RP_MIN_OBSERVATIONS:
            logger.warning(
                f"CapitalAllocator: rp_min_observations={value} < 经验门槛 "
                f"{RP_MIN_OBSERVATIONS}，波动率与权重可能被放大（技术可用、统计意义弱）"
            )
        if value > lookback:
            logger.warning(
                f"CapitalAllocator: rp_min_observations={value} 大于 vol_lookback="
                f"{lookback}，该腿将永远拿不到波动率，已钳到 {lookback}"
            )
            value = lookback
        return value

    # =========================================================================
    # P0: 核心方法
    # =========================================================================

    def rebalance(self, trade_date: date, bar_dict: dict) -> None:
        """
        每日调用：判定 Regime → 必要时重算权重。

        调用时机: Broker.match_orders() 之后、handle_bar_batch() 之前。

        Args:
            trade_date: 当前交易日
            bar_dict: {ts_code: BarData}，当日所有标的行情
        """
        # ---- 判定 Regime ----
        self._regime = self._get_regime(trade_date, bar_dict)

        # ---- 决定是否 rebalance ----
        regime_changed = self._regime != self._prev_regime
        need_rp_rebalance = self._should_rp_rebalance(trade_date)

        if regime_changed or need_rp_rebalance or not self._allocation:
            self._allocation = self._compute_allocation()
            self._prev_regime = self._regime
            self._last_rebalance_date = trade_date
            logger.info(
                f"CapitalAllocator rebalance @ {trade_date}: "
                f"regime={self._regime}, alloc={self._allocation}"
            )

    def get_weight(self, strategy_id: str) -> float:
        """获取某策略当前的资金分配权重（0~1）。"""
        return self._allocation.get(strategy_id, 0.0)


    # =========================================================================
    # P0: Regime 判定（固定值）
    # =========================================================================

    def _get_regime(self, trade_date: date, bar_dict: dict) -> int:
        """
        获取当前市场 Regime。

        - force_regime 显式传入 → 用固定值（用户覆盖）
        - 否则用 csi500_closes 动态判定（P1，对齐实盘 _compute_regime：close vs MA250 带 3% 带）
        - 数据不足 → 默认 RANGE=1
        """
        if self._force_regime is not None:
            return self._force_regime
        if self._csi500_closes:
            from shared.market_regime import compute_regime
            band = float(self._params.get("regime_gate_band", REGIME_GATE_BAND))
            return compute_regime(self._csi500_closes, trade_date, band)
        return 1  # 默认 RANGE

    # =========================================================================
    # P0: 权重计算
    # =========================================================================

    def _compute_allocation(self) -> Dict[str, float]:
        """
        计算最终资金分配权重。

        P0: 直接从 REGIME_BASE_ALLOCATION 查表，归一化。
        P1: Regime 基准 + 风险平价混合 + clamp + 归一化。

        Returns:
            {strategy_id: weight}；除「上界顶满的现金缓冲」情形外和为 1.0
            （单腿组合为 0.95，见 `composite_weights.constrained_normalize`）。
        """
        if not self._strategy_ids:
            return {}

        base_raw = self._base_allocation.get(self._regime)
        if base_raw is None:
            # 未知 Regime → 均分。评审 F9：均分也必须过上下界约束，
            # 否则单腿组合会拿到 100%（与本 REQ「上限真正生效」的目标冲突）。
            logger.warning(
                f"CapitalAllocator: regime={self._regime} 不在 REGIME_BASE_ALLOCATION 中，"
                f"退化为均分（仍受 {WEIGHT_LOWER_BOUND:.0%}/"
                f"{WEIGHT_UPPER_BOUND:.0%} 约束）"
            )
            n = len(self._strategy_ids)
            return self._normalize_and_clamp(
                {sid: 1.0 / n for sid in self._strategy_ids}
            )

        # 过滤：仅保留配置中的 strategy_ids，对未知 ID 打 warning
        base = {}
        for sid in self._strategy_ids:
            w = base_raw.get(sid)
            if w is None:
                logger.warning(
                    f"CapitalAllocator: allocator_id='{sid}' 不在 "
                    f"REGIME_BASE_ALLOCATION[{self._regime}] 中，权重设为 0。 "
                    f"已知 key: {list(base_raw.keys())}"
                )
                base[sid] = 0.0
            else:
                base[sid] = w

        # P0: 纯 Regime 基准（无风险平价）
        if not self._params.get("risk_parity_enabled", False):
            return self._normalize_and_clamp(base)

        # P1: Regime + 风险平价混合（已实现，见 _blend_with_risk_parity）
        return self._blend_with_risk_parity(base)

    def _normalize_and_clamp(
        self, weights: Dict[str, float]
    ) -> Dict[str, float]:
        """
        归一化 + 上下界钳制 [5%, 95%]（委托 composite_weights.constrained_normalize）。

        8-8（T6-5）：旧实现是「归一化 → clamp → 再归一化」，最后一步把刚钳住的下限
        又压回 5% 以下（3 腿 `{0.01,0.01,0.98}` → `0.0476/0.0476/0.9048`）。现改为
        `constrained_normalize` 的带约束归一化（先钳后补差，`n×5% > 100%` 时降级均分
        并告警）。
        """
        normalized = constrained_normalize(weights)
        # 全 0 输入时旧实现按 self._strategy_ids 均分；constrained_normalize 已对传入的
        # 键均分，这里只在键集为空时兜底，保证返回值非空（调用方按 sid 取权重）。
        # 二轮评审 N3：兜底也必须过约束 —— 早前直接 `1.0 / n`，单腿时会返回 100%
        # （破 0.95），与 AC-5「空输入均分同样受 upper」相矛盾。
        if not normalized and self._strategy_ids:
            return constrained_normalize({sid: 0.0 for sid in self._strategy_ids})
        return normalized

    # =========================================================================
    # P0: RP rebalance 调度（按 rp_rebalance_freq 判定；实盘每次新建分配器使其不生效，见 T6-4.4）
    # =========================================================================

    def _should_rp_rebalance(self, trade_date: date) -> bool:
        """
        判断是否需要按 RP 频率触发 rebalance。

        P0: 无风险平价，仅 Regime 变化时触发。返回 False。
        P1: 根据 rp_rebalance_freq 判断。
        """
        if not self._params.get("risk_parity_enabled", False):
            return False

        freq = self._params.get("rp_rebalance_freq", "monthly")
        if freq == "daily":
            return True
        if freq == "weekly":
            # 每 5 个交易日
            self._rebalance_counter += 1
            return self._rebalance_counter % 5 == 0
        if freq == "monthly":
            # 每 22 个交易日
            self._rebalance_counter += 1
            return self._rebalance_counter % 22 == 0
        return False

    # =========================================================================
    # P1: 风险平价混合（T6-4 真实现；risk_parity_enabled=False 时不调用）
    # =========================================================================

    def _blend_with_risk_parity(
        self, base: Dict[str, float]
    ) -> Dict[str, float]:
        """
        Regime 基准 + 风险平价微调 → 最终分配（T6-4 真实现）。

        步骤：
        1. 只对「基准权重 > 0 且已有有效波动率」的腿收集 σ；
        2. 一条有效波动率都没有 → 退回基准（等价关闭，只打一条 INFO）；
        3. `w = (1-s)·base + s·(1/σ 归一)`，再走 `_normalize_and_clamp`。

        注意：基准权重为 0 的腿（如牛市不让防守参与）**永远保持 0** —— 逆波动率
        不该把"择时决定不配钱"的腿救回来。
        """
        vols: Dict[str, float] = {}
        for sid, weight in base.items():
            if weight <= 0:
                continue
            vol = self.strategy_volatility(sid)
            if vol is not None:
                vols[sid] = vol

        if not vols:
            logger.info(
                "CapitalAllocator: 风险平价已开启但无有效波动率样本"
                f"（需要 ≥{self._params.get('rp_min_observations')} 个交易日），"
                "本轮退回 Regime 基准权重"
            )
            return self._normalize_and_clamp(base)

        overlay = inverse_volatility_weights(
            vols,
            vol_floor=self._params.get("vol_floor", 0.01),
            vol_cap=self._params.get("vol_cap", 2.0),
        )
        if not overlay:
            logger.info(
                "CapitalAllocator: 风险平价的波动率全部非法（floor/cap 配置可疑），"
                "本轮退回 Regime 基准权重"
            )
            return self._normalize_and_clamp(base)

        blended = blend_allocation(
            base, overlay, strength=self._params.get("rp_blend_strength", 0.3)
        )
        return self._normalize_and_clamp(blended)

    # =========================================================================
    # 风险平价：波动率喂入与查询（T6-4）
    # =========================================================================

    def update_volatility(self, strategy_id: str, daily_return: float) -> bool:
        """喂入一个交易日的策略日收益（由实盘/回测调用方提供）。

        Returns:
            True = 已记录；False = 未知 allocator_id 或非有限值（不写缓冲，不抛异常）。
        """
        if strategy_id not in self._vol_buffers:
            if strategy_id not in self._warned_vol_ids:
                self._warned_vol_ids.add(strategy_id)
                logger.warning(
                    f"CapitalAllocator.update_volatility: 未知 allocator_id="
                    f"'{strategy_id}'（已知: {list(self._vol_buffers)}），该样本被忽略"
                )
            return False
        if isinstance(daily_return, bool):
            logger.warning(
                f"CapitalAllocator.update_volatility: allocator_id='{strategy_id}' "
                f"收到 bool 日收益 {daily_return!r}（True/False 会被当成 100%/0%），已拒绝"
            )
            return False
        try:
            value = float(daily_return)
        except (TypeError, ValueError):
            return False
        if not math.isfinite(value):
            return False
        self._vol_buffers[strategy_id].append(value)
        return True

    def strategy_volatility(self, strategy_id: str) -> Optional[float]:
        """某策略的年化波动率；样本不足或方差为 0 → None（不猜）。"""
        buf = self._vol_buffers.get(strategy_id)
        if not buf:
            return None
        return annualized_volatility(
            list(buf), min_observations=self._rp_min_observations
        )

    # =========================================================================
    # 查询接口
    # =========================================================================

    @property
    def regime(self) -> int:
        """当前 Regime: 0=BEAR, 1=RANGE, 2=BULL。"""
        return self._regime

    @property
    def allocation(self) -> Dict[str, float]:
        """当前各策略资金分配权重（只读）。"""
        return dict(self._allocation)

    def __repr__(self) -> str:
        return (
            f"CapitalAllocator(regime={self._regime}, "
            f"allocation={self._allocation}, "
            f"strategies={self._strategy_ids})"
        )
