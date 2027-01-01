import pytest

from hh_agent.application.radar_tools import TelegramVacancyParser
from hh_agent.application.requirements import extract_requirements, searchable_terms


@pytest.mark.parametrize(("text", "expected"), [
    ("Нужны Python и Docker, RAG и MCP не требуются.", {"python", "docker"}),
    ("RAG и MCP не требуются. MCP нужен во втором проекте.", {"mcp"}),
    ("Нужен Python, Java не нужна.", {"python"}),
    ("Model Context Protocol и RAG не требуются. Нужен Docker.", {"docker"}),
    ("Java, C++ и C# не нужны.", set()),
    ("Python, Java и Docker не нужны.", set()),
    ("Docker is not required but Python is mandatory.", {"python"}),
    ("RAG не нужен, но MCP обязателен.", {"mcp"}),
    ("Python не использовал, Docker знаю.", {"docker"}),
    ("Python не только нужен, но и обязателен.", {"python"}),
    ("Без RAG. Нужен Model Context Protocol.", {"mcp"}),
])
def test_skills_agree_across_post_requirements_and_index(text, expected):
    vacancy = TelegramVacancyParser().parse_raw_post("Разработчик\n" + text).vacancy
    assert set(vacancy.key_skills) == expected
    assert {s for req in extract_requirements(vacancy) for s in req.required_skills} == expected
    assert searchable_terms(vacancy) == (expected, expected)


@pytest.mark.parametrize("text", ["MCP желателен, но не обязателен.", "MCP не обязателен."])
def test_optional_agent_skill_does_not_become_a_hard_requirement(text):
    vacancy = TelegramVacancyParser().parse_raw_post("Разработчик\n" + text).vacancy
    assert [(r.required_skills, r.is_mandatory) for r in extract_requirements(vacancy)
            if r.required_skills] == [(("mcp",), False)]
