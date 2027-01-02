"""Evidence-weighted skill coverage inspired by fsp-talent evidence grades."""

from __future__ import annotations

from dataclasses import dataclass

from hh_agent.domain.models import CandidateProfile, Vacancy, VerificationLevel

_LEVEL_WEIGHT: dict[VerificationLevel, float] = {
    VerificationLevel.ETK_VERIFIED: 1.0,
    VerificationLevel.GOSUSLUGI_SKILL: 1.0,
    VerificationLevel.HH_TEST: 0.95,
    VerificationLevel.GITHUB_PUBLIC: 0.85,
    VerificationLevel.SELF_DECLARED: 0.55,
}


@dataclass(frozen=True)
class WeightedSkillCoverage:
    score: float
    matched_weight: float
    total_required: int
    per_skill: tuple[tuple[str, float], ...]


def skill_evidence_weights(profile: CandidateProfile) -> dict[str, float]:
    """Map lowercased skill -> best evidence weight (0..1)."""
    weights: dict[str, float] = {}

    def bump(skill: str, weight: float) -> None:
        key = skill.strip().casefold()
        if key and weight > weights.get(key, 0.0):
            weights[key] = round(min(1.0, max(0.0, weight)), 4)

    for verified in profile.verified_skills:
        bump(verified.skill, _LEVEL_WEIGHT[verified.source])
    for fact in profile.evidence_facts:
        weight = 1.0 if fact.verification_status in {
            VerificationLevel.ETK_VERIFIED,
            VerificationLevel.GOSUSLUGI_SKILL,
        } else 0.75 if fact.exact_claim.strip() else 0.55
        for skill in fact.skills:
            bump(skill, weight)
    for slot in profile.resume_slots:
        for skill in slot.key_skills:
            bump(skill, _LEVEL_WEIGHT[VerificationLevel.SELF_DECLARED])
    return weights


def compute_weighted_skill_coverage(vacancy: Vacancy, profile: CandidateProfile) -> WeightedSkillCoverage:
    weights = skill_evidence_weights(profile)
    required = list(vacancy.key_skills)
    per_skill = tuple((skill, weights.get(skill.strip().casefold(), 0.0)) for skill in required)
    matched = sum(weight for _, weight in per_skill)
    total = len(required)
    return WeightedSkillCoverage(
        score=round(matched / total, 4) if total else 0.0,
        matched_weight=round(matched, 4),
        total_required=total,
        per_skill=per_skill,
    )
