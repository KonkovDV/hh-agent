"""Регрессионные оффлайн-тесты улучшений живой эксплуатации hh-agent v1.4.1."""

from __future__ import annotations

import http.client
import json
import socket
import threading
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

import hh_agent
from hh_agent.application.freshness import UnifiedProfileAuditor
from hh_agent.domain.errors import UnsafeUrlError
from hh_agent.domain.models import (
    ApplicationPolicy,
    CriterionEvaluation,
    EvidenceFact,
    ExecutionMode,
    FitBucket,
    JudgeReport,
    Vacancy,
    Verdict,
)
from hh_agent.infrastructure.llm_providers import LocalHeuristicLLMProvider
from hh_agent.infrastructure.loaders import load_candidate_profile
from hh_agent.interfaces import cli
from hh_agent.interfaces.mcp_bridge import StreamableHTTPBridge, read_mcp_token
from hh_agent.interfaces.mcp_http import create_mcp_http_server
from hh_agent.interfaces.mcp_server import _LIMITS_FALLBACK_MD, MCPToolRegistry
from hh_agent.interfaces.web_dashboard import create_web_dashboard_server
from hh_agent.safety.url_guard import ensure_safe_url

ROOT = Path(__file__).resolve().parents[1]


def test_url_guard_allows_docker_host_alias_only_with_private_dns_check(monkeypatch: pytest.MonkeyPatch) -> None:
    # Без allow_private=True host.docker.internal строго запрещён
    with pytest.raises(UnsafeUrlError):
        ensure_safe_url("http://host.docker.internal:11434/v1", require_https=True, allow_private=False, ru_cloud_only=True)

    # Любые другие *.internal (включая metadata.google.internal) запрещены всегда
    for bad in ("http://metadata.google.internal/v1", "http://evil.internal:11434/v1"):
        with pytest.raises(UnsafeUrlError):
            ensure_safe_url(bad, require_https=False, allow_private=True, ru_cloud_only=True, resolve_dns=False)

    # При частном DNS-резолве host.docker.internal разрешён даже при ru_cloud_only=True
    def _fake_private(host: str, port: int, type: int = 0) -> list[Any]:  # noqa: A002
        _ = (host, port, type)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.168.65.254", 11434))]

    monkeypatch.setattr(socket, "getaddrinfo", _fake_private)
    assert (
        ensure_safe_url(
            "http://host.docker.internal:11434/v1",
            require_https=False,
            allow_private=True,
            ru_cloud_only=True,
            resolve_dns=True,
        )
        == "http://host.docker.internal:11434/v1"
    )

    # Если DNS вдруг вернул публичный или link-local адрес — fail-closed
    for bad_ip in ("169.254.169.254", "8.8.8.8"):
        def _fake_bad(host: str, port: int, type: int = 0, _ip: str = bad_ip) -> list[Any]:  # noqa: A002
            _ = (host, port, type)
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (_ip, 11434))]

        monkeypatch.setattr(socket, "getaddrinfo", _fake_bad)
        with pytest.raises(UnsafeUrlError):
            ensure_safe_url(
                "http://host.docker.internal:11434/v1",
                require_https=False,
                allow_private=True,
                ru_cloud_only=True,
                resolve_dns=True,
            )


def test_auditor_stack_parens_missing_salary_and_metric_conflict() -> None:
    profile = load_candidate_profile(ROOT / "data" / "fixtures" / "candidate_profile.example.json")
    ref_now = datetime(2026, 12, 27, 12, 0, tzinfo=UTC)

    stack_slot = replace(
        profile.resume_slots[0],
        title="Инженер-программист (Python, C++, ROS 2)",
        desired_salary_rub=None,
        updated_at=ref_now,
    )
    bad_title_slot = replace(
        profile.resume_slots[1],
        title="Разработчик / Аналитик / Тимлид",
        visible_to_all=False,
        updated_at=ref_now,
    )
    f1 = EvidenceFact(
        fact_id="f_lc_1",
        experience_variant_id="exp_backend_py",
        category="algorithms",
        exact_claim="Решил 1 200 задач на LeetCode.",
        personal_role="Практика алгоритмов.",
    )
    f2 = EvidenceFact(
        fact_id="f_lc_2",
        experience_variant_id="exp_backend_py",
        category="algorithms",
        exact_claim="Портфолио включает LeetCode: 2 500 задач.",
        personal_role="Обновлённый счётчик.",
    )
    mut = replace(profile, resume_slots=(stack_slot, bad_title_slot), evidence_facts=(f1, f2))
    findings = UnifiedProfileAuditor().audit(mut, now=ref_now)
    by_code = {(f.code, f.target_id) for f in findings}

    # Скобки со стеком НЕ должны давать ложный MULTI_ROLE_TITLE
    assert ("MULTI_ROLE_TITLE", stack_slot.resume_id) not in by_code
    assert ("MULTI_ROLE_TITLE", bad_title_slot.resume_id) in by_code
    assert ("MISSING_DESIRED_SALARY", stack_slot.resume_id) in by_code
    assert ("CROSS_SLOT_METRIC_CONFLICT", "leetcode") in by_code


def test_cover_letter_uses_placeholder_signature_for_zero_pii_profiles() -> None:
    profile = load_candidate_profile(ROOT / "data" / "fixtures" / "candidate_profile.example.json")
    anon_profile = replace(profile, full_name="Кандидат")
    empty_profile = replace(profile, full_name="  ")
    slot = anon_profile.resume_slots[0]
    vac = Vacancy(
        vacancy_id="vac_sig_1",
        employer_id="emp_sig_1",
        employer_name="ПримерТех",
        title="Python-разработчик",
        area="Москва",
        work_format="remote",
        professional_role="Программист, разработчик",
        key_skills=("Python",),
        description="Разработка backend-сервисов на Python.",
        published_at=datetime(2026, 12, 27, 10, 0, tzinfo=UTC),
    )
    report = JudgeReport(
        vacancy_id=vac.vacancy_id,
        resume_id=slot.resume_id,
        deterministic_score=0.85,
        mandatory_pass_ratio=1.0,
        cutoff_failed=False,
        bucket=FitBucket.STRONG_FIT,
        rubric_warnings=[],
        summary_50_words="Strong Python fit.",
        proactive_chat_gaps=[],
        evaluations=[
            CriterionEvaluation(
                criterion_id="c1",
                criterion_text="Python",
                is_mandatory=True,
                is_cutoff=False,
                verdict=Verdict.YES,
                source="resume",
                cited_fact_ids=(anon_profile.evidence_facts[0].fact_id,),
                verbatim_quote=anon_profile.evidence_facts[0].exact_claim,
                reasoning="ok",
            )
        ],
    )
    llm = LocalHeuristicLLMProvider()
    for p in (anon_profile, empty_profile):
        for style in ("direct_tech_bullets", "concise_star", "osint_problem_fit"):
            text = llm.generate_cover_letter(vac, slot, report, list(p.evidence_facts), p, letter_style=style, osint_hint="рост команды")
            assert "[Ваше имя]." in text
            assert " Кандидат." not in text


@pytest.mark.parametrize(("dashboard", "path"), [(True, "/api/express"), (True, "/mcp"), (False, "/mcp")])
def test_rejected_post_does_not_break_next_request(tmp_path: Path, dashboard: bool, path: str) -> None:
    profile = load_candidate_profile(ROOT / "data" / "fixtures" / "candidate_profile.example.json")
    policy = ApplicationPolicy()
    if dashboard:
        server, _ = create_web_dashboard_server(
            policy=policy, profile=profile, db_path=tmp_path / "web.db", review_dir=tmp_path / "review",
            host="127.0.0.1", port=0, enable_mcp=True, auth_token="test",
        )
    else:
        server = create_mcp_http_server(
            MCPToolRegistry(policy=policy, profile=profile), host="127.0.0.1", port=0, auth_token="test",
        )
    thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
    thread.start()
    client = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=5)
    try:
        client.request("POST", path, body=b"{}")
        response = client.getresponse()
        response.read()
        assert response.status == 401
        client.request("GET", "/health")
        health = client.getresponse()
        health.read()
        assert health.status == 200
        assert response.will_close and not health.will_close
    finally:
        client.close()
        server.shutdown()
        server.server_close()
        thread.join()


def test_mcp_bridge_reads_env_and_recovers_session_on_404(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("HH_AGENT_MCP_TOKEN", raising=False)
    env_file = tmp_path / ".env"
    env_file.write_text('HH_AGENT_MCP_TOKEN="bridge_secret_v1"\n', encoding="utf-8")
    assert read_mcp_token(env_file) == "bridge_secret_v1"

    profile = load_candidate_profile(ROOT / "data" / "fixtures" / "candidate_profile.example.json")
    registry = MCPToolRegistry(policy=ApplicationPolicy(), profile=profile)
    srv = create_mcp_http_server(registry, host="127.0.0.1", port=0, auth_token="bridge_secret_v1")
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        bridge = StreamableHTTPBridge(f"http://127.0.0.1:{port}/mcp", env_file)
        init_resp = bridge.forward(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2025-11-25"},
            }
        )
        assert init_resp is not None and init_resp["result"]["serverInfo"]["version"] == hh_agent.__version__
        old_sid = bridge.session_id
        assert old_sid

        # Внешний DELETE /mcp имитирует потерю сессии после рестарта контейнера
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            conn.request("DELETE", "/mcp", headers={"Authorization": "Bearer bridge_secret_v1", "Mcp-Session-Id": old_sid})
            assert conn.getresponse().status == 204
        finally:
            conn.close()

        # Мост обязан сам переинициализироваться и выполнить запрос
        ping_resp = bridge.forward({"jsonrpc": "2.0", "id": 2, "method": "ping"})
        assert ping_resp is not None and "result" in ping_resp
        assert bridge.session_id and bridge.session_id != old_sid
        bridge.close()
    finally:
        srv.shutdown()
        srv.server_close()


def test_web_review_items_include_employer_name_and_cli_antigravity_live(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    profile = load_candidate_profile(ROOT / "data" / "fixtures" / "candidate_profile.example.json")
    web_srv, _ = create_web_dashboard_server(
        policy=ApplicationPolicy(mode=ExecutionMode.APPROVAL, min_tier1_score=0.1, consider_threshold=0.1, strong_fit_threshold=0.2),
        profile=profile,
        db_path=tmp_path / "rev_emp.db",
        review_dir=tmp_path / "rev_dir",
        host="127.0.0.1",
        port=0,
    )
    t = threading.Thread(target=web_srv.serve_forever, daemon=True)
    t.start()
    try:
        port = web_srv.server_address[1]
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        try:
            conn.request("GET", "/")
            html = conn.getresponse().read().decode("utf-8")
            import re

            csrf = re.search(r'<meta name="hh-csrf" content="([0-9a-f]+)">', html)
            assert csrf is not None
            conn.request("POST", "/api/demo/seed", body=b"{}", headers={"X-HH-Agent-CSRF": csrf.group(1), "Content-Type": "application/json"})
            seed_resp = conn.getresponse()
            seed_resp.read()
            assert seed_resp.status == 200
            conn.request("GET", "/api/state")
            st_resp = conn.getresponse()
            assert st_resp.status == 200
            state = json.loads(st_resp.read().decode("utf-8"))
            assert state["version"] == hh_agent.__version__
            assert state["review_items"], "expected seeded review_items"
            assert all(it.get("employer_name") for it in state["review_items"])
        finally:
            conn.close()
    finally:
        web_srv.shutdown()
        web_srv.server_close()

    assert cli.main(["mcp-config", "--client", "antigravity-live", "--port", "8787"]) == 0
    cfg = json.loads(capsys.readouterr().out)
    entry = cfg["mcpServers"]["hh-agent"]
    assert entry["command"] == "hh-agent"
    assert entry["args"] == ["mcp-bridge"]
    assert entry["env"]["HH_AGENT_MCP_URL"] == "http://127.0.0.1:8787/mcp"


def test_mcp_limits_fallback_and_docker_extra_hosts() -> None:
    assert "Все 28 инструментов" in _LIMITS_FALLBACK_MD
    compose = (ROOT / "deploy" / "docker-compose.yml").read_text(encoding="utf-8")
    assert "host.docker.internal:host-gateway" in compose
