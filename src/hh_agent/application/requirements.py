"""Разбор опубликованных требований. Отрицание и пожелание ограничены своей фразой."""

from __future__ import annotations

import re
from collections.abc import Iterator

from hh_agent.domain.models import Vacancy, VacancyRequirement

from .nlp_guard import classify_tech_terms, extract_positive_tech_terms, negated_lists
from .skill_graph import PARSER_SYNONYM_MAP, PARSER_TECH_TERMS, skill_tokens

_BOUNDARY = re.compile(r"(?:[.!?;](?=\s|$)|[\n•()]|(?<!\w)(?:но|однако|зато|а также|а|but|however)(?!\w))", re.I)
_OPTION = re.compile(
    r"\b(?:желател(?:ен|ьн\w*)|приветству\w*|плюсом|преимуществом|не\s*обязател(?:ен|ьн\w*)"
    r"|не\s+(?:критич\w*|помешает|будет\s+лишн\w*)|optional|nice\s+to\s+have|preferred)\b", re.I,
)
_REQUIRED = re.compile(r"\b(?:обязател(?:ен|ьн\w*)|требуется|требуются|нужен|нужна|нужно|нужны|must\s+have|required)\b", re.I)
_NOT_NEEDED = re.compile(
    r"\b(?:не\s+(?:требу\w*|потребуется|потребуются|нуж\w*|используется|используются|применяется|применяются|"
    r"актуален|актуальна|актуально|актуальны)"
    r"|не\s+(?:имеет|имеют)\s+значения"
    r"|(?:(?:is|are)\s+)?not\s+(?:required|needed|used|necessary)"
    r"|(?:isn't|aren't)\s+(?:required|needed|used|necessary)"
    r"|no\s+longer\s+used)\b",
    re.I,
)
_DEGREE = re.compile(r"\bвысш(?:ее|его|им|ем)\s+(?:(\w+)\s+)?образовани\w*\b", re.I)
_LEAD = re.compile(
    r"\b(?:(?:руководств\w*|управлени\w*)\s+(?:\w+\s+){0,2}(?:команд\w*|людьми|разработчиками|отдел\w*)"
    r"|тимлид\w*|team\s*lead|руководител\w*\s+(?:команд\w*|групп\w*|отдел\w*))\b", re.I,
)
_THRESHOLD = re.compile(r"\b(?:от|не\s+менее|минимум)\s*(\d{1,2}(?:[.,]\d{1,2})?)\s*(лет|года?|месяц\w*)\b", re.I)
_EXPERIENCE = re.compile(r"\b(?:опыт\w*|стаж\w*|работ\w*|разработк\w*)\b", re.I)


def _split_colon_negation(chunk: str) -> Iterator[str]:
    if ":" in chunk:
        head, tail = chunk.rsplit(":", 1)
        if not _NOT_NEEDED.search(head) and _NOT_NEEDED.search(tail):
            yield head
            yield tail
            return
    yield chunk


def _split_items(sentence: str) -> Iterator[str]:
    _, joined = negated_lists(sentence, PARSER_TECH_TERMS, PARSER_SYNONYM_MAP)
    start = 0
    for match in re.finditer(r",(?!\d)", sentence):
        if match.start() not in joined:
            yield from _split_colon_negation(sentence[start : match.start()])
            start = match.end()
    yield from _split_colon_negation(sentence[start:])


def _clauses(text: str) -> Iterator[tuple[str, bool]]:
    optional_section = False
    for sentence in _BOUNDARY.split(text):
        sentence = sentence.strip(" \t\r,–—-")
        if not sentence:
            continue
        if sentence.endswith(":"):
            optional_section = bool(_OPTION.search(sentence))
            continue
        optional = optional_section
        for part in _split_items(sentence):
            clause = part.strip()
            if not clause:
                continue
            # Префикс списка действует до конца предложения. Суффикс относится к своему пункту.
            marker = _OPTION.search(clause)
            if _NOT_NEEDED.search(clause):
                if marker and marker.start() == 0:
                    optional = True
                elif not marker and _REQUIRED.search(_NOT_NEEDED.sub(" ", clause)):
                    optional = False
                    optional_section = False
                yield clause, optional or bool(marker)
                continue
            if marker and marker.start() == 0:
                optional = True
            elif not marker and _REQUIRED.search(clause):
                optional = False
                optional_section = False
            yield clause, optional or bool(marker)


def _active_clauses_with_terms(text: str, excluded: set[str]) -> Iterator[tuple[str, bool, set[str]]]:
    for clause, optional in _clauses(text):
        surviving, negated_only = classify_tech_terms(clause, PARSER_TECH_TERMS, PARSER_SYNONYM_MAP)
        excluded.update(negated_only)
        if _NOT_NEEDED.search(clause):
            positive = _NOT_NEEDED.sub(" ", clause)
            all_terms = extract_positive_tech_terms(positive, PARSER_TECH_TERMS, PARSER_SYNONYM_MAP)
            excluded.update(all_terms - surviving)
            if surviving:
                yield clause, optional, surviving
        else:
            yield clause, optional, surviving


def _active_clauses(text: str, excluded: set[str]) -> Iterator[tuple[str, bool]]:
    for clause, optional, _ in _active_clauses_with_terms(text, excluded):
        yield clause, optional


def searchable_terms(vacancy: Vacancy) -> tuple[set[str], set[str]]:
    """Поля индекса следуют тем же отрицаниям, что и оценка требований."""
    excluded: set[str] = set()
    body = {
        term for _, _, clause_terms in _active_clauses_with_terms(vacancy.description, excluded)
        for term in clause_terms
    }
    labels = (vacancy.reviewed_requirement,) if vacancy.reviewed_requirement else vacancy.key_skills
    header = {
        term for field in (vacancy.title, *labels)
        for term in extract_positive_tech_terms(field, PARSER_TECH_TERMS, PARSER_SYNONYM_MAP)
    }
    return header - (excluded - body), body


def extract_requirements(vacancy: Vacancy) -> list[VacancyRequirement]:
    rules: dict[str, VacancyRequirement] = {}
    terms: dict[str, tuple[bool, str]] = {}
    excluded: set[str] = set()
    for clause, optional, clause_terms in _active_clauses_with_terms(vacancy.description, excluded):
        required = not optional
        has_not_needed = bool(_NOT_NEEDED.search(clause))
        degree = None if has_not_needed else _DEGREE.search(clause)
        if degree and ("req_edu" not in rules or required):
            rules["req_edu"] = VacancyRequirement(
                "req_edu", degree[0], required, required, qualification="degree", vacancy_quote=clause,
            )
        leadership = False if has_not_needed else bool(_LEAD.search(clause))
        limit = None if has_not_needed else _THRESHOLD.search(clause)
        if leadership or (limit and _EXPERIENCE.search(clause)):
            years = 0.0
            if limit:
                years = float(limit[1].replace(",", "."))
                if limit[2].lower().startswith("месяц"):
                    years /= 12
            key = "req_leadership" if leadership else "req_years"
            previous = rules.get(key)
            if not previous or (required, years) > (previous.is_mandatory, previous.min_years or 0):
                rules[key] = VacancyRequirement(
                    key, clause, required, required, min_years=years,
                    qualification="leadership" if leadership else "tenure", vacancy_quote=clause,
                )
        for term in clause_terms:
            if required or term not in terms:
                terms[term] = (required, clause)

    if vacancy.work_format.lower() == "office" and vacancy.area:
        rules["req_office_city"] = VacancyRequirement(
            "req_office_city", f"Очный формат работы в городе {vacancy.area}", True, True,
        )

    skills: dict[tuple[str, ...], str] = {}
    labels = (vacancy.reviewed_requirement,) if vacancy.reviewed_requirement else vacancy.key_skills
    for label in labels:
        tokens = skill_tokens(label)
        target = (tokens & PARSER_TECH_TERMS or tokens) - (excluded - terms.keys())
        if target:
            skills.setdefault(tuple(sorted(target)), label)
    covered = {token for group in skills for token in group}
    for term in sorted(terms.keys() - covered):
        skills[(term,)] = term
    for i, (group, label) in enumerate(skills.items(), 1):
        required = any(terms.get(term, (True, ""))[0] for term in group)
        quotes = dict.fromkeys(terms[term][1] for term in group if term in terms)
        key = f"req_skill_{i}"
        rules[key] = VacancyRequirement(
            key, label, required, required_skills=group, vacancy_quote=" / ".join(quotes) or label,
        )
    return list(rules.values())
