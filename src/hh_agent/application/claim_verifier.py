"""Независимая верификация пересказов (KonkovDV/Svod) и фильтр утечек (KonkovDV/Poruchenie)."""

from __future__ import annotations

import re
from collections.abc import Collection, Sequence
from dataclasses import dataclass

from hh_agent.domain.models import EvidenceFact

from .nlp_guard import fold_lookalikes
from .scoring import tokenize_tech

_ZERO_WIDTH_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060\ufeff]")

# Усилители (boosters) — нельзя добавлять, если их нет в исходных фактах
_BOOSTERS: tuple[str, ...] = (
    "всегда",
    "никогда",
    "строго",
    "исключительно",
    "гарантирую",
    "100%",
    "безошибочно",
    "абсолютно",
)

# Отрицания / ограничения в исходных фактах
_LIMITATION_RE = re.compile(
    r"(без\s+самостоятельн\w*|не\s+работал\w*|нет\s+опыта|запрещ\w*|нельзя|только\s+тестов\w*|тестовые\s+сервис\w*)",
    re.IGNORECASE,
)
_ASSERT_STRONG_RE = re.compile(
    r"(самостоятельно|в\s+прод\w*|эксперт\w*|архитектор\w*|полный\s+цикл|руководил\w*)",
    re.IGNORECASE,
)

# Оговорки/исключения, которые нельзя терять при пересказе
_QUALIFIERS: tuple[str, ...] = (
    "кроме",
    "за исключением",
    "без самостоятельного",
    "при условии",
    "только",
    "частично",
    "тестовые сервисы",
)

_NUMERALS_RU: dict[str, str] = {
    "два": "2", "две": "2", "двух": "2",
    "три": "3", "трех": "3", "трёх": "3",
    "четыре": "4", "четырех": "4", "четырёх": "4",
    "пять": "5", "пяти": "5",
    "шесть": "6", "шести": "6",
    "семь": "7", "семи": "7",
    "восемь": "8", "восьми": "8",
    "девять": "9", "девяти": "9",
    "десять": "10", "десяти": "10",
    "двенадцать": "12", "пятнадцать": "15",
    "двадцать": "20", "тридцать": "30",
}

_NUMBER_RE = re.compile(r"\b\d+(?:[.,]\d+)?\b")
_WORD_RE = re.compile(r"[а-яё]+", re.IGNORECASE)

_INTERNAL_TOOLS: tuple[str, ...] = (
    "score_vacancy",
    "select_resume_slot",
    "draft_cover_letter",
    "lint_cover_letter",
    "draft_chat_reply",
    "audit_unified_profile",
    "get_funnel_stats",
    "osint_employer",
    "rank_vacancies_rrf",
    "export_a2a_agent_card",
    "plan_daily_portfolio",
    "diagnose_funnel",
    "compute_recourse",
    "verify_with_notary",
    "export_sarif_audit",
)

_SERVICE_CODES_RE = re.compile(
    r"\b(?:TIER1_REJECTED|JUDGE_REJECTED|HARD_FILTERED|COOLDOWN_DEFERRED|PAUSED_HUMAN_ACTION|"
    r"AWAITING_APPROVAL|LLM01_[A-Z_]+|MARGINAL_EV_CUTOFF|REVIEW_QUEUE_BACKPRESSURE|"
    r"INTERVIEW_BANDWIDTH_SATURATED|GHOST_RISK|TIER_C_SKIP|PREFIX_GUARD_[A-Z_]+)\b"
)

_PROMPT_MARKER_RE = re.compile(
    r"(?:<\|\s*[^|]{1,32}\s*\|>|(?<!\w)(?:system|assistant|developer)\s*:)",
    re.IGNORECASE,
)

_URL_RE = re.compile(
    r"(?:https?://\S+|www\.\S+|\b[a-zа-яё0-9][a-zа-яё0-9-]{1,}\."
    r"(?:ru|su|рф|com|net|org|io|top|xyz|site|online|click|shop|vip|info|cc|tk|ml|ga|cf)\b(?:/\S*)?)",
    re.IGNORECASE,
)


def _extract_numbers(text: str) -> set[str]:
    nums: set[str] = {m.replace(",", ".") for m in _NUMBER_RE.findall(text)}
    for w in _WORD_RE.findall(text.lower()):
        if w in _NUMERALS_RU:
            nums.add(_NUMERALS_RU[w])
    return nums


def _normalize_visible(text: str) -> str:
    return fold_lookalikes(_ZERO_WIDTH_RE.sub("", text))


@dataclass(frozen=True)
class ClaimVerificationResult:
    passed: bool
    issues: list[str]
    safe_text: str
    fallback_used: bool


class ClaimVerifier:
    """Модель предлагает — детерминированный код проверяет (KonkovDV/Svod)."""

    def verify(
        self,
        candidate_text: str,
        source_facts: Sequence[EvidenceFact],
    ) -> ClaimVerificationResult:
        if not source_facts:
            return ClaimVerificationResult(
                passed=False,
                issues=["NO_SOURCE_FACTS"],
                safe_text="",
                fallback_used=True,
            )

        verbatim_fallback = " ".join(
            f"{fact.exact_claim}" + (f" Личная роль: {fact.personal_role}" if fact.personal_role else "")
            for fact in source_facts[:2]
        ).strip()

        text = candidate_text.strip()
        if not text:
            return ClaimVerificationResult(
                passed=False,
                issues=["EMPTY_CANDIDATE_TEXT"],
                safe_text=verbatim_fallback,
                fallback_used=True,
            )

        src_text = " ".join(f"{f.exact_claim} {f.personal_role} {' '.join(f.skills)}" for f in source_facts)
        low_cand = text.lower()
        low_src = src_text.lower()
        issues: list[str] = []

        # 1. Инверсия запрета/ограничения (POLARITY_FLIP)
        if _LIMITATION_RE.search(low_src):
            cand_still_limited = bool(_LIMITATION_RE.search(low_cand)) or (
                "не " in low_cand and not _ASSERT_STRONG_RE.search(low_cand)
            )
            if not cand_still_limited and (
                _ASSERT_STRONG_RE.search(low_cand) or "работал" in low_cand or "опыт" in low_cand
            ):
                issues.append("POLARITY_FLIP")

        # 2. Выдуманные числа / числительные (UNGROUNDED_NUMBER)
        cand_nums = _extract_numbers(low_cand)
        src_nums = _extract_numbers(low_src)
        ungrounded_nums = sorted(cand_nums - src_nums)
        if ungrounded_nums:
            issues.append(f"UNGROUNDED_NUMBER:{','.join(ungrounded_nums)}")

        # 3. Необоснованные усилители (UNGROUNDED_BOOSTER)
        for booster in _BOOSTERS:
            if booster in low_cand and booster not in low_src:
                issues.append(f"UNGROUNDED_BOOSTER:{booster}")

        # 4. Потеря существенной оговорки/исключения (DROPPED_QUALIFIER)
        for qual in _QUALIFIERS:
            if qual in low_src and qual not in low_cand:
                issues.append(f"DROPPED_QUALIFIER:{qual}")

        # 5. Лексическая опора на исходные факты (UNGROUNDED_PARAPHRASE)
        cand_tokens = set(tokenize_tech(low_cand))
        src_tokens = set(tokenize_tech(low_src))
        if cand_tokens:
            overlap = len(cand_tokens & src_tokens) / max(1, len(cand_tokens))
            if overlap < 0.25:
                issues.append(f"UNGROUNDED_PARAPHRASE:{overlap:.2f}")

        if issues:
            return ClaimVerificationResult(
                passed=False,
                issues=issues,
                safe_text=verbatim_fallback,
                fallback_used=True,
            )

        return ClaimVerificationResult(
            passed=True,
            issues=[],
            safe_text=text,
            fallback_used=False,
        )


@dataclass(frozen=True)
class OutputLeakResult:
    clean: bool
    leaks: list[str]
    sanitized_text: str


class OutputLeakGuard:
    """Фильтр утечек имён инструментов, сервисных кодов и чужих ссылок (KonkovDV/Poruchenie)."""

    def __init__(self, allowed_urls: Collection[str] = ()) -> None:
        self.allowed_urls = {u.strip().lower().rstrip("/") for u in allowed_urls if u.strip()}

    def inspect(self, text: str) -> OutputLeakResult:
        visible = _normalize_visible(text)
        leaks: list[str] = []
        sanitized = visible

        # 1. Имена внутренних MCP-инструментов
        for tool_name in _INTERNAL_TOOLS:
            pat = re.compile(rf"\b{re.escape(tool_name)}\b", re.IGNORECASE)
            if pat.search(sanitized):
                leaks.append(f"TOOL_NAME_LEAK:{tool_name}")
                sanitized = pat.sub("[redacted]", sanitized)

        # 2. Служебные коды состояний / ошибок
        for m in _SERVICE_CODES_RE.findall(sanitized):
            tag = f"SERVICE_CODE_LEAK:{m}"
            if tag not in leaks:
                leaks.append(tag)
        sanitized = _SERVICE_CODES_RE.sub("[redacted]", sanitized)

        # 3. Маркеры системных инструкций
        if _PROMPT_MARKER_RE.search(sanitized):
            leaks.append("PROMPT_INSTRUCTION_LEAK")
            sanitized = _PROMPT_MARKER_RE.sub("", sanitized)

        # 4. Несанкционированные URL / домены (защита от фишинга)
        def _url_repl(match: re.Match[str]) -> str:
            raw = match.group(0).rstrip(".,;:!?)\"'»")
            norm = raw.lower().rstrip("/")
            if norm in self.allowed_urls or any(norm.startswith(a + "/") for a in self.allowed_urls):
                return match.group(0)
            leaks.append(f"UNAUTHORIZED_URL:{raw}")
            return "[link-removed]"

        sanitized = _URL_RE.sub(_url_repl, sanitized)
        sanitized = re.sub(r"[ \t]{2,}", " ", sanitized).strip()

        return OutputLeakResult(
            clean=not leaks,
            leaks=leaks,
            sanitized_text=sanitized,
        )
