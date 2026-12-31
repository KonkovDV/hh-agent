"""Регрессионные проверки безопасности и конфигурации v1.7.0 (ReDoS, CRLF headers, reasoning_effort)."""

from __future__ import annotations

import io
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from hh_agent.application.radar_tools import (
    _SALARY_FROM_RUB_RE,
    _SALARY_RANGE_RUB_RE,
    _SALARY_SINGLE_RUB_RE,
    _SALARY_USD_EUR_RE,
    TelegramVacancyParser,
)
from hh_agent.domain.models import ApplicationPolicy
from hh_agent.infrastructure.llm_providers import OpenAICompatibleLLMProvider
from hh_agent.infrastructure.runtime_config import build_llm_provider, load_runtime_settings
from hh_agent.interfaces.mcp_http import handle_mcp_http_post, sanitize_http_header
from hh_agent.interfaces.mcp_server import DEFAULT_MCP_PROTOCOL_VERSION, MCPToolRegistry


def test_telegram_salary_regex_avoids_polynomial_backtracking() -> None:
    parser = TelegramVacancyParser()
    cases = (
        ("Senior Python Developer\nот 200 до 300к net\nУдалённо", 200_000, 300_000),
        ("Backend Engineer\n250 000 — 350 000 ₽ gross\nМосква", 250_000, 350_000),
        ("ML Engineer\nот 280к руб\nУдалёнка", 280_000, None),
        ("Senior Python\n300 000 руб. на руки\nУдалённо", 300_000, 300_000),
        ("Lead Backend\n250к net\nУдалённо", 250_000, 250_000),
        ("Principal Architect\n1 200 000 ₽ gross\nМосква", 1_200_000, 1_200_000),
    )
    for post, exp_lo, exp_hi in cases:
        parsed = parser.parse_raw_post(post)
        assert parsed.vacancy.salary is not None
        assert parsed.vacancy.salary.from_amount == exp_lo
        assert parsed.vacancy.salary.to_amount == exp_hi

    # Прямая проверка регулярных выражений вилки на 100 000 пробелов (без квадратичного backtracking)
    adversarial_rx = "250" + (" " * 100_000) + "x\nот " + (" " * 100_000) + "y"
    started = time.perf_counter()
    assert _SALARY_RANGE_RUB_RE.search(adversarial_rx) is None
    assert _SALARY_FROM_RUB_RE.search(adversarial_rx) is None
    assert _SALARY_SINGLE_RUB_RE.search(adversarial_rx) is None
    assert _SALARY_USD_EUR_RE.search(adversarial_rx) is None
    elapsed = time.perf_counter() - started
    assert elapsed < 0.5, f"Regex backtracking took too long: {elapsed:.3f}s"

    parsed_adv = parser.parse_raw_post("Python Developer\n250" + (" " * 5_000) + "x\nот " + (" " * 5_000) + "y")
    assert parsed_adv.vacancy.salary is None


def test_http_header_sanitization_blocks_crlf_response_splitting() -> None:
    assert sanitize_http_header("MCP-Protocol-Version", "2025-11-25") == ("MCP-Protocol-Version", "2025-11-25")
    for bad_name, bad_val in (
        ("X-Test\r\nInjected", "ok"),
        ("X-Test:evil", "ok"),
        ("   ", "ok"),
        ("X-Test", "ok\r\nSet-Cookie: evil=1"),
        ("X-Test", "ok\nInjected: 1"),
        ("X-Test", "ok\x00null"),
    ):
        with pytest.raises(ValueError, match="Invalid HTTP header"):
            sanitize_http_header(bad_name, bad_val)

    registry = MCPToolRegistry()
    sessions: set[str] = set()
    body = json.dumps(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2025-11-25\r\nX-Evil: 1"},
        }
    ).encode("utf-8")
    status, payload, headers = handle_mcp_http_post(
        registry,
        raw_content_length=str(len(body)),
        rfile=io.BytesIO(body),
        session_id=None,
        sessions=sessions,
    )
    assert status == 200 and payload is not None
    assert headers["MCP-Protocol-Version"] == DEFAULT_MCP_PROTOCOL_VERSION
    assert "\r" not in headers["MCP-Protocol-Version"] and "\n" not in headers["MCP-Protocol-Version"]


def test_openai_compatible_llm_reasoning_effort_and_runtime_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(ValueError, match="reasoning_effort"):
        OpenAICompatibleLLMProvider(
            base_url="http://127.0.0.1:11434/v1",
            api_key="",
            model="test-model",
            allow_private_url=True,
            ru_cloud_only=True,
            reasoning_effort="ultra",
        )

    captured: list[dict[str, Any]] = []

    class _MockLLMHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length", "0"))
            req_body = json.loads(self.rfile.read(length).decode("utf-8"))
            captured.append(req_body)
            resp = json.dumps({"choices": [{"message": {"content": "ok"}}]}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(resp)))
            self.end_headers()
            self.wfile.write(resp)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), _MockLLMHandler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        base_url = f"http://127.0.0.1:{srv.server_address[1]}/v1"
        toml_file = tmp_path / "policy.toml"
        toml_file.write_text(
            f'[llm]\nbase_url = "{base_url}"\nmodel = "gemini-test"\nreasoning_effort = "low"\n',
            encoding="utf-8",
        )
        settings = load_runtime_settings(toml_file)
        assert settings.llm_reasoning_effort == "low"

        monkeypatch.setenv("LLM_REASONING_EFFORT", "medium")
        settings_env = load_runtime_settings(toml_file)
        assert settings_env.llm_reasoning_effort == "medium"

        provider = build_llm_provider(
            ApplicationPolicy(allow_private_llm_url=True, ru_cloud_only=False),
            settings_env,
            provider_mode="openai_compat",
        )
        assert isinstance(provider, OpenAICompatibleLLMProvider)
        assert provider.generate_chat_reply("Есть ли Python?", []) == "ok"
        assert captured[-1]["reasoning_effort"] == "medium"

        provider_default = OpenAICompatibleLLMProvider(
            base_url=base_url,
            api_key="",
            model="gemini-test",
            allow_private_url=True,
            ru_cloud_only=False,
        )
        assert provider_default.generate_chat_reply("Есть ли Python?", []) == "ok"
        assert "reasoning_effort" not in captured[-1]
    finally:
        srv.shutdown()
        srv.server_close()
