"""Тесты рабочего режима hh-agent v1.4.1 (runtime_config, api.hh.ru hydration, Telegram HITL, Web UI + MCP)."""

from __future__ import annotations

import json
import re
import threading
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from typing import Any

import pytest

import hh_agent
from hh_agent.application.cover_letter import AntiSlopLinter, CoverLetterGenerator
from hh_agent.application.filters import Tier0Filter
from hh_agent.application.mirror_judge import MirrorHHJudge
from hh_agent.application.pipeline import ApplicationPipeline
from hh_agent.application.scoring import ResumeSlotSelector, Tier1HybridScorer
from hh_agent.domain.errors import HumanInterventionRequired
from hh_agent.domain.models import (
    ApplicationPolicy,
    ApplicationState,
    ExecutionMode,
    SearchQuerySpec,
    VerificationLevel,
)
from hh_agent.infrastructure.hh_api_adapter import OfficialHHApiClient
from hh_agent.infrastructure.llm_providers import LocalHeuristicLLMProvider
from hh_agent.infrastructure.loaders import load_candidate_profile, load_json
from hh_agent.infrastructure.notifiers import TelegramInteractiveBot, TelegramNotifier
from hh_agent.infrastructure.runtime_config import (
    bootstrap_workspace,
    import_resume_to_profile,
    load_dotenv_file,
    save_profile_json,
)
from hh_agent.infrastructure.storage_sqlite import SQLiteStateRepository
from hh_agent.infrastructure.submitter_hitl import HITLAssistedSubmitter
from hh_agent.interfaces import cli
from hh_agent.interfaces.web_dashboard import create_web_dashboard_server
from hh_agent.safety import (
    BatchLimiter,
    ChallengeCooldown,
    CircuitBreaker,
    PacingController,
    PacingProfile,
    RollingDailyLimiter,
    WorkWindow,
)

ROOT = Path(__file__).resolve().parents[1]
FORBIDDEN_PII = ("Иванов", "ivanov@example.com", "+7-999", "@ivan_dev")


def _http_call(
    url: str,
    *,
    method: str = "GET",
    body: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, str], str]:
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    req_headers = dict(headers or {})
    if data is not None:
        req_headers.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, headers=req_headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, dict(resp.headers.items()), resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers.items()), exc.read().decode("utf-8", errors="replace")


def _make_test_pipeline(repo: SQLiteStateRepository, review_dir: Path, policy: ApplicationPolicy) -> ApplicationPipeline:
    llm = LocalHeuristicLLMProvider()
    cooldown = ChallengeCooldown()
    pacer = PacingController(
        PacingProfile(
            base_delay=(0.0, 0.0),
            long_pause_chance=0.0,
            micro_rest_every=(999, 999),
            rest_after_applies=(999, 999),
        ),
        cooldown=cooldown,
    )
    return ApplicationPipeline(
        policy=policy,
        repository=repo,
        submitter=HITLAssistedSubmitter(review_dir),
        tier0_filter=Tier0Filter(policy),
        tier1_scorer=Tier1HybridScorer(),
        slot_selector=ResumeSlotSelector(policy.dilution_penalty_weight),
        judge=MirrorHHJudge(llm, policy),
        cover_letter_gen=CoverLetterGenerator(llm, AntiSlopLinter(policy)),
        circuit_breaker=CircuitBreaker(),
        challenge_cooldown=cooldown,
        daily_limiter=RollingDailyLimiter(policy.max_daily_applications),
        batch_limiter=BatchLimiter(policy.batch_size),
        work_window=WorkWindow(0, 24),
        pacer=pacer,
    )


def test_dotenv_bootstrap_and_zero_fabrication_resume_import(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        "# comment\n\nFOO_V100=\"bar\"\nEXISTING_V100=new_val\nexport BAZ_V100='qux'\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("EXISTING_V100", "keep_me")
    monkeypatch.delenv("FOO_V100", raising=False)
    monkeypatch.delenv("BAZ_V100", raising=False)

    loaded = load_dotenv_file(env_file)
    assert set(loaded) == {"FOO_V100", "BAZ_V100"}
    assert "bar" not in loaded

    # Bootstrap не перезаписывает пользовательский файл без force=True
    ws = tmp_path / "ws"
    (ws / "config").mkdir(parents=True)
    (ws / "data" / "fixtures").mkdir(parents=True)
    (ws / ".env.example").write_text("SAMPLE=1\n", encoding="utf-8")
    (ws / "config" / "config.example.toml").write_text("[policy]\nmode = \"approval\"\n", encoding="utf-8")
    (ws / "data" / "fixtures" / "candidate_profile.example.json").write_text("{}", encoding="utf-8")

    st1 = bootstrap_workspace(ws)
    assert st1["env"].startswith("created:")
    assert st1["policy"].startswith("created:")
    assert st1["profile"].startswith("created:")
    (ws / ".env").write_text("USER_CUSTOM=1\n", encoding="utf-8")
    st2 = bootstrap_workspace(ws)
    assert st2["env"].startswith("kept:")
    assert (ws / ".env").read_text(encoding="utf-8") == "USER_CUSTOM=1\n"

    # Zero-Fabrication импорт hh.ru JSON
    hh_json = tmp_path / "resume_hh.json"
    hh_json.write_text(
        json.dumps(
            {
                "first_name": "Алексей",
                "last_name": "Тестов",
                "title": "Python Backend Developer",
                "area": {"name": "Москва"},
                "skill_set": ["Python", "FastAPI", "PostgreSQL"],
                "total_experience": {"months": 48},
                "salary": {"amount": 300000},
                "experience": [
                    {
                        "company": "ООО Тест",
                        "position": "Backend Developer",
                        "start": "2022-01-01",
                        "description": "- Разрабатывал REST API на FastAPI и PostgreSQL для биллинга.",
                    }
                ],
                "contact": [{"type": {"id": "email"}, "value": "alex@example.com"}],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    prof_json = import_resume_to_profile(hh_json, candidate_id="cand_test_json")
    assert prof_json.total_years_experience == 4.0
    assert prof_json.resume_slots[0].desired_salary_rub == 300000
    assert len(prof_json.evidence_facts) == 1
    assert prof_json.evidence_facts[0].verification_status is VerificationLevel.SELF_DECLARED
    assert prof_json.evidence_facts[0].years_of_experience == 0.0

    # Zero-Fabrication импорт Markdown + round-trip JSON
    md_file = tmp_path / "resume.md"
    md_file.write_text(
        "# Алексей Тестов — Python Engineer\n"
        "Город: Санкт-Петербург\n"
        "Опыт: 3.5 года\n"
        "- Поддерживал сервисы на Python, FastAPI и Docker в продакшене.\n",
        encoding="utf-8",
    )
    prof_md = import_resume_to_profile(md_file, candidate_id="cand_test_md")
    assert prof_md.city == "Санкт-Петербург"
    assert prof_md.total_years_experience == 3.5
    assert "python" in prof_md.resume_slots[0].key_skills
    assert all(f.verification_status is VerificationLevel.SELF_DECLARED for f in prof_md.evidence_facts)

    saved = save_profile_json(prof_md, tmp_path / "out_profile.json")
    reloaded = load_candidate_profile(saved)
    assert reloaded.candidate_id == "cand_test_md"
    assert len(reloaded.evidence_facts) == len(prof_md.evidence_facts)

    # Zero-Fabrication импорт Word (.docx, экспорт hh.ru) без внешних зависимостей
    docx_file = tmp_path / "hh_resume.docx"
    doc_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>'
        '<w:p><w:r><w:t># Тест Кандидат — Senior Python Developer</w:t></w:r></w:p>'
        '<w:p><w:r><w:t>Проживает: Санкт-Петербург</w:t></w:r></w:p>'
        '<w:p><w:r><w:t>Опыт работы 6 лет</w:t></w:r></w:p>'
        '<w:p><w:r><w:t>Желаемая зарплата: 280 000 ₽</w:t></w:r></w:p>'
        '<w:p><w:r><w:t>- Разработал высоконагруженные сервисы на Python, FastAPI и PostgreSQL.</w:t></w:r></w:p>'
        '</w:body></w:document>'
    )
    with zipfile.ZipFile(docx_file, "w") as zf:
        zf.writestr("word/document.xml", doc_xml.encode("utf-8"))
    prof_docx = import_resume_to_profile(docx_file, candidate_id="cand_test_docx")
    assert prof_docx.city == "Санкт-Петербург"
    assert prof_docx.total_years_experience == 6.0
    assert prof_docx.resume_slots[0].desired_salary_rub == 280000
    assert "python" in prof_docx.resume_slots[0].key_skills
    assert len(prof_docx.evidence_facts) >= 1
    assert all(f.verification_status is VerificationLevel.SELF_DECLARED for f in prof_docx.evidence_facts)


def test_hh_client_two_stage_hydration_and_health_check(monkeypatch: pytest.MonkeyPatch) -> None:
    client = OfficialHHApiClient(access_token=None)
    calls: list[str] = []

    def _fake_request(path: str, params: dict[str, str | int] | None = None, method: str = "GET") -> dict[str, Any]:
        _ = (params, method)
        calls.append(path)
        if path == "/vacancies":
            return {
                "found": 42,
                "items": [
                    {
                        "id": "101",
                        "name": "<highlighttext>Python</highlighttext> Backend",
                        "employer": {"id": "e1", "name": "Acme"},
                        "area": {"name": "Москва"},
                        "work_format": [{"id": "REMOTE"}],
                        "snippet": {"requirement": "FastAPI", "responsibility": "API"},
                    },
                    {
                        "id": "102",
                        "name": "Data Engineer",
                        "employer": {"id": "e2", "name": "Beta"},
                        "area": {"name": "Москва"},
                        "schedule": {"id": "fullday"},
                        "snippet": {"requirement": "SQL", "responsibility": "ETL"},
                    },
                ],
            }
        if path == "/vacancies/101":
            return {
                "id": "101",
                "name": "Python Backend Senior",
                "employer": {"id": "e1", "name": "Acme"},
                "area": {"name": "Москва"},
                "work_format": [{"id": "REMOTE"}],
                "key_skills": [{"name": "Python"}, {"name": "FastAPI"}],
                "description": "<p>Full <b>description</b> for hydration test.</p>",
            }
        raise RuntimeError("unexpected path")

    monkeypatch.setattr(client, "_request_json", _fake_request)
    hydrated = client.fetch_vacancies_hydrated(SearchQuerySpec(text="Python"), detail_limit=1)
    assert len(hydrated) == 2
    assert hydrated[0].title == "Python Backend Senior"
    assert "Full description" in hydrated[0].description
    assert hydrated[0].work_format == "remote"
    assert hydrated[1].work_format == "office"
    assert calls == ["/vacancies", "/vacancies/101"]

    hc_ok = client.health_check()
    assert hc_ok["ok"] is True and hc_ok["found"] == 42

    def _forbidden(path: str, params: dict[str, str | int] | None = None, method: str = "GET") -> dict[str, Any]:
        _ = (path, params, method)
        raise HumanInterventionRequired("HH_API_FORBIDDEN_OR_CAPTCHA (HTTP 403)", action_url="https://hh.ru")

    monkeypatch.setattr(client, "_request_json", _forbidden)
    hc_bad = client.health_check()
    assert hc_bad["ok"] is False and hc_bad["status"] == "challenge_or_forbidden"
    with pytest.raises(HumanInterventionRequired):
        client.fetch_vacancies_hydrated(SearchQuerySpec(text="Python"), detail_limit=1)


def test_telegram_notifier_inline_approval_and_interactive_bot(tmp_path: Path) -> None:
    profile = load_candidate_profile(ROOT / "data" / "fixtures" / "candidate_profile.example.json")
    sample_vac = load_json(ROOT / "data" / "fixtures" / "sample_vacancies_osint.json")[3]
    from hh_agent.infrastructure.loaders import vacancy_from_dict

    vac = vacancy_from_dict(sample_vac)
    sent_calls: list[tuple[str, dict[str, Any]]] = []
    captured_nonce: list[str] = []

    def _fake_api(method: str, payload: dict[str, Any]) -> dict[str, Any]:
        sent_calls.append((method, payload))
        if method == "sendMessage" and "reply_markup" in payload:
            cb_data = payload["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
            captured_nonce.append(cb_data)
            return {"ok": True, "result": {"message_id": 1}}
        if method == "getUpdates":
            approve_cb = captured_nonce[-1]
            return {
                "ok": True,
                "result": [
                    {
                        "update_id": 1,
                        "callback_query": {
                            "id": "cb_bad_chat",
                            "data": approve_cb,
                            "message": {"chat": {"id": 999999}},
                        },
                    },
                    {
                        "update_id": 2,
                        "callback_query": {
                            "id": "cb_bad_nonce",
                            "data": "ok:0000000000000000",
                            "message": {"chat": {"id": 12345}},
                        },
                    },
                    {
                        "update_id": 3,
                        "callback_query": {
                            "id": "cb_valid",
                            "data": approve_cb,
                            "message": {"chat": {"id": 12345}},
                        },
                    },
                ],
            }
        return {"ok": True, "result": {}}

    notifier = TelegramNotifier("tok_super_secret", "12345", api_caller=_fake_api)
    approved = notifier.request_approval(vac, 0.85, "Короткое письмо")
    assert approved is True
    assert any(m == "answerCallbackQuery" and p["callback_query_id"] == "cb_valid" for m, p in sent_calls)
    assert all("tok_super_secret" not in json.dumps(p) for _, p in sent_calls)

    # Interactive bot: изоляция admin_chat_id + команды + пересылка вакансии
    bot = TelegramInteractiveBot(notifier)
    policy = ApplicationPolicy(
        mode=ExecutionMode.APPROVAL,
        min_tier1_score=0.1,
        consider_threshold=0.1,
        strong_fit_threshold=0.2,
    )
    with SQLiteStateRepository(tmp_path / "tg.db") as repo:
        pipe = _make_test_pipeline(repo, tmp_path / "tg_review", policy)
        assert (
            bot.handle_update(
                {"message": {"chat": {"id": 999999}, "text": "/stats"}},
                pipeline=pipe,
                repo=repo,
                profile=profile,
            )
            is None
        )
        r_start = bot.handle_update(
            {"message": {"chat": {"id": 12345}, "text": "/start"}},
            pipeline=pipe,
            repo=repo,
            profile=profile,
        )
        assert r_start and "hh-agent" in r_start
        r_stats = bot.handle_update(
            {"message": {"chat": {"id": 12345}, "text": "/stats"}},
            pipeline=pipe,
            repo=repo,
            profile=profile,
        )
        assert r_stats and "Воронка" in r_stats
        r_post = bot.handle_update(
            {
                "message": {
                    "chat": {"id": 12345},
                    "text": "Senior Python Backend Developer (FastAPI, PostgreSQL, Docker) в ФинТех. Удаленка, 280-350к net. @hr_lead",
                }
            },
            pipeline=pipe,
            repo=repo,
            profile=profile,
        )
        assert r_post and "Обработана:" in r_post and "8-Reader combined=" in r_post
        r_queue = bot.handle_update(
            {"message": {"chat": {"id": 12345}, "text": "/queue"}},
            pipeline=pipe,
            repo=repo,
            profile=profile,
        )
        assert r_queue is not None
        apps = repo.list_applications()
        assert len(apps) == 1
        r_reject = bot.handle_update(
            {"message": {"chat": {"id": 12345}, "text": f"/reject {apps[0].vacancy_id}"}},
            pipeline=pipe,
            repo=repo,
            profile=profile,
        )
        assert r_reject is not None and "WITHDRAWN" in r_reject


def test_web_dashboard_api_csrf_origin_hitl_and_cohosted_mcp(tmp_path: Path) -> None:
    profile = load_candidate_profile(ROOT / "data" / "fixtures" / "candidate_profile.example.json")
    policy = ApplicationPolicy(
        mode=ExecutionMode.APPROVAL,
        min_tier1_score=0.1,
        consider_threshold=0.1,
        strong_fit_threshold=0.2,
        work_window_start_hour=0,
        work_window_end_hour=24,
    )
    db_path = tmp_path / "web.db"

    # Fail-closed для не-loopback привязки без токена
    with pytest.raises(ValueError):
        create_web_dashboard_server(
            policy=policy,
            profile=profile,
            db_path=db_path,
            review_dir=tmp_path / "rev",
            host="0.0.0.0",
            port=0,
            auth_token=None,
        )

    server, _ = create_web_dashboard_server(
        policy=policy,
        profile=profile,
        db_path=db_path,
        review_dir=tmp_path / "rev",
        host="127.0.0.1",
        port=0,
        enable_mcp=True,
    )
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base = f"http://127.0.0.1:{port}"
        st, hdrs, html_body = _http_call(f"{base}/")
        assert st == 200
        csp = hdrs.get("Content-Security-Policy", "")
        assert "script-src 'self'" in csp and "unsafe-inline" not in csp
        # Нет inline <script> с телом
        assert not re.search(r"<script(?![^>]*\bsrc=)[^>]*>", html_body, re.IGNORECASE)
        m_csrf = re.search(r'<meta name="hh-csrf" content="([0-9a-f]+)">', html_body)
        assert m_csrf is not None
        csrf = m_csrf.group(1)

        st_js, _, js_body = _http_call(f"{base}/app.js")
        assert st_js == 200 and "innerHTML" not in js_body

        st_css, _, _ = _http_call(f"{base}/styles.css")
        assert st_css == 200

        st_state, _, body_state = _http_call(f"{base}/api/state")
        assert st_state == 200
        state_data = json.loads(body_state)
        assert state_data["version"] == hh_agent.__version__
        assert state_data["mcp_enabled"] is True

        # Без CSRF -> 403; чужой Origin -> 403
        st_no_csrf, _, _ = _http_call(
            f"{base}/api/ingest/telegram",
            method="POST",
            body={"raw_text": "Python FastAPI Docker"},
        )
        assert st_no_csrf == 403

        st_bad_org, _, _ = _http_call(
            f"{base}/api/ingest/telegram",
            method="POST",
            body={"raw_text": "Python FastAPI Docker"},
            headers={"X-HH-Agent-CSRF": csrf, "Origin": "https://evil.example"},
        )
        assert st_bad_org == 403

        # Telegram ingest -> HITL approve -> outcome -> Twin -> ATS HTML
        st_ing, _, body_ing = _http_call(
            f"{base}/api/ingest/telegram",
            method="POST",
            body={
                "channel": "@python_jobs_ru",
                "raw_text": (
                    "Senior Python Backend Developer (FastAPI, PostgreSQL, Docker) в ФинТех Альфа. "
                    "Удаленка, 260-340к net. Писать @hr_alpha"
                ),
            },
            headers={"X-HH-Agent-CSRF": csrf},
        )
        assert st_ing == 200
        ing_data = json.loads(body_ing)
        vid = ing_data["vacancy_id"]
        assert ing_data["state"] == ApplicationState.AWAITING_APPROVAL.value

        endpoint = f"{base}/api/applications/{vid}"
        headers = {"X-HH-Agent-CSRF": csrf}
        assert _http_call(f"{endpoint}/approve", method="POST", body={}, headers=headers)[0] == 428
        _, _, current = _http_call(f"{base}/api/state")
        item = next(row for row in json.loads(current)["review_items"] if row["vacancy_id"] == vid)
        assert item["state"] == "AWAITING_APPROVAL" and item["review"]["evidence"]
        previous = item["review"]["revision"]
        chosen = item["review"]["evidence"][0]["fact_id"]
        response = _http_call(
            f"{endpoint}/redraft", method="POST", body={"revision": previous, "fact_ids": [chosen]}, headers=headers
        )
        assert response[0] == 200
        _, _, current = _http_call(f"{base}/api/state")
        item = next(row for row in json.loads(current)["review_items"] if row["vacancy_id"] == vid)
        assert [entry["fact_id"] for entry in item["review"]["evidence"]] == [chosen]
        assert item["review"]["revision"] != previous
        assert _http_call(f"{endpoint}/approve", method="POST", body={"revision": previous}, headers=headers)[0] == 409
        st_app, _, body_app = _http_call(
            f"{endpoint}/approve", method="POST", body={"revision": item["review"]["revision"]}, headers=headers
        )
        assert st_app == 200 and json.loads(body_app)["state"] == "APPROVED"
        old = {"approval_revision": json.loads(body_app)["approval_revision"]}
        for action in ("confirm-sent", "revoke"):
            assert _http_call(f"{endpoint}/{action}", method="POST", body={}, headers=headers)[0] == 428
        assert _http_call(f"{endpoint}/revoke", method="POST", body=old, headers=headers)[0] == 200
        _, _, current = _http_call(f"{base}/api/state")
        reopened = next(row for row in json.loads(current)["review_items"] if row["vacancy_id"] == vid)
        assert reopened["state"] == "AWAITING_APPROVAL"
        st_app, _, body_app = _http_call(
            f"{endpoint}/approve", method="POST", body={"revision": reopened["review"]["revision"]}, headers=headers
        )
        assert st_app == 200
        assert _http_call(f"{endpoint}/confirm-sent", method="POST", body=old, headers=headers)[0] == 409
        receipt = {"approval_revision": json.loads(body_app)["approval_revision"]}
        st_sent, _, body_sent = _http_call(f"{endpoint}/confirm-sent", method="POST", body=receipt, headers=headers)
        assert st_sent == 200 and json.loads(body_sent)["state"] == ApplicationState.SUBMITTED.value

        st_out, _, body_out = _http_call(
            f"{base}/api/applications/{vid}/outcome",
            method="POST",
            body={"outcome": "VIEWED"},
            headers={"X-HH-Agent-CSRF": csrf},
        )
        assert st_out == 200
        assert json.loads(body_out)["state"] == ApplicationState.VIEWED.value

        st_tw, _, body_tw = _http_call(
            f"{base}/api/analyze/twin",
            method="POST",
            body={"vacancy_id": vid},
            headers={"X-HH-Agent-CSRF": csrf},
        )
        assert st_tw == 200
        assert len(json.loads(body_tw)["hh_twin"]["readers"]) == 8

        st_html, _, ats_html = _http_call(f"{base}/api/resume-html/{vid}")
        assert st_html == 200 and "<html" in ats_html.lower()

        # Совмещённый MCP и A2A discovery
        st_a2a, _, body_a2a = _http_call(f"{base}/.well-known/agent.json")
        assert st_a2a == 200
        assert json.loads(body_a2a)["capabilities"]["mcpEndpoint"] == "/mcp"
        for pii in FORBIDDEN_PII:
            assert pii not in body_a2a

        st_mcp, mcp_hdrs, body_mcp = _http_call(
            f"{base}/mcp",
            method="POST",
            body={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-11-25"}},
        )
        assert st_mcp == 200 and mcp_hdrs.get("Mcp-Session-Id")
        assert json.loads(body_mcp)["result"]["serverInfo"]["version"] == hh_agent.__version__
    finally:
        server.shutdown()
        server.server_close()


def test_cli_doctor_init_and_import_resume_smoke(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_path)
    assert cli.main(["init"]) == 0
    out_init = capsys.readouterr().out
    assert "outputs" in out_init

    md_path = tmp_path / "my_cv.md"
    md_path.write_text(
        "# Кандидат — Python Developer\nГород: Москва\nОпыт: 4 года\n- Писал API на FastAPI, SQL и Docker.\n",
        encoding="utf-8",
    )
    out_profile = tmp_path / "imported_profile.json"
    assert cli.main(["import-resume", "--file", str(md_path), "--out", str(out_profile)]) == 0
    assert out_profile.is_file()

    assert (
        cli.main(
            [
                "doctor",
                "--policy",
                str(ROOT / "config" / "config.example.toml"),
                "--profile",
                str(out_profile),
                "--db",
                str(tmp_path / "missing.db"),
            ]
        )
        == 0
    )
    out_doc = capsys.readouterr().out
    assert "конфигурация валидна" in out_doc

    out_kanban = tmp_path / "kanban.html"
    assert cli.main(["kanban", "--db", str(tmp_path / "kanban.db"), "--out-html", str(out_kanban)]) == 0
    assert out_kanban.is_file()
