"""Снимок оснований письма для локальной проверки перед одобрением."""

from __future__ import annotations

import hashlib
import json
import secrets
from collections.abc import Callable
from dataclasses import asdict, replace
from datetime import datetime
from typing import Any

from hh_agent.domain.models import (
    ApplicationDraft,
    ApplicationPolicy,
    ApplicationRecord,
    CandidateProfile,
    ExecutionMode,
    JudgeReport,
    Vacancy,
    Verdict,
)
from hh_agent.safety import PalermoVetoGate, verify_application_package


def draft_rejection_reason(
    vacancy: Vacancy,
    draft: ApplicationDraft,
    report: JudgeReport,
    profile: CandidateProfile,
    policy: ApplicationPolicy,
    *,
    now: datetime,
    enable_notary_gate: bool = True,
) -> str | None:
    """Общие проверки для экспресс-разбора, первого черновика и повторного выбора фактов."""
    if not draft.lint_result.passed:
        return f"ANTI_SLOP_FAILED: {'; '.join(draft.lint_result.issues)}"
    if policy.enable_palermo_veto:
        gate = PalermoVetoGate(ghost_job_max_age_days=policy.ghost_job_max_age_days)
        veto = gate.inspect(vacancy, draft, report, now=now)
        if not veto.allowed:
            return f"PALERMO_VETO: {'; '.join(veto.veto_reasons)}"
    if enable_notary_gate:
        if policy.mode is ExecutionMode.AUTO and not (policy.enable_real_apply and policy.auto_apply_enabled):
            policy = replace(policy, mode=ExecutionMode.APPROVAL)
        check = verify_application_package([vacancy], policy, drafts=[draft], profile=profile, now=now)
        if not check.passed:
            codes = ", ".join(v.code for v in check.violations if not v.advisory)
            return f"NOTARY_REJECTED: {codes}"
    return None


def _revision(*fields: object) -> str:
    """Локальный контроль изменений. Не удостоверяет правдивость сведений."""
    raw = json.dumps(fields, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _profile_version(profile: CandidateProfile) -> str:
    # Импорт заново проставляет время обновления резюме даже для того же исходника.
    fields = asdict(profile)
    for slot in fields["resume_slots"]:
        slot.pop("updated_at")
    return _revision("profile-v2", fields)


def _seal(data: dict[str, Any], vacancy_id: str, resume_id: str, letter: str) -> None:
    # Новый просмотр нужен даже при возврате к прежнему тексту после правки.
    data.pop("revision", None)
    data["review_id"] = secrets.token_hex(16)
    data["revision"] = _revision(vacancy_id, resume_id, letter, data)


def approval_revision(record: ApplicationRecord) -> str:
    """Версия одобренной карточки, включая старые записи без источников письма."""
    return _revision(
        record.vacancy_id, record.resume_id, record.cover_letter, record.report_json, record.updated_at.timestamp(),
    )


def renew_review(record: ApplicationRecord) -> None:
    """При отзыве меняем версию, не восстанавливая доверие к повреждённым данным."""
    if record.report_json and record.resume_id and record.cover_letter and review_draft(record)["status"] == "ready":
        data = json.loads(record.report_json)
        _seal(data, record.vacancy_id, record.resume_id, record.cover_letter)
        record.report_json = json.dumps(data, ensure_ascii=False)


def assessment_summary(report: JudgeReport) -> dict[str, Any]:
    """Короткая запись для сравнения оценок. Цитаты и профиль остаются в карточке."""
    return {
        "score": report.deterministic_score, "bucket": report.bucket.value,
        "total": len(report.evaluations),
        "confirmed": sum(e.verdict is Verdict.YES for e in report.evaluations),
        "uncertain": sum(e.verdict is Verdict.UNKNOWN for e in report.evaluations),
    }


def serialize_report(
    report: JudgeReport, candidates: list[dict[str, float | str]], profile: CandidateProfile,
    draft: ApplicationDraft | None = None
) -> str:
    data: dict[str, Any] = {
        "deterministic_score": report.deterministic_score,
        "mandatory_pass_ratio": report.mandatory_pass_ratio,
        "cutoff_failed": report.cutoff_failed,
        "bucket": report.bucket.value,
        "rubric_warnings": report.rubric_warnings,
        "not_checked": report.not_checked,
        "verification_lift": report.verification_lift,
        "summary_50_words": report.summary_50_words,
        "slot_candidates": candidates,
        "evaluations": [
            {
                "criterion_id": e.criterion_id,
                "criterion_text": e.criterion_text,
                "vacancy_quote": e.vacancy_quote,
                "is_mandatory": e.is_mandatory,
                "verdict": e.verdict.value,
                "source": e.source,
                "cited_fact_ids": list(e.cited_fact_ids),
                "verbatim_quote": e.verbatim_quote,
                "rubric_flags": list(e.rubric_flags),
            }
            for e in report.evaluations
        ],
        "proactive_chat_gaps": report.proactive_chat_gaps,
    }
    if draft is not None:
        data["candidate_revision"] = _profile_version(profile)
        data["letter_evidence"] = [asdict(item) for item in draft.evidence]
        _seal(data, draft.vacancy_id, draft.resume_id, draft.cover_letter)
    return json.dumps(data, ensure_ascii=False)


def review_draft(record: ApplicationRecord, profile: CandidateProfile | None = None) -> dict[str, Any]:
    """Старым карточкам нельзя приписывать факты, найденные в сегодняшнем профиле."""
    return _review(record, profile, _profile_version(profile) if profile is not None else None)


def batch_reviewer(profile: CandidateProfile) -> Callable[[ApplicationRecord], dict[str, Any]]:
    """Одна версия неизменяемого профиля на запрос очереди. Без общего кэша резюме."""
    version = _profile_version(profile)
    return lambda record: _review(record, profile, version)


def _review(
    record: ApplicationRecord, profile: CandidateProfile | None, version: str | None,
) -> dict[str, Any]:
    if not record.cover_letter or not record.report_json or not record.resume_id:
        return {"status": "unavailable"}
    try:
        report = json.loads(record.report_json)
    except json.JSONDecodeError:
        return {"status": "unavailable"}
    if not isinstance(report, dict) or not report.get("letter_evidence"):
        return {"status": "unavailable"}
    revision = report.pop("revision", None)
    if revision != _revision(record.vacancy_id, record.resume_id, record.cover_letter, report):
        return {"status": "changed"}
    if not report.get("review_id"):
        return {"status": "profile_changed"}
    evidence = report["letter_evidence"]
    if profile is not None:
        if report.get("candidate_revision") != version:
            return {"status": "profile_changed"}
        try:
            slot = profile.get_slot(record.resume_id)
        except KeyError:
            return {"status": "profile_changed"}
        facts = profile.facts_for_slot(slot)
        for item in evidence:
            matches = [fact for fact in facts if fact.fact_id == item["fact_id"]]
            if len(matches) != 1:
                return {"status": "profile_changed"}
            fact = matches[0]
            if (fact.exact_claim, fact.personal_role, fact.verification_status.value) != (
                item["exact_claim"], item["personal_role"], item["verification_status"]
            ):
                return {"status": "profile_changed"}
    return {
        "status": "ready",
        "revision": revision,
        "evidence": evidence,
        "below_threshold": report["bucket"] == "SKIP",
        "gaps": [
            {key: ev[key] for key in ("criterion_text", "verdict", "is_mandatory")}
            for ev in report["evaluations"] if ev["verdict"] != "yes"
        ],
    }
