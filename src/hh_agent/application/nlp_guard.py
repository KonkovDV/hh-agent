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

# Scope rules operate on gaps between non-overlapping mentions, never on a truncated line.
_BOUNDARY = re.compile(r"[!?;()\n•]|\.(?=\s|$)|\b(?:но|однако|зато|а также|а|but|however)\b", re.I)
_JOIN_WORDS = frozenset({"и", "или", "and", "or", "nor", "&", "+", "/"})


def _is_join(gap: str) -> bool:
    if gap == ",":
        return True
    rest = gap[1:].lstrip() if gap.startswith(",") else gap
    return rest.lower() in _JOIN_WORDS
_HEAD = re.compile(r"\b(?:опыт(?:\s+работы)?(?:\s+с)?|знани[ея]|владени[ея]|experience(?:\s+(?:with|in))?|knowledge(?:\s+of)?)\s*:?$", re.I)
_POSITIVE = re.compile(r"\b(?:нуж(?:ен|н[аоы])|требу\w*|обязател\w*|желател\w*|стек|знаю|stack|need|must have|required|preferred)\s*:?$", re.I)
_PREDICATE = (
    r"не\s+(?:требу\w*|потребу\w*|нуж(?:ен|н[аоы])|использ\w*|примен\w*|актуал\w*|име(?:ет|ют)\s+значения"
    r"|работа\w*|знаю|знаком\w*|владею|пробовал\w*|умею|изучал\w*|сталкивал\w*|писал\w*|имею\s+опыта)"
    r"|(?:(?:is|are)\s+not|isn['’]t|aren['’]t|not)\s+(?:required|needed|used|necessary)|no\s+longer\s+used"
)
_SUFFIX = re.compile(r"^[ \t—–-]*(?:" + _PREDICATE + r")\b", re.I)
_PLURAL = re.compile(r"(?:ются|нужны|актуальны|используем|применяем|имеют\s+значения)$|^(?:are|not|no longer)", re.I)
_PREFIX = re.compile(
    r"\b(?:" + _PREDICATE +
    r"|нет\s+(?:опыта|навыков|знани[йя])|без(?=\s+(?:опыта|знани[йя]|навыков)\b|\s+$)|отсутству\w*\s+опыт\w*|переписыва\w*\s+с|отказыва\w*\s+от|уходим\s+с"
    r"|хочу\s+(?:изучить|освоить|попробовать)|планирую|without(?=\s+(?:experience|knowledge|exposure)\b|\s+$)|no\s+(?:experience|knowledge|exposure)"
    r"|not\s+(?:familiar|experienced|using)|never\s+(?:used|worked|tried)|(?:do\s+not|don['’]t)\s+use|neither"
    r")\b[ \t:—–-]+(?:(?:\w+)[ \t:—–-]+){0,3}$", re.I,
)
_TOKEN = re.compile(r"[\w+#./-]+")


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


@lru_cache(maxsize=64)
def _vocabulary(
    terms: frozenset[str], synonyms: tuple[tuple[str, str], ...],
) -> tuple[dict[str, str], re.Pattern[str]]:
    names = {term: term for term in terms}
    names.update((alias, term) for alias, term in synonyms if term in terms and alias)
    choices = "|".join(re.escape(x) for x in sorted(names, key=len, reverse=True))
    return names, re.compile(r"(?<![\w+#])(?:" + choices + r")(?![\w+#])", re.I)


def _mentions(text: str, terms: frozenset[str], synonyms: dict[str, str]) -> list[tuple[int, int, str]]:
    if not terms:
        return []
    names, pattern = _vocabulary(terms, tuple(synonyms.items()))
    starts: dict[int, tuple[int, int, str]] = {}
    folded = fold_lookalikes(text)
    for source in (text, folded) if folded != text else (text,):
        for match in pattern.finditer(source):
            token = match[0].lower()
            if token not in names or (source is not text and not token.isascii()):
                continue
            i, j = match.span()
            if i not in starts or j > starts[i][1]:
                starts[i] = i, j, names[token]
    ordered = []
    stop = 0
    for i in range(len(text)):
        if i >= stop and i in starts:
            ordered.append(starts[i])
            stop = starts[i][1]
    return ordered


def _scope(text: str, spans: list[tuple[int, int, str]]) -> tuple[set[int], set[int]]:
    """Mark prefix/suffix lists and their internal commas in two disjoint passes."""
    negative: set[int] = set()
    joined: set[int] = set()
    i = 0
    while i < len(spans):
        first = i
        left = text[spans[i-1][1] if i else 0:spans[i][0]]
        lead = _BOUNDARY.split(left)[-1]
        head, positive = _HEAD.search(lead.rstrip()), _POSITIVE.search(lead.rstrip())
        prefix = _PREFIX.search(lead)
        inline = bool(re.search(r"\b(?:и|and)\s+не\s+требуется\s+$", lead, re.I))
        completed = False
        suffix_start = first
        while i+1 < len(spans):
            gap = text[spans[i][1]:spans[i+1][0]].strip().lower()
            # An inline singular predicate followed by one extra comma item
            # resumes the preceding section. A coordinated list stays together.
            more = i+2 < len(spans) and _is_join(text[spans[i+1][1]:spans[i+2][0]].strip())
            if not _is_join(gap) or (inline and i == first and gap == "," and not more):
                break
            if gap == ",":
                # A comma following a completed pair begins another list.
                if completed or (positive and i == first):
                    suffix_start = i+1
                completed = False
            else:
                completed = True
            i += 1

        tail = text[spans[i][1]:spans[i+1][0] if i+1 < len(spans) else len(text)]
        suffix = _SUFFIX.match(tail)
        if prefix:
            start = first
        elif suffix:
            plural = _PLURAL.search(suffix[0].strip(" \t—–-"))
            # Some listings use singular English agreement for a bare pair.
            bare_pair = not lead.strip() and completed and suffix[0].lstrip().lower().startswith("is")
            start = suffix_start if plural or head or bare_pair else i
        else:
            i += 1
            continue
        for j in range(start, i+1):
            negative.add(spans[j][0])
            if j > start:
                comma = text.find(",", spans[j-1][1], spans[j][0])
                if comma >= 0:
                    joined.add(comma)
        i += 1
    return negative, joined


def is_negated(text: str, start: int, end: int | None = None) -> bool:
    match = _TOKEN.match(text, start)
    end = end if end is not None else match.end() if match else start
    return start in _scope(text, [(start, end, "")])[0]


def negated_lists(text: str, known_terms: frozenset[str], synonym_map: dict[str, str]) -> tuple[set[int], set[int]]:
    return _scope(text, _mentions(text, known_terms, synonym_map))


def _classify(text: str, terms: frozenset[str], synonyms: dict[str, str]) -> tuple[set[str], set[str]]:
    spans = _mentions(text, terms, synonyms)
    negative, _ = _scope(text, spans)
    kept = {term for i, _, term in spans if i not in negative}
    return kept, {term for i, _, term in spans if i in negative} - kept


def extract_negated_tech_terms(text: str, known_terms: frozenset[str], synonym_map: dict[str, str]) -> set[str]:
    return _classify(text, known_terms, synonym_map)[1]


def extract_positive_tech_terms(text: str, known_terms: frozenset[str], synonym_map: dict[str, str]) -> set[str]:
    return _classify(text, known_terms, synonym_map)[0]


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
    present = extract_positive_tech_terms(quote, known_terms, synonym_map)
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
