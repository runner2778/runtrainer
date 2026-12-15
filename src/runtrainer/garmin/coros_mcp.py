"""高驰 COROS 官方 MCP 客户端：OAuth 2.0（授权码 + PKCE，本地回环回调）+ Streamable HTTP MCP。

COROS 2026-05 上线官方 COROS MCP（面向个人开发者自助接入、免审批；官方文档
github.com/coroslab/COROS-MCP）。中国大陆节点为 mcpcn.coros.com（mcp.coros.com 的
OAuth 元数据也指向它）：

- 动态客户端注册：POST https://mcpcn.coros.com/connect/register
  （公开客户端 token_endpoint_auth_method="none"，注册后拿到 client_id）
- 浏览器授权：GET  https://mcpcn.coros.com/oauth2/authorize?...&code_challenge=...
  用户在高驰账号页登录并同意 → 重定向回本地 http://127.0.0.1:<port>/callback?code=...&state=...
- 换取令牌：POST https://mcpcn.coros.com/oauth2/token（授权码 + PKCE code_verifier）
  access_token 30 天、refresh_token 180 天且每次刷新轮换
- MCP 调用：POST https://mcpcn.coros.com/mcp（JSON-RPC 2.0 over Streamable HTTP，
  Accept: application/json, text/event-stream），initialize → notifications/initialized → tools/call

本模块只负责协议；字段解析与数据落库在 coros_adapter.py。
"""
from __future__ import annotations

import base64
import hashlib
import html
import json
import logging
import secrets
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlencode, urlparse

import requests

log = logging.getLogger(__name__)

COROS_AS_BASE = "https://mcpcn.coros.com"
REGISTER_URL = f"{COROS_AS_BASE}/connect/register"
AUTHORIZE_URL = f"{COROS_AS_BASE}/oauth2/authorize"
TOKEN_URL = f"{COROS_AS_BASE}/oauth2/token"
MCP_URL = f"{COROS_AS_BASE}/mcp"
SCOPE = "openid mcp.tools offline_access"
CLIENT_NAME = "SuperTrainer RunTrainer"
REDIRECT_PORTS = (18999, 18998, 18997, 18996)
REQUEST_TIMEOUT_S = 30
OAUTH_TIMEOUT_S = 180
MCP_PROTOCOL_VERSION = "2025-06-18"
TOKEN_REFRESH_WINDOW_S = 300  # 距过期不足 5 分钟提前刷新


class CorosAuthError(Exception):
    """授权/令牌错误：需要用户重新连接高驰账号。"""


class CorosApiError(Exception):
    """协议/接口错误：网络、MCP 错误响应、工具执行失败等。"""


# ---- OAuth 2.0 ----
def pkce_pair() -> tuple[str, str]:
    """生成 PKCE code_verifier / code_challenge（S256）。"""
    verifier = secrets.token_urlsafe(64)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def _json_or_text(resp) -> dict:
    try:
        data = resp.json()
        return data if isinstance(data, dict) else {}
    except ValueError:
        return {}


def register_client(session: requests.Session, redirect_uri: str,
                    client_name: str = CLIENT_NAME) -> dict:
    """动态注册公开客户端，返回 {client_id, redirect_uri, ...}。"""
    body = {
        "client_name": client_name,
        "redirect_uris": [redirect_uri],
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        "token_endpoint_auth_method": "none",
        "scope": SCOPE,
    }
    try:
        resp = session.post(REGISTER_URL, json=body, timeout=REQUEST_TIMEOUT_S)
    except requests.RequestException as e:
        raise CorosAuthError(f"无法连接高驰授权服务（网络问题）：{e}") from e
    if not resp.ok:
        raise CorosAuthError(f"高驰客户端注册失败（HTTP {resp.status_code}）：{resp.text[:200]}")
    data = _json_or_text(resp)
    if not data.get("client_id"):
        raise CorosAuthError("高驰客户端注册响应缺少 client_id")
    return {"client_id": data["client_id"], "redirect_uri": redirect_uri}


def build_authorize_url(client_id: str, redirect_uri: str, state: str,
                        code_challenge: str) -> str:
    return AUTHORIZE_URL + "?" + urlencode({
        "response_type": "code", "client_id": client_id, "redirect_uri": redirect_uri,
        "scope": SCOPE, "state": state, "code_challenge": code_challenge,
        "code_challenge_method": "S256",
    })


def _token_request(session: requests.Session, data: dict) -> dict:
    try:
        resp = session.post(TOKEN_URL, data=data, timeout=REQUEST_TIMEOUT_S)
    except requests.RequestException as e:
        raise CorosAuthError(f"无法连接高驰令牌服务（网络问题）：{e}") from e
    payload = _json_or_text(resp)
    if not resp.ok or not payload.get("access_token"):
        err = payload.get("error") or f"HTTP {resp.status_code}"
        desc = payload.get("error_description") or ""
        raise CorosAuthError(f"高驰令牌请求失败：{err} {desc}".strip())
    expires_in = int(payload.get("expires_in") or 3600)  # 响应缺 expires_in 时按 1 小时保守处理
    return {
        "access_token": payload["access_token"],
        "refresh_token": payload.get("refresh_token"),
        "expires_at": time.time() + expires_in,
        "scope": payload.get("scope"),
    }


def exchange_code(session: requests.Session, client_id: str, code: str,
                  redirect_uri: str, code_verifier: str) -> dict:
    return _token_request(session, {
        "grant_type": "authorization_code", "code": code, "client_id": client_id,
        "redirect_uri": redirect_uri, "code_verifier": code_verifier,
    })


def refresh_access_token(session: requests.Session, client_id: str,
                         refresh_token: str) -> dict:
    return _token_request(session, {
        "grant_type": "refresh_token", "refresh_token": refresh_token,
        "client_id": client_id,
    })


def _pick_free_port(ports: tuple[int, ...]):
    """在候选端口里绑一个本地回环 HTTP 服务；都占用则让系统分配一个。"""
    for port in ports:
        try:
            return _CallbackServer(("127.0.0.1", port))
        except OSError:
            continue
    return _CallbackServer(("127.0.0.1", 0))


class _CallbackServer(HTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, addr):
        self.callback_result: dict | None = None
        self.callback_event = threading.Event()
        super().__init__(addr, _CallbackHandler)


class _CallbackHandler(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802 (http.server 约定命名)
        parsed = urlparse(self.path)
        if parsed.path != "/callback":
            self.send_response(404)
            self.end_headers()
            return
        params = {k: v[0] for k, v in parse_qs(parsed.query).items() if v}
        self.server.callback_result = params
        self.server.callback_event.set()
        ok = "code" in params and "error" not in params
        text = ("高驰账号授权成功，请回到 SuperTrainer 窗口。" if ok
                else f"高驰授权未完成：{html.escape(params.get('error', '未知错误'))}")
        body = f"<!doctype html><meta charset='utf-8'><title>SuperTrainer</title><p>{text}</p>".encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *args):  # 静默 http.server 日志
        log.debug("coros oauth callback: " + fmt, *args)


def authorize_interactive(session: requests.Session | None = None,
                          open_browser=None, timeout_s: float = OAUTH_TIMEOUT_S) -> dict:
    """走完整浏览器授权流程，返回可保存的凭据 JSON。

    成功返回 {client_id, redirect_uri, access_token, refresh_token, expires_at, scope}。
    超时/用户拒绝/网络失败抛 CorosAuthError。
    """
    session = session or requests.Session()
    opener = open_browser or webbrowser.open
    server = _pick_free_port(REDIRECT_PORTS)
    port = server.server_address[1]
    redirect_uri = f"http://127.0.0.1:{port}/callback"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        client = register_client(session, redirect_uri)
        client_id = client["client_id"]
        state = secrets.token_urlsafe(24)
        verifier, challenge = pkce_pair()
        url = build_authorize_url(client_id, redirect_uri, state, challenge)
        try:
            opener(url)
        except Exception as e:  # 打不开浏览器也把链接交给上层？这里直接报错说明
            raise CorosAuthError(f"无法打开浏览器进行高驰授权：{e}") from e
        if not server.callback_event.wait(timeout_s):
            raise CorosAuthError("等待高驰授权超时（3 分钟内未完成浏览器授权），请重试")
        params = server.callback_result or {}
    finally:
        server.shutdown()
        server.server_close()
    if params.get("error"):
        raise CorosAuthError(f"高驰授权被拒绝或失败：{params.get('error')} "
                             f"{params.get('error_description', '')}".strip())
    if params.get("state") != state:
        raise CorosAuthError("高驰授权回调 state 不匹配，已拒绝（可能的 CSRF）")
    code = params.get("code")
    if not code:
        raise CorosAuthError("高驰授权回调缺少 code")
    token = exchange_code(session, client_id, code, redirect_uri, verifier)
    return {"client_id": client_id, "redirect_uri": redirect_uri, **token}


# ---- MCP（JSON-RPC 2.0 over Streamable HTTP）----
class CorosMcpClient:
    """已持有 access_token 的 MCP 客户端：initialize 后 call_tool(name, args)。"""

    def __init__(self, access_token: str, session: requests.Session | None = None,
                 mcp_url: str = MCP_URL, timeout: float = REQUEST_TIMEOUT_S):
        self._session = session or requests.Session()
        self._mcp_url = mcp_url
        self._timeout = timeout
        self._access_token = access_token
        self._session_id: str | None = None
        self._initialized = False
        self._next_id = 1
        self._lock = threading.Lock()

    def set_access_token(self, token: str) -> None:
        self._access_token = token

    def _headers(self) -> dict:
        h = {
            "Authorization": f"Bearer {self._access_token}",
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "User-Agent": "RunTrainer/0.1",
        }
        if self._session_id:
            h["Mcp-Session-Id"] = self._session_id
        return h

    def _post(self, payload: dict):
        try:
            resp = self._session.post(self._mcp_url, json=payload, headers=self._headers(),
                                      timeout=self._timeout)
        except requests.RequestException as e:
            raise CorosApiError(f"高驰 MCP 网络请求失败：{e}") from e
        if resp.status_code == 401:
            raise CorosAuthError("高驰 MCP 令牌无效或已过期（HTTP 401）")
        if resp.status_code == 404 and self._session_id:
            raise _SessionExpired()
        if not resp.ok:
            raise CorosApiError(f"高驰 MCP 请求失败（HTTP {resp.status_code}）：{resp.text[:200]}")
        sid = resp.headers.get("Mcp-Session-Id")
        if sid:
            self._session_id = sid
        if resp.status_code == 202 or not resp.content:
            return None
        ctype = (resp.headers.get("Content-Type") or "").lower()
        if "text/event-stream" in ctype:
            return _parse_sse_json(resp.text, payload.get("id"))
        try:
            return resp.json()
        except ValueError as e:
            raise CorosApiError("高驰 MCP 返回了无法解析的响应") from e

    def initialize(self) -> dict:
        with self._lock:
            self._initialized = False
            self._session_id = None
            msg = self._rpc_once("initialize", {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "SuperTrainer", "version": "0.1.0"},
            })
            result = (msg or {}).get("result") or {}
            self._initialized = True
            try:  # 协议要求：initialize 之后发 initialized 通知（服务端回 202）
                self._post({"jsonrpc": "2.0", "method": "notifications/initialized"})
            except (CorosApiError, _SessionExpired):
                log.debug("notifications/initialized 发送失败（忽略）")
            return result

    def _rpc_once(self, method: str, params: dict | None = None):
        msg_id = self._next_id
        self._next_id += 1
        payload = {"jsonrpc": "2.0", "id": msg_id, "method": method}
        if params is not None:
            payload["params"] = params
        resp = self._post(payload)
        if isinstance(resp, dict) and "error" in resp and resp.get("error"):
            err = resp["error"] if isinstance(resp["error"], dict) else {"message": str(resp["error"])}
            raise CorosApiError(f"高驰 MCP 错误 {err.get('code', '')}: {err.get('message', '')}".strip())
        return resp

    def _rpc(self, method: str, params: dict | None = None):
        if not self._initialized:
            self.initialize()
        try:
            return self._rpc_once(method, params)
        except _SessionExpired:
            log.info("高驰 MCP 会话已失效，重新 initialize 后重试")
            self.initialize()
            return self._rpc_once(method, params)

    def call_tool(self, name: str, arguments: dict | None = None):
        """调用一个 MCP 工具，返回解析后的 JSON（解析不了时返回 {'_text': 原文}）。"""
        msg = self._rpc("tools/call", {"name": name, "arguments": arguments or {}})
        result = (msg or {}).get("result") or {}
        texts = []
        for item in result.get("content") or []:
            if isinstance(item, dict) and item.get("type") == "text" and item.get("text"):
                texts.append(item["text"])
        text = "\n".join(texts).strip()
        if result.get("isError"):
            raise CorosApiError(f"高驰工具 {name} 执行失败：{text[:300] or '未知错误'}")
        if not text:
            return {}
        try:
            return json.loads(text)
        except ValueError:
            return {"_text": text}


class _SessionExpired(Exception):
    pass


def _parse_sse_json(text: str, want_id):
    """解析 SSE 响应体，挑出 id 匹配的 JSON-RPC 消息（多事件取最后一个匹配/最后一个）。"""
    events: list[dict] = []
    data_lines: list[str] = []

    def flush():
        if not data_lines:
            return
        raw = "\n".join(data_lines).strip()
        data_lines.clear()
        if not raw:
            return
        try:
            obj = json.loads(raw)
        except ValueError:
            return
        if isinstance(obj, dict):
            events.append(obj)

    for line in (text or "").splitlines():
        if line.strip() == "":
            flush()
        elif line.startswith("data:"):
            data_lines.append(line[5:].lstrip())
    flush()
    for ev in events:
        if want_id is not None and ev.get("id") == want_id:
            return ev
    return events[-1] if events else None
