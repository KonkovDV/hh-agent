import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from hh_agent.application.radar_tools import TelegramVacancyParser
from hh_agent.application.requirements import extract_requirements, searchable_terms
from hh_agent.domain.models import Vacancy

CASES = json.loads(Path(__file__).with_name("negation_parity_cases.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize(("text", "skills"), CASES)
def test_skills_agree_across_post_requirements_and_index(text, skills):
    expected = set(skills)
    vacancy = TelegramVacancyParser().parse_raw_post("Разработчик\n" + text).vacancy
    assert set(vacancy.key_skills) == expected
    assert {s for req in extract_requirements(vacancy) for s in req.required_skills} == expected
    assert searchable_terms(vacancy) == (expected, expected)


@pytest.mark.parametrize("text", ["MCP желателен, но не обязателен.", "MCP не обязателен.", "MCP не критично.", "MCP не помешает.", "MCP не будет лишним."])
def test_optional_agent_skill_does_not_become_a_hard_requirement(text):
    vacancy = TelegramVacancyParser().parse_raw_post("Разработчик\n" + text).vacancy
    assert [(r.required_skills, r.is_mandatory) for r in extract_requirements(vacancy)
            if r.required_skills] == [(("mcp",), False)]


def test_prefix_negation_filters_conflicting_key_skills_and_preserves_mandatory_flags():
    vac = Vacancy(
        vacancy_id="v_rt_1",
        employer_id="e_rt_1",
        employer_name="Учебная Компания",
        title="Backend Engineer",
        area="Москва",
        work_format="remote",
        professional_role="Разработчик",
        key_skills=("Python", "RAG", "PHP", "Java"),
        description="Нужен Python. Без RAG и PHP. Без опыта работы с Java.",
        published_at=datetime(2027, 1, 1, tzinfo=UTC),
    )
    assert {s for req in extract_requirements(vac) for s in req.required_skills} == {"python"}
    assert searchable_terms(vac) == ({"python"}, {"python"})

    mixed_mand = TelegramVacancyParser().parse_raw_post(
        "Разработчик\nЖелательно:\nGo.\nОбязательно FastAPI и не требуется Kubernetes."
    ).vacancy
    by_skill = {s: r.is_mandatory for r in extract_requirements(mixed_mand) for s in r.required_skills}
    assert by_skill == {"go": False, "fastapi": True}

    mixed_opt = TelegramVacancyParser().parse_raw_post(
        "Разработчик\nЖелательно: Python и не требуется Java, Go."
    ).vacancy
    by_opt = {s: r.is_mandatory for r in extract_requirements(mixed_opt) for s in r.required_skills}
    assert by_opt == {"python": False, "go": False}


def test_parenthetical_negation_leaves_tenure_intact():
    from hh_agent.application.nlp_guard import is_negated

    vac = TelegramVacancyParser().parse_raw_post(
        "Разработчик\nОбязательно Python, Docker и опыт от 3 лет (не требуется знание Java)."
    ).vacancy
    assert any(r.min_years == 3 and r.is_mandatory for r in extract_requirements(vac))
    assert is_negated("PHP и Java не требуются.", 0) is True
    assert is_negated("Знаю Python и не использую PHP", 5) is False
    assert is_negated("Python (не требуется знание Java)", 0) is False
