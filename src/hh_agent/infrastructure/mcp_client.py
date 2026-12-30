"""Общие настройки HTTP для моста MCP и проверки при подключении клиентов."""

from __future__ import annotations

import os
import urllib.request
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from hh_agent.safety.url_guard import check_url_syntax, is_loopback_host

from .runtime_config import parse_dotenv_lines


def validate_mcp_url(url: str) -> str:
    cleaned_url = url.strip()
    parts = urlsplit(cleaned_url)
    if parts.scheme not in {"http", "https"}:
        raise ValueError(f"Unsupported MCP URL scheme: {parts.scheme!r} (expected http or https)")
    if not parts.hostname or parts.username is not None or parts.password is not None or parts.port == 0 or parts.query or parts.fragment:
        raise ValueError("Invalid MCP endpoint")
    if parts.scheme == "http" and not is_loopback_host(parts.hostname):
        raise ValueError("Remote MCP endpoints require HTTPS")
    check_url_syntax(cleaned_url, require_https=False, allow_private=True)
    return cleaned_url


def read_mcp_token(
    env_file: Path | None = None,
    *,
    token_env: str = "HH_AGENT_MCP_TOKEN",
    prefer_env: bool = False,
) -> str:
    """Читает Bearer-токен из `.env` или окружения.

    По умолчанию приоритет у файла `.env` (`prefer_env=False`). При ротации токена через
    окружение процесса передайте `prefer_env=True` (`hh-agent mcp-bridge --prefer-env`).
    """
    if prefer_env:
        from_env = os.environ.get(token_env, "").strip()
        if from_env:
            return from_env
    if env_file is not None and env_file.is_file():
        for key, val in parse_dotenv_lines(env_file.read_text(encoding="utf-8-sig", errors="ignore")):
            if key == token_env and val:
                return val
    return os.environ.get(token_env, "").strip()


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Сеанс MCP и токен принадлежат только явно указанному адресу."""

    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


def mcp_opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(_NoRedirect())
