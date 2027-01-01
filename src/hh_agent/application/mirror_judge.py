"""MirrorHHJudge: зеркальный LLM-судья (10 рубрик hh.ru, детерминированный скор, cutoff-вето)."""

from __future__ import annotations

import re

from hh_agent.domain.models import (
    ApplicationPolicy,
    CandidateProfile,
    CriterionEvaluation,
    EvidenceFact,
    FitBucket,
    JudgeReport,
    ResumeSlot,
    Vacancy,
    Verdict,
    VerificationLevel,
)
from hh_agent.domain.ports import LLMProviderPort

from .calibration import IsotonicCalibrator
from .nlp_guard import quote_names_criterion
from .qualifications import check_qualification
from .scoring import PARSER_SYNONYM_MAP, PARSER_TECH_TERMS

VERIFIED_LEVELS = frozenset(
    {
        VerificationLevel.ETK_VERIFIED,
        VerificationLevel.GOSUSLUGI_SKILL,
        VerificationLevel.HH_TEST,
    }
)

VERDICT_POINTS: dict[Verdict, float] = {
    Verdict.YES: 1.0,
    Verdict.PARTIALLY: 0.45,
    Verdict.NO: 0.0,
    Verdict.UNKNOWN: 0.0,
}

WEAK_VERB_RE = re.compile(
    r"\b(участвовал[аи]?|помогал[аи]?|знаком[аы]?|присутствовал[аи]?|наблюдал[аи]?)\b",
    re.IGNORECASE,
)
STRONG_VERB_RE = re.compile(
    r"\b(спроектировал|запустил|написал|настроил|собрал|внедрил|оптимизировал|разработал|организовал|реализовал|создал)\b",
    re.IGNORECASE,
)


def compute_deterministic_score(evaluations: list[CriterionEvaluation]) -> tuple[float | None, float | None, bool]:
    """Считает скор строго в коде (не доверяет математике LLM).

    Возвращает (deterministic_score, mandatory_pass_ratio, cutoff_failed).
    """
    if not evaluations:
        return None, None, False

    total_weight = 0.0
    earned_weight = 0.0
    mandatory_total = 0
    mandatory_passed = 0.0
    cutoff_failed = False

    for ev in evaluations:
        weight = 2.0 if ev.is_mandatory else 1.0
        total_weight += weight
        earned_weight += weight * VERDICT_POINTS[ev.verdict]

        if ev.is_mandatory:
            mandatory_total += 1
            if ev.verdict == Verdict.YES:
                mandatory_passed += 1.0
            elif ev.verdict == Verdict.PARTIALLY:
                mandatory_passed += 0.5
            if ev.is_cutoff and ev.verdict == Verdict.NO:
                cutoff_failed = True

    if not cutoff_failed and any(e.is_mandatory and e.is_cutoff and e.verdict is Verdict.UNKNOWN for e in evaluations):
        return None, None, False
    score = earned_weight / total_weight if total_weight > 0 else 0.0
    mandatory_ratio = mandatory_passed / mandatory_total if mandatory_total > 0 else 1.0
    return round(score, 4), round(mandatory_ratio, 4), cutoff_failed


def _trim_to_words(text: str, max_words: int = 50) -> str:
    words = text.split()
    if len(words) <= max_words:
        return " ".join(words)
    return " ".join(words[: max_words - 1]) + "…"


def audit_judge_quote_grounding(report: JudgeReport) -> dict[str, int | float | bool]:
    """Сводка верификации дословных цитат LLM-судьи (Habr 2025/2026: защита от галлюцинаций дешёвых LLM)."""
    total = len(report.evaluations)
    positive = sum(1 for ev in report.evaluations if ev.verdict in {Verdict.YES, Verdict.PARTIALLY})
    rejected = report.ungrounded_quotes_rejected
    denom = positive + rejected
    pass_rate = round(positive / denom, 4) if denom > 0 else 1.0
    return {
        "total_criteria": total,
        "positive_verdicts": positive,
        "ungrounded_quotes_rejected": rejected,
        "hallucination_detected": rejected > 0,
        "grounding_pass_rate": pass_rate,
    }


class MirrorHHJudge:
    """Моделирует нейроразбор откликов hh.ru и проводит самоаудит по рубрикам LLM-судьи."""

    def __init__(
        self,
        llm: LLMProviderPort,
        policy: ApplicationPolicy,
        calibrator: IsotonicCalibrator | None = None,
    ) -> None:
        self.llm = llm
        self.policy = policy
        self.calibrator = calibrator

    def evaluate(
        self,
        vacancy: Vacancy,
        slot: ResumeSlot,
        profile: CandidateProfile,
    ) -> JudgeReport:
        # Position-Bias Mitigation (ArXiv 2025-2026 LLM-as-a-judge): канонический порядок критериев
        requirements = sorted(
            self.llm.extract_requirements(vacancy),
            key=lambda r: (not r.is_mandatory, not r.is_cutoff, r.criterion_id),
        )
        facts = profile.facts_for_slot(slot)
        fact_map: dict[str, EvidenceFact] = {f.fact_id: f for f in facts}
        all_fact_map: dict[str, EvidenceFact] = {f.fact_id: f for f in profile.evidence_facts}

        evaluations: list[CriterionEvaluation] = []
        rubric_warnings: list[str] = []
        proactive_chat_gaps: list[dict[str, str]] = []
        ungrounded_quotes_rejected = 0

        for req in requirements:
            ev = check_qualification(req, facts, slot, profile)
            if ev is None:
                ev = self.llm.evaluate_criterion(req, facts, slot, profile)
            ev.vacancy_quote = req.vacancy_quote
            flags = list(ev.rubric_flags)

            # Для качественных требований нужны идентификатор и цитата из одной записи.
            if req.min_years is None and ev.verdict in {Verdict.YES, Verdict.PARTIALLY}:
                if not ev.cited_fact_ids or not ev.verbatim_quote.strip():
                    flags.append("PRECISION_UNGROUNDED_QUOTE")
                    ungrounded_quotes_rejected += 1
                    ev.verdict = Verdict.NO
                    ev.verbatim_quote = ""
                    ev.reasoning = f"{ev.reasoning} [аудит precision: снято без цитаты]".strip()
                else:
                    quote_norm = " ".join(ev.verbatim_quote.lower().split())
                    matching = [
                        all_fact_map[fid] for fid in ev.cited_fact_ids
                        if fid in all_fact_map and quote_norm in " ".join(all_fact_map[fid].exact_claim.lower().split())
                    ]
                    ev.cited_fact_ids = tuple(f.fact_id for f in matching)
                    if not matching:
                        flags.append("PRECISION_UNGROUNDED_QUOTE")
                        ungrounded_quotes_rejected += 1
                        ev.verdict = Verdict.NO
                        ev.verbatim_quote = ""
                        ev.reasoning = f"{ev.reasoning} [аудит precision: цитата не найдена дословно]".strip()
                    elif req.required_skills and (
                        not quote_names_criterion(req.required_skills, ev.verbatim_quote, PARSER_TECH_TERMS, PARSER_SYNONYM_MAP)
                        or any(
                            fact.exact_claim != ev.verbatim_quote and not quote_names_criterion(
                                req.required_skills, fact.exact_claim, PARSER_TECH_TERMS, PARSER_SYNONYM_MAP,
                                max_quote_chars=len(fact.exact_claim),
                            )
                            for fact in matching
                        )
                    ):
                        # Короткая цитата могла потерять отрицание, например «не работал с ...».
                        flags.append("LLM01_QUOTE_DOES_NOT_NAME_SKILL")
                        ungrounded_quotes_rejected += 1
                        ev.verdict = Verdict.NO
                        ev.verbatim_quote = ""
                        ev.reasoning = f"{ev.reasoning} [аудит LLM01: цитата не называет требуемый навык]".strip()

            if ev.verdict in {Verdict.NO, Verdict.UNKNOWN}:
                ev.cited_fact_ids = ()
                ev.verbatim_quote = ""

            # 2. Рубрика CLASSIFICATION: слабые глаголы без сильного глагола действия
            if ev.verdict == Verdict.YES and ev.verbatim_quote:
                has_weak = bool(WEAK_VERB_RE.search(ev.verbatim_quote))
                has_strong = bool(STRONG_VERB_RE.search(ev.verbatim_quote))
                if has_weak and not has_strong:
                    flags.append("CLASSIFICATION_WEAK_VERB")

            # 3. Рубрика ATTRIBUTION: проверка указания личной роли
            if ev.verdict in {Verdict.YES, Verdict.PARTIALLY} and ev.cited_fact_ids:
                for fid in ev.cited_fact_ids:
                    fact = fact_map.get(fid) or all_fact_map.get(fid)
                    if fact and not fact.personal_role.strip():
                        flags.append("ATTRIBUTION_MISSING_ROLE")
                        break

            # 4. Рубрика LOGIC: составной AND-критерий обязан покрывать все подчасти
            if req.is_compound and req.sub_parts and ev.verdict == Verdict.YES:
                combined_claim = " ".join(
                    fact_map[fid].exact_claim.lower()
                    for fid in ev.cited_fact_ids
                    if fid in fact_map
                )
                missing_parts = [p for p in req.sub_parts if p.lower() not in combined_claim]
                if missing_parts:
                    flags.append("LOGIC_PARTIAL_COMPOUND")
                    ev.verdict = Verdict.PARTIALLY
                    ev.reasoning = (
                        f"{ev.reasoning} [аудит logic: не закрыты части {', '.join(missing_parts)}]"
                    ).strip()

            # 5. Рубрика CUTOFF: явная пометка при провале обязательного порога
            if req.is_mandatory and req.is_cutoff and ev.verdict == Verdict.NO:
                flags.append("CUTOFF_VETO")

            ev.rubric_flags = tuple(dict.fromkeys(flags))
            for flag in ev.rubric_flags:
                rubric_warnings.append(f"{req.criterion_id}: {flag}")

            if ev.verdict in {Verdict.PARTIALLY, Verdict.UNKNOWN}:
                proactive_chat_gaps.append(
                    {
                        "criterion_id": req.criterion_id,
                        "criterion_text": req.text,
                        "likely_question": ev.reasoning if ev.verdict is Verdict.UNKNOWN else f"Какой у вас опыт по требованию «{req.text}»?",
                        "suggested_fact_ids": ", ".join(ev.cited_fact_ids),
                    }
                )

            evaluations.append(ev)

        score, mandatory_ratio, cutoff_failed = compute_deterministic_score(evaluations)

        if score is None or mandatory_ratio is None:
            reason = "NO_CRITERIA" if not evaluations else "QUALIFICATION_UNKNOWN"
            summary = ("Не удалось выделить требования. Проверьте описание вакансии."
                       if not evaluations else "Для проверки обязательных требований нужно уточнить резюме.")
            return JudgeReport(
                vacancy_id=vacancy.vacancy_id, resume_id=slot.resume_id, evaluations=evaluations,
                deterministic_score=None, mandatory_pass_ratio=None, cutoff_failed=False, bucket=FitBucket.REVIEW,
                rubric_warnings=rubric_warnings, summary_50_words=summary, proactive_chat_gaps=proactive_chat_gaps,
                not_checked=[reason],
                ungrounded_quotes_rejected=ungrounded_quotes_rejected,
            )

        # ADR 0003 (KonkovDV/fsp-talent): подтверждённые навыки (ЭТК/Госуслуги/hh_test) только поднимают (<= +0.03), не штрафуют
        yes_facts = [
            fact_map[fid]
            for ev in evaluations
            if ev.verdict == Verdict.YES
            for fid in ev.cited_fact_ids
            if fid in fact_map
        ]
        verification_lift = 0.0
        if yes_facts and not cutoff_failed:
            verified_count = sum(1 for f in yes_facts if f.verification_status in VERIFIED_LEVELS)
            verification_lift = round(0.03 * (verified_count / len(yes_facts)), 4)
            score = round(min(1.0, score + verification_lift), 4)

        # Паттерн NotChecked (KonkovDV/Provero): явно перечисляем то, что система НЕ могла проверить
        not_checked: list[str] = [
            "employer_neuro_screening_status_not_public",
            "external_portfolio_links_not_fetched",
        ]
        if vacancy.salary is None:
            not_checked.append("salary_not_specified")
        elif vacancy.salary.currency.upper() not in {"RUR", "RUB"}:
            not_checked.append(f"non_rub_currency_not_converted:{vacancy.salary.currency.upper()}")
        if vacancy.response_url:
            not_checked.append("external_portal_form_fields_not_inspected")

        if cutoff_failed:
            bucket = FitBucket.SKIP
        elif score >= self.policy.strong_fit_threshold and mandatory_ratio >= 0.70:
            bucket = FitBucket.STRONG_FIT
        elif score >= self.policy.consider_threshold:
            bucket = FitBucket.CONSIDER
        else:
            bucket = FitBucket.SKIP

        yes_count = sum(1 for e in evaluations if e.verdict == Verdict.YES)
        part_count = sum(1 for e in evaluations if e.verdict == Verdict.PARTIALLY)
        no_count = sum(1 for e in evaluations if e.verdict == Verdict.NO)
        raw_summary = (
            f"Резюме {slot.title}: итоговый балл {score:.2f} ({bucket.value}). "
            f"Критерии: да={yes_count}, частично={part_count}, нет={no_count}, "
            f"нет сведений={len(evaluations) - yes_count - part_count - no_count}. "
            f"{'Сработало жёсткое cutoff-вето. ' if cutoff_failed else ''}"
            f"Обязательных закрыто на {mandatory_ratio * 100:.0f}%. "
            f"Предупреждений рубрик: {len(rubric_warnings)}."
        )
        summary_50_words = _trim_to_words(raw_summary, max_words=50)

        calibrated_prob: float | None = None
        abstain = False
        if self.calibrator is not None and self.calibrator.is_fitted:
            calibrated_prob = self.calibrator.predict_proba(score)
            abstain = self.calibrator.should_abstain(calibrated_prob)

        return JudgeReport(
            vacancy_id=vacancy.vacancy_id,
            resume_id=slot.resume_id,
            evaluations=evaluations,
            deterministic_score=score,
            mandatory_pass_ratio=mandatory_ratio,
            cutoff_failed=cutoff_failed,
            bucket=bucket,
            rubric_warnings=rubric_warnings,
            summary_50_words=summary_50_words,
            proactive_chat_gaps=proactive_chat_gaps,
            not_checked=not_checked,
            verification_lift=verification_lift,
            calibrated_invite_prob=calibrated_prob,
            abstain_borderline=abstain,
            ungrounded_quotes_rejected=ungrounded_quotes_rejected,
        )
