"""Поиск упоминаний навыков с учётом отрицаний и похожих символов."""

from __future__ import annotations

import re
from datetime import datetime
from functools import lru_cache

from hh_agent.domain.models import Vacancy

# 1:1 гомоглифы (длина сохраняется -> индексы совпадений остаются валидными для исходной строки).
_LOOKALIKES = str.maketrans(
    {
        "А": "A", "а": "a",
        "В": "B",
        "С": "C", "с": "c",
        "Е": "E", "е": "e",
        "Н": "H",
        "К": "K", "к": "k",
        "М": "M",
        "О": "O", "о": "o",
        "Р": "P", "р": "p",
        "Т": "T",
        "Х": "X", "х": "x",
        "У": "y",
    }
)

_RU_VERBS = (
    r"работал\w*|работаю|знаю|знаком\w*|использовал\w*|использую|используем|владею|"
    r"пробовал\w*|умею|применял\w*|изучал\w*|сталкивал\w*|писал\w*|требу\w*|нуж\w*|имею\s+опыта"
)
_NEG_TRIGGER_RE = re.compile(
    r"(?<![\w-])(?:"
    rf"не\s+(?:{_RU_VERBS})|нет\s+(?:опыта|навыков|знаний)|отсутству\w*\s+опыт\w*"
    r"|переписыва\w*\s+(?:с|на)|отказыва\w*\s+от|уходим\s+с"
    r"|хочу\s+(?:изучить|освоить|попробовать)|планирую(?:\s+(?:изучить|освоить))?"
    r"|no\s+(?:experience|knowledge|exposure)|not\s+(?:familiar|experienced|required|using)|never\s+(?:used|worked|tried)"
    r")(?![\w-])",
    re.IGNORECASE,
)
_NEG_ADJACENT_RE = re.compile(r"(?<![\w-])(?:без|without)\s+$", re.IGNORECASE)
_CLAUSE_END_RE = re.compile(
    r"[.;:!?,()\[\]\n•|]|(?<!\w)(?:но|а|однако|зато|but|however)(?!\w)",
    re.IGNORECASE,
)
_WORD_RE = re.compile(r"\w+")
_NEG_WINDOW_WORDS = 3

_SENIORITY_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("principal", re.compile(r"\b(?:principal|staff|distinguished|architect|архитектор|head\s+of|cto)\b", re.IGNORECASE)),
    ("lead", re.compile(r"\b(?:lead|teamlead|team\s+lead|тимлид|техлид|руководитель\s+группы)\b", re.IGNORECASE)),
    ("senior", re.compile(r"\b(?:senior|сеньор|синьор|ведущий\s+разработчик|старший)\b", re.IGNORECASE)),
    ("middle", re.compile(r"\b(?:middle|мидл)\b", re.IGNORECASE)),
    ("junior", re.compile(r"\b(?:junior|джун|джуниор|младший)\b", re.IGNORECASE)),
    ("intern", re.compile(r"\b(?:intern|стажёр|стажер|интерн)\b", re.IGNORECASE)),
)

_GHOST_JOB_MARKERS: tuple[str, ...] = (
    "кадровый резерв",
    "в базу резюме",
    "набор в пул",
    "резерв кандидатов",
    "потенциальные проекты",
)


def fold_lookalikes(text: str) -> str:
    return text.translate(_LOOKALIKES)


def is_negated(text: str, start: int) -> bool:
    """NegEx: отрицание в пределах 3 слов в той же клаузе или 'без/without' прямо перед токеном."""
    left = text[max(0, start - 120) : start]
    ends = list(_CLAUSE_END_RE.finditer(left))
    if ends:
        left = left[ends[-1].end() :]
    if _NEG_ADJACENT_RE.search(left):
        return True
    return any(len(_WORD_RE.findall(left[m.end() :])) <= _NEG_WINDOW_WORDS for m in _NEG_TRIGGER_RE.finditer(left))


@lru_cache(maxsize=64)
def _patterns(
    terms: frozenset[str], synonyms: tuple[tuple[str, str], ...],
) -> tuple[tuple[str, re.Pattern[str], bool], ...]:
    """Кэшируем только словарь. Тексты кандидатов и вакансий в ключ не входят."""
    names = {term: term for term in terms}
    names.update((alias, term) for alias, term in synonyms if term in terms)
    return tuple(
        (term, re.compile(
            rf"(?<![A-Za-zА-Яа-яёЁ0-9+#/]){re.escape(alias)}(?![A-Za-zА-Яа-яёЁ0-9+#/])",
            re.IGNORECASE,
        ), alias.isascii())
        for alias, term in sorted(names.items(), key=lambda kv: -len(kv[0]))
    )


def extract_positive_tech_terms(
    text: str,
    known_terms: frozenset[str],
    synonym_map: dict[str, str],
) -> set[str]:
    """Извлекает только не-отрицаемые тех-термины (с 1:1 folding омоглифов для ASCII-терминов)."""
    folded = fold_lookalikes(text)
    found: set[str] = set()

    for canonical, pat, allow_fold in _patterns(known_terms, tuple(synonym_map.items())):
        if canonical in found:
            continue
        for haystack in (text, folded) if allow_fold and folded != text else (text,):
            for match in pat.finditer(haystack):
                if not is_negated(text, match.start()):
                    found.add(canonical)
                    break
            if canonical in found:
                break
    return found


def quote_names_criterion(
    required_skills: tuple[str, ...],
    quote: str,
    known_terms: frozenset[str],
    synonym_map: dict[str, str],
    max_quote_chars: int = 280,
) -> bool:
    """OWASP LLM01/LLM05: цитата не длиннее max_quote_chars и детерминированно содержит нужный навык."""
    if not quote or len(quote) > max_quote_chars:
        return False
    tech_required = {s.lower() for s in required_skills} & known_terms
    if not tech_required:
        return True
    present = extract_positive_tech_terms(quote, frozenset(tech_required), synonym_map)
    return bool(tech_required & present)


def detect_seniority(title: str, description: str = "") -> str | None:
    _ = description
    for level, rx in _SENIORITY_PATTERNS:
        if rx.search(title):
            return level
    return None


def seniority_mismatch_penalty(vac_level: str | None, candidate_years: float) -> float:
    if vac_level == "principal" and candidate_years < 7.0:
        return 0.22
    if vac_level == "lead" and candidate_years < 5.0:
        return 0.14
    if vac_level == "senior" and candidate_years < 3.0:
        return 0.14
    if vac_level == "intern" and candidate_years >= 3.0:
        return 0.18
    if vac_level == "junior" and candidate_years >= 4.0:
        return 0.12
    return 0.0


def detect_ghost_job_signals(
    vacancy: Vacancy,
    now: datetime,
    max_age_days: int = 30,
) -> list[str]:
    signals: list[str] = []
    age_days = max(0.0, (now - vacancy.published_at).total_seconds() / 86400.0)
    if age_days > max_age_days:
        signals.append(f"AGE_GT_{max_age_days}D ({age_days:.0f}d)")
    lower = f"{vacancy.title} {vacancy.description}".lower()
    for marker in _GHOST_JOB_MARKERS:
        if marker in lower:
            signals.append(f"MARKER:{marker}")
    return signals
