"""Минимальный stdlib-клиент для Streamable HTTP MCP-сервера hh-agent.

Запуск:
    hh-agent-mcp --transport http --host 127.0.0.1 --port 8765
    python examples/mcp/streamable_http_client.py --url http://127.0.0.1:8765/mcp
"""

from __future__ import annotations

import argparse
import json
import os
import urllib.request
from pathlib import Path
from typing import Any


def _post_jsonrpc(
    url: str,
    payload: dict[str, Any],
    *,
    session_id: str | None = None,
    token: str | None = None,
) -> tuple[int, dict[str, str], dict[str, Any] | None]:
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if session_id:
        headers["Mcp-Session-Id"] = session_id
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        raw = resp.read().decode("utf-8").strip()
        parsed = json.loads(raw) if raw else None
        return resp.status, dict(resp.headers.items()), parsed


def main() -> int:
    parser = argparse.ArgumentParser(description="Демо-клиент hh-agent MCP Streamable HTTP")
    parser.add_argument("--url", default="http://127.0.0.1:8765/mcp")
    parser.add_argument("--token-env", default="HH_AGENT_MCP_TOKEN")
    parser.add_argument("--vacancies", default="data/fixtures/sample_vacancies_osint.json")
    args = parser.parse_args()

    token = os.environ.get(args.token_env) or None
    st, hdrs, init_resp = _post_jsonrpc(
        args.url,
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2025-11-25", "clientInfo": {"name": "demo-client", "version": "1.0"}},
        },
        token=token,
    )
    sid = hdrs.get("Mcp-Session-Id")
    print(f"initialize -> HTTP {st}, session={sid}, server={init_resp['result']['serverInfo'] if init_resp else None}")

    st_notif, _, _ = _post_jsonrpc(
        args.url,
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        session_id=sid,
        token=token,
    )
    print(f"notifications/initialized -> HTTP {st_notif}")

    _, _, tools_resp = _post_jsonrpc(args.url, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, session_id=sid, token=token)
    _, _, res_resp = _post_jsonrpc(args.url, {"jsonrpc": "2.0", "id": 3, "method": "resources/list"}, session_id=sid, token=token)
    _, _, prompts_resp = _post_jsonrpc(args.url, {"jsonrpc": "2.0", "id": 4, "method": "prompts/list"}, session_id=sid, token=token)
    print(
        "inventory -> "
        f"tools={len(tools_resp['result']['tools']) if tools_resp else 0}, "
        f"resources={len(res_resp['result']['resources']) if res_resp else 0}, "
        f"prompts={len(prompts_resp['result']['prompts']) if prompts_resp else 0}"
    )

    sample_vac = json.loads(Path(args.vacancies).read_text(encoding="utf-8"))[3]
    _, _, call_resp = _post_jsonrpc(
        args.url,
        {
            "jsonrpc": "2.0",
            "id": 5,
            "method": "tools/call",
            "params": {"name": "simulate_hh_8_readers", "arguments": {"vacancy": sample_vac}},
        },
        session_id=sid,
        token=token,
    )
    if call_resp and "result" in call_resp:
        sc = call_resp["result"]["structuredContent"]
        print(
            f"simulate_hh_8_readers -> combined={sc['combined_survival_prob']}, "
            f"weakest={sc['weakest_link']}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
