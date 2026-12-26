"""Тесты тех-токенизации, выбора ResumeSlot, свежести и аудитора Единого профиля."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta

from hh_agent.application.freshness import ResumeFreshnessScheduler, UnifiedProfileAuditor
from hh_agent.application.scoring import ResumeSlotSelector, Tier1HybridScorer, tokenize_tech
from hh_agent.domain.models import EvidenceFact, VerificationLevel
from hh_agent.infrastructure.loaders import load_candidate_profile, load_vacancies


def test_tech_tokenizer_and_synonyms() -> None:
    tokens = tokenize_tech("Ищем Питон / FastAPI, C++, C#, CI/CD, Постгрес, K8s, RNA-seq")
    for expected in ("python", "fastapi", "c++", "c#", "ci/cd", "postgresql", "kubernetes", "rna-seq"):
        assert expected in tokens


def test_tier1_and_slot_selector_pick_focused_resume() -> None:
    profile = load_candidate_profile("data/fixtures/candidate_profile.example.json")
    vacancies = {v.vacancy_id: v for v in load_vacancies("data/fixtures/sample_vacancies.json")}
    ref_now = datetime(2026, 12, 26, 15, 0, tzinfo=UTC)

    scorer = Tier1HybridScorer()
    selector = ResumeSlotSelector(dilution_penalty_weight=0.20)

    assert scorer.score(vacancies["vac_001"], profile, now=ref_now).score >= 0.65
    assert scorer.score(vacancies["vac_008"], profile, now=ref_now).score < 0.35

    sel_py = selector.select(vacancies["vac_001"], profile, now=ref_now)
    sel_bio = selector.select(vacancies["vac_003"], profile, now=ref_now)
    assert sel_py.selected_slot.resume_id == "res_python_backend"
    assert sel_bio.selected_slot.resume_id == "res_bioinfo_dev"


def test_freshness_scheduler_and_unified_profile_auditor() -> None:
    profile = load_candidate_profile("data/fixtures/candidate_profile.example.json")
    ref_now = datetime(2026, 12, 26, 15, 0, tzinfo=UTC)

    # Искусственно создаём все 6 нарушений Единого профиля
    old_slot = replace(
        profile.resume_slots[1],
        visible_to_all=True,
        title="Биоинформатик / DevOps / Data Analyst",
        experience_variant_ids=("exp_backend_py",),
        updated_at=ref_now - timedelta(days=45),
    )
    weak_fact = EvidenceFact(
        fact_id="f_weak",
        experience_variant_id="exp_backend_py",
        category="backend",
        exact_claim="Участвовал в разработке сервиса.",
        personal_role="Помогал команде.",
        skills=("Python",),
        verification_status=VerificationLevel.SELF_DECLARED,
    )
    mutated = replace(
        profile,
        verified_skills=(),
        resume_slots=(profile.resume_slots[0], old_slot),
        evidence_facts=profile.evidence_facts + (weak_fact,),
    )

    scheduler = ResumeFreshnessScheduler()
    auditor = UnifiedProfileAuditor(scheduler)
    codes = {f.code for f in auditor.audit(mutated, now=ref_now)}
    assert {
        "FRESHNESS_EXPIRED",
        "MULTI_ROLE_TITLE",
        "MULTIPLE_OPEN_DIVERSE_ROLES",
        "SHARED_EXPERIENCE_VARIANT",
        "WEAK_VERB_CLASSIFICATION",
        "MISSING_VERIFIED_SKILLS",
    }.issubset(codes)

    nxt = scheduler.next_bump_time(profile.resume_slots[0], now=ref_now)
    assert nxt >= profile.resume_slots[0].updated_at + timedelta(hours=4)
