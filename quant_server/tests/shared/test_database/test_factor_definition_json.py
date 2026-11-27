"""T5-2：`_dict_to_json` 归一化测试（17 号 §2-5，历史实现是 `pass`）。

评审 R2 纠正后的口径：`parameters` / `data_requirements` 是 **JSON/JSONB 列**，
返回值必须是「Python 对象」而不是 JSON 文本，否则会被二次编码成字符串。
"""

from __future__ import annotations

import inspect
import json
from datetime import date, datetime
from decimal import Decimal
from enum import Enum

import pytest

from shared.database.repositories.analysis.factor.factor_definition_repo import (
    FactorDefinitionRepository,
)


class _Color(Enum):
    RED = "red"


def _to_json(value):
    return FactorDefinitionRepository._dict_to_json(
        object.__new__(FactorDefinitionRepository), value
    )


class TestDictToJson:
    def test_none_stays_none(self):
        assert _to_json(None) is None

    def test_plain_dict_returns_object_not_text(self):
        payload = {"window": 14, "mode": "close", "nested": {"a": [1, 2]}}
        out = _to_json(payload)
        # 关键（R2）：返回 dict 本身，不能是 JSON 文本
        assert isinstance(out, dict), type(out)
        assert out == payload

    def test_decimal_becomes_float(self):
        out = _to_json({"precision": Decimal("0.0001")})
        assert out["precision"] == pytest.approx(0.0001)
        assert isinstance(out["precision"], float)

    def test_dates_and_datetimes_are_iso_strings(self):
        out = _to_json({"d": date(2024, 3, 1), "dt": datetime(2024, 3, 1, 9, 30)})
        assert out["d"] == "2024-03-01"
        assert out["dt"] == "2024-03-01T09:30:00"

    def test_enum_and_sets(self):
        out = _to_json({"color": _Color.RED, "tags": {"b", "a"}})
        assert out["color"] == "red"
        assert out["tags"] == ["a", "b"]  # 排序，跨进程确定

    def test_json_text_input_is_parsed_back_to_object(self):
        # R2：str 输入按 JSON 解析成对象（而不是原样返回文本，避免双编码传递）
        assert _to_json('{"already": "json"}') == {"already": "json"}

    def test_non_json_text_is_returned_as_is(self):
        assert _to_json("not json") == "not json"

    def test_output_is_deterministic(self):
        payload = {"b": 2, "a": 1}
        assert _to_json(payload) == _to_json(dict(payload))

    def test_unknown_type_is_stringified(self):
        out = _to_json({"obj": object()})
        assert isinstance(out["obj"], str)


class TestWritePathUsesIt:
    """写入路径：两个写方法必须经过 `_dict_to_json`（避免再次退化为 `pass`）。"""

    def test_create_factor_serializes_parameters(self):
        src = inspect.getsource(FactorDefinitionRepository.create_factor)
        assert "_dict_to_json(parameters)" in src
        assert "_dict_to_json(data_requirements)" in src

    def test_update_factor_serializes_parameters(self):
        src = inspect.getsource(FactorDefinitionRepository.update_factor)
        assert "kwargs['parameters'] = self._dict_to_json(kwargs['parameters'])" in src
        assert "kwargs['data_requirements'] = self._dict_to_json(kwargs['data_requirements'])" in src
