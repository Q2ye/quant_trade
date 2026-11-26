"""PIT/降级语义：因子元数据在 DB 异常时必须可见失败（T4-2 / 17 号 §2-6）。

红线：无 DB 时不再回退硬编码清单；异常 raise 而非静默。
"""

import logging
import pytest

from modules.data.services.research_service import FactorResearchService


class _BoomSession:
    """任何 execute 都抛异常的 session 替身。"""

    def __init__(self, exc):
        self._exc = exc

    async def execute(self, *args, **kwargs):  # noqa: D401 - 替身
        raise self._exc


class _EmptySession:
    def __init__(self):
        self.statements = []

    async def execute(self, stmt, *args, **kwargs):
        self.statements.append(str(stmt))
        return _Result([])


class _Result:
    def __init__(self, rows):
        self._rows = rows

    def scalars(self):
        return self

    def all(self):
        return list(self._rows)


def _service(session):
    svc = FactorResearchService.__new__(FactorResearchService)
    svc.session = session
    return svc


@pytest.mark.asyncio
async def test_db_error_raises_and_does_not_return_hardcoded_list():
    svc = _service(_BoomSession(RuntimeError("db down")))
    with pytest.raises(RuntimeError, match="db down"):
        await svc.get_factor_metadata()


@pytest.mark.asyncio
async def test_db_error_logs_original_exception_type(caplog):
    svc = _service(_BoomSession(ConnectionError("conn refused")))
    with caplog.at_level(logging.ERROR):
        with pytest.raises(ConnectionError):
            await svc.get_factor_metadata()
    assert any("ConnectionError" in r.getMessage() for r in caplog.records)
    assert any("不回退注册表清单" in r.getMessage() for r in caplog.records)


@pytest.mark.asyncio
async def test_empty_table_returns_empty_list_not_exception():
    svc = _service(_EmptySession())
    out = await svc.get_factor_metadata()
    assert out == []


@pytest.mark.asyncio
async def test_attribute_error_still_raises(monkeypatch):
    svc = _service(_EmptySession())

    async def _boom(*args, **kwargs):
        raise AttributeError("missing col")

    monkeypatch.setattr(svc, "factor_def_repo", type("R", (), {"get_by_category": _boom})(), raising=False)
    with pytest.raises(AttributeError):
        await svc.get_factor_metadata(category="technical")


@pytest.mark.asyncio
async def test_no_fallback_even_when_standard_list_available(monkeypatch):
    """即使兜底函数可用，异常分支也不得调用它。"""
    svc = _service(_BoomSession(RuntimeError("db down")))
    called = {"n": 0}

    def _spy(*args, **kwargs):
        called["n"] += 1
        return [{"factor_code": "FAKE"}]

    monkeypatch.setattr(svc, "_get_standard_factor_metadata", _spy, raising=False)
    with pytest.raises(RuntimeError):
        await svc.get_factor_metadata()
    assert called["n"] == 0
