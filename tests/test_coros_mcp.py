"""高驰 COROS 官方 MCP 客户端（离线桩，不联网）：OAuth 授权码+PKCE、MCP JSON-RPC。"""
from __future__ import annotations

import json
import json as _json
import urllib.request
from urllib.parse import parse_qs, urlencode, urlparse

import pytest

from runtrainer.garmin import coros_mcp
from runtrainer.garmin.coros_mcp import (
    AUTHORIZE_URL, MCP_URL, REGISTER_URL, TOKEN_URL, CorosApiError, CorosAuthError,
    CorosMcpClient, _parse_sse_json, authorize_interactive, pkce_pair,
)


class Resp:
    def __init__(self, status=200, json_data=None, text="", content=None, headers=None):
        self.status_code = status
        self._json = json_data
        self.text = text if text else (json.dumps(json_data) if json_data is not None else "")
        self.content = content if content is not None else self.text.encode("utf-8")
        self.headers = headers or {}
        self.ok = 200 <= status < 300

    def json(self):
        if self._json is None:
            raise ValueError("no json")
        return self._json


def test_pkce_pair_shape_and_consistency():
    import base64
    import hashlib
    v1, c1 = pkce_pair()
    v2, c2 = pkce_pair()
    assert v1 != v2 and 43 <= len(v1) <= 128
    assert c1 == base64.urlsafe_b64encode(hashlib.sha256(v1.encode()).digest()).rstrip(b"=").decode()
    assert "=" not in c1


def test_register_client_posts_public_client_json():
    seen = {}

    class S:
        def post(self, url, json=None, timeout=None, **kw):
            seen.update(url=url, body=json)
            return Resp(201, {"client_id": "cid-1", "redirect_uris": json["redirect_uris"]})

    out = coros_mcp.register_client(S(), "http://127.0.0.1:18999/callback")
    assert out == {"client_id": "cid-1", "redirect_uri": "http://127.0.0.1:18999/callback"}
    assert seen["url"] == REGISTER_URL
    assert seen["body"]["token_endpoint_auth_method"] == "none"
    assert seen["body"]["redirect_uris"] == ["http://127.0.0.1:18999/callback"]
    assert "authorization_code" in seen["body"]["grant_types"]


def test_register_client_error_raises():
    class S:
        def post(self, *a, **kw):
            return Resp(400, {"error": "invalid_client_metadata"})

    with pytest.raises(CorosAuthError):
        coros_mcp.register_client(S(), "http://127.0.0.1:1/callback")


def test_authorize_interactive_full_loopback_flow(monkeypatch):
    seen = {}

    class S:
        def post(self, url, data=None, json=None, timeout=None, **kw):
            if url == REGISTER_URL:
                return Resp(201, {"client_id": "cid-9"})
            if url == TOKEN_URL:
                seen["token_form"] = data
                return Resp(200, {"access_token": "at-1", "refresh_token": "rt-1",
                                  "expires_in": 2592000, "scope": "openid mcp.tools"})
            raise AssertionError(url)

    orig_pkce = coros_mcp.pkce_pair
    orig_build = coros_mcp.build_authorize_url
    holder = {}

    def pkce_capture():
        v, c = orig_pkce()
        holder["verifier"] = v
        holder["challenge"] = c
        return v, c

    def fake_browser(url):
        seen["browser_url"] = url
        q = parse_qs(urlparse(url).query)
        assert url.startswith(AUTHORIZE_URL)
        assert q["response_type"] == ["code"]
        assert q["client_id"] == ["cid-9"]
        assert q["code_challenge_method"] == ["S256"]
        assert q["code_challenge"] == [holder["challenge"]]
        # 模拟浏览器带着 code + state 回调本地回环服务
        cb = q["redirect_uri"][0] + "?" + urlencode(
            {"code": "the-code", "state": q["state"][0]})
        with urllib.request.urlopen(cb, timeout=5) as r:
            assert r.status == 200

    monkeypatch.setattr(coros_mcp, "pkce_pair", pkce_capture)
    tokens = authorize_interactive(session=S(), open_browser=fake_browser, timeout_s=10)
    assert tokens["access_token"] == "at-1"
    assert tokens["refresh_token"] == "rt-1"
    assert tokens["client_id"] == "cid-9"
    assert tokens["expires_at"] > 0
    form = seen["token_form"]
    assert form["grant_type"] == "authorization_code"
    assert form["code"] == "the-code"
    assert form["code_verifier"] == holder["verifier"]  # PKCE verifier 与 challenge 配对
    assert form["client_id"] == "cid-9"


def test_authorize_interactive_rejects_state_mismatch(monkeypatch):
    class S:
        def post(self, url, data=None, json=None, timeout=None, **kw):
            return Resp(201, {"client_id": "cid-9"})

    def fake_browser(url):
        q = parse_qs(urlparse(url).query)
        cb = q["redirect_uri"][0] + "?" + urlencode({"code": "x", "state": "WRONG"})
        urllib.request.urlopen(cb, timeout=5).read()

    with pytest.raises(CorosAuthError) as ei:
        authorize_interactive(session=S(), open_browser=fake_browser, timeout_s=5)
    assert "state" in str(ei.value)


class _McpSession:
    """按 JSON-RPC method 回包的 MCP 传输桩：initialize 走 JSON，tools/call 走 SSE。"""

    def __init__(self):
        self.calls: list[dict] = []

    def post(self, url, json=None, headers=None, timeout=None, **kw):
        body = json if json is not None else kw.get("json")
        self.calls.append({"url": url, "payload": body, "headers": headers or {}})
        method = body.get("method")
        if method == "initialize":
            return Resp(200, json_data={"jsonrpc": "2.0", "id": body["id"],
                                        "result": {"protocolVersion": "2025-06-18",
                                                   "serverInfo": {"name": "coros"}}},
                        headers={"Mcp-Session-Id": "sess-42"})
        if method == "notifications/initialized":
            return Resp(202, text="", content=b"")
        if method == "tools/call":
            name = body["params"]["name"]
            if name == "bad_tool":
                return Resp(200, json_data={"jsonrpc": "2.0", "id": body["id"],
                                            "result": {"isError": True,
                                                       "content": [{"type": "text", "text": "参数错误"}]}})
            if name == "rpc_error":
                return Resp(200, json_data={"jsonrpc": "2.0", "id": body["id"],
                                            "error": {"code": -32602, "message": "Invalid params"}})
            inner = _json.dumps({"records": [{"labelId": "1", "distance": 5000}]})
            sse = ("event: message\n"
                   f"data: {_json.dumps({'jsonrpc': '2.0', 'id': body['id'], 'result': {'content': [{'type': 'text', 'text': inner}]}})}\n\n")
            return Resp(200, text=sse, headers={"Content-Type": "text/event-stream"})
        raise AssertionError(method)


def test_mcp_client_initialize_and_call_tool_over_sse():
    sess = _McpSession()
    c = CorosMcpClient("tok-1", session=sess)
    out = c.call_tool("querySportRecords", {"startDate": "2026-12-01", "endDate": "2026-12-07"})
    assert out == {"records": [{"labelId": "1", "distance": 5000}]}
    methods = [x["payload"]["method"] for x in sess.calls]
    assert methods == ["initialize", "notifications/initialized", "tools/call"]
    # 令牌 Bearer + 会话 id + 正确的 Accept
    call_headers = sess.calls[-1]["headers"]
    assert call_headers["Authorization"] == "Bearer tok-1"
    assert call_headers["Mcp-Session-Id"] == "sess-42"
    assert "text/event-stream" in call_headers["Accept"]
    assert sess.calls[0]["url"] == MCP_URL
    assert sess.calls[-1]["payload"]["params"]["arguments"]["startDate"] == "2026-12-01"


def test_mcp_client_errors():
    sess = _McpSession()
    c = CorosMcpClient("tok", session=sess)
    with pytest.raises(CorosApiError) as ei:
        c.call_tool("bad_tool")
    assert "参数错误" in str(ei.value)
    with pytest.raises(CorosApiError) as ei2:
        c.call_tool("rpc_error")
    assert "Invalid params" in str(ei2.value)


def test_mcp_client_401_raises_auth_error():
    class S:
        def post(self, *a, **kw):
            return Resp(401, text="")

    c = CorosMcpClient("expired", session=S())
    with pytest.raises(CorosAuthError):
        c.call_tool("queryUserInfo")


def test_parse_sse_json_picks_matching_id():
    text = ("data: {\"jsonrpc\":\"2.0\",\"id\":1,\"result\":{\"a\":1}}\n\n"
            "data: {\"jsonrpc\":\"2.0\",\"method\":\"notifications/progress\"}\n\n"
            "data: {\"jsonrpc\":\"2.0\",\"id\":2,\"result\":{\"a\":2}}\n\n")
    assert _parse_sse_json(text, 2)["result"]["a"] == 2
    assert _parse_sse_json(text, 99)["id"] == 2  # 没匹配时取最后一个
