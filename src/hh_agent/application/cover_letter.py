"""Сопроводительное письмо из цитат выбранного резюме и проверка перед одобрением."""

from __future__ import annotations

import re
from collections import Counter

from hh_agent.domain.letter import render_letter
from hh_agent.domain.models import (
    ApplicationDraft,
    ApplicationPolicy,
    CandidateProfile,
    EvidenceFact,
    JudgeReport,
    LetterEvidence,
    LintResult,
    ResumeSlot,
    Vacancy,
    Verdict,
)
from hh_agent.domain.ports import LLMProviderPort

from .claim_verifier import OutputLeakGuard
from .scoring import PARSER_TECH_TERMS, canonicalize_skill_phrase, tokenize_tech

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
    "готов внести значительный вклад",
    "я — идеальный кандидат",
    "я идеальный кандидат",
    "идеально подхожу под ваши требования",
    "нацелен на результат",
    "в полной мере соответствую всем требованиям",
    "готов покорять новые вершины",
    "с радостью стану частью вашей дружной команды",
    "богатый опыт работы",
    "уверен, что мой опыт",
    "уверена, что мой опыт",
    "вдохновляет ваша миссия",
    "быстро обучаюсь и легко адаптируюсь",
    "надеюсь на плодотворное сотрудничество",
)


def _word_ngrams(text: str, n: int = 4) -> set[tuple[str, ...]]:
    words = tokenize_tech(text, drop_stop_words=False)
    if len(words) < n:
        return set()
    return {tuple(words[i : i + n]) for i in range(len(words) - n + 1)}


class AntiSlopLinter:
    """Проверяет стиль, заимствования, навыки, длину и служебные вставки."""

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
            cand_tokens.update(tokenize_tech(f"{fact.exact_claim} {fact.personal_role}"))

        letter_tech_tokens = set(tokenize_tech(cover_letter)) & PARSER_TECH_TERMS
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

        # 6. Утечка внутренних инструментов, сервисных кодов и чужих URL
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


def _select_evidence(
    report: JudgeReport, facts: list[EvidenceFact], limit: int
) -> tuple[LetterEvidence, ...]:
    """Берём полную формулировку вместе с оговорками. У одного примера может быть несколько требований."""
    sources = {f.fact_id: f for f in facts if f.category not in {"conditions", "education"}}
    criteria: dict[str, list[str]] = {}
    for ev in report.evaluations:
        quote = " ".join(ev.verbatim_quote.casefold().split())
        if ev.verdict != Verdict.YES or not quote:
            continue
        for fid in ev.cited_fact_ids:
            fact = sources.get(fid)
            if not fact or quote not in " ".join(fact.exact_claim.casefold().split()):
                continue
            matches = criteria.setdefault(fid, [])
            if ev.criterion_text not in matches:
                matches.append(ev.criterion_text)

    return tuple(
        LetterEvidence(fid, sources[fid].exact_claim, sources[fid].personal_role,
                       sources[fid].verification_status.value, tuple(matches))
        for fid, matches in list(criteria.items())[:limit]
    )


def _compose(
    vacancy: Vacancy,
    slot: ResumeSlot,
    report: JudgeReport,
    facts: list[EvidenceFact],
    profile: CandidateProfile,
    style: str,
) -> tuple[str, tuple[LetterEvidence, ...]]:
    if report.vacancy_id != vacancy.vacancy_id or report.resume_id != slot.resume_id:
        raise ValueError("Разбор относится к другой вакансии или версии резюме.")
    counts = Counter(f.fact_id for f in profile.evidence_facts)
    allowed = {fact.fact_id: fact for fact in profile.facts_for_slot(slot)}
    usable = [f for f in facts if allowed.get(f.fact_id) == f and f.fact_id.strip() and counts[f.fact_id] == 1]
    limit = {"concise_star": 1, "osint_problem_fit": 2}.get(style, 3)
    evidence = _select_evidence(report, usable, limit)
    return render_letter(vacancy, profile, evidence, style), evidence


def generate_cover_letter(
    vacancy: Vacancy,
    slot: ResumeSlot,
    judge_report: JudgeReport,
    facts: list[EvidenceFact],
    profile: CandidateProfile,
    letter_style: str = "direct_tech_bullets",
    osint_hint: str | None = None,
) -> str:
    """Совместимость с прямым вызовом провайдера. Предположения о компании в письмо не попадают."""
    return _compose(vacancy, slot, judge_report, facts, profile, letter_style)[0]


class CoverLetterGenerator:
    """Оценки модели используются только для выбора цитат. Текст собирается локально."""

    def __init__(self, llm: LLMProviderPort, linter: AntiSlopLinter) -> None:
        # Первый аргумент оставлен для клиентов предыдущих версий.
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
        selected_fact_ids: frozenset[str] | None = None,
    ) -> ApplicationDraft:
        facts = profile.facts_for_slot(slot)
        if selected_fact_ids is not None:
            facts = [fact for fact in facts if fact.fact_id in selected_fact_ids]
        cover_letter, evidence = _compose(vacancy, slot, judge_report, facts, profile, letter_style)
        if selected_fact_ids is not None and {item.fact_id for item in evidence} != selected_fact_ids:
            raise ValueError("Не все выбранные примеры подходят. Сверьте их с текущим разбором.")
        lint_result = self.linter.lint(cover_letter, vacancy, profile)
        if not evidence:
            lint_result.issues.append("NO_LETTER_EVIDENCE")
            lint_result.passed = False
        return ApplicationDraft(
            vacancy_id=vacancy.vacancy_id,
            resume_id=slot.resume_id,
            cover_letter=cover_letter,
            lint_result=lint_result,
            cited_fact_ids=[item.fact_id for item in evidence],
            proactive_chat_qa=judge_report.proactive_chat_gaps,
            evidence=evidence,
            letter_style=letter_style,
        )
