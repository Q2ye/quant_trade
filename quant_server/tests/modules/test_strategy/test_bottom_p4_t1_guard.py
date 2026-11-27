# -*- coding: utf-8 -*-
"""T8-3（`7-4` 残余通道）：P4 确认缓冲区历史重建路径必须带 `signal_date`。

背景：`_p4_buffer` 有三个写入点，只有「历史重建兜底」（`_restore_confirm_buffer`）
此前不带 `signal_date`；而确认入口的严格 T+1 守卫读 `signal_date`
（`if _sig_date and _sig_date >= _today_s`），字段缺失即整段跳过 →
重建日恰好等于当日 bar 日期时，会拿「当日收盘」比「信号日 low」同日确认，
价格相等时则误判恒等拒绝（`7-4` 实盘症状）。

本文件锁定四件事：
- AC-1 重建条目带 `signal_date`（= 因子缓存最新日）与 `signal_id=None`
- AC-2 重建日 == 当日 bar → 严格 T+1 拦截（无信号、不写 rejected、条目留 buffer）
- AC-3 重建日 < 当日 bar → 确认照常放行（1 条入场信号）
- AC-4 三个写入点都带 `signal_date`（源码级断言）
"""
import ast
import datetime as _dt
import importlib.util
import os
import sys
from types import SimpleNamespace

_STRATEGY_PATH = os.path.join(
    os.path.dirname(__file__),
    "..", "..", "..",
    "modules", "strategy", "strategies", "etf", "bottom_strategy.py",
)


def _load_strategy_class():
    spec = importlib.util.spec_from_file_location(
        "etf_bottom_strategy_t83", os.path.abspath(_STRATEGY_PATH)
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.LightGBMBottomStrategy


def _source_text():
    with open(os.path.abspath(_STRATEGY_PATH), "r", encoding="utf-8") as f:
        return f.read()


class _FakeCursor:
    def __init__(self, bar_map):
        self._bar_map = bar_map
        self._last = []

    def execute(self, sql, params=None):
        if "etf_daily" in sql:
            self._last = [(ts, low) for ts, low in self._bar_map.items()]
        else:
            self._last = []

    def fetchall(self):
        return list(self._last)

    def close(self):
        pass


class _FakeConn:
    def __init__(self, bar_map):
        self._cur = _FakeCursor(bar_map)

    def cursor(self):
        return self._cur

    def close(self):
        pass


class _FakePsycopg2:
    def __init__(self, bar_map):
        self._bar_map = bar_map

    def connect(self, **kwargs):
        return _FakeConn(self._bar_map)


def _make_strategy(cache_dates, low=10.0, ts_code="510050.SH"):
    cls = _load_strategy_class()
    params = {
        "confirm_enabled": True,
        "etf_pool": [ts_code],
        "threshold": 0.30,
        "regime_threshold_adj": {},
        "vol_filter_enabled": False,
        "vol_confirm_enabled": True,
        "min_warmup_bars": 1,
        "regime_max_positions": {0: 5, 1: 5, 2: 5},
    }
    strat = cls(name="T83-底部", parameters=params)
    strat.context = SimpleNamespace(
        available_capital=1_000_000.0,
        run_mode=SimpleNamespace(value="live"),
    )
    strat.model = object()  # 只要求非 None
    strat._factor_cache = {
        ts_code: {d: {"f": 1.0} for d in cache_dates},
    }
    strat._predict = lambda code, trade_date: 0.90
    strat._get_regime = lambda code, trade_date: 1
    strat._calc_weight = lambda regime: 0.30
    strat._get_factor_value = lambda code, trade_date, factor: 2.0
    strat._make_entry = (
        lambda code, bar, proba, weight, regime, parent_id=None: SimpleNamespace(
            id="sig-1", ts_code=code
        )
    )
    fired = []
    strat._fire_db = lambda coro: fired.append(coro)
    strat.fired_db = fired
    strat.use_market_gate = False
    return strat


def _install_fake_pg(monkeypatch, bar_map):
    monkeypatch.setitem(sys.modules, "psycopg2", _FakePsycopg2(bar_map))


def _bar(ts_code="510050.SH", close=11.0, trade_date=None):
    return SimpleNamespace(
        ts_code=ts_code,
        close=close,
        trade_date=trade_date or _dt.date(2026, 9, 2),
        trade_time=None,
    )


class TestRebuildEntryCarriesSignalDate:
    """AC-1：重建条目字段完整。"""

    def test_rebuild_entry_carries_signal_date_and_null_id(self, monkeypatch):
        strat = _make_strategy(cache_dates=["2026-08-31", "2026-09-01"])
        _install_fake_pg(monkeypatch, {"510050.SH": 9.5})

        strat._restore_confirm_buffer()

        entry = strat._p4_buffer["510050.SH"]
        assert entry["signal_date"] == "2026-09-01"  # 缓存最新日
        assert entry["signal_id"] is None  # 重建不产生 DB 候选行
        assert entry["proba"] == 0.90
        assert entry["signal_low"] == 9.5
        assert entry["weight"] == 0.30

    def test_rebuild_uses_latest_cache_date_not_first(self, monkeypatch):
        strat = _make_strategy(
            cache_dates=["2026-07-01", "2026-08-31", "2026-09-01"]
        )
        _install_fake_pg(monkeypatch, {"510050.SH": 9.5})

        strat._restore_confirm_buffer()

        assert strat._p4_buffer["510050.SH"]["signal_date"] == "2026-09-01"


class TestStrictT1GuardOnRebuildPath:
    """AC-2 / AC-3：守卫对重建路径同样生效。"""

    def test_same_day_bar_is_blocked_by_strict_t1(self, monkeypatch):
        # 缓存最新日 == 当日 bar 日期 → 守卫必须拦截（此前会同日确认）
        strat = _make_strategy(cache_dates=["2026-09-02"])
        _install_fake_pg(monkeypatch, {"510050.SH": 9.5})

        signals = strat.on_bar(_bar(close=11.0, trade_date=_dt.date(2026, 9, 2)))

        assert signals == []
        assert "510050.SH" in strat._p4_buffer  # 条目放回，等次日
        assert strat._p4_buffer["510050.SH"]["signal_date"] == "2026-09-02"
        assert strat.fired_db == []  # 不写 rejected / pending_manual
        assert strat._diag["p4_confirmed"] == 0

    def test_earlier_signal_date_confirms_on_next_bar(self, monkeypatch):
        # 缓存最新日 = 昨日 → 次日确认照常放行（行为不变）
        strat = _make_strategy(cache_dates=["2026-09-01"])
        _install_fake_pg(monkeypatch, {"510050.SH": 9.5})

        signals = strat.on_bar(_bar(close=11.0, trade_date=_dt.date(2026, 9, 2)))

        assert len(signals) == 1
        assert signals[0].id == "sig-1"
        assert strat._diag["p4_confirmed"] == 1
        assert strat._p4_buffer == {}  # 已 pop

    def test_equal_price_still_rejected_when_signal_date_earlier(self, monkeypatch):
        # 跨日恒等拒绝语义不变：收盘 == 信号价 → rejected（只是不再同日发生）
        strat = _make_strategy(cache_dates=["2026-09-01"])
        _install_fake_pg(monkeypatch, {"510050.SH": 11.0})

        signals = strat.on_bar(_bar(close=11.0, trade_date=_dt.date(2026, 9, 2)))

        assert signals == []
        assert strat._p4_buffer == {}


def _buffer_writers_from(src):
    """从源码文本解析出 [(函数名, 该函数内 _p4_buffer 字典字面量的字符串键集合, Dict 节点)]。

    用 AST 而不是正则：注释、字符串里的 "signal_date" 都不算键（评审 F1）。
    """
    tree = ast.parse(src)
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for sub in ast.walk(node):
            if not isinstance(sub, ast.Assign):
                continue
            for target in sub.targets:
                if not isinstance(target, ast.Subscript):
                    continue
                base = target.value
                if not (
                    isinstance(base, ast.Attribute)
                    and base.attr == "_p4_buffer"
                    and isinstance(base.value, ast.Name)
                    and base.value.id == "self"
                ):
                    continue
                if not isinstance(sub.value, ast.Dict):
                    continue
                keys = [
                    k.value
                    for k in sub.value.keys
                    if isinstance(k, ast.Constant) and isinstance(k.value, str)
                ]
                found.append((node.name, set(keys), sub.value))
    return found


def _buffer_writers():
    return _buffer_writers_from(_source_text())


class TestAllBufferWritersCarrySignalDate:
    """AC-4：三个写入点都必须带 `signal_date`（AST 级，不可被注释满足）。"""

    REQUIRED = {"proba", "signal_low", "weight", "signal_date"}

    def test_three_writers_found(self):
        writers = _buffer_writers()
        assert len(writers) == 3, "预期 3 个写入点，实际 %d" % len(writers)
        names = sorted(name for name, _keys, _node in writers)
        assert names == [
            "_restore_candidates_from_db",
            "_restore_confirm_buffer",
            "on_bar",
        ]

    def test_every_writer_has_required_keys(self):
        for name, keys, _node in _buffer_writers():
            missing = self.REQUIRED - keys
            assert not missing, "%s 缺键 %s（实际 %s）" % (
                name, sorted(missing), sorted(keys),
            )

    def test_rebuild_writer_declares_signal_id_none(self):
        rebuild = [w for w in _buffer_writers() if w[0] == "_restore_confirm_buffer"]
        assert len(rebuild) == 1
        _name, keys, node = rebuild[0]
        assert "signal_id" in keys
        idx = [k.value for k in node.keys].index("signal_id")
        value = node.values[idx]
        assert isinstance(value, ast.Constant) and value.value is None

    def test_every_writer_signal_date_is_derived_not_literal(self):
        # 三个写入点的 signal_date 都必须由数据推导 —— 写成字面量（含空串）即静默
        # 关闭守卫（评审 F3：M10/M12 把 DB 恢复/新候选的 signal_date 置空串可全绿通过）
        for name, _keys, node in _buffer_writers():
            idx = [k.value for k in node.keys].index("signal_date")
            value = node.values[idx]
            assert not isinstance(value, ast.Constant), (
                "%s 的 signal_date 是字面量 %r" % (name, getattr(value, "value", None))
            )

    def test_comment_only_signal_date_is_not_counted(self):
        # 评审 F1 回归：只在注释里出现 signal_date → 解析器必须仍判缺失
        # （用合成源码而非真实文件，避免与实现字面量耦合 —— 评审 F2）
        src = (
            "class S:\n"
            "    def _restore_confirm_buffer(self):\n"
            "        self._p4_buffer['X'] = {\n"
            "            'proba': 1.0,\n"
            "            # 'signal_date': yesterday.isoformat(),\n"
            "            'signal_id': None,\n"
            "        }\n"
        )
        writers = _buffer_writers_from(src)
        assert len(writers) == 1
        assert writers[0][0] == "_restore_confirm_buffer"
        assert "signal_date" not in writers[0][1]
        assert "signal_id" in writers[0][1]
