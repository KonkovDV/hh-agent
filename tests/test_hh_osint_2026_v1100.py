"""Регрессионные тесты v1.10.0: OSINT hh.ru 2025–2026, зеркало ИИ-помощника, 403-таксономия и аудит цитат."""

from __future__ import annotations

import io
import json
import urllib.error
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from hh_agent.application.cover_letter import AntiSlopLinter, CoverLetterGenerator
from hh_agent.application.employer_osint import EmployerOSINTEngine, detect_ai_inflated_vacancy
from hh_agent.application.hh_engine_twin import HH8ReaderDigitalTwin
from hh_agent.application.mirror_judge import MirrorHHJudge, audit_judge_quote_grounding
from hh_agent.application.radar_tools import VacancyRedFlagDetector
from hh_agent.domain.errors import HumanInterventionRequired
from hh_agent.domain.models import (
    ApplicationPolicy,
    CandidateProfile,
    CriterionEvaluation,
    EvidenceFact,
    ResumeSlot,
    Vacancy,
    VacancyRequirement,
    Verdict,
)
from hh_agent.infrastructure.hh_api_adapter import OfficialHHApiClient, classify_hh_api_error
from hh_agent.infrastructure.llm_providers import LocalHeuristicLLMProvider
from hh_agent.infrastructure.loaders import load_candidate_profile, load_vacancies, vacancy_from_dict
from hh_agent.interfaces.cli import main as cli_main
from hh_agent.interfaces.mcp_server import MCPToolRegistry

ROOT = Path(__file__).resolve().parents[1]
REF_NOW = datetime(2026, 12, 26, 15, 0, tzinfo=UTC)


class _HallucinatingQuoteLLM(LocalHeuristicLLMProvider):
    """Имитирует дешёвую LLM, галлюцинирующую цитаты из резюме (Habr 1074382)."""

    def evaluate_criterion(
        self,
        req: VacancyRequirement,
        facts: list[EvidenceFact],
        slot: ResumeSlot,
        profile: CandidateProfile,
    ) -> CriterionEvaluation:
        if req.min_years is None and facts:
            return CriterionEvaluation(
                criterion_id=req.criterion_id,
                criterion_text=req.text,
                is_mandatory=req.is_mandatory,
                is_cutoff=req.is_cutoff,
                verdict=Verdict.YES,
                source="resume",
                cited_fact_ids=(facts[0].fact_id,),
                verbatim_quote="Руководил кластером из 500 узлов Rust и Elixir в банке",
                reasoning="Выдуманная цитата дешёвой модели",
            )
        return super().evaluate_criterion(req, facts, slot, profile)


def test_employer_ai_assistant_3_folder_audit_and_unbacked_skill_tags(
    capsys: pytest.CaptureFixture[str],
) -> None:
    prof = load_candidate_profile(ROOT / "data/fixtures/candidate_profile.example.json")
    base_slot = prof.get_slot("res_python_backend")

    vac_backed = Vacancy(
        vacancy_id="vac_ai_backed",
        employer_id="emp_ai_1",
        employer_name="ФинТех Тест",
        title="Python Backend Developer",
        professional_role="Программист, разработчик",
        area="Москва",
        work_format="remote",
        key_skills=("Python", "PostgreSQL", "Docker"),
        description="Требования: Python, PostgreSQL, Docker.",
        published_at=REF_NOW - timedelta(hours=3),
    )

    # 1. Свежее резюме (< 24ч), все требуемые навыки подтверждены фактами опыта -> «Подходит»
    fresh_slot = replace(base_slot, updated_at=REF_NOW - timedelta(hours=2))
    fresh_prof = replace(
        prof,
        resume_slots=tuple(fresh_slot if s.resume_id == base_slot.resume_id else s for s in prof.resume_slots),
    )
    twin = HH8ReaderDigitalTwin()
    rep_ok = twin.evaluate(vac_backed, fresh_prof, slot=fresh_slot, now=REF_NOW)
    assert rep_ok.ai_assistant_audit is not None
    assert rep_ok.ai_assistant_audit.predicted_folder == "podhodit"
    assert rep_ok.ai_assistant_audit.predicted_folder_ru == "Подходит"
    assert rep_ok.ai_assistant_audit.unbacked_skill_tags == ()
    assert rep_ok.ai_assistant_audit.same_day_bump_recommended is False
    assert "actual_employer_ai_folder_not_visible_to_candidate" in rep_ok.not_checked

    # 2. Навык Kafka только в key_skills (без EvidenceFact) + резюме старше 24ч -> «Можно рассмотреть» + рекомендация поднятия
    vac_kafka = replace(
        vac_backed,
        vacancy_id="vac_ai_kafka",
        key_skills=("Python", "PostgreSQL", "Kafka"),
        description="Требования: Python, PostgreSQL, Kafka.",
    )
    tag_only_slot = replace(
        base_slot,
        key_skills=(*base_slot.key_skills, "Kafka"),
        updated_at=REF_NOW - timedelta(hours=36),
    )
    tag_prof = replace(
        prof,
        resume_slots=tuple(tag_only_slot if s.resume_id == base_slot.resume_id else s for s in prof.resume_slots),
    )
    rep_unbacked = twin.evaluate(vac_kafka, tag_prof, slot=tag_only_slot, now=REF_NOW)
    assert rep_unbacked.ai_assistant_audit is not None
    assert "kafka" in rep_unbacked.ai_assistant_audit.unbacked_skill_tags
    assert "UNBACKED_SKILL_TAGS_PRESENT" in rep_unbacked.ai_assistant_audit.auto_triage_blockers
    assert rep_unbacked.ai_assistant_audit.predicted_folder == "mozhno_rassmotret"
    assert rep_unbacked.ai_assistant_audit.same_day_bump_recommended is True
    assert rep_unbacked.ai_assistant_audit.bump_window_4h_ready is True

    # 3. Несовместимый стек -> «Не сейчас»
    vac_mismatch = Vacancy(
        vacancy_id="vac_ai_skip",
        employer_id="emp_ai_2",
        employer_name="ERP Тест",
        title="Разработчик 1С",
        professional_role="Программист, разработчик",
        area="Москва",
        work_format="remote",
        key_skills=("1С", "Bitrix", "PHP"),
        description="Обязательно: коммерческий опыт 1С от 4 лет, PHP, Bitrix.",
        published_at=REF_NOW - timedelta(hours=2),
    )
    rep_skip = twin.evaluate(vac_mismatch, fresh_prof, slot=fresh_slot, now=REF_NOW)
    assert rep_skip.ai_assistant_audit is not None
    assert rep_skip.ai_assistant_audit.predicted_folder == "ne_seychas"
    assert rep_skip.ai_assistant_audit.predicted_folder_ru == "Не сейчас"

    # 4. Проверяем доступность ai_assistant_audit через CLI и MCP simulate_hh_8_readers
    vacs = load_vacancies(ROOT / "data/fixtures/sample_vacancies_osint.json")
    assert cli_main(["hh-twin", "--vacancy-id", vacs[0].vacancy_id, "--now", REF_NOW.isoformat()]) == 0
    cli_payload = json.loads(capsys.readouterr().out)
    assert "ai_assistant_audit" in cli_payload
    assert cli_payload["ai_assistant_audit"]["predicted_folder"] in {"podhodit", "mozhno_rassmotret", "ne_seychas"}

    mcp = MCPToolRegistry(policy=ApplicationPolicy(), profile=fresh_prof)
    mcp_resp = mcp.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": "simulate_hh_8_readers",
                "arguments": {
                    "vacancy": {
                        "vacancy_id": vac_backed.vacancy_id,
                        "employer_id": vac_backed.employer_id,
                        "employer_name": vac_backed.employer_name,
                        "title": vac_backed.title,
                        "area": vac_backed.area,
                        "work_format": vac_backed.work_format,
                        "professional_role": vac_backed.professional_role,
                        "key_skills": list(vac_backed.key_skills),
                        "description": vac_backed.description,
                        "published_at": vac_backed.published_at.isoformat(),
                    }
                },
            },
        }
    )
    assert mcp_resp is not None
    structured = mcp_resp["result"]["structuredContent"]
    assert "ai_assistant_audit" in structured


def test_hh_api_403_negotiations_error_taxonomy_fail_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    cases: list[tuple[int, dict[str, Any], str]] = [
        (403, {"errors": [{"type": "captcha_required", "captcha_url": "https://hh.ru/captcha"}]}, "HH_API_CAPTCHA_REQUIRED"),
        (403, {"errors": [{"type": "negotiations", "value": "test_required"}]}, "HH_API_TEST_REQUIRED"),
        (403, {"errors": [{"type": "negotiations", "value": "already_applied"}]}, "HH_API_ALREADY_APPLIED"),
        (403, {"errors": [{"type": "negotiations", "value": "resume_visibility_conflict"}]}, "HH_API_RESUME_VISIBILITY_CONFLICT"),
        (403, {"errors": [{"type": "negotiations", "value": "in_a_row_limit"}]}, "HH_API_IN_A_ROW_LIMIT"),
        (403, {"errors": [{"type": "negotiations", "value": "limit_exceeded"}]}, "HH_API_LIMIT_EXCEEDED"),
        (403, {"errors": [{"type": "negotiations", "value": "invalid_vacancy"}]}, "HH_API_INVALID_VACANCY"),
        (403, {"errors": [{"type": "api_access_payment", "value": "action_must_be_payed"}]}, "HH_API_PAYMENT_REQUIRED"),
        (403, {"errors": [{"type": "oauth", "value": "token_expired"}]}, "HH_API_FORBIDDEN"),
    ]
    for status, payload, expected_code in cases:
        res = classify_hh_api_error(status, json.dumps(payload))
        assert res["code"] == expected_code
        assert res["retryable"] is False
        assert res["human_guidance"]

    retry_429 = classify_hh_api_error(429, "{}")
    assert retry_429["retryable"] is True

    # Проверяем, что OfficialHHApiClient не ретраит 403 и пробрасывает структурированный код
    calls = 0

    def _fake_urlopen(*args: Any, **kwargs: Any) -> Any:
        nonlocal calls
        calls += 1
        err_body = json.dumps({"errors": [{"type": "negotiations", "value": "resume_visibility_conflict"}]}).encode("utf-8")
        raise urllib.error.HTTPError(
            url="https://api.hh.ru/vacancies",
            code=403,
            msg="Forbidden",
            hdrs=None,  # type: ignore[arg-type]
            fp=io.BytesIO(err_body),
        )

    monkeypatch.setattr("urllib.request.urlopen", _fake_urlopen)
    client = OfficialHHApiClient(access_token=None, max_retries=3)
    with pytest.raises(HumanInterventionRequired) as exc_info:
        client._request_json("/vacancies")
    assert calls == 1
    assert exc_info.value.details["error_code"] == "HH_API_RESUME_VISIBILITY_CONFLICT"
    assert "белый список" in exc_info.value.details["human_guidance"]


def test_ai_inflated_unicorn_jd_detector_and_employer_trusted_signal() -> None:
    focused_vac = vacancy_from_dict(
        {
            "vacancy_id": "vac_focus_1",
            "employer_id": "emp_trust_1",
            "employer_name": "Проверенная Компания",
            "title": "Python Backend Developer",
            "area": "Москва",
            "work_format": "remote",
            "professional_role": "Программист, разработчик",
            "key_skills": ["Python", "FastAPI", "PostgreSQL", "Docker"],
            "description": "Разработка API на Python, FastAPI и PostgreSQL.",
            "published_at": REF_NOW.isoformat(),
            "employer_trusted": True,
            "employer_accredited_it": True,
        }
    )
    assert focused_vac.employer_trusted is True
    assert focused_vac.employer_accredited_it is True
    assert detect_ai_inflated_vacancy(focused_vac)["ai_inflated"] is False

    unicorn_vac = replace(
        focused_vac,
        vacancy_id="vac_unicorn_1",
        title="Backend Developer",
        key_skills=("Python", "React", "TypeScript", "Swift", "Kotlin", "Docker", "Kubernetes", "PyTorch", "1С"),
        description=(
            "Требования: Python, FastAPI, Django, Go, Java, React, TypeScript, Vue, Swift, Kotlin, "
            "Docker, Kubernetes, Terraform, Ansible, PyTorch, Spark, PostgreSQL, Kafka, Pytest, 1С."
        ),
    )
    ai_meta = detect_ai_inflated_vacancy(unicorn_vac)
    assert ai_meta["ai_inflated"] is True
    assert len(ai_meta["domains_hit"]) >= 4

    rf = VacancyRedFlagDetector().analyze(unicorn_vac)
    codes = {f.code for f in rf.findings}
    assert "AI_INFLATED_UNICORN_JD" in codes
    assert rf.risk_level == "LOW"  # мягкий advisory-сигнал не должен делать хорошую вакансию HIGH risk

    osint = EmployerOSINTEngine()
    untrusted_copy = replace(focused_vac, employer_trusted=None)
    d_none = osint.analyze(untrusted_copy, [untrusted_copy], now=REF_NOW)
    d_trusted = osint.analyze(focused_vac, [focused_vac], now=REF_NOW)
    assert d_trusted.employer_trusted is True
    assert d_trusted.employer_health_score == round(d_none.employer_health_score + 0.04, 4)

    d_unicorn = osint.analyze(unicorn_vac, [unicorn_vac], now=REF_NOW)
    assert d_unicorn.ai_inflated_jd is True


def test_mirror_judge_ungrounded_quote_audit_catches_hallucinating_llm() -> None:
    prof = load_candidate_profile(ROOT / "data/fixtures/candidate_profile.example.json")
    slot = prof.get_slot("res_python_backend")
    vac = load_vacancies(ROOT / "data/fixtures/sample_vacancies_osint.json")[0]

    judge_bad = MirrorHHJudge(_HallucinatingQuoteLLM(), ApplicationPolicy())
    rep_bad = judge_bad.evaluate(vac, slot, prof)
    audit_bad = audit_judge_quote_grounding(rep_bad)
    assert rep_bad.ungrounded_quotes_rejected >= 1
    assert audit_bad["hallucination_detected"] is True
    assert audit_bad["grounding_pass_rate"] < 1.0

    judge_good = MirrorHHJudge(LocalHeuristicLLMProvider(), ApplicationPolicy())
    rep_good = judge_good.evaluate(vac, slot, prof)
    audit_good = audit_judge_quote_grounding(rep_good)
    assert rep_good.ungrounded_quotes_rejected == 0
    assert audit_good["hallucination_detected"] is False
    assert audit_good["grounding_pass_rate"] == 1.0


def test_anti_slop_2026_russian_ai_cover_letter_cliches_blocked() -> None:
    prof = load_candidate_profile(ROOT / "data/fixtures/candidate_profile.example.json")
    slot = prof.get_slot("res_python_backend")
    vac = load_vacancies(ROOT / "data/fixtures/sample_vacancies_osint.json")[0]
    policy = ApplicationPolicy()
    linter = AntiSlopLinter(policy)

    slop_letter = (
        "Здравствуйте! Уверен, что мой опыт и богатый опыт работы идеально подходят вашей компании. "
        "Меня вдохновляет ваша миссия, и я готов внести значительный вклад в развитие Python и PostgreSQL. "
        "Я быстро обучаюсь и легко адаптируюсь, идеально подхожу под ваши требования и надеюсь на плодотворное сотрудничество."
    )
    res = linter.lint(slop_letter, vac, prof)
    assert res.passed is False
    assert len(res.ai_slop_hits) >= 5

    # Штатный генератор писем на фактах не должен срабатывать на новые AI-штампы
    report = MirrorHHJudge(LocalHeuristicLLMProvider(), policy).evaluate(vac, slot, prof)
    draft = CoverLetterGenerator(LocalHeuristicLLMProvider(), linter).draft(vac, slot, report, prof)
    assert draft.lint_result.ai_slop_hits == []
    assert draft.lint_result.passed is True
