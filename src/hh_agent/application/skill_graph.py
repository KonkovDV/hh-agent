"""Направленный граф навыков, оценка карьерного гэпа и объяснение соседнего ранга.

Переносит лучшие чистые алгоритмы из `KonkovDV/fsp-talent` (`matching.py`, `career_gap.py`)
без сторонних зависимостей:
- асимметричные направленные рёбра `SKILL_IMPLIES` (`postgresql` закрывает `sql` на 0.85,
  но обратное покрытие остаётся на уровне симметричного соседа `0.30`);
- веса доверия по силе доказательства (`verified_badge=1.0`, `fact_quoted=0.80`, `self_declared=0.55`);
- `analyze_career_gap()` — единственный недостающий навык, открывающий максимум вакансий;
- `explain_neighbor_edge()` — первый фактор в опубликованном порядке, отличающий позицию #i от #(i+1).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final

from hh_agent.domain.models import CandidateProfile, Vacancy

from .scoring import canonicalize_skill_phrase, tokenize_tech

SKILL_TRUST: Final[dict[str, float]] = {
    "verified_badge": 1.00,
    "fact_quoted": 0.80,
    "self_declared": 0.55,
}
_TRUST_RANK: Final[dict[str, int]] = {
    "self_declared": 1,
    "fact_quoted": 2,
    "verified_badge": 3,
}
RELATED_CREDIT: Final[float] = 0.30

# Более узкий инструмент покрывает базовый навык; обратное ребро НЕ подразумевается.
SKILL_IMPLIES: Final[dict[str, dict[str, float]]] = {
    "postgresql": {"sql": 0.85},
    "mysql": {"sql": 0.85},
    "clickhouse": {"sql": 0.70},
    "fastapi": {"python": 0.60},
    "django": {"python": 0.60},
    "flask": {"python": 0.60},
    "kubernetes": {"docker": 0.70},
    "typescript": {"javascript": 0.80},
    "nextjs": {"react": 0.75},
    "pytorch": {"python": 0.55, "ml": 0.80},
    "airflow": {"python": 0.50},
    "spark": {"sql": 0.55},
}

SKILL_RELATED: Final[tuple[frozenset[str], ...]] = (
    frozenset({"postgresql", "mysql", "sql", "clickhouse"}),
    frozenset({"fastapi", "django", "flask"}),
    frozenset({"docker", "kubernetes"}),
    frozenset({"kafka", "rabbitmq"}),
    frozenset({"react", "vue", "angular", "nextjs"}),
    frozenset({"javascript", "typescript", "nodejs"}),
    frozenset({"go", "rust", "cpp"}),
    frozenset({"pytorch", "tensorflow", "ml"}),
    frozenset({"airflow", "spark"}),
)


def _canon(skill: str) -> str:
    tokens = canonicalize_skill_phrase(skill)
    if tokens:
        return next(iter(sorted(tokens)))
    return skill.strip().casefold()


def _best_trust(current: str | None, candidate: str) -> str:
    if current is None:
        return candidate
    return candidate if _TRUST_RANK.get(candidate, 0) >= _TRUST_RANK.get(current, 0) else current


def build_candidate_skill_trust(profile: CandidateProfile) -> dict[str, str]:
    """Строит карту `canonical_skill -> strongest_trust_tier` по всему профилю."""
    trust: dict[str, str] = {}
    for slot in profile.resume_slots:
        for sk in slot.key_skills:
            for tok in canonicalize_skill_phrase(sk):
                trust[tok] = _best_trust(trust.get(tok), "self_declared")
    for fact in profile.evidence_facts:
        for sk in fact.skills:
            for tok in canonicalize_skill_phrase(sk):
                trust[tok] = _best_trust(trust.get(tok), "fact_quoted")
        for tok in tokenize_tech(fact.exact_claim):
            trust[tok] = _best_trust(trust.get(tok), "fact_quoted")
    for vs in profile.verified_skills:
        for tok in canonicalize_skill_phrase(vs.skill):
            trust[tok] = _best_trust(trust.get(tok), "verified_badge")
    return trust


@dataclass(frozen=True)
class DirectedSkillCoverage:
    coverage_ratio: float
    weighted_score: float
    matched_exact: dict[str, float]
    matched_implied: dict[str, tuple[str, float]]
    matched_related: dict[str, tuple[str, float]]
    missing: tuple[str, ...]


def score_directed_skill_coverage(
    required_skills: Sequence[str],
    candidate_trust: Mapping[str, str],
) -> DirectedSkillCoverage:
    """Вычисляет направленное покрытие требуемых навыков с учётом силы доказательств."""
    reqs = list(dict.fromkeys(_canon(s) for s in required_skills if _canon(s)))
    if not reqs:
        return DirectedSkillCoverage(
            coverage_ratio=1.0,
            weighted_score=1.0,
            matched_exact={},
            matched_implied={},
            matched_related={},
            missing=(),
        )

    matched_exact: dict[str, float] = {}
    matched_implied: dict[str, tuple[str, float]] = {}
    matched_related: dict[str, tuple[str, float]] = {}
    missing: list[str] = []
    total = 0.0

    for req in reqs:
        if req in candidate_trust:
            credit = SKILL_TRUST.get(candidate_trust[req], 0.55)
            matched_exact[req] = round(credit, 4)
            total += credit
            continue

        best_imp: tuple[str, float] | None = None
        for tool, trust_name in candidate_trust.items():
            edge = SKILL_IMPLIES.get(tool, {}).get(req, 0.0)
            if edge <= 0.0:
                continue
            credit = edge * SKILL_TRUST.get(trust_name, 0.55)
            if best_imp is None or credit > best_imp[1]:
                best_imp = (tool, credit)
        if best_imp is not None:
            matched_implied[req] = (best_imp[0], round(best_imp[1], 4))
            total += best_imp[1]
            continue

        best_rel: tuple[str, float] | None = None
        for group in SKILL_RELATED:
            if req not in group:
                continue
            for sibling in sorted(group - {req}):
                if sibling in candidate_trust:
                    credit = RELATED_CREDIT * SKILL_TRUST.get(candidate_trust[sibling], 0.55)
                    if best_rel is None or credit > best_rel[1]:
                        best_rel = (sibling, credit)
        if best_rel is not None:
            matched_related[req] = (best_rel[0], round(best_rel[1], 4))
            total += best_rel[1]
            continue

        missing.append(req)

    covered = len(matched_exact) + len(matched_implied)
    return DirectedSkillCoverage(
        coverage_ratio=round(covered / len(reqs), 4),
        weighted_score=round(total / len(reqs), 4),
        matched_exact=matched_exact,
        matched_implied=matched_implied,
        matched_related=matched_related,
        missing=tuple(missing),
    )


def _expand_implied_set(skills: set[str]) -> set[str]:
    expanded = set(skills)
    for tool, targets in SKILL_IMPLIES.items():
        if tool in skills:
            expanded.update(targets.keys())
    return expanded


@dataclass(frozen=True)
class CareerGapItem:
    skill: str
    single_gap_unlocks: int
    total_mentions: int
    vacancy_ids_unlocked: tuple[str, ...]


@dataclass(frozen=True)
class CareerGapReport:
    vacancies_analyzed: int
    top_unlock_skill: str | None
    top_unlock_count: int
    ranked_gaps: list[CareerGapItem]


def analyze_career_gap(
    profile: CandidateProfile,
    vacancies: Sequence[Vacancy],
) -> CareerGapReport:
    """Находит единственный недостающий навык, закрывающий максимум вакансий (`career_gap`)."""
    trust = build_candidate_skill_trust(profile)
    covered = _expand_implied_set(set(trust.keys()))

    single_unlocks: dict[str, list[str]] = {}
    mentions: dict[str, int] = {}
    analyzed = 0

    for vac in vacancies:
        req_set = {_canon(s) for s in vac.key_skills if _canon(s)}
        if not req_set:
            continue
        analyzed += 1
        missing = req_set - covered
        for sk in missing:
            mentions[sk] = mentions.get(sk, 0) + 1
        if len(missing) == 1:
            sole = next(iter(missing))
            single_unlocks.setdefault(sole, []).append(vac.vacancy_id)

    all_missing = sorted(
        mentions.keys(),
        key=lambda s: (-len(single_unlocks.get(s, ())), -mentions[s], s),
    )
    ranked = [
        CareerGapItem(
            skill=sk,
            single_gap_unlocks=len(single_unlocks.get(sk, ())),
            total_mentions=mentions[sk],
            vacancy_ids_unlocked=tuple(sorted(single_unlocks.get(sk, ()))),
        )
        for sk in all_missing
    ]
    top = ranked[0] if ranked and ranked[0].single_gap_unlocks > 0 else None
    return CareerGapReport(
        vacancies_analyzed=analyzed,
        top_unlock_skill=top.skill if top else None,
        top_unlock_count=top.single_gap_unlocks if top else 0,
        ranked_gaps=ranked[:20],
    )


def explain_neighbor_edge(
    higher_factors: Sequence[tuple[str, str, float]],
    lower_factors: Sequence[tuple[str, str, float]],
    *,
    min_gap: float = 1e-4,
) -> dict[str, Any] | None:
    """Возвращает первый фактор (в опубликованном порядке), ставящий позицию #i выше #(i+1)."""
    lower_map = {key: val for key, _, val in lower_factors}
    for key, label, higher_val in higher_factors:
        if key not in lower_map:
            continue
        gap = higher_val - lower_map[key]
        if gap > min_gap:
            return {
                "key": key,
                "label": label,
                "points": round(gap, 4),
                "text": f"Выше следующей позиции по фактору «{label}» (+{gap:.3f})",
            }
    return None
