"""Локальная проверка образования и стажа по выбранному резюме."""

from __future__ import annotations

import re
from datetime import date

from hh_agent.domain.models import (
    CandidateProfile,
    CriterionEvaluation,
    EvidenceFact,
    ResumeSlot,
    VacancyRequirement,
    Verdict,
)

_EDUCATION = re.compile(r"\bвысш(?:ее|его|им|ем)\s+(?:\w+\s+)?образовани\w*", re.I)
_NO_DEGREE = re.compile(
    r"\b(?:нет|без|не имею)\s+высшего\s+(?:\w+\s+)?образования\b"
    r"|\bвысшего\s+(?:\w+\s+)?образования\s+(?:нет|не имею)\b"
    r"|\bвысшее\s+(?:\w+\s+)?образование\s+(?:отсутствует|не получено)\b", re.I,
)
_UNCLEAR_DEGREE = re.compile(r"\b(?:не(?:окончен|заверш)\w*|не\s+\w+|получаю|требуется|планирую|студент\w*)\b", re.I)
_PERSONAL = re.compile(
    r"\b(?:руководил[а]?|руковожу|управлял[а]?|управляю|возглавлял[а]?|возглавляю)\s+"
    r"(?:(?:инженерной|проектной|продуктовой|технической|своей|небольшой)\s+)?"
    r"(?:команд(?:ой|у|ами)|отдел(?:ом)?|групп(?:ой|у)|людьми|разработчиками)\b", re.I,
)
_LEAD_TITLE = re.compile(r"\b(?:тимлид|team\s*lead|руководитель\s+(?:группы|команды|отдела))\b", re.I)
_NEGATED = re.compile(r"\b(?:не|без|помогал\w*|помогаю|учился|планирую|начальник|коллега|менеджер)\b", re.I)
_WORDS = {"год": 1, "один": 1, "два": 2, "три": 3, "четыре": 4, "пять": 5,
          "шесть": 6, "семь": 7, "восемь": 8, "девять": 9, "десять": 10,
          "одного": 1, "двух": 2, "трех": 3, "трёх": 3, "четырех": 4, "четырёх": 4,
          "пяти": 5, "шести": 6, "семи": 7, "восьми": 8, "девяти": 9, "десяти": 10}
_DURATION = re.compile(
    rf"(?<![\d.,])\b(\d{{1,3}}|{'|'.join(_WORDS)})"
    r"\s+(лет|года?|месяц\w*)\b", re.I,
)


def _result(req: VacancyRequirement, verdict: Verdict, reason: str, *, source: str = "resume",
            facts: tuple[EvidenceFact, ...] = ()) -> CriterionEvaluation:
    return CriterionEvaluation(
        req.criterion_id, req.text, req.is_mandatory, req.is_cutoff, verdict, source,
        tuple(f.fact_id for f in facts), facts[0].exact_claim if facts else "", reason,
    )


def evaluate_tenure(req: VacancyRequirement, profile: CandidateProfile) -> CriterionEvaluation:
    """Только общий стаж можно сравнивать с общим порогом."""
    if req.min_years is None or req.qualification == "leadership":
        raise ValueError("Не указан порог общего стажа")
    years = profile.total_years_experience
    if years <= 0:
        return _result(req, Verdict.UNKNOWN, "Какой у вас общий стаж?", source="profile.total_years_experience")
    return _result(req, Verdict.YES if years >= req.min_years else Verdict.NO,
                   f"Общий стаж по профилю — {years:g} г. Требуется от {req.min_years:g} г.",
                   source="profile.total_years_experience")


def _degree(req: VacancyRequirement, facts: list[EvidenceFact]) -> CriterionEvaluation:
    match = _EDUCATION.search(req.text)
    words = match[0].casefold().split() if match else []
    field = words[1][:5] if len(words) == 3 else ""
    positive: list[EvidenceFact] = []
    negative = False
    for fact in facts:
        claim = fact.exact_claim
        if _NO_DEGREE.search(claim):
            negative = True
            continue
        degree = _EDUCATION.search(claim)
        if degree and not _UNCLEAR_DEGREE.search(claim) and field in degree[0].casefold():
            positive.append(fact)
    if negative and not positive:
        return _result(req, Verdict.NO, "В резюме прямо указано отсутствие высшего образования.")
    if positive and not negative:
        return _result(req, Verdict.YES, "Образование указано в резюме.", facts=(positive[0],))
    return _result(req, Verdict.UNKNOWN, "Есть ли у вас указанное образование? Уточните уровень и направление.")


def _month_date(raw: str) -> date:
    return date.fromisoformat(raw + "-01" if len(raw) == 7 else raw)


def merged_months(intervals: list[tuple[date, date]]) -> int:
    """Полные календарные месяцы в объединении интервалов [начало, конец)."""
    merged: list[tuple[date, date]] = []
    for start, end in sorted(intervals):
        if start >= end:
            continue
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return sum((e.year - s.year) * 12 + e.month - s.month - int(e.day < s.day) for s, e in merged)


def _leadership(req: VacancyRequirement, facts: list[EvidenceFact], slot: ResumeSlot,
                profile: CandidateProfile) -> CriterionEvaluation:
    # Открытые периоды ограничены датой самого резюме. Перезапуск через год не добавит стажа.
    variants = {v.variant_id: v for v in profile.experience_variants if v.variant_id in slot.experience_variant_ids}
    intervals: dict[str, tuple[date, date]] = {}
    cited: dict[str, EvidenceFact] = {}
    longest = 0
    best: EvidenceFact | None = None
    for fact in facts:
        variant = variants.get(fact.experience_variant_id)
        if not variant or fact.category in {"education", "conditions"}:
            continue
        for sentence in re.split(r"[.!?;,\n]", fact.exact_claim):
            role = _PERSONAL.search(sentence)
            if not role or _NEGATED.search(sentence[:role.start()]):
                continue
            # Общий стаж или длительность проекта рядом с ролью не подтверждают срок руководства.
            durations = list(_DURATION.finditer(sentence))
            adjacent = [
                m for m in durations if (
                    (m.end() <= role.start() and not sentence[m.end():role.start()].strip())
                    or (m.start() >= role.end() and re.fullmatch(
                        r"\s*(?:разработки\s+)?(?:в\s+течение\s+)?", sentence[role.end():m.start()], re.I,
                    ))
                )
            ]
            if durations and len(adjacent) != 1:
                continue
            if adjacent:
                duration = adjacent[0]
                raw, unit = duration[1].lower(), duration[2].lower()
                count = int(raw) if raw.isdigit() else _WORDS[raw]
                months = count if unit.startswith("месяц") else count * 12
                if months > longest:
                    longest, best = months, fact
                continue
            if best is None:
                best = fact
            if not _LEAD_TITLE.search(variant.role_title):
                continue
            try:
                start = _month_date(variant.start_date)
                end = _month_date(variant.end_date) if variant.end_date else slot.updated_at.date()
            except ValueError:
                continue
            if start < end <= slot.updated_at.date():
                intervals[variant.variant_id] = (start, end)
                cited[variant.variant_id] = fact

    dated = merged_months(list(intervals.values()))
    months = max(dated, longest)
    if best is not None and months >= (req.min_years or 0.0) * 12:
        sources = tuple(cited.values()) if dated > longest else (best,)
        detail = f"Стаж руководства по резюме — {months} мес." if months else "Указана личная роль руководителя."
        return _result(req, Verdict.YES, detail, facts=sources)
    return _result(req, Verdict.UNKNOWN, "Вы руководили командой? Укажите свою роль и периоды без двойного счёта.")


def check_qualification(req: VacancyRequirement, facts: list[EvidenceFact], slot: ResumeSlot,
                        profile: CandidateProfile) -> CriterionEvaluation | None:
    if req.qualification == "degree":
        return _degree(req, facts)
    if req.qualification == "leadership":
        return _leadership(req, facts, slot, profile)
    if req.min_years is not None:
        return evaluate_tenure(req, profile)
    return None
