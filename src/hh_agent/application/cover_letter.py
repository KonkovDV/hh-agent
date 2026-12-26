"""Генератор сопроводительных писем и 5-ступенчатый Anti-Slop линтер."""

from __future__ import annotations

import inspect
import re

from hh_agent.domain.models import (
    ApplicationDraft,
    ApplicationPolicy,
    CandidateProfile,
    JudgeReport,
    LintResult,
    ResumeSlot,
    Vacancy,
)
from hh_agent.domain.ports import LLMProviderPort

from .claim_verifier import OutputLeakGuard
from .scoring import KNOWN_TECH_TERMS, canonicalize_skill_phrase, tokenize_tech

PLACEHOLDER_RE = re.compile(r"\{[a-zA-Z0-9_]+\}")
PII_LEAK_RE = re.compile(r"\[PII_[A-Z]+_\d+\]")

AI_SLOP_PHRASES: tuple[str, ...] = (
    "с огромным интересом ознакомился",
    "с большим интересом ознакомился",
    "уникальная синергия",
    "динамично развивающаяся компания",
    "динамично развивающейся компании",
    "командный игрок",
    "стрессоустойчивый",
    "буду рад внести вклад",
    "я — идеальный кандидат",
    "я идеальный кандидат",
    "нацелен на результат",
    "в полной мере соответствую всем требованиям",
    "готов покорять новые вершины",
    "с радостью стану частью вашей дружной команды",
)


def _word_ngrams(text: str, n: int = 4) -> set[tuple[str, ...]]:
    words = tokenize_tech(text, drop_stop_words=False)
    if len(words) < n:
        return set()
    return {tuple(words[i : i + n]) for i in range(len(words) - n + 1)}


class AntiSlopLinter:
    """4 проверки качества письма: AI-штампы, 4-gram копипаста JD, Truth Grounding, длина."""

    def __init__(self, policy: ApplicationPolicy) -> None:
        self.policy = policy

    def lint(self, cover_letter: str, vacancy: Vacancy, profile: CandidateProfile) -> LintResult:
        issues: list[str] = []
        lower_letter = cover_letter.lower()

        # 1. AI-штампы
        slop_hits = [phrase for phrase in AI_SLOP_PHRASES if phrase in lower_letter]
        if slop_hits:
            issues.append(f"AI_SLOP_DETECTED: {', '.join(slop_hits)}")

        # 2. Копипаста из текста вакансии по 4-граммам
        letter_ngrams = _word_ngrams(cover_letter, n=4)
        jd_ngrams = _word_ngrams(vacancy.description, n=4)
        overlap_ratio = len(letter_ngrams & jd_ngrams) / len(letter_ngrams) if letter_ngrams else 0.0
        if overlap_ratio > self.policy.max_jd_ngram_overlap:
            issues.append(
                f"JD_COPYPASTE_OVERLAP: {overlap_ratio:.2f} > {self.policy.max_jd_ngram_overlap:.2f}"
            )

        # 3. Truth-Grounding: запрет упоминания отсутствующих в профиле технологий
        cand_tokens: set[str] = set()
        for skill in profile.all_known_skills():
            cand_tokens.update(canonicalize_skill_phrase(skill))
        for fact in profile.evidence_facts:
            cand_tokens.update(tokenize_tech(fact.exact_claim))

        letter_tech_tokens = set(tokenize_tech(cover_letter)) & KNOWN_TECH_TERMS
        ungrounded = sorted(letter_tech_tokens - cand_tokens)
        if ungrounded:
            issues.append(f"UNGROUNDED_SKILLS: {', '.join(ungrounded)}")

        # 4. Длина письма
        char_count = len(cover_letter.strip())
        if char_count < self.policy.cover_letter_min_chars:
            issues.append(f"TOO_SHORT: {char_count} < {self.policy.cover_letter_min_chars}")
        if char_count > self.policy.cover_letter_max_chars:
            issues.append(f"TOO_LONG: {char_count} > {self.policy.cover_letter_max_chars}")

        # 5. Незаполненные шаблонные плейсхолдеры и нераскрытые PII-токены
        placeholder_hits = PLACEHOLDER_RE.findall(cover_letter)
        if placeholder_hits:
            issues.append(f"UNFILLED_PLACEHOLDER: {', '.join(sorted(set(placeholder_hits)))}")
        pii_leaks = PII_LEAK_RE.findall(cover_letter)
        if pii_leaks:
            issues.append(f"PII_TOKEN_LEAK: {', '.join(sorted(set(pii_leaks)))}")

        # 6. Утечка внутренних инструментов, сервисных кодов и чужих URL (Poruchenie/guard.py)
        leak_res = OutputLeakGuard().inspect(cover_letter)
        if not leak_res.clean:
            issues.append(f"OUTPUT_LEAK_DETECTED: {', '.join(leak_res.leaks)}")

        return LintResult(
            passed=len(issues) == 0,
            issues=issues,
            ai_slop_hits=slop_hits,
            jd_overlap_ratio=round(overlap_ratio, 4),
            ungrounded_skills=ungrounded,
            char_count=char_count,
        )


class CoverLetterGenerator:
    """Генерирует адресное письмо на базе JudgeReport и EvidenceFact и прогоняет Anti-Slop линтер."""

    def __init__(self, llm: LLMProviderPort, linter: AntiSlopLinter) -> None:
        self.llm = llm
        self.linter = linter

    def draft(
        self,
        vacancy: Vacancy,
        slot: ResumeSlot,
        judge_report: JudgeReport,
        profile: CandidateProfile,
        *,
        letter_style: str = "direct_tech_bullets",
        osint_hint: str | None = None,
    ) -> ApplicationDraft:
        facts = profile.facts_for_slot(slot)
        cited_ids: list[str] = []
        for ev in judge_report.evaluations:
            if ev.verdict.value in {"yes", "partially"}:
                for fid in ev.cited_fact_ids:
                    if fid not in cited_ids:
                        cited_ids.append(fid)

        extra_kwargs: dict[str, str | None] = {}
        sig = inspect.signature(self.llm.generate_cover_letter)
        if "letter_style" in sig.parameters:
            extra_kwargs["letter_style"] = letter_style
        if "osint_hint" in sig.parameters and osint_hint is not None:
            extra_kwargs["osint_hint"] = osint_hint

        cover_letter = self.llm.generate_cover_letter(
            vacancy, slot, judge_report, facts, profile, **extra_kwargs
        )
        lint_result = self.linter.lint(cover_letter, vacancy, profile)

        return ApplicationDraft(
            vacancy_id=vacancy.vacancy_id,
            resume_id=slot.resume_id,
            cover_letter=cover_letter,
            lint_result=lint_result,
            cited_fact_ids=cited_ids,
            proactive_chat_qa=judge_report.proactive_chat_gaps,
        )
