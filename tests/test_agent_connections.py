import json
import runpy
import subprocess
import tomllib
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from hh_agent.infrastructure import agent_connect as agents
from hh_agent.infrastructure.mcp_client import read_mcp_token
from hh_agent.interfaces.cli import main
from hh_agent.interfaces.mcp_bridge import DEFAULT_MCP_URL, StreamableHTTPBridge


def test_current_client_locations_and_repeat_setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "cx"))
    ag = tmp_path / ".gemini/config/mcp_config.json"
    cx = tmp_path / "cx/config.toml"
    env = tmp_path / ".env"
    ag.parent.mkdir(parents=True)
    ag.write_text('{"mcpServers":{"other":{"command":"keep"}}}', encoding="utf-8")
    agents.connect_all_agents(env_file=env, verify_live=False)
    assert json.loads(ag.read_bytes())["mcpServers"]["other"]["command"] == "keep"
    assert "hh-agent" in tomllib.loads(cx.read_text(encoding="utf-8"))["mcp_servers"]
    assert not (tmp_path / ".gemini/antigravity/mcp_config.json").exists()
    cx.write_text(cx.read_text(encoding="utf-8") + "tool_timeout_sec = 17\n", encoding="utf-8")
    saved = ag.read_bytes(), cx.read_bytes()
    result = agents.connect_all_agents(env_file=env, verify_live=False)
    assert not result["codex"]["updated"] and not result["antigravity"]["updated"]
    assert saved == (ag.read_bytes(), cx.read_bytes())
    monkeypatch.setenv("HH_AGENT_MCP_TOKEN", "unrelated")
    assert agents.read_mcp_token(env) == read_mcp_token(env) != "unrelated"


@pytest.mark.parametrize(("raw_ag", "raw_cx"), [
    ("{", ""), ('{"mcpServers":[]}', ""), ("[]", ""),
    ("{}", "[broken"), ("{}", "[mcp_servers.hh-agent]\nenabled=false"),
])
def test_preflight_keeps_both_client_files(tmp_path: Path, raw_ag: str, raw_cx: str) -> None:
    ag, cx, env = tmp_path / "ag.json", tmp_path / "cx.toml", tmp_path / ".env"
    ag.write_text(raw_ag, encoding="utf-8")
    cx.write_text(raw_cx, encoding="utf-8")
    with pytest.raises(ValueError):
        agents.connect_all_agents(env_file=env, codex_config_path=cx, antigravity_config_path=ag, verify_live=False)
    assert ag.read_text(encoding="utf-8") == raw_ag
    assert cx.read_text(encoding="utf-8") == raw_cx
    assert not env.exists()


def test_unavailable_server_is_not_a_success(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def unavailable(**kwargs: Any) -> dict[str, Any]:
        return {"reachable": False}

    monkeypatch.setattr(agents, "probe_live_mcp", unavailable)
    assert main(["connect-agents", "--env-file", str(tmp_path / ".env"),
                 "--antigravity-config", str(tmp_path / "ag.json"),
                 "--codex-config", str(tmp_path / "cx.toml")]) == 1
    assert not list(tmp_path.iterdir())


def test_probe_requires_unique_read_only_tools() -> None:
    tools: list[dict[str, Any]] = [{"name": str(i), "annotations": {"readOnlyHint": True}} for i in range(24)]
    assert agents._check_catalog({"tools": tools}) == 24
    for invalid in ([], tools[:-1], [*tools[:-1], tools[0]], [*tools[:-1], {"name": "write"}]):
        with pytest.raises(ValueError):
            agents._check_catalog({"tools": invalid})
    with pytest.raises(ValueError):
        agents._rpc_result(b'{"jsonrpc":"2.0","id":2,"error":{}}', 2)


@pytest.mark.parametrize("url", ["http://mcp.example.org/mcp", "https://example.org/mcp?token=test", "file:///mcp"])
def test_unsafe_url_rejected_before_setup(tmp_path: Path, url: str) -> None:
    with pytest.raises(ValueError):
        agents.connect_all_agents(mcp_url=url, env_file=tmp_path / ".env", verify_live=False)
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("client", ["codex", "antigravity"])
def test_selected_client_ignores_other_invalid_config(tmp_path: Path, client: str, capsys: pytest.CaptureFixture[str]) -> None:
    env, cx, ag = tmp_path / ".env", tmp_path / "config.toml", tmp_path / "ag.json"
    selected, unrelated = (cx, ag) if client == "codex" else (ag, cx)
    unrelated.write_bytes(b"[invalid")
    args = ["connect-agents", "--client", client, "--env-file", str(env), "--no-probe",
            "--codex-config", str(cx), "--antigravity-config", str(ag)]
    assert main([*args, "--dry-run"]) == 0
    assert json.loads(capsys.readouterr().out)[client]["changed"]
    assert not selected.exists() and not env.exists()
    assert main(args) == 0
    output = capsys.readouterr().out
    assert json.loads(output)[client]["updated"]
    assert read_mcp_token(env) not in output + selected.read_text(encoding="utf-8")
    assert unrelated.read_bytes() == b"[invalid"
    assert main(args) == 0
    assert not json.loads(capsys.readouterr().out)[client]["changed"]


@pytest.mark.parametrize("during_reconnect", [False, True])
def test_proxy_rate_limit_always_answers_original_request(during_reconnect: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    bridge = StreamableHTTPBridge()
    bridge.saved_init = {"jsonrpc": "2.0", "method": "initialize", "id": 1}
    bridge.session_id = "old"
    calls = []

    def post(message: dict[str, Any]) -> tuple[int, dict[str, str], bytes]:
        calls.append(message["method"])
        if during_reconnect and len(calls) == 1:
            return 404, {}, b""
        return 429, {"retry-after": "19"}, b""

    monkeypatch.setattr(bridge, "_post", post)
    result = bridge.forward({"jsonrpc": "2.0", "id": "request", "method": "tools/list"})
    assert result and result["id"] == "request"
    assert result["error"]["data"] == {"http_status": 429, "retry_after_seconds": 19}
    assert calls == (["tools/list", "initialize"] if during_reconnect else ["tools/list"])
    assert bridge.forward({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None


@pytest.mark.parametrize(("status", "body"), [
    (401, b'{"error":"private detail"}'), (403, b""), (502, b"<html>private detail</html>"),
    (200, b'{"jsonrpc":"2.0","id":3,"result":"private detail"}'), (200, b""), (202, b""),
])
def test_bad_gateway_reply_is_bounded_and_redacted(status: int, body: bytes, monkeypatch: pytest.MonkeyPatch) -> None:
    bridge = StreamableHTTPBridge()
    calls = []

    def http(*args: Any, **kwargs: Any) -> tuple[int, dict[str, str], bytes]:
        calls.append(1)
        return status, {}, body

    monkeypatch.setattr(bridge, "_http_call", http)
    answer = bridge.forward({"jsonrpc": "2.0", "id": 0, "method": "ping"})
    assert answer and answer["id"] == 0 and "error" in answer
    assert "private detail" not in str(answer)
    assert len(calls) == 1


def test_bridge_retries_once_when_file_token_changes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = tmp_path / ".env"
    env.write_text("HH_AGENT_MCP_TOKEN=first", encoding="utf-8")
    bridge = StreamableHTTPBridge(env_file=env)
    tokens = []

    def http(*args: Any, **kwargs: Any) -> tuple[int, dict[str, str], bytes]:
        tokens.append(bridge.token)
        if len(tokens) == 1:
            env.write_text("HH_AGENT_MCP_TOKEN=second", encoding="utf-8")
            return 401, {}, b""
        return 200, {}, b'{"jsonrpc":"2.0","id":1,"result":{}}'

    monkeypatch.setattr(bridge, "_http_call", http)
    assert bridge.forward({"jsonrpc": "2.0", "id": 1, "method": "ping"}) == {"jsonrpc": "2.0", "id": 1, "result": {}}
    assert tokens == ["first", "second"]


def test_codex_diagnostic_rejects_unexpected_commands_and_tool_filters(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = Path(__file__).resolve().parents[1]
    checker = runpy.run_path(str(root / "scripts/check_codex.py"))["check"]
    env = tmp_path / ".env"
    cmd, args = agents.resolve_bridge_command(mcp_url=DEFAULT_MCP_URL, env_file=env, workspace_root=root)
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: pytest.fail("Unexpected subprocess"))
    transport = {"type": "stdio", "command": "unknown", "args": args}
    config = {"enabled": True, "transport": transport}
    with pytest.raises(ValueError, match="Команда"):
        checker(config, DEFAULT_MCP_URL, env)
    transport["command"] = cmd
    with pytest.raises(ValueError, match="Фильтр"):
        checker({**config, "disabled_tools": ["score_vacancy"]}, DEFAULT_MCP_URL, env)
    assert not list(tmp_path.iterdir())


def test_runtime_checks_both_clients_and_keeps_local_status_private(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = Path(__file__).resolve().parents[1]
    diagnose = runpy.run_path(str(root / "scripts/check_runtime.py"))["diagnose"]
    scope = diagnose.__globals__
    checker = scope["check_codex"]
    secret = "sample-sensitive-value"
    config, env = tmp_path / "agents.json", tmp_path / "settings"
    agents.configure_antigravity(mcp_url=DEFAULT_MCP_URL, env_file=env, config_path=config, workspace_root=root)
    original = config.read_bytes()
    data = {
        "/health": {"server": "hh-agent-web", "status": "ok", "version": scope["__version__"],
                    "auth_required": True, "read_only_mcp": True, "mcp_enabled": True},
        "/api/inbox/status": {"state": "watching", "directory": secret},
        "/api/backup/status": {"state": "disabled"},
        "/api/autopilot/status": {"running": False, "cycle_active": False, "submit_mode": "hitl_review",
                                  "last_error": secret},
        "/api/hh/oauth/status": {"oauth_configured": False, "connected": False, "redirect_uri": secret},
    }
    monkeypatch.setitem(scope, "_get", lambda port, path, token="": data[path])
    monkeypatch.setitem(scope, "read_mcp_token", lambda p: secret)
    monkeypatch.setitem(scope, "default_antigravity_config_path", lambda: config)
    probe = {"versions_match": True, "sample_parsed": True, "read_only_tools": 24, "resources": 6, "prompts": 4}
    monkeypatch.setattr(checker, "registration", lambda: {})
    monkeypatch.setattr(checker, "check", lambda *a: probe)
    monkeypatch.setattr(checker, "check_bridge", lambda *a: probe)
    report = diagnose(8787, "all", env)
    assert report["ok"] and report["codex"]["ok"] and report["antigravity"]["ok"]
    assert report["inbox_watching"] and not report["hh_token_present"]
    assert secret not in json.dumps(report) and config.read_bytes() == original
    assert not diagnose(8787, "codex", env, require_backup=True)["ok"]
    data["/api/backup/status"] = {"state": "verified", "verified_day_utc": datetime.now(UTC).date().isoformat(), "path": secret}
    assert diagnose(8787, "codex", env, require_backup=True)["ok"]
    data["/api/backup/status"]["verified_day_utc"] = "2020-01-01"
    assert not diagnose(8787, "codex", env, require_backup=True)["ok"]
    data["/api/backup/status"] = {"state": "retrying"}
    assert not diagnose(8787, "all", env)["ok"]
    data["/api/backup/status"] = {"state": "disabled"}
    config.write_text(json.dumps({"mcpServers": {"hh-agent": {"command": secret}}}), encoding="utf-8")
    monkeypatch.setattr(checker, "check_bridge", lambda *a: pytest.fail("Unexpected client command"))
    report = diagnose(8787, "all", env)
    assert not report["ok"] and not report["antigravity"]["ok"] and report["codex"]["ok"]
    assert secret not in json.dumps(report)
    data["/api/autopilot/status"]["submit_mode"] = "unexpected"
    assert not diagnose(8787, "codex", env)["ok"]


def test_runtime_rejects_wrong_server_before_token_and_redacts_failures(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = Path(__file__).resolve().parents[1]
    diagnose = runpy.run_path(str(root / "scripts/check_runtime.py"))["diagnose"]
    scope = diagnose.__globals__
    monkeypatch.setitem(scope, "read_mcp_token", lambda p: pytest.fail("Unexpected token read"))
    monkeypatch.setitem(scope, "_get", lambda *a: {"server": "unrelated", "status": "ok"})
    assert diagnose(8787, "all", tmp_path)["dashboard"] == "unexpected_server"

    def denied(*args):
        raise PermissionError("private-text")

    monkeypatch.setitem(scope, "_get", denied)
    result = diagnose(8787, "all", tmp_path)
    assert result["dashboard"] == "access_denied" and not result["ok"] and "private-text" not in json.dumps(result)
