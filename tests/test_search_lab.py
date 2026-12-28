"""Контракты локального сравнения поиска."""

import json
from dataclasses import replace
from datetime import UTC, datetime

import pytest

from hh_agent.application.search_lab import compare_search
from hh_agent.domain.models import ApplicationPolicy, Vacancy
from hh_agent.infrastructure.loaders import load_candidate_profile
from hh_agent.interfaces.cli import main

NOW = datetime(2026, 12, 26, 15, tzinfo=UTC)
PROFILE = load_candidate_profile("data/fixtures/candidate_profile.example.json")
ROLE = PROFILE.resume_slots[0].title
BASE = Vacancy(
    "first", "synth", "Учебная компания", ROLE, "Москва", "remote", "Разработчик",
    ("Python",), "Нужен Python.", NOW,
)
ALIAS = replace(BASE, vacancy_id="alias", title="Инженер", key_skills=("Питон",))
BODY = replace(ALIAS, vacancy_id="body", key_skills=(), description="Требования: Python.")


def test_search_expands_once_per_id_and_pads_empty_slots() -> None:
    items = [BODY, BASE, ALIAS, ALIAS, replace(BASE, vacancy_id="neg", title="Инженер", description="Python не требуется.")]
    result = compare_search(items, PROFILE, ApplicationPolicy(), k=4, budget=4, now=NOW)
    assert result == compare_search(items[::-1], PROFILE, ApplicationPolicy(), k=4, budget=4, now=NOW)
    assert result["strict"]["q_at_k"] == 0.25
    assert result["strict"]["empty"] == 3
    after = result["expanded"]
    assert after["checked"] == 3 and after["empty"] == 1
    assert after["q_at_k"] == 0.75 and after["full_at_k"] == 3
    assert [hit["wave"] for hit in after["results"]] == ["title", "skills", "description"]
    assert after["results"][1]["matched_terms"] == ("python",)
    assert PROFILE.email not in json.dumps(result, ensure_ascii=False)


def test_search_respects_policy_ambiguity_and_stopping_rule() -> None:
    items = [
        BASE, ALIAS, BODY, replace(BODY, archived=True),
        replace(BODY, vacancy_id="test", has_test=True),
        replace(BODY, vacancy_id="old", archived=True),
        replace(BODY, vacancy_id="link", response_url="https://example.org"),
        replace(BODY, vacancy_id="banned", employer_id="blocked"),
    ]
    policy = ApplicationPolicy(blacklisted_employers=("blocked",))
    result = compare_search(items, PROFILE, policy, k=1, budget=4, now=NOW)
    assert result["expanded"] == result["strict"]
    assert result["waves"] == [{"wave": "title", "found": 1, "checked": 1}]
    assert result["excluded"] == {
        "CONFLICTING_ID": 1, "EMPLOYER_TEST_REQUIRED": 1, "ARCHIVED": 1,
        "EXTERNAL_RESPONSE_URL": 1, "BLACKLISTED_EMPLOYER": 1,
    }
    with pytest.raises(ValueError):
        compare_search([], PROFILE, policy, k=5, budget=4, now=NOW)


def test_inconclusive_or_optional_requirements_do_not_count_as_full_matches() -> None:
    empty = replace(BASE, title="Консультант", description="", key_skills=())
    profile = replace(PROFILE, resume_slots=(replace(PROFILE.resume_slots[0], title="Консультант"),))
    optional = replace(empty, vacancy_id="plus", description="Будет плюсом Python.")
    result = compare_search([empty, optional, BODY], profile, ApplicationPolicy(), k=2, budget=2, now=NOW)
    assert result["expanded"]["checked"] == 2 and result["excluded"] == {"REVIEW": 1}
    assert result["expanded"]["full_at_k"] == 0
    assert result["expanded"]["results"][0]["mandatory"] == 0
    assert result["expanded"]["empty"] == 1


def test_search_lab_cli_replays_offline_fixture(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["search-lab"]) == 0
    snapshot = json.loads(capsys.readouterr().out)
    assert snapshot["strict"]["q_at_k"] == 0.4
    assert snapshot["expanded"]["full_at_k"] == 3
    assert main(["search-lab", "--k", "0"]) == 1
