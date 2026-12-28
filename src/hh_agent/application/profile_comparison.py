"""Показывает последствия замены профиля до записи. Ничего не объединяет."""

from __future__ import annotations

import unicodedata
from collections import Counter, defaultdict
from typing import Any

from hh_agent.domain.models import CandidateProfile

from .pii import PIIRedactor

_MAX_ROWS = 25
_MAX_LENGTH = 220


def _normalized(text: str) -> str:
    return " ".join(unicodedata.normalize("NFC", text).split())


def _facts(profile: CandidateProfile | None) -> Counter[str]:
    if not profile:
        return Counter()
    return Counter(text for fact in profile.evidence_facts if (text := _normalized(fact.exact_claim)))


def _periods(profile: CandidateProfile | None) -> dict[tuple[str, str], set[tuple[str, str]]]:
    groups: dict[tuple[str, str], set[tuple[str, str]]] = defaultdict(set)
    if profile:
        for job in profile.experience_variants:
            company = _normalized(job.company).casefold()
            role = _normalized(job.role_title).casefold()
            if company and role:
                groups[company, role].add((job.start_date.strip(), (job.end_date or "").strip()))
    return groups


def compare_profiles(current: CandidateProfile | None, proposed: CandidateProfile) -> dict[str, Any]:
    """Идентификаторы импорта зависят от позиции, поэтому сравниваем сами формулировки."""
    redactor = PIIRedactor([proposed.full_name, current.full_name if current else ""])

    def display(value: str) -> str:
        masked = redactor.redact(value).text
        return masked if len(masked) <= _MAX_LENGTH else masked[:_MAX_LENGTH] + "…"

    def examples(items: list[str]) -> dict[str, Any]:
        return {"count": len(items), "examples": [display(text) for text in items[:_MAX_ROWS]]}

    previous, incoming = _facts(current), _facts(proposed)
    before, after = _periods(current), _periods(proposed)
    changed = [key for key in sorted(before.keys() & after.keys()) if before[key] != after[key]]

    def periods(dates: set[tuple[str, str]]) -> list[dict[str, str]]:
        return [{"start": display(start), "end": display(end)} for start, end in sorted(dates)[:_MAX_ROWS]]

    def summary(profile: CandidateProfile | None) -> dict[str, Any]:
        return {
            "titles": [display(s.title) for s in profile.resume_slots[:_MAX_ROWS]] if profile else [],
            "slots": len(profile.resume_slots) if profile else 0,
            "facts": len(profile.evidence_facts) if profile else 0,
            "positions": len(profile.experience_variants) if profile else 0,
            "years": profile.total_years_experience if profile else 0,
        }

    return {
        "current": summary(current), "proposed": summary(proposed),
        "added": examples([text for text in incoming if text not in previous]),
        "removed": examples([text for text in previous if text not in incoming]),
        "shared": examples([text for text in incoming if text in previous]),
        "duplicates": examples([text for text, count in incoming.items() if count > 1]),
        "missing_fields": [
            name for name in ("email", "phone", "telegram", "city", "education")
            if current and getattr(current, name) and not getattr(proposed, name)
        ],
        "date_changes": {
            "count": len(changed),
            "examples": [
                {
                    "company": display(key[0]), "role": display(key[1]),
                    "current": periods(before[key]), "proposed": periods(after[key]),
                    "truncated": max(len(before[key]), len(after[key])) > _MAX_ROWS,
                }
                for key in changed[:_MAX_ROWS]
            ],
        },
    }
