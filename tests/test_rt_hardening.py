"""Regression coverage for the release audit. No live keys, profiles or services."""

import json
import sqlite3
from datetime import timedelta

import pytest

from hh_agent.application.express import analyze_vacancy_express
from hh_agent.application.monetization import build_consultant_client_dossier_html
from hh_agent.application.nlp_guard import extract_positive_tech_terms
from hh_agent.application.pii import PIIRedactor
from hh_agent.application.resume_adapter import compute_keyword_gap_diff
from hh_agent.application.scoring import PARSER_SYNONYM_MAP, PARSER_TECH_TERMS
from hh_agent.domain.models import ApplicationRecord, ApplicationState, utc_now
from hh_agent.infrastructure.runtime_config import import_resume_text_to_profile
from hh_agent.infrastructure.storage_sqlite import SQLiteStateRepository
from hh_agent.interfaces.mcp_server import MCPToolRegistry
from hh_agent.interfaces.protocol_2027 import build_a2a_agent_card, verify_agent_card_signature
from hh_agent.interfaces.web_dashboard import _build_jd_vacancy
from hh_agent.safety.vc_eddsa_jcs import ed25519_public_key_from_seed, generate_ed25519_seed


def test_agent_skills_across_import_express_and_dossier():
    profile = import_resume_text_to_profile(
        "Инженер ИИ\nНавыки: Model Context Protocol, RAG, LangGraph, A2A, ИИ-агенты."
        "\nИнтеграция MCP, RAG и LangGraph."
    )
    vacancy = _build_jd_vacancy({
        "title": "AI",
        "description": "Удаленно. Зарплата 300000 руб. Нужны MCP, RAG, A2A, LLM-agents и agent orchestration.",
    })
    expected = {"a2a", "mcp", "rag", "llm-agents", "orchestration"}
    assert expected <= profile.all_known_skills()
    assert set(vacancy.key_skills) == expected
    diff = compute_keyword_gap_diff(vacancy, profile)
    assert diff == analyze_vacancy_express(vacancy, profile)["keyword_gap_diff"]
    assert set(diff["exact_matches"]) == expected and diff["genuine_gaps"] == []
    html, _ = build_consultant_client_dossier_html(vacancy, profile)
    assert all(f">{skill}<" in html for skill in expected)


def test_compound_terms_and_slashes_explain_multidomain_dev_change():
    assert extract_positive_tech_terms("ROS 2, REST-Assured, Python/Bash/C++", PARSER_TECH_TERMS, PARSER_SYNONYM_MAP) == {
        "ros2", "rest-assured", "python", "bash", "c++",
    }


def test_pii_names_links_ids_and_dates_round_trip():
    redactor = PIIRedactor(["Иван Ток", "Пётр Арм"])
    plain = "Поток данных, токен, Фармацевтика. vac-89991234567 abcd-79991234567 7 2027-01-01 12:34 @abcd"
    assert redactor.redact(plain).text == plain
    for private in ("Алексей", "Анна-Мария Петрова", "t.me/example", "hh.ru/resume/abc",
                    "spb.hh.ru/resume/abc", "vk.com/candidate", "habr.com/ru/users/example", "@abcde", "+7 999 111 22 33"):
        text = "Меня зовут " + private if private[0].isupper() else private
        result = redactor.redact(text)
        assert private not in result.text
        assert redactor.restore(result.text, result.mapping) == text
    assert PIIRedactor().redact("a" * 20000).text == "a" * 20000


def test_purge_rolls_back_before_external_cleanup(tmp_path):
    with SQLiteStateRepository(tmp_path / "state.db") as repo:
        assert repo._conn.execute("PRAGMA secure_delete").fetchone()[0] == 1
        vac = _build_jd_vacancy({"title": "QA", "description": "Python"})
        repo.upsert_vacancy(vac)
        repo.save_application(ApplicationRecord(vac.vacancy_id, vac.employer_id, state=ApplicationState.APPROVED))
        repo.save_chat_message(vac.vacancy_id, "inbound", "private", [], False)
        repo.add_manual_queue(vac.vacancy_id, "review", "private")
        repo.add_clarification("question", "old")
        now = utc_now() + timedelta(days=15)
        fresh = repo.add_clarification("fresh", "keep", now=now)
        revoked = repo.add_clarification("revoked", "delete", now=now)
        repo.revoke_clarification(revoked)
        review = tmp_path / "review.md"
        review.write_text("private", encoding="utf-8")
        repo._conn.execute("CREATE TRIGGER fail BEFORE DELETE ON clarifications BEGIN SELECT RAISE(ABORT, 'stop'); END")
        with pytest.raises(sqlite3.IntegrityError):
            repo.purge_expired_data(14, now=now, review_dir=tmp_path)
        assert review.exists()
        assert repo._conn.execute("SELECT count(*) FROM chat_messages").fetchone()[0] == 1
        assert repo.list_manual_queue()[0].preview == "private"
        repo._conn.execute("DROP TRIGGER fail")
        report = repo.purge_expired_data(14, now=now, review_dir=tmp_path)
        assert report["purged_chat_messages"] == report["purged_manual_previews"] == 1
        assert report["purged_clarifications"] == 2
        assert repo.list_manual_queue()[0].preview == "" and not review.exists()
        assert [row["clarification_id"] for row in repo.list_clarifications()] == [fresh]
        with pytest.raises(ValueError):
            repo.purge_expired_data(-1)


def test_profiles_limit_both_listing_and_calls():
    full = MCPToolRegistry().list_tools()
    for profile, count in {"core": 8, "full": 28, "scout": 4, "analyst": 11, "prep": 13}.items():
        registry = MCPToolRegistry(tool_profile=profile)
        names = {tool["name"] for tool in registry.list_tools()}
        assert len(names) == count
        if profile == "core":
            assert registry.call_tool("discover_tools", {})["active"] == "core"
            assert len(json.dumps(registry.list_tools())) < len(json.dumps(full)) / 2
        for tool in full:
            if tool["name"] not in names:
                with pytest.raises(KeyError):
                    registry.call_tool(tool["name"], {})
    with pytest.raises(ValueError):
        MCPToolRegistry(tool_profile="wrong")


def test_agent_card_signature_is_detached_and_pinned(tmp_path, capsys):
    from hh_agent.interfaces.cli import main

    seed = generate_ed25519_seed()
    key = ed25519_public_key_from_seed(seed)
    profile = import_resume_text_to_profile("Python developer\nPython, Docker")
    unsigned = build_a2a_agent_card(profile)
    assert "signatures" not in unsigned and not verify_agent_card_signature(unsigned, key)
    card = build_a2a_agent_card(profile, signing_seed=seed)
    assert verify_agent_card_signature(json.loads(json.dumps(card, sort_keys=True)), key)
    assert not verify_agent_card_signature(card, ed25519_public_key_from_seed(generate_ed25519_seed()))
    assert not verify_agent_card_signature(dict(card, city="changed"), key)
    card["signatures"][0]["protected"] = "unknown"
    assert not verify_agent_card_signature(card, key)
    path = tmp_path / "test-seed"
    path.write_bytes(seed)
    assert main(["agent-card", "--signing-seed-file", str(path)]) == 0
    assert verify_agent_card_signature(json.loads(capsys.readouterr().out)["agentCard"], key)


def test_web_dashboard_facade_reexports_modular_web_package() -> None:
    from pathlib import Path

    from hh_agent.interfaces import web_dashboard
    from hh_agent.interfaces.web import jd_ingest, runtime, ui_assets

    assert web_dashboard._DashboardRuntime is runtime._DashboardRuntime
    assert web_dashboard._build_jd_vacancy is jd_ingest._build_jd_vacancy
    assert web_dashboard._DASHBOARD_JS is ui_assets._DASHBOARD_JS
    assert web_dashboard._render_dashboard_html is ui_assets._render_dashboard_html
    wd_path = Path(__file__).resolve().parents[1] / "src/hh_agent/interfaces/web_dashboard.py"
    assert len(wd_path.read_text(encoding="utf-8").splitlines()) < 1600


def test_aud03_aud07_aud13_acid_rollback_session_store_and_lowercase_name(tmp_path) -> None:
    import base64

    from hh_agent.domain.models import ApplicationPolicy, BanditArmStats
    from hh_agent.interfaces.mcp_http import SessionStore
    from hh_agent.interfaces.web.runtime import _DashboardRuntime

    # AUD-03: bandit_upsert_arm и kv_set участвуют в откате внешней транзакции
    with SQLiteStateRepository(tmp_path / "acid.db") as repo:
        arm = BanditArmStats("slot1:direct", "slot1", "direct", 2.0, 1.0, 0.6667, 1)
        with pytest.raises(RuntimeError, match="boom"), repo.transaction():
            repo.bandit_upsert_arm(arm)
            repo.kv_set("k_acid", "v_acid")
            raise RuntimeError("boom")
        assert repo.bandit_get_arms() == []
        assert repo.kv_get("k_acid") is None

    # AUD-07: ограниченный потокобезопасный SessionStore и атомарная замена mcp_registry без утечки пути
    store = SessionStore(ttl_sec=60.0, max_size=2)
    store.add("s1")
    store.add("s2")
    store.add("s3")
    assert len(store) == 2 and "s3" in store

    prof_path = tmp_path / "private" / "candidate_profile.json"
    prof_path.parent.mkdir(parents=True, exist_ok=True)
    profile = import_resume_text_to_profile("Python developer\nPython, Docker")
    rt = _DashboardRuntime(
        policy=ApplicationPolicy(),
        profile=profile,
        db_path=tmp_path / "web.db",
        review_dir=tmp_path / "review",
        profile_path=prof_path,
        enable_mcp=True,
    )
    old_reg = rt.mcp_registry
    b64_txt = base64.b64encode(b"Go developer\nGo, Kubernetes").decode("ascii")
    res = rt.upload_resume_file(filename="cv.txt", content_b64=b64_txt, persist=True)
    assert rt.mcp_registry is not old_reg
    assert res["persisted_to"] == "candidate_profile.json"
    assert str(tmp_path) not in str(res["persisted_to"])

    # AUD-13: регистронезависимая маскировка всех частей имени в CALLED_NAME_RE
    low = PIIRedactor().redact("Меня зовут иван петров, работаю с Python")
    assert "иван" not in low.text and "петров" not in low.text
    assert PIIRedactor.restore(low.text, low.mapping) == "Меня зовут иван петров, работаю с Python"
