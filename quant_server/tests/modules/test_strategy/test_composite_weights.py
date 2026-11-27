"""T6-2（17 号 §8-1）组合权重口径公共化 —— 单一来源 + 同角色均分 + 重缩放契约。"""

import asyncio
import importlib.util
import inspect
import io
import re
from pathlib import Path

import pytest

from modules.strategy.engines import composite_weights as cw
from modules.strategy.engines.capital_allocator import CapitalAllocator
from modules.strategy.services.composite_service import CompositeService

QS = Path(__file__).resolve().parents[3]


# ── 1. legacy 口径：值与单一来源 ────────────────────────────────


def test_legacy_allocation_values_unchanged():
    assert cw.LEGACY_TWO_MEMBER_ALLOCATION == {
        "0": {"etf_bottom": 0.8, "stock_low_high": 0.2},
        "1": {"etf_bottom": 0.5, "stock_low_high": 0.5},
        "2": {"etf_bottom": 0.2, "stock_low_high": 0.8},
    }


def test_capital_allocator_constant_derives_from_single_definition():
    """类常量必须是 int 键、内容与 LEGACY 一致（不是第二份手写副本）。"""
    assert CapitalAllocator.REGIME_BASE_ALLOCATION == {
        int(k): dict(v) for k, v in cw.LEGACY_TWO_MEMBER_ALLOCATION.items()
    }


# ── 2. 角色口径：单成员 ───────────────────────────────────────


@pytest.mark.parametrize(
    "defense,attack",
    [
        (["d1"], ["a1"]),   # 两角色齐全 → 表内各自归一
        ([], ["a1"]),       # 只有进攻 → 名义权重（下游 CapitalAllocator 归一）
        (["d1"], []),       # 只有防守 → 同上
    ],
)
def test_single_member_allocation(defense, attack):
    alloc = cw.build_default_allocation(defense, attack)
    ids = set(defense) | set(attack)
    for regime in (0, 1, 2):
        assert set(alloc[regime]) == ids
        if len(ids) == 2:
            assert round(sum(alloc[regime].values()), 6) == 1.0


def test_only_attack_member_is_normalized_by_capital_allocator():
    """名义权重只给 0.1，但 CapitalAllocator 归一化 → 实得 95%。

    T6-5（8-8）行为变更：上限 0.95 现在**真的生效**。旧实现 clamp 后还会再归一，
    单腿 1.0 会被还原成 1.0；新实现保留 0.95 + 5% 现金缓冲（单腿不满仓）。
    """
    alloc = cw.build_default_allocation([], ["a1"])
    ca = CapitalAllocator(
        strategy_ids=["a1"],
        allocator_params={"REGIME_BASE_ALLOCATION": {str(k): v for k, v in alloc.items()},
                          "risk_parity_enabled": False},
        force_regime=2,
        csi500_closes={},
    )
    assert round(ca._compute_allocation()["a1"], 6) == pytest.approx(0.95)


def test_both_roles_empty_yields_empty_maps():
    alloc = cw.build_default_allocation([], [])
    assert alloc == {0: {}, 1: {}, 2: {}}


# ── 3. 同角色多成员：均分（T6-2 修掉的真实缺陷）─────────────────


def test_multiple_members_same_role_are_all_funded():
    """修复前 `defense_ids[0]` 只给第一个成员，其余永远拿 0。"""
    alloc = cw.build_default_allocation(["d1", "d2"], ["a1", "a2", "a3"])
    for regime in (0, 1, 2):
        members = alloc[regime]
        assert set(members) == {"d1", "d2", "a1", "a2", "a3"}
        if regime != 2:  # 牛市防守让位 → 防守成员本就为 0
            assert all(w > 0 for w in members.values())
        assert sum(members.values()) == pytest.approx(1.0, abs=1e-3)
    # 熊市：防守 0.9 → 每人 0.45；进攻 0.1 → 每人 0.0333
    assert alloc[0]["d1"] == pytest.approx(0.45)
    assert alloc[0]["d2"] == pytest.approx(0.45)
    assert alloc[0]["a1"] == pytest.approx(0.1 / 3, abs=1e-4)
    # 牛市：防守 0 → 两人都是 0（不该被"均分修好"成 >0）
    assert alloc[2]["d1"] == 0.0 and alloc[2]["d2"] == 0.0


def test_capital_allocator_funds_second_defense_member_end_to_end():
    """真实消费者：两防守成员在同一组合里，两者都拿到钱（此前后者为 0）。"""
    alloc = cw.build_default_allocation(["d1", "d2"], ["a1"])
    ca = CapitalAllocator(
        strategy_ids=["d1", "d2", "a1"],
        allocator_params={"REGIME_BASE_ALLOCATION": {str(k): v for k, v in alloc.items()},
                          "risk_parity_enabled": False},
        force_regime=0,
        csi500_closes={},
    )
    weights = ca._compute_allocation()
    assert weights["d1"] > 0 and weights["d2"] > 0
    assert round(sum(weights.values()), 6) == pytest.approx(1.0)


# ── 4. default_allocator_params ────────────────────────────────


def test_default_allocator_params_include_rp_defaults_and_copy():
    p1 = cw.default_allocator_params(["d1"], ["a1"])
    p2 = cw.default_allocator_params(["d1"], ["a1"])
    assert p1["risk_parity_enabled"] is False
    assert p1["rp_blend_strength"] == 0.3
    assert p1["rp_rebalance_freq"] == "monthly"
    assert "REGIME_BASE_ALLOCATION" in p1
    p1["rp_blend_strength"] = 0.99  # 不得污染下一次调用
    assert p2["rp_blend_strength"] == 0.3


# ── 5. scale_in_member ───────────────────────────────────────


def test_scale_in_member_appends_when_room():
    base = {"0": {"d1": 0.5}, "1": {"d1": 0.5}, "2": {"d1": 0.5}}
    out = cw.scale_in_member(base, "a1", (0.4, 0.4, 0.4))
    assert out["0"] == {"d1": 0.5, "a1": 0.4}  # 0.9 ≤ 1，不缩放
    assert out["2"] == {"d1": 0.5, "a1": 0.4}


def test_scale_in_member_scales_old_members_on_overflow():
    base = {"0": {"d1": 0.9, "d2": 0.1}, "1": {}, "2": {}}
    out = cw.scale_in_member(base, "a1", (0.5, 0.0, 0.0))
    total = sum(out["0"].values())
    assert round(total, 4) == 1.0
    assert out["0"]["a1"] == 0.5
    assert round(out["0"]["d1"], 4) == 0.45
    assert round(out["0"]["d2"], 4) == 0.05


def test_scale_in_member_creates_missing_regimes_and_normalizes_keys():
    out = cw.scale_in_member(None, "a1", (0.0, 0.5, 1.0))
    assert set(out) == {"0", "1", "2"}
    assert out["0"] == {"a1": 0.0}
    assert out["1"] == {"a1": 0.5}
    assert out["2"] == {"a1": 1.0}


def test_scale_in_member_does_not_mutate_input():
    base = {"0": {"d1": 0.5}}
    cw.scale_in_member(base, "a1", (0.6, 0.0, 0.0))
    assert base == {"0": {"d1": 0.5}}


@pytest.mark.parametrize("bad", [True, -0.1, 1.5, "abc", None])
def test_scale_in_member_rejects_invalid_weights(bad):
    with pytest.raises(ValueError):
        cw.scale_in_member({"0": {}}, "a1", (bad, 0.0, 0.0))


def test_scale_in_member_rejects_empty_allocator_id():
    with pytest.raises(ValueError):
        cw.scale_in_member({}, "", (0.1, 0.1, 0.1))


# ── 6. 角色判定与拆分 ───────────────────────────────────────


@pytest.mark.parametrize(
    "cls,name,expect",
    [
        ("LightGBMBottomStrategy", "ETF底部", True),
        ("CrossMarketMomentumStrategy", "跨市场", False),
        ("X", "熊市防守-01", True),
        ("X", "微盘", False),
        (None, None, False),
    ],
)
def test_looks_defensive(cls, name, expect):
    assert cw.looks_defensive(cls, name) is expect


def test_split_by_role_preserves_order():
    defense, attack = cw.split_by_role([("a", False), ("b", True), ("c", False)])
    assert defense == ["b"]
    assert attack == ["a", "c"]


# ── 7. 单一来源：全仓不得再有第二份权重字面量 ─────────────────


def _py_files():
    """生产代码（排除 tests/ 与 gitignore 的 _diag/），单一来源扫描只看这里。"""
    return [
        p for p in QS.rglob("*.py")
        if "composite_weights.py" not in p.name
        and "_diag" not in p.parts
        and "tests" not in p.parts
        and ".venv" not in p.parts
    ]


def test_no_other_file_redefines_role_weights():
    pattern = re.compile(r"\(0\s*,\s*\(0\.9,\s*0\.1\)\)|\(0,\s*\(0\.9,\s*0\.1\)\)")
    offenders = [
        str(p.relative_to(QS)) for p in _py_files()
        if pattern.search(io.open(p, encoding="utf-8", errors="ignore").read())
    ]
    assert offenders == []


def test_no_other_file_defines_legacy_two_member_table():
    pattern = re.compile(r'"etf_bottom"\s*:\s*0\.8')
    offenders = [
        str(p.relative_to(QS)) for p in _py_files()
        if pattern.search(io.open(p, encoding="utf-8", errors="ignore").read())
    ]
    assert offenders == []


def test_no_first_member_only_pattern_left():
    """`defense_ids[0] = ...` 是修复前的缺陷写法，不应再出现。"""
    offenders = [
        str(p.relative_to(QS)) for p in _py_files()
        if re.search(r"(defense|attack)_ids\[0\]\s*\]?\s*=", io.open(p, encoding="utf-8", errors="ignore").read())
    ]
    assert offenders == []


# ── 8. 两个 service 与 ops 脚本真的委托了（spy 行为断言，不读源码）──


def _spy(monkeypatch, module, name):
    """把 `module.name` 换成记录入参的包装，返回 calls 列表。"""
    original = getattr(module, name)
    calls = []

    def _wrapper(*args, **kwargs):
        calls.append((args, kwargs))
        return original(*args, **kwargs)

    monkeypatch.setattr(module, name, _wrapper)
    return calls


def test_composite_service_delegates_defaults(monkeypatch):
    """`create_group` 的默认权重必须由 `default_allocator_params` 产出（spy 真实入参）。"""
    from modules.strategy.services import composite_service as cs

    svc = object.__new__(cs.CompositeService)

    async def _is_defense(sid):
        return sid == "s-d1"

    svc._is_defense_strategy = _is_defense
    calls = _spy(monkeypatch, cs, "default_allocator_params")
    got = asyncio.new_event_loop().run_until_complete(
        svc._default_group_allocator_config(
            [
                {"strategy_id": "s-d1", "allocator_id": "d1"},
                {"strategy_id": "s-a1", "allocator_id": "a1"},
            ]
        )
    )
    assert len(calls) == 1, "必须且只能调用一次默认口径"
    defense_ids, attack_ids = calls[0][0]
    assert defense_ids == ["d1"] and attack_ids == ["a1"]
    assert got["REGIME_BASE_ALLOCATION"][0] == {"d1": 0.9, "a1": 0.1}


def test_composite_service_delegates_scaling(monkeypatch):
    from modules.strategy.services import composite_service as cs

    calls = _spy(monkeypatch, cs, "scale_in_member")
    base = {"0": {"old": 0.9}, "1": {"old": 0.9}, "2": {"old": 0.9}}
    got = cs.CompositeService._scale_in_member(base, "new", (0.5, 0.5, 0.5))
    assert len(calls) == 1
    assert calls[0][0][1] == "new"
    assert cw.total_weight(got, 0) == 1.0


class _FakeResult:
    def __init__(self, row=None):
        self._row = row

    def first(self):
        return self._row

    def all(self):
        return [] if self._row is None else [self._row]


class _FakeSession:
    """记录每次 execute 的 (语句文本, 参数)，供 add_strategy 行为断言。"""

    def __init__(self):
        self.calls = []

    async def execute(self, stmt, params=None):
        self.calls.append((str(stmt), params or {}))
        return _FakeResult(row=("s1",))

    async def commit(self):
        return None


def test_composite_add_strategy_uses_shared_scaler(monkeypatch):
    """`add_strategy` 必须走 `_scale_in_member`（M5 变异：绕过即本用例转红）。"""
    from modules.strategy.services import composite_service as cs

    svc = object.__new__(cs.CompositeService)
    svc.session = _FakeSession()

    async def _get_group(_gid):
        return {
            "status": "active",
            "strategy_ids": [],
            "allocator_config": {
                "REGIME_BASE_ALLOCATION": {
                    "0": {"old": 0.9}, "1": {"old": 0.9}, "2": {"old": 0.9}
                }
            },
            "account_id": None,
        }

    async def _total(_aid):
        return 100000.0

    svc.get_group = _get_group
    svc._get_account_total = _total

    calls = []
    real = cs.CompositeService._scale_in_member

    def _spy_scale(base, allocator_id, weights):
        # `_scale_in_member` 是 staticmethod，替身也必须是 3 参数
        calls.append((allocator_id, tuple(weights)))
        return real(base, allocator_id, weights)

    monkeypatch.setattr(cs.CompositeService, "_scale_in_member", staticmethod(_spy_scale))
    asyncio.new_event_loop().run_until_complete(
        svc.add_strategy("g1", "s1", "new", 0.5, 0.5, 0.5)
    )
    assert calls == [("new", (0.5, 0.5, 0.5))], "必须且只能调用一次共享缩放"
    cfg_calls = [c for c in svc.session.calls if "UPDATE composite_groups" in c[0]]
    assert len(cfg_calls) == 1
    stored = cfg_calls[0][1]["cfg"]
    assert '"old": 0.5' in stored.replace(" ", "").replace('"old":0.5', '"old": 0.5') or '"old":0.5' in stored
    assert '"new": 0.5' in stored or '"new":0.5' in stored


def test_backtest_service_delegates_defaults(monkeypatch):
    from modules.backtest.services import backtest_service as bs

    svc = object.__new__(bs.BacktestService)

    async def _is_defense(sid):
        return sid in ("s-d1", "s-d2")

    svc._is_defense_strategy = _is_defense
    calls = _spy(monkeypatch, bs, "build_default_allocation")
    got = asyncio.new_event_loop().run_until_complete(
        svc._default_composite_allocator_params(
            [
                {"strategy_id": "s-d1", "allocator_id": "d1"},
                {"strategy_id": "s-d2", "allocator_id": "d2"},
                {"strategy_id": "s-a1", "allocator_id": "a1"},
            ]
        )
    )
    assert len(calls) == 1
    defense_ids, attack_ids = calls[0][0]
    assert defense_ids == ["d1", "d2"] and attack_ids == ["a1"]
    # 均分：两个防守成员都拿到 0.45，而不是只有第一个 0.9
    assert got["REGIME_BASE_ALLOCATION"][0] == {"d1": 0.45, "d2": 0.45, "a1": 0.1}


def test_ops_add_member_delegates_to_shared_scaler(monkeypatch):
    """ops 脚本的加成员路径必须走 `scale_in_member`（M5b 变异用它兜底）。"""
    spec = importlib.util.spec_from_file_location(
        "t62_ops_add_member", QS / "scripts" / "ops" / "add_strategy_to_composite.py"
    )
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    calls = _spy(monkeypatch, mod, "scale_in_member")
    got = mod.build_member_update(
        {"REGIME_BASE_ALLOCATION": {"0": {"old": 0.9}, "1": {"old": 0.9}, "2": {"old": 0.9}},
         "risk_parity_enabled": False},
        "new",
        (0.5, 0.5, 0.5),
    )
    assert len(calls) == 1, "ops 脚本不得内联手写缩放"
    assert got["risk_parity_enabled"] is False, "其它配置项必须原样保留"
    assert cw.total_weight(got["REGIME_BASE_ALLOCATION"], 2) == 1.0
    assert got["REGIME_BASE_ALLOCATION"]["0"]["old"] == 0.5  # 0.9 -> 1-0.5


def test_ops_add_member_creates_missing_regime_without_keyerror():
    """修复前 `base[regime][args.allocator] = new_w` 在缺 regime 时抛 KeyError。"""
    spec = importlib.util.spec_from_file_location(
        "t62_ops_add_member2", QS / "scripts" / "ops" / "add_strategy_to_composite.py"
    )
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    got = mod.build_member_update({}, "new", (0.2, 0.3, 0.5))
    assert set(got["REGIME_BASE_ALLOCATION"]) == {"0", "1", "2"}
    assert got["REGIME_BASE_ALLOCATION"]["2"] == {"new": 0.5}


# ── 9. total_weight 工具 ─────────────────────────────────────


def test_total_weight_accepts_int_and_str_keys():
    alloc = cw.build_default_allocation(["d1"], ["a1"])
    assert cw.total_weight(alloc, 0) == 1.0
    assert cw.total_weight({str(k): v for k, v in alloc.items()}, 1) == 1.0
