"""Изоляция автотестов от локального .env и переменных окружения разработчика."""

from __future__ import annotations

from pathlib import Path

import pytest

from hh_agent.infrastructure import runtime_config
from hh_agent.interfaces import cli

_AMBIENT_ENV_KEYS = (
    "HH_ACCESS_TOKEN",
    "HH_AGENT_DB",
    "HH_AGENT_MCP_TOKEN",
    "HH_AGENT_MCP_URL",
    "LLM_API_KEY",
    "LLM_BASE_URL",
    "LLM_MODEL",
    "LLM_REASONING_EFFORT",
    "TG_BOT_TOKEN",
    "TG_ADMIN_CHAT_ID",
    "TG_ADMIN_USER_ID",
)


@pytest.fixture(autouse=True)
def _isolate_ambient_runtime_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Исключает утечку локального .env разработчика в оффлайн-тесты."""
    for key in _AMBIENT_ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    real_loader = runtime_config.load_dotenv_file

    def _safe_cli_dotenv(path: str | Path = ".env") -> list[str]:
        if str(path) == ".env":
            return []
        return real_loader(path)

    monkeypatch.setattr(cli, "load_dotenv_file", _safe_cli_dotenv)
