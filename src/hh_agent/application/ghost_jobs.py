"""Детектор переопубликаций (repost) и зависших вакансий (Ghost Jobs, advisory)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from hh_agent.domain.models import Vacancy, utc_now

from .scoring import tokenize_tech


@dataclass(frozen=True)
class GhostJobReport:
    vacancy_id: str
    is_repost: bool
    is_stale: bool
    age_days: int
    advisory_flags: tuple[str, ...]
    matched_prior_ids: tuple[str, ...]
    hard_block: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "vacancy_id": self.vacancy_id,
            "is_repost": self.is_repost,
            "is_stale": self.is_stale,
            "age_days": self.age_days,
            "advisory_flags": list(self.advisory_flags),
            "matched_prior_ids": list(self.matched_prior_ids),
            "hard_block": self.hard_block,
        }


def _title_similarity(left: str, right: str) -> float:
    a = set(tokenize_tech(left))
    b = set(tokenize_tech(right))
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def detect_stale_posting(
    vacancy: Vacancy,
    now: datetime | None = None,
    *,
    stale_days: int = 30,
) -> bool:
    ref_now = now or utc_now()
    age_days = (ref_now - vacancy.published_at).total_seconds() / 86400.0
    return age_days > stale_days


def detect_repost(
    new_vacancy: Vacancy,
    existing_vacancies: Sequence[Vacancy],
    *,
    now: datetime | None = None,
    stale_days: int = 30,
    title_similarity_threshold: float = 0.60,
) -> GhostJobReport:
    """Находит переопубликованные и старые объявления. Всегда advisory, без жёсткой блокировки."""
    ref_now = now or utc_now()
    age_days = max(0, int((ref_now - new_vacancy.published_at).total_seconds() // 86400))
    emp_key = new_vacancy.employer_id.strip().lower()
    matched: list[str] = []
    if emp_key:
        for prior in existing_vacancies:
            if prior.vacancy_id == new_vacancy.vacancy_id:
                continue
            if prior.employer_id.strip().lower() != emp_key:
                continue
            if not prior.archived:
                continue
            if new_vacancy.published_at <= prior.published_at:
                continue
            if _title_similarity(new_vacancy.title, prior.title) >= title_similarity_threshold:
                matched.append(prior.vacancy_id)

    is_repost = bool(matched)
    is_stale = detect_stale_posting(new_vacancy, now=ref_now, stale_days=stale_days)
    flags: list[str] = []
    if is_repost:
        flags.append("POSSIBLE_REPOST")
    if is_repost or is_stale:
        flags.append("GHOST_JOB_RISK")
    ghost_hard_block = False
    return GhostJobReport(
        vacancy_id=new_vacancy.vacancy_id,
        is_repost=is_repost,
        is_stale=is_stale,
        age_days=age_days,
        advisory_flags=tuple(flags),
        matched_prior_ids=tuple(sorted(matched)),
        hard_block=ghost_hard_block,
    )


def detect_reposts_batch(
    vacancies: Sequence[Vacancy],
    *,
    now: datetime | None = None,
    stale_days: int = 30,
    title_similarity_threshold: float = 0.60,
) -> list[GhostJobReport]:
    """Пакетный детектор репостов и старых вакансий O(N) с группировкой по работодателю."""
    ref_now = now or utc_now()
    title_tokens = {v.vacancy_id: frozenset(tokenize_tech(v.title)) for v in vacancies}
    archived_by_emp: dict[str, list[tuple[Vacancy, frozenset[str]]]] = {}
    for v in vacancies:
        if not v.archived:
            continue
        emp_key = v.employer_id.strip().lower()
        if emp_key:
            archived_by_emp.setdefault(emp_key, []).append((v, title_tokens[v.vacancy_id]))

    reports: list[GhostJobReport] = []
    for vac in vacancies:
        age_days = max(0, int((ref_now - vac.published_at).total_seconds() // 86400))
        emp_key = vac.employer_id.strip().lower()
        matched: list[str] = []
        a = title_tokens[vac.vacancy_id]
        if emp_key and a:
            for prior, b in archived_by_emp.get(emp_key, ()):
                if prior.vacancy_id == vac.vacancy_id or vac.published_at <= prior.published_at or not b:
                    continue
                if len(a & b) / len(a | b) >= title_similarity_threshold:
                    matched.append(prior.vacancy_id)
        is_repost = bool(matched)
        is_stale = detect_stale_posting(vac, now=ref_now, stale_days=stale_days)
        flags: list[str] = []
        if is_repost:
            flags.append("POSSIBLE_REPOST")
        if is_repost or is_stale:
            flags.append("GHOST_JOB_RISK")
        reports.append(
            GhostJobReport(
                vacancy_id=vac.vacancy_id,
                is_repost=is_repost,
                is_stale=is_stale,
                age_days=age_days,
                advisory_flags=tuple(flags),
                matched_prior_ids=tuple(sorted(matched)),
                hard_block=False,
            )
        )
    return reports


