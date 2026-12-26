"""Интеграционные тесты ApplicationPipeline + SQLiteStateRepository (WAL)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from hh_agent.application.cover_letter import AntiSlopLinter, CoverLetterGenerator
from hh_agent.application.filters import Tier0Filter
from hh_agent.application.mirror_judge import MirrorHHJudge
from hh_agent.application.pipeline import ApplicationPipeline
from hh_agent.application.scoring import ResumeSlotSelector, Tier1HybridScorer
from hh_agent.domain.models import ApplicationState
from hh_agent.infrastructure.llm_providers import LocalHeuristicLLMProvider
from hh_agent.infrastructure.loaders import load_candidate_profile, load_policy, load_vacancies
from hh_agent.infrastructure.storage_sqlite import SQLiteStateRepository
from hh_agent.infrastructure.submitter_hitl import HITLAssistedSubmitter


def test_pipeline_end_to_end_idempotency_and_approve(tmp_path: Path) -> None:
    policy = load_policy("config/policy.example.json")
    profile = load_candidate_profile("data/fixtures/candidate_profile.example.json")
    vacancies = load_vacancies("data/fixtures/sample_vacancies.json")
    ref_now = datetime(2026, 12, 26, 15, 0, tzinfo=UTC)

    db_path = tmp_path / "test.db"
    review_dir = tmp_path / "review_queue"
    llm = LocalHeuristicLLMProvider()

    with SQLiteStateRepository(db_path) as repo:
        pipeline = ApplicationPipeline(
            policy=policy,
            repository=repo,
            submitter=HITLAssistedSubmitter(review_dir),
            tier0_filter=Tier0Filter(policy),
            tier1_scorer=Tier1HybridScorer(),
            slot_selector=ResumeSlotSelector(policy.dilution_penalty_weight),
            judge=MirrorHHJudge(llm, policy),
            cover_letter_gen=CoverLetterGenerator(llm, AntiSlopLinter(policy)),
        )

        results = {r.vacancy_id: r for r in pipeline.run_batch(vacancies, profile, now=ref_now)}

        assert results["vac_001"].state == ApplicationState.AWAITING_APPROVAL
        assert results["vac_001"].resume_id == "res_python_backend"
        assert results["vac_002"].state == ApplicationState.PAUSED_HUMAN_ACTION
        assert results["vac_003"].state == ApplicationState.AWAITING_APPROVAL
        assert results["vac_003"].resume_id == "res_bioinfo_dev"
        assert results["vac_004"].state == ApplicationState.COOLDOWN_DEFERRED
        assert results["vac_005"].state == ApplicationState.HARD_FILTERED
        assert results["vac_006"].state == ApplicationState.HARD_FILTERED
        assert results["vac_007"].state == ApplicationState.PAUSED_HUMAN_ACTION
        assert results["vac_008"].state == ApplicationState.TIER1_REJECTED

        # Карточки HITL созданы на диске
        assert results["vac_001"].artifact_path is not None
        assert Path(results["vac_001"].artifact_path).exists()

        # Повторный запуск идемпотентен для уже обработанных вакансий
        second = {r.vacancy_id: r for r in pipeline.run_batch(vacancies, profile, now=ref_now)}
        assert second["vac_001"].reason == "SKIPPED_DUPLICATE"
        assert second["vac_008"].reason == "SKIPPED_DUPLICATE"

        # Подтверждение человеком переводит AWAITING_APPROVAL -> APPROVED -> SUBMITTED
        approved = pipeline.approve_and_submit("vac_001", now=ref_now)
        assert approved.state == ApplicationState.SUBMITTED
        assert repo.count_submitted_since(datetime(2026, 12, 26, 0, 0, tzinfo=UTC)) == 1

        stats = repo.get_funnel_stats()
        assert stats["total_vacancies"] == 8
        assert stats["by_state"]["SUBMITTED"] == 1
        assert stats["active_cooldowns"] >= 2
