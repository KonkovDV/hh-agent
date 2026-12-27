"""Чистые доменные правила проверки Единого профиля (единый источник правды)."""

from __future__ import annotations

import re
from collections import defaultdict

from .models import CandidateProfile

_PARENS_RE = re.compile(r"\([^)]*\)")
_BENCHMARK_METRIC_POST_RE = re.compile(
    r"\b(leetcode|rosalind|codeforces|kaggle|codewars)\b[^0-9\n.;]{0,16}?(\d[\d \u00a0]{0,6}\d|\d+)",
    re.IGNORECASE,
)
_BENCHMARK_METRIC_PRE_RE = re.compile(
    r"(\d[\d \u00a0]{0,6}\d|\d+)\s+(?:задач[аи]?|problems?|решен[оа]?|tasks?)\s+(?:на|в|in|on)?\s*\b(leetcode|rosalind|codeforces|kaggle|codewars)\b",
    re.IGNORECASE,
)


def has_multi_role_title(title: str) -> bool:
    """Отличает несколько ролей (`/`, `|`, `,` вне скобок, длина > 70) от стека в скобках."""
    if "/" in title or "|" in title:
        return True
    without_parens = _PARENS_RE.sub("", title)
    if "," in without_parens:
        return True
    return len(title.strip()) > 70


def find_missing_salary_slot_ids(profile: CandidateProfile) -> list[str]:
    """Возвращает ID слотов резюме без указанной желаемой зарплаты."""
    return [slot.resume_id for slot in profile.resume_slots if slot.desired_salary_rub is None]


def find_timeline_conflicts(profile: CandidateProfile) -> dict[str, list[str]]:
    """Находит компании с разными интервалами дат (start_date, end_date) между ExperienceVariant."""
    variants_by_id = {v.variant_id: v for v in profile.experience_variants}
    company_ranges: dict[str, list[tuple[str, str, str | None]]] = defaultdict(list)
    for slot in profile.resume_slots:
        for vid in slot.experience_variant_ids:
            ev = variants_by_id.get(vid)
            if ev is not None:
                company_ranges[ev.company.strip().lower()].append((ev.variant_id, ev.start_date, ev.end_date))
    conflicts: dict[str, list[str]] = {}
    for company_key, entries in company_ranges.items():
        unique_spans = {(s, e) for _, s, e in entries}
        if len(unique_spans) > 1:
            conflicts[company_key] = sorted({vid for vid, _, _ in entries})
    return conflicts


def find_metric_conflicts(profile: CandidateProfile) -> dict[str, tuple[list[str], list[int]]]:
    """Находит противоречивые значения счётчиков одной платформы (LeetCode/Rosalind/etc.) в фактах."""
    metric_values: dict[str, set[int]] = defaultdict(set)
    metric_facts: dict[str, set[str]] = defaultdict(set)
    for fact in profile.evidence_facts:
        combined = f"{fact.exact_claim} {fact.personal_role}"
        for m in _BENCHMARK_METRIC_POST_RE.finditer(combined):
            label = m.group(1).lower()
            digits = re.sub(r"[\s\u00a0]+", "", m.group(2))
            if digits.isdigit():
                metric_values[label].add(int(digits))
                metric_facts[label].add(fact.fact_id)
        for m in _BENCHMARK_METRIC_PRE_RE.finditer(combined):
            digits = re.sub(r"[\s\u00a0]+", "", m.group(1))
            label = m.group(2).lower()
            if digits.isdigit():
                metric_values[label].add(int(digits))
                metric_facts[label].add(fact.fact_id)
    return {
        label: (sorted(metric_facts[label]), sorted(vals))
        for label, vals in sorted(metric_values.items())
        if len(vals) > 1
    }
