# -*- coding: utf-8 -*-
"""T5-4 / 5-3：企业微信通道必须解析 errcode（HTTP 200 + errcode!=0 是常见失败形态）。"""

from __future__ import annotations

import asyncio
from typing import Any, Optional

import pytest

from modules.monitor.alerters.wechat_alerter import WechatAlerter, _parse_wechat_result


class _FakeResp:
    def __init__(self, status: int, body: str) -> None:
        self.status = status
        self._body = body

    async def text(self) -> str:
        return self._body


class _FakePost:
    def __init__(self, resp: _FakeResp) -> None:
        self._resp = resp

    async def __aenter__(self) -> _FakeResp:
        return self._resp

    async def __aexit__(self, *exc: Any) -> None:
        return None


class _FakeSession:
    def __init__(self, resp: _FakeResp) -> None:
        self._resp = resp

    def post(self, *a: Any, **kw: Any) -> _FakePost:
        return _FakePost(self._resp)

    async def __aenter__(self) -> "_FakeSession":
        return self

    async def __aexit__(self, *exc: Any) -> None:
        return None


def _run(coro: Any) -> Any:
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def _patch_aiohttp(monkeypatch: pytest.MonkeyPatch, resp: _FakeResp) -> None:
    import sys
    import types

    fake = types.ModuleType("aiohttp")
    fake.ClientSession = lambda *a, **kw: _FakeSession(resp)
    fake.ClientTimeout = lambda *a, **kw: None
    monkeypatch.setitem(sys.modules, "aiohttp", fake)


def test_parse_wechat_result_ok() -> None:
    assert _parse_wechat_result('{"errcode": 0, "errmsg": "ok"}') == (0, "ok")


def test_parse_wechat_result_bad_json() -> None:
    assert _parse_wechat_result("<html>502</html>") == (None, "")


def test_send_success_when_errcode_zero(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_aiohttp(monkeypatch, _FakeResp(200, '{"errcode": 0, "errmsg": "ok"}'))
    alerter = WechatAlerter({"webhook_url": "https://example.invalid/hook"})
    assert _run(alerter.send("t", "m")) is True


def test_send_fails_when_http_200_but_errcode_nonzero(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_aiohttp(monkeypatch, _FakeResp(200, '{"errcode": 93000, "errmsg": "invalid webhook url"}'))
    alerter = WechatAlerter({"webhook_url": "https://example.invalid/hook"})
    with pytest.raises(RuntimeError) as ei:
        _run(alerter.send("t", "m"))
    msg = str(ei.value)
    assert "93000" in msg and "invalid webhook url" in msg


def test_send_fails_on_http_error(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_aiohttp(monkeypatch, _FakeResp(500, "boom"))
    alerter = WechatAlerter({"webhook_url": "https://example.invalid/hook"})
    with pytest.raises(RuntimeError) as ei:
        _run(alerter.send("t", "m"))
    assert "500" in str(ei.value)


def test_send_fails_on_unparsable_body(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_aiohttp(monkeypatch, _FakeResp(200, "not-json"))
    alerter = WechatAlerter({"webhook_url": "https://example.invalid/hook"})
    with pytest.raises(RuntimeError) as ei:
        _run(alerter.send("t", "m"))
    assert "无法解析" in str(ei.value)
