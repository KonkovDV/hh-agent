import json
from datetime import UTC, datetime
from typing import Any

import pytest

from hh_agent.application.radar_tools import TelegramVacancyParser, VacancyRedFlagDetector, parse_hh_jobposting_html
from hh_agent.interfaces.web_dashboard import _build_jd_vacancy

NOW = datetime(2026, 12, 29, 14, 30, tzinfo=UTC)


def saved(**fields: Any) -> str:
    job = {"@type": "JobPosting", "title": ".NET Developer", "description": "C# и .NET", **fields}
    return '<script type="application/ld+json">' + json.dumps({"@graph": [job]}) + "</script>"


@pytest.mark.parametrize(("deadline", "status"), [
    ("2026-12-29", "OPEN"),
    ("2026-12-29T12:00:00Z", "CLOSED_EXPIRED"),
    ("2026-12-29T17:31:00+03:00", "OPEN"),
    ("2026-02-30", "UNKNOWN_DATES"),
    ("not a date", "UNKNOWN_DATES"),
    ({"date": "2099-01-01"}, "UNKNOWN_DATES"),
])
def test_saved_deadlines(deadline: Any, status: str) -> None:
    result = parse_hh_jobposting_html(saved(validThrough=deadline), now=NOW)
    assert result["status"] == status
    assert result["is_open"] == (status == "OPEN")
    assert result["vacancy"].archived == (status != "OPEN")


def test_salary_basis_currency_and_interval() -> None:
    def amount(**value: Any) -> str:
        return saved(baseSalary={"currency": "RUB", "value": value})

    vacancy = _build_jd_vacancy({"description": amount(maxValue=310000, unitText="MONTH")})
    assert vacancy.salary and vacancy.salary.gross and vacancy.salary.to_amount == 310000
    assert vacancy.salary.from_amount is None
    for page in (amount(value=900000, unitText="YEAR"), amount(value="NaN"), amount(minValue=450000, maxValue=200000)):
        assert _build_jd_vacancy({"description": page}).salary is None
    vacancy = _build_jd_vacancy({"description": amount(value=220000).replace(".NET Developer", "Developer net")})
    assert vacancy.salary and not vacancy.salary.gross


def test_web_saved_posting_respects_manual_review() -> None:
    page = saved(identifier="../../test")
    url = "https://example.org/response"
    vacancy = _build_jd_vacancy({"description": page, "has_test": True, "url": url})
    assert vacancy.has_test and vacancy.response_url == url
    assert "/" not in vacancy.vacancy_id
    assert _build_jd_vacancy({"description": saved(description="Тестовое задание")}).has_test
    with pytest.raises(ValueError):
        _build_jd_vacancy({"description": page, "has_test": "false"})
    assert _build_jd_vacancy({"description": "<html>sign in</html>"}).archived


def test_plain_text_ceiling_keeps_only_upper_bound() -> None:
    parser = TelegramVacancyParser()
    vacancy = parser.parse_raw_post("Python Developer\nдо 190500 ₽ gross").vacancy
    assert vacancy.salary and vacancy.salary.from_amount is None and vacancy.salary.to_amount == 190500
    assert "CEILING_ONLY_SALARY_FORK" in {f.code for f in VacancyRedFlagDetector().analyze(vacancy).findings}
    ranged = parser.parse_raw_post("Python Developer\nот 120500 до 190500 ₽ gross").vacancy
    assert ranged.salary and (ranged.salary.from_amount, ranged.salary.to_amount) == (120500, 190500)
    assert "CEILING_ONLY_SALARY_FORK" not in {f.code for f in VacancyRedFlagDetector().analyze(ranged).findings}
