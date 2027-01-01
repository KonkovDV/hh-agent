"""Цифровой двойник всех 8 «читателей» движка hh.ru (first-principles, v0.9.0).

Моделирует двустороннюю природу движка hh.ru (входящий Pull-поиск работодателя
и исходящий Push-отклик соискателя) на базе документации движка и лекции
«Глубокий поиск» команды hh.ru:

1. Base Boolean Search (67% без фильтров, 63% 1–2 слова, 6% boolean)
2. Smart Search & 42d Selection (700+ фич, окно 42 дня до 1 200 резюме, 4ч поднятие)
3. Response ML Sorting (сортировка откликов, штраф за размытие профиля)
4. LLM Neuro-Screening (10 рубрик, атомарные дословные цитаты, cutoff-вето)
5. Deep Search Agent (медиана 16 запросов, отсечение Conditions vs Requirements, 59% обрыв бюджета)
6. ML Experience in Profession (стаж именно в целевой профессии, риск own-project-only)
7. Human 6–8s Preview Card (визуальное сканирование карточки рекрутером)
8. Antifraud & Unified Profile (целостность дат, кросс-мутация слотов, Госуслуги/hh_test)
"""

from __future__ import annotations

import math
import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime

from hh_agent.domain.models import (
    ApplicationPolicy,
    CandidateProfile,
    EvidenceFact,
    ExperienceVariant,
    JudgeReport,
    ResumeSlot,
    Vacancy,
    VerificationLevel,
    utc_now,
)
from hh_agent.domain.ports import LLMProviderPort
from hh_agent.domain.profile_rules import (
    find_metric_conflicts,
    find_missing_salary_slot_ids,
    find_timeline_conflicts,
    has_multi_role_title,
)

from .local_heuristics import LocalHeuristicLLMProvider
from .mirror_judge import STRONG_VERB_RE, WEAK_VERB_RE, MirrorHHJudge
from .nlp_guard import extract_positive_tech_terms
from .scoring import (
    PARSER_SYNONYM_MAP,
    PARSER_TECH_TERMS,
    ResumeSlotSelector,
    Tier1HybridScorer,
    canonicalize_skill_phrase,
    canonicalize_token,
    tokenize_tech,
)

_VERIFIED_BADGE_SOURCES = frozenset(
    {
        VerificationLevel.HH_TEST,
        VerificationLevel.GOSUSLUGI_SKILL,
    }
)

_ANAPHORA_RE = re.compile(
    r"(?<!\w)(?:это|там|в\s+нём|в\s+нем|см\.\s*выше|в\s+данном\s+проекте|описанный\s+выше|указанный\s+выше|там\s+же)(?!\w)",
    re.IGNORECASE,
)
_EXTERNAL_LINK_RE = re.compile(
    r"(?:https?://|github\.com/|gitlab\.com/|t\.me/|www\.)",
    re.IGNORECASE,
)
_COMPOUND_AND_RE = re.compile(
    r"([A-Za-zА-Яа-яЁё0-9+#.\-/]{2,})\s+(?:и|and|&|\+)\s+([A-Za-zА-Яа-яЁё0-9+#.\-/]{2,})",
    re.IGNORECASE,
)
_REQUIRED_YEARS_RE = re.compile(
    r"(?:от\s+)?(\d+(?:[.,]\d+)?)\s*(?:\+\s*)?(?:лет|года|год|years?)",
    re.IGNORECASE,
)

_GENERIC_ROLE_NOISE = frozenset(
    {
        "senior", "middle", "junior", "lead", "principal", "staff",
        "старший", "ведущий", "младший", "главный", "специалист",
        "удалённо", "удаленно", "remote", "hybrid", "office",
    }
)

_DOMAIN_TERMS = frozenset(
    {
        "wgs", "rna-seq", "cwl", "slurm", "bioinformatics", "htslib", "samtools", "bcftools",
        "платёж", "платеж", "fintech", "финтех", "банк", "ecommerce", "api", "highload",
        "микросервис", "микросервисов", "пайплайн", "пайплайнов", "кластер", "кластере",
        "etl", "ml", "data", "analytics", "devops", "security", "cloud", "backend",
    }
)

_EFFORT_BY_READER: dict[int, str] = {
    1: "low",
    2: "low",
    3: "low",
    4: "medium",
    5: "medium",
    6: "high",
    7: "low",
    8: "low",
}


@dataclass(frozen=True)
class ReaderScore:
    reader_id: int
    reader_name: str
    channel: str  # "pull" | "push" | "both"
    score: float  # [0.0, 1.0]
    status: str  # "strong" | "weak" | "blocked"
    bottlenecks: tuple[str, ...]
    evidence: tuple[str, ...]
    fix_hint: str


@dataclass(frozen=True)
class DeepSearchWaveResult:
    wave_index: int
    wave_name: str
    query_preview: str
    matched: bool
    hard_blocked: bool
    match_signals: tuple[str, ...]


@dataclass(frozen=True)
class ReverseDeepSearchReport:
    hard_conditions_passed: bool
    hard_blockers: tuple[str, ...]
    waves: tuple[DeepSearchWaveResult, ...]
    waves_matched: int
    discovery_coverage: float
    estimated_budget_cliff_survival: float


@dataclass(frozen=True)
class CitationAtomicityFinding:
    fact_id: str
    code: str
    severity: str  # "info" | "warning" | "critical"
    message: str
    fix_hint: str


@dataclass(frozen=True)
class ProfessionTenureEstimate:
    target_role_tokens: tuple[str, ...]
    total_months: int
    relevant_months: int
    own_project_months: int
    relevant_years: float
    own_project_only_risk: bool
    matched_variant_ids: tuple[str, ...]


@dataclass(frozen=True)
class PreviewCardAudit:
    headline_single_role: bool
    headline_matches_vacancy: bool
    salary_aligned: bool
    fresh_within_42d: bool
    has_verified_badge: bool
    top_3_skills_hit: int
    estimated_scan_score: float
    red_flags: tuple[str, ...]


@dataclass(frozen=True)
class LeverageAction:
    rank: int
    reader_id: int
    reader_name: str
    current_score: float
    target_score: float
    delta_combined_survival: float
    effort: str  # "low" | "medium" | "high"
    action: str


@dataclass(frozen=True)
class EmployerAIAssistantAudit:
    """Предполётный прогноз сортировки ИИ-помощником hh.ru (2026: 3 папки и контекст в опыте)."""

    predicted_folder: str  # "podhodit" | "mozhno_rassmotret" | "ne_seychas"
    predicted_folder_ru: str  # "Подходит" | "Можно рассмотреть" | "Не сейчас"
    backed_required_skills: tuple[str, ...]
    unbacked_skill_tags: tuple[str, ...]
    missing_required_skills: tuple[str, ...]
    resume_age_hours: float
    same_day_bump_recommended: bool
    bump_window_4h_ready: bool
    auto_triage_blockers: tuple[str, ...]
    action_hints: tuple[str, ...]


@dataclass(frozen=True)
class HH8ReaderReport:
    vacancy_id: str
    resume_id: str
    resume_title: str
    readers: tuple[ReaderScore, ...]
    reverse_deep_search: ReverseDeepSearchReport
    citation_findings: tuple[CitationAtomicityFinding, ...]
    profession_tenure: ProfessionTenureEstimate
    preview_card: PreviewCardAudit
    push_survival_prob: float
    pull_survival_prob: float
    combined_survival_prob: float
    weakest_link: str
    highest_leverage_actions: tuple[LeverageAction, ...]
    not_checked: tuple[str, ...]
    ai_assistant_audit: EmployerAIAssistantAudit | None = None


def _clamp01(value: float) -> float:
    return round(min(1.0, max(0.0, value)), 4)


def _status_for(score: float, *, blocked: bool = False) -> str:
    if blocked or score <= 0.0:
        return "blocked"
    if score >= 0.72:
        return "strong"
    return "weak"


def _parse_ym_date(raw: str | None, fallback: date) -> date:
    if not raw or not raw.strip():
        return fallback
    cleaned = raw.strip()
    parts = cleaned.split("-")
    try:
        year = int(parts[0])
        month = int(parts[1]) if len(parts) >= 2 else 1
        day = int(parts[2][:2]) if len(parts) >= 3 else 1
        return date(year, max(1, min(12, month)), max(1, min(28, day)))
    except (ValueError, IndexError):
        return fallback


def _merged_months(intervals: list[tuple[date, date]]) -> int:
    valid = [(s, e) for s, e in intervals if e > s]
    if not valid:
        return 0
    valid.sort(key=lambda pair: pair[0])
    merged: list[tuple[date, date]] = [valid[0]]
    for start, end in valid[1:]:
        prev_s, prev_e = merged[-1]
        if start <= prev_e:
            merged[-1] = (prev_s, max(prev_e, end))
        else:
            merged.append((start, end))
    total_days = sum((e - s).days for s, e in merged)
    return max(1, int(round(total_days / 30.4375)))


def _fact_tokens(fact: EvidenceFact) -> set[str]:
    toks = set(tokenize_tech(f"{fact.exact_claim} {fact.personal_role}"))
    for sk in fact.skills:
        toks.update(canonicalize_skill_phrase(sk))
    return toks


def _extract_compound_pairs(vacancy: Vacancy) -> list[tuple[str, str]]:
    text = f"{vacancy.title}\n{vacancy.description}"
    positive_terms = extract_positive_tech_terms(text, PARSER_TECH_TERMS, PARSER_SYNONYM_MAP)
    seen: set[tuple[str, str]] = set()
    pairs: list[tuple[str, str]] = []
    for match in _COMPOUND_AND_RE.finditer(text):
        left = canonicalize_token(match.group(1))
        right = canonicalize_token(match.group(2))
        if left == right:
            continue
        if left in PARSER_TECH_TERMS and right in PARSER_TECH_TERMS and left in positive_terms and right in positive_terms:
            pair: tuple[str, str] = (left, right) if left <= right else (right, left)
            if pair not in seen:
                seen.add(pair)
                pairs.append(pair)
    return pairs


def _infer_required_years(vacancy: Vacancy) -> float:
    text = f"{vacancy.title}\n{vacancy.description}"
    matches = [float(m.group(1).replace(",", ".")) for m in _REQUIRED_YEARS_RE.finditer(text)]
    plausible = [y for y in matches if 0.5 <= y <= 12.0]
    if plausible:
        return max(plausible)
    low_title = vacancy.title.lower()
    if any(k in low_title for k in ("principal", "staff", "архитектор", "architect")):
        return 6.0
    if any(k in low_title for k in ("lead", "тимлид", "техлид")):
        return 5.0
    if any(k in low_title for k in ("senior", "старший", "ведущий")):
        return 4.0
    if any(k in low_title for k in ("junior", "младший", "intern", "стажер", "стажёр")):
        return 0.5
    return 2.0


def _infer_vacancy_tech(vacancy: Vacancy) -> set[str]:
    text = f"{vacancy.title}\n{vacancy.description}"
    tech = extract_positive_tech_terms(text, PARSER_TECH_TERMS, PARSER_SYNONYM_MAP)
    for sk in vacancy.key_skills:
        tech.update(canonicalize_skill_phrase(sk) & PARSER_TECH_TERMS)
    return tech


def _work_format_compatible(vac_fmt: str, slot_fmt: str) -> bool:
    vf = vac_fmt.strip().lower()
    sf = slot_fmt.strip().lower()
    if not vf or not sf or vf == sf:
        return True
    return bool(vf == "hybrid" or sf == "hybrid")


class CitationAtomicityAuditor:
    """Проверяет факты резюме на устойчивость к дословному цитированию LLM-судьёй hh.ru.

    LLM-судья вырезает короткую цитату без соседних абзацев и не переходит по внешним ссылкам.
    """

    MAX_ATOMIC_CHARS = 260

    def audit(
        self,
        vacancy: Vacancy,
        slot: ResumeSlot,
        profile: CandidateProfile,
    ) -> tuple[CitationAtomicityFinding, ...]:
        facts = profile.facts_for_slot(slot)
        findings: list[CitationAtomicityFinding] = []
        fact_token_sets: list[set[str]] = []

        for fact in facts:
            claim = fact.exact_claim.strip()
            fact_token_sets.append(_fact_tokens(fact))

            # 1. Анафоры, ломающиеся при вырывании одной фразы из контекста
            anaphora_hit = _ANAPHORA_RE.search(claim)
            if anaphora_hit:
                findings.append(
                    CitationAtomicityFinding(
                        fact_id=fact.fact_id,
                        code="UNRESOLVED_ANAPHORA",
                        severity="warning",
                        message=(
                            f"В факте '{fact.fact_id}' найдено местоимение/ссылка «{anaphora_hit.group(0)}» — "
                            "при дословном цитировании судья теряет контекст."
                        ),
                        fix_hint="Замените отсылку на явное название технологии, сервиса или проекта внутри той же фразы.",
                    )
                )

            # 2. Факты за внешними ссылками, которые LLM-судья не открывает
            link_hit = _EXTERNAL_LINK_RE.search(claim)
            if link_hit:
                findings.append(
                    CitationAtomicityFinding(
                        fact_id=fact.fact_id,
                        code="FACT_BEHIND_UNFETCHED_LINK",
                        severity="warning",
                        message=(
                            f"В факте '{fact.fact_id}' есть внешняя ссылка ({link_hit.group(0)}) — "
                            "LLM-судья hh.ru не переходит по URL."
                        ),
                        fix_hint="Вынесите стек, метрики и вашу личную роль текстом прямо в пункт опыта.",
                    )
                )

            # 3. Слишком длинный неструктурированный блок
            if len(claim) > self.MAX_ATOMIC_CHARS:
                findings.append(
                    CitationAtomicityFinding(
                        fact_id=fact.fact_id,
                        code="LONG_UNSTRUCTURED_BLOCK",
                        severity="info",
                        message=(
                            f"Длина факта '{fact.fact_id}' = {len(claim)} симв. (> {self.MAX_ATOMIC_CHARS}) — "
                            "снижается точность вырезания атомарной цитаты."
                        ),
                        fix_hint="Разбейте описание на 2–3 самостоятельных буллета формата 'Действие + стек + метрика'.",
                    )
                )

            # 4. Слабый глагол без сильного глагола личного действия
            if (
                WEAK_VERB_RE.search(f"{claim} {fact.personal_role}")
                and not STRONG_VERB_RE.search(claim)
            ):
                findings.append(
                    CitationAtomicityFinding(
                        fact_id=fact.fact_id,
                        code="WEAK_VERB_CLASSIFICATION",
                        severity="warning",
                        message=(
                            f"В факте '{fact.fact_id}' используется слабый глагол без глагола личного действия "
                            "(риск штрафа по рубрике classification)."
                        ),
                        fix_hint="Переформулируйте через 'спроектировал / реализовал / оптимизировал / настроил'.",
                    )
                )

            # 5. Отсутствие личной атрибуции
            if not fact.personal_role.strip():
                findings.append(
                    CitationAtomicityFinding(
                        fact_id=fact.fact_id,
                        code="MISSING_PERSONAL_ATTRIBUTION",
                        severity="warning",
                        message=(
                            f"В факте '{fact.fact_id}' не указана личная роль (`personal_role`) — "
                            "риск снижения по рубрике attribution."
                        ),
                        fix_hint="Явно отделите ваш личный вклад от работы команды.",
                    )
                )

        # 6. Составные AND-пары вакансии, разорванные между разными фактами
        for t1, t2 in _extract_compound_pairs(vacancy):
            has_t1 = any(t1 in ts for ts in fact_token_sets)
            has_t2 = any(t2 in ts for ts in fact_token_sets)
            has_both_together = any(t1 in ts and t2 in ts for ts in fact_token_sets)
            if has_t1 and has_t2 and not has_both_together:
                findings.append(
                    CitationAtomicityFinding(
                        fact_id=f"{t1}+{t2}",
                        code="COMPOUND_AND_UNPAIRED",
                        severity="warning",
                        message=(
                            f"Вакансия связывает «{t1} и {t2}», а в слоте '{slot.resume_id}' "
                            "эти технологии разнесены по разным пунктам опыта."
                        ),
                        fix_hint=(
                            f"Если реально применяли {t1} и {t2} вместе в одной задаче, "
                            "объедините их в одном атомарном предложении (без выдумывания)."
                        ),
                    )
                )

        return tuple(findings)


class ReverseDeepSearchSimulator:
    """Обратная симуляция 5-волнового поиска Deep Search Agent от лица работодателя."""

    SELECTION_WINDOW_DAYS = 42.0

    def simulate(
        self,
        vacancy: Vacancy,
        slot: ResumeSlot,
        profile: CandidateProfile,
        *,
        now: datetime | None = None,
    ) -> ReverseDeepSearchReport:
        ref = now or utc_now()
        age_days = max(0.0, (ref - slot.updated_at).total_seconds() / 86400.0)

        # Жёсткие фильтры (блок Conditions в Глубоком поиске hh.ru)
        hard_blockers: list[str] = []
        if not slot.visible_to_all:
            hard_blockers.append("NOT_VISIBLE_TO_ALL")
        if age_days > self.SELECTION_WINDOW_DAYS:
            hard_blockers.append("FRESHNESS_GT_42D")
        vac_fmt = vacancy.work_format.strip().lower()
        if vac_fmt in {"office", "hybrid"} and (
            vacancy.area.strip().lower() != profile.city.strip().lower()
        ):
            hard_blockers.append("AREA_MISMATCH")
        if not _work_format_compatible(vac_fmt, slot.work_format):
            hard_blockers.append("WORK_FORMAT_MISMATCH")

        hard_passed = len(hard_blockers) == 0

        variants_by_id = {v.variant_id: v for v in profile.experience_variants}
        slot_variants = [variants_by_id[vid] for vid in slot.experience_variant_ids if vid in variants_by_id]
        slot_facts = profile.facts_for_slot(slot)

        vac_title_tokens = {t for t in tokenize_tech(vacancy.title) if t not in _GENERIC_ROLE_NOISE}
        vac_role_tokens = set(tokenize_tech(vacancy.professional_role))
        vac_all_tech = _infer_vacancy_tech(vacancy)
        vac_skill_tokens: set[str] = set()
        for sk in vacancy.key_skills:
            vac_skill_tokens.update(canonicalize_skill_phrase(sk))

        slot_title_tokens = set(tokenize_tech(slot.title))
        slot_skill_tokens: set[str] = set()
        for sk in slot.key_skills:
            slot_skill_tokens.update(canonicalize_skill_phrase(sk))
        slot_header_tokens = slot_title_tokens | slot_skill_tokens

        # Волна 1: Строгий запрос (ядро заголовка + ключевой стек)
        core_tech = sorted(vac_all_tech)[:2]
        title_hit_w1 = sorted(vac_title_tokens & slot_header_tokens)
        core_hit_w1 = [t for t in core_tech if t in slot_header_tokens]
        w1_matched = bool(title_hit_w1) and (not core_tech or len(core_hit_w1) >= min(2, len(core_tech)))
        w1 = DeepSearchWaveResult(
            wave_index=1,
            wave_name="strict_title_and_core",
            query_preview=f"({' OR '.join(sorted(vac_title_tokens)[:2]) or vacancy.title}) AND ({' AND '.join(core_tech) or 'role'})",
            matched=w1_matched,
            hard_blocked=not hard_passed,
            match_signals=tuple([*title_hit_w1[:3], *core_hit_w1]),
        )

        # Волна 2: Поиск по должностям внутри истории работы (слайд 5 hh.ru!)
        history_role_tokens: set[str] = set()
        for ev in slot_variants:
            history_role_tokens.update(tokenize_tech(ev.role_title))
        target_hist_tokens = (vac_title_tokens | vac_role_tokens) - _GENERIC_ROLE_NOISE
        hist_hits = sorted(target_hist_tokens & history_role_tokens)
        w2 = DeepSearchWaveResult(
            wave_index=2,
            wave_name="history_role_search",
            query_preview=f"experience.position IN ({', '.join(sorted(target_hist_tokens)[:3]) or 'role'})",
            matched=len(hist_hits) >= 1,
            hard_blocked=not hard_passed,
            match_signals=tuple(hist_hits[:5]),
        )

        # Волна 3: Короткий 1–2 словный запрос (63% реальных запросов работодателей)
        short_candidates = (
            [canonicalize_token(sk) for sk in vacancy.key_skills if canonicalize_token(sk) in PARSER_TECH_TERMS][:1]
            + sorted(vac_title_tokens & PARSER_TECH_TERMS)[:1]
            + sorted(vac_title_tokens)[:2]
        )
        short_terms = list(dict.fromkeys(short_candidates))[:2]
        short_hits = [t for t in short_terms if t in slot_header_tokens]
        w3 = DeepSearchWaveResult(
            wave_index=3,
            wave_name="short_1_2_word_query",
            query_preview=" ".join(short_terms) or vacancy.title,
            matched=bool(short_hits),
            hard_blocked=not hard_passed,
            match_signals=tuple(short_hits),
        )

        # Волна 4: Домен / бренд-аналог / контекст задач (слайд 5: расширение выборки)
        vac_text_tokens = set(tokenize_tech(f"{vacancy.title} {vacancy.employer_name} {vacancy.description}"))
        vac_domain = (vac_text_tokens & _DOMAIN_TERMS) | (vac_all_tech & _DOMAIN_TERMS)
        cand_domain_tokens: set[str] = set()
        for ev in slot_variants:
            cand_domain_tokens.update(tokenize_tech(f"{ev.company} {ev.role_title}"))
        for f in slot_facts:
            cand_domain_tokens.update(tokenize_tech(f"{f.category} {f.exact_claim}"))
        domain_hits = sorted(vac_domain & cand_domain_tokens)
        if not vac_domain:
            fallback_hits = sorted((vac_all_tech or vac_title_tokens) & cand_domain_tokens)
            domain_hits = fallback_hits[:4]
        w4 = DeepSearchWaveResult(
            wave_index=4,
            wave_name="domain_or_peer_workplace",
            query_preview=f"domain/peer: {' OR '.join(sorted(vac_domain)[:3]) or 'stack'}",
            matched=bool(domain_hits),
            hard_blocked=not hard_passed,
            match_signals=tuple(domain_hits[:5]),
        )

        # Волна 5: Фильтр «Есть подтверждённые навыки» (hh_test / gosuslugi_skill)
        verified_tokens: set[str] = set()
        for vs in profile.verified_skills:
            if vs.source in _VERIFIED_BADGE_SOURCES:
                verified_tokens.update(canonicalize_skill_phrase(vs.skill))
        ver_target = vac_all_tech | vac_skill_tokens
        ver_hits = sorted(verified_tokens & ver_target)
        w5 = DeepSearchWaveResult(
            wave_index=5,
            wave_name="verified_skills_filter",
            query_preview="filter:has_verified_skills=true",
            matched=bool(ver_hits),
            hard_blocked=not hard_passed,
            match_signals=tuple(ver_hits[:5]),
        )

        waves = (w1, w2, w3, w4, w5)
        waves_matched = sum(1 for w in waves if w.matched)
        discovery_coverage = round(waves_matched / 5.0, 4)

        if not hard_passed:
            cliff_survival = 0.0
        else:
            # 59% запросов Deep Search упираются в потолок бюджета LLM-судьи до конца выборки.
            fresh_factor = max(0.15, min(1.0, 1.0 - max(0.0, age_days - 7.0) / 42.0))
            slot_tech = slot_skill_tokens & PARSER_TECH_TERMS
            precision = len(slot_tech & vac_all_tech) / len(slot_tech) if slot_tech else 0.5
            precision_factor = max(0.20, min(1.0, precision + 0.25))
            raw_survival = discovery_coverage * (
                0.41 + 0.59 * (0.55 * fresh_factor + 0.45 * precision_factor)
            )
            cliff_survival = round(min(0.98, max(0.0, raw_survival)), 4)

        return ReverseDeepSearchReport(
            hard_conditions_passed=hard_passed,
            hard_blockers=tuple(hard_blockers),
            waves=waves,
            waves_matched=waves_matched,
            discovery_coverage=discovery_coverage,
            estimated_budget_cliff_survival=cliff_survival,
        )


class HH8ReaderDigitalTwin:
    """Единый цифровой двойник 8 читателей hh.ru с мультипликативной выживаемостью."""

    def __init__(
        self,
        policy: ApplicationPolicy | None = None,
        *,
        slot_selector: ResumeSlotSelector | None = None,
        tier1_scorer: Tier1HybridScorer | None = None,
        citation_auditor: CitationAtomicityAuditor | None = None,
        deep_search_sim: ReverseDeepSearchSimulator | None = None,
        llm: LLMProviderPort | None = None,
    ) -> None:
        self.policy = policy or ApplicationPolicy()
        self._selector = slot_selector or ResumeSlotSelector(self.policy.dilution_penalty_weight)
        self._tier1 = tier1_scorer or Tier1HybridScorer()
        self._citation_auditor = citation_auditor or CitationAtomicityAuditor()
        self._deep_search_sim = deep_search_sim or ReverseDeepSearchSimulator()
        self._llm = llm if llm is not None else LocalHeuristicLLMProvider()

    def evaluate(
        self,
        vacancy: Vacancy,
        profile: CandidateProfile,
        *,
        slot: ResumeSlot | None = None,
        judge_report: JudgeReport | None = None,
        now: datetime | None = None,
    ) -> HH8ReaderReport:
        ref = now or utc_now()
        chosen_slot = (
            slot
            if slot is not None
            else self._selector.select(vacancy, profile, now=ref).selected_slot
        )
        t1 = self._tier1.score(vacancy, profile, now=ref)
        age_days = max(0.0, (ref - chosen_slot.updated_at).total_seconds() / 86400.0)

        if judge_report is None:
            judge_report = MirrorHHJudge(self._llm, self.policy).evaluate(
                vacancy, chosen_slot, profile
            )

        citation_findings = self._citation_auditor.audit(vacancy, chosen_slot, profile)
        rds = self._deep_search_sim.simulate(vacancy, chosen_slot, profile, now=ref)
        tenure = self._estimate_tenure(vacancy, chosen_slot, profile, ref)
        preview = self._audit_preview_card(vacancy, chosen_slot, profile, age_days)

        # Вспомогательные метрики по слоту и профилю
        vac_all_tech = _infer_vacancy_tech(vacancy)
        slot_skill_tokens: set[str] = set()
        for sk in chosen_slot.key_skills:
            slot_skill_tokens.update(canonicalize_skill_phrase(sk))
        slot_tech = slot_skill_tokens & PARSER_TECH_TERMS
        dilution_ratio = (
            len(slot_tech - vac_all_tech) / len(slot_tech) if (slot_tech and vac_all_tech) else 0.0
        )
        skill_recall = (
            len(slot_tech & vac_all_tech) / len(vac_all_tech) if vac_all_tech else t1.skills_score
        )
        skill_bloat = len(chosen_slot.key_skills) > 25

        # Читатель 1: Base Boolean Search (Pull)
        w1_ok = rds.waves[0].matched
        w3_ok = rds.waves[2].matched
        r1_hard_blocked = "AREA_MISMATCH" in rds.hard_blockers or "WORK_FORMAT_MISMATCH" in rds.hard_blockers
        r1_raw = (
            0.35 * (1.0 if w3_ok else 0.25)
            + 0.25 * (1.0 if w1_ok else 0.35)
            + 0.40 * skill_recall
        )
        r1_score = 0.0 if r1_hard_blocked else _clamp01(r1_raw)
        r1_bottlenecks: list[str] = []
        if "AREA_MISMATCH" in rds.hard_blockers:
            r1_bottlenecks.append("AREA_MISMATCH")
        if "WORK_FORMAT_MISMATCH" in rds.hard_blockers:
            r1_bottlenecks.append("WORK_FORMAT_MISMATCH")
        if not w3_ok:
            r1_bottlenecks.append("SHORT_QUERY_MISS")
        if skill_recall < 0.6:
            r1_bottlenecks.append("LOW_KEYWORD_RECALL")
        r1 = ReaderScore(
            reader_id=1,
            reader_name="Base Boolean Search",
            channel="pull",
            score=r1_score,
            status=_status_for(r1_score, blocked=r1_hard_blocked),
            bottlenecks=tuple(r1_bottlenecks),
            evidence=(f"short_query={w3_ok}", f"strict_match={w1_ok}", f"skill_recall={skill_recall:.2f}"),
            fix_hint="Выровняйте 1–2 словный заголовок и добавьте только реальные термины стека в key_skills.",
        )

        # Читатель 2: Smart Search & 42d Selection (Pull)
        r2_hard_blocked = "NOT_VISIBLE_TO_ALL" in rds.hard_blockers or "FRESHNESS_GT_42D" in rds.hard_blockers
        if r2_hard_blocked:
            r2_score = 0.0
        else:
            fresh_norm = max(0.20, min(1.0, 1.0 - max(0.0, age_days - 7.0) / 42.0))
            bloat_pen = 0.15 if skill_bloat else 0.0
            r2_score = _clamp01(0.45 * fresh_norm + 0.35 * t1.score + 0.20 * (1.0 - dilution_ratio) - bloat_pen)
        r2_bottlenecks: list[str] = []
        if "NOT_VISIBLE_TO_ALL" in rds.hard_blockers:
            r2_bottlenecks.append("NOT_VISIBLE_TO_ALL")
        if "FRESHNESS_GT_42D" in rds.hard_blockers:
            r2_bottlenecks.append("FRESHNESS_GT_42D")
        elif age_days >= 35.0:
            r2_bottlenecks.append("FRESHNESS_AT_RISK_35D")
        if skill_bloat:
            r2_bottlenecks.append("SKILL_LIST_BLOAT")
        r2 = ReaderScore(
            reader_id=2,
            reader_name="Smart Search & 42d Selection",
            channel="pull",
            score=r2_score,
            status=_status_for(r2_score, blocked=r2_hard_blocked),
            bottlenecks=tuple(r2_bottlenecks),
            evidence=(f"visible_to_all={chosen_slot.visible_to_all}", f"age_days={age_days:.1f}", f"skills={len(chosen_slot.key_skills)}"),
            fix_hint="Откройте видимость целевого слота всем работодателям и поднимайте его раз в 4 ч (окно 42 дня).",
        )

        # Читатель 3: Response ML Sorting (Push)
        role_match = (
            1.0
            if chosen_slot.professional_role.strip().lower() == vacancy.professional_role.strip().lower()
            else 0.65
        )
        fresh_push = max(0.35, min(1.0, 1.0 - max(0.0, age_days - 14.0) / 42.0))
        r3_score = _clamp01(
            0.40 * (1.0 - dilution_ratio)
            + 0.30 * t1.score
            + 0.15 * role_match
            + 0.15 * fresh_push
            - (0.12 if skill_bloat else 0.0)
        )
        r3_bottlenecks: list[str] = []
        if dilution_ratio > 0.35:
            r3_bottlenecks.append(f"HIGH_DILUTION:{dilution_ratio:.2f}")
        if role_match < 1.0:
            r3_bottlenecks.append("ROLE_CATEGORY_MISMATCH")
        if skill_bloat:
            r3_bottlenecks.append("SKILL_LIST_BLOAT")
        r3 = ReaderScore(
            reader_id=3,
            reader_name="Response ML Sorting",
            channel="push",
            score=r3_score,
            status=_status_for(r3_score),
            bottlenecks=tuple(r3_bottlenecks),
            evidence=(f"dilution={dilution_ratio:.2f}", f"tier1={t1.score:.2f}", f"role_match={role_match:.2f}"),
            fix_hint="Уберите нерелевантные навыки из слота (оставьте 15–20 фокусных) и совпадите по professional_role.",
        )

        if judge_report.deterministic_score is None or judge_report.mandatory_pass_ratio is None:
            raise ValueError(judge_report.summary_50_words)
        # Читатель 4: LLM Neuro-Screening (10 Rubrics, Push + Pull)
        atom_warn_cnt = sum(1 for f in citation_findings if f.severity in {"warning", "critical"})
        atom_penalty = min(0.28, 0.06 * atom_warn_cnt)
        r4_score = 0.05 if judge_report.cutoff_failed else _clamp01(judge_report.deterministic_score - atom_penalty)
        r4_bottlenecks: list[str] = []
        if judge_report.cutoff_failed:
            r4_bottlenecks.append("CUTOFF_VETO")
        r4_bottlenecks.extend(sorted({f.code for f in citation_findings if f.severity in {"warning", "critical"}}))
        r4 = ReaderScore(
            reader_id=4,
            reader_name="LLM Neuro-Screening (10 Rubrics)",
            channel="both",
            score=r4_score,
            status=_status_for(r4_score, blocked=judge_report.cutoff_failed),
            bottlenecks=tuple(r4_bottlenecks),
            evidence=(
                f"judge_score={judge_report.deterministic_score:.2f}",
                f"mandatory_ratio={judge_report.mandatory_pass_ratio:.2f}",
                f"atomicity_warnings={atom_warn_cnt}",
            ),
            fix_hint="Сделайте каждый пункт опыта атомарным (без анафор и ссылок) с сильным глаголом, личной ролью и метрикой.",
        )

        # Читатель 5: Deep Search Agent (16-Query & Budget Cliff, Pull)
        r5_score = rds.estimated_budget_cliff_survival
        r5_bottlenecks: list[str] = list(rds.hard_blockers)
        for w in rds.waves:
            if not w.matched:
                r5_bottlenecks.append(f"WAVE_MISS:{w.wave_name}")
        r5 = ReaderScore(
            reader_id=5,
            reader_name="Deep Search Agent (16-Query & Budget Cliff)",
            channel="pull",
            score=r5_score,
            status=_status_for(r5_score, blocked=not rds.hard_conditions_passed),
            bottlenecks=tuple(r5_bottlenecks),
            evidence=(f"waves={rds.waves_matched}/5", f"cliff_survival={rds.estimated_budget_cliff_survival:.2f}"),
            fix_hint="Усильте совпадение по истории должностей (role_title), доменным терминам и подтверждённым навыкам.",
        )

        # Читатель 6: ML Experience in Profession (Both)
        req_years = _infer_required_years(vacancy)
        tenure_ratio = min(1.0, tenure.relevant_years / max(0.5, req_years))
        own_pen = 0.22 if tenure.own_project_only_risk else 0.0
        r6_score = _clamp01(max(0.10, tenure_ratio - own_pen)) if tenure.relevant_months > 0 else 0.10
        r6_bottlenecks: list[str] = []
        if tenure.relevant_years < req_years:
            r6_bottlenecks.append(f"TENURE_BELOW_ESTIMATE:{tenure.relevant_years:.1f}y<{req_years:.1f}y")
        if tenure.own_project_only_risk:
            r6_bottlenecks.append("OWN_PROJECT_ONLY_RISK")
        r6 = ReaderScore(
            reader_id=6,
            reader_name="ML Experience in Profession",
            channel="both",
            score=r6_score,
            status=_status_for(r6_score),
            bottlenecks=tuple(r6_bottlenecks),
            evidence=(
                f"relevant_years={tenure.relevant_years:.2f}",
                f"required_est={req_years:.1f}",
                f"own_project_months={tenure.own_project_months}",
            ),
            fix_hint="Уточните название роли внутри профильных периодов опыта и отделите коммерческий стаж от пет-проектов.",
        )

        # Читатель 7: Human 6–8s Preview Card (Both)
        r7_score = preview.estimated_scan_score
        r7 = ReaderScore(
            reader_id=7,
            reader_name="Human 6–8s Preview Card",
            channel="both",
            score=r7_score,
            status=_status_for(r7_score),
            bottlenecks=preview.red_flags,
            evidence=(
                f"top3_skills_hit={preview.top_3_skills_hit}/3",
                f"salary_aligned={preview.salary_aligned}",
                f"fresh_42d={preview.fresh_within_42d}",
            ),
            fix_hint="Оставьте одну целевую должность в заголовке, вынесите 3 ключевых навыка вакансии в топ и сверьте ЗП.",
        )

        # Читатель 8: Antifraud & Unified Profile (Both)
        r8_score, r8_flags, r8_ev = self._score_antifraud(chosen_slot, profile, tenure)
        r8 = ReaderScore(
            reader_id=8,
            reader_name="Antifraud & Unified Profile",
            channel="both",
            score=r8_score,
            status=_status_for(r8_score),
            bottlenecks=r8_flags,
            evidence=r8_ev,
            fix_hint="Выровняйте даты работы между слотами, разведите ExperienceVariant по ролям и подтвердите навыки тестом/Госуслугами.",
        )

        readers = (r1, r2, r3, r4, r5, r6, r7, r8)
        scores_by_id = {r.reader_id: r.score for r in readers}

        # Мультипликативная выживаемость (Zero-Link Collapse)
        push_prob = round(math.prod(scores_by_id[i] for i in (3, 4, 6, 7, 8)), 4)
        pull_prob = (
            0.0
            if not rds.hard_conditions_passed
            else round(math.prod(scores_by_id[i] for i in (1, 2, 5, 4, 6, 7, 8)), 4)
        )
        combined_prob = round(1.0 - (1.0 - push_prob) * (1.0 - pull_prob), 4)

        # Контрфактическое ранжирование улучшений (поднимаем одного читателя с <0.90 до 0.95)
        raw_actions: list[tuple[float, int, str, float, str, str]] = []
        blocker_owner: dict[str, int] = {
            "NOT_VISIBLE_TO_ALL": 2,
            "FRESHNESS_GT_42D": 2,
            "AREA_MISMATCH": 1,
            "WORK_FORMAT_MISMATCH": 1,
        }
        blocker_owners = {blocker_owner[b] for b in rds.hard_blockers if b in blocker_owner}

        for reader in readers:
            if reader.score >= 0.90:
                continue
            target = 0.95
            sim_scores = dict(scores_by_id)
            sim_scores[reader.reader_id] = target

            new_push = math.prod(sim_scores[i] for i in (3, 4, 6, 7, 8))
            pull_unlocked = rds.hard_conditions_passed or (blocker_owners == {reader.reader_id})
            if pull_unlocked:
                # Если этот читатель снял единственный хард-блокер, снимаем блокировку и с зависимых pull-читателей
                if not rds.hard_conditions_passed and reader.reader_id in (1, 2):
                    if sim_scores[5] == 0.0:
                        sim_scores[5] = max(0.35, rds.discovery_coverage)
                    if reader.reader_id == 2 and sim_scores[1] == 0.0:
                        sim_scores[1] = 0.65
                new_pull = math.prod(sim_scores[i] for i in (1, 2, 5, 4, 6, 7, 8))
            else:
                new_pull = 0.0
            new_combined = 1.0 - (1.0 - new_push) * (1.0 - new_pull)
            delta = round(max(0.0, new_combined - combined_prob), 4)
            effort = "high" if (reader.reader_id == 1 and "AREA_MISMATCH" in rds.hard_blockers) else _EFFORT_BY_READER[reader.reader_id]
            raw_actions.append((delta, reader.reader_id, reader.reader_name, reader.score, effort, reader.fix_hint))

        raw_actions.sort(key=lambda item: (-item[0], item[1]))
        actions = tuple(
            LeverageAction(
                rank=idx,
                reader_id=rid,
                reader_name=rname,
                current_score=round(curr, 4),
                target_score=0.95,
                delta_combined_survival=delta,
                effort=eff,
                action=hint,
            )
            for idx, (delta, rid, rname, curr, eff, hint) in enumerate(raw_actions, start=1)
        )

        # Самое слабое звено: минимальный скор, при равенстве — с наибольшим контрфактическим вкладом
        delta_map = {a.reader_id: a.delta_combined_survival for a in actions}
        weakest = min(
            readers,
            key=lambda r: (r.score, 0 if r.status == "blocked" else 1, -delta_map.get(r.reader_id, 0.0), r.reader_id),
        )

        ai_audit = self._audit_employer_ai_assistant(
            vacancy=vacancy,
            slot=chosen_slot,
            profile=profile,
            judge_report=judge_report,
            rds=rds,
            preview=preview,
            vac_all_tech=vac_all_tech,
            slot_tech=slot_tech,
            ref=ref,
            age_days=age_days,
        )

        not_checked = (
            "employer_hidden_boolean_filters_not_public",
            "judge_budget_queue_position_not_public",
            "external_portfolio_links_not_fetched",
            "actual_recruiter_response_sla_not_observed",
            "actual_employer_ai_folder_not_visible_to_candidate",
        )

        return HH8ReaderReport(
            vacancy_id=vacancy.vacancy_id,
            resume_id=chosen_slot.resume_id,
            resume_title=chosen_slot.title,
            readers=readers,
            reverse_deep_search=rds,
            citation_findings=citation_findings,
            profession_tenure=tenure,
            preview_card=preview,
            push_survival_prob=push_prob,
            pull_survival_prob=pull_prob,
            combined_survival_prob=combined_prob,
            weakest_link=f"#{weakest.reader_id} {weakest.reader_name} ({weakest.status}, {weakest.score:.2f})",
            highest_leverage_actions=actions,
            not_checked=not_checked,
            ai_assistant_audit=ai_audit,
        )

    @staticmethod
    def _audit_employer_ai_assistant(
        *,
        vacancy: Vacancy,
        slot: ResumeSlot,
        profile: CandidateProfile,
        judge_report: JudgeReport,
        rds: ReverseDeepSearchReport,
        preview: PreviewCardAudit,
        vac_all_tech: set[str],
        slot_tech: set[str],
        ref: datetime,
        age_days: float,
    ) -> EmployerAIAssistantAudit:
        slot_facts = profile.facts_for_slot(slot)
        fact_tech: set[str] = set()
        for fact in slot_facts:
            fact_tech.update(
                extract_positive_tech_terms(
                    f"{fact.exact_claim} {fact.personal_role}",
                    PARSER_TECH_TERMS,
                    PARSER_SYNONYM_MAP,
                )
            )
            for sk in fact.skills:
                fact_tech.update(canonicalize_skill_phrase(sk) & PARSER_TECH_TERMS)

        backed: list[str] = []
        unbacked_tags: list[str] = []
        missing: list[str] = []
        for skill in sorted(vac_all_tech):
            if skill in fact_tech:
                backed.append(skill)
            elif skill in slot_tech:
                unbacked_tags.append(skill)
            else:
                missing.append(skill)

        age_hours = round(max(0.0, (ref - slot.updated_at).total_seconds() / 3600.0), 2)
        same_day_bump = age_hours > 24.0
        bump_4h_ready = age_hours >= 4.0

        blockers: list[str] = []
        if judge_report.cutoff_failed:
            blockers.append("CUTOFF_VETO")
        if "MISSING_DESIRED_SALARY" in preview.red_flags:
            blockers.append("MISSING_DESIRED_SALARY")
        if "SALARY_ABOVE_RANGE" in preview.red_flags:
            blockers.append("SALARY_ABOVE_RANGE")
        if "WORK_FORMAT_MISMATCH" in rds.hard_blockers:
            blockers.append("WORK_FORMAT_MISMATCH")
        if age_days > 14.0:
            blockers.append("STALE_RESUME_GT_14D")
        if unbacked_tags:
            blockers.append("UNBACKED_SKILL_TAGS_PRESENT")

        bucket_val = judge_report.bucket.value
        if (
            judge_report.cutoff_failed
            or bucket_val == "SKIP"
            or "WORK_FORMAT_MISMATCH" in rds.hard_blockers
            or (len(vac_all_tech) >= 2 and not backed)
        ):
            folder = "ne_seychas"
            folder_ru = "Не сейчас"
        elif (
            bucket_val == "STRONG_FIT"
            and not unbacked_tags
            and "SALARY_ABOVE_RANGE" not in preview.red_flags
            and age_days <= 14.0
        ):
            folder = "podhodit"
            folder_ru = "Подходит"
        else:
            folder = "mozhno_rassmotret"
            folder_ru = "Можно рассмотреть"

        hints: list[str] = []
        if unbacked_tags:
            hints.append(
                "Навыки "
                + ", ".join(unbacked_tags[:6])
                + " есть только в списке тегов без подтверждения в опыте: ИИ-помощник hh.ru ищет контекст "
                "применения. Если реально использовали их в работе, добавьте подтверждённый факт с действием."
            )
        if same_day_bump:
            hints.append(
                f"Резюме не обновлялось {age_hours:.1f} ч — перед ручным откликом на hh.ru нажмите штатную кнопку "
                "«Поднять в поиске» (бесплатно раз в 4 ч), чтобы не просесть в выдаче свежести."
            )
        if "MISSING_DESIRED_SALARY" in preview.red_flags:
            hints.append(
                "В слоте не указана желаемая зарплата — авторазбор работодателя может отфильтровать анкету по неполным полям."
            )
        if not hints:
            hints.append(
                f"Ожидаемая папка ИИ-помощника работодателя: «{folder_ru}». Ключевые навыки подкреплены фактами опыта."
            )

        return EmployerAIAssistantAudit(
            predicted_folder=folder,
            predicted_folder_ru=folder_ru,
            backed_required_skills=tuple(backed),
            unbacked_skill_tags=tuple(unbacked_tags),
            missing_required_skills=tuple(missing),
            resume_age_hours=age_hours,
            same_day_bump_recommended=same_day_bump,
            bump_window_4h_ready=bump_4h_ready,
            auto_triage_blockers=tuple(blockers),
            action_hints=tuple(hints),
        )

    @staticmethod
    def _estimate_tenure(
        vacancy: Vacancy,
        slot: ResumeSlot,
        profile: CandidateProfile,
        ref: datetime,
    ) -> ProfessionTenureEstimate:
        today = ref.date()
        variants_by_id: dict[str, ExperienceVariant] = {v.variant_id: v for v in profile.experience_variants}
        slot_variants = [variants_by_id[vid] for vid in slot.experience_variant_ids if vid in variants_by_id]

        target_tokens = sorted(
            (set(tokenize_tech(f"{vacancy.title} {vacancy.professional_role}")) - _GENERIC_ROLE_NOISE)
            | (set(tokenize_tech(vacancy.title)) & PARSER_TECH_TERMS)
        )
        target_set = set(target_tokens)

        all_intervals: list[tuple[date, date]] = []
        rel_intervals: list[tuple[date, date]] = []
        own_rel_intervals: list[tuple[date, date]] = []
        non_own_rel_intervals: list[tuple[date, date]] = []
        matched_ids: list[str] = []

        for ev in slot_variants:
            if not ev.start_date:
                continue
            start = _parse_ym_date(ev.start_date, today)
            end = _parse_ym_date(ev.end_date, today)
            all_intervals.append((start, end))
            role_tokens = set(tokenize_tech(ev.role_title))
            if target_set & role_tokens:
                rel_intervals.append((start, end))
                matched_ids.append(ev.variant_id)
                if ev.is_own_project:
                    own_rel_intervals.append((start, end))
                else:
                    non_own_rel_intervals.append((start, end))

        total_months = _merged_months(all_intervals)
        relevant_months = _merged_months(rel_intervals)
        own_months = _merged_months(own_rel_intervals)
        non_own_months = _merged_months(non_own_rel_intervals)
        own_only_risk = relevant_months > 0 and non_own_months == 0 and own_months > 0

        return ProfessionTenureEstimate(
            target_role_tokens=tuple(target_tokens[:8]),
            total_months=total_months,
            relevant_months=relevant_months,
            own_project_months=own_months,
            relevant_years=round(relevant_months / 12.0, 2),
            own_project_only_risk=own_only_risk,
            matched_variant_ids=tuple(matched_ids),
        )

    @staticmethod
    def _audit_preview_card(
        vacancy: Vacancy,
        slot: ResumeSlot,
        profile: CandidateProfile,
        age_days: float,
    ) -> PreviewCardAudit:
        single_role = not has_multi_role_title(slot.title)
        vac_title_tokens = set(tokenize_tech(f"{vacancy.title} {vacancy.professional_role}")) - _GENERIC_ROLE_NOISE
        slot_title_tokens = set(tokenize_tech(slot.title)) - _GENERIC_ROLE_NOISE
        headline_matches = bool(vac_title_tokens & slot_title_tokens)

        salary_aligned = True
        if slot.desired_salary_rub is not None and vacancy.salary is not None and vacancy.salary.currency.upper() in {"RUR", "RUB"}:
            net_to = vacancy.salary.net_to()
            net_from = vacancy.salary.net_from()
            if net_to is not None and slot.desired_salary_rub > net_to * 1.15 or net_to is None and net_from is not None and slot.desired_salary_rub > net_from * 1.5:
                salary_aligned = False

        fresh_42d = age_days <= 42.0
        has_badge = any(vs.source in _VERIFIED_BADGE_SOURCES for vs in profile.verified_skills)

        vac_terms = _infer_vacancy_tech(vacancy)
        for sk in vacancy.key_skills:
            vac_terms.update(canonicalize_skill_phrase(sk))
        top_3_hit = 0
        for sk in slot.key_skills[:3]:
            if canonicalize_skill_phrase(sk) & vac_terms:
                top_3_hit += 1

        score = (
            (0.20 if single_role else 0.0)
            + (0.20 if headline_matches else 0.0)
            + (0.20 if salary_aligned else 0.0)
            + (0.15 if fresh_42d else 0.0)
            + (0.10 if has_badge else 0.0)
            + 0.15 * (top_3_hit / 3.0)
        )

        red_flags: list[str] = []
        if slot.resume_id in find_missing_salary_slot_ids(profile):
            red_flags.append("MISSING_DESIRED_SALARY")
        if not single_role:
            red_flags.append("MULTI_ROLE_HEADER")
        if not headline_matches:
            red_flags.append("HEADLINE_MISMATCH")
        if not salary_aligned:
            red_flags.append("SALARY_ABOVE_RANGE")
        if not fresh_42d:
            red_flags.append("STALE_CARD_GT_42D")
        if not has_badge:
            red_flags.append("NO_VERIFIED_BADGE")
        if top_3_hit < 2:
            red_flags.append("TOP_3_SKILLS_WEAK")

        return PreviewCardAudit(
            headline_single_role=single_role,
            headline_matches_vacancy=headline_matches,
            salary_aligned=salary_aligned,
            fresh_within_42d=fresh_42d,
            has_verified_badge=has_badge,
            top_3_skills_hit=top_3_hit,
            estimated_scan_score=_clamp01(score),
            red_flags=tuple(red_flags),
        )

    @staticmethod
    def _score_antifraud(
        slot: ResumeSlot,
        profile: CandidateProfile,
        tenure: ProfessionTenureEstimate,
    ) -> tuple[float, tuple[str, ...], tuple[str, ...]]:
        score = 0.92
        flags: list[str] = []

        # 1. Конфликт дат в одной компании между ExperienceVariant
        if find_timeline_conflicts(profile):
            score -= 0.25
            flags.append("CROSS_SLOT_TIMELINE_CONFLICT")

        # 1b. Конфликт числовых метрик (LeetCode/Rosalind/etc.) в фактах профиля
        if find_metric_conflicts(profile):
            score -= 0.15
            flags.append("CROSS_SLOT_METRIC_CONFLICT")

        # 2. Общий ExperienceVariant в резюме с разными professional_role (риск кросс-мутации)
        variant_roles: dict[str, set[str]] = defaultdict(set)
        for s in profile.resume_slots:
            rk = s.professional_role.strip().lower()
            for vid in s.experience_variant_ids:
                variant_roles[vid].add(rk)
        if any(len(variant_roles[vid]) > 1 for vid in slot.experience_variant_ids):
            score -= 0.12
            flags.append("SHARED_EXPERIENCE_VARIANT")

        # 3. Несколько открытых резюме разных ролей
        open_roles = {s.professional_role.strip().lower() for s in profile.resume_slots if s.visible_to_all}
        if len(open_roles) > 1:
            score -= 0.20
            flags.append("MULTIPLE_OPEN_DIVERSE_ROLES")

        # 4. Мультиролевой заголовок (единое правило со скобками)
        if has_multi_role_title(slot.title):
            score -= 0.10
            flags.append("MULTI_ROLE_TITLE")

        # 5. Релевантный стаж только из собственного проекта
        if tenure.own_project_only_risk:
            score -= 0.12
            flags.append("OWN_PROJECT_ONLY_EXPERIENCE")

        # 6. Верификация Госуслуг / тестов повышает доверие антифрода
        has_verified = any(vs.source in _VERIFIED_BADGE_SOURCES for vs in profile.verified_skills)
        if profile.gosuslugi_verified or has_verified:
            score += 0.08
        else:
            flags.append("NO_TRUST_VERIFICATION")

        evidence = (
            f"gosuslugi_verified={profile.gosuslugi_verified}",
            f"verified_badges={sum(1 for vs in profile.verified_skills if vs.source in _VERIFIED_BADGE_SOURCES)}",
            f"open_roles={len(open_roles)}",
        )
        return _clamp01(score), tuple(flags), evidence
