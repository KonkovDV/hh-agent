"""Тесты оптимизации RFC 8785 JCS/Merkle, Web 2027 readiness, загрузки фидов, 152-ФЗ и auto_cycle."""

from __future__ import annotations

import base64
import http.client
import importlib.util
import json
import re
import sys
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from hh_agent.domain.models import (
    ApplicationPolicy,
    ApplicationRecord,
    ApplicationState,
    SalaryRange,
    Vacancy,
)
from hh_agent.domain.state_machine import ApplicationStateMachine
from hh_agent.infrastructure.loaders import load_candidate_profile
from hh_agent.infrastructure.notifiers import ConsoleNotifier
from hh_agent.infrastructure.storage_sqlite import SQLiteStateRepository
from hh_agent.interfaces.cli import main as cli_main
from hh_agent.interfaces.web_dashboard import create_web_dashboard_server
from hh_agent.safety.jcs_merkle import MAX_SAFE_INT, JcsError, canonicalize_jcs

ROOT = Path(__file__).resolve().parents[1]


def _load_auto_cycle() -> Any:
    path = ROOT / "scripts" / "auto_cycle.py"
    spec = importlib.util.spec_from_file_location("repo_v1200_auto_cycle", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def _legacy_encode_jcs_string(text: str) -> str:
    escapes = {
        '"': '\\"',
        "\\": "\\\\",
        "\b": "\\b",
        "\t": "\\t",
        "\n": "\\n",
        "\f": "\\f",
        "\r": "\\r",
    }
    out = ['"']
    for char in text:
        code = ord(char)
        if 0xD800 <= code <= 0xDFFF:
            raise JcsError("одиночный суррогат в строке недопустим по RFC 8785")
        if char in escapes:
            out.append(escapes[char])
        elif code < 0x20:
            out.append(f"\\u{code:04x}")
        else:
            out.append(char)
    out.append('"')
    return "".join(out)


def test_jcs_fast_path_matches_rfc8785_reference() -> None:
    samples = [
        "",
        "ascii/path",
        'quote"and\\backslash',
        "кириллица ёЁ",
        "emoji \U0001f680\U0001f525",
        "".join(chr(c) for c in range(0x20)),
        "\u2028\u2029\ufeff",
    ]
    for s in samples:
        assert canonicalize_jcs(s) == _legacy_encode_jcs_string(s)
    for bad in ("\ud800", "\udfff", "a\ud83db"):
        with pytest.raises(JcsError):
            canonicalize_jcs(bad)
    for n in (0, 1, -1, 42, -42, 10**12, MAX_SAFE_INT, -MAX_SAFE_INT):
        assert canonicalize_jcs(n) == str(n)
    with pytest.raises(JcsError):
        canonicalize_jcs(MAX_SAFE_INT + 1)
    # Non-BMP UTF-16 key sort: U+1F600 (0xD83D 0xDE00) < U+E000 (0xE000)
    ordered = canonicalize_jcs({"\ue000": 3, "a": 1, "\U0001f600": 2})
    assert ordered == '{"a":1,"\U0001f600":2,"\ue000":3}'


def test_verify_audit_and_merkle_matches_separate_calls(tmp_path: Path) -> None:
    db_path = tmp_path / "merkle.db"
    now = datetime(2026, 12, 31, 12, 0, tzinfo=UTC)
    with SQLiteStateRepository(db_path) as repo:
        # 1. Empty DB
        ok, detail, reason, root, size = repo.verify_audit_and_merkle()
        assert (ok, detail, reason) == repo.verify_audit_chain()
        assert (root, size) == repo.get_audit_merkle_root()
        assert size == 0

        # 2. Intact DB with multiple transitions
        vac = Vacancy(
            "v_m1",
            "emp_m1",
            "Acme",
            "Python Dev",
            "Москва",
            "remote",
            "Backend",
            ("Python",),
            "Python",
            now,
            salary=SalaryRange(250_000, 300_000, "RUR", False),
        )
        repo.upsert_vacancy(vac)
        rec = ApplicationRecord("v_m1", "emp_m1", state=ApplicationState.DISCOVERED)
        for next_state in (ApplicationState.DRAFTED, ApplicationState.AWAITING_APPROVAL, ApplicationState.WITHDRAWN):
            ev = ApplicationStateMachine.transition(rec, next_state, "SYNTHETIC", now=now)
            repo.commit_transition_atomic(rec, ev)

        ok, detail, reason, root, size = repo.verify_audit_and_merkle()
        assert ok is True
        assert (ok, detail, reason) == repo.verify_audit_chain()
        assert (root, size) == repo.get_audit_merkle_root()
        assert size == 3

        # 3. Tampered row: chain_ok=False, yet Merkle root still matches full leaf set
        repo._conn.execute("UPDATE state_events SET reason = 'TAMPERED' WHERE id = 1")
        repo._conn.commit()
        ok, detail, reason, root, size = repo.verify_audit_and_merkle()
        assert ok is False
        assert detail == 1
        assert reason == "EVENT_HASH_MISMATCH"
        assert (ok, detail, reason) == repo.verify_audit_chain()
        assert (root, size) == repo.get_audit_merkle_root()
        assert size == 3


def test_web_readiness_oversight_feed_upload_and_csp(tmp_path: Path) -> None:
    profile = load_candidate_profile(ROOT / "data" / "fixtures" / "candidate_profile.example.json")
    token = "tok_v1200_test_only_123456"
    server, runtime = create_web_dashboard_server(
        policy=ApplicationPolicy(),
        profile=profile,
        db_path=tmp_path / "web.db",
        review_dir=tmp_path / "rev",
        host="127.0.0.1",
        port=0,
        auth_token=token,
        llm_mode="heuristic",
    )
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        try:
            # Unauthorized read fails closed
            conn.request("GET", "/api/readiness-2027")
            resp = conn.getresponse()
            resp.read()
            assert resp.status == 401

            auth = {"Authorization": f"Bearer {token}"}
            # HTML page & JS CSP checks
            conn.request("GET", "/")
            resp = conn.getresponse()
            html_body = resp.read().decode("utf-8")
            assert resp.status == 200
            assert "script-src 'self'" in (resp.getheader("Content-Security-Policy") or "")
            assert not re.search(r"<script(?![^>]*\bsrc=)", html_body, re.IGNORECASE)
            assert "onclick=" not in html_body.lower()
            for needle in ("btn-feed-upload", "btn-readiness-2027", "btn-wizard-oversight", "btn-export-oversight"):
                assert needle in html_body

            conn.request("GET", "/app.js")
            resp = conn.getresponse()
            js_body = resp.read().decode("utf-8")
            assert resp.status == 200
            assert "innerHTML" not in js_body
            assert "/api/readiness-2027" in js_body
            assert "/api/export/oversight-log" in js_body
            assert "/api/ingest/career-feed" in js_body

            csrf = runtime.csrf_token
            post_headers = {**auth, "X-HH-Agent-CSRF": csrf, "Content-Type": "application/json"}

            # Missing CSRF -> 403
            conn.request(
                "POST",
                "/api/ingest/career-feed",
                body=json.dumps({"filename": "feed.json", "content_b64": base64.b64encode(b"[]").decode()}),
                headers={**auth, "Content-Type": "application/json"},
            )
            resp = conn.getresponse()
            resp.read()
            assert resp.status == 403

            # Bad extension -> 400
            conn.request(
                "POST",
                "/api/ingest/career-feed",
                body=json.dumps({"filename": "evil.exe", "content_b64": base64.b64encode(b"MZ").decode()}),
                headers=post_headers,
            )
            resp = conn.getresponse()
            resp.read()
            assert resp.status == 400

            # NUL byte -> 400
            conn.request(
                "POST",
                "/api/ingest/career-feed",
                body=json.dumps({"filename": "bad.json", "content_b64": base64.b64encode(b"[]\x00").decode()}),
                headers=post_headers,
            )
            resp = conn.getresponse()
            resp.read()
            assert resp.status == 400

            # Valid JSON feed upload
            now_iso = datetime.now(UTC).isoformat()
            feed_json = json.dumps(
                {
                    "jobs": [
                        {
                            "id": "web-feed-json-1",
                            "title": "Python Backend Developer",
                            "company": "TestOrg",
                            "location": "Москва",
                            "work_format": "remote",
                            "description": "Нужны Python и PostgreSQL. Зарплата 260 000 руб. на руки.",
                            "skills": ["Python", "PostgreSQL"],
                            "published_at": now_iso,
                            "is_open": True,
                        }
                    ]
                },
                ensure_ascii=False,
            ).encode("utf-8")
            conn.request(
                "POST",
                "/api/ingest/career-feed",
                body=json.dumps({"filename": "jobs.json", "content_b64": base64.b64encode(feed_json).decode("ascii")}),
                headers=post_headers,
            )
            resp = conn.getresponse()
            data_json = json.loads(resp.read().decode("utf-8"))
            assert resp.status == 200
            assert resp.getheader("Cache-Control") == "no-store"
            assert data_json["imported_kind"] == "career_feed"
            assert data_json["hitl_enforced"] is True
            assert len(data_json["created_ids"]) == 1
            assert data_json["created_ids"][0].startswith("career_")
            assert data_json["processed"][0]["state"] != "SUBMITTED"

            # Valid CSV feed upload
            csv_bytes = (
                "id,title,company,location,work_format,skills,description,published_at,is_open\n"
                f'web-feed-csv-1,Python Engineer,TestOrg,Москва,remote,"Python,FastAPI",Нужны Python и FastAPI,{now_iso},true\n'
            ).encode()
            conn.request(
                "POST",
                "/api/ingest/career-feed",
                body=json.dumps({"filename": "jobs.csv", "content_b64": base64.b64encode(csv_bytes).decode("ascii")}),
                headers=post_headers,
            )
            resp = conn.getresponse()
            data_csv = json.loads(resp.read().decode("utf-8"))
            assert resp.status == 200
            assert len(data_csv["created_ids"]) == 1
            assert data_csv["created_ids"][0].startswith("career_")
            assert data_csv["processed"][0]["state"] != "SUBMITTED"

            # Valid HTML JobPosting upload
            html_bytes = (
                '<script type="application/ld+json">'
                '{"@type":"JobPosting","identifier":{"value":"web-html-1"},'
                '"title":"Python Developer","hiringOrganization":{"name":"TestOrg"},'
                '"description":"Нужны Python и Docker.","validThrough":"2099-01-01"}'
                "</script>"
            ).encode()
            conn.request(
                "POST",
                "/api/ingest/career-feed",
                body=json.dumps({"filename": "vac.html", "content_b64": base64.b64encode(html_bytes).decode("ascii")}),
                headers=post_headers,
            )
            resp = conn.getresponse()
            data_html = json.loads(resp.read().decode("utf-8"))
            assert resp.status == 200
            assert data_html["imported_kind"] == "hh_html"
            assert data_html["is_open"] is True
            assert data_html["processed"][0]["state"] != "SUBMITTED"

            # GET /api/readiness-2027
            conn.request("GET", "/api/readiness-2027", headers=auth)
            resp = conn.getresponse()
            r27 = json.loads(resp.read().decode("utf-8"))
            assert resp.status == 200
            assert resp.getheader("Cache-Control") == "no-store"
            assert r27["zero_pii"] is True
            assert r27["mrot"]["gross_rub"] in (27_093, 28_935)
            assert "policy_effective_date" in r27["hh_api_pivot"]
            assert r27["model_provenance"]["origin_tier"] == "local_heuristic"
            assert "log_sha256" in r27["oversight_summary"]
            assert r27["oversight_summary"]["summary"]["oversight_events_count"] >= 1
            assert r27["screening_gaps"]["checked_cards"] >= 1

            # GET /api/export/oversight-log
            conn.request("GET", "/api/export/oversight-log", headers=auth)
            resp = conn.getresponse()
            ov = json.loads(resp.read().decode("utf-8"))
            assert resp.status == 200
            assert "hh_agent_oversight_log.json" in (resp.getheader("Content-Disposition") or "")
            assert ov["zeroPii"] is True
            assert ov["merkle_root_sha256"] == r27["oversight_summary"]["merkle_root_sha256"]
            assert ov["log_sha256"] == r27["oversight_summary"]["log_sha256"]
            assert profile.email not in json.dumps(ov, ensure_ascii=False)
        finally:
            conn.close()
    finally:
        server.shutdown()
        server.server_close()


def test_console_notifier_and_agent_card_redact_pii(capsys: pytest.CaptureFixture[str]) -> None:
    now = datetime(2026, 12, 31, tzinfo=UTC)
    vac = Vacancy(
        "v_pii",
        "emp_pii",
        "recruiter@example.org",
        "Lead Python +7 (999) 555-44-33 @hr_bot",
        "Москва",
        "remote",
        "Backend",
        ("Python",),
        "Python",
        now,
    )
    formatted = ConsoleNotifier._format_card(vac, 0.85, "secret letter body")
    assert "recruiter@example.org" not in formatted
    assert "555-44-33" not in formatted
    assert "@hr_bot" not in formatted
    assert "secret letter body" not in formatted
    assert "letter_chars: 18" in formatted

    profile_path = ROOT / "data" / "fixtures" / "candidate_profile.example.json"
    profile = load_candidate_profile(profile_path)
    capsys.readouterr()
    assert cli_main(["agent-card", "--profile", str(profile_path)]) == 0
    out = capsys.readouterr().out
    parsed = json.loads(out)
    assert "agentCard" in parsed and "verifiableCredentials" in parsed
    assert profile.email not in out
    assert profile.phone not in out


def test_auto_cycle_readiness_2027_and_404_fallback(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    mod = _load_auto_cycle()
    env_file = tmp_path / ".env"
    env_file.write_text("HH_AGENT_MCP_TOKEN=tok_test\n", encoding="utf-8")

    monkeypatch.setattr(
        mod.check_runtime,
        "diagnose",
        lambda *_a, **_kw: {"ok": True, "dashboard": "ok", "manual_submission": True, "hh_token_present": False},
    )
    monkeypatch.setattr(mod, "read_mcp_token", lambda _p: "tok_test")

    def fake_get_ok(_port: int, path: str, _token: str = "") -> dict[str, Any]:
        if path == "/api/inbox/status":
            return {"state": "watching", "pending": 0, "processed": 1, "duplicates": 0, "invalid": 0, "retrying": 0}
        if path == "/api/state":
            return {"funnel": {"total_vacancies": 1, "by_state": {}}, "review_items": [], "kanban": {"columns": {}}}
        if path == "/api/ghost-jobs/scan":
            return {"scanned": 1, "flagged": 0}
        if path == "/api/readiness-2027":
            return {
                "mrot": {"year": 2027, "gross_rub": 28_935, "is_2027_rate": True},
                "model_provenance": {"origin_tier": "local_heuristic", "is_local": True, "ru_cloud_allowlisted": True},
                "oversight_summary": {
                    "summary": {"oversight_events_count": 3},
                    "merkle_tree_size": 5,
                    "log_sha256": "a" * 64,
                },
                "screening_gaps": {"checked_cards": 1, "cards_with_gaps": 0},
            }
        raise RuntimeError(f"Unexpected {path}")

    monkeypatch.setattr(mod, "_get_json", fake_get_ok)
    rep = mod.run_auto_cycle(env_file=env_file, no_docker_exec=True, skip_clients=True, out_path=None)
    assert rep["ok"] is True
    assert rep["readiness_2027"]["available"] is True
    assert rep["readiness_2027"]["mrot"]["gross_rub"] == 28_935
    assert rep["readiness_2027"]["oversight_summary"]["summary"]["oversight_events_count"] == 3
    assert rep["readiness_2027"]["screening_gaps"] == {"checked_cards": 1, "cards_with_gaps": 0}

    def fake_get_404(_port: int, path: str, _token: str = "") -> dict[str, Any]:
        if path == "/api/readiness-2027":
            raise RuntimeError("HTTP_404")
        return fake_get_ok(_port, path, _token)

    monkeypatch.setattr(mod, "_get_json", fake_get_404)
    rep_old = mod.run_auto_cycle(env_file=env_file, no_docker_exec=True, skip_clients=True, out_path=None)
    assert rep_old["ok"] is True
    assert rep_old["readiness_2027"] == {"available": False}
