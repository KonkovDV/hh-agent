"""Независимый Red-Team Veto Gate (паттерн Palermo)."""

from __future__ import annotations

from datetime import datetime

from hh_agent.domain.errors import SecurityViolationError, UnsafeUrlError
from hh_agent.domain.models import (
    ApplicationDraft,
    JudgeReport,
    Vacancy,
    VetoDecision,
    utc_now,
)

from .prompt_guard import detect_prompt_injection, safe_slug
from .url_guard import check_url_syntax


class PalermoVetoGate:
    """Финальный независимый детерминированный гейт перед выдачей карточки / отправкой.

    Любое критическое нарушение безопасности, качества или честности единолично
    останавливает публикацию отклика (ветвит в PAUSED_HUMAN_ACTION).
    """

    def __init__(self, ghost_job_max_age_days: int = 30) -> None:
        self.ghost_job_max_age_days = ghost_job_max_age_days

    def inspect(
        self,
        vacancy: Vacancy,
        draft: ApplicationDraft,
        judge_report: JudgeReport,
        now: datetime | None = None,
    ) -> VetoDecision:
        ref = now or utc_now()
        veto_reasons: list[str] = []
        warnings: list[str] = []

        # 1. Идентификаторы (защита от Path Traversal при сохранении артефактов)
        try:
            safe_slug(vacancy.vacancy_id, "vacancy_id")
            safe_slug(draft.resume_id, "resume_id")
        except SecurityViolationError as exc:
            veto_reasons.append(f"UNSAFE_IDENTIFIER:{exc}")

        # 2. OWASP LLM01: indirect prompt injection в тексте вакансии
        inj_hits = detect_prompt_injection(f"{vacancy.title}\n{vacancy.description}")
        if inj_hits:
            veto_reasons.append(f"PROMPT_INJECTION_IN_JD:{','.join(inj_hits)}")

        # 3. Жёсткое cutoff-вето не может быть обойдено
        if judge_report.cutoff_failed:
            veto_reasons.append("CUTOFF_VETO")

        # 4. Anti-Slop / Truth Grounding линтер обязан пройти
        if not draft.lint_result.passed:
            veto_reasons.append("LINT_FAILED")

        # 5. Заземление на доказательства (EvidenceFact)
        if draft.cover_letter.strip() and not draft.cited_fact_ids:
            veto_reasons.append("NO_EVIDENCE_GROUNDING")

        # 6. Проверка безопасности внешнего response_url (если он есть)
        if vacancy.response_url:
            try:
                check_url_syntax(vacancy.response_url, require_https=True, allow_private=False)
            except UnsafeUrlError as exc:
                veto_reasons.append(f"UNSAFE_RESPONSE_URL:{exc}")

        # 7. Предупреждения по «вакансиям-призракам» (не блокируют, но видны человеку)
        age_days = max(0.0, (ref - vacancy.published_at).total_seconds() / 86400.0)
        if age_days > self.ghost_job_max_age_days:
            warnings.append(f"STALE_VACANCY ({age_days:.0f} дн. > {self.ghost_job_max_age_days} дн.)")
        lower_desc = f"{vacancy.title} {vacancy.description}".lower()
        if any(m in lower_desc for m in ("кадровый резерв", "в базу резюме", "набор в пул")):
            warnings.append("GHOST_JOB_MARKER_RESERVE")

        return VetoDecision(
            allowed=len(veto_reasons) == 0,
            veto_reasons=tuple(veto_reasons),
            warnings=tuple(warnings),
        )
