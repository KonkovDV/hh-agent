"""Экспресс-разбор. Высокая оценка навыков сама по себе не разрешает подготовку письма."""

from __future__ import annotations

import json
import threading
import urllib.request
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from hh_agent.application.cover_letter import CoverLetterGenerator
from hh_agent.application.express import analyze_vacancy_express
from hh_agent.application.mirror_judge import MirrorHHJudge
from hh_agent.application.scoring import ResumeSlotSelector
from hh_agent.domain.models import ApplicationPolicy, CandidateProfile, Vacancy
from hh_agent.infrastructure.loaders import load_candidate_profile, load_vacancies
from hh_agent.infrastructure.storage_sqlite import SQLiteStateRepository
from hh_agent.interfaces.cli import main
from hh_agent.interfaces.web_dashboard import create_web_dashboard_server

FIXTURES = Path(__file__).resolve().parents[1] / "data" / "fixtures"
NOW = datetime(2026, 12, 26, 15, tzinfo=UTC)


@pytest.fixture
def profile() -> CandidateProfile:
    return load_candidate_profile(FIXTURES / "candidate_profile.example.json")


@pytest.fixture
def vacancy() -> Vacancy:
    fixtures = load_vacancies(FIXTURES / "sample_vacancies_osint.json")
    return next(v for v in fixtures if v.vacancy_id == "osint_fintech_fresh")


def assert_no_letter(result: dict[str, Any], reason: str) -> None:
    assert result["decision_reason"] == reason
    assert result["next_steps"] and not result["verdict"].startswith("APPLY_")
    letter = result["cover_letter"]
    assert not letter["text"] and not letter["cited_fact_ids"] and not letter["evidence"]
    assert letter["status"] in {"withheld", "rejected"}
    assert "отправьте отклик" not in " ".join(result["next_steps"])


def test_archive_exits_before_ranking(
    vacancy: Vacancy, profile: CandidateProfile, monkeypatch: pytest.MonkeyPatch,
) -> None:
    selector = Mock(side_effect=AssertionError("Для архива оценка не нужна"))
    monkeypatch.setattr(ResumeSlotSelector, "select", selector)
    result = analyze_vacancy_express(replace(vacancy, archived=True), profile, now=NOW)
    assert result["verdict"] == "HARD_FILTERED"
    assert all(value is None for value in result["scores"].values())
    assert_no_letter(result, "ARCHIVED")
    selector.assert_not_called()


@pytest.mark.parametrize(
    "changes, reason",
    [
        ({"has_test": True}, "EMPLOYER_TEST_REQUIRED"),
        ({"response_url": "https://example.invalid/form"}, "EXTERNAL_RESPONSE_URL"),
        ({"description": "Оплатите обучение. Требуются Python, SQL, Docker."}, "PAYMENT_FROM_CANDIDATE"),
    ],
)
def test_manual_review_skips_external_provider_and_draft(
    profile: CandidateProfile, vacancy: Vacancy, changes: dict[str, Any], reason: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    external, draft = Mock(), Mock()
    monkeypatch.setattr(CoverLetterGenerator, "draft", draft)
    result = analyze_vacancy_express(replace(vacancy, **changes), profile, llm=external, now=NOW)
    assert result["verdict"] == "NEEDS_CLARIFICATION"
    assert_no_letter(result, reason)
    assert not external.mock_calls
    draft.assert_not_called()


def test_missing_criteria_preserve_unknown_score(profile: CandidateProfile, vacancy: Vacancy) -> None:
    unknown = replace(vacancy, title="Специалист", description="Описание уточняется.", key_skills=())
    result = analyze_vacancy_express(unknown, profile, now=NOW)
    assert_no_letter(result, "NO_CRITERIA")
    assert result["scores"]["judge"] is None and result["twin_summary"] is None


@pytest.mark.parametrize(
    "options, reason",
    [
        ({"min_tier1_score": 1.0}, "TIER1_BELOW_MIN"),
        ({"cover_letter_min_chars": 5000}, "ANTI_SLOP_FAILED"),
        ({"max_daily_applications": 0}, "NOTARY_REJECTED"),
    ],
)
def test_policy_can_block_a_strong_match(
    profile: CandidateProfile, vacancy: Vacancy, options: dict[str, Any], reason: str,
) -> None:
    result = analyze_vacancy_express(vacancy, profile, policy=ApplicationPolicy(**options), now=NOW)
    assert result["scores"]["judge"] == 1.0
    assert_no_letter(result, reason)


def test_one_pass_with_traceable_facts(
    profile: CandidateProfile, vacancy: Vacancy, monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []
    for owner, method in [(ResumeSlotSelector, "select"), (MirrorHHJudge, "evaluate")]:
        original = getattr(owner, method)

        def count(*args: Any, func: Any = original, name: str = method, **kwargs: Any) -> Any:
            calls.append(name)
            return func(*args, **kwargs)

        monkeypatch.setattr(owner, method, count)

    result = analyze_vacancy_express(vacancy, profile, now=NOW)
    assert calls == ["select", "evaluate"]
    assert result["verdict"] == "APPLY_STRONG"
    letter = result["cover_letter"]
    assert letter["status"] == "draft" and letter["text"] and letter["lint_passed"]
    assert letter["cited_fact_ids"] == [e["fact_id"] for e in letter["evidence"]] != []
    facts = {fact.fact_id: fact.exact_claim for fact in profile.evidence_facts}
    for item in letter["evidence"]:
        assert item["criteria"] and item["exact_claim"] == facts[item["fact_id"]]


def test_low_fit_cli(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["express", "--vacancy-id", "osint_csp_data", "--now", NOW.isoformat()]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["verdict"] == "SKIP_OR_LOW_FIT"
    assert_no_letter(result, "JUDGE_SKIP")


def test_express_web_requires_review_for_external_form(
    profile: CandidateProfile, vacancy: Vacancy, tmp_path: Path,
) -> None:
    server, runtime = create_web_dashboard_server(
        policy=ApplicationPolicy(), profile=profile, db_path=tmp_path / "web.db",
        review_dir=tmp_path / "review", port=0, llm_mode="heuristic",
    )
    runner = threading.Thread(target=server.serve_forever, daemon=True)
    runner.start()
    try:
        base = f"http://127.0.0.1:{server.server_port}"
        with urllib.request.urlopen(base, timeout=3) as response:
            page = response.read().decode()
        for field in ("express-result", "express-url", "express-test"):
            assert f'id="{field}"' in page
        payload = {"description": vacancy.description, "url": "https://example.invalid/jobs"}
        request = urllib.request.Request(
            base + "/api/express", data=json.dumps(payload).encode(),
            headers={"X-HH-Agent-CSRF": runtime.csrf_token, "Content-Type": "application/json"},
        )
        with urllib.request.urlopen(request, timeout=5) as response:
            result = json.load(response)
        assert result["tier0"]["requires_human"]
        assert_no_letter(result, "EXTERNAL_RESPONSE_URL")
        assert not list((tmp_path / "review").iterdir())
        with SQLiteStateRepository(tmp_path / "web.db") as repo:
            assert repo.list_vacancies() == [] and repo.list_applications() == []
            assert repo.verify_audit_chain()[:2] == (True, 0)
    finally:
        server.shutdown()
        server.server_close()
        runner.join(timeout=3)
