"""Репетиция на синтетических текстах без подключения модели или мессенджера."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from hh_agent.application.interview_prep import InterviewPrepEngine
from hh_agent.infrastructure.interview import saved_interview
from hh_agent.infrastructure.notifiers import TelegramInteractiveBot, TelegramNotifier
from hh_agent.infrastructure.runtime_config import import_resume_text_to_profile
from hh_agent.infrastructure.storage_sqlite import SQLiteStateRepository
from hh_agent.interfaces.web_dashboard import _build_jd_vacancy

DATA = json.loads(Path(__file__).with_name("selection_cases.json").read_text(encoding="utf-8"))


@pytest.fixture
def training():
    profile = import_resume_text_to_profile(DATA["profiles"]["base"])
    vacancy = _build_jd_vacancy({
        "title": "Разработчик", "description": "Нужны Python и PostgreSQL.",
        "employer_name": "Учебная компания", "salary_from": 250000, "salary_to": 350000,
        "work_format": "remote",
    })
    with SQLiteStateRepository(":memory:") as repo:
        repo.upsert_vacancy(vacancy)
        yield repo, profile, vacancy


@pytest.mark.parametrize("role", ["hr", "technical", "manager", "ai"])
def test_interview_scope_revision_and_trace(training, role):
    repo, profile, vacancy = training
    vid = vacancy.vacancy_id
    repo.upsert_vacancy(replace(vacancy, vacancy_id="other", employer_id="other",
                                title="Посторонний пример", description="Нужен Kotlin."))
    trace = []
    pack = saved_interview(repo, profile, vid, role, trace=trace)
    assert len(trace) == 3 and all(set(step) == {"step", "count", "ms"} and step["ms"] >= 0 for step in trace)
    assert pack.brief.role == role and pack.brief.related_count == 0
    assert len({h.question for h in pack.brief.hypotheses}) == 10
    assert len(pack.brief.priorities) == 2
    assert any(q.question_id == "opening_" + role for q in pack.mock_questions)
    assert len({q.question_id for q in pack.mock_questions}) == len(pack.mock_questions)
    assert all(set(q.anchor_fact_ids) <= {f.fact_id for f in profile.evidence_facts} for q in pack.mock_questions)
    assert pack.revision == saved_interview(repo, profile, vid, role).revision
    changed = import_resume_text_to_profile(DATA["profiles"]["base"].replace("индекс", "составной индекс"))
    assert pack.revision != saved_interview(repo, changed, vid, role).revision
    assert "Посторонний пример" not in str(pack)
    with pytest.raises(ValueError):
        saved_interview(repo, profile, vid, "unsupported")


def test_topic_rubric_comparison_and_unconfirmed_metric(training):
    repo, profile, vacancy = training
    pack = saved_interview(repo, profile, vacancy.vacancy_id, "technical")
    q = next(q for q in pack.mock_questions if "postgres" in q.topic.lower())
    assess = InterviewPrepEngine().evaluate_mock_answer
    strong, weak = (assess(q, a, profile) for a in DATA["answers"])
    assert strong["score_10"] > weak["score_10"]
    assert "Цена решения" in strong["strengths"] and strong["next_step"] == "next"
    assert weak["measurements_to_check"] == ["99%"] and "источник" in weak["follow_up"]
    without_number = assess(q, DATA["answers"][1].replace(" на 99%", ""), profile)
    assert without_number["score_10"] == weak["score_10"] and not without_number["measurements_to_check"]
    padded = assess(q, DATA["answers"][1] * 12, profile)
    assert padded["score_10"] == weak["score_10"]
    assert "kafka" in assess(q, "Я внедрил Kafka", profile)["ungrounded_skills"]
    assert assess(q, "", profile)["score_10"] == 0
    with pytest.raises(ValueError):
        assess(q, "x" * 6001, profile)
    assert not repo.list_events(vacancy.vacancy_id)


def test_measurements_are_complete_and_bounded(training):
    repo, profile, vacancy = training
    question = saved_interview(repo, profile, vacancy.vacancy_id, "technical").mock_questions[0]
    assess = InterviewPrepEngine().evaluate_mock_answer
    answer = "Сократил время с 1,25 секунды до 120 мс. Прирост 12.5%. 120 мс."
    assert assess(question, answer, profile)["measurements_to_check"] == ["1,25 секунды", "120 мс", "12.5%"]
    for value in ("9" * 5999 + "%", "9" * 100 + ",25%", "v1.5x", "2 секции"):
        assert not assess(question, value, profile)["measurements_to_check"]


def test_engineering_case_specific_feedback(training):
    repo, profile, vacancy = training
    pack = saved_interview(repo, profile, vacancy.vacancy_id, "ai")
    cases = {q.question_id: q for q in pack.mock_questions if q.category == "engineering_case"}
    assert len(cases) == 6
    assess = InterviewPrepEngine().evaluate_mock_answer
    for question in cases.values():
        assert not question.anchor_fact_ids
        assert assess(question, "риск проверка тест отказ", profile)["next_step"] == "retry"
    response = "При тайм-ауте возможен дубль. Введу ключ идемпотентности. Проверю тестом потерю ответа. При сбое остановлю операцию."
    assert assess(cases["case_tools"], response, profile)["next_step"] == "next"
    assert assess(cases["case_approval"], response, profile)["next_step"] == "retry"


def test_private_telegram_brief_omits_original_text(training):
    repo, profile, vacancy = training
    bot = TelegramInteractiveBot(TelegramNotifier("test", "42", admin_user_id="42"))

    def respond(sender, kind):
        message = {"text": f"/prep {vacancy.vacancy_id} manager", "chat": {"id": 42, "type": kind},
                   "from": {"id": sender}}
        return bot.handle_update({"message": message}, pipeline=None, repo=repo, profile=profile)

    assert respond(23, "private") is None and respond(42, "group") is None
    brief = respond(42, "private")
    assert "Руководитель" in brief
    assert all(s not in brief for s in (vacancy.employer_name, "250000", "истории заказов", vacancy.description))
