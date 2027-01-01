"""Сравнение способов поиска вакансий на одном локальном снимке данных."""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterator
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Any

from hh_agent.domain.models import (
    ApplicationPolicy,
    CandidateProfile,
    Vacancy,
    Verdict,
    utc_now,
)

from .filters import Tier0Filter
from .local_heuristics import LocalHeuristicLLMProvider
from .mirror_judge import MirrorHHJudge, compute_deterministic_score
from .nlp_guard import extract_positive_tech_terms
from .requirements import searchable_terms
from .rrf_ranker import ReciprocalRankFusionRanker
from .scoring import PARSER_SYNONYM_MAP, PARSER_TECH_TERMS, TECH_TOKEN_RE, ResumeSlotSelector


@dataclass(frozen=True)
class SearchHit:
    vacancy_id: str
    wave: str
    matched_terms: tuple[str, ...]
    quality: float
    confirmed: int
    mandatory: int
    rrf: float

    @property
    def complete(self) -> bool:
        return self.confirmed == self.mandatory > 0


def _literal(title: str) -> set[str]:
    return set(TECH_TOKEN_RE.findall(title.casefold().replace("-", " ")))


def _terms(text: str) -> set[str]:
    return extract_positive_tech_terms(text, PARSER_TECH_TERMS, PARSER_SYNONYM_MAP)


def _waves(
    pool: dict[str, Vacancy], profile: CandidateProfile,
) -> Iterator[tuple[str, dict[str, tuple[str, ...]]]]:
    # Раздельные поля позволяют расширять запрос, не теряя источник совпадения.
    titles = [_literal(slot.title) for slot in profile.resume_slots]
    index: dict[str, set[str]] = defaultdict(set)
    for vid, vacancy in pool.items():
        for word in _literal(vacancy.title):
            index[word].add(vid)
    literal: set[str] = set()
    for title in titles:
        if title:
            literal.update(set.intersection(*(index[word] for word in title)))
    yield "title", dict.fromkeys(sorted(literal), ())
    terms = {
        term for slot in profile.resume_slots for field in (slot.title, *slot.key_skills)
        for term in _terms(field)
    }
    skills: dict[str, tuple[str, ...]] = {}
    descriptions: dict[str, tuple[str, ...]] = {}
    if terms:
        for vid in sorted(pool.keys() - literal):
            header, body = searchable_terms(pool[vid])
            if match := terms & header:
                skills[vid] = tuple(sorted(match))
            elif match := terms & body:
                descriptions[vid] = tuple(sorted(match))
    yield "skills", skills
    yield "description", descriptions


def _summary(hits: list[SearchHit], k: int, checked: int) -> dict[str, Any]:
    # RRF сравним внутри одной волны. При равенстве сохраняем порядок поиска.
    top = sorted(hits, key=lambda h: -h.quality)[:k]
    return {
        "checked": checked,
        "q_at_k": round(sum(h.quality for h in top) / k, 6),
        "full_at_k": sum(h.complete for h in top),
        "empty": k - len(top),
        "results": [{**asdict(h), "complete": h.complete} for h in top],
    }


def compare_search(
    vacancies: list[Vacancy],
    profile: CandidateProfile,
    policy: ApplicationPolicy,
    *,
    k: int = 5,
    budget: int = 20,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Сначала заголовки, затем менее строгие поля. Одна оценка на ID за весь опыт."""
    if not 1 <= k <= budget <= 1000:
        raise ValueError("Допустимые значения: 1 <= k <= budget <= 1000")
    if not profile.resume_slots:
        raise ValueError("Для сравнения нужно хотя бы одно резюме")
    ref = now or utc_now()
    rejected: Counter[str] = Counter()
    pool: dict[str, Vacancy] = {}
    conflicts: set[str] = set()
    for v in vacancies:
        vid = v.vacancy_id
        if not vid.strip():
            rejected["EMPTY_ID"] += 1
        elif vid in pool:
            old = pool[vid]
            if v != old or v.reviewed_requirement != old.reviewed_requirement:
                conflicts.add(vid)
        else:
            pool[vid] = v
    gate = Tier0Filter(policy)
    for vid in list(pool):
        if vid in conflicts:
            rejected["CONFLICTING_ID"] += 1
            del pool[vid]
            continue
        decision = gate.evaluate(pool[vid], profile, now=ref)
        if not decision.passed:
            rejected[decision.reason.partition(":")[0]] += 1
            del pool[vid]

    judge = MirrorHHJudge(LocalHeuristicLLMProvider(), policy)
    selector = ResumeSlotSelector()
    ranker = ReciprocalRankFusionRanker()
    hits: list[SearchHit] = []
    checked = 0
    baseline = _summary([], k, 0)
    trace: list[dict[str, Any]] = []
    waves = _waves(pool, profile)
    for wave, matches in waves:
        before = checked
        if checked < budget and matches:
            ranked = ranker.rank([pool[vid] for vid in matches], profile, now=ref)
            for item in ranked[:budget - checked]:
                vacancy = pool[item.vacancy_id]
                slot = selector.select(vacancy, profile, now=ref).selected_slot
                report = judge.evaluate(vacancy, slot, profile)
                checked += 1
                # Единая шкала без бонуса за верификацию. Неизвестный порог требует проверки.
                quality, _, veto = compute_deterministic_score(report.evaluations)
                if veto or quality is None:
                    rejected["CUTOFF" if veto else "REVIEW"] += 1
                    continue
                required = [ev for ev in report.evaluations if ev.is_mandatory]
                hits.append(SearchHit(
                    item.vacancy_id, wave, matches[item.vacancy_id], quality,
                    sum(ev.verdict == Verdict.YES for ev in required), len(required), item.rrf_score,
                ))
        trace.append({"wave": wave, "found": len(matches), "checked": checked - before})
        if wave == "title":
            baseline = _summary(hits, k, checked)
        if checked == budget or sum(h.complete for h in hits) >= k:
            break
    return {
        "k": k, "budget": budget,
        "eligible": len(pool), "excluded": dict(sorted(rejected.items())),
        "waves": trace, "strict": baseline, "expanded": _summary(hits, k, checked),
    }
