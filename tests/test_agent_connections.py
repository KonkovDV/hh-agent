import json
import tomllib
from pathlib import Path
from typing import Any

import pytest

from hh_agent.infrastructure import agent_connect as agents
from hh_agent.infrastructure.mcp_client import read_mcp_token
from hh_agent.interfaces.cli import main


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
