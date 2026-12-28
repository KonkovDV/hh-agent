"""Единый 1-проходный движок Express: полный анализ вакансии, ATS и письмо за 1 вызов."""

from __future__ import annotations

import dataclasses
import time
from datetime import datetime
from typing import Any

from hh_agent.domain.models import (
    ApplicationPolicy,
    ApplicationState,
    CandidateProfile,
    FitBucket,
    ResumeSlot,
    Vacancy,
    utc_now,
)
from hh_agent.domain.ports import LLMProviderPort

from .cover_letter import AntiSlopLinter, CoverLetterGenerator
from .employer_osint import detect_ai_inflated_vacancy
from .filters import Tier0Filter
from .hh_engine_twin import HH8ReaderDigitalTwin
from .local_heuristics import LocalHeuristicLLMProvider
from .mirror_judge import MirrorHHJudge, audit_judge_quote_grounding
from .radar_tools import VacancyRedFlagDetector
from .resume_adapter import ZeroFabricationResumeAdapter, compute_keyword_gap_diff
from .scoring import ResumeSlotSelector, Tier1HybridScorer


def analyze_vacancy_express(
    vacancy: Vacancy,
    profile: CandidateProfile,
    *,
    policy: ApplicationPolicy | None = None,
    slot: ResumeSlot | None = None,
    llm: LLMProviderPort | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Выполняет весь 7-этапный разбор за 1 проход без дублирования MirrorHHJudge и SlotSelector.

    Экономит время вычислений и сокращает число обращений ИИ-агентов (Antigravity / Codex / UI) в ~5 раз.
    """
    t0 = time.perf_counter()
    eff_policy = policy or ApplicationPolicy()
    eff_llm = llm or LocalHeuristicLLMProvider()
    ref = now or utc_now()

    # 1. Tier 0 быстрая фильтрация
    tier0 = Tier0Filter(eff_policy).evaluate(vacancy, profile)

    # 2. Единократный выбор слота и Tier 1 скоринг
    selector = ResumeSlotSelector(eff_policy.dilution_penalty_weight)
    chosen_slot = slot if slot is not None else selector.select(vacancy, profile, now=ref).selected_slot
    t1 = Tier1HybridScorer().score(vacancy, profile, now=ref)

    # 3. Единократный MirrorHHJudge (переиспользуется в Digital Twin и CoverLetterGenerator!)
    judge_report = MirrorHHJudge(eff_llm, eff_policy).evaluate(vacancy, chosen_slot, profile)
    quote_audit = audit_judge_quote_grounding(judge_report)

    # 4. Цифровой двойник 8 читателей + 3-папочный аудит ИИ-помощника (без повторного вызова судьи)
    twin_summary: dict[str, Any] | None = None
    ai_audit_dict: dict[str, Any] | None = None
    if judge_report.deterministic_score is not None:
        twin_report = HH8ReaderDigitalTwin(eff_policy, llm=eff_llm).evaluate(
            vacancy,
            profile,
            slot=chosen_slot,
            judge_report=judge_report,
            now=ref,
        )
        ai_audit_dict = (
            dataclasses.asdict(twin_report.ai_assistant_audit)
            if twin_report.ai_assistant_audit is not None
            else None
        )
        twin_summary = {
            "push_survival_prob": twin_report.push_survival_prob,
            "pull_survival_prob": twin_report.pull_survival_prob,
            "combined_survival_prob": twin_report.combined_survival_prob,
            "weakest_link": twin_report.weakest_link,
            "top_leverage": (
                dataclasses.asdict(twin_report.highest_leverage_actions[0])
                if twin_report.highest_leverage_actions
                else None
            ),
        }

    # 5. Красные флаги + детектор «ИИ-раздутой» вакансии + 3-корзинный Keyword Gap Diff
    red_flags = VacancyRedFlagDetector().analyze(vacancy)
    ai_jd = detect_ai_inflated_vacancy(vacancy)
    gap_diff = compute_keyword_gap_diff(vacancy, profile, slot=chosen_slot, now=ref)

    # 6. Zero-Fabrication адаптация резюме (ATS /10) + черновик письма на фактах
    ats_pkg = ZeroFabricationResumeAdapter().adapt(vacancy, profile, slot=chosen_slot)
    draft = CoverLetterGenerator(eff_llm, AntiSlopLinter(eff_policy)).draft(
        vacancy,
        chosen_slot,
        judge_report,
        profile,
    )

    # 7. Единый понятный вердикт и 3 простых следующих шага для человека
    if not tier0.passed:
        verdict = "HARD_FILTERED"
        verdict_ru = "Отсеяно базовым фильтром"
    elif judge_report.cutoff_failed or judge_report.bucket is FitBucket.SKIP:
        verdict = "SKIP_OR_LOW_FIT"
        verdict_ru = "Низкое совпадение — лучше пропустить"
    elif judge_report.bucket is FitBucket.REVIEW:
        verdict = "NEEDS_CLARIFICATION"
        verdict_ru = "Нужно уточнить требования или профиль"
    elif judge_report.bucket is FitBucket.STRONG_FIT:
        verdict = "APPLY_STRONG"
        verdict_ru = "Высокое совпадение — рекомендуется откликнуться"
    else:
        verdict = "APPLY_CONSIDER"
        verdict_ru = "Среднее совпадение — проверьте пробелы перед откликом"

    next_steps: list[str] = []
    if not tier0.passed:
        next_steps.append(f"Проверьте причину фильтра: {tier0.reason}.")
    if ai_audit_dict and ai_audit_dict.get("same_day_bump_recommended"):
        next_steps.append("Перед ручным откликом нажмите «Поднять в поиске» на hh.ru (резюме старше 24 ч).")
    if ai_audit_dict and ai_audit_dict.get("unbacked_skill_tags"):
        tags = ", ".join(ai_audit_dict["unbacked_skill_tags"][:4])
        next_steps.append(f"Подкрепите навыки ({tags}) конкретными фактами в опыте, если реально их применяли.")
    if draft.lint_result.passed and draft.cited_fact_ids:
        next_steps.append(
            f"Проверьте готовое письмо (опирается на {len(draft.cited_fact_ids)} факт(а)), скачайте DOCX и отправьте отклик."
        )
    else:
        next_steps.append("Дополните релевантные факты в профиле, чтобы собрать фактологическое письмо без штампов.")

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    return {
        "vacancy_id": vacancy.vacancy_id,
        "title": vacancy.title,
        "employer_name": vacancy.employer_name,
        "selected_resume_id": chosen_slot.resume_id,
        "selected_resume_title": chosen_slot.title,
        "verdict": verdict,
        "verdict_ru": verdict_ru,
        "tier0": {
            "passed": tier0.passed,
            "reason": tier0.reason,
            "reasons": [tier0.reason] if not tier0.passed and tier0.reason else [],
            "target_state": tier0.target_state.value if tier0.target_state is not None else None,
            "requires_human": tier0.target_state is ApplicationState.PAUSED_HUMAN_ACTION,
        },
        "scores": {
            "tier1": t1.score,
            "judge": judge_report.deterministic_score,
            "judge_bucket": judge_report.bucket.value,
            "cutoff_failed": judge_report.cutoff_failed,
            "ats_score_10": ats_pkg.ats_score.total_score_10,
            "truth_grounded": ats_pkg.truth_grounded,
        },
        "quote_audit": quote_audit,
        "ai_assistant_audit": ai_audit_dict,
        "twin_summary": twin_summary,
        "red_flags": {
            "risk_level": red_flags.risk_level,
            "risk_score": red_flags.risk_score,
            "findings": [dataclasses.asdict(f) for f in red_flags.findings],
            "ai_inflated_jd": ai_jd,
        },
        "keyword_gap_diff": gap_diff,
        "cover_letter": {
            "text": draft.cover_letter,
            "lint_passed": draft.lint_result.passed,
            "lint_issues": list(draft.lint_result.issues),
            "cited_fact_ids": list(draft.cited_fact_ids),
        },
        "next_steps": next_steps[:3],
        "elapsed_ms": elapsed_ms,
    }
