"""Тесты цифрового двойника 8 читателей hh.ru (v0.9.0)."""

from __future__ import annotations

import io
import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import hh_agent
from hh_agent.application.hh_engine_twin import (
    CitationAtomicityAuditor,
    HH8ReaderDigitalTwin,
    ReverseDeepSearchSimulator,
)
from hh_agent.domain.models import (
    ApplicationPolicy,
    EvidenceFact,
    ExperienceVariant,
    ResumeSlot,
    SalaryRange,
    Vacancy,
    VerificationLevel,
)
from hh_agent.infrastructure.loaders import load_candidate_profile, load_json, vacancy_from_dict
from hh_agent.interfaces.mcp_server import MCPToolRegistry


def _ref_now() -> datetime:
    return datetime(2026, 12, 26, 15, 0, tzinfo=UTC)


def _osint_vac(vacancy_id: str) -> Vacancy:
    rows = load_json("data/fixtures/sample_vacancies_osint.json")
    raw = next(r for r in rows if r["vacancy_id"] == vacancy_id)
    return vacancy_from_dict(raw)


def test_hh_8_reader_digital_twin_evaluates_all_8_readers_and_ranks_leverage() -> None:
    profile = load_candidate_profile("data/fixtures/candidate_profile.example.json")
    vacancy = _osint_vac("osint_fintech_fresh")
    report = HH8ReaderDigitalTwin().evaluate(vacancy, profile, now=_ref_now())

    assert len(report.readers) == 8
    assert [r.reader_id for r in report.readers] == [1, 2, 3, 4, 5, 6, 7, 8]
    assert report.resume_id == "res_python_backend"
    assert report.reverse_deep_search.hard_conditions_passed is True
    assert 0.0 < report.push_survival_prob <= 1.0
    assert 0.0 < report.pull_survival_prob <= 1.0
    assert report.combined_survival_prob >= max(report.push_survival_prob, report.pull_survival_prob)
    expected_combined = round(1.0 - (1.0 - report.push_survival_prob) * (1.0 - report.pull_survival_prob), 4)
    assert report.combined_survival_prob == expected_combined
    assert report.weakest_link.startswith("#")
    assert len(report.not_checked) >= 3

    deltas = [a.delta_combined_survival for a in report.highest_leverage_actions]
    assert deltas == sorted(deltas, reverse=True)
    assert [a.rank for a in report.highest_leverage_actions] == list(range(1, len(deltas) + 1))


def test_pull_survival_collapses_to_zero_when_hard_conditions_fail() -> None:
    profile = load_candidate_profile("data/fixtures/candidate_profile.example.json")
    vacancy = _osint_vac("osint_csp_bio")
    bio_slot = profile.get_slot("res_bioinfo_dev")

    # В фикстуре res_bioinfo_dev скрыт (visible_to_all=False)
    report_hidden = HH8ReaderDigitalTwin().evaluate(vacancy, profile, slot=bio_slot, now=_ref_now())
    assert report_hidden.reverse_deep_search.hard_conditions_passed is False
    assert "NOT_VISIBLE_TO_ALL" in report_hidden.reverse_deep_search.hard_blockers
    assert report_hidden.pull_survival_prob == 0.0
    assert report_hidden.reverse_deep_search.estimated_budget_cliff_survival == 0.0
    assert report_hidden.readers[1].status == "blocked"
    assert report_hidden.readers[4].status == "blocked"
    # Рычаг на читателя #2 должен разблокировать pull и дать положительный delta
    r2_action = next(a for a in report_hidden.highest_leverage_actions if a.reader_id == 2)
    assert r2_action.delta_combined_survival > 0.0

    # Проверка остальных хард-блокеров: возраст > 42 дн., город, формат работы
    stale_slot = replace(
        bio_slot,
        visible_to_all=True,
        work_format="remote",
        updated_at=_ref_now() - timedelta(days=50),
    )
    spb_office_vac = replace(vacancy, area="Санкт-Петербург", work_format="office")
    rds = ReverseDeepSearchSimulator().simulate(spb_office_vac, stale_slot, profile, now=_ref_now())
    assert rds.hard_conditions_passed is False
    assert set(rds.hard_blockers) == {"FRESHNESS_GT_42D", "AREA_MISMATCH", "WORK_FORMAT_MISMATCH"}
    assert rds.estimated_budget_cliff_survival == 0.0


def test_reverse_deep_search_5_waves_and_budget_cliff_survival() -> None:
    profile = load_candidate_profile("data/fixtures/candidate_profile.example.json")
    py_slot = profile.get_slot("res_python_backend")
    vacancy = _osint_vac("osint_fintech_fresh")

    rds_fresh = ReverseDeepSearchSimulator().simulate(vacancy, py_slot, profile, now=_ref_now())
    assert rds_fresh.hard_conditions_passed is True
    assert len(rds_fresh.waves) == 5
    wave_names = {w.wave_name for w in rds_fresh.waves}
    assert wave_names == {
        "strict_title_and_core",
        "history_role_search",
        "short_1_2_word_query",
        "domain_or_peer_workplace",
        "verified_skills_filter",
    }
    assert rds_fresh.waves_matched >= 4
    assert rds_fresh.discovery_coverage == round(rds_fresh.waves_matched / 5.0, 4)
    assert rds_fresh.estimated_budget_cliff_survival > 0.50

    # Старение резюме до 38 дней снижает выживаемость перед порогом бюджета судьи
    older_slot = replace(py_slot, updated_at=_ref_now() - timedelta(days=38))
    rds_older = ReverseDeepSearchSimulator().simulate(vacancy, older_slot, profile, now=_ref_now())
    assert rds_older.estimated_budget_cliff_survival < rds_fresh.estimated_budget_cliff_survival

    # history_role_search срабатывает даже когда заголовок слота другой, но role_title в опыте совпадает
    rebranded_slot = replace(py_slot, title="Системный инженер")
    rds_hist = ReverseDeepSearchSimulator().simulate(vacancy, rebranded_slot, profile, now=_ref_now())
    hist_wave = next(w for w in rds_hist.waves if w.wave_name == "history_role_search")
    assert hist_wave.matched is True


def test_citation_atomicity_auditor_catches_anaphora_links_bloat_and_compound_split() -> None:
    base_profile = load_candidate_profile("data/fixtures/candidate_profile.example.json")
    slot = ResumeSlot(
        resume_id="res_audit_test",
        title="Python-разработчик",
        professional_role="Программист, разработчик",
        visible_to_all=True,
        experience_variant_ids=("exp_t1",),
        key_skills=("Python", "Docker", "Kubernetes"),
        work_format="remote",
        desired_salary_rub=200_000,
        updated_at=_ref_now(),
    )
    facts = (
        EvidenceFact(
            fact_id="f_bad_1",
            experience_variant_id="exp_t1",
            category="backend",
            exact_claim=(
                "Участвовал в разработке сервиса на Python; см. выше описание задач. "
                "Детали опубликованы на https://github.com/user/repo и там же приложены бенчмарки. "
                + ("Очень подробный абзац без разбивки на отдельные буллеты. " * 5)
            ),
            personal_role="",
            skills=("Python",),
            years_of_experience=2.0,
            verification_status=VerificationLevel.SELF_DECLARED,
        ),
        EvidenceFact(
            fact_id="f_split_docker",
            experience_variant_id="exp_t1",
            category="infra",
            exact_claim="Настроил сборку контейнеров Docker для тестового стенда разработки.",
            personal_role="Лично написал Dockerfile.",
            skills=("Docker",),
            years_of_experience=1.0,
            verification_status=VerificationLevel.SELF_DECLARED,
        ),
        EvidenceFact(
            fact_id="f_split_k8s",
            experience_variant_id="exp_t1",
            category="infra",
            exact_claim="Запустил учебные манифесты Kubernetes в локальном кластере.",
            personal_role="Лично настроил YAML-манифесты.",
            skills=("Kubernetes",),
            years_of_experience=0.5,
            verification_status=VerificationLevel.SELF_DECLARED,
        ),
        EvidenceFact(
            fact_id="f_clean_russian",
            experience_variant_id="exp_t1",
            category="backend",
            exact_claim="Разработал систему логирования и метод сжатия штампа времени на Python.",
            personal_role="Лично реализовал модуль и юнит-тесты.",
            skills=("Python",),
            years_of_experience=1.0,
            verification_status=VerificationLevel.SELF_DECLARED,
        ),
    )
    variant = ExperienceVariant(
        variant_id="exp_t1",
        company="ООО Тест",
        role_title="Python Backend-разработчик",
        version_label="v1",
        start_date="2024-01-01",
    )
    profile = replace(
        base_profile,
        experience_variants=(variant,),
        resume_slots=(slot,),
        evidence_facts=facts,
    )
    vacancy = Vacancy(
        vacancy_id="vac_compound",
        employer_id="emp_1",
        employer_name="ТестТех",
        title="Python Backend-разработчик",
        area="Москва",
        work_format="remote",
        professional_role="Программист, разработчик",
        key_skills=("Python", "Docker", "Kubernetes"),
        description="Требуется практический опыт с Docker и Kubernetes в продакшене.",
        published_at=_ref_now(),
        salary=SalaryRange(from_amount=200_000, to_amount=260_000),
    )

    findings = CitationAtomicityAuditor().audit(vacancy, slot, profile)
    codes = {f.code for f in findings}
    assert {
        "UNRESOLVED_ANAPHORA",
        "FACT_BEHIND_UNFETCHED_LINK",
        "LONG_UNSTRUCTURED_BLOCK",
        "WEAK_VERB_CLASSIFICATION",
        "MISSING_PERSONAL_ATTRIBUTION",
        "COMPOUND_AND_UNPAIRED",
    }.issubset(codes)

    # Обычные русские слова («система», «метод», «штампа») НЕ должны давать ложный UNRESOLVED_ANAPHORA
    clean_anaphora = [f for f in findings if f.fact_id == "f_clean_russian" and f.code == "UNRESOLVED_ANAPHORA"]
    assert clean_anaphora == []


def test_profession_tenure_preview_card_and_antifraud_own_project_checks() -> None:
    base_profile = load_candidate_profile("data/fixtures/candidate_profile.example.json")
    variants = (
        ExperienceVariant(
            variant_id="exp_own_only",
            company="MyPetLab",
            role_title="Python Backend-разработчик",
            version_label="pet_v1",
            start_date="2024-01",
            end_date="2025-12",
            is_own_project=True,
        ),
        ExperienceVariant(
            variant_id="exp_dup_dates",
            company="MyPetLab",
            role_title="Python Backend-разработчик",
            version_label="pet_v2",
            start_date="2023-06",
            end_date="2025-12",
            is_own_project=True,
        ),
    )
    slot_a = ResumeSlot(
        resume_id="res_own_a",
        title="Python / Data Engineer",
        professional_role="Программист, разработчик",
        visible_to_all=True,
        experience_variant_ids=("exp_own_only",),
        key_skills=("Figma", "PHP", "Python"),
        work_format="remote",
        desired_salary_rub=420_000,
        updated_at=_ref_now() - timedelta(days=45),
    )
    slot_b = replace(
        slot_a,
        resume_id="res_own_b",
        professional_role="Дата-инженер",
        experience_variant_ids=("exp_dup_dates", "exp_own_only"),
    )
    profile = replace(
        base_profile,
        gosuslugi_verified=False,
        verified_skills=(),
        experience_variants=variants,
        resume_slots=(slot_a, slot_b),
    )
    vacancy = _osint_vac("osint_fintech_fresh")
    report = HH8ReaderDigitalTwin().evaluate(vacancy, profile, slot=slot_a, now=_ref_now())

    assert report.profession_tenure.own_project_only_risk is True
    assert report.profession_tenure.relevant_months == 23
    assert report.preview_card.headline_single_role is False
    assert report.preview_card.salary_aligned is False
    assert report.preview_card.fresh_within_42d is False
    assert report.preview_card.has_verified_badge is False
    assert "MULTI_ROLE_HEADER" in report.preview_card.red_flags
    assert "SALARY_ABOVE_RANGE" in report.preview_card.red_flags
    assert "STALE_CARD_GT_42D" in report.preview_card.red_flags

    antifraud = report.readers[7]
    assert antifraud.reader_id == 8
    assert "CROSS_SLOT_TIMELINE_CONFLICT" in antifraud.bottlenecks
    assert "SHARED_EXPERIENCE_VARIANT" in antifraud.bottlenecks
    assert "MULTIPLE_OPEN_DIVERSE_ROLES" in antifraud.bottlenecks
    assert "OWN_PROJECT_ONLY_EXPERIENCE" in antifraud.bottlenecks
    assert antifraud.score < 0.30


def test_mcp_tool_simulate_hh_8_readers_v090() -> None:
    profile = load_candidate_profile("data/fixtures/candidate_profile.example.json")
    raw_vac = load_json("data/fixtures/sample_vacancies_osint.json")[3]  # osint_fintech_fresh
    registry = MCPToolRegistry(policy=ApplicationPolicy(), profile=profile)

    reqs = "\n".join(
        [
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize"}),
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}),
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {
                        "name": "simulate_hh_8_readers",
                        "arguments": {"vacancy": raw_vac},
                    },
                }
            ),
        ]
    ) + "\n"
    out = io.StringIO()
    registry.serve_stdio(stdin=io.StringIO(reqs), stdout=out)
    responses = [json.loads(line) for line in out.getvalue().splitlines() if line.strip()]

    assert responses[0]["result"]["serverInfo"]["version"] == hh_agent.__version__
    assert len(responses[1]["result"]["tools"]) == 28
    assert responses[2]["result"]["isError"] is False
    payload = json.loads(responses[2]["result"]["content"][0]["text"])
    assert payload["vacancy_id"] == "osint_fintech_fresh"
    assert len(payload["readers"]) == 8
    assert "highest_leverage_actions" in payload
