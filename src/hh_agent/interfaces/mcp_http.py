"""Streamable HTTP транспорт для hh-agent MCP (чистый Python 3.12+ stdlib).

Реализует безопасные дефолты по спецификации MCP Streamable HTTP:
- привязка к loopback по умолчанию; не-loopback хост без Bearer-токена отвергается (fail-closed);
- проверка заголовка ``Origin`` для защиты от DNS-rebinding;
- проверка ``Authorization: Bearer <token>`` через ``hmac.compare_digest``;
- лимит размера тела 16 МиБ, сессионный ``Mcp-Session-Id``, ``GET /health`` и ``GET /.well-known/agent.json``.
"""

from __future__ import annotations

import hmac
import ipaddress
import json
import secrets
import sys
from collections.abc import Sequence
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Final
from urllib.parse import urlsplit

from .mcp_server import DEFAULT_MCP_PROTOCOL_VERSION, SERVER_NAME, SERVER_VERSION, MCPToolRegistry
from .protocol_2027 import build_a2a_agent_card

_MAX_BODY_BYTES: Final = 16 * 1024 * 1024
_LOOPBACK_NAMES: Final[frozenset[str]] = frozenset({"localhost", "127.0.0.1", "::1"})


def is_loopback_host(host: str) -> bool:
    cleaned = host.strip().lower().strip("[]")
    if cleaned in _LOOPBACK_NAMES:
        return True
    try:
        return ipaddress.ip_address(cleaned).is_loopback
    except ValueError:
        return False


def safe_equal_str(left: str, right: str) -> bool:
    """Сравнение в постоянном времени для произвольных Unicode-строк (без TypeError на не-ASCII)."""
    return hmac.compare_digest(
        left.encode("utf-8", "surrogatepass"),
        right.encode("utf-8", "surrogatepass"),
    )


def is_host_allowed(host_header: str | None, allowed_hosts: Sequence[str] = ()) -> bool:
    """Проверяет заголовок `Host` против DNS-rebinding (loopback + явный allowlist)."""
    if not host_header:
        return False
    raw = host_header.strip()
    if not raw or any(ch.isspace() or ch in {"/", "\\", "@"} for ch in raw):
        return False
    parsed = urlsplit(f"http://{raw}")
    if not parsed.hostname:
        return False
    hostname = parsed.hostname.lower().strip("[]")
    if is_loopback_host(hostname):
        return True
    extra = {h.strip().lower().strip("[]") for h in allowed_hosts if h.strip()}
    return hostname in extra


def is_origin_allowed(origin: str, allowed_origins: Sequence[str]) -> bool:
    raw = origin.strip()
    if raw in allowed_origins:
        return True
    parts = urlsplit(raw)
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        return False
    return is_loopback_host(parts.hostname)


def _make_handler(
    registry: MCPToolRegistry,
    *,
    auth_token: str | None,
    allowed_origins: tuple[str, ...],
    allowed_hosts: tuple[str, ...],
    sessions: set[str],
) -> type[BaseHTTPRequestHandler]:
    class _MCPHTTPHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        timeout = 15.0

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            sys.stderr.write(f"[hh-agent-mcp] {self.address_string()} {format % args}\n")

        def _send_json(self, status: int, payload: Any, extra_headers: dict[str, str] | None = None) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            if extra_headers:
                for key, val in extra_headers.items():
                    self.send_header(key, val)
            self.end_headers()
            self.wfile.write(body)

        def _send_empty(self, status: int, extra_headers: dict[str, str] | None = None) -> None:
            self.send_response(status)
            self.send_header("Content-Length", "0")
            self.send_header("X-Content-Type-Options", "nosniff")
            if extra_headers:
                for key, val in extra_headers.items():
                    self.send_header(key, val)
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
            session_id = self.headers.get("Mcp-Session-Id")
            if session_id is not None:
                if session_id not in sessions:
                    self._send_json(404, {"error": "Unknown or expired Mcp-Session-Id"})
                    return
                sessions.discard(session_id)
            self._send_empty(204)

        def do_POST(self) -> None:  # noqa: N802
            if not self._check_host():
                return
            path = urlsplit(self.path).path
            if path != "/mcp":
                self._send_json(404, {"error": "Not found"})
                return
            if not self._check_origin() or not self._check_auth():
                return

            raw_len = self.headers.get("Content-Length")
            if raw_len is None:
                self._send_json(400, {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Missing Content-Length"}})
                return
            try:
                content_length = int(raw_len)
            except ValueError:
                self._send_json(400, {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Content-Length"}})
                return
            if content_length < 0:
                self._send_json(400, {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Content-Length"}})
                return
            if content_length > _MAX_BODY_BYTES:
                self._send_json(413, {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Payload too large"}})
                return

            body = self.rfile.read(content_length)
            try:
                parsed = json.loads(body.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                self._send_json(400, {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": str(exc)}})
                return

            extra_headers: dict[str, str] = {"MCP-Protocol-Version": DEFAULT_MCP_PROTOCOL_VERSION}

            if isinstance(parsed, list):
                self._send_json(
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
                return

            if not isinstance(parsed, dict):
                self._send_json(400, {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "JSON-RPC body must be an object"}})
                return

            if parsed.get("method") != "initialize":
                session_id = self.headers.get("Mcp-Session-Id")
                if session_id is not None and session_id not in sessions:
                    self._send_json(
                        404,
                        {
                            "jsonrpc": "2.0",
                            "id": parsed.get("id"),
                            "error": {"code": -32001, "message": "Unknown or expired Mcp-Session-Id"},
                        },
                        extra_headers,
                    )
                    return

            resp = registry.handle_message(parsed)
            if resp is None:
                self._send_empty(202, extra_headers)
                return
            if parsed.get("method") == "initialize" and "result" in resp:
                sid = secrets.token_hex(16)
                sessions.add(sid)
                extra_headers["Mcp-Session-Id"] = sid
                extra_headers["MCP-Protocol-Version"] = str(resp["result"].get("protocolVersion", DEFAULT_MCP_PROTOCOL_VERSION))
            self._send_json(200, resp, extra_headers)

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
    sessions: set[str] = set()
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
