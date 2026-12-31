"""Глубокие регрессионные оффлайн-тесты усиления hh-agent v1.4.1."""

from __future__ import annotations

import http.client
import importlib.util
import io
import json
import re
import socket
import sys
import threading
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

import hh_agent
from hh_agent.application.cover_letter import AntiSlopLinter, CoverLetterGenerator
from hh_agent.application.filters import Tier0Filter
from hh_agent.application.mirror_judge import MirrorHHJudge
from hh_agent.application.pipeline import ApplicationPipeline
from hh_agent.application.scoring import ResumeSlotSelector, Tier1HybridScorer
from hh_agent.domain.errors import IllegalStateTransitionError, UnsafeUrlError
from hh_agent.domain.models import ApplicationPolicy, ApplicationState, ExecutionMode
from hh_agent.infrastructure.llm_providers import LocalHeuristicLLMProvider
from hh_agent.infrastructure.loaders import load_candidate_profile, load_vacancies
from hh_agent.infrastructure.storage_sqlite import SQLiteStateRepository
from hh_agent.infrastructure.submitter_hitl import HITLAssistedSubmitter
from hh_agent.interfaces import cli
from hh_agent.interfaces.mcp_bridge import read_mcp_token, serve_stdio_bridge
from hh_agent.interfaces.mcp_http import create_mcp_http_server
from hh_agent.interfaces.mcp_server import MCPToolRegistry
from hh_agent.interfaces.web_dashboard import create_web_dashboard_server
from hh_agent.safety.url_guard import ensure_safe_url, sanitize_external_action_url

ROOT = Path(__file__).resolve().parents[1]


def _make_pipeline(repo: SQLiteStateRepository, review_dir: Path, policy: ApplicationPolicy) -> ApplicationPipeline:
    llm = LocalHeuristicLLMProvider()
    return ApplicationPipeline(
        policy=policy,
        repository=repo,
        submitter=HITLAssistedSubmitter(review_dir),
        tier0_filter=Tier0Filter(policy),
        tier1_scorer=Tier1HybridScorer(),
        slot_selector=ResumeSlotSelector(policy.dilution_penalty_weight),
        judge=MirrorHHJudge(llm, policy),
        cover_letter_gen=CoverLetterGenerator(llm, AntiSlopLinter(policy)),
    )


def test_url_guard_trailing_dot_ipv6_and_sanitize_external_url(monkeypatch: pytest.MonkeyPatch) -> None:
    # Замыкающая точка FQDN не должна обходить блокировки metadata.google.internal / localhost / *.internal
    for bad, allow_priv in (
        ("http://metadata.google.internal./latest/meta-data", True),
        ("http://evil.internal./v1", True),
        ("http://localhost./v1", False),
        ("http://[::ffff:127.0.0.1]/v1", False),
        ("http://169.254.169.254/latest", True),
    ):
        with pytest.raises(UnsafeUrlError):
            ensure_safe_url(bad, require_https=False, allow_private=allow_priv, ru_cloud_only=True, resolve_dns=False)

    def _fake_private(host: str, port: int, type: int = 0) -> list[Any]:  # noqa: A002
        _ = (host, port, type)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.168.65.254", 11434))]

    monkeypatch.setattr(socket, "getaddrinfo", _fake_private)
    assert (
        ensure_safe_url(
            "http://host.docker.internal.:11434/v1",
            require_https=False,
            allow_private=True,
            ru_cloud_only=True,
            resolve_dns=True,
        )
        == "http://host.docker.internal.:11434/v1"
    )

    assert sanitize_external_action_url("https://example.org/apply") == "https://example.org/apply"
    assert sanitize_external_action_url("http://example.org/apply") is None
    assert sanitize_external_action_url("https://127.0.0.1/admin") is None
    assert sanitize_external_action_url(None) is None


def test_mcp_bridge_stdio_framing_bom_token_reload_and_error_handling(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("HH_AGENT_MCP_TOKEN", raising=False)
    env_file = tmp_path / ".env"
    env_file.write_bytes(b"\xef\xbb\xbfexport HH_AGENT_MCP_TOKEN='old_tok'\n")
    assert read_mcp_token(env_file) == "old_tok"

    profile = load_candidate_profile(ROOT / "data" / "fixtures" / "candidate_profile.example.json")
    srv = create_mcp_http_server(MCPToolRegistry(policy=ApplicationPolicy(), profile=profile), host="127.0.0.1", port=0, auth_token="fresh_tok")
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        # Имитируем ротацию токена в .env перед первым запросом
        env_file.write_bytes(b"\xef\xbb\xbfHH_AGENT_MCP_TOKEN=fresh_tok\n")

        init_req = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-11-25"}}).encode()
        notif_req = json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}).encode()
        batch_req = b'[{"jsonrpc":"2.0","id":2,"method":"ping"}]'
        lsp_ping = json.dumps({"jsonrpc": "2.0", "id": 3, "method": "ping"}).encode()
        raw_in = (
            init_req + b"\n"
            + notif_req + b"\n"
            + batch_req + b"\n"
            + f"Content-Length: {len(lsp_ping)}\r\n\r\n".encode("ascii") + lsp_ping
        )
        out_buf = io.BytesIO()
        assert serve_stdio_bridge(mcp_url=f"http://127.0.0.1:{port}/mcp", env_file=env_file, stdin=io.BytesIO(raw_in), stdout=out_buf) == 0
        out_bytes = out_buf.getvalue()
        assert f'"version": "{hh_agent.__version__}"'.encode("ascii") in out_bytes
        assert b"-32600" in out_bytes
        assert b"Content-Length: " in out_bytes
        assert b"fresh_tok" not in out_bytes
    finally:
        srv.shutdown()
        srv.server_close()

    # Недоступный эндпоинт -> корректная JSON-RPC ошибка -32002 вместо падения
    dead_out = io.BytesIO()
    dead_in = io.BytesIO(json.dumps({"jsonrpc": "2.0", "id": 9, "method": "ping"}).encode() + b"\n")
    assert serve_stdio_bridge(mcp_url="http://127.0.0.1:1/mcp", env_file=None, stdin=dead_in, stdout=dead_out) == 0
    assert json.loads(dead_out.getvalue().decode("utf-8"))["error"]["code"] == -32002


def test_redraft_awaiting_pipeline_and_fail_closed_states(tmp_path: Path) -> None:
    policy = ApplicationPolicy(mode=ExecutionMode.APPROVAL, min_tier1_score=0.1, consider_threshold=0.1, strong_fit_threshold=0.2)
    profile = replace(load_candidate_profile(ROOT / "data" / "fixtures" / "candidate_profile.example.json"), full_name="Кандидат")
    vac = load_vacancies(ROOT / "data" / "fixtures" / "sample_vacancies_osint.json")[3]
    ref_now = datetime(2026, 12, 27, 12, 0, tzinfo=UTC)

    with SQLiteStateRepository(tmp_path / "redraft.db") as repo:
        pipe = _make_pipeline(repo, tmp_path / "rev_rd", policy)
        res = pipe.process_vacancy(vac, profile, now=ref_now)
        assert res.state is ApplicationState.AWAITING_APPROVAL

        # Имитируем старый черновик от предыдущей версии
        old = repo.get_application(vac.vacancy_id)
        assert old is not None
        old.cover_letter = "Старый черновик. Кандидат."
        repo.save_application(old)

        updated = pipe.redraft_awaiting(vac, profile, now=ref_now)
        assert updated.state is ApplicationState.AWAITING_APPROVAL
        assert updated.cover_letter is not None and "[Ваше имя]." in updated.cover_letter
        assert " Кандидат." not in updated.cover_letter
        assert repo.count_submitted_since(datetime(2026, 12, 27, 0, 0, tzinfo=UTC)) == 0
        assert any(ev["reason"] == "DRAFT_REGENERATED" for ev in repo.list_events(vac.vacancy_id))
        ok_chain, _, _ = repo.verify_audit_chain()
        ok_cons, mismatches = repo.verify_state_event_consistency()
        assert ok_chain is True and ok_cons is True and mismatches == []

        # После одобрения (APPROVED) перегенерация обязана падать fail-closed
        pipe.approve_draft(vac.vacancy_id, now=ref_now)
        with pytest.raises(IllegalStateTransitionError):
            pipe.redraft_awaiting(vac, profile, now=ref_now)


def test_web_and_cli_redraft_endpoints(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_path)
    db_path = tmp_path / "web_rd.db"
    rev_dir = tmp_path / "rev_web_rd"
    profile_path = tmp_path / "prof.json"
    raw_prof = json.loads((ROOT / "data" / "fixtures" / "candidate_profile.example.json").read_text(encoding="utf-8"))
    raw_prof["full_name"] = "Кандидат"
    profile_path.write_text(json.dumps(raw_prof, ensure_ascii=False), encoding="utf-8")
    profile = load_candidate_profile(profile_path)

    srv, _ = create_web_dashboard_server(
        policy=ApplicationPolicy(mode=ExecutionMode.APPROVAL, min_tier1_score=0.1, consider_threshold=0.1, strong_fit_threshold=0.2),
        profile=profile,
        db_path=db_path,
        review_dir=rev_dir,
        host="127.0.0.1",
        port=0,
    )
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        port = srv.server_address[1]
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        try:
            conn.request("GET", "/")
            html = conn.getresponse().read().decode("utf-8")
            csrf = re.search(r'<meta name="hh-csrf" content="([0-9a-f]+)">', html)
            assert csrf is not None
            hdrs = {"X-HH-Agent-CSRF": csrf.group(1), "Content-Type": "application/json"}
            conn.request("POST", "/api/demo/seed", body=b"{}", headers=hdrs)
            r_seed = conn.getresponse()
            r_seed.read()
            assert r_seed.status == 200
            conn.request("GET", "/api/state")
            st = json.loads(conn.getresponse().read().decode("utf-8"))
            awaiting = [it["vacancy_id"] for it in st["review_items"] if it["state"] == "AWAITING_APPROVAL"]
            assert awaiting, f"no AWAITING_APPROVAL items in {st['review_items']}"
            vid = awaiting[0]
            conn.request("POST", f"/api/applications/{vid}/redraft", body=b"{}", headers=hdrs)
            r_rd = conn.getresponse()
            body_rd = json.loads(r_rd.read().decode("utf-8"))
            assert r_rd.status == 200 and "[Ваше имя]." in body_rd["cover_letter"]
        finally:
            conn.close()
    finally:
        srv.shutdown()
        srv.server_close()

    assert (
        cli.main(
            [
                "redraft",
                "--all",
                "--policy",
                str(ROOT / "config" / "config.example.toml"),
                "--profile",
                str(profile_path),
                "--db",
                str(db_path),
                "--review-dir",
                str(rev_dir),
            ]
        )
        == 0
    )
    assert "Черновик обновлён:" in capsys.readouterr().out


def test_lint_claims_detects_stale_mcp_counts() -> None:
    spec = importlib.util.spec_from_file_location("repo_lint_claims_v141", ROOT / "scripts" / "lint_claims.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    assert mod.check_mcp_tool_count_sync() == []
