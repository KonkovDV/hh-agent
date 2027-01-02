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
_GAP_WORD = (
    r"(?!(?:и|или|а|но|однако|зато|не|без|нуж(?:ен|н[аоы])|требу\w*|обязател\w*|желател\w*|"
    r"is|are|isn['’]t|aren['’]t|and|or|nor|but|however|not|no|without|need|required)\b)[A-Za-zА-Яа-яёЁ]{1,20}"
)
_SUFFIX = re.compile(rf"^[ \t—–-]*(?:{_GAP_WORD}[ \t—–-]+){{0,2}}?(" + _PREDICATE + r")\b", re.I)
_PLURAL = re.compile(r"(?:ются|нужны|актуальны|используем|применяем|имеют\s+значения)$|^(?:are|not|no longer)", re.I)
_PREFIX = re.compile(
    r"\b(?:" + _PREDICATE +
    r"|нет\s+(?:опыта|навыков|знани[йя])"
    r"|без\s+(?:(?:коммерческ\w*|глубок\w*|предварительн\w*|промышленн\w*|практическ\w*|прям\w*|обязательн\w*)\s+)?(?:опыта|знани[йя]|навыков|использован\w*|применен\w*)"
    r"|без(?=\s+$)|отсутству\w*\s+опыт\w*|переписыва\w*\s+с|отказыва\w*\s+от|уходим\s+с"
    r"|хочу\s+(?:изучить|освоить|попробовать)|планирую"
    r"|without\s+(?:(?:prior|deep|commercial|hands-on|direct|previous)\s+)?(?:experience|knowledge|exposure|using|use)"
    r"|without(?=\s+$)|no\s+(?:experience|knowledge|exposure)"
    r"|not\s+(?:familiar|experienced|using)|never\s+(?:used|worked|tried)|(?:do\s+not|don['’]t)\s+use|neither"
    r")\b[ \t:—–-]+(?:(?:\w+)[ \t:—–-]+){0,3}$", re.I,
)
_INLINE_SINGULAR = re.compile(
    r"\b(?:и|and)\s+(?:не\s+(?:требуется|потребуется|нуж(?:ен|на|но)|используется|применяется)|"
    r"(?:is\s+not|isn['’]t)\s+(?:required|needed|used|necessary))\s+$",
    re.I,
)
_TOKEN = re.compile(r"[\w+#./-]+")
_LIST_STOP_TOKENS = frozenset({
    "не", "без", "нет", "нужен", "нужна", "нужно", "нужны", "требуется", "требуются",
    "знаю", "not", "no", "without", "never", "need", "required",
})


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
) -> tuple[dict[str, str], re.Pattern[str] | None, re.Pattern[str] | None]:
    names = {term: term for term in terms}
    names.update((alias, term) for alias, term in synonyms if term in terms and alias)
    ascii_keys = sorted((k for k in names if k.isascii()), key=len, reverse=True)
    non_ascii_keys = sorted((k for k in names if not k.isascii()), key=len, reverse=True)
    pat_ascii = (
        re.compile(r"(?<![\w+#])(?:" + "|".join(re.escape(x) for x in ascii_keys) + r")(?![\w+#])", re.I)
        if ascii_keys else None
    )
    pat_non_ascii = (
        re.compile(r"(?<![\w+#])(?:" + "|".join(re.escape(x) for x in non_ascii_keys) + r")(?![\w+#])", re.I)
        if non_ascii_keys else None
    )
    return names, pat_ascii, pat_non_ascii


def _mentions(text: str, terms: frozenset[str], synonyms: dict[str, str]) -> list[tuple[int, int, str]]:
    if not terms or not text:
        return []
    names, pat_ascii, pat_non_ascii = _vocabulary(terms, tuple(synonyms.items()))
    starts: dict[int, tuple[int, int, str]] = {}
    is_ascii = text.isascii()
    if pat_ascii is not None:
        folded = text if is_ascii else fold_lookalikes(text)
        for match in pat_ascii.finditer(folded):
            token = match[0].lower()
            if token not in names:
                continue
            i, j = match.span()
            if i not in starts or j > starts[i][1]:
                starts[i] = i, j, names[token]
    if pat_non_ascii is not None and not is_ascii:
        for match in pat_non_ascii.finditer(text):
            token = match[0].lower()
            if token not in names:
                continue
            i, j = match.span()
            if i not in starts or j > starts[i][1]:
                starts[i] = i, j, names[token]
    ordered: list[tuple[int, int, str]] = []
    stop = 0
    for i in sorted(starts):
        if i >= stop:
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
        inline = bool(_INLINE_SINGULAR.search(lead))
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
            pred = suffix.group(1)
            plural = _PLURAL.search(pred)
            # Some listings use singular English agreement for a bare pair.
            bare_pair = not lead.strip() and completed and pred.lower().startswith("is")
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


def _local_list_spans(text: str, start: int, end: int) -> list[tuple[int, int, str]]:
    """Собирает соседние элементы сочинительного списка вокруг (start, end) в пределах клаузы."""
    spans: list[tuple[int, int, str]] = [(start, end, "")]
    cur_end = end
    for _ in range(6):
        tail = text[cur_end:]
        m_next = _TOKEN.search(tail)
        if m_next is None:
            break
        gap_raw = tail[: m_next.start()]
        if _BOUNDARY.search(gap_raw):
            break
        tok = m_next.group(0)
        tok_low = tok.lower()
        if _is_join(gap_raw.strip()):
            if tok_low in _LIST_STOP_TOKENS:
                break
            nxt_start = cur_end + m_next.start()
            nxt_end = cur_end + m_next.end()
            spans.append((nxt_start, nxt_end, ""))
            cur_end = nxt_end
            continue
        if _is_join(f"{gap_raw.strip()} {tok_low}".strip()):
            after = tail[m_next.end() :]
            m_after = _TOKEN.search(after)
            if m_after is None or _BOUNDARY.search(after[: m_after.start()]):
                break
            if m_after.group(0).lower() in _LIST_STOP_TOKENS:
                break
            nxt_start = cur_end + m_next.end() + m_after.start()
            nxt_end = cur_end + m_next.end() + m_after.end()
            spans.append((nxt_start, nxt_end, ""))
            cur_end = nxt_end
            continue
        break
    return spans


def is_negated(text: str, start: int, end: int | None = None) -> bool:
    match = _TOKEN.match(text, start)
    end = end if end is not None else match.end() if match else start
    return start in _scope(text, _local_list_spans(text, start, end))[0]


def negated_lists(text: str, known_terms: frozenset[str], synonym_map: dict[str, str]) -> tuple[set[int], set[int]]:
    return _scope(text, _mentions(text, known_terms, synonym_map))


def _classify(text: str, terms: frozenset[str], synonyms: dict[str, str]) -> tuple[set[str], set[str]]:
    spans = _mentions(text, terms, synonyms)
    negative, _ = _scope(text, spans)
    kept = {term for i, _, term in spans if i not in negative}
    return kept, {term for i, _, term in spans if i in negative} - kept


classify_tech_terms = _classify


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
