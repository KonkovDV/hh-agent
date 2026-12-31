"""Тесты подключения внешних ИИ-агентов через MCP (v1.4.1)."""

from __future__ import annotations

import io
import json
import threading
import urllib.error
import urllib.request
from typing import Any

import pytest

import hh_agent
from hh_agent.domain.models import ApplicationPolicy
from hh_agent.infrastructure.loaders import load_candidate_profile, load_json
from hh_agent.interfaces import cli
from hh_agent.interfaces.mcp_http import create_mcp_http_server
from hh_agent.interfaces.mcp_server import (
    DEFAULT_MCP_PROTOCOL_VERSION,
    MCPToolRegistry,
    read_jsonrpc_message,
)

FORBIDDEN_PII = (
    "Алексей Смирнов",
    "a.smirnov@example.ru",
    "123-45-67",
    "@alex_smirnov_dev",
)


def _assert_arrays_have_items(schema: Any, path: str = "root") -> None:
    if isinstance(schema, dict):
        if schema.get("type") == "array":
            assert "items" in schema, f"Массив без items в {path}"
        for key, val in schema.items():
            _assert_arrays_have_items(val, f"{path}.{key}")
    elif isinstance(schema, list):
        for idx, item in enumerate(schema):
            _assert_arrays_have_items(item, f"{path}[{idx}]")


def _http_request(
    url: str,
    *,
    method: str = "GET",
    body: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, str], str]:
    req_headers = dict(headers or {})
    data: bytes | None = None
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        req_headers.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, headers=req_headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, dict(resp.headers.items()), resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers.items()), exc.read().decode("utf-8")


def test_mcp_protocol_negotiation_notifications_and_structured_content() -> None:
    profile = load_candidate_profile("data/fixtures/candidate_profile.example.json")
    raw_vac = load_json("data/fixtures/sample_vacancies_osint.json")[3]
    registry = MCPToolRegistry(policy=ApplicationPolicy(), profile=profile)

    # 1. Согласование версий и fallback
    for ver in ("2025-11-25", "2025-03-26", "2024-11-05"):
        resp = registry.handle_message(
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": ver}}
        )
        assert resp is not None
        assert resp["result"]["protocolVersion"] == ver
        assert resp["result"]["serverInfo"]["version"] == hh_agent.__version__

    fallback = registry.handle_message(
        {"jsonrpc": "2.0", "id": 2, "method": "initialize", "params": {"protocolVersion": "1999-01-01"}}
    )
    assert fallback is not None
    assert fallback["result"]["protocolVersion"] == DEFAULT_MCP_PROTOCOL_VERSION

    # 2. Уведомления НЕ должны получать ответ
    assert registry.handle_message({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    assert registry.handle_message({"jsonrpc": "2.0", "method": "notifications/cancelled"}) is None
    out = io.StringIO()
    registry.serve_stdio(
        stdin=io.StringIO(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n"),
        stdout=out,
    )
    assert out.getvalue() == ""

    # 3. Все 24 инструмента имеют readOnlyHint=True и строгие схемы (каждый array имеет items)
    tools = registry.list_tools()
    assert len(tools) == 24
    for tool in tools:
        assert tool["annotations"]["readOnlyHint"] is True
        assert tool["annotations"]["destructiveHint"] is False
        _assert_arrays_have_items(tool["inputSchema"], tool["name"])

    # 4. Успешный вызов возвращает structuredContent; ошибка инструмента -> isError=True; неизвестный -> -32602
    ok_resp = registry.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "simulate_hh_8_readers", "arguments": {"vacancy": raw_vac}},
        }
    )
    assert ok_resp is not None
    assert ok_resp["result"]["isError"] is False
    assert ok_resp["result"]["structuredContent"]["vacancy_id"] == "osint_fintech_fresh"

    tool_err = registry.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {"name": "simulate_hh_8_readers", "arguments": {"vacancy": raw_vac, "resume_id": "missing_slot"}},
        }
    )
    assert tool_err is not None
    assert tool_err["result"]["isError"] is True

    unknown_err = registry.handle_message(
        {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "evil_delete_all", "arguments": {}}}
    )
    assert unknown_err is not None
    assert unknown_err["error"]["code"] == -32602


def test_mcp_binary_framing_content_length_and_ndjson() -> None:
    profile = load_candidate_profile("data/fixtures/candidate_profile.example.json")
    registry = MCPToolRegistry(policy=ApplicationPolicy(), profile=profile)

    def _frame(obj: dict[str, Any]) -> bytes:
        raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        return f"Content-Length: {len(raw)}\r\n\r\n".encode("ascii") + raw

    # Content-Length: init + notification (без ответа!) + ping
    in_framed = io.BytesIO(
        _frame({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-11-25"}})
        + _frame({"jsonrpc": "2.0", "method": "notifications/initialized"})
        + _frame({"jsonrpc": "2.0", "id": 2, "method": "ping"})
    )
    out_framed = io.BytesIO()
    registry.serve_stdio_binary(in_framed, out_framed)
    out_framed.seek(0)
    first = read_jsonrpc_message(out_framed)
    second = read_jsonrpc_message(out_framed)
    third = read_jsonrpc_message(out_framed)
    assert first is not None and first[1] is True and first[0]["id"] == 1
    assert second is not None and second[1] is True and second[0]["id"] == 2
    assert third is None

    # NDJSON: ping + notification
    in_nd = io.BytesIO(
        b'{"jsonrpc":"2.0","id":10,"method":"ping"}\n'
        b'{"jsonrpc":"2.0","method":"notifications/initialized"}\n'
    )
    out_nd = io.BytesIO()
    registry.serve_stdio_binary(in_nd, out_nd)
    lines = out_nd.getvalue().decode("utf-8").splitlines()
    assert len(lines) == 1
    assert json.loads(lines[0])["id"] == 10


def test_mcp_resources_are_zero_pii_and_templates_work() -> None:
    profile = load_candidate_profile("data/fixtures/candidate_profile.example.json")
    registry = MCPToolRegistry(policy=ApplicationPolicy(), profile=profile)

    listed = registry.handle_message({"jsonrpc": "2.0", "id": 1, "method": "resources/list"})
    assert listed is not None
    uris = [r["uri"] for r in listed["result"]["resources"]]
    assert len(uris) == 6
    assert set(uris) == {
        "hh-agent://profile/summary",
        "hh-agent://policy/current",
        "hh-agent://a2a/agent-card",
        "hh-agent://funnel/stats",
        "hh-agent://kanban/board",
        "hh-agent://governance/limits",
    }

    tmpl = registry.handle_message({"jsonrpc": "2.0", "id": 2, "method": "resources/templates/list"})
    assert tmpl is not None
    assert tmpl["result"]["resourceTemplates"][0]["uriTemplate"] == "hh-agent://slots/{resume_id}"

    for uri in [*uris, "hh-agent://slots/res_python_backend"]:
        resp = registry.handle_message({"jsonrpc": "2.0", "id": 3, "method": "resources/read", "params": {"uri": uri}})
        assert resp is not None
        text = resp["result"]["contents"][0]["text"]
        for pii in FORBIDDEN_PII:
            assert pii not in text, f"Утечка ПДн ({pii}) в ресурсе {uri}"

    missing = registry.handle_message(
        {"jsonrpc": "2.0", "id": 4, "method": "resources/read", "params": {"uri": "hh-agent://slots/nope"}}
    )
    assert missing is not None
    assert missing["error"]["code"] == -32002


def test_mcp_prompts_list_and_get() -> None:
    profile = load_candidate_profile("data/fixtures/candidate_profile.example.json")
    registry = MCPToolRegistry(policy=ApplicationPolicy(), profile=profile)

    listed = registry.handle_message({"jsonrpc": "2.0", "id": 1, "method": "prompts/list"})
    assert listed is not None
    names = {p["name"] for p in listed["result"]["prompts"]}
    assert names == {
        "triage_vacancy",
        "plan_precision_day",
        "prepare_for_interview",
        "audit_hh_profile_8_readers",
    }
    for pname in names:
        got = registry.handle_message(
            {"jsonrpc": "2.0", "id": 2, "method": "prompts/get", "params": {"name": pname}}
        )
        assert got is not None
        assert len(got["result"]["messages"]) == 1
        assert got["result"]["messages"][0]["role"] == "user"

    bad = registry.handle_message(
        {"jsonrpc": "2.0", "id": 3, "method": "prompts/get", "params": {"name": "unknown_prompt"}}
    )
    assert bad is not None
    assert bad["error"]["code"] == -32602


def test_mcp_streamable_http_server_e2e_and_a2a_discovery() -> None:
    profile = load_candidate_profile("data/fixtures/candidate_profile.example.json")
    raw_vac = load_json("data/fixtures/sample_vacancies_osint.json")[3]
    registry = MCPToolRegistry(policy=ApplicationPolicy(), profile=profile)
    server = create_mcp_http_server(registry, host="127.0.0.1", port=0)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base = f"http://127.0.0.1:{port}"
        st_h, _, body_h = _http_request(f"{base}/health")
        assert st_h == 200
        health = json.loads(body_h)
        assert health["version"] == hh_agent.__version__
        assert health["tools_count"] == 24
        assert health["read_only"] is True

        st_a, _, body_a = _http_request(f"{base}/.well-known/agent.json")
        assert st_a == 200
        card = json.loads(body_a)
        assert "mcp/2025-11-25" in card["capabilities"]["protocols"]
        assert card["capabilities"]["mcpEndpoint"] == "/mcp"
        for pii in FORBIDDEN_PII:
            assert pii not in body_a

        st_init, hdrs, body_init = _http_request(
            f"{base}/mcp",
            method="POST",
            body={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-11-25"}},
        )
        assert st_init == 200
        sid = hdrs.get("Mcp-Session-Id")
        assert sid
        assert json.loads(body_init)["result"]["serverInfo"]["version"] == hh_agent.__version__

        st_n, _, body_n = _http_request(
            f"{base}/mcp",
            method="POST",
            body={"jsonrpc": "2.0", "method": "notifications/initialized"},
            headers={"Mcp-Session-Id": sid},
        )
        assert st_n == 202 and body_n == ""

        st_c, _, body_c = _http_request(
            f"{base}/mcp",
            method="POST",
            body={
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "simulate_hh_8_readers", "arguments": {"vacancy": raw_vac}},
            },
            headers={"Mcp-Session-Id": sid},
        )
        assert st_c == 200
        call_data = json.loads(body_c)
        assert call_data["result"]["structuredContent"]["vacancy_id"] == "osint_fintech_fresh"

        st_del, _, _ = _http_request(f"{base}/mcp", method="DELETE", headers={"Mcp-Session-Id": sid})
        assert st_del == 204
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_mcp_http_security_origin_guard_and_bearer_auth() -> None:
    profile = load_candidate_profile("data/fixtures/candidate_profile.example.json")
    registry = MCPToolRegistry(policy=ApplicationPolicy(), profile=profile)

    # Не-loopback адрес без токена должен падать (fail-closed)
    with pytest.raises(ValueError, match="Bearer auth token"):
        create_mcp_http_server(registry, host="0.0.0.0", port=0, auth_token=None)

    server = create_mcp_http_server(
        registry,
        host="127.0.0.1",
        port=0,
        auth_token="secret-test-token",
        allowed_origins=("https://trusted.example",),
    )
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        url = f"http://127.0.0.1:{port}/mcp"
        ping = {"jsonrpc": "2.0", "id": 1, "method": "ping"}

        st_no_auth, _, _ = _http_request(url, method="POST", body=ping)
        assert st_no_auth == 401

        st_bad_auth, _, _ = _http_request(url, method="POST", body=ping, headers={"Authorization": "Bearer wrong"})
        assert st_bad_auth == 401

        st_evil_origin, _, _ = _http_request(
            url,
            method="POST",
            body=ping,
            headers={"Authorization": "Bearer secret-test-token", "Origin": "https://evil.example"},
        )
        assert st_evil_origin == 403

        init_msg = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2025-11-25"},
        }
        st_ok, hdrs_ok, body_ok = _http_request(
            url,
            method="POST",
            body=init_msg,
            headers={"Authorization": "Bearer secret-test-token", "Origin": "https://trusted.example"},
        )
        assert st_ok == 200
        assert hdrs_ok.get("Mcp-Session-Id")
        assert json.loads(body_ok)["result"]["serverInfo"]["version"] == hh_agent.__version__
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_mcp_config_cli_generator(capsys: pytest.CaptureFixture[str]) -> None:
    for client in ("claude-desktop", "cursor", "vscode", "antigravity", "http"):
        code = cli.main(["mcp-config", "--client", client])
        assert code == 0
        out = capsys.readouterr().out
        data = json.loads(out)
        if client == "vscode":
            assert "hh-agent" in data["servers"]
        else:
            assert "hh-agent" in data["mcpServers"]
        if client == "http":
            assert data["mcpServers"]["hh-agent"]["url"] == "http://127.0.0.1:8765/mcp"

    code_codex = cli.main(["mcp-config", "--client", "codex"])
    assert code_codex == 0
    codex_out = capsys.readouterr().out
    assert "[mcp_servers.hh-agent]" in codex_out
    assert 'command = "hh-agent-mcp"' in codex_out
