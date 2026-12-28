"""Автоматическое подключение Antigravity и OpenAI Codex CLI к живому MCP hh-agent в 1 клик."""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from .runtime_config import parse_dotenv_lines

_CODEX_SECTION_RE = re.compile(
    r"(?ms)^\[mcp_servers\.(?:\"hh-agent\"|hh-agent)\]\r?\n.*?(?=^\[|\Z)"
)


def _atomic_write_text(path: Path, text: str, *, mode_600: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            prefix=".hh-cfg-",
            dir=path.parent,
            delete=False,
        ) as stream:
            tmp_path = Path(stream.name)
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        if mode_600 and os.name != "nt":
            os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, path)
    except Exception:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
        raise


def ensure_env_mcp_token(env_path: str | Path) -> tuple[bool, Path]:
    """Гарантирует наличие непустого HH_AGENT_MCP_TOKEN в локальном .env (секрет не возвращается)."""
    path = Path(env_path).resolve()
    if path.is_file():
        raw = path.read_text(encoding="utf-8-sig", errors="ignore")
        entries = dict(parse_dotenv_lines(raw))
        if entries.get("HH_AGENT_MCP_TOKEN", "").strip():
            return False, path
        token = secrets.token_urlsafe(32)
        lines = raw.splitlines()
        replaced = False
        new_lines: list[str] = []
        for line in lines:
            if re.match(r"^\s*(?:export\s+)?HH_AGENT_MCP_TOKEN\s*=", line):
                new_lines.append(f"HH_AGENT_MCP_TOKEN={token}")
                replaced = True
            else:
                new_lines.append(line)
        if not replaced:
            new_lines.append(f"HH_AGENT_MCP_TOKEN={token}")
        _atomic_write_text(path, "\n".join(new_lines) + "\n", mode_600=True)
        return True, path

    token = secrets.token_urlsafe(32)
    content = (
        "# Локальные настройки hh-agent (созданы автоматически; не коммитьте этот файл).\n"
        f"HH_AGENT_MCP_TOKEN={token}\n"
    )
    _atomic_write_text(path, content, mode_600=True)
    return True, path


def resolve_bridge_command(
    *,
    mcp_url: str,
    env_file: Path,
    workspace_root: Path | None = None,
) -> tuple[str, list[str]]:
    """Подбирает надёжную команду запуска `mcp-bridge` (hh-agent или текущий Python -m hh_agent)."""
    resolved_env = str(env_file.resolve())
    candidates: list[Path] = []
    if workspace_root is not None:
        candidates.extend(
            [
                workspace_root / ".venv" / "Scripts" / "hh-agent.exe",
                workspace_root / ".venv" / "bin" / "hh-agent",
            ]
        )
    which_bin = shutil.which("hh-agent")
    if which_bin:
        candidates.append(Path(which_bin))

    for candidate in candidates:
        if candidate.is_file():
            return str(candidate), ["mcp-bridge", "--url", mcp_url, "--env-file", resolved_env]

    return sys.executable, ["-m", "hh_agent", "mcp-bridge", "--url", mcp_url, "--env-file", resolved_env]


def default_antigravity_config_path() -> Path:
    return Path.home() / ".gemini" / "antigravity" / "mcp_config.json"


def default_codex_config_path() -> Path:
    return Path.home() / ".codex" / "config.toml"


def configure_antigravity(
    *,
    mcp_url: str,
    env_file: str | Path,
    config_path: str | Path | None = None,
    workspace_root: Path | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Создаёт или безопасно обновляет запись `hh-agent` в `mcp_config.json` для Antigravity."""
    target = Path(config_path).expanduser().resolve() if config_path else default_antigravity_config_path()
    resolved_env = Path(env_file).resolve()
    cmd, args = resolve_bridge_command(mcp_url=mcp_url, env_file=resolved_env, workspace_root=workspace_root)

    existing: dict[str, Any] = {}
    if target.is_file():
        try:
            loaded = json.loads(target.read_text(encoding="utf-8-sig"))
            if isinstance(loaded, dict):
                existing = loaded
        except (ValueError, OSError):
            existing = {}

    servers = existing.get("mcpServers")
    if not isinstance(servers, dict):
        servers = {}
        existing["mcpServers"] = servers

    server_entry: dict[str, Any] = {
        "command": cmd,
        "args": args,
        "env": {
            "HH_AGENT_MCP_URL": mcp_url,
            "HH_AGENT_ENV_FILE": str(resolved_env),
            "PYTHONUTF8": "1",
        },
    }
    servers["hh-agent"] = server_entry

    if not dry_run:
        _atomic_write_text(target, json.dumps(existing, ensure_ascii=False, indent=2) + "\n")

    return {
        "client": "antigravity",
        "config_path": str(target),
        "updated": not dry_run,
        "dry_run": dry_run,
        "command": cmd,
        "args": args,
        "contains_secret": False,
    }


def _toml_quote(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def configure_codex(
    *,
    mcp_url: str,
    env_file: str | Path,
    config_path: str | Path | None = None,
    workspace_root: Path | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Создаёт или безопасно обновляет секцию `[mcp_servers.hh-agent]` в `~/.codex/config.toml`."""
    target = Path(config_path).expanduser().resolve() if config_path else default_codex_config_path()
    resolved_env = Path(env_file).resolve()
    cmd, args = resolve_bridge_command(mcp_url=mcp_url, env_file=resolved_env, workspace_root=workspace_root)

    args_toml = ", ".join(_toml_quote(a) for a in args)
    section = (
        "[mcp_servers.hh-agent]\n"
        f"command = {_toml_quote(cmd)}\n"
        f"args = [{args_toml}]\n"
        'env = { PYTHONUTF8 = "1" }\n'
    )

    existing = target.read_text(encoding="utf-8-sig", errors="ignore") if target.is_file() else ""
    if _CODEX_SECTION_RE.search(existing):
        updated_text = _CODEX_SECTION_RE.sub(lambda _m: section + "\n", existing, count=1).rstrip() + "\n"
    else:
        prefix = existing.rstrip()
        updated_text = (f"{prefix}\n\n{section}" if prefix else section)

    if not dry_run:
        _atomic_write_text(target, updated_text)

    cli_hint = f'codex mcp add hh-agent -- "{cmd}" ' + " ".join(f'"{a}"' for a in args)
    return {
        "client": "codex",
        "config_path": str(target),
        "codex_cli_found": bool(shutil.which("codex")),
        "updated": not dry_run,
        "dry_run": dry_run,
        "command": cmd,
        "args": args,
        "cli_command": cli_hint,
        "contains_secret": False,
    }


def _read_token_in_memory(env_file: Path) -> str:
    env_val = os.environ.get("HH_AGENT_MCP_TOKEN", "").strip()
    if env_val:
        return env_val
    if env_file.is_file():
        entries = dict(parse_dotenv_lines(env_file.read_text(encoding="utf-8-sig", errors="ignore")))
        return entries.get("HH_AGENT_MCP_TOKEN", "").strip()
    return ""


def probe_live_mcp(
    *,
    mcp_url: str,
    env_file: str | Path,
    timeout_sec: float = 5.0,
) -> dict[str, Any]:
    """Выполняет read-only проверку живого MCP-эндпоинта (initialize + tools/list + DELETE)."""
    token = _read_token_in_memory(Path(env_file))
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "MCP-Protocol-Version": "2025-11-25",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"

    init_body = json.dumps(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-11-25",
                "clientInfo": {"name": "hh-agent-connect-probe", "version": "1"},
            },
        }
    ).encode("utf-8")
    session_id = ""
    try:
        req = urllib.request.Request(mcp_url, data=init_body, method="POST", headers=headers)
        with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
            session_id = str(resp.headers.get("Mcp-Session-Id") or "")
            init_data = json.loads(resp.read().decode("utf-8"))
        server_info = (init_data.get("result") or {}).get("serverInfo") or {}

        list_headers = dict(headers)
        if session_id:
            list_headers["Mcp-Session-Id"] = session_id
        list_body = json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}).encode("utf-8")
        req_list = urllib.request.Request(mcp_url, data=list_body, method="POST", headers=list_headers)
        with urllib.request.urlopen(req_list, timeout=timeout_sec) as resp_list:
            list_data = json.loads(resp_list.read().decode("utf-8"))
        tools = (list_data.get("result") or {}).get("tools") or []
        return {
            "reachable": True,
            "mcp_url": mcp_url,
            "server_name": str(server_info.get("name") or "hh-agent"),
            "server_version": str(server_info.get("version") or ""),
            "tools_count": len(tools),
            "error": None,
        }
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError, ValueError) as exc:
        return {
            "reachable": False,
            "mcp_url": mcp_url,
            "server_name": None,
            "server_version": None,
            "tools_count": 0,
            "error": str(exc),
        }
    finally:
        if session_id:
            del_headers = dict(headers)
            del_headers["Mcp-Session-Id"] = session_id
            try:
                del_req = urllib.request.Request(mcp_url, method="DELETE", headers=del_headers)
                with urllib.request.urlopen(del_req, timeout=2.0):
                    pass
            except Exception:
                pass


def connect_all_agents(
    *,
    mcp_url: str = "http://127.0.0.1:8787/mcp",
    env_file: str | Path = ".env",
    workspace_root: Path | None = None,
    antigravity_config_path: str | Path | None = None,
    codex_config_path: str | Path | None = None,
    dry_run: bool = False,
    verify_live: bool = True,
) -> dict[str, Any]:
    """Настраивает Antigravity и OpenAI Codex CLI в 1 шаг и проверяет живое MCP-соединение."""
    env_p = Path(env_file).resolve()
    token_generated = False
    if not dry_run:
        token_generated, env_p = ensure_env_mcp_token(env_p)

    ag = configure_antigravity(
        mcp_url=mcp_url,
        env_file=env_p,
        config_path=antigravity_config_path,
        workspace_root=workspace_root,
        dry_run=dry_run,
    )
    cx = configure_codex(
        mcp_url=mcp_url,
        env_file=env_p,
        config_path=codex_config_path,
        workspace_root=workspace_root,
        dry_run=dry_run,
    )
    live = probe_live_mcp(mcp_url=mcp_url, env_file=env_p) if verify_live else None
    return {
        "mcp_url": mcp_url,
        "env_file": str(env_p),
        "token_generated": token_generated,
        "antigravity": ag,
        "codex": cx,
        "live_probe": live,
    }
