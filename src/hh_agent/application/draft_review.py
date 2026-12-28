"""Снимок оснований письма для локальной проверки перед одобрением."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict
from typing import Any

from hh_agent.domain.models import ApplicationDraft, ApplicationRecord, CandidateProfile, JudgeReport, Verdict


def _revision(*fields: object) -> str:
    """Локальный контроль изменений. Не удостоверяет правдивость сведений."""
    raw = json.dumps(fields, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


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
        data["candidate_revision"] = _revision(profile.candidate_id, profile.full_name)
        data["letter_evidence"] = [asdict(item) for item in draft.evidence]
        data["revision"] = _revision(draft.vacancy_id, draft.resume_id, draft.cover_letter, data)
    return json.dumps(data, ensure_ascii=False)


def review_draft(record: ApplicationRecord, profile: CandidateProfile | None = None) -> dict[str, Any]:
    """Старым карточкам нельзя приписывать факты, найденные в сегодняшнем профиле."""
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
    evidence = report["letter_evidence"]
    if profile is not None:
        if report.get("candidate_revision") != _revision(profile.candidate_id, profile.full_name):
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
