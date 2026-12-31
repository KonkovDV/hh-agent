"""Тесты 14 архитектурных швов, стыков и слепых пятен (hh-agent v0.7.0)."""

from __future__ import annotations

import dataclasses
import secrets
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import hh_agent
from hh_agent.application.bandit import ThompsonSamplingRouter
from hh_agent.application.calibration import SplitConformalClassifier, wilson_interval
from hh_agent.application.cover_letter import AntiSlopLinter, CoverLetterGenerator
from hh_agent.application.draft_review import review_draft
from hh_agent.application.employer_osint import (
    EmployerGroupResolver,
    EmployerOSINTEngine,
    detect_tk_rf_risk_signals,
)
from hh_agent.application.filters import Tier0Filter
from hh_agent.application.freshness import ResumeFreshnessScheduler, UnifiedProfileAuditor
from hh_agent.application.mirror_judge import MirrorHHJudge
from hh_agent.application.online_quota import OnlineQuotaAllocator
from hh_agent.application.pipeline import ApplicationPipeline
from hh_agent.application.query_sharding import QueryShardingPlanner
from hh_agent.application.scoring import ResumeSlotSelector, Tier1HybridScorer
from hh_agent.domain.models import (
    ApplicationDraft,
    ApplicationPolicy,
    ApplicationRecord,
    ApplicationState,
    BanditArmStats,
    ExecutionMode,
    ExperienceVariant,
    FitBucket,
    JudgeReport,
    LintResult,
    SalaryRange,
    SearchQuerySpec,
    StateEvent,
    Vacancy,
    VacancyTier,
)
from hh_agent.domain.state_machine import ApplicationStateMachine
from hh_agent.infrastructure.hh_api_adapter import normalize_hh_work_format, strip_hh_html
from hh_agent.infrastructure.llm_providers import LocalHeuristicLLMProvider
from hh_agent.infrastructure.loaders import load_candidate_profile, load_json
from hh_agent.infrastructure.storage_sqlite import SQLiteStateRepository
from hh_agent.infrastructure.submitter_hitl import HITLAssistedSubmitter
from hh_agent.interfaces.mcp_server import MCPToolRegistry
from hh_agent.safety import MandateAuthority


def _vac(**overrides) -> Vacancy:
    base = {
        "vacancy_id": "vac_seam_1",
        "employer_id": "emp_sber_01",
        "employer_name": "СберТех",
        "title": "Python Backend Developer",
        "area": "Москва",
        "work_format": "remote",
        "professional_role": "Программист, разработчик",
        "key_skills": ("Python", "FastAPI", "PostgreSQL", "Docker"),
        "description": "Обязательно: Python, FastAPI, PostgreSQL, Docker, Linux.",
        "published_at": datetime(2026, 12, 25, 10, 0, tzinfo=UTC),
        "salary": SalaryRange(220_000, 320_000, "RUR", False),
    }
    base.update(overrides)
    return Vacancy(**base)


def test_acid_transition_consistency_deterministic_clock_and_zero_pii_audit(tmp_path: Path) -> None:
    ref = datetime(2026, 12, 26, 11, 0, tzinfo=UTC)
    vac = _vac()
    with SQLiteStateRepository(tmp_path / "acid.db") as repo:
        repo.upsert_vacancy(vac)
        rec = ApplicationRecord(vacancy_id=vac.vacancy_id, employer_id=vac.employer_id, created_at=ref, updated_at=ref)
        ev = ApplicationStateMachine.transition(
            rec,
            ApplicationState.DRAFTED,
            "Рекрутер user@example.com телефон +7 999 123-45-67",
            metadata={"contact": "@ivan_hr_bot"},
            now=ref,
        )
        assert rec.updated_at == ref
        assert ev.created_at == ref
        repo.commit_transition_atomic(
            rec,
            ev,
            seen=(vac.vacancy_id, "drafted", 3600.0, ref),
            cooldown=(vac.employer_id, vac.vacancy_id, ref + timedelta(days=7), "test"),
            outbox=("idem:1", "DRAFTED", vac.vacancy_id, {"k": 1}, ref),
        )
        # Zero-PII в state_events
        stored_ev = repo.list_events(vac.vacancy_id)[0]
        assert "user@example.com" not in stored_ev["reason"]
        assert "123-45-67" not in stored_ev["reason"]
        assert "@ivan_hr_bot" not in stored_ev["metadata_json"]

        # Согласованность applications == state_events + детерминированный get_funnel_stats(now=ref)
        ok, mismatches = repo.verify_state_event_consistency()
        assert ok is True and mismatches == []
        stats = repo.get_funnel_stats(now=ref)
        assert stats["total_vacancies"] == 1

        # Искусственный split-brain обнаруживается
        repo._conn.execute("UPDATE applications SET state = 'REJECTED' WHERE vacancy_id = ?", (vac.vacancy_id,))
        repo._conn.commit()
        ok_bad, bad_list = repo.verify_state_event_consistency()
        assert ok_bad is False and len(bad_list) == 1


def test_legal_purge_and_crypto_shredding_preserve_merkle_and_audit_chain(tmp_path: Path) -> None:
    now = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)
    old = now - timedelta(days=20)
    review_dir = tmp_path / "reviews"
    review_dir.mkdir()
    old_card = review_dir / "old_card.md"
    old_card.write_text("stale card", encoding="utf-8")
    # Смещаем mtime файла в прошлое
    import os
    os.utime(old_card, (old.timestamp(), old.timestamp()))

    with SQLiteStateRepository(tmp_path / "legal.db") as repo:
        vac = _vac()
        repo.upsert_vacancy(vac)
        repo._conn.execute("UPDATE vacancies SET ingested_at = ?", (old.isoformat(),))
        rec = ApplicationRecord(
            vacancy_id=vac.vacancy_id,
            employer_id=vac.employer_id,
            state=ApplicationState.DRAFTED,
            cover_letter="Секретное письмо",
            report_json='{"secret": true}',
            created_at=old,
            updated_at=old,
        )
        repo.save_application(rec)
        repo.append_event(StateEvent(vac.vacancy_id, ApplicationState.DISCOVERED, ApplicationState.DRAFTED, "ok"))
        repo.llm_cache_set("k_old", "m1", "{}", ttl_sec=1.0, now=old)
        repo.mark_seen("v_old", "filtered", ttl_sec=1.0, now=old)
        token_before = repo.compute_retention_commitment("emp_sber_01")
        root_before, size_before = repo.get_audit_merkle_root()

        res = repo.purge_expired_data(
            retention_days=14,
            now=now,
            purge_report_json=True,
            review_dir=review_dir,
            shred_retention_key=True,
        )
        assert res["purged_vacancies"] == 1
        assert res["purged_cover_letters"] == 1
        assert res["purged_reports"] == 1
        assert res["purged_llm_cache"] == 1
        assert res["purged_seen"] == 1
        assert res["purged_review_files"] == 1
        assert res["retention_key_shredded"] == 1
        assert not old_card.exists()

        # После crypto-shredding хэш-цепочка и Merkle root остались неизменны, а новый commitment иной
        assert repo.assert_audit_chain_intact() == size_before
        root_after, _ = repo.get_audit_merkle_root()
        assert root_after == root_before
        assert repo.compute_retention_commitment("emp_sber_01") != token_before


def test_discounted_incremental_bandit_and_delayed_feedback_censoring() -> None:
    arm = BanditArmStats("r1::s1", "r1", "s1", 1.0, 1.0, 0.5, 0)

    # Незрелый SUBMITTED (age=2 < 7 дней) НЕ штрафует beta
    immature = ThompsonSamplingRouter.update_arm_incremental(arm, ApplicationState.SUBMITTED, age_days=2.0)
    assert immature.beta == 1.0 and immature.pulls == 0

    # Зрелое молчание (age=10 >= 7 дней) добавляет 1.0 к beta
    mature = ThompsonSamplingRouter.update_arm_incremental(arm, ApplicationState.SUBMITTED, age_days=10.0)
    assert mature.beta == 2.0 and mature.pulls == 1

    # Прогрессия одной заявки VIEWED -> CHAT_AI_FOLLOWUP -> INVITED даёт суммарно ровно +1.0 alpha и +1 pull!
    a1 = ThompsonSamplingRouter.update_arm_incremental(arm, ApplicationState.VIEWED, prev_outcome=None)
    a2 = ThompsonSamplingRouter.update_arm_incremental(a1, ApplicationState.CHAT_AI_FOLLOWUP, prev_outcome=ApplicationState.VIEWED)
    a3 = ThompsonSamplingRouter.update_arm_incremental(a2, ApplicationState.INVITED, prev_outcome=ApplicationState.CHAT_AI_FOLLOWUP)
    assert abs(a3.alpha - 2.0) < 1e-4
    assert a3.pulls == 1

    # Экспоненциальное забывание возвращает старый перекос к prior Beta(1, 1)
    decayed = ThompsonSamplingRouter.decay_arm(BanditArmStats("r1::s1", "r1", "s1", 11.0, 1.0, 0.9167, 10), gamma=0.5)
    assert abs(decayed.alpha - 6.0) < 1e-4


def test_wilson_interval_split_conformal_and_symmetric_dual_mirror_descent() -> None:
    lo, hi = wilson_interval(1, 10)
    assert 0.0 < lo < 0.1 < hi < 0.5

    conformal = SplitConformalClassifier()
    meta = conformal.fit(
        cal_scores=[0.1, 0.2, 0.15, 0.85, 0.9, 0.95, 0.25, 0.8],
        cal_labels=[0, 0, 0, 1, 1, 1, 0, 1],
        alpha=0.20,
    )
    assert meta["coverage_target"] == 0.8
    assert conformal.predict_set(0.95) == {1}
    assert conformal.predict_set(0.05) == {0}
    assert conformal.should_abstain(0.50) is True

    # Симметричный Dual Mirror Descent: на серии слабых заявок lam_tier снижается обратно (нет храповика)
    shares = {VacancyTier.TIER_S_SNIPER: 0.2, VacancyTier.TIER_A_PRECISION: 0.6, VacancyTier.TIER_B_EXPLORE: 0.2}
    alloc = OnlineQuotaAllocator(daily_cap=10, tier_shares=shares, min_marginal_ev=0.3, eta=0.1, expected_daily_stream=20)
    alloc.decide("v_hi", VacancyTier.TIER_A_PRECISION, marginal_ev=0.9)
    peak_lam_a = alloc.lam_tier[VacancyTier.TIER_A_PRECISION]
    assert peak_lam_a > 0.0
    alloc.decide("v_lo", VacancyTier.TIER_A_PRECISION, marginal_ev=0.05)
    assert alloc.lam_tier[VacancyTier.TIER_A_PRECISION] < peak_lam_a


def test_sharding_coverage_bound_and_hh_live_api_normalization() -> None:
    planner = QueryShardingPlanner(max_depth=2000, min_window_minutes=60)
    # Без date_from/date_to включается salary fallback с предупреждением о надмножестве only_with_salary=False
    report = planner.plan_shards_audited(SearchQuerySpec(text="Python"), total_found=4500)
    assert len(report.shards) == 6
    assert any("ONLY_WITH_SALARY_FALSE_SUPERSET" in w for w in report.warnings)
    assert 0.0 < report.coverage_lower_bound <= 1.0

    # Нормализация work_format (схема 2025-2026 и legacy schedule) + очистка <highlighttext>
    assert normalize_hh_work_format({"work_format": [{"id": "REMOTE"}]}) == "remote"
    assert normalize_hh_work_format({"work_format": [{"id": "ON_SITE"}]}) == "office"
    assert normalize_hh_work_format({"schedule": {"id": "fullDay"}}) == "office"
    assert normalize_hh_work_format({"schedule": {"id": "flyInFlyOut"}}) == "field"
    cleaned = strip_hh_html("<p>Опыт <highlighttext>Python</highlighttext> &amp; Docker</p><li>SQL</li>")
    assert cleaned == "Опыт Python & Docker\nSQL"


def test_atomic_hitl_markdown_sanitization_and_cover_letter_leak_check(tmp_path: Path) -> None:
    vac = _vac(title="Python Dev\n<script>alert(1)</script>")
    policy = ApplicationPolicy()
    draft = ApplicationDraft(
        vacancy_id=vac.vacancy_id,
        resume_id="res_python_backend",
        cover_letter="A" * 300,
        lint_result=LintResult(True, [], [], 0.05, [], 300),
        cited_fact_ids=["fact_py_fastapi"],
        proactive_chat_qa=[],
    )
    report = JudgeReport(
        vacancy_id=vac.vacancy_id,
        resume_id="res_python_backend",
        evaluations=[],
        deterministic_score=0.9,
        mandatory_pass_ratio=1.0,
        cutoff_failed=False,
        bucket=FitBucket.STRONG_FIT,
        rubric_warnings=[],
        summary_50_words="ok",
        proactive_chat_gaps=[],
    )
    sub = HITLAssistedSubmitter(tmp_path / "queue")
    _, md_path = sub.prepare_or_submit(vac, draft, report, approve=False)
    md_text = Path(md_path).read_text(encoding="utf-8")
    assert "<script>" not in md_text
    assert "&lt;script&gt;" in md_text
    assert list((tmp_path / "queue").glob(".*.tmp")) == []

    # Проверка #6 AntiSlopLinter через OutputLeakGuard
    profile = load_candidate_profile("data/fixtures/candidate_profile.example.json")
    linter = AntiSlopLinter(policy)
    leaky_letter = (
        "Здравствуйте! Мой опыт Python, FastAPI и PostgreSQL хорошо подходит под задачи команды. "
        "Я реализовал REST API и настроил контейнеры Docker для стабильного релиза. "
        "Подробности см. на https://evil-phish.top/hack и код TIER1_REJECTED."
    )
    lint = linter.lint(leaky_letter, vac, profile)
    assert lint.passed is False
    assert any("OUTPUT_LEAK_DETECTED" in issue for issue in lint.issues)


def test_holding_cooldown_tk_rf_signals_cross_slot_conflict_and_pipeline_wiring(tmp_path: Path) -> None:
    resolver = EmployerGroupResolver()
    assert resolver.resolve_holding("emp_1", "ПАО Сбербанк") == "holding:sber"
    assert resolver.resolve_holding("emp_2", "СберТех") == "holding:sber"
    assert resolver.resolve_holding("emp_3", "ООО Ромашка") == "emp_3"

    tk_sigs = detect_tk_rf_risk_signals("Только мужчины до 30 лет, допуск ФСБ 2 формы по закону 5485-1.")
    assert "TK_RF_ADVISORY:AGE_RESTRICTION" in tk_sigs
    assert "TK_RF_ADVISORY:GENDER_RESTRICTION" in tk_sigs
    assert "LEGAL_CLEARANCE_NOTICE:LAW_5485_1" in tk_sigs

    # Расхождение дат в одной компании и раздутый список навыков (> 25)
    profile = load_candidate_profile("data/fixtures/candidate_profile.example.json")
    exp_a = ExperienceVariant("exp_dup_1", "Acme Lab", "Dev", "v1", "2022-01", "2024-01")
    exp_b = ExperienceVariant("exp_dup_2", "Acme Lab", "Lead", "v2", "2021-06", "2024-05")
    bloat_skills = tuple(f"skill_{i}" for i in range(28))
    slot_0 = dataclasses.replace(profile.resume_slots[0], experience_variant_ids=("exp_dup_1",), key_skills=bloat_skills)
    slot_1 = dataclasses.replace(profile.resume_slots[1], experience_variant_ids=("exp_dup_2",))
    mut_prof = dataclasses.replace(
        profile,
        experience_variants=profile.experience_variants + (exp_a, exp_b),
        resume_slots=(slot_0, slot_1),
    )
    codes = {f.code for f in UnifiedProfileAuditor().audit(mut_prof)}
    assert "CROSS_SLOT_TIMELINE_CONFLICT" in codes
    assert "SKILL_LIST_BLOAT" in codes

    # Перенос поднятия после 16:00 МСК на 09:30 следующего рабочего дня (пятница -> понедельник!)
    fri_evening = datetime(2026, 12, 25, 16, 0, tzinfo=UTC)  # 19:00 МСК пятница
    slot_fresh = dataclasses.replace(profile.resume_slots[0], updated_at=fri_evening - timedelta(hours=5))
    nxt = ResumeFreshnessScheduler().next_bump_time(slot_fresh, now=fri_evening)
    assert nxt.astimezone(timezone(timedelta(hours=3))).weekday() == 0  # понедельник 09:30 МСК
    assert nxt.astimezone(timezone(timedelta(hours=3))).hour == 9
    assert nxt.astimezone(timezone(timedelta(hours=3))).minute == 30

    # Холдинговый cooldown в ApplicationPipeline: отклик на СберТех блокирует вторую дочку ПАО Сбербанк!
    policy = ApplicationPolicy(mode=ExecutionMode.APPROVAL, enable_real_apply=False)
    ref_now = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)
    llm = LocalHeuristicLLMProvider()
    with SQLiteStateRepository(tmp_path / "holding.db") as repo:
        pipeline = ApplicationPipeline(
            policy=policy,
            repository=repo,
            submitter=HITLAssistedSubmitter(tmp_path / "q"),
            tier0_filter=Tier0Filter(policy),
            tier1_scorer=Tier1HybridScorer(),
            slot_selector=ResumeSlotSelector(),
            judge=MirrorHHJudge(llm, policy),
            cover_letter_gen=CoverLetterGenerator(llm, AntiSlopLinter(policy)),
            osint_engine=EmployerOSINTEngine(),
            bandit_router=ThompsonSamplingRouter(),
            holding_resolver=resolver,
        )
        r1 = pipeline.process_vacancy(_vac(vacancy_id="v_sber_1", employer_id="emp_s1", employer_name="СберТех"), profile, now=ref_now)
        assert r1.state is ApplicationState.AWAITING_APPROVAL
        r2 = pipeline.process_vacancy(_vac(vacancy_id="v_sber_2", employer_id="emp_s2", employer_name="ПАО Сбербанк"), profile, now=ref_now)
        assert r2.state is ApplicationState.COOLDOWN_DEFERRED
        assert r2.reason == "EMPLOYER_COOLDOWN_ACTIVE"


def test_selective_abstention_notary_gate_mandate_outbox_and_mcp_v070(tmp_path: Path) -> None:
    profile = load_candidate_profile("data/fixtures/candidate_profile.example.json")
    ref_now = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)
    policy = ApplicationPolicy(
        mode=ExecutionMode.AUTO,
        enable_real_apply=True,
        auto_apply_enabled=True,
        auto_min_score=0.50,
    )

    class _AbstainingJudge:
        def __init__(self, inner):
            self._inner = inner

        def evaluate(self, v, slot, prof):
            rep = self._inner.evaluate(v, slot, prof)
            rep.abstain_borderline = True
            return rep

    llm = LocalHeuristicLLMProvider()
    auth = MandateAuthority(secrets.token_bytes(32))
    with SQLiteStateRepository(tmp_path / "pipe_v7.db") as repo:
        pipe = ApplicationPipeline(
            policy=policy,
            repository=repo,
            submitter=HITLAssistedSubmitter(tmp_path / "q7"),
            tier0_filter=Tier0Filter(policy),
            tier1_scorer=Tier1HybridScorer(),
            slot_selector=ResumeSlotSelector(),
            judge=_AbstainingJudge(MirrorHHJudge(llm, policy)),
            cover_letter_gen=CoverLetterGenerator(llm, AntiSlopLinter(policy)),
            mandate_authority=auth,
            enable_notary_gate=True,
        )
        res = pipe.process_vacancy(_vac(), profile, now=ref_now)
        # Selective Abstention принудительно направил AUTO в HITL!
        assert res.state is ApplicationState.AWAITING_APPROVAL
        assert res.reason == "ABSTAIN_BORDERLINE_UNCERTAINTY"

        rec = repo.get_application("vac_seam_1")
        assert rec is not None and rec.cover_letter
        mandate = auth.issue(
            "vac_seam_1", rec.resume_id or "res_python_backend", rec.cover_letter,
            draft_revision=review_draft(rec)["revision"], now=ref_now,
        )
        submitted = pipe.approve_and_submit("vac_seam_1", now=ref_now, mandate=mandate)
        assert submitted.state is ApplicationState.SUBMITTED
        assert len(repo.outbox_list()) == 1
        assert repo.outbox_list()[0].idempotency_key == "submit:vac_seam_1"
        ok, mismatches = repo.verify_state_event_consistency()
        assert ok is True and mismatches == []

    # Проверка 16-го MCP-инструмента audit_system_seams
    raw_vacs = load_json("data/fixtures/sample_vacancies_osint.json")
    reg = MCPToolRegistry(policy=ApplicationPolicy(), profile=profile)
    out = reg.call_tool("audit_system_seams", {"vacancies": raw_vacs})
    assert out["version"] == hh_agent.__version__
    assert out["monotonicity_certified"] is True
