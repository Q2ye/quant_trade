"""基本面因子 PIT：可见日必须是公告日（T4-1 / 17 号 §2-1）。

背景：``research_service._get_financial_data`` 的取数 SQL 已按 ``f_ann_date``
过滤（只取查询时点之前已公告的报表），但**归并键与 DataFrame 索引仍用报告期
``end_date``**，``reindex(..., method="ffill")`` 于是让三季报在 9/30 当天就"可见"，
而它实际是 10 月下旬才公告的 —— 典型"用报告期冒充可见日"的未来函数。

本文件锁死改后的契约：
1. 索引 = 公告日 ``f_ann_date``；2. ``report_date`` 只作标注列；
3. 公告日缺口的期次被剔除（宁可少一期，不可提前可见）；
4. 同一公告日多期时保留报告期较新的一期。
"""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace

import pandas as pd
import pytest

from modules.data.services.research_service import FactorResearchService


class _Scalars:
    def __init__(self, rows):
        self._rows = rows

    def all(self):
        return list(self._rows)


class _Result:
    def __init__(self, rows):
        self._rows = rows

    def scalars(self):
        return _Scalars(self._rows)


class _FakeSession:
    """按调用顺序返回：第 1 次 = 收入表，第 2 次 = 平衡表。"""

    def __init__(self, income_rows, balance_rows=None):
        self._queue = [_Result(income_rows), _Result(balance_rows or [])]
        self.calls = 0

    async def execute(self, _stmt):
        rows = self._queue[min(self.calls, len(self._queue) - 1)]
        self.calls += 1
        return rows


_INCOME_FIELDS = {
    "basic_eps": None,
    "diluted_eps": None,
    "revenue": 1_000.0,
    "oper_cost": 600.0,
    "operate_profit": 300.0,
    "n_income": 200.0,
    "n_income_attr_p": 180.0,
}


class _Row:
    """报表行替身：已知字段取给定值，未知字段一律 None。"""

    def __init__(self, **kwargs):
        self.__dict__.update(_INCOME_FIELDS)
        self.__dict__.update(
            {
                "total_assets": None,
                "total_liab": None,
                "total_equity": None,
                "total_share": None,
                "float_share": None,
                "bps": None,
            }
        )
        self.__dict__.update(kwargs)

    def __getattr__(self, _name):  # 任何未显式设置的属性 → None
        return None


def _service(income_rows, balance_rows=None) -> FactorResearchService:
    svc = FactorResearchService.__new__(FactorResearchService)  # 跳过 __init__ 的 DB 依赖
    svc.session = _FakeSession(income_rows, balance_rows)
    svc.financial_repo = object()
    return svc


def _income(end_date, ann_date, eps):
    return _Row(end_date=end_date, f_ann_date=ann_date, basic_eps=eps)


@pytest.mark.asyncio
async def test_value_is_invisible_before_announcement_date():
    """公告日前一天必须仍取上一期（Q2）的值，绝不能提前拿到 Q3。"""
    svc = _service(
        [
            _income(date(2026, 6, 30), date(2026, 8, 25), eps=0.5),
            _income(date(2026, 9, 30), date(2026, 10, 28), eps=0.7),
        ]
    )
    df = await svc._get_financial_data("000001.SZ", date(2026, 10, 20), date(2026, 10, 30))

    assert df is not None
    assert df.loc[pd.Timestamp("2026-10-27"), "eps"] == pytest.approx(0.5)
    assert df.loc[pd.Timestamp("2026-10-28"), "eps"] == pytest.approx(0.7)


@pytest.mark.asyncio
async def test_report_period_end_does_not_leak_new_quarter():
    """报告期末（9/30）不得出现该期值 —— 这是改前最大的漏洞。"""
    svc = _service(
        [
            _income(date(2026, 6, 30), date(2026, 8, 25), eps=0.5),
            _income(date(2026, 9, 30), date(2026, 10, 28), eps=0.7),
        ]
    )
    df = await svc._get_financial_data("000001.SZ", date(2026, 9, 28), date(2026, 10, 2))

    assert df.loc[pd.Timestamp("2026-09-30"), "eps"] == pytest.approx(0.5)


@pytest.mark.asyncio
async def test_index_is_announcement_date_and_report_date_is_a_column():
    svc = _service([_income(date(2026, 9, 30), date(2026, 10, 28), eps=0.7)])
    df = await svc._get_financial_data("000001.SZ", date(2026, 10, 1), date(2026, 11, 2))

    assert "report_date" in df.columns
    # 公告日之前该期不可见（NaN），之后可见
    assert pd.isna(df.loc[pd.Timestamp("2026-10-27"), "eps"])
    assert df.loc[pd.Timestamp("2026-10-28"), "eps"] == pytest.approx(0.7)
    assert df.loc[pd.Timestamp("2026-10-28"), "report_date"] == pd.Timestamp("2026-09-30")


@pytest.mark.asyncio
async def test_rows_without_announcement_date_are_dropped(caplog):
    """公告日缺失 → 该期不进因子（红线），并留下告警。"""
    svc = _service([_income(date(2026, 9, 30), None, eps=0.7)])

    with caplog.at_level("WARNING"):
        df = await svc._get_financial_data("000001.SZ", date(2026, 10, 1), date(2026, 10, 10))

    assert df is None
    assert any("缺少公告日" in r.message for r in caplog.records)


@pytest.mark.asyncio
async def test_same_announcement_keeps_newer_report_period():
    """同一公告日披露两期（年报+快报）→ 保留报告期较新的一期。"""
    svc = _service(
        [
            _income(date(2025, 12, 31), date(2026, 4, 20), eps=1.0),
            _income(date(2026, 3, 31), date(2026, 4, 20), eps=0.2),
        ]
    )
    df = await svc._get_financial_data("000001.SZ", date(2026, 4, 20), date(2026, 4, 21))

    assert df.loc[pd.Timestamp("2026-04-20"), "eps"] == pytest.approx(0.2)
    assert df.loc[pd.Timestamp("2026-04-20"), "report_date"] == pd.Timestamp("2026-03-31")


@pytest.mark.asyncio
async def test_balance_sheet_merges_on_its_own_announcement_date():
    """平衡表按自身公告日归并；公告日缺失的平衡表行不引入字段。"""
    svc = _service(
        [_income(date(2026, 6, 30), date(2026, 8, 25), eps=0.5)],
        [
            _Row(end_date=date(2026, 6, 30), f_ann_date=date(2026, 8, 25), total_assets=5_000.0),
            _Row(end_date=date(2026, 6, 30), f_ann_date=None, total_assets=9_999.0),
        ],
    )
    df = await svc._get_financial_data("000001.SZ", date(2026, 8, 25), date(2026, 8, 26))

    assert df.loc[pd.Timestamp("2026-08-25"), "total_assets"] == pytest.approx(5_000.0)


def test_source_has_no_report_period_index_or_key():
    """源码级红线：不得再用报告期作为索引/归并键（评审要求可 grep 复核）。"""
    import io
    import inspect

    src = io.open(inspect.getsourcefile(FactorResearchService), encoding="utf-8").read()
    assert "date_key = stmt.end_date" not in src
    assert "set_index('report_date')" not in src
    assert "bk = bs.end_date" not in src

@pytest.mark.asyncio
async def test_balance_announced_earlier_does_not_wash_out_income_fields():
    """评审 B1：两表公告日不同（balance 8/20、income 8/25）时，8/25 之后必须**同时**有
    收表字段与平衡表字段；旧实现按公告日分行会让后公告表的行把先公告字段冲成 NaN。"""
    svc = _service(
        [_income(date(2026, 6, 30), date(2026, 8, 25), eps=0.5)],
        [_Row(end_date=date(2026, 6, 30), f_ann_date=date(2026, 8, 20),
              total_assets=5_000.0, total_hldr_eqy=2_000.0)],
    )
    df = await svc._get_financial_data("000001.SZ", date(2026, 8, 19), date(2026, 8, 26))

    # 该期完整可见日 = max(8/20, 8/25) = 8/25：8/20 两表字段都还不可见（宁可晚，不可提前）
    assert pd.isna(df.loc[pd.Timestamp("2026-08-20"), "total_assets"])
    assert pd.isna(df.loc[pd.Timestamp("2026-08-20"), "eps"])
    # 8/25（两表都已公告）→ 字段必须共存，派生的 roe/bps 也要能算出来
    row = df.loc[pd.Timestamp("2026-08-25")]
    assert row["eps"] == pytest.approx(0.5)
    assert row["total_assets"] == pytest.approx(5_000.0)
    assert row["report_date"] == pd.Timestamp("2026-06-30")


@pytest.mark.asyncio
@pytest.mark.parametrize("order", ["fy_first", "q1_first"])
async def test_same_announcement_keeps_newer_period_in_both_input_orders(order):
    """评审 B2：同一公告日披露 FY + Q1，输入顺序不同也必须都取 Q1（不依赖 DB 返回顺序）。"""
    fy = _income(date(2025, 12, 31), date(2026, 4, 20), eps=1.0)
    q1 = _income(date(2026, 3, 31), date(2026, 4, 20), eps=0.2)
    rows = [fy, q1] if order == "fy_first" else [q1, fy]

    svc = _service(rows)
    df = await svc._get_financial_data("000001.SZ", date(2026, 4, 20), date(2026, 4, 21))

    assert df.loc[pd.Timestamp("2026-04-20"), "eps"] == pytest.approx(0.2)
    assert df.loc[pd.Timestamp("2026-04-20"), "report_date"] == pd.Timestamp("2026-03-31")


@pytest.mark.asyncio
async def test_balance_rows_without_announcement_date_are_counted(caplog):
    """评审 M2：平衡表缺公告日同样要计数 + 告警（不能静默 continue）。"""
    svc = _service(
        [_income(date(2026, 3, 31), date(2026, 4, 25), eps=0.3)],
        [_Row(end_date=date(2026, 6, 30), f_ann_date=None, total_assets=1.0)],
    )
    with caplog.at_level("WARNING"):
        df = await svc._get_financial_data("000001.SZ", date(2026, 8, 25), date(2026, 8, 26))

    assert any("缺少公告日" in r.message for r in caplog.records)
    # 被剔除的那一期不得贡献任何字段
    assert df is not None and "total_assets" not in df.columns
