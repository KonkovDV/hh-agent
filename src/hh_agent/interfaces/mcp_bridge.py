"""Stdio <-> Streamable HTTP (MCP 2025-11-25) bridge for live hh-agent Career OS.

Чистый Python 3.12+ stdlib. Не хранит секреты в клиентском JSON-конфиге и никогда
не печатает Bearer-токен в stdout/stderr:
- читает `HH_AGENT_MCP_TOKEN` из переменных окружения или `.env` в рантайме;
- поддерживает оба формата framing (`NDJSON` и `Content-Length`);
- автоматически переинициализирует сессию при `HTTP 404` (после рестарта Docker);
- перечитывает `.env` при `HTTP 401` (при ротации токена);
- корректно завершает сессию через `DELETE /mcp` при закрытии `stdin`.
"""

from __future__ import annotations

import contextlib
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, BinaryIO, Final

DEFAULT_MCP_URL: Final = "http://127.0.0.1:8787/mcp"
DEFAULT_PROTOCOL_VERSION: Final = "2025-11-25"
REQUEST_TIMEOUT_SEC: Final = 30.0
CLEANUP_TIMEOUT_SEC: Final = 2.0


def _log(msg: str) -> None:
    sys.stderr.write(f"[hh-agent-bridge] {msg}\n")
    sys.stderr.flush()


def read_mcp_token(env_file: Path | None = None, *, token_env: str = "HH_AGENT_MCP_TOKEN") -> str:
    """Читает Bearer-токен из указанного `.env` файла (если задан и содержит ключ) или из окружения."""
    if env_file is not None and env_file.is_file():
        for raw_line in env_file.read_text(encoding="utf-8-sig", errors="ignore").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("export "):
                line = line[len("export ") :].strip()
            if "=" not in line:
                continue
            key, val = line.split("=", 1)
            if key.strip() == token_env:
                token = val.strip().strip('"').strip("'")
                if token:
                    return token
    return os.environ.get(token_env, "").strip()


def _read_framed_message(stream: BinaryIO) -> tuple[Any, str] | None:
    while True:
        line = stream.readline()
        if not line:
            return None
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.lower().startswith(b"content-length:"):
            try:
                content_length = int(stripped.split(b":", 1)[1].strip())
            except ValueError:
                _log("Invalid Content-Length header")
                return None
            if content_length < 0:
                _log("Negative Content-Length header")
                return None
            while True:
                hdr = stream.readline()
                if not hdr or hdr in (b"\r\n", b"\n"):
                    break
            body = stream.read(content_length)
            if not body:
                return None
            return json.loads(body.decode("utf-8")), "lsp"
        return json.loads(stripped.decode("utf-8")), "ndjson"


def _write_framed_message(stream: BinaryIO, payload: dict[str, Any], framing: str) -> None:
    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    if framing == "lsp":
        stream.write(f"Content-Length: {len(raw)}\r\n\r\n".encode("ascii") + raw)
    else:
        stream.write(raw + b"\n")
    stream.flush()


class StreamableHTTPBridge:
    """Мост stdio ↔ Streamable HTTP (`2025-11-25`) с авто-восстановлением сессии."""

    def __init__(
        self,
        mcp_url: str = DEFAULT_MCP_URL,
        env_file: Path | None = None,
        *,
        token_env: str = "HH_AGENT_MCP_TOKEN",
    ) -> None:
        self.mcp_url = mcp_url.strip() or DEFAULT_MCP_URL
        self.env_file = env_file
        self.token_env = token_env
        self.token = read_mcp_token(env_file, token_env=token_env)
        self.session_id: str | None = None
        self.saved_init: dict[str, Any] | None = None
        self.protocol_version = DEFAULT_PROTOCOL_VERSION

    def _reload_token(self) -> None:
        fresh = read_mcp_token(self.env_file, token_env=self.token_env)
        if fresh:
            self.token = fresh

    def _http_call(
        self,
        method: str,
        body: dict[str, Any] | None = None,
        *,
        include_session: bool = True,
        timeout: float = REQUEST_TIMEOUT_SEC,
    ) -> tuple[int, dict[str, str], bytes]:
        headers: dict[str, str] = {
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": self.protocol_version,
        }
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        if include_session and self.session_id:
            headers["Mcp-Session-Id"] = self.session_id
        data: bytes | None = None
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(self.mcp_url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.status, {k.lower(): v for k, v in resp.headers.items()}, resp.read()
        except urllib.error.HTTPError as exc:
            err_headers = {k.lower(): v for k, v in exc.headers.items()} if exc.headers else {}
            return exc.code, err_headers, exc.read()

    def _reinitialize(self) -> bool:
        init_payload = self.saved_init or {
            "jsonrpc": "2.0",
            "id": "_bridge_reinit",
            "method": "initialize",
            "params": {
                "protocolVersion": self.protocol_version,
                "capabilities": {},
                "clientInfo": {"name": "hh-agent-bridge", "version": "1.4.1"},
            },
        }
        try:
            status, headers, raw = self._http_call("POST", init_payload, include_session=False)
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            _log(f"Re-initialize failed: {exc}")
            return False
        if status == 401:
            self._reload_token()
            try:
                status, headers, raw = self._http_call("POST", init_payload, include_session=False)
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                _log(f"Re-initialize retry failed: {exc}")
                return False
        if status != 200:
            _log(f"Re-initialize HTTP {status}")
            return False
        sid = headers.get("mcp-session-id")
        if not sid:
            _log("Re-initialize response missing Mcp-Session-Id")
            return False
        self.session_id = sid
        with contextlib.suppress(UnicodeDecodeError, json.JSONDecodeError):
            parsed = json.loads(raw.decode("utf-8"))
            pv = parsed.get("result", {}).get("protocolVersion") if isinstance(parsed, dict) else None
            if isinstance(pv, str) and pv:
                self.protocol_version = pv
        with contextlib.suppress(urllib.error.URLError, TimeoutError, OSError):
            self._http_call(
                "POST",
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                include_session=True,
                timeout=5.0,
            )
        _log("Session re-initialized")
        return True

    def forward(self, message: dict[str, Any]) -> dict[str, Any] | None:
        msg_id = message.get("id")
        has_id = "id" in message and msg_id is not None
        is_init = message.get("method") == "initialize"
        if is_init:
            self.saved_init = message
            params = message.get("params")
            if isinstance(params, dict) and isinstance(params.get("protocolVersion"), str):
                self.protocol_version = params["protocolVersion"]

        if not self.token:
            self._reload_token()

        retried_401 = False
        retried_404 = False
        while True:
            try:
                status, headers, raw = self._http_call(
                    "POST",
                    message,
                    include_session=not is_init,
                )
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                _log(f"HTTP error contacting {self.mcp_url}: {exc}")
                if not has_id:
                    return None
                return {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "error": {
                        "code": -32002,
                        "message": f"hh-agent live endpoint unavailable at {self.mcp_url}: {exc}",
                    },
                }

            if status == 401 and not retried_401:
                retried_401 = True
                self._reload_token()
                continue

            if status == 404 and not is_init and not retried_404:
                retried_404 = True
                self.session_id = None
                if self._reinitialize():
                    continue

            if status == 202 or not raw.strip():
                return None

            if is_init and status == 200:
                sid = headers.get("mcp-session-id")
                if sid:
                    self.session_id = sid

            try:
                parsed = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                if not has_id:
                    return None
                return {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "error": {
                        "code": -32603,
                        "message": f"Invalid JSON from hh-agent HTTP {status}: {exc}",
                    },
                }

            if is_init and status == 200 and isinstance(parsed, dict):
                pv = parsed.get("result", {}).get("protocolVersion")
                if isinstance(pv, str) and pv:
                    self.protocol_version = pv

            if not has_id and status == 200:
                return None
            return parsed if isinstance(parsed, dict) else None

    def close(self) -> None:
        if not self.session_id:
            return
        try:
            self._http_call("DELETE", None, include_session=True, timeout=CLEANUP_TIMEOUT_SEC)
        except (urllib.error.URLError, TimeoutError, OSError):
            pass
        finally:
            self.session_id = None


def serve_stdio_bridge(
    *,
    mcp_url: str = DEFAULT_MCP_URL,
    env_file: Path | None = None,
    token_env: str = "HH_AGENT_MCP_TOKEN",
    stdin: BinaryIO | None = None,
    stdout: BinaryIO | None = None,
) -> int:
    in_stream = stdin or sys.stdin.buffer
    out_stream = stdout or sys.stdout.buffer
    bridge = StreamableHTTPBridge(mcp_url=mcp_url, env_file=env_file, token_env=token_env)
    try:
        while True:
            try:
                item = _read_framed_message(in_stream)
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                _log(f"Malformed input message: {exc}")
                continue
            if item is None:
                break
            payload, framing = item
            if isinstance(payload, list):
                _write_framed_message(
                    out_stream,
                    {
                        "jsonrpc": "2.0",
                        "id": None,
                        "error": {
                            "code": -32600,
                            "message": "JSON-RPC batches are not supported in MCP 2025-11-25",
                        },
                    },
                    framing,
                )
                continue
            if not isinstance(payload, dict):
                continue
            resp = bridge.forward(payload)
            if resp is not None:
                _write_framed_message(out_stream, resp, framing)
    except KeyboardInterrupt:
        pass
    finally:
        bridge.close()
    return 0
