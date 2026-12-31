"""Тесты AntiSlopLinter, PIIRedactor и EmployerChatCoPilot."""

from __future__ import annotations

from datetime import UTC, datetime

from hh_agent.application.chat_copilot import EmployerChatCoPilot
from hh_agent.application.cover_letter import AntiSlopLinter
from hh_agent.application.pii import PIIRedactor
from hh_agent.domain.models import ApplicationPolicy, ChatQuestion, Vacancy
from hh_agent.infrastructure.llm_providers import LocalHeuristicLLMProvider
from hh_agent.infrastructure.loaders import load_candidate_profile


def test_pii_redactor_masks_and_restores() -> None:
    redactor = PIIRedactor()
    src = "Меня зовут Алексей Смирнов, почта a.smirnov@example.ru, тел. +7 (999) 123-45-67, tg @alex_smirnov_dev и https://t.me/alex_smirnov_dev."
    res = redactor.redact(src, known_names=["Алексей Смирнов"])
    assert "Алексей" not in res.text
    assert "Смирнов" not in res.text
    assert "a.smirnov@example.ru" not in res.text
    assert "999" not in res.text
    assert "@alex_smirnov_dev" not in res.text
    assert "t.me/alex_smirnov_dev" not in res.text
    assert redactor.restore(res.text, res.mapping) == src

    # Hex-ID слотов резюме и SHA-256 не должны ложно маскироваться как телефон
    hex_slot = "a89991234567b0c1d2e3f4a5b6c7d8e9f01234"
    sha_hex = "059a4eae95565ad11b99c87570fb3874e0b28a5a4be74876b97e2213857de412"
    mixed = f"resume_id={hex_slot} sha={sha_hex} phone=89997654321 intl=+44 20 7946 0958"
    res_hex = redactor.redact(mixed)
    assert hex_slot in res_hex.text
    assert sha_hex in res_hex.text
    assert "89997654321" not in res_hex.text
    assert "7946 0958" not in res_hex.text
    assert redactor.restore(res_hex.text, res_hex.mapping) == mixed


def test_anti_slop_linter_detects_all_violations() -> None:
    profile = load_candidate_profile("data/fixtures/candidate_profile.example.json")
    policy = ApplicationPolicy(cover_letter_min_chars=100, cover_letter_max_chars=500, max_jd_ngram_overlap=0.25)
    linter = AntiSlopLinter(policy)
    vacancy = Vacancy(
        vacancy_id="vl1",
        employer_id="el1",
        employer_name="ACME",
        title="Python Dev",
        area="Москва",
        work_format="remote",
        professional_role="Программист, разработчик",
        key_skills=("Python",),
        description="Разработка отказоустойчивых распределённых систем хранения финансовых транзакций на базе облачной инфраструктуры.",
        published_at=datetime(2026, 12, 25, tzinfo=UTC),
    )

    bad_letter = (
        "С огромным интересом ознакомился с вакансией. Я командный игрок и владею Java и Terraform. "
        "Разработка отказоустойчивых распределённых систем хранения финансовых транзакций — моя цель."
    )
    res = linter.lint(bad_letter, vacancy, profile)
    assert res.passed is False
    assert res.ai_slop_hits
    assert res.jd_overlap_ratio > 0.25
    assert "java" in res.ungrounded_skills
    assert "terraform" in res.ungrounded_skills

    short_res = linter.lint("Короткое письмо.", vacancy, profile)
    assert short_res.passed is False
    assert any("TOO_SHORT" in i for i in short_res.issues)


def test_chat_copilot_answers_from_facts_or_escalates() -> None:
    profile = load_candidate_profile("data/fixtures/candidate_profile.example.json")
    copilot = EmployerChatCoPilot(LocalHeuristicLLMProvider())

    tech = copilot.draft_reply(ChatQuestion("v1", "Расскажите про ваш опыт с Docker и Python?"), profile)
    assert tech.needs_human_escalation is False
    assert tech.sla_minutes == 15
    assert tech.cited_fact_ids

    salary = copilot.draft_reply(ChatQuestion("v1", "Какие у вас ожидания по зарплате net?"), profile)
    assert salary.needs_human_escalation is True
    assert salary.escalation_reason == "SENSITIVE_TOPIC:SALARY_NEGOTIATION"

    unknown = copilot.draft_reply(ChatQuestion("v1", "Есть ли у вас сертификат по SAP ABAP?"), profile)
    assert unknown.needs_human_escalation is True
    assert unknown.escalation_reason == "NO_VERIFIED_FACT_FOUND"
