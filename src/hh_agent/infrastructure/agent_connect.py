"""Автоматическое подключение Antigravity и OpenAI Codex CLI к живому MCP hh-agent в 1 клик."""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import sys
import tempfile
import tomllib
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from .mcp_client import mcp_opener, read_mcp_token, validate_mcp_url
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
    validate_mcp_url(mcp_url)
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
    return Path.home() / ".gemini" / "config" / "mcp_config.json"


def default_codex_config_path() -> Path:
    home = os.environ.get("CODEX_HOME", "").strip()
    return (Path(home).expanduser() if home else Path.home() / ".codex") / "config.toml"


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

    raw = target.read_text(encoding="utf-8-sig") if target.is_file() else ""
    try:
        existing = json.loads(raw) if raw.strip() else {}
    except ValueError as exc:
        raise ValueError("Некорректный JSON Antigravity, файл оставлен без изменений") from exc
    if not isinstance(existing, dict):
        raise ValueError("В конфигурации Antigravity нужен JSON-объект")
    servers = existing.setdefault("mcpServers", {})
    if not isinstance(servers, dict):
        raise ValueError("mcpServers должен быть объектом")
    current = servers.get("hh-agent", {})
    if (not isinstance(current, dict) or not isinstance(current.get("env", {}), dict)
            or current.get("disabled") or "serverUrl" in current or "url" in current):
        raise ValueError("Проверьте существующую запись hh-agent в Antigravity")

    server_entry = {
        **current,
        "command": cmd,
        "args": args,
        "env": {
            **current.get("env", {}),
            "HH_AGENT_MCP_URL": mcp_url,
            "HH_AGENT_ENV_FILE": str(resolved_env),
            "PYTHONUTF8": "1",
        },
    }
    changed = current != server_entry
    if changed and not dry_run:
        servers["hh-agent"] = server_entry
        _atomic_write_text(target, json.dumps(existing, ensure_ascii=False, indent=2) + "\n", mode_600=True)

    return {
        "client": "antigravity",
        "config_path": str(target),
        "updated": changed and not dry_run,
        "changed": changed,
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

    existing = target.read_text(encoding="utf-8-sig") if target.is_file() else ""
    before = tomllib.loads(existing)
    servers = before.setdefault("mcp_servers", {})
    if not isinstance(servers, dict):
        raise ValueError("mcp_servers должен быть таблицей")
    current = servers.get("hh-agent", {})
    if not isinstance(current, dict) or not current.get("enabled", True):
        raise ValueError("Проверьте существующую запись hh-agent в Codex")
    matches = current.get("command") == cmd and current.get("args") == args and "url" not in current
    changed = not matches
    if changed:
        if "hh-agent" in servers:
            if current.keys() - {"command", "args", "env"} or current.get("env", {}) not in ({}, {"PYTHONUTF8": "1"}):
                raise ValueError("У hh-agent есть дополнительные настройки Codex. Проверьте секцию вручную")
            updated_text = _CODEX_SECTION_RE.sub(lambda _m: section + "\n", existing, count=1)
        else:
            updated_text = existing + ("\n\n" if existing else "") + section
        servers["hh-agent"] = {"command": cmd, "args": args, "env": {"PYTHONUTF8": "1"}}
        if tomllib.loads(updated_text) != before:
            raise ValueError("Не удалось безопасно обновить секцию hh-agent в Codex")
        if not dry_run:
            _atomic_write_text(target, updated_text, mode_600=True)

    cli_hint = f'codex mcp add hh-agent -- "{cmd}" ' + " ".join(f'"{a}"' for a in args)
    return {
        "client": "codex",
        "config_path": str(target),
        "codex_cli_found": bool(shutil.which("codex")),
        "updated": changed and not dry_run,
        "changed": changed,
        "dry_run": dry_run,
        "command": cmd,
        "args": args,
        "cli_command": cli_hint,
        "contains_secret": False,
    }


def _rpc_result(raw: bytes, expected_id: int) -> dict[str, Any]:
    msg = json.loads(raw)
    if (not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or msg.get("id") != expected_id
            or "error" in msg or not isinstance(msg.get("result"), dict)):
        raise ValueError("Нет корректного ответа JSON-RPC от MCP")
    return dict(msg["result"])


def _check_catalog(result: dict[str, Any]) -> int:
    tools = result.get("tools")
    if not isinstance(tools, list) or len(tools) != 28:
        raise ValueError("Ожидалось 28 инструментов hh-agent")
    names: set[str] = set()
    for tool in tools:
        if not isinstance(tool, dict):
            raise ValueError("Некорректная запись MCP")
        name = tool.get("name")
        annotations = tool.get("annotations")
        if not isinstance(name, str) or not name or name in names:
            raise ValueError("Пустое или повторяющееся имя инструмента MCP")
        if not isinstance(annotations, dict) or annotations.get("readOnlyHint") is not True:
            raise ValueError("У инструмента MCP отсутствует readOnlyHint=true")
        names.add(name)
    return len(names)


def probe_live_mcp(
    *,
    mcp_url: str,
    env_file: str | Path,
    timeout_sec: float = 5.0,
) -> dict[str, Any]:
    """Выполняет read-only проверку живого MCP-эндпоинта (initialize + tools/list + DELETE)."""
    mcp_url = validate_mcp_url(mcp_url)
    opener = mcp_opener()
    token = read_mcp_token(Path(env_file))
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
                "capabilities": {},
                "clientInfo": {"name": "hh-agent-connect-probe", "version": "1"},
            },
        }
    ).encode("utf-8")
    session_id = ""
    try:
        req = urllib.request.Request(mcp_url, data=init_body, method="POST", headers=headers)
        with opener.open(req, timeout=timeout_sec) as resp:
            session_id = str(resp.headers.get("Mcp-Session-Id") or "")
            result = _rpc_result(resp.read(65536), 1)
        server_info = result.get("serverInfo")
        if (not session_id or not isinstance(server_info, dict) or server_info.get("name") != "hh-agent"
                or not server_info.get("version")):
            raise ValueError("Сервер не подтвердил сеанс hh-agent")

        list_headers = {**headers, "Mcp-Session-Id": session_id}
        ready = b'{"jsonrpc":"2.0","method":"notifications/initialized"}'
        req_ready = urllib.request.Request(mcp_url, data=ready, method="POST", headers=list_headers)
        with opener.open(req_ready, timeout=timeout_sec):
            pass
        list_body = json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}).encode("utf-8")
        req_list = urllib.request.Request(mcp_url, data=list_body, method="POST", headers=list_headers)
        with opener.open(req_list, timeout=timeout_sec) as resp_list:
            count = _check_catalog(_rpc_result(resp_list.read(2 * 1024 * 1024), 2))
        return {
            "reachable": True,
            "mcp_url": mcp_url,
            "server_name": str(server_info.get("name") or "hh-agent"),
            "server_version": str(server_info.get("version") or ""),
            "tools_count": count,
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
                with opener.open(del_req, timeout=2.0):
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
    client: str = "all",
) -> dict[str, Any]:
    """Проверяет MCP и настраивает выбранные клиенты, сохраняя общий режим по умолчанию."""
    if client not in {"all", "codex", "antigravity"}:
        raise ValueError("Неизвестный клиент MCP")
    mcp_url = validate_mcp_url(mcp_url)
    env_p = Path(env_file).resolve()
    ag_path = Path(antigravity_config_path).expanduser().resolve() if antigravity_config_path else default_antigravity_config_path()
    cx_path = Path(codex_config_path).expanduser().resolve() if codex_config_path else default_codex_config_path()
    if len({env_p, ag_path.resolve(), cx_path.resolve()}) != 3:
        raise ValueError("Нужны разные файлы окружения, Antigravity и Codex")

    def configure(preview: bool) -> dict[str, Any]:
        results = {}
        if client in {"all", "antigravity"}:
            results["antigravity"] = configure_antigravity(
                mcp_url=mcp_url, env_file=env_p, config_path=ag_path,
                workspace_root=workspace_root, dry_run=preview,
            )
        if client in {"all", "codex"}:
            results["codex"] = configure_codex(
                mcp_url=mcp_url, env_file=env_p, config_path=cx_path,
                workspace_root=workspace_root, dry_run=preview,
            )
        return results

    clients = configure(True)
    token_generated = False
    live = probe_live_mcp(mcp_url=mcp_url, env_file=env_p) if verify_live else None
    if not dry_run and (live is None or live["reachable"]):
        token_generated, env_p = ensure_env_mcp_token(env_p)
        clients = configure(False)
    return {
        "mcp_url": mcp_url,
        "env_file": str(env_p),
        "token_generated": token_generated,
        **clients,
        "live_probe": live,
    }
