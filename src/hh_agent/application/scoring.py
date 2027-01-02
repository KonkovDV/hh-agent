"""Тех-токенизация, RU/EN синонимы, Tier 1 гибридный скорер и выбор ResumeSlot."""

from __future__ import annotations

import importlib.resources
import json
import math
import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Final
from weakref import WeakKeyDictionary

from hh_agent.domain.models import CandidateProfile, ResumeSlot, Vacancy, utc_now

from .nlp_guard import (
    detect_ghost_job_signals,
    detect_seniority,
    extract_positive_tech_terms,
    seniority_mismatch_penalty,
)

# Сохраняем C++, C#, F#, CI/CD, RNA-seq, Node.js, .NET, а также русские слова.
TECH_TOKEN_RE = re.compile(
    r"(?:\.[a-zA-Z0-9]+|[a-zA-Z][a-zA-Z0-9+#/.\-]*[a-zA-Z0-9+#]|[a-zA-Z]|[а-яА-ЯёЁ0-9]+(?:-[а-яА-ЯёЁ0-9]+)*)"
)

STOP_WORDS = frozenset(
    {
        "и", "в", "на", "с", "по", "для", "от", "до", "из", "к", "о", "об", "или", "не", "за",
        "что", "как", "так", "же", "при", "под", "без", "над", "то", "это", "мы", "вы", "они",
        "опыт", "работы", "требуется", "обязательно", "желательно", "уверенный", "владение",
        "знание", "понимание", "умение", "разработка", "развитие", "поддержка", "команду",
        "компания", "формат", "лет", "года", "год", "мес", "and", "or", "the", "for", "with",
        "in", "on", "to", "of", "a", "an", "is", "are", "from", "at", "by", "as",
    }
)

def _load_tech_taxonomy() -> tuple[dict[str, frozenset[str]], dict[str, str], frozenset[str]]:
    raw = json.loads(
        importlib.resources.files("hh_agent.data")
        .joinpath("tech_taxonomy.json")
        .read_text(encoding="utf-8")
    )
    domains = {
        str(domain): frozenset(str(term).lower() for term in terms)
        for domain, terms in dict(raw.get("domains", {})).items()
    }
    synonyms = {
        str(k).lower(): str(v).lower()
        for k, v in dict(raw.get("synonyms", {})).items()
    }
    all_terms = frozenset().union(*domains.values()) if domains else frozenset()
    return domains, synonyms, all_terms


TECH_DOMAINS, SYNONYM_MAP, KNOWN_TECH_TERMS = _load_tech_taxonomy()

AGENTIC_SKILL_ALIASES: Final[dict[str, str]] = {
    "mcp": "mcp",
    "model context protocol": "mcp",
    "a2a": "a2a",
    "agent-to-agent": "a2a",
    "agent2agent": "a2a",
    "rag": "rag",
    "retrieval-augmented generation": "rag",
    "retrieval augmented generation": "rag",
    "llm-agents": "llm-agents",
    "llm agents": "llm-agents",
    "ai agents": "llm-agents",
    "ai-agents": "llm-agents",
    "ии-агенты": "llm-agents",
    "агентские системы": "llm-agents",
    "orchestration": "orchestration",
    "agent orchestration": "orchestration",
    "оркестрация агентов": "orchestration",
    "langgraph": "orchestration",
    "crewai": "orchestration",
    "autogen": "orchestration",
}
PARSER_TECH_TERMS: Final[frozenset[str]] = KNOWN_TECH_TERMS | frozenset(AGENTIC_SKILL_ALIASES.values())
PARSER_SYNONYM_MAP: Final[dict[str, str]] = {**SYNONYM_MAP, **AGENTIC_SKILL_ALIASES}



@dataclass(frozen=True)
class TechTaxonomy:
    """Таксономия доменов и терминов для детерминированной проверки применимости судьи."""

    domains: dict[str, frozenset[str]]
    synonyms: dict[str, str]
    all_terms: frozenset[str]

    def domain_terms(self, domain: str) -> frozenset[str]:
        return self.domains.get(domain.strip().lower(), frozenset())

    def infer_domain(self, text: str) -> tuple[str, float, bool]:
        terms = tokenize_tech(text)
        if not terms:
            return "", 0.0, False
        counts = {
            dom: sum(1 for tok in terms if tok in dom_terms)
            for dom, dom_terms in self.domains.items()
        }
        ranked = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
        top_dom, top_hits = ranked[0]
        if top_hits == 0:
            return "", 0.0, False
        second_hits = ranked[1][1] if len(ranked) > 1 else 0
        mixed_flag = top_hits >= 2 and second_hits >= 2 and second_hits >= top_hits - 1
        return top_dom, round(top_hits / max(1, len(terms)), 4), mixed_flag


DEFAULT_TECH_TAXONOMY = TechTaxonomy(TECH_DOMAINS, SYNONYM_MAP, KNOWN_TECH_TERMS)


def reorder_allowed(
    vacancy: Vacancy,
    recognized_criteria: int,
    *,
    t_dom: float = 0.25,
    min_criteria: int = 5,
    taxonomy: TechTaxonomy = DEFAULT_TECH_TAXONOMY,
    domain: str = "",
    mixed_domain_flag: bool = False,
) -> bool:
    """Детерминированно решает, разрешена ли пересортировка судьи для вакансии."""
    text = f"{vacancy.title} {vacancy.description}"
    terms = tokenize_tech(text)
    explicit_dom = domain.strip().lower()
    if explicit_dom:
        target_domain = explicit_dom
        mixed = mixed_domain_flag
    else:
        target_domain, _, inferred_mixed = taxonomy.infer_domain(text)
        mixed = mixed_domain_flag or inferred_mixed
    dom_hits = sum(1 for tok in terms if tok in taxonomy.domain_terms(target_domain))
    confidence = dom_hits / max(1, len(terms))
    return confidence >= t_dom and recognized_criteria >= min_criteria and not mixed


def compute_batch_mixed_domain_flag(
    items: Sequence[tuple[Vacancy, str]],
    *,
    taxonomy: TechTaxonomy = DEFAULT_TECH_TAXONOMY,
    min_active_domains: int = 3,
    dominant_share_threshold: float = 0.50,
) -> bool:
    """Определяет смешанный пакет вакансий по числу доменов и доле крупнейшего домена."""
    if not items:
        return False
    counts: Counter[str] = Counter()
    for vac, explicit_domain in items:
        dom = explicit_domain.strip().lower()
        if not dom:
            inferred, _, _ = taxonomy.infer_domain(f"{vac.title} {vac.description}")
            dom = inferred or "other"
        counts[dom] += 1
    return len(counts) >= min_active_domains and (max(counts.values()) / len(items)) < dominant_share_threshold


def canonicalize_token(raw: str) -> str:
    token = raw.strip().lower().strip(".,;:!?()[]{}\"'«»")
    if not token:
        return ""
    if token in PARSER_SYNONYM_MAP:
        return PARSER_SYNONYM_MAP[token]
    # Поддержка составных слов типа "cwl-пайплайнами"
    if "-" in token and token not in {"rna-seq", "ci-cd", "1c-bitrix"}:
        first = token.split("-", 1)[0]
        if first in PARSER_SYNONYM_MAP:
            return PARSER_SYNONYM_MAP[first]
    return token


def tokenize_tech(text: str, drop_stop_words: bool = True) -> list[str]:
    tokens: list[str] = []
    for match in TECH_TOKEN_RE.findall(text):
        norm = canonicalize_token(match)
        if not norm:
            continue
        if norm.isdigit():
            continue
        if drop_stop_words and norm in STOP_WORDS:
            continue
        if len(norm) == 1 and norm not in {"c", "r"}:
            continue
        tokens.append(norm)
    return tokens


def canonicalize_skill_phrase(skill: str) -> set[str]:
    if skill.strip().lower() in AGENTIC_SKILL_ALIASES:
        return {canonicalize_token(skill)}
    tokens = tokenize_tech(skill, drop_stop_words=True)
    return set(tokens) if tokens else {canonicalize_token(skill)}


@dataclass(frozen=True)
class Tier1Breakdown:
    score: float
    skills_score: float
    text_score: float
    freshness_score: float
    salary_score: float
    location_score: float
    matched_skills: tuple[str, ...]
    contributions: dict[str, float] = field(default_factory=dict)
    seniority_penalty: float = 0.0
    ghost_job_signals: tuple[str, ...] = ()


@dataclass(frozen=True)
class SlotSelection:
    selected_slot: ResumeSlot
    score: float
    candidates: list[dict[str, float | str]]


_PROFILE_TOKENS_CACHE: WeakKeyDictionary[CandidateProfile, tuple[frozenset[str], frozenset[str]]] = WeakKeyDictionary()
_SLOT_TOKENS_CACHE: WeakKeyDictionary[
    CandidateProfile,
    dict[str, tuple[frozenset[str], frozenset[str], frozenset[str]]],
] = WeakKeyDictionary()


def _profile_tokens(profile: CandidateProfile) -> tuple[frozenset[str], frozenset[str]]:
    cached = _PROFILE_TOKENS_CACHE.get(profile)
    if cached is not None:
        return cached
    cand_skill_tokens: set[str] = set()
    for skill in profile.all_known_skills():
        cand_skill_tokens.update(canonicalize_skill_phrase(skill))
    cand_text_tokens: set[str] = set(cand_skill_tokens)
    for fact in profile.evidence_facts:
        cand_text_tokens.update(tokenize_tech(fact.exact_claim))
    for slot in profile.resume_slots:
        cand_text_tokens.update(tokenize_tech(slot.title))
    result = (frozenset(cand_skill_tokens), frozenset(cand_text_tokens))
    _PROFILE_TOKENS_CACHE[profile] = result
    return result


def _slot_tokens_map(profile: CandidateProfile) -> dict[str, tuple[frozenset[str], frozenset[str], frozenset[str]]]:
    cached = _SLOT_TOKENS_CACHE.get(profile)
    if cached is not None:
        return cached
    mapping: dict[str, tuple[frozenset[str], frozenset[str], frozenset[str]]] = {}
    for slot in profile.resume_slots:
        slot_skill_tokens: set[str] = set()
        for skill in slot.key_skills:
            slot_skill_tokens.update(canonicalize_skill_phrase(skill))
        slot_fact_tokens: set[str] = set(slot_skill_tokens)
        for fact in profile.facts_for_slot(slot):
            slot_fact_tokens.update(tokenize_tech(fact.exact_claim))
            for skill in fact.skills:
                slot_fact_tokens.update(canonicalize_skill_phrase(skill))
        slot_title_tokens = frozenset(tokenize_tech(slot.title))
        mapping[slot.resume_id] = (frozenset(slot_skill_tokens), frozenset(slot_fact_tokens), slot_title_tokens)
    _SLOT_TOKENS_CACHE[profile] = mapping
    return mapping


class Tier1HybridScorer:
    """Быстрый локальный гибридный ранкер (точка замены на Cross-Encoder в Phase 2)."""

    def score(
        self,
        vacancy: Vacancy,
        profile: CandidateProfile,
        now: datetime | None = None,
    ) -> Tier1Breakdown:
        ref_now = now or utc_now()

        cand_skill_tokens, cand_text_tokens = _profile_tokens(profile)

        # 1. Покрытие key_skills
        vac_skills = list(vacancy.key_skills)
        matched_skills: list[str] = []
        if vac_skills:
            for skill in vac_skills:
                st = canonicalize_skill_phrase(skill)
                if st and st.issubset(cand_skill_tokens):
                    matched_skills.append(skill)
                elif st and (st & cand_text_tokens) and len(st & cand_text_tokens) / max(1, len(st)) >= 0.5:
                    # Для многословных навыков hh.ru ("Работа с базами данных") засчитываем частичное пересечение >= 50%
                    matched_skills.append(skill)
            skills_score = len(matched_skills) / len(vac_skills)
        else:
            title_tokens = set(tokenize_tech(vacancy.title))
            skills_score = (
                len(title_tokens & cand_skill_tokens) / len(title_tokens)
                if title_tokens
                else 0.0
            )

        # 2. Текстовый мэтч (NegEx + homoglyph-aware положительные тех-термины + заголовок)
        vac_tokens = set(tokenize_tech(f"{vacancy.title} {vacancy.description}"))
        vac_tech_tokens = extract_positive_tech_terms(
            f"{vacancy.title}\n{vacancy.description}", PARSER_TECH_TERMS, PARSER_SYNONYM_MAP
        )
        if vac_tech_tokens:
            tech_recall = len(vac_tech_tokens & cand_text_tokens) / len(vac_tech_tokens)
        else:
            tech_recall = (
                len(vac_tokens & cand_text_tokens) / len(vac_tokens)
                if vac_tokens
                else 0.0
            )

        best_title_overlap = 0.0
        vac_title_tokens = set(tokenize_tech(vacancy.title))
        for slot in profile.resume_slots:
            st = set(tokenize_tech(slot.title))
            if vac_title_tokens and st:
                overlap = len(vac_title_tokens & st) / len(st)
                best_title_overlap = max(best_title_overlap, overlap)

        text_score = min(1.0, 0.70 * tech_recall + 0.30 * best_title_overlap)

        # 3. Свежесть публикации
        age_days = max(0.0, (ref_now - vacancy.published_at).total_seconds() / 86400.0)
        freshness_score = math.exp(-age_days / 14.0)

        # 4. Пересечение зарплаты
        salary_score = self._salary_overlap_score(vacancy, profile)

        # 5. Локация и формат
        vac_fmt = vacancy.work_format.lower()
        if vac_fmt == "remote":
            location_score = 1.0
        elif vacancy.area.strip().lower() == profile.city.strip().lower():
            location_score = 1.0 if vac_fmt == "office" else 0.9
        else:
            location_score = 0.2

        # 6. Штраф за несоответствие грейда и сигналы ghost-job
        vac_level = detect_seniority(vacancy.title, vacancy.description)
        sen_penalty = seniority_mismatch_penalty(vac_level, profile.total_years_experience)
        ghost_signals = tuple(detect_ghost_job_signals(vacancy, ref_now))

        contributions = {
            "skills": round(0.35 * skills_score, 4),
            "text": round(0.25 * text_score, 4),
            "freshness": round(0.15 * freshness_score, 4),
            "salary": round(0.15 * salary_score, 4),
            "location": round(0.10 * location_score, 4),
            "seniority_penalty": round(-sen_penalty, 4),
        }
        raw_total = sum(contributions.values())

        # Защита от прохождения абсолютно чужого стека (PHP/Java/1C/React/Swift) за счёт свежести и зарплаты:
        if skills_score < 0.10 and tech_recall < 0.15 or skills_score == 0.0 and vac_tech_tokens:
            cap_val = 0.28
            if raw_total > cap_val:
                cap_adj = round(cap_val - raw_total, 4)
                contributions["irrelevant_stack_cap"] = cap_adj
                raw_total = sum(contributions.values())

        clamped = round(min(1.0, max(0.0, raw_total)), 4)
        if abs(clamped - raw_total) > 1e-9:
            contributions["clamp"] = round(clamped - raw_total, 4)

        return Tier1Breakdown(
            score=clamped,
            skills_score=round(skills_score, 4),
            text_score=round(text_score, 4),
            freshness_score=round(freshness_score, 4),
            salary_score=round(salary_score, 4),
            location_score=round(location_score, 4),
            matched_skills=tuple(matched_skills),
            contributions=contributions,
            seniority_penalty=round(sen_penalty, 4),
            ghost_job_signals=ghost_signals,
        )

    @staticmethod
    def _salary_overlap_score(vacancy: Vacancy, profile: CandidateProfile) -> float:
        if vacancy.salary is None or vacancy.salary.currency.upper() not in {"RUR", "RUB"}:
            return 0.75
        desired_values = [s.desired_salary_rub for s in profile.resume_slots if s.desired_salary_rub]
        target = min(desired_values) if desired_values else 160_000
        net_to = vacancy.salary.net_to()
        net_from = vacancy.salary.net_from()
        if net_to is not None and net_to >= target:
            return 1.0
        if net_to is None and net_from is not None:
            return 1.0 if net_from >= target * 0.85 else 0.6
        if net_to is not None:
            return max(0.0, min(1.0, net_to / max(1, target)))
        return 0.75


class ResumeSlotSelector:
    """Выбирает наиболее сфокусированное резюме Единого профиля (с учётом dilution_penalty)."""

    def __init__(self, dilution_penalty_weight: float = 0.20) -> None:
        self.dilution_penalty_weight = dilution_penalty_weight

    def select(
        self,
        vacancy: Vacancy,
        profile: CandidateProfile,
        now: datetime | None = None,
    ) -> SlotSelection:
        if not profile.resume_slots:
            raise ValueError("У кандидата нет ни одного ResumeSlot в Едином профиле")

        ref_now = now or utc_now()
        vac_context_tokens = set(tokenize_tech(f"{vacancy.title} {vacancy.description}"))
        for skill in vacancy.key_skills:
            vac_context_tokens.update(canonicalize_skill_phrase(skill))

        vac_title_tokens = set(tokenize_tech(vacancy.title))
        vac_role = vacancy.professional_role.strip().lower()

        candidates: list[dict[str, float | str]] = []
        best_slot = profile.resume_slots[0]
        best_score = -10.0

        slot_tokens = _slot_tokens_map(profile)
        for slot in profile.resume_slots:
            slot_skill_tokens, slot_fact_tokens, slot_title_tokens = slot_tokens[slot.resume_id]

            # Покрытие контекста вакансии именно этим слотом
            vac_tech = vac_context_tokens & PARSER_TECH_TERMS
            if vac_tech:
                relevance = len(vac_tech & slot_fact_tokens) / len(vac_tech)
            else:
                relevance = (
                    len(vac_context_tokens & slot_fact_tokens) / len(vac_context_tokens)
                    if vac_context_tokens
                    else 0.0
                )

            # Штраф за размытие профиля (ML-сортировка откликов hh.ru)
            slot_tech_skills = slot_skill_tokens & PARSER_TECH_TERMS
            if slot_tech_skills:
                irrelevant = slot_tech_skills - vac_context_tokens
                dilution_ratio = len(irrelevant) / len(slot_tech_skills)
            else:
                dilution_ratio = 0.0

            role_bonus = 0.12 if vac_role and slot.professional_role.strip().lower() == vac_role else 0.0

            # slot_title_tokens precomputed via _slot_tokens_map(profile)
            title_bonus = (
                0.15 * (len(vac_title_tokens & slot_title_tokens) / len(slot_title_tokens))
                if vac_title_tokens and slot_title_tokens
                else 0.0
            )

            age_days = max(0.0, (ref_now - slot.updated_at).total_seconds() / 86400.0)
            freshness_bonus = 0.05 if age_days <= 42.0 else 0.0

            score = (
                relevance
                - self.dilution_penalty_weight * dilution_ratio
                + role_bonus
                + title_bonus
                + freshness_bonus
            )
            candidates.append(
                {
                    "resume_id": slot.resume_id,
                    "title": slot.title,
                    "score": round(score, 4),
                    "relevance": round(relevance, 4),
                    "dilution_ratio": round(dilution_ratio, 4),
                    "role_bonus": round(role_bonus, 4),
                }
            )
            if score > best_score:
                best_score = score
                best_slot = slot

        candidates.sort(key=lambda c: float(c["score"]), reverse=True)
        return SlotSelection(
            selected_slot=best_slot,
            score=round(best_score, 4),
            candidates=candidates,
        )
