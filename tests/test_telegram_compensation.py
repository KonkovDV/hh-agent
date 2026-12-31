"""Различаем оплату труда, дополнительные выплаты и суммы вне месячной ставки."""

from __future__ import annotations

import pytest

from hh_agent.application.radar_tools import TelegramVacancyParser, VacancyRedFlagDetector
from hh_agent.domain.models import SalaryRange
from hh_agent.interfaces.mcp_server import MCPToolRegistry


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("Оклад 210 000 руб., премия до 90 000 ₽ gross", SalaryRange(210_000, 210_000)),
        ("Премия до 90 000 ₽ + оклад 210 000 руб. до вычета налогов", SalaryRange(210_000, 210_000, gross=True)),
        ("ДМС на 300 000 ₽. Зарплата от 220к net", SalaryRange(220_000)),
        ("Бонус $1000, оклад 180 000 RUB", SalaryRange(180_000, 180_000)),
        ("Оклад 210 000 ₽ и бонус до 90 000 ₽", SalaryRange(210_000, 210_000)),
        ("Вилка от 220 до 310 тыс. руб., gross", SalaryRange(220_000, 310_000, gross=True)),
        ("до 300 000 RUB", SalaryRange(None, 300_000)),
        ("Оклад\t 210\u202f000 руб.   и   бонус до 90\u00a0000 ₽", SalaryRange(210_000, 210_000)),
        ("до 250к", SalaryRange(None, 250_000)),
        ("до $4500", SalaryRange(None, 4_500, "USD")),
        ("от 3 000 до 4 500 EUR", SalaryRange(3_000, 4_500, "EUR")),
        ("Оклад 210 000 руб. премия до 90 000 ₽", SalaryRange(210_000, 210_000)),
        ("Оклад 190 000 ₽, 230 000 ₽ с учётом переменной части", SalaryRange(190_000, 190_000)),
        ("от 1 200 000 ₽", SalaryRange(1_200_000)),
        ("от 950 000 до 1 200 000 ₽", SalaryRange(950_000, 1_200_000)),
        ("ДМС, удалённо, 300 000 руб. на руки. Укажите предыдущую зарплату.", SalaryRange(300_000, 300_000)),
        ("График 10-19, 300 000 руб. на руки", SalaryRange(300_000, 300_000)),
        ("График 10-19 зарплата 300 000 руб.", SalaryRange(300_000, 300_000)),
        ("Стаж от 10 лет с зарплатой 200 000 руб.", SalaryRange(200_000, 200_000)),
        ("от 180 000 руб. до 220 000 руб.", SalaryRange(180_000, 220_000)),
        ("Удалённо, 230 000 — 310 000 ₽, gross", SalaryRange(230_000, 310_000, gross=True)),
    ],
)
def test_contract_pay(line: str, expected: SalaryRange) -> None:
    parsed = TelegramVacancyParser().parse_raw_post(f"Python Developer\n{line}")
    assert parsed.vacancy.salary == expected
    assert "SALARY_NOT_FOUND" not in parsed.parsing_warnings
    codes = {f.code for f in VacancyRedFlagDetector().analyze(parsed.vacancy).findings}
    assert ("CEILING_ONLY_SALARY_FORK" in codes) == (expected.from_amount is None)


@pytest.mark.parametrize(
    "line",
    [
        "ДМС на 300 000 ₽",
        "ДМС до 300 000 ₽",
        "Компенсация питания до 15 000 руб.",
        "Премия до 90 000 ₽",
        "Бюджет на обучение от 100 000 руб.",
        "Предыдущий оклад 180 000 рублей",
        "График 10–19, команда от 20 человек",
        "Ставка 15 000 ₽ за смену",
        "Доход 3 600 000 руб. в год",
        "Зарплата $65000/year",
        "Стоимость обучения 150 000 ₽",
        "Зарплата от 400 000 KZT",
        "Оклад 170 000 ₽, оклад 190 000 ₽",
        "от 250 000 до 190 000 руб.",
    ],
)
def test_non_monthly_amounts_are_not_salary(line: str) -> None:
    parsed = TelegramVacancyParser().parse_raw_post(f"Python Developer\n{line}")
    assert parsed.vacancy.salary is None
    assert "SALARY_NOT_FOUND" in parsed.parsing_warnings
    codes = {f.code for f in VacancyRedFlagDetector().analyze(parsed.vacancy).findings}
    assert "VAGUE_COMPENSATION_NO_FORK" in codes
    assert "CEILING_ONLY_SALARY_FORK" not in codes


def test_mcp_salary_and_flags_agree() -> None:
    registry = MCPToolRegistry()
    result = registry.call_tool("parse_telegram_vacancy", {
        "raw_text": "Python Developer\nОклад 210 000 руб. на руки, премия до 90 000 ₽ gross. Укажите предыдущую зарплату.",
    })
    assert result["salary"] == {"from_amount": 210_000, "to_amount": 210_000, "currency": "RUR", "gross": False}
    assert {item["code"] for item in result["red_flags"]["findings"]} == {"SALARY_HISTORY_QUESTION"}
