"""Тесты v0.4.0: EmployerOSINT, ИНН ФНС, BM25+RRF, PAVA, Thompson Sampling, LLM Cache, A2A/W3C VC 2.0."""

from __future__ import annotations

import json
import random
from datetime import UTC, datetime, timedelta
from pathlib import Path

from hh_agent.application.bandit import ThompsonSamplingRouter
from hh_agent.application.calibration import IsotonicCalibrator
from hh_agent.application.employer_osint import EmployerOSINTEngine
from hh_agent.application.mirror_judge import MirrorHHJudge
from hh_agent.application.rrf_ranker import BM25CorpusScorer, ReciprocalRankFusionRanker
from hh_agent.domain.inn import inn_is_valid, published_inn
from hh_agent.domain.models import (
    ApplicationPolicy,
    ApplicationState,
    BanditArmStats,
    GhostJobStatus,
    VacancyTier,
)
from hh_agent.infrastructure.llm_providers import LocalHeuristicLLMProvider
from hh_agent.infrastructure.loaders import load_candidate_profile, load_json, load_vacancies
from hh_agent.infrastructure.storage_sqlite import SQLiteStateRepository
from hh_agent.interfaces.mcp_server import MCPToolRegistry
from hh_agent.interfaces.protocol_2027 import build_a2a_agent_card, build_vc_claim_bundle


def test_inn_checksum_fns() -> None:
    assert inn_is_valid("7700000016") is True  # синтетический валидный ИНН (контрольная сумма ФНС)
    assert inn_is_valid("7700000017") is False
    assert inn_is_valid("not-digits") is False
    assert published_inn("7700000016") is True
    assert published_inn(None) is False


def test_employer_osint_distinguishes_deficit_ghost_and_fresh() -> None:
    vacs = load_vacancies("data/fixtures/sample_vacancies_osint.json")
    by_id = {v.vacancy_id: v for v in vacs}
    now = datetime(2026, 12, 26, 15, 0, tzinfo=UTC)
    engine = EmployerOSINTEngine()

    # Старая нишевая вакансия с 2 активными соседями -> CHRONIC_NICHE_DEFICIT + скрытый стек
    csp = engine.analyze(by_id["osint_csp_bio"], vacs, inn="7700000016", now=now)
    assert csp.ghost_status is GhostJobStatus.CHRONIC_NICHE_DEFICIT
    assert csp.recommended_tier is VacancyTier.TIER_S_SNIPER
    assert csp.open_vacancies_count == 3
    assert csp.inn_valid is True
    for tech in ("slurm", "clickhouse", "airflow", "kubernetes", "apptainer", "harbor"):
        assert tech in csp.inferred_infra_stack
    assert "российское гражданство" in csp.hidden_constraints
    assert "закрытый контур" in csp.hidden_constraints

    # Кадровый резерв -> GHOST_RISK / TIER_C_SKIP
    ghost = engine.analyze(by_id["osint_ghost_reserve"], vacs, now=now)
    assert ghost.ghost_status is GhostJobStatus.GHOST_RISK
    assert ghost.recommended_tier is VacancyTier.TIER_C_SKIP

    # Свежая вакансия -> ACTIVE_FRESH
    fresh = engine.analyze(by_id["osint_fintech_fresh"], vacs, now=now)
    assert fresh.ghost_status is GhostJobStatus.ACTIVE_FRESH


def test_bm25_and_rrf_ranker() -> None:
    profile = load_candidate_profile("data/fixtures/candidate_profile.example.json")
    vacs = load_vacancies("data/fixtures/sample_vacancies_osint.json")
    now = datetime(2026, 12, 26, 15, 0, tzinfo=UTC)

    bm25 = BM25CorpusScorer().score_all(vacs, {"cwl", "wgs", "python"})
    assert bm25["osint_csp_bio"] > bm25["osint_php_noise"]

    ranked = ReciprocalRankFusionRanker().rank(vacs, profile, now=now)
    assert len(ranked) == len(vacs)
    assert set(ranked[0].ranks.keys()) == {"bm25", "skill_role", "first_wave", "comp_health"}
    # PHP-шум и кадровый резерв ниже лучших целевых вакансий
    order = [r.vacancy_id for r in ranked]
    assert order.index("osint_fintech_fresh") < order.index("osint_php_noise")
    assert order.index("osint_csp_bio") < order.index("osint_ghost_reserve")


def test_isotonic_calibrator_pava_and_judge_integration() -> None:
    cal = IsotonicCalibrator()
    scores = [0.1, 0.2, 0.4, 0.45, 0.5, 0.7, 0.85, 0.95]
    labels = [0.0, 0.0, 1.0, 0.0, 0.5, 0.5, 1.0, 1.0]
    report = cal.fit(scores, labels)
    assert report.sample_size == len(scores)
    assert 0.0 <= report.brier_score <= 1.0
    assert 0.0 <= report.ece <= 1.0

    # Строгая монотонность PAVA
    grid = [0.0, 0.2, 0.4, 0.6, 0.8, 1.0]
    preds = [cal.predict_proba(x) for x in grid]
    assert all(preds[i] <= preds[i + 1] for i in range(len(preds) - 1))
    assert cal.should_abstain(0.45) is True
    assert cal.should_abstain(0.90) is False

    profile = load_candidate_profile("data/fixtures/candidate_profile.example.json")
    vac = load_vacancies("data/fixtures/sample_vacancies.json")[0]
    judge = MirrorHHJudge(LocalHeuristicLLMProvider(), ApplicationPolicy(), calibrator=cal)
    j_report = judge.evaluate(vac, profile.resume_slots[0], profile)
    assert j_report.calibrated_invite_prob is not None
    assert 0.0 <= j_report.calibrated_invite_prob <= 1.0


def test_thompson_sampling_router_and_sqlite_llm_cache(tmp_path: Path) -> None:
    arms = [
        BanditArmStats("res1::direct", "res1", "direct_tech_bullets", 1.0, 1.0, 0.5, 0),
        BanditArmStats("res1::osint", "res1", "osint_problem_fit", 1.0, 1.0, 0.5, 0),
    ]
    chosen, ranked = ThompsonSamplingRouter.select_arm(arms, rng=random.Random(7))
    assert chosen.arm_id in {"res1::direct", "res1::osint"}
    assert len(ranked) == 2

    updated = ThompsonSamplingRouter.update_arm(arms[1], ApplicationState.INVITED)
    assert updated.alpha == 2.0 and updated.pulls == 1 and updated.posterior_mean > 0.6
    updated_rej = ThompsonSamplingRouter.update_arm(updated, ApplicationState.REJECTED)
    assert updated_rej.beta == 2.0 and updated_rej.pulls == 2

    t0 = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)
    with SQLiteStateRepository(tmp_path / "sota2027.db") as repo:
        repo.bandit_upsert_arm(updated_rej)
        loaded = repo.bandit_get_arms()
        assert len(loaded) == 1 and loaded[0].arm_id == "res1::osint" and loaded[0].pulls == 2

        repo.llm_cache_set("k_hash_1", "gigachat", '{"ok":true}', ttl_sec=60.0, now=t0)
        assert repo.llm_cache_get("k_hash_1", now=t0 + timedelta(seconds=30)) == '{"ok":true}'
        assert repo.llm_cache_get("k_hash_1", now=t0 + timedelta(seconds=61)) is None


def test_zero_pii_a2a_card_vc_bundle_and_new_mcp_tools() -> None:
    profile = load_candidate_profile("data/fixtures/candidate_profile.example.json")
    raw_vacs = load_json("data/fixtures/sample_vacancies_osint.json")

    card = build_a2a_agent_card(profile, ApplicationPolicy())
    card_json = json.dumps(card, ensure_ascii=False)
    for secret_pii in (profile.full_name, profile.email, profile.phone, profile.telegram):
        assert secret_pii not in card_json
    assert card["capabilities"]["humanInTheLoop"] is True
    assert card["privacy"]["zeroPiiExport"] is True

    bundle = build_vc_claim_bundle(profile)
    assert bundle["schemaVersion"] == "w3c-vc-bundle/2.0"
    assert bundle["credentialCount"] > 0
    for cred in bundle["credentials"]:
        assert cred["credentialSubject"]["verificationLevel"] != "self_declared"
        assert len(cred["proofPlaceholder"]["claimDigestSha256"]) == 64

    registry = MCPToolRegistry(policy=ApplicationPolicy(), profile=profile)
    osint_resp = registry.call_tool(
        "osint_employer",
        {"target": raw_vacs[0], "all_vacancies": raw_vacs, "inn": "7700000016"},
    )
    assert osint_resp["ghost_status"] == "CHRONIC_NICHE_DEFICIT"
    rrf_resp = registry.call_tool("rank_vacancies_rrf", {"vacancies": raw_vacs})
    assert len(rrf_resp["ranked"]) == len(raw_vacs)
    a2a_resp = registry.call_tool("export_a2a_agent_card", {})
    assert a2a_resp["agentCard"]["privacy"]["zeroPiiExport"] is True
