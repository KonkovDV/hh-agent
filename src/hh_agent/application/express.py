"""Локальный разбор вакансии без записи карточки или отправки отклика."""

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
from hh_agent.domain.salary_tax import normalize_salary_to_rub

from .cover_letter import AntiSlopLinter, CoverLetterGenerator
from .draft_review import draft_rejection_reason
from .employer_osint import detect_ai_inflated_vacancy
from .evidence_weighted import compute_weighted_skill_coverage
from .fact_coach import audit_fact_ledger_star_car
from .filters import Tier0Filter
from .hh_engine_twin import HH8ReaderDigitalTwin
from .local_heuristics import LocalHeuristicLLMProvider
from .mirror_judge import MirrorHHJudge, audit_judge_quote_grounding
from .radar_tools import VacancyRedFlagDetector
from .resume_adapter import ZeroFabricationResumeAdapter, compute_keyword_gap_diff
from .scoring import ResumeSlotSelector, Tier1HybridScorer

_FILTER_GUIDANCE = {
    "ARCHIVED": "Объявление в архиве. Проверьте, есть ли у работодателя открытая вакансия.",
    "BLACKLISTED_EMPLOYER": "Работодатель в вашем списке исключений.",
    "EXCLUDE_REGEX": "В описании найдено исключение из ваших настроек поиска.",
    "INCLUDE_REGEX_MISS": "В описании нет обязательного для поиска выражения.",
    "SALARY_BELOW_MIN": "Верхняя граница зарплаты ниже вашего минимума.",
    "WORK_FORMAT_DISALLOWED": "Формат работы не входит в выбранные вами варианты.",
    "CITY_MISMATCH": "Для работы в офисе или гибридного графика нужен другой город.",
    "EMPLOYER_TEST_REQUIRED": "Откройте вакансию на hh.ru и проверьте условия обязательного теста.",
    "EXTERNAL_RESPONSE_URL": "Работодатель указал внешнюю форму. Проверьте её адрес и условия вручную.",
}


def summarize_express_compact(full: dict[str, Any]) -> dict[str, Any]:
    """Краткая сводка с решением, причинами и ссылками на факты."""
    ai_aud = full.get("ai_assistant_audit") or {}
    gap = full.get("keyword_gap_diff") or {}
    rf = full.get("red_flags") or {}
    fc = full.get("fact_coach") or {}
    cl = full.get("cover_letter") or {}
    return {
        "vacancy_id": full.get("vacancy_id"),
        "title": full.get("title"),
        "employer_name": full.get("employer_name"),
        "verdict": full.get("verdict"),
        "verdict_ru": full.get("verdict_ru"),
        "decision_reason": full.get("decision_reason"),
        "predicted_folder_ru": ai_aud.get("predicted_folder_ru"),
        "scores": full.get("scores"),
        "salary_normalized": full.get("salary_normalized"),
        "exact_matches_count": len(gap.get("exact_matches") or []),
        "top_3_gaps": list((gap.get("genuine_gaps") or [])[:3]),
        "red_flag_codes": [f.get("code") for f in (rf.get("findings") or []) if isinstance(f, dict)],
        "strong_car_ratio": fc.get("strong_car_ratio"),
        "cover_letter_status": cl.get("status"),
        "cited_fact_ids": cl.get("cited_fact_ids") or [],
        "next_steps": full.get("next_steps") or [],
        "elapsed_ms": full.get("elapsed_ms"),
    }


def analyze_vacancy_express(
    vacancy: Vacancy,
    profile: CandidateProfile,
    *,
    policy: ApplicationPolicy | None = None,
    slot: ResumeSlot | None = None,
    llm: LLMProviderPort | None = None,
    now: datetime | None = None,
    compact: bool = False,
) -> dict[str, Any]:
    """Сохраняет диагностические оценки отдельно от решения о подготовке письма."""
    t0 = time.perf_counter()
    eff_policy = policy or ApplicationPolicy()
    ref = now or utc_now()
    tier0 = Tier0Filter(eff_policy).evaluate(vacancy, profile, now=ref)
    manual = tier0.target_state is ApplicationState.PAUSED_HUMAN_ACTION
    filter_code = tier0.reason.partition(":")[0].partition(" ")[0]
    guidance = _FILTER_GUIDANCE.get(filter_code, "Сверьте условия вакансии с настройками поиска.")
    letter: dict[str, Any] = {
        "status": "withheld",
        "text": "",
        "lint_passed": None,
        "lint_issues": [],
        "cited_fact_ids": [],
        "evidence": [],
    }
    sal_norm = (
        normalize_salary_to_rub(
            vacancy.salary.from_amount,
            vacancy.salary.to_amount,
            vacancy.salary.currency,
            vacancy.salary.gross,
        )
        if vacancy.salary is not None
        else None
    )
    result: dict[str, Any] = {
        "vacancy_id": vacancy.vacancy_id,
        "title": vacancy.title,
        "employer_name": vacancy.employer_name,
        "area": vacancy.area,
        "work_format": vacancy.work_format,
        "salary_normalized": sal_norm,
        "tier0": {
            "passed": tier0.passed,
            "reason": tier0.reason,
            "reasons": [] if tier0.passed else [tier0.reason],
            "target_state": tier0.target_state.value if tier0.target_state else None,
            "requires_human": manual,
        },
        "cover_letter": letter,
    }

    def finish(verdict: str, title: str, reason: str, *steps: str) -> dict[str, Any]:
        out_payload = {
            **result,
            "verdict": verdict,
            "verdict_ru": title,
            "decision_reason": reason,
            "next_steps": list(steps),
            "elapsed_ms": round((time.perf_counter() - t0) * 1000, 2),
        }
        return summarize_express_compact(out_payload) if compact else out_payload

    if not tier0.passed and not manual:
        result.update(
            selected_resume_id=None,
            selected_resume_title=None,
            scores=dict.fromkeys(("tier1", "judge", "judge_bucket", "cutoff_failed", "ats_score_10", "truth_grounded")),
            quote_audit=None,
            ai_assistant_audit=None,
            twin_summary=None,
            red_flags=None,
            keyword_gap_diff=None,
        )
        return finish("HARD_FILTERED", "Вакансия не прошла фильтр", filter_code, guidance)

    # Для ручных действий и низкой первичной оценки оставляем только локальную диагностику.
    t1 = Tier1HybridScorer().score(vacancy, profile, now=ref)
    below_min = t1.score < eff_policy.min_tier1_score
    selector = ResumeSlotSelector(eff_policy.dilution_penalty_weight)
    chosen_slot = slot if slot is not None else selector.select(vacancy, profile, now=ref).selected_slot
    ai_jd = detect_ai_inflated_vacancy(vacancy)
    red_flags = VacancyRedFlagDetector().analyze(vacancy, ai_jd=ai_jd)
    high_risk = red_flags.risk_level == "HIGH"
    eff_llm = llm if llm is not None and not (manual or below_min or high_risk) else LocalHeuristicLLMProvider()
    judge_report = MirrorHHJudge(eff_llm, eff_policy).evaluate(vacancy, chosen_slot, profile)
    quote_audit = audit_judge_quote_grounding(judge_report)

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
            dataclasses.asdict(twin_report.ai_assistant_audit) if twin_report.ai_assistant_audit is not None else None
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

    gap_diff = compute_keyword_gap_diff(vacancy, profile, slot=chosen_slot, now=ref)
    ats_pkg = ZeroFabricationResumeAdapter().adapt(vacancy, profile, slot=chosen_slot, now=ref)
    coach = audit_fact_ledger_star_car(profile, vacancy)
    result.update(
        {
            "selected_resume_id": chosen_slot.resume_id,
            "selected_resume_title": chosen_slot.title,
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
            "weighted_skill_coverage": dataclasses.asdict(compute_weighted_skill_coverage(vacancy, profile)),
            "fact_coach": {
                "total_facts": coach["total_facts"],
                "strong_car_count": coach["strong_car_count"],
                "strong_car_ratio": coach["strong_car_ratio"],
                "average_score_10": coach["average_score_10"],
                "priority_questions": coach["priority_questions"],
            },
        }
    )

    if manual:
        return finish("NEEDS_CLARIFICATION", "Требуется действие на площадке", filter_code, guidance)
    if high_risk:
        if any(f.code == "PAYMENT_FROM_CANDIDATE" for f in red_flags.findings):
            return finish(
                "NEEDS_CLARIFICATION",
                "Проверьте требование об оплате",
                "PAYMENT_FROM_CANDIDATE",
                "В описании есть упоминание платежа со стороны кандидата. Сверьте условия с работодателем.",
            )
        return finish(
            "NEEDS_CLARIFICATION",
            "Проверьте условия вакансии",
            "HIGH_RISK",
            "Разберите отмеченные фрагменты и уточните условия у работодателя.",
        )
    if judge_report.deterministic_score is None or judge_report.bucket is FitBucket.REVIEW:
        reason = "QUALIFICATION_UNKNOWN" if judge_report.evaluations else "NO_CRITERIA"
        return finish("NEEDS_CLARIFICATION", "Не хватает данных для оценки", reason, judge_report.summary_50_words)
    if below_min:
        return finish(
            "SKIP_OR_LOW_FIT",
            "Низкое первичное совпадение",
            "TIER1_BELOW_MIN",
            f"Первичная оценка {t1.score:.2f} ниже вашего порога {eff_policy.min_tier1_score:.2f}.",
        )
    if judge_report.cutoff_failed:
        return finish(
            "SKIP_OR_LOW_FIT",
            "Не выполнено обязательное условие",
            "CUTOFF_VETO",
            "Сверьте обязательные требования с фактами в выбранном резюме.",
        )
    if judge_report.bucket is FitBucket.SKIP:
        return finish(
            "SKIP_OR_LOW_FIT",
            "Низкое совпадение",
            "JUDGE_SKIP",
            "Проверьте пробелы в опыте или выберите другую вакансию.",
        )
    if not ats_pkg.truth_grounded:
        return finish(
            "NEEDS_CLARIFICATION",
            "Проверьте факты в резюме",
            "RESUME_NOT_GROUNDED",
            "Сопоставьте утверждения в резюме с исходными записями профиля.",
        )

    draft = CoverLetterGenerator(eff_llm, AntiSlopLinter(eff_policy)).draft(vacancy, chosen_slot, judge_report, profile)
    rejection = draft_rejection_reason(vacancy, draft, judge_report, profile, eff_policy, now=ref)
    letter.update(lint_passed=draft.lint_result.passed, lint_issues=list(draft.lint_result.issues))
    if rejection:
        reason = rejection.partition(":")[0]
        letter.update(status="rejected", rejection=rejection)
        step = (
            "Добавьте конкретный пример из своего опыта, связанный с требованием вакансии."
            if "NO_LETTER_EVIDENCE" in draft.lint_result.issues
            else "Проверьте описание вакансии и основания письма. Причина указана в подробностях разбора."
        )
        return finish("NEEDS_CLARIFICATION", "Письмо не прошло проверку", reason, step)

    letter.update(
        status="draft",
        text=draft.cover_letter,
        cited_fact_ids=list(draft.cited_fact_ids),
        evidence=[dataclasses.asdict(item) for item in draft.evidence],
    )
    steps = ["Сверьте факты в письме со своим опытом. Этот разбор не сохраняет карточку."]
    if ai_audit_dict and ai_audit_dict.get("unbacked_skill_tags"):
        tags = ", ".join(ai_audit_dict["unbacked_skill_tags"][:4])
        steps.append(f"Уточните, как применяли навыки ({tags}), если у вас есть такие примеры.")
    if judge_report.bucket is FitBucket.STRONG_FIT:
        return finish("APPLY_STRONG", "Высокое совпадение", "STRONG_FIT", *steps)
    return finish("APPLY_CONSIDER", "Проверьте пробелы в опыте", "CONSIDER", *steps)
