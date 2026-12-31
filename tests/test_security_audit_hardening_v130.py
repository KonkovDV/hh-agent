"""Регрессионные оффлайн-тесты закрытия внешнего аудита безопасности hh-agent v1.4.1."""

from __future__ import annotations

import http.client
import json
import re
import threading
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from pathlib import Path
from typing import Any

import pytest

import hh_agent
from hh_agent.application.cover_letter import AntiSlopLinter, CoverLetterGenerator
from hh_agent.application.filters import Tier0Filter
from hh_agent.application.mirror_judge import MirrorHHJudge
from hh_agent.application.pipeline import ApplicationPipeline
from hh_agent.application.scoring import ResumeSlotSelector, Tier1HybridScorer
from hh_agent.domain.errors import AlreadyRunningError, MandateError, RateLimitExceededError
from hh_agent.domain.models import (
    ApplicationDraft,
    ApplicationPolicy,
    ApplicationState,
    ExecutionMode,
    LintResult,
    Vacancy,
)
from hh_agent.infrastructure.hh_api_adapter import (
    TokenBucketRateLimiter,
    TokenData,
    TokenStore,
    _parse_retry_after,
    strip_hh_html,
)
from hh_agent.infrastructure.llm_providers import LocalHeuristicLLMProvider
from hh_agent.infrastructure.loaders import load_candidate_profile, load_policy, load_vacancies
from hh_agent.infrastructure.notifiers import TelegramInteractiveBot, TelegramNotifier
from hh_agent.infrastructure.storage_sqlite import SQLiteStateRepository
from hh_agent.infrastructure.submitter_hitl import HITLAssistedSubmitter
from hh_agent.interfaces.mcp_http import create_mcp_http_server
from hh_agent.interfaces.mcp_server import MCPToolRegistry
from hh_agent.interfaces.web_dashboard import create_web_dashboard_server
from hh_agent.safety.notary import NotaryOutcome, NotaryViolation, verify_application_package

ROOT = Path(__file__).resolve().parents[1]


def _raw_http(
    port: int,
    method: str,
    path: str,
    *,
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, str], str]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        hdrs = dict(headers or {})
        if body is not None:
            hdrs.setdefault("Content-Type", "application/json")
        # Send exact Host header without automatic port override when provided
        put_host = "Host" in hdrs
        conn.putrequest(method, path, skip_host=put_host)
        for k, v in hdrs.items():
            conn.putheader(k, v.encode("latin-1") if k == "Authorization" and not v.isascii() else v)
        if body is not None:
            conn.putheader("Content-Length", str(len(body)))
        conn.endheaders(body)
        resp = conn.getresponse()
        raw = resp.read().decode("utf-8", errors="replace")
        return resp.status, {k.lower(): v for k, v in resp.getheaders()}, raw
    finally:
        conn.close()


def _make_pipeline(
    repo: SQLiteStateRepository,
    review_dir: Path,
    policy: ApplicationPolicy,
    **kwargs: Any,
) -> ApplicationPipeline:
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
        **kwargs,
    )


def test_dns_rebinding_host_validation_blocks_evil_host_on_web_and_mcp(tmp_path: Path) -> None:
    profile = load_candidate_profile(ROOT / "data" / "fixtures" / "candidate_profile.example.json")
    registry = MCPToolRegistry(policy=ApplicationPolicy(), profile=profile)
    mcp_srv = create_mcp_http_server(
        registry,
        host="127.0.0.1",
        port=0,
        allowed_hosts=("docker.local",),
    )
    web_srv, _ = create_web_dashboard_server(
        policy=ApplicationPolicy(),
        profile=profile,
        db_path=tmp_path / "host.db",
        review_dir=tmp_path / "rev_host",
        host="127.0.0.1",
        port=0,
        enable_mcp=True,
        allowed_hosts=("docker.local",),
    )
    t1 = threading.Thread(target=mcp_srv.serve_forever, daemon=True)
    t2 = threading.Thread(target=web_srv.serve_forever, daemon=True)
    t1.start()
    t2.start()
    try:
        for port in (mcp_srv.server_address[1], web_srv.server_address[1]):
            st_evil, _, _ = _raw_http(port, "GET", "/health", headers={"Host": "evil.com"})
            assert st_evil == 421
            st_at, _, _ = _raw_http(port, "GET", "/health", headers={"Host": "user@127.0.0.1"})
            assert st_at == 421
            st_post_evil, _, _ = _raw_http(port, "POST", "/mcp", body=b"{}", headers={"Host": "evil.com"})
            assert st_post_evil == 421
            st_del_evil, _, _ = _raw_http(port, "DELETE", "/mcp", headers={"Host": "evil.com"})
            assert st_del_evil == 421
            st_ok, _, body_ok = _raw_http(port, "GET", "/health", headers={"Host": f"127.0.0.1:{port}"})
            assert st_ok == 200
            assert "db_path" not in json.loads(body_ok)
            st_allow, _, _ = _raw_http(port, "GET", "/health", headers={"Host": "docker.local:8787"})
            assert st_allow == 200
    finally:
        mcp_srv.shutdown()
        mcp_srv.server_close()
        web_srv.shutdown()
        web_srv.server_close()


def test_non_ascii_bearer_and_csrf_headers_fail_closed_without_type_error(tmp_path: Path) -> None:
    profile = load_candidate_profile(ROOT / "data" / "fixtures" / "candidate_profile.example.json")
    registry = MCPToolRegistry(policy=ApplicationPolicy(), profile=profile)
    mcp_srv = create_mcp_http_server(registry, host="127.0.0.1", port=0, auth_token="ascii_secret")
    web_srv, _ = create_web_dashboard_server(
        policy=ApplicationPolicy(),
        profile=profile,
        db_path=tmp_path / "na.db",
        review_dir=tmp_path / "rev_na",
        host="127.0.0.1",
        port=0,
        enable_mcp=True,
        auth_token="ascii_secret",
    )
    t1 = threading.Thread(target=mcp_srv.serve_forever, daemon=True)
    t2 = threading.Thread(target=web_srv.serve_forever, daemon=True)
    t1.start()
    t2.start()
    try:
        # Non-ASCII Bearer sent as raw latin-1 bytes -> must return 401, never crash
        for port, path in ((mcp_srv.server_address[1], "/mcp"), (web_srv.server_address[1], "/api/state")):
            method = "POST" if path == "/mcp" else "GET"
            st, _, _ = _raw_http(port, method, path, body=(b"{}" if method == "POST" else None), headers={"Authorization": "Bearer tóken"})
            assert st == 401

        st_csrf, _, _ = _raw_http(
            web_srv.server_address[1],
            "POST",
            "/api/career-gap",
            body=b"{}",
            headers={"Authorization": "Bearer ascii_secret", "X-HH-Agent-CSRF": "токен".encode().decode("latin-1")},
        )
        assert st_csrf == 403
    finally:
        mcp_srv.shutdown()
        mcp_srv.server_close()
        web_srv.shutdown()
        web_srv.server_close()


def test_mcp_http_spec_2025_11_25_405_session_404_and_no_batches(tmp_path: Path) -> None:
    profile = load_candidate_profile(ROOT / "data" / "fixtures" / "candidate_profile.example.json")
    registry = MCPToolRegistry(policy=ApplicationPolicy(), profile=profile)
    mcp_srv = create_mcp_http_server(registry, host="127.0.0.1", port=0)
    web_srv, _ = create_web_dashboard_server(
        policy=ApplicationPolicy(),
        profile=profile,
        db_path=tmp_path / "mcp_spec.db",
        review_dir=tmp_path / "rev_spec",
        host="127.0.0.1",
        port=0,
        enable_mcp=True,
    )
    t1 = threading.Thread(target=mcp_srv.serve_forever, daemon=True)
    t2 = threading.Thread(target=web_srv.serve_forever, daemon=True)
    t1.start()
    t2.start()
    try:
        for port in (mcp_srv.server_address[1], web_srv.server_address[1]):
            st_get, hdrs_get, _ = _raw_http(port, "GET", "/mcp")
            assert st_get == 405
            assert "POST" in hdrs_get.get("allow", "")

            st_batch, _, body_batch = _raw_http(port, "POST", "/mcp", body=b'[{"jsonrpc":"2.0","id":1,"method":"ping"}]')
            assert st_batch == 400
            assert json.loads(body_batch)["error"]["code"] == -32600

            st_no_sid, _, body_no_sid = _raw_http(
                port,
                "POST",
                "/mcp",
                body=b'{"jsonrpc":"2.0","id":1,"method":"ping"}',
            )
            assert st_no_sid == 404
            assert json.loads(body_no_sid)["error"]["code"] == -32001

            st_del_no_sid, _, _ = _raw_http(port, "DELETE", "/mcp")
            assert st_del_no_sid == 404

            st_bad_sid, _, _ = _raw_http(
                port,
                "POST",
                "/mcp",
                body=b'{"jsonrpc":"2.0","id":1,"method":"ping"}',
                headers={"Mcp-Session-Id": "deadbeef"},
            )
            assert st_bad_sid == 404

            st_init, hdrs_init, body_init = _raw_http(
                port,
                "POST",
                "/mcp",
                body=b'{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-11-25"}}',
            )
            assert st_init == 200
            assert json.loads(body_init)["result"]["serverInfo"]["version"] == hh_agent.__version__
            sid = hdrs_init["mcp-session-id"]

            st_missing_after_init, _, body_missing_after_init = _raw_http(
                port,
                "POST",
                "/mcp",
                body=b'{"jsonrpc":"2.0","id":20,"method":"ping"}',
            )
            assert st_missing_after_init == 404
            assert json.loads(body_missing_after_init)["error"]["code"] == -32001

            st_ping, _, _ = _raw_http(
                port,
                "POST",
                "/mcp",
                body=b'{"jsonrpc":"2.0","id":2,"method":"ping"}',
                headers={"Mcp-Session-Id": sid},
            )
            assert st_ping == 200

            st_del, _, _ = _raw_http(port, "DELETE", "/mcp", headers={"Mcp-Session-Id": sid})
            assert st_del == 204

            st_reuse, _, _ = _raw_http(
                port,
                "POST",
                "/mcp",
                body=b'{"jsonrpc":"2.0","id":3,"method":"ping"}',
                headers={"Mcp-Session-Id": sid},
            )
            assert st_reuse == 404
    finally:
        mcp_srv.shutdown()
        mcp_srv.server_close()
        web_srv.shutdown()
        web_srv.server_close()


def test_mandatory_mandate_fail_closed_and_two_step_approve_confirm_sent(tmp_path: Path) -> None:
    policy = load_policy(ROOT / "config" / "policy.example.json")
    profile = load_candidate_profile(ROOT / "data" / "fixtures" / "candidate_profile.example.json")
    vacancies = load_vacancies(ROOT / "data" / "fixtures" / "sample_vacancies.json")
    ref_now = datetime(2026, 12, 26, 15, 0, tzinfo=UTC)

    with SQLiteStateRepository(tmp_path / "mandate_fail.db") as repo:
        no_auth_pipe = _make_pipeline(repo, tmp_path / "rmf", policy, mandate_authority=None)
        no_auth_pipe.run_batch(vacancies, profile, now=ref_now)
        with pytest.raises(MandateError) as exc1:
            no_auth_pipe.approve_draft("vac_001", now=ref_now)
        assert exc1.value.code == "MANDATE_AUTHORITY_MISSING"
        with pytest.raises(MandateError) as exc2:
            no_auth_pipe.approve_and_submit("vac_001", now=ref_now)
        assert exc2.value.code == "MANDATE_AUTHORITY_MISSING"

    with SQLiteStateRepository(tmp_path / "two_step.db") as repo:
        pipe = _make_pipeline(repo, tmp_path / "rts", policy)
        pipe.run_batch(vacancies, profile, now=ref_now)
        approved = pipe.approve_draft("vac_001", now=ref_now)
        assert approved.state is ApplicationState.APPROVED
        # Шаг 1 НЕ списывает суточную квоту
        assert repo.count_submitted_since(datetime(2026, 12, 26, 0, 0, tzinfo=UTC)) == 0
        # Мандат реально погашен и записан в state_events
        events = repo.list_events("vac_001")
        assert any(
            ev["to_state"] == ApplicationState.APPROVED.value
            and json.loads(ev["metadata_json"]).get("mandate_id")
            for ev in events
        )
        # Шаг 2 фиксирует фактическую отправку и списывает квоту
        submitted = pipe.confirm_submitted("vac_001", now=ref_now + timedelta(minutes=2))
        assert submitted.state is ApplicationState.SUBMITTED
        assert repo.count_submitted_since(datetime(2026, 12, 26, 0, 0, tzinfo=UTC)) == 1

    # Проверка двухшагового потока в Web API
    web_srv, _ = create_web_dashboard_server(
        policy=ApplicationPolicy(mode=ExecutionMode.APPROVAL, min_tier1_score=0.1, consider_threshold=0.1, strong_fit_threshold=0.2),
        profile=profile,
        db_path=tmp_path / "web2step.db",
        review_dir=tmp_path / "rw2",
        host="127.0.0.1",
        port=0,
    )
    t = threading.Thread(target=web_srv.serve_forever, daemon=True)
    t.start()
    try:
        port = web_srv.server_address[1]
        _, _, html_body = _raw_http(port, "GET", "/")
        m_csrf = re.search(r'<meta name="hh-csrf" content="([0-9a-f]+)">', html_body)
        assert m_csrf is not None
        hdrs = {"X-HH-Agent-CSRF": m_csrf.group(1)}
        st_s, _, _ = _raw_http(port, "POST", "/api/demo/seed", body=b"{}", headers=hdrs)
        assert st_s == 200
        _, _, st_body = _raw_http(port, "GET", "/api/state")
        item = next(it for it in json.loads(st_body)["review_items"] if it["state"] == "AWAITING_APPROVAL")
        vid = item["vacancy_id"]
        data = json.dumps({"approve_only": True, "revision": item["review"]["revision"]}).encode()
        st_a1, _, b_a1 = _raw_http(port, "POST", f"/api/applications/{vid}/approve", body=data, headers=hdrs)
        assert st_a1 == 200 and json.loads(b_a1)["state"] == "APPROVED"
        receipt = json.dumps({"approval_revision": json.loads(b_a1)["approval_revision"]}).encode()
        st_a2, _, b_a2 = _raw_http(port, "POST", f"/api/applications/{vid}/confirm-sent", body=receipt, headers=hdrs)
        assert st_a2 == 200 and json.loads(b_a2)["state"] == "SUBMITTED"
    finally:
        web_srv.shutdown()
        web_srv.server_close()


def test_notary_catches_unknown_vacancy_and_unknown_cited_facts() -> None:
    profile = load_candidate_profile(ROOT / "data" / "fixtures" / "candidate_profile.example.json")
    vacs = load_vacancies(ROOT / "data" / "fixtures" / "sample_vacancies_osint.json")
    target = vacs[3]
    good_lint = LintResult(passed=True, issues=[], ai_slop_hits=[], jd_overlap_ratio=0.1, ungrounded_skills=[], char_count=320)

    orphan_draft = ApplicationDraft(
        vacancy_id="vac_missing_outside_pkg",
        resume_id="res_python_backend",
        cover_letter="A" * 320,
        lint_result=good_lint,
        cited_fact_ids=[profile.evidence_facts[0].fact_id],
        proactive_chat_qa=[],
    )
    rep_orphan = verify_application_package([target], ApplicationPolicy(), drafts=[orphan_draft], profile=profile)
    assert rep_orphan.outcome is NotaryOutcome.FAILED
    assert "UNKNOWN_VACANCY_IN_PACKAGE" in {v.code for v in rep_orphan.violations}

    bad_fact_draft = ApplicationDraft(
        vacancy_id=target.vacancy_id,
        resume_id="res_python_backend",
        cover_letter="A" * 320,
        lint_result=good_lint,
        cited_fact_ids=["fact_does_not_exist"],
        proactive_chat_qa=[],
    )
    adv = NotaryViolation("ADVISORY_TEST", "error", target.vacancy_id, "advisory", "none", advisory=True)
    rep_off = verify_application_package([target], ApplicationPolicy(), drafts=[bad_fact_draft], profile=profile)
    rep_on = verify_application_package([target], ApplicationPolicy(), drafts=[bad_fact_draft], profile=profile, advisory_notes=[adv])
    assert rep_off.outcome is NotaryOutcome.FAILED
    assert "UNKNOWN_CITED_FACT" in {v.code for v in rep_off.violations}
    assert rep_off.outcome == rep_on.outcome and rep_off.passed == rep_on.passed


def test_telegram_from_user_group_guard_caption_parsing_and_poll_lock(tmp_path: Path) -> None:
    profile = load_candidate_profile(ROOT / "data" / "fixtures" / "candidate_profile.example.json")
    vacs = load_vacancies(ROOT / "data" / "fixtures" / "sample_vacancies_osint.json")
    captured_cb: list[str] = []

    def _fake_api(method: str, payload: dict[str, Any]) -> dict[str, Any]:
        if method == "sendMessage" and "reply_markup" in payload:
            captured_cb.append(payload["reply_markup"]["inline_keyboard"][0][0]["callback_data"])
            return {"ok": True, "result": {"message_id": 1}}
        if method == "getUpdates":
            nonce_data = captured_cb[-1]
            return {
                "ok": True,
                "result": [
                    {
                        "update_id": 1,
                        "callback_query": {
                            "id": "group_cb",
                            "data": nonce_data,
                            "from": {"id": 777},
                            "message": {"chat": {"id": 12345, "type": "group"}},
                        },
                    },
                    {
                        "update_id": 2,
                        "callback_query": {
                            "id": "stranger_cb",
                            "data": nonce_data,
                            "from": {"id": 888},
                            "message": {"chat": {"id": 12345, "type": "private"}},
                        },
                    },
                ],
            }
        return {"ok": True, "result": {}}

    notifier = TelegramNotifier("tok_secret", "12345", admin_user_id="777", api_caller=_fake_api)
    assert notifier.request_approval(vacs[3], 0.9, "Письмо") is False

    # _poll_lock защищает от параллельного getUpdates (409 Conflict)
    assert notifier._poll_lock.acquire(blocking=False) is True
    try:
        with pytest.raises(AlreadyRunningError):
            notifier.request_approval(vacs[3], 0.9, "Письмо")
    finally:
        notifier._poll_lock.release()

    bot = TelegramInteractiveBot(notifier)
    with SQLiteStateRepository(tmp_path / "tg_v130.db") as repo:
        pipe = _make_pipeline(repo, tmp_path / "tg_rev", ApplicationPolicy(mode=ExecutionMode.APPROVAL, min_tier1_score=0.1))
        # /approve в группе блокируется
        grp_reply = bot.handle_update(
            {"message": {"chat": {"id": 12345, "type": "group"}, "from": {"id": 777}, "text": "/approve vac_1"}},
            pipeline=pipe,
            repo=repo,
            profile=profile,
        )
        assert grp_reply is not None and "только в личном чате" in grp_reply

        # Пересылка фото-поста с caption парсится
        cap_reply = bot.handle_update(
            {
                "message": {
                    "chat": {"id": 12345, "type": "private"},
                    "from": {"id": 777},
                    "caption": "Senior Python Developer (FastAPI, PostgreSQL, Docker) в ТестБанк. Удаленка, 270-330к net.",
                }
            },
            pipeline=pipe,
            repo=repo,
            profile=profile,
        )
        assert cap_reply is not None and "Обработана:" in cap_reply


def test_hh_api_adapter_threadsafe_limiter_html_entities_retry_after_and_token_store(tmp_path: Path) -> None:
    assert strip_hh_html("<p>&lt;b&gt;bold&lt;/b&gt;</p>") == "<b>bold</b>"
    assert _parse_retry_after("5") == 5.0
    future_hdr = format_datetime(datetime.now(UTC) + timedelta(seconds=10), usegmt=True)
    parsed_date = _parse_retry_after(future_hdr)
    assert parsed_date is not None and 5.0 <= parsed_date <= 12.0

    limiter = TokenBucketRateLimiter(rps=50.0, burst=5, jitter_seconds=0.0)
    errors: list[Exception] = []

    def _worker() -> None:
        try:
            for _ in range(3):
                limiter.acquire()
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=_worker) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=5)
    assert not errors

    store = TokenStore(tmp_path / "tok.json")
    tok = TokenData(access_token="demo_access", refresh_token="demo_ref", expires_at=9999999999.0)
    store.save(tok)
    loaded = store.load()
    assert loaded == tok


def test_web_error_sanitization_and_fictitious_fixture_hygiene(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    profile = load_candidate_profile(ROOT / "data" / "fixtures" / "candidate_profile.example.json")
    web_srv, _ = create_web_dashboard_server(
        policy=ApplicationPolicy(),
        profile=profile,
        db_path=tmp_path / "err.db",
        review_dir=tmp_path / "rev_err",
        host="127.0.0.1",
        port=0,
    )
    t = threading.Thread(target=web_srv.serve_forever, daemon=True)
    t.start()
    try:
        port = web_srv.server_address[1]
        _, _, html_body = _raw_http(port, "GET", "/")
        m_csrf = re.search(r'<meta name="hh-csrf" content="([0-9a-f]+)">', html_body)
        assert m_csrf is not None

        def _boom(*args: Any, **kwargs: Any) -> Any:
            _ = (args, kwargs)
            raise RuntimeError("secret /var/db/internal.sql failure")

        monkeypatch.setattr("hh_agent.interfaces.web_dashboard.analyze_career_gap", _boom)
        st, _, raw = _raw_http(port, "POST", "/api/career-gap", body=b"{}", headers={"X-HH-Agent-CSRF": m_csrf.group(1)})
        assert st == 500
        assert json.loads(raw) == {"error": "Internal server error"}
        assert "/var/db/internal.sql" not in raw
    finally:
        web_srv.shutdown()
        web_srv.server_close()

    fixtures = sorted((ROOT / "data" / "fixtures").glob("*.json"))
    assert "sandbox_multidomain.json" in {fx.name for fx in fixtures}
    for fx in fixtures:
        low = json.dumps(json.loads(fx.read_text(encoding="utf-8")), ensure_ascii=False).casefold()
        for forbidden in ("фмба", "цсп", "fmba", "emp_csp", "сбер", "яндекс", "ozon", "т-банк"):
            assert forbidden not in low, f"{fx}: найдена запрещённая подстрока {forbidden!r}"

    dockerfile = (ROOT / "deploy" / "Dockerfile").read_text(encoding="utf-8")
    assert "FROM python:3.12-slim@sha256:" in dockerfile


def test_confirm_submitted_syncs_in_memory_daily_limiter_and_enforces_cap(tmp_path: Path) -> None:
    profile = load_candidate_profile(ROOT / "data" / "fixtures" / "candidate_profile.example.json")
    ref_now = datetime(2026, 12, 27, 12, 0, tzinfo=UTC)
    policy = ApplicationPolicy(
        mode=ExecutionMode.APPROVAL,
        min_tier1_score=0.1,
        consider_threshold=0.1,
        strong_fit_threshold=0.2,
        max_daily_applications=2,
        max_hourly_applications=10,
    )
    vacs = [
        Vacancy(
            vacancy_id=f"vac_lim_{i}",
            employer_id=f"emp_lim_{i}",
            employer_name=f"Компания Пример {i}",
            title="Python Backend Developer",
            area="Москва",
            work_format="remote",
            professional_role="Программист, разработчик",
            key_skills=["Python", "FastAPI", "PostgreSQL", "Docker"],
            description="Разработка backend-сервисов на Python, FastAPI, PostgreSQL и Docker.",
            published_at=ref_now - timedelta(hours=2),
        )
        for i in (1, 2, 3)
    ]

    with SQLiteStateRepository(tmp_path / "lim_sync.db") as repo:
        pipe = _make_pipeline(repo, tmp_path / "rlim", policy)
        pipe.run_batch(vacs, profile, now=ref_now)
        for v in vacs:
            approved = pipe.approve_draft(v.vacancy_id, now=ref_now)
            assert approved.state is ApplicationState.APPROVED
        assert pipe.daily_limiter.count(ref_now.timestamp()) == 0
        assert pipe.daily_limiter.remaining(ref_now.timestamp()) == 2

        s1 = pipe.confirm_submitted("vac_lim_1", now=ref_now + timedelta(minutes=1))
        assert s1.state is ApplicationState.SUBMITTED
        assert pipe.daily_limiter.count(ref_now.timestamp()) == 1
        assert pipe.daily_limiter.remaining(ref_now.timestamp()) == 1

        s2 = pipe.confirm_submitted("vac_lim_2", now=ref_now + timedelta(minutes=2))
        assert s2.state is ApplicationState.SUBMITTED
        assert pipe.daily_limiter.count(ref_now.timestamp()) == 2
        assert pipe.daily_limiter.remaining(ref_now.timestamp()) == 0
        assert pipe.daily_limiter.can_apply(ref_now.timestamp()) is False

        with pytest.raises(RateLimitExceededError):
            pipe.confirm_submitted("vac_lim_3", now=ref_now + timedelta(minutes=3))

    # Даже при пустой БД заполненный in-memory лимитер блокирует подтверждение fail-closed
    with SQLiteStateRepository(tmp_path / "lim_mem_only.db") as repo:
        pipe_mem = _make_pipeline(repo, tmp_path / "rlim2", policy)
        pipe_mem.run_batch(vacs[:1], profile, now=ref_now)
        pipe_mem.approve_draft("vac_lim_1", now=ref_now)
        pipe_mem.daily_limiter.record(ref_now.timestamp())
        pipe_mem.daily_limiter.record((ref_now + timedelta(seconds=10)).timestamp())
        with pytest.raises(RateLimitExceededError):
            pipe_mem.confirm_submitted("vac_lim_1", now=ref_now + timedelta(minutes=1))
