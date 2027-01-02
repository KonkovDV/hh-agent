"""Tests for SOTA ideas adopted from KonkovDV repositories (2027)."""

from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest

from hh_agent.application.audit_sampling import weighted_sample_without_replacement
from hh_agent.application.evidence_weighted import compute_weighted_skill_coverage, skill_evidence_weights
from hh_agent.application.sequential_eval import compute_betting_e_process
from hh_agent.domain.models import VerificationLevel, VerifiedSkill
from hh_agent.infrastructure.loaders import load_candidate_profile, load_vacancies

ROOT = Path(__file__).resolve().parents[1]


def test_betting_e_process_rejects_clear_positive_shift_and_never_false_rejects_zeros() -> None:
    positive = compute_betting_e_process([1.0] * 30, null_mean=0.5, alpha=0.05)
    assert positive.rejected is True
    assert positive.e_value > positive.threshold
    assert positive.observations == 30
    assert all(value >= 1.0 for value in positive.trajectory)

    negative = compute_betting_e_process([0.0] * 30, null_mean=0.5, alpha=0.05)
    assert negative.rejected is False
    assert negative.trajectory[-1] < 1.0

    with pytest.raises(ValueError, match="observations"):
        compute_betting_e_process([], null_mean=0.5)
    with pytest.raises(ValueError, match="observations must be finite"):
        compute_betting_e_process([1.2], null_mean=0.5)


def test_weighted_audit_sampling_is_reproducible_weighted_and_verifiable() -> None:
    items = [f"item_{i}" for i in range(10)]
    weights = [1000.0] + [1.0] * 9
    sample_a = weighted_sample_without_replacement(items, weights, 1, seed=b"future-randomness")
    sample_b = weighted_sample_without_replacement(items, weights, 1, seed=b"future-randomness")
    assert sample_a.selected == sample_b.selected
    assert sample_a.selected == ("item_0",)
    assert sample_a.selection_commitment_sha256 == sample_b.selection_commitment_sha256
    assert len(sample_a.seed_sha256) == 64

    with pytest.raises(ValueError, match="positive finite"):
        weighted_sample_without_replacement(items, [1.0] * 9 + [0.0], 1, seed=1)
    with pytest.raises(ValueError, match="sample_size"):
        weighted_sample_without_replacement(items, weights, 11, seed=1)


def test_evidence_weighted_skill_coverage_prioritizes_verified_evidence() -> None:
    profile = load_candidate_profile(ROOT / "data" / "fixtures" / "candidate_profile.example.json")
    vacancy = load_vacancies(ROOT / "data" / "fixtures" / "sample_vacancies.json")[0]
    base = compute_weighted_skill_coverage(vacancy, profile)
    assert 0.0 <= base.score <= 1.0
    assert base.total_required == len(vacancy.key_skills)

    skill = vacancy.key_skills[0]
    stronger = dataclasses.replace(
        profile,
        verified_skills=profile.verified_skills + (VerifiedSkill(skill, VerificationLevel.ETK_VERIFIED),),
    )
    weights = skill_evidence_weights(stronger)
    assert weights[skill.casefold()] == 1.0
    assert compute_weighted_skill_coverage(vacancy, stronger).score >= base.score
