"""Check the Codex CLI registration and exercise its stdio bridge without a model call."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from hh_agent import __version__  # noqa: E402
from hh_agent.infrastructure.agent_connect import _check_catalog, _rpc_result, resolve_bridge_command  # noqa: E402
from hh_agent.interfaces.mcp_bridge import DEFAULT_MCP_URL, DEFAULT_PROTOCOL_VERSION  # noqa: E402
from hh_agent.interfaces.mcp_server import MCPToolRegistry  # noqa: E402


def registration() -> dict[str, Any]:
    cli = (shutil.which("codex.cmd") if os.name == "nt" else None) or shutil.which("codex")
    if not cli:
        raise ValueError("Codex CLI не найден в PATH")
    result = subprocess.run([cli, "mcp", "get", "hh-agent", "--json"], capture_output=True, timeout=15)
    if result.returncode:
        raise ValueError("Codex CLI не нашёл hh-agent. Проверьте CODEX_HOME и connect-agents --client codex")
    return json.loads(result.stdout)


def check(config: dict[str, Any], url: str, env_file: Path) -> dict[str, Any]:
    # Only run the locally resolved bridge, never an arbitrary command from client configuration.
    cmd, args = resolve_bridge_command(mcp_url=url, env_file=env_file, workspace_root=ROOT)
    transport = config.get("transport") or {}
    if not config.get("enabled") or transport.get("type") != "stdio":
        raise ValueError("В Codex нужен включённый stdio-сервер hh-agent")
    if transport.get("command") != cmd or transport.get("args") != args:
        raise ValueError("Команда, URL или файл окружения отличаются. Проверьте connect-agents --client codex --dry-run")
    if transport.get("env") not in (None, {}, {"PYTHONUTF8": "1"}) or transport.get("env_vars") or transport.get("cwd"):
        raise ValueError("В Codex заданы дополнительные параметры запуска. Проверьте их вручную")
    registry = MCPToolRegistry()
    names = {tool["name"] for tool in registry.list_tools()}
    allowed = config.get("enabled_tools")
    if (allowed is not None and not names.issubset(allowed)) or names.intersection(config.get("disabled_tools") or []):
        raise ValueError("Фильтр Codex ограничивает каталог hh-agent. Сохраните ограничения, если они заданы намеренно")
    return {"codex_registered": True, **check_bridge(url, env_file, transport.get("env") or {})}


def check_bridge(url: str, env_file: Path, environment: dict[str, str]) -> dict[str, Any]:
    cmd, args = resolve_bridge_command(mcp_url=url, env_file=env_file, workspace_root=ROOT)
    names = {tool["name"] for tool in MCPToolRegistry().list_tools()}
    messages = [
        {"id": 1, "method": "initialize", "params": {
            "protocolVersion": DEFAULT_PROTOCOL_VERSION, "capabilities": {},
            "clientInfo": {"name": "hh-agent-check", "version": __version__},
        }},
        {"method": "notifications/initialized"},
        {"id": 2, "method": "tools/list"},
        {"id": 3, "method": "resources/list"},
        {"id": 4, "method": "prompts/list"},
        {"id": 5, "method": "tools/call", "params": {
            "name": "parse_telegram_vacancy",
            "arguments": {"raw_text": "Разработчик Python\nУчебная вакансия. Удалённо, Python и SQL."},
        }},
    ]
    data = "".join(json.dumps({"jsonrpc": "2.0", **m}, ensure_ascii=False) + "\n" for m in messages)
    # Do not depend on the shell's PYTHONPATH, cwd or a token inherited from the shell.
    env = {k: v for k, v in os.environ.items() if k in {
        "PATH", "PATHEXT", "SYSTEMROOT", "HOME", "USERPROFILE", "TEMP", "TMP", "TMPDIR", "WINDIR", "LOCALAPPDATA",
    }}
    env.update(environment)
    with tempfile.TemporaryDirectory() as work:
        result = subprocess.run([cmd, *args], cwd=work, env=env, input=data.encode(), capture_output=True, timeout=40)
    if result.returncode:
        raise ValueError("Мост завершился с ошибкой. Проверьте установку hh-agent и доступ к файлу окружения")
    lines = result.stdout.splitlines()
    if len(lines) != 5:
        raise ValueError("Ожидалось пять ответов JSON-RPC без служебного текста")
    init, catalog, resources, prompts, call = [_rpc_result(line, i) for i, line in enumerate(lines, 1)]
    info = init["serverInfo"]
    if info.get("name") != "hh-agent" or not info.get("version"):
        raise ValueError("Не удалось подтвердить имя и версию сервера")
    count = _check_catalog(catalog)
    if {tool["name"] for tool in catalog["tools"]} != names:
        raise ValueError("Набор инструментов сервера отличается от локального")
    if call.get("isError") or not call.get("structuredContent", {}).get("vacancy_id"):
        raise ValueError("Тестовый разбор вакансии не выполнен")
    return {"stdio": True, "read_only_tools": count, "server_version": info["version"],
            "source_version": __version__, "versions_match": info["version"] == __version__,
            "resources": len(resources["resources"]), "prompts": len(prompts["prompts"]), "sample_parsed": True}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default=DEFAULT_MCP_URL)
    parser.add_argument("--env-file", type=Path, default=ROOT / ".env")
    args = parser.parse_args()
    try:
        report = check(registration(), args.url, args.env_file)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except (OSError, subprocess.TimeoutExpired, KeyError, TypeError, AttributeError):
        print("Проверьте Codex CLI, формат регистрации и доступность /health", file=sys.stderr)
        return 1
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["versions_match"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
