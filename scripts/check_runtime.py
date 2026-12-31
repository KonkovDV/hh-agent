"""Read-only checks of the local dashboard and registered stdio clients."""

from __future__ import annotations

import argparse
import http.client
import json
import subprocess
import sys
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "scripts")]

import check_codex  # noqa: E402

from hh_agent import __version__  # noqa: E402
from hh_agent.infrastructure.agent_connect import default_antigravity_config_path, resolve_bridge_command  # noqa: E402
from hh_agent.infrastructure.mcp_client import read_mcp_token  # noqa: E402

_ERRORS = (OSError, ValueError, TypeError, AttributeError, KeyError, http.client.HTTPException, subprocess.SubprocessError)
_LIMIT = 65536


def _get(port: int, path: str, token: str = "") -> dict[str, Any]:
    # Fixed loopback destination, no redirects or proxy settings.
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.request("GET", path, headers={"Authorization": f"Bearer {token}"} if token else {})
        resp = conn.getresponse()
        if resp.status in (401, 403):
            raise PermissionError("auth")
        if resp.status != 200:
            raise ValueError("http")
        raw = resp.read(_LIMIT + 1)
        if len(raw) > _LIMIT:
            raise ValueError("size")
        result = json.loads(raw)
        if not isinstance(result, dict):
            raise ValueError("format")
        return result
    finally:
        conn.close()


def _antigravity(config: Path, url: str, env_file: Path) -> dict[str, Any]:
    server = json.loads(config.read_text(encoding="utf-8-sig"))["mcpServers"]["hh-agent"]
    cmd, args = resolve_bridge_command(mcp_url=url, env_file=env_file, workspace_root=ROOT)
    expected = {"PYTHONUTF8": "1", "HH_AGENT_MCP_URL": url, "HH_AGENT_ENV_FILE": str(env_file.resolve())}
    if (server.get("command") != cmd or server.get("args") != args or server.get("env") != expected
            or server.get("disabled") or server.get("disabledTools") or server.get("cwd")
            or "url" in server or "serverUrl" in server):
        raise ValueError("registration")
    return check_codex.check_bridge(url, env_file, expected)


def diagnose(port: int, client: str, env_file: Path, *, require_backup: bool = False) -> dict[str, Any]:
    """Never include raw server responses, exception messages, local paths or environment in the report."""
    result: dict[str, Any] = {"ok": False, "source_version": __version__, "dashboard": "unavailable"}
    try:
        health = _get(port, "/health")
        if health.get("status") != "ok" or health.get("server") != "hh-agent-web":
            result["dashboard"] = "unexpected_server"
            return result
        if health.get("version") != __version__:
            result["dashboard"] = "version_mismatch"
            return result
        if not all(health.get(k) is True for k in ("auth_required", "mcp_enabled", "read_only_mcp")):
            result["dashboard"] = "authenticated_read_only_mcp_required"
            return result
        token = read_mcp_token(env_file)
        if not token:
            result["dashboard"] = "missing_token"
            return result
        result["dashboard"] = "status_unavailable"
        inbox = _get(port, "/api/inbox/status", token)
        autopilot = _get(port, "/api/autopilot/status", token)
        oauth = _get(port, "/api/hh/oauth/status", token)
        if not all(type(v) is bool for v in (oauth.get("connected"), oauth.get("oauth_configured"),
                                             autopilot.get("running"), autopilot.get("cycle_active"))):
            return result
        result.update(
            dashboard="ok", inbox_watching=inbox.get("state") == "watching",
            autopilot_running=autopilot["running"], cycle_active=autopilot["cycle_active"],
            manual_submission=autopilot.get("submit_mode") == "hitl_review",
            oauth_configured=oauth["oauth_configured"], hh_token_present=oauth["connected"],
        )
    except PermissionError:
        result["dashboard"] = "access_denied"
        return result
    except _ERRORS:
        return result

    url = f"http://127.0.0.1:{port}/mcp"
    try:
        backup = _get(port, "/api/backup/status", token)
        state = backup["state"]
        if state not in ("starting", "checking", "waiting_for_workspace", "verified", "retrying", "disabled"):
            raise ValueError("state")
        day = backup.get("verified_day_utc")
        if day is not None or state == "verified":
            day = date.fromisoformat(day).isoformat()
        result["daily_backup"] = {"state": state, "verified_day_utc": day}
    except _ERRORS:
        state = "unavailable"
        result["daily_backup"] = {"state": state}
    result["ok"] = result["manual_submission"] and state not in ("retrying", "unavailable")
    if require_backup and (state != "verified" or day != datetime.now(UTC).date().isoformat()):
        result["ok"] = False
    clients = () if client == "none" else (("codex", "antigravity") if client == "all" else (client,))
    for name in clients:
        try:
            if name == "codex":
                report = check_codex.check(check_codex.registration(), url, env_file)
            else:
                report = _antigravity(default_antigravity_config_path(), url, env_file)
            ok = report["versions_match"] and report["sample_parsed"]
            result[name] = {"ok": ok, "read_only_tools": report["read_only_tools"],
                            "resources": report["resources"], "prompts": report["prompts"]}
        except _ERRORS:
            result[name] = {"ok": False, "error": "check_registration_or_bridge"}
            ok = False
        result["ok"] &= ok
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument("--client", choices=("all", "codex", "antigravity", "none"), default="all")
    parser.add_argument("--require-backup", action="store_true", help="Require a verified daily backup")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("Invalid port")
    result = diagnose(args.port, args.client, ROOT / ".env", require_backup=args.require_backup)
    print(json.dumps(result, indent=2))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
