"""Независимая проверка пакета откликов.

ИНВАРИАНТ ИЗОЛЯЦИИ: модуль не импортирует код слоя `hh_agent.application.*`.
Консультативные (`advisory=True`) находки никогда не влияют на `outcome` и `passed` (`OFF == ON`).
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import Enum

from hh_agent.domain.errors import SecurityViolationError
from hh_agent.domain.letter import render_letter
from hh_agent.domain.models import (
    ApplicationDraft,
    ApplicationPolicy,
    CandidateProfile,
    ExecutionMode,
    Vacancy,
    utc_now,
)

from .prompt_guard import detect_prompt_injection, safe_slug


def _citations_match(draft: ApplicationDraft, profile: CandidateProfile, vacancy: Vacancy) -> bool:
    try:
        slot = profile.get_slot(draft.resume_id)
    except KeyError:
        return False
    counts = Counter(fact.fact_id for fact in profile.evidence_facts)
    facts = {fact.fact_id: fact for fact in profile.facts_for_slot(slot)}
    if len(draft.cited_fact_ids) != len(set(draft.cited_fact_ids)):
        return False
    if draft.cited_fact_ids != [item.fact_id for item in draft.evidence]:
        return False
    for item in draft.evidence:
        source = facts.get(item.fact_id)
        if not source or counts[item.fact_id] != 1:
            return False
        if (
            not source.exact_claim.strip()
            or source.exact_claim != item.exact_claim
            or source.personal_role != item.personal_role
            or source.verification_status.value != item.verification_status
            or source.category in {"conditions", "education"}
        ):
            return False
    return draft.cover_letter == render_letter(vacancy, profile, draft.evidence, draft.letter_style)


class NotaryOutcome(str, Enum):
    FAILED = "FAILED"
    BLOCKED = "BLOCKED"
    REVIEW_REQUIRED = "REVIEW_REQUIRED"
    PASS_WITH_WARNINGS = "PASS_WITH_WARNINGS"
    PASS = "PASS"


@dataclass(frozen=True)
class NotaryViolation:
    code: str
    severity: str  # "error" | "warning" | "info"
    target_id: str
    message: str
    suggested_relaxation: str
    advisory: bool = False


@dataclass(frozen=True)
class NotaryReport:
    outcome: NotaryOutcome
    passed: bool
    violations: list[NotaryViolation]
    checked_items: int
    advisory_ignored_for_verdict: bool = True


def compute_package_outcome(
    *,
    error_count: int,
    warning_count: int,
    intake_blocked: bool,
    hitl_requires_review: bool,
) -> NotaryOutcome:
    """Приоритет по ADR-001: нарушение > блок > ревью > предупреждения > PASS."""
    if error_count > 0:
        return NotaryOutcome.FAILED
    if intake_blocked:
        return NotaryOutcome.BLOCKED
    if hitl_requires_review:
        return NotaryOutcome.REVIEW_REQUIRED
    if warning_count > 0:
        return NotaryOutcome.PASS_WITH_WARNINGS
    return NotaryOutcome.PASS


def verify_application_package(
    vacancies: Sequence[Vacancy],
    policy: ApplicationPolicy,
    *,
    drafts: Sequence[ApplicationDraft] = (),
    profile: CandidateProfile | None = None,
    known_fact_ids: Collection[str] | None = None,
    advisory_notes: Sequence[NotaryViolation] = (),
    now: datetime | None = None,
) -> NotaryReport:
    """Независимая детерминированная проверка политики, вакансий и черновиков."""
    _ = now or utc_now()
    violations: list[NotaryViolation] = []
    vac_by_id = {v.vacancy_id: v for v in vacancies}
    intake_blocked = False
    hitl_required = False

    # 1. Проверка двойного предохранителя режима AUTO
    if policy.mode is ExecutionMode.AUTO and not (
        policy.enable_real_apply and policy.auto_apply_enabled
    ):
        violations.append(
            NotaryViolation(
                code="DUAL_GUARD_VIOLATION",
                severity="error",
                target_id="policy",
                message="Режим AUTO включён без одновременных enable_real_apply=true и auto_apply_enabled=true.",
                suggested_relaxation="Переключите mode=approval или явно подтвердите оба guard-флага в политике.",
            )
        )

    # 2. Превышение суточного лимита черновиков
    if len(drafts) > policy.max_daily_applications:
        violations.append(
            NotaryViolation(
                code="DAILY_QUOTA_EXCEEDED",
                severity="error",
                target_id="batch",
                message=f"Число черновиков ({len(drafts)}) превышает max_daily_applications ({policy.max_daily_applications}).",
                suggested_relaxation="Сократите пакет по marginal_ev или перенесите хвост на следующий день.",
            )
        )

    # 3. Проверки вакансий
    for v in vacancies:
        try:
            safe_slug(v.vacancy_id, "vacancy_id")
        except SecurityViolationError:
            violations.append(
                NotaryViolation(
                    code="UNSAFE_IDENTIFIER",
                    severity="error",
                    target_id=v.vacancy_id,
                    message=f"Небезопасный vacancy_id={v.vacancy_id!r} (риск path traversal).",
                    suggested_relaxation="Отбросьте запись на этапе входа или замените на безопасный slug [A-Za-z0-9_-].",
                )
            )

        inj_hits = detect_prompt_injection(f"{v.title}\n{v.description}")
        if inj_hits:
            intake_blocked = True
            violations.append(
                NotaryViolation(
                    code="PROMPT_INJECTION_DETECTED",
                    severity="warning",
                    target_id=v.vacancy_id,
                    message=f"В тексте вакансии найдены маркеры prompt injection: {', '.join(inj_hits)}.",
                    suggested_relaxation="Изолируйте вакансию и проверьте текст вручную перед передачей в LLM.",
                )
            )

        if v.has_test or v.response_url:
            hitl_required = True
            violations.append(
                NotaryViolation(
                    code="TEST_OR_EXTERNAL_REQUIRES_HITL",
                    severity="info",
                    target_id=v.vacancy_id,
                    message="Вакансия содержит тест работодателя или внешний URL — требуется ручная обработка.",
                    suggested_relaxation="Направьте вакансию в manual_queue и пройдите шаг вручную.",
                )
            )

    # 4. Проверки черновиков откликов
    for draft in drafts:
        for field_name, val in (("vacancy_id", draft.vacancy_id), ("resume_id", draft.resume_id)):
            try:
                safe_slug(val, field_name)
            except SecurityViolationError:
                violations.append(
                    NotaryViolation(
                        code="UNSAFE_IDENTIFIER",
                        severity="error",
                        target_id=val,
                        message=f"Небезопасный идентификатор {field_name}={val!r} в черновике.",
                        suggested_relaxation="Пересоздайте черновик с безопасным идентификатором.",
                    )
                )

        vac = vac_by_id.get(draft.vacancy_id)
        if vac is None:
            violations.append(
                NotaryViolation(
                    code="UNKNOWN_VACANCY_IN_PACKAGE",
                    severity="error",
                    target_id=draft.vacancy_id,
                    message="Черновик ссылается на вакансию, отсутствующую в проверяемом пакете.",
                    suggested_relaxation="Включите актуальную карточку вакансии в пакет перед проверкой нотариусом.",
                )
            )
        elif vac.archived:
            violations.append(
                NotaryViolation(
                    code="ARCHIVED_VACANCY",
                    severity="error",
                    target_id=draft.vacancy_id,
                    message="Попытка подготовить отклик на архивную вакансию.",
                    suggested_relaxation="Исключите архивную вакансию из пакета и обновите поисковый индекс.",
                )
            )

        text_len = len(draft.cover_letter.strip())
        if (
            text_len < policy.cover_letter_min_chars
            or text_len > policy.cover_letter_max_chars
            or not draft.lint_result.passed
        ):
            violations.append(
                NotaryViolation(
                    code="EMPTY_OR_SHORT_COVER_LETTER",
                    severity="error",
                    target_id=draft.vacancy_id,
                    message=(
                        f"Письмо не прошло контроль качества (len={text_len}, "
                        f"limits={policy.cover_letter_min_chars}..{policy.cover_letter_max_chars}, "
                        f"lint_passed={draft.lint_result.passed})."
                    ),
                    suggested_relaxation="Перегенерируйте письмо по фактам и устраните замечания Anti-Slop линтера.",
                )
            )

        if not draft.cited_fact_ids:
            violations.append(
                NotaryViolation(
                    code="UNGROUNDED_DRAFT",
                    severity="error",
                    target_id=draft.vacancy_id,
                    message="Черновик отклика не ссылается ни на один EvidenceFact.",
                    suggested_relaxation="Добавьте подтверждённые факты кандидата в cited_fact_ids до отправки.",
                )
            )
        else:
            valid_facts: set[str] | None
            if known_fact_ids is not None:
                valid_facts = set(known_fact_ids)
            elif profile is not None:
                valid_facts = {f.fact_id for f in profile.evidence_facts}
            else:
                valid_facts = None
            if valid_facts is not None:
                unknown = [fid for fid in draft.cited_fact_ids if fid not in valid_facts]
                if unknown:
                    violations.append(
                        NotaryViolation(
                            code="UNKNOWN_CITED_FACT",
                            severity="error",
                            target_id=draft.vacancy_id,
                            message=f"Черновик ссылается на несуществующие EvidenceFact: {', '.join(unknown)}.",
                            suggested_relaxation="Удалите неподтверждённые fact_id и перегенерируйте черновик по реальному профилю.",
                        )
                    )

            if profile is not None and vac is not None and not _citations_match(draft, profile, vac):
                violations.append(
                    NotaryViolation(
                        code="LETTER_EVIDENCE_MISMATCH",
                        severity="error",
                        target_id=draft.vacancy_id,
                        message="Цитаты и личная роль расходятся с выбранным резюме или текстом письма.",
                        suggested_relaxation="Проверьте исходные записи и заново подготовьте письмо.",
                    )
                )

    # Консультативные замечания не меняют вердикт (ADR-001).
    error_count = sum(1 for v in violations if v.severity == "error" and not v.advisory)
    warning_count = sum(1 for v in violations if v.severity == "warning" and not v.advisory)
    outcome = compute_package_outcome(
        error_count=error_count,
        warning_count=warning_count,
        intake_blocked=intake_blocked,
        hitl_requires_review=hitl_required,
    )

    # Присоединяем advisory-заметки без права менять outcome или passed
    for note in advisory_notes:
        violations.append(
            NotaryViolation(
                code=note.code,
                severity=note.severity,
                target_id=note.target_id,
                message=note.message,
                suggested_relaxation=note.suggested_relaxation,
                advisory=True,
            )
        )

    return NotaryReport(
        outcome=outcome,
        passed=outcome not in {NotaryOutcome.FAILED, NotaryOutcome.BLOCKED},
        violations=violations,
        checked_items=len(vacancies) + len(drafts),
        advisory_ignored_for_verdict=True,
    )
