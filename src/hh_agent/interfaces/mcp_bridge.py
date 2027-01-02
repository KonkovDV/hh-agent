"""Мост MCP между stdio и HTTP. Приоритет токена из файла, затем из окружения."""

from __future__ import annotations

import json
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, BinaryIO, Final

from hh_agent.infrastructure.mcp_client import mcp_opener, read_mcp_token, validate_mcp_url

from .mcp_framing import MAX_MESSAGE_BYTES, FramingError, read_frame

DEFAULT_MCP_URL: Final = "http://127.0.0.1:8787/mcp"
DEFAULT_PROTOCOL_VERSION: Final = "2025-11-25"
REQUEST_TIMEOUT_SEC: Final = 30.0
CLEANUP_TIMEOUT_SEC: Final = 2.0


def _log(msg: str) -> None:
    sys.stderr.write(f"[hh-agent-bridge] {msg}\n")
    sys.stderr.flush()


def _read_framed_message(stream: BinaryIO) -> tuple[Any, str] | None:
    incoming = read_frame(stream)
    if incoming is None:
        return None
    message, framed = incoming
    return message, "lsp" if framed else "ndjson"


def _write_framed_message(stream: BinaryIO, payload: dict[str, Any], framing: str) -> None:
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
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
        prefer_env: bool = False,
    ) -> None:
        cleaned_url = mcp_url.strip() or DEFAULT_MCP_URL
        self.mcp_url = validate_mcp_url(cleaned_url)
        self._opener = mcp_opener()
        self.env_file = env_file
        self.token_env = token_env
        self.prefer_env = prefer_env
        self.token = read_mcp_token(env_file, token_env=token_env, prefer_env=prefer_env)
        self.session_id: str | None = None
        self.saved_init: dict[str, Any] | None = None
        self.protocol_version = DEFAULT_PROTOCOL_VERSION

    def _reload_token(self) -> None:
        self.token = read_mcp_token(self.env_file, token_env=self.token_env, prefer_env=self.prefer_env)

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
            data = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(self.mcp_url, data=data, headers=headers, method=method)
        try:
            with self._opener.open(req, timeout=timeout) as resp:
                raw = resp.read(MAX_MESSAGE_BYTES + 1)
                if len(raw) > MAX_MESSAGE_BYTES:
                    raise FramingError(f"MCP HTTP response exceeds limit ({MAX_MESSAGE_BYTES} bytes)")
                return resp.status, {k.lower(): v for k, v in resp.headers.items()}, raw
        except urllib.error.HTTPError as exc:
            err_headers = {k.lower(): v for k, v in exc.headers.items()} if exc.headers else {}
            return exc.code, err_headers, exc.read(MAX_MESSAGE_BYTES)

    def _post(self, message: dict[str, Any]) -> tuple[int, dict[str, str], bytes]:
        use_session = message.get("method") != "initialize"
        if not self.token:
            self._reload_token()
        response = self._http_call("POST", message, include_session=use_session)
        if response[0] == 401:
            previous = self.token
            self._reload_token()
            if self.token and self.token != previous:
                return self._http_call("POST", message, include_session=use_session)
        return response

    @staticmethod
    def _http_error(status: int, headers: dict[str, str]) -> dict[str, Any]:
        data = {"http_status": status}
        message = f"hh-agent HTTP {status}"
        if status == 429:
            delay = headers.get("retry-after", "").strip()
            if 0 < len(delay) <= 9 and delay.isascii() and delay.isdigit():
                data["retry_after_seconds"] = int(delay)
                message += f". Повторите через {int(delay)} с."
            else:
                message += ". Достигнут лимит запросов. Повторите позже."
        elif status == 401:
            message += ". Проверьте токен MCP на клиенте и сервере."
        return {"code": -32029 if status == 429 else -32002, "message": message, "data": data}

    def _exchange(self, message: dict[str, Any], *, recover: bool) -> dict[str, Any] | None:
        is_init = message.get("method") == "initialize"
        status, headers, raw = self._post(message)
        if status == 404 and recover and not is_init and self.saved_init:
            # A restarted server loses the session. Restore it once before replaying a read-only request.
            self.session_id = None
            init = self._exchange(self.saved_init, recover=False)
            if not init or "error" in init:
                return init
            ready = {"jsonrpc": "2.0", "method": "notifications/initialized"}
            failure = self._exchange(ready, recover=False)
            if failure:
                self.session_id = None
                return failure
            if message.get("method") == "notifications/initialized":
                return None
            status, headers, raw = self._post(message)

        if not 200 <= status < 300:
            return {"error": self._http_error(status, headers)}
        if message.get("id") is None:
            return None
        # A proxy may return an empty body or an HTML page. Never send it to the client.
        try:
            parsed = json.loads(raw)
        except (UnicodeError, ValueError, RecursionError):
            parsed = None
        if (not isinstance(parsed, dict) or parsed.get("jsonrpc") != "2.0"
                or parsed.get("id") != message["id"] or ("result" in parsed) == ("error" in parsed)):
            return {"error": {"code": -32603, "message": f"Invalid MCP response (HTTP {status})"}}
        if is_init and "result" in parsed:
            sid = headers.get("mcp-session-id")
            result = parsed["result"]
            if not sid or not isinstance(result, dict):
                return {"error": {"code": -32603, "message": "Missing MCP session or initialize result"}}
            self.session_id = sid
            self.saved_init = message
            version = result.get("protocolVersion")
            if isinstance(version, str) and version:
                self.protocol_version = version
        return {"error": parsed["error"]} if "error" in parsed else {"result": parsed["result"]}

    def forward(self, message: dict[str, Any]) -> dict[str, Any] | None:
        if message.get("method") == "initialize":
            self.saved_init = None
            self.session_id = None
            params = message.get("params")
            if isinstance(params, dict) and isinstance(params.get("protocolVersion"), str):
                self.protocol_version = params["protocolVersion"]
        try:
            reply = self._exchange(message, recover=True)
        except (urllib.error.URLError, TimeoutError, OSError):
            reply = {"error": {"code": -32002, "message": "hh-agent MCP недоступен. Проверьте /health."}}
        if message.get("id") is None or reply is None:
            return None
        return {"jsonrpc": "2.0", "id": message["id"], **reply}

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
    prefer_env: bool = False,
    stdin: BinaryIO | None = None,
    stdout: BinaryIO | None = None,
) -> int:
    in_stream = stdin or sys.stdin.buffer
    out_stream = stdout or sys.stdout.buffer
    bridge = StreamableHTTPBridge(
        mcp_url=mcp_url,
        env_file=env_file,
        token_env=token_env,
        prefer_env=prefer_env,
    )
    try:
        while True:
            try:
                item = _read_framed_message(in_stream)
            except FramingError as exc:
                _log(str(exc))
                return 1
            except (ValueError, RecursionError):
                _log("Malformed JSON-RPC message")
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
