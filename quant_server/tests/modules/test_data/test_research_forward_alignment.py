"""T5-2：因子研究口径一致性测试（前瞻收益单点 + 资产类别分流）。

覆盖 17 号 §2-2 / §2-3 的两处缺陷：
- 分位数/稳定性分析曾用「当日」收益（`returns_data.loc[dt]`），与 IC 的「前瞻」口径不一致；
- 收益数据只查 `stock_daily`，而因子数据当前只覆盖场内基金 → 交集恒空。
"""

from __future__ import annotations

import asyncio
import inspect
from datetime import date

import numpy as np
import pandas as pd
import pytest

from modules.data.services import research_service as rs


def _returns(rows: list[list[float]], start="2024-01-01") -> pd.DataFrame:
    idx = pd.date_range(start, periods=len(rows), freq="D")
    return pd.DataFrame(rows, index=idx, columns=["A", "B"])


class TestForwardReturnRow:
    def test_returns_next_period_row(self):
        data = _returns([[0.01, 0.02], [0.03, 0.04], [0.05, 0.06]])
        row = rs._forward_research_return(data, data.index[0], 1)
        assert row is not None
        assert row["A"] == pytest.approx(0.03)
        assert row["B"] == pytest.approx(0.04)

    def test_returns_row_forward_period_ahead(self):
        data = _returns([[0.01, 0.02], [0.03, 0.04], [0.05, 0.06]])
        row = rs._forward_research_return(data, data.index[0], 2)
        assert row is not None and row["A"] == pytest.approx(0.05)

    def test_none_when_lookahead_exceeds_index(self):
        data = _returns([[0.01, 0.02], [0.03, 0.04]])
        assert rs._forward_research_return(data, data.index[-1], 1) is None
        assert rs._forward_research_return(data, data.index[0], 2) is None

    def test_none_when_dt_missing(self):
        data = _returns([[0.01, 0.02]])
        assert rs._forward_research_return(data, pd.Timestamp("2030-01-01"), 1) is None

    def test_none_on_empty_or_none(self):
        assert rs._forward_research_return(None, pd.Timestamp("2024-01-01"), 1) is None
        assert rs._forward_research_return(pd.DataFrame(), pd.Timestamp("2024-01-01"), 1) is None

    def test_forward_period_floor_is_one(self):
        data = _returns([[0.01, 0.02], [0.03, 0.04]])
        row = rs._forward_research_return(data, data.index[0], 0)
        assert row is not None and row["A"] == pytest.approx(0.03)


class TestNoSameDayReturn:
    """分位数与稳定性必须与 IC 同口径（源码级回归，防止回退）。"""

    @pytest.mark.parametrize(
        "func_name",
        ["_perform_ic_analysis", "_perform_quantile_analysis", "_perform_stability_analysis"],
    )
    def test_uses_shared_forward_helper(self, func_name):
        src = inspect.getsource(getattr(rs.FactorResearchService, func_name))
        assert "_forward_research_return(" in src, f"{func_name} 未使用前瞻收益单点"
        assert "returns_data.loc[dt]" not in src, f"{func_name} 仍在用当日收益"


class TestQuantileUsesForwardNotSameDay:
    """行为级：分位数分析的 forward_returns 必须取「下一日」，而不是「当日」。"""

    def test_quantile_forward_returns_come_from_next_day(self):
        dates = pd.date_range("2024-01-01", periods=8, freq="D")
        codes = [f"S{i}" for i in range(20)]
        rng = np.random.default_rng(7)
        factor = pd.DataFrame(rng.normal(size=(8, 20)), index=dates, columns=codes)
        # 当日收益 = 序号；下一日收益 = 序号 + 100（差异足够大，不可能混淆）
        returns = pd.DataFrame(
            np.array([[float(t) for _ in codes] for t in range(8)]), index=dates, columns=codes
        )

        grabbed: list = []
        real = rs._forward_research_return

        def spy(returns_data, dt, forward_period=1):
            row = real(returns_data, dt, forward_period)
            grabbed.append((dt, None if row is None else float(row.iloc[0])))
            return row

        rs._forward_research_return = spy
        try:
            out = asyncio.new_event_loop().run_until_complete(
                rs.FactorResearchService._perform_quantile_analysis(
                    factor, returns, {"quantile_count": 5, "forward_period": 1}
                )
            )
        finally:
            rs._forward_research_return = real

        assert isinstance(out, dict)
        assert out.get("quantile_returns") is not None
        assert grabbed, "分位数分析没有调用前瞻收益单点（行为未接线）"
        for dt, value in grabbed:
            if value is None:
                continue
            pos = returns.index.get_loc(dt)
            expected = float(returns.iloc[pos + 1].iloc[0])
            assert value == pytest.approx(expected), "取到的不是下一日收益"
            assert value != pytest.approx(float(returns.iloc[pos].iloc[0]))


class TestReturnsDataAssetSplit:
    """§2-3：ETF 走 etf_daily、股票走 stock_daily；池为空时拒绝盲取。"""

    def test_source_queries_both_tables_and_uses_codes_param(self):
        src = inspect.getsource(rs.FactorResearchService._get_returns_data_for_analysis)
        assert "is_etf" in src
        assert "EtfDaily" in src
        assert "codes" in src
        assert "get_all(limit=500)" not in src, "仍会盲取前 500 只"

    def test_empty_pool_returns_empty_and_warns(self, caplog):
        svc = object.__new__(rs.FactorResearchService)
        with caplog.at_level("WARNING", logger="modules.data.services.research_service"):
            out = asyncio.new_event_loop().run_until_complete(
                svc._get_returns_data_for_analysis(
                    universe=None,
                    codes=[],
                    start_date=date(2024, 1, 1),
                    end_date=date(2024, 2, 1),
                )
            )
        assert out.empty
        assert any("拒绝盲取前 500" in str(r.message) for r in caplog.records)

    def test_etf_pool_queries_etf_daily_not_stock_daily(self):
        statements: list[str] = []

        class _FakeResult:
            def scalars(self):
                return self

            def all(self):
                return []

        class _FakeSession:
            async def execute(self, stmt):
                statements.append(str(stmt))
                return _FakeResult()

        svc = object.__new__(rs.FactorResearchService)
        svc.session = _FakeSession()
        asyncio.new_event_loop().run_until_complete(
            svc._get_returns_data_for_analysis(
                universe=["510050.SH", "159915.SZ"],
                start_date=date(2024, 1, 1),
                end_date=date(2024, 2, 1),
            )
        )
        assert statements, "没有发出任何查询"
        assert any("etf_daily" in s for s in statements), "ETF 池没有查 etf_daily"
        assert not any("stock_daily" in s for s in statements), "ETF 池误查了 stock_daily"

    def test_stock_pool_queries_stock_daily_not_etf_daily(self):
        statements: list[str] = []

        class _FakeResult:
            def scalars(self):
                return self

            def all(self):
                return []

        class _FakeSession:
            async def execute(self, stmt):
                statements.append(str(stmt))
                return _FakeResult()

        svc = object.__new__(rs.FactorResearchService)
        svc.session = _FakeSession()
        asyncio.new_event_loop().run_until_complete(
            svc._get_returns_data_for_analysis(
                universe=["600000.SH"],
                start_date=date(2024, 1, 1),
                end_date=date(2024, 2, 1),
            )
        )
        assert statements, "没有发出任何查询"
        assert any("stock_daily" in s for s in statements), "股票池没有查 stock_daily"
        assert not any("etf_daily" in s for s in statements), "股票池误查了 etf_daily"

    def test_pool_dedup_and_order_is_deterministic(self):
        src = inspect.getsource(rs.FactorResearchService._get_returns_data_for_analysis)
        assert "seen = set()" in src, "池未去重保序"


class TestHelperIndexEdgeCases:
    """评审 R5/R7：重复索引与倒序索引的行为要钉死（此前无用例）。"""

    def test_duplicate_index_returns_none(self):
        idx = pd.DatetimeIndex(["2024-01-01", "2024-01-01", "2024-01-02"])
        data = pd.DataFrame([[0.1, 0.2], [0.3, 0.4], [0.5, 0.6]], index=idx, columns=["A", "B"])
        # get_loc 返回切片 → 位置不唯一，必须放弃（否则会错位取数）
        assert rs._forward_research_return(data, pd.Timestamp("2024-01-01"), 1) is None

    def test_reversed_index_is_sorted_before_lookup(self):
        idx = pd.DatetimeIndex(["2024-01-03", "2024-01-02", "2024-01-01"])
        data = pd.DataFrame([[0.3, 0.3], [0.2, 0.2], [0.1, 0.1]], index=idx, columns=["A", "B"])
        row = rs._forward_research_return(data, pd.Timestamp("2024-01-01"), 1)
        assert row is not None and row["A"] == pytest.approx(0.2)


class TestUniverseCodesPoolPriority:
    """评审 M1：默认入口 `universe=["000300.SH"]` 与 ETF 因子数据不相交时，
    必须回退到因子覆盖代码，否则收益列 ∩ 因子列 = ∅ → IC 恒 0。
    """

    @staticmethod
    def _svc(statements: list[str]):
        class _FakeResult:
            def scalars(self):
                return self

            def all(self):
                return []

        class _FakeSession:
            async def execute(self, stmt):
                statements.append(str(stmt))
                return _FakeResult()

        svc = object.__new__(rs.FactorResearchService)
        svc.session = _FakeSession()
        return svc

    def test_disjoint_universe_falls_back_to_factor_codes(self, caplog):
        statements: list[str] = []
        svc = self._svc(statements)
        with caplog.at_level("WARNING"):
            asyncio.new_event_loop().run_until_complete(
                svc._get_returns_data_for_analysis(
                    universe=["600000.SH", "000001.SZ"],  # 股票宇宙
                    start_date=date(2024, 1, 1),
                    end_date=date(2024, 2, 1),
                    codes=["510050.SH", "159915.SZ"],  # 因子只覆盖 ETF
                )
            )
        assert any("无交集" in r.message for r in caplog.records), "缺少无交集告警"
        assert any("etf_daily" in s for s in statements), "回退后没有查 etf_daily"

    def test_overlapping_universe_is_used_as_is(self):
        statements: list[str] = []
        svc = self._svc(statements)
        asyncio.new_event_loop().run_until_complete(
            svc._get_returns_data_for_analysis(
                universe=["510050.SH", "600000.SH"],
                start_date=date(2024, 1, 1),
                end_date=date(2024, 2, 1),
                codes=["510050.SH"],
            )
        )
        assert any("etf_daily" in s for s in statements), "交集里的 ETF 没查 etf_daily"
        assert not any("stock_daily" in s for s in statements), "交集外的 600000.SH 不该被查"


class TestNonSqlAlchemyErrorPropagates:
    """评审 m1：异常已收窄为 `SQLAlchemyError`，非数据库错误必须冒泡（不许伪装成无行情）。"""

    def test_non_sqlalchemy_error_is_not_swallowed(self):
        class _BoomSession:
            async def execute(self, stmt):  # noqa: ARG002
                raise ValueError("表/列写错了")

        svc = object.__new__(rs.FactorResearchService)
        svc.session = _BoomSession()
        with pytest.raises(ValueError, match="表/列写错了"):
            asyncio.new_event_loop().run_until_complete(
                svc._get_returns_data_for_analysis(
                    universe=["600000.SH"],
                    start_date=date(2024, 1, 1),
                    end_date=date(2024, 2, 1),
                )
            )


class TestIcAnalysisIsCoroutine:
    """评审 R1 回归：三处分析必须是协程函数（调用方 `await method(...)`）。

    历史事故：补丁把 `_perform_ic_analysis` 从 `async def` 改成 `def`，
    999 个用例全绿但 `analyze_factor` / `research_factor` / `compare_factors`
    全链路 `TypeError: object dict can't be used in 'await' expression`。
    """

    @pytest.mark.parametrize(
        "func_name",
        ["_perform_ic_analysis", "_perform_quantile_analysis", "_perform_stability_analysis"],
    )
    def test_analysis_methods_are_coroutine_functions(self, func_name):
        assert inspect.iscoroutinefunction(
            getattr(rs.FactorResearchService, func_name)
        ), f"{func_name} 必须是 async def（调用方 await 它）"

    def test_ic_analysis_awaits_and_returns_dict(self):
        dates = pd.date_range("2024-01-01", periods=6, freq="D")
        codes = [f"S{i}" for i in range(20)]
        rng = np.random.default_rng(11)
        factor = pd.DataFrame(rng.normal(size=(6, 20)), index=dates, columns=codes)
        returns = pd.DataFrame(rng.normal(size=(6, 20)) / 100, index=dates, columns=codes)

        out = asyncio.new_event_loop().run_until_complete(
            rs.FactorResearchService._perform_ic_analysis(
                factor, returns, {"forward_period": 1}
            )
        )
        # 真正 await 得到的结果必须是 dict（同步函数在此处会抛 TypeError）
        assert isinstance(out, dict)
        assert "ic_mean" in out
        assert out["ic_mean"] is not None
