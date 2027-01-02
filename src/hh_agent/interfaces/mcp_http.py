"""Streamable HTTP транспорт для hh-agent MCP (чистый Python 3.12+ stdlib).

Реализует безопасные дефолты по спецификации MCP Streamable HTTP:
- привязка к loopback по умолчанию; не-loopback хост без Bearer-токена отвергается (fail-closed);
- проверка заголовка ``Origin`` для защиты от DNS-rebinding;
- проверка ``Authorization: Bearer <token>`` через ``hmac.compare_digest``;
- лимит размера тела 16 МиБ, сессионный ``Mcp-Session-Id``, ``GET /health`` и ``GET /.well-known/agent.json``.
"""

from __future__ import annotations

import io
import json
import secrets
import sys
import threading
import time
from collections.abc import Sequence
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Final
from urllib.parse import urlsplit

from hh_agent.safety.mandate_outbox import safe_equal_str as safe_equal_str
from hh_agent.safety.url_guard import is_loopback_host as is_loopback_host

from .mcp_framing import MAX_MESSAGE_BYTES
from .mcp_server import (
    DEFAULT_MCP_PROTOCOL_VERSION,
    SERVER_NAME,
    SERVER_VERSION,
    SUPPORTED_MCP_PROTOCOL_VERSIONS,
    MCPToolRegistry,
)
from .protocol_2027 import build_a2a_agent_card

_MAX_BODY_BYTES: Final = MAX_MESSAGE_BYTES
_DEFAULT_SESSION_TTL_SEC: Final = 3600.0
_DEFAULT_MAX_SESSIONS: Final = 256


class SessionStore:
    """Потокобезопасное хранилище MCP-сессий с TTL и ограничением размера (LRU-вытеснение)."""

    def __init__(self, *, ttl_sec: float = _DEFAULT_SESSION_TTL_SEC, max_size: int = _DEFAULT_MAX_SESSIONS) -> None:
        self._ttl_sec = max(1.0, float(ttl_sec))
        self._max_size = max(1, int(max_size))
        self._lock = threading.Lock()
        self._sessions: dict[str, float] = {}

    def _prune_locked(self, now: float) -> None:
        expired = [sid for sid, ts in self._sessions.items() if now - ts > self._ttl_sec]
        for sid in expired:
            del self._sessions[sid]

    def add(self, session_id: str) -> None:
        now = time.monotonic()
        with self._lock:
            self._prune_locked(now)
            self._sessions[session_id] = now
            while len(self._sessions) > self._max_size:
                oldest = min(self._sessions, key=self._sessions.__getitem__)
                del self._sessions[oldest]

    def discard(self, session_id: str) -> None:
        with self._lock:
            self._sessions.pop(session_id, None)

    def __contains__(self, session_id: object) -> bool:
        if not isinstance(session_id, str):
            return False
        now = time.monotonic()
        with self._lock:
            ts = self._sessions.get(session_id)
            if ts is None:
                return False
            if now - ts > self._ttl_sec:
                del self._sessions[session_id]
                return False
            self._sessions[session_id] = now
            return True

    def __len__(self) -> int:
        now = time.monotonic()
        with self._lock:
            self._prune_locked(now)
            return len(self._sessions)


class AgentHTTPHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 15.0

    def send_response(self, code: int, message: str | None = None) -> None:
        super().send_response(code, message)
        # A rejected POST may still have an unread body. Never reuse that connection (RFC 9112 §9.3).
        if self.command == "POST" and code >= 400:
            self.send_header("Connection", "close")


def handle_mcp_http_delete(
    session_id: str | None,
    sessions: SessionStore | set[str],
) -> tuple[int, dict[str, Any] | None]:
    """Общий обработчик `DELETE /mcp` (Streamable HTTP 2025-11-25)."""
    if not session_id or session_id not in sessions:
        return 404, {"error": "Missing, unknown, or expired Mcp-Session-Id"}
    sessions.discard(session_id)
    return 204, None


def handle_mcp_http_post(
    registry: MCPToolRegistry,
    *,
    raw_content_length: str | None,
    rfile: io.BufferedIOBase,
    session_id: str | None,
    sessions: SessionStore | set[str],
    max_body_bytes: int = _MAX_BODY_BYTES,
    protocol_version: str | None = None,
) -> tuple[int, dict[str, Any] | None, dict[str, str]]:
    """Общий обработчик `POST /mcp` для standalone MCP HTTP и совмещённого Web Control Center."""
    if protocol_version is not None:
        pv = protocol_version.strip()
        if pv and pv not in SUPPORTED_MCP_PROTOCOL_VERSIONS:
            return (
                400,
                {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32600, "message": f"Unsupported MCP-Protocol-Version: {pv}"},
                },
                {"MCP-Protocol-Version": DEFAULT_MCP_PROTOCOL_VERSION},
            )
    if raw_content_length is None:
        return 400, {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Missing Content-Length"}}, {}
    try:
        content_length = int(raw_content_length)
    except ValueError:
        return 400, {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Content-Length"}}, {}
    if content_length < 0:
        return 400, {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Content-Length"}}, {}
    if content_length > max_body_bytes:
        return 413, {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Payload too large"}}, {}

    body = rfile.read(content_length)
    try:
        parsed = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        return 400, {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": str(exc)}}, {}

    extra_headers: dict[str, str] = {"MCP-Protocol-Version": DEFAULT_MCP_PROTOCOL_VERSION}
    if isinstance(parsed, list):
        return (
            400,
            {
                "jsonrpc": "2.0",
                "id": None,
                "error": {
                    "code": -32600,
                    "message": "JSON-RPC batches are not supported in MCP 2025-11-25",
                },
            },
            extra_headers,
        )
    if not isinstance(parsed, dict):
        return 400, {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "JSON-RPC body must be an object"}}, {}

    if parsed.get("method") != "initialize" and (not session_id or session_id not in sessions):
        return (
            404,
            {
                "jsonrpc": "2.0",
                "id": parsed.get("id"),
                "error": {"code": -32001, "message": "Missing, unknown, or expired Mcp-Session-Id"},
            },
            extra_headers,
        )

    resp = registry.handle_message(parsed)
    if resp is None:
        return 202, None, extra_headers
    if parsed.get("method") == "initialize" and "result" in resp:
        sid = secrets.token_hex(16)
        sessions.add(sid)
        extra_headers["Mcp-Session-Id"] = sid
        proto = str(resp["result"].get("protocolVersion", DEFAULT_MCP_PROTOCOL_VERSION))
        extra_headers["MCP-Protocol-Version"] = (
            proto if proto in SUPPORTED_MCP_PROTOCOL_VERSIONS else DEFAULT_MCP_PROTOCOL_VERSION
        )
    return 200, resp, extra_headers


def sanitize_http_header(name: str, value: str) -> tuple[str, str]:
    """Проверяет имя и значение HTTP-заголовка на CR/LF/NUL (защита от HTTP Response Splitting)."""
    if not name.strip() or any(ch in name for ch in ("\r", "\n", "\x00", ":")):
        raise ValueError("Invalid HTTP header name")
    if any(ch in value for ch in ("\r", "\n", "\x00")):
        raise ValueError("Invalid HTTP header value")
    return name.replace("\r", "").replace("\n", ""), value.replace("\r", "").replace("\n", "")


def is_host_allowed(host_header: str | None, allowed_hosts: Sequence[str] = ()) -> bool:
    """Проверяет заголовок `Host` против DNS-rebinding (loopback + явный allowlist)."""
    if not host_header:
        return False
    raw = host_header.strip()
    if not raw or any(ch.isspace() or ch in {"/", "\\", "@", "\x00"} for ch in raw):
        return False
    try:
        parsed = urlsplit(f"http://{raw}")
        hostname_raw = parsed.hostname
    except ValueError:
        return False
    if not hostname_raw:
        return False
    hostname = hostname_raw.lower().strip("[]")
    if is_loopback_host(hostname):
        return True
    extra = {h.strip().lower().strip("[]") for h in allowed_hosts if h.strip()}
    return hostname in extra


def is_origin_allowed(origin: str, allowed_origins: Sequence[str]) -> bool:
    raw = origin.strip()
    if raw in allowed_origins:
        return True
    try:
        parts = urlsplit(raw)
        hostname = parts.hostname
    except ValueError:
        return False
    if parts.scheme not in {"http", "https"} or not hostname:
        return False
    return is_loopback_host(hostname)


def _make_handler(
    registry: MCPToolRegistry,
    *,
    auth_token: str | None,
    allowed_origins: tuple[str, ...],
    allowed_hosts: tuple[str, ...],
    sessions: SessionStore | set[str],
) -> type[BaseHTTPRequestHandler]:
    class _MCPHTTPHandler(AgentHTTPHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            sys.stderr.write(f"[hh-agent-mcp] {self.address_string()} {format % args}\n")

        def _send_json(self, status: int, payload: Any, extra_headers: dict[str, str] | None = None) -> None:
            body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            if extra_headers:
                for key, val in extra_headers.items():
                    safe_key, safe_val = sanitize_http_header(key, val)
                    self.send_header(
                        safe_key.replace("\r", "").replace("\n", ""),
                        safe_val.replace("\r", "").replace("\n", ""),
                    )
            self.end_headers()
            self.wfile.write(body)

        def _send_empty(self, status: int, extra_headers: dict[str, str] | None = None) -> None:
            self.send_response(status)
            self.send_header("Content-Length", "0")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            if extra_headers:
                for key, val in extra_headers.items():
                    safe_key, safe_val = sanitize_http_header(key, val)
                    self.send_header(
                        safe_key.replace("\r", "").replace("\n", ""),
                        safe_val.replace("\r", "").replace("\n", ""),
                    )
            self.end_headers()

        def _check_host(self) -> bool:
            if is_host_allowed(self.headers.get("Host"), allowed_hosts):
                return True
            self._send_json(421, {"error": "Misdirected Request"})
            return False

        def _check_origin(self) -> bool:
            origin = self.headers.get("Origin")
            if origin is None:
                return True
            if is_origin_allowed(origin, allowed_origins):
                return True
            self._send_json(403, {"error": f"Origin not allowed: {origin}"})
            return False

        def _check_auth(self) -> bool:
            if not auth_token:
                return True
            header = self.headers.get("Authorization") or ""
            expected = f"Bearer {auth_token}"
            if safe_equal_str(header, expected):
                return True
            self._send_json(401, {"error": "Unauthorized"}, {"WWW-Authenticate": "Bearer"})
            return False

        def do_GET(self) -> None:  # noqa: N802
            if not self._check_host():
                return
            path = urlsplit(self.path).path
            if path == "/health":
                self._send_json(
                    200,
                    {
                        "status": "ok",
                        "server": SERVER_NAME,
                        "version": SERVER_VERSION,
                        "transport": "streamable-http",
                        "read_only": True,
                        "tools_count": len(registry.list_tools()),
                    },
                )
                return
            if path == "/mcp":
                self._send_json(405, {"error": "Method Not Allowed"}, {"Allow": "POST, DELETE"})
                return
            if path == "/.well-known/agent.json":
                if not self._check_origin():
                    return
                if registry.profile is None:
                    self._send_json(404, {"error": "CandidateProfile not configured"})
                    return
                self._send_json(200, build_a2a_agent_card(registry.profile, registry.policy))
                return
            self._send_json(404, {"error": "Not found"})

        def do_DELETE(self) -> None:  # noqa: N802
            if not self._check_host():
                return
            path = urlsplit(self.path).path
            if path != "/mcp":
                self._send_json(404, {"error": "Not found"})
                return
            if not self._check_origin() or not self._check_auth():
                return
            status, payload = handle_mcp_http_delete(self.headers.get("Mcp-Session-Id"), sessions)
            if payload is None:
                self._send_empty(status)
            else:
                self._send_json(status, payload)

        def do_POST(self) -> None:  # noqa: N802
            if not self._check_host():
                return
            path = urlsplit(self.path).path
            if path != "/mcp":
                self._send_json(404, {"error": "Not found"})
                return
            if not self._check_origin() or not self._check_auth():
                return

            status, payload, extra_headers = handle_mcp_http_post(
                registry,
                raw_content_length=self.headers.get("Content-Length"),
                rfile=self.rfile,
                session_id=self.headers.get("Mcp-Session-Id"),
                sessions=sessions,
                max_body_bytes=_MAX_BODY_BYTES,
                protocol_version=self.headers.get("MCP-Protocol-Version"),
            )
            if payload is None:
                self._send_empty(status, extra_headers)
            else:
                self._send_json(status, payload, extra_headers)

    return _MCPHTTPHandler


def create_mcp_http_server(
    registry: MCPToolRegistry,
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
    auth_token: str | None = None,
    allowed_origins: Sequence[str] = (),
    allowed_hosts: Sequence[str] = (),
) -> ThreadingHTTPServer:
    """Создаёт `ThreadingHTTPServer` для MCP Streamable HTTP с fail-closed проверками."""
    if not is_loopback_host(host) and not auth_token:
        raise ValueError("Non-loopback MCP HTTP binding requires Bearer auth token (--auth-token-env)")
    effective_hosts = list(allowed_hosts)
    clean_host = host.strip().lower().strip("[]")
    if clean_host not in {"0.0.0.0", "::", ""} and not is_loopback_host(clean_host):
        effective_hosts.append(clean_host)
    sessions = SessionStore()
    handler = _make_handler(
        registry,
        auth_token=auth_token,
        allowed_origins=tuple(allowed_origins),
        allowed_hosts=tuple(effective_hosts),
        sessions=sessions,
    )
    server = ThreadingHTTPServer((host, port), handler)
    server.daemon_threads = True
    return server


def serve_mcp_http(
    registry: MCPToolRegistry,
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
    auth_token: str | None = None,
    allowed_origins: Sequence[str] = (),
    allowed_hosts: Sequence[str] = (),
) -> None:
    server = create_mcp_http_server(
        registry,
        host=host,
        port=port,
        auth_token=auth_token,
        allowed_origins=allowed_origins,
        allowed_hosts=allowed_hosts,
    )
    raw_host = server.server_address[0]
    bound_host = raw_host.decode("ascii", errors="replace") if isinstance(raw_host, (bytes, bytearray)) else str(raw_host)
    bound_port = server.server_address[1]
    sys.stderr.write(f"[hh-agent-mcp] Streamable HTTP listening on http://{bound_host}:{bound_port}/mcp\n")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.shutdown()
        server.server_close()
