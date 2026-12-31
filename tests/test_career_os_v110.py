"""Оффлайн-тесты Personal Career OS и Docker-стека hh-agent v1.4.1."""

from __future__ import annotations

import json
import re
import threading
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import hh_agent
from hh_agent.domain.models import ApplicationPolicy, ExecutionMode
from hh_agent.infrastructure.loaders import load_candidate_profile
from hh_agent.interfaces.web_dashboard import create_web_dashboard_server

ROOT = Path(__file__).resolve().parents[1]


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


def _extract_csrf(base_url: str) -> str:
    st, hdrs, html_body = _http_call(f"{base_url}/")
    assert st == 200
    csp = hdrs.get("Content-Security-Policy", "")
    assert "script-src 'self'" in csp and "unsafe-inline" not in csp
    assert not re.search(r"<script(?![^>]*\bsrc=)[^>]*>", html_body, re.IGNORECASE)
    match = re.search(r'<meta name="hh-csrf" content="([0-9a-f]+)">', html_body)
    assert match is not None
    return match.group(1)


def test_career_os_web_bearer_auth_demo_seed_plan_day_and_recourse(tmp_path: Path) -> None:
    profile = load_candidate_profile(ROOT / "data" / "fixtures" / "candidate_profile.example.json")
    policy = ApplicationPolicy(
        mode=ExecutionMode.APPROVAL,
        min_tier1_score=0.1,
        consider_threshold=0.1,
        strong_fit_threshold=0.2,
        work_window_start_hour=0,
        work_window_end_hour=24,
    )
    token = "test_bearer_token_v110"
    server, _ = create_web_dashboard_server(
        policy=policy,
        profile=profile,
        db_path=tmp_path / "cos1.db",
        review_dir=tmp_path / "rev1",
        host="127.0.0.1",
        port=0,
        enable_mcp=True,
        auth_token=token,
    )
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base = f"http://127.0.0.1:{port}"
        st_h, _, body_h = _http_call(f"{base}/health")
        assert st_h == 200
        health = json.loads(body_h)
        assert health["version"] == hh_agent.__version__
        assert health["auth_required"] is True
        assert token not in body_h

        # Без Bearer-токена защищённые маршруты отвечают 401
        st_unauth, _, _ = _http_call(f"{base}/api/state")
        assert st_unauth == 401

        csrf = _extract_csrf(base)
        st_js, _, js_body = _http_call(f"{base}/app.js")
        assert st_js == 200 and "innerHTML" not in js_body and "sessionStorage" in js_body

        hdrs = {"Authorization": f"Bearer {token}", "X-HH-Agent-CSRF": csrf}
        st_seed, _, body_seed = _http_call(f"{base}/api/demo/seed", method="POST", body={}, headers=hdrs)
        assert st_seed == 200
        seed_data = json.loads(body_seed)
        assert seed_data["count"] > 0

        st_plan, _, body_plan = _http_call(
            f"{base}/api/plan-day",
            method="POST",
            body={"regime": "core_precision", "active_interviews_week": 0},
            headers=hdrs,
        )
        assert st_plan == 200
        plan_data = json.loads(body_plan)
        assert "selected" in plan_data and plan_data["regime"] == "core_precision"
        status, _, payload = _http_call(f"{base}/api/search-lab", method="POST", headers=hdrs, body={})
        assert status == 200
        lab = json.loads(payload)
        assert lab["k"] == 5 and lab["expanded"]["checked"] <= lab["budget"]
        assert all(hit["vacancy_id"] in lab["titles"] for hit in lab["expanded"]["results"])

        st_state, _, body_state = _http_call(f"{base}/api/state", headers={"Authorization": f"Bearer {token}"})
        assert st_state == 200
        state_data = json.loads(body_state)
        assert len(state_data["vacancies"]) > 0
        vid = state_data["vacancies"][0]["vacancy_id"]

        history_url = f"{base}/api/applications/{vid}/history"
        assert _http_call(history_url)[0] == 401
        status, _, history = _http_call(history_url, headers=hdrs)
        assert status == 200 and set(json.loads(history)) == {"versions", "assessments"}
        assert _http_call(f"{base}/api/applications/missing/history", headers=hdrs)[0] == 404

        url = f"{base}/api/meetings"
        data = {"action": "save", "stage": "manager", "vacancy_id": vid,
                "start": "2027-01-20T13:30+03:00", "minutes": 30, "team": "local-private-meeting"}
        assert _http_call(url, method="POST", body=data)[0] == 401
        assert _http_call(url, method="POST", headers={"Authorization": f"Bearer {token}"}, body=data)[0] == 403
        status, _, payload = _http_call(url, method="POST", headers=hdrs, body=data)
        assert status == 200
        meeting, = json.loads(payload)["meetings"]
        assert "DTSTART:20270120T103000Z" in meeting["calendar"]
        assert "local-private-meeting" not in _http_call(f"{base}/api/state", headers=hdrs)[2]
        delete = {"action": "delete", "id": meeting["id"], "revision": 1, "vacancy_id": vid}
        assert _http_call(url, method="POST", headers=hdrs, body=delete)[0] == 200
        assert _http_call(url, method="POST", headers=hdrs, body=delete)[0] == 409
        status, _, payload = _http_call(f"{base}/api/funnel/compare", method="POST", headers=hdrs,
                                       body={"samples": [{"sent": 10, "replies": 1}, {"sent": 5, "replies": 1}]})
        assert status == 200 and json.loads(payload)["stages"][2]["delta_pp"] == 10

        st_rec, _, body_rec = _http_call(
            f"{base}/api/recourse",
            method="POST",
            body={"vacancy_id": vid, "target_score": 0.75},
            headers=hdrs,
        )
        assert st_rec == 200
        assert "initial_score" in json.loads(body_rec)
    finally:
        server.shutdown()
        server.server_close()


def test_career_os_web_jd_ingest_prep_pack_mock_eval_and_clarifications(tmp_path: Path) -> None:
    profile = load_candidate_profile(ROOT / "data" / "fixtures" / "candidate_profile.example.json")
    policy = ApplicationPolicy(
        mode=ExecutionMode.APPROVAL,
        min_tier1_score=0.1,
        consider_threshold=0.1,
        strong_fit_threshold=0.2,
        work_window_start_hour=0,
        work_window_end_hour=24,
    )
    server, _ = create_web_dashboard_server(
        policy=policy,
        profile=profile,
        db_path=tmp_path / "cos2.db",
        review_dir=tmp_path / "rev2",
        host="127.0.0.1",
        port=0,
    )
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base = f"http://127.0.0.1:{port}"
        csrf = _extract_csrf(base)
        hdrs = {"X-HH-Agent-CSRF": csrf}

        st_jd, _, body_jd = _http_call(
            f"{base}/api/ingest/jd",
            method="POST",
            body={
                "title": "Senior Python Backend Engineer",
                "employer_name": "Acme Payments",
                "area": "Москва",
                "work_format": "remote",
                "description": "Требования: Python, FastAPI, PostgreSQL, Docker. Задачи: разработка REST API.",
            },
            headers=hdrs,
        )
        assert st_jd == 200
        vid = json.loads(body_jd)["vacancy_id"]
        assert vid.startswith("jd_")

        # Браузерный hh.ru ingest: URL + текст без явного title -> реальный numeric ID и AWAITING_APPROVAL
        st_hh_url, _, body_hh_url = _http_call(
            f"{base}/api/ingest/jd",
            method="POST",
            body={
                "url": "https://hh.ru/vacancy/123456789",
                "description": (
                    "Senior Python Backend Developer\n"
                    "Компания: ВекторТех\n"
                    "Удаленка, 280-350к net.\n"
                    "Требования: Python, FastAPI, PostgreSQL, Docker."
                ),
            },
            headers=hdrs,
        )
        assert st_hh_url == 200
        hh_res = json.loads(body_hh_url)
        assert hh_res["vacancy_id"] == "123456789"
        assert hh_res["state"] == "AWAITING_APPROVAL"
        st_st, _, body_st = _http_call(f"{base}/api/state")
        assert st_st == 200
        assert any(
            it["vacancy_id"] == "123456789" and it["hh_url"] == "https://hh.ru/vacancy/123456789"
            for it in json.loads(body_st)["review_items"]
        )

        code, _, test_response = _http_call(
            f"{base}/api/ingest/jd", method="POST", headers=hdrs,
            body={"title": "Python", "description": "Нужен Python.", "has_test": True},
        )
        assert code == 200
        test_id = json.loads(test_response)["vacancy_id"]
        code, _, search = _http_call(f"{base}/api/search-lab", method="POST", headers=hdrs, body={})
        assert code == 200 and test_id not in json.loads(search)["titles"]
        code, _, plan = _http_call(f"{base}/api/plan-day", method="POST", headers=hdrs, body={})
        assert code == 200 and json.loads(plan)["skipped_reasons"][test_id] == "EMPLOYER_TEST_REQUIRED"

        st_prep, _, body_prep = _http_call(
            f"{base}/api/prep/pack",
            method="POST",
            body={"vacancy_id": vid},
            headers=hdrs,
        )
        assert st_prep == 200
        pack = json.loads(body_prep)
        assert "topic_map" in pack and "mock_questions" in pack and "salary_brief" in pack

        qid = pack["mock_questions"][0]["question_id"] if pack["mock_questions"] else "q_custom"
        st_eval, _, body_eval = _http_call(
            f"{base}/api/prep/evaluate",
            method="POST",
            body={
                "vacancy_id": vid,
                "question_id": qid,
                "answer_text": "Я спроектировал и внедрил REST API на Python, FastAPI и Docker, снизил задержку на 40% в результате оптимизации.",
            },
            headers=hdrs,
        )
        assert st_eval == 200
        assert json.loads(body_eval)["score_10"] > 0
        for patch, expected in (
            ({"question_id": "missing"}, 400), ({"revision": "stale"}, 409),
            ({"interview_role": "hr"}, 409), ({"answer_text": "   "}, 400),
        ):
            status, _, _ = _http_call(
                f"{base}/api/prep/evaluate", method="POST", headers=hdrs,
                body={"vacancy_id": vid, "question_id": qid, "revision": pack["revision"],
                      "answer_text": "Пример", **patch},
            )
            assert status == expected

        st_add, _, body_add = _http_call(
            f"{base}/api/clarifications",
            method="POST",
            body={"question_pattern": "Готовы к гибриду?", "answer_text": "Предпочитаю удалёнку."},
            headers=hdrs,
        )
        assert st_add == 200
        cid = json.loads(body_add)["clarification_id"]

        st_list, _, body_list = _http_call(f"{base}/api/clarifications")
        assert st_list == 200
        assert any(item["clarification_id"] == cid for item in json.loads(body_list)["items"])

        st_rev, _, body_rev = _http_call(
            f"{base}/api/clarifications",
            method="POST",
            body={"action": "revoke", "clarification_id": cid},
            headers=hdrs,
        )
        assert st_rev == 200 and json.loads(body_rev)["revoked"] is True
    finally:
        server.shutdown()
        server.server_close()


def test_career_os_web_ui_resume_import_and_csv_sarif_exports(tmp_path: Path) -> None:
    profile = load_candidate_profile(ROOT / "data" / "fixtures" / "candidate_profile.example.json")
    saved_profile = tmp_path / "candidate_profile.local.json"
    server, _ = create_web_dashboard_server(
        policy=ApplicationPolicy(mode=ExecutionMode.APPROVAL),
        profile=profile,
        db_path=tmp_path / "cos3.db",
        review_dir=tmp_path / "rev3",
        profile_path=saved_profile,
        host="127.0.0.1",
        port=0,
        enable_mcp=True,
    )
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base = f"http://127.0.0.1:{port}"
        csrf = _extract_csrf(base)
        hdrs = {"X-HH-Agent-CSRF": csrf}

        data = {
            "format": "text",
            "persist": True,
            "raw_text": (
                "# Тест Кандидат — Python Developer\n"
                "Город: Казань\n"
                "Опыт: 5 лет\n"
                "- Реализовал API на Python, FastAPI и PostgreSQL.\n"
            ),
        }
        url = f"{base}/api/profile"
        assert _http_call(f"{url}/preview", method="POST", body=data)[0] == 403
        status, response_headers, preview = _http_call(f"{url}/preview", method="POST", body=data, headers=hdrs)
        assert status == 200 and response_headers["Cache-Control"] == "no-store"
        assert json.loads(preview)["comparison"]["removed"]["count"] > 0
        checked = {**data, "revision": json.loads(preview)["revision"]}
        for invalid in (data, {**checked, "raw_text": "другой ввод"}, {**checked, "persist": False}):
            assert _http_call(f"{url}/import", method="POST", body=invalid, headers=hdrs)[0] == 409
        assert not saved_profile.exists()
        st_imp, _, body_imp = _http_call(f"{url}/import", method="POST", body=checked, headers=hdrs)
        assert st_imp == 200
        imp = json.loads(body_imp)
        assert imp["city"] == "Казань"
        assert imp["total_years_experience"] == 5.0
        assert saved_profile.is_file()
        assert _http_call(f"{url}/import", method="POST", body=checked, headers=hdrs)[0] == 409
        status, _, preview = _http_call(f"{url}/preview", method="POST", body=data, headers=hdrs)
        assert status == 200
        saved_profile.write_bytes(saved_profile.read_bytes() + b"\n")
        external = saved_profile.read_bytes()
        stale = {**data, "revision": json.loads(preview)["revision"]}
        assert _http_call(f"{url}/import", method="POST", body=stale, headers=hdrs)[0] == 409
        assert saved_profile.read_bytes() == external

        st_csv, csv_hdrs, csv_body = _http_call(f"{base}/api/export/csv")
        assert st_csv == 200
        assert "text/csv" in csv_hdrs.get("Content-Type", "")
        assert "vacancy_id" in csv_body

        st_sarif, sarif_hdrs, sarif_body = _http_call(f"{base}/api/export/sarif")
        assert st_sarif == 200
        assert "sarif" in sarif_hdrs.get("Content-Type", "")
        sarif = json.loads(sarif_body)
        assert sarif["version"] == "2.1.0"
        assert sarif["runs"][0]["tool"]["driver"]["version"] == hh_agent.__version__
    finally:
        server.shutdown()
        server.server_close()


def test_docker_artifacts_validity_and_healthcheck() -> None:
    dockerfile = (ROOT / "deploy" / "Dockerfile").read_text(encoding="utf-8")
    assert "COPY data/fixtures ./data/fixtures" in dockerfile
    assert "HEALTHCHECK" in dockerfile
    assert "USER hhagent" in dockerfile
    assert "/health" in dockerfile

    compose = (ROOT / "deploy" / "docker-compose.yml").read_text(encoding="utf-8")
    assert "127.0.0.1:8787:8787" in compose
    assert "hh-agent-web:" in compose
    assert "hh-agent-bot:" in compose
    assert "hh-agent-state:" in compose
    assert "--fallback-profile" in compose

    ps_launcher = (ROOT / "start-docker.ps1").read_text(encoding="utf-8")
    sh_launcher = (ROOT / "start-docker.sh").read_text(encoding="utf-8")
    assert "HH_AGENT_MCP_TOKEN" in ps_launcher
    assert "HH_AGENT_MCP_TOKEN" in sh_launcher
