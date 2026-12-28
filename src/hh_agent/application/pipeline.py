"""Подготовка, проверка, одобрение и учёт откликов."""

from __future__ import annotations

import dataclasses
import re
import secrets
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from hh_agent.domain.errors import (
    DraftChangedError,
    HumanInterventionRequired,
    IllegalStateTransitionError,
    MandateError,
    RateLimitExceededError,
    UncertainSubmissionError,
)
from hh_agent.domain.models import (
    ApplicationDraft,
    ApplicationPolicy,
    ApplicationRecord,
    ApplicationState,
    CandidateProfile,
    ExecutionMode,
    FitBucket,
    JudgeReport,
    Vacancy,
    utc_now,
)
from hh_agent.domain.ports import ApplicationSubmitterPort, NotificationPort, StateRepositoryPort
from hh_agent.domain.state_machine import ApplicationStateMachine
from hh_agent.safety import (
    ApprovalMandate,
    BatchLimiter,
    ChallengeCooldown,
    CircuitBreaker,
    MandateAuthority,
    PacingController,
    PalermoVetoGate,
    RollingDailyLimiter,
    WorkWindow,
    verify_application_package,
)

from .bandit import ThompsonSamplingRouter
from .cover_letter import CoverLetterGenerator
from .draft_review import approval_revision, assessment_summary, renew_review, review_draft, serialize_report
from .employer_osint import EmployerGroupResolver, EmployerOSINTEngine
from .filters import Tier0Filter
from .mirror_judge import MirrorHHJudge
from .scoring import ResumeSlotSelector, Tier1HybridScorer


@dataclass(frozen=True)
class PipelineItemResult:
    vacancy_id: str
    title: str
    employer_name: str
    state: ApplicationState
    resume_id: str | None
    tier1_score: float | None
    judge_score: float | None
    reason: str
    artifact_path: str | None = None
    stop_cycle: bool = False


_AUTO_MANDATE: Any = object()


class ApplicationPipeline:
    """Единственный компонент, инициирующий отправку откликов (через _send_guarded)."""

    def __init__(
        self,
        policy: ApplicationPolicy,
        repository: StateRepositoryPort,
        submitter: ApplicationSubmitterPort,
        tier0_filter: Tier0Filter,
        tier1_scorer: Tier1HybridScorer,
        slot_selector: ResumeSlotSelector,
        judge: MirrorHHJudge,
        cover_letter_gen: CoverLetterGenerator,
        circuit_breaker: CircuitBreaker | None = None,
        challenge_cooldown: ChallengeCooldown | None = None,
        daily_limiter: RollingDailyLimiter | None = None,
        batch_limiter: BatchLimiter | None = None,
        work_window: WorkWindow | None = None,
        pacer: PacingController | None = None,
        notifier: NotificationPort | None = None,
        osint_engine: EmployerOSINTEngine | None = None,
        bandit_router: ThompsonSamplingRouter | None = None,
        holding_resolver: EmployerGroupResolver | None = None,
        mandate_authority: MandateAuthority | None = _AUTO_MANDATE,
        enable_notary_gate: bool = True,
    ) -> None:
        self.policy = policy
        self.repository = repository
        self.submitter = submitter
        self.tier0_filter = tier0_filter
        self.tier1_scorer = tier1_scorer
        self.slot_selector = slot_selector
        self.judge = judge
        self.cover_letter_gen = cover_letter_gen
        self.challenge_cooldown = challenge_cooldown or ChallengeCooldown()
        self.circuit_breaker = circuit_breaker or CircuitBreaker(
            failure_threshold=policy.breaker_failure_threshold,
            reset_after_sec=policy.breaker_reset_after_sec,
        )
        now = utc_now()
        if daily_limiter is None:
            initial_stamps = self.repository.counted_timestamps_since(now - timedelta(days=1))
            self.daily_limiter = RollingDailyLimiter(policy.max_daily_applications, initial=initial_stamps)
        else:
            self.daily_limiter = daily_limiter
        self.batch_limiter = batch_limiter or BatchLimiter(policy.batch_size)
        self.work_window = work_window
        self.pacer = pacer
        self.notifier = notifier
        self.osint_engine = osint_engine
        self.bandit_router = bandit_router
        self.holding_resolver = holding_resolver
        self.mandate_authority: MandateAuthority | None = (
            MandateAuthority(secrets.token_bytes(32))
            if mandate_authority is _AUTO_MANDATE
            else mandate_authority
        )
        self.enable_notary_gate = enable_notary_gate
        self.veto_gate = PalermoVetoGate(ghost_job_max_age_days=policy.ghost_job_max_age_days)

    def _applied_ttl_sec(self) -> float:
        return float(self.policy.seen_applied_ttl_days) * 86400.0

    def _filtered_ttl_sec(self) -> float:
        return float(self.policy.seen_filtered_ttl_days) * 86400.0

    def _set_cooldown_with_holding(
        self,
        employer_id: str,
        employer_name: str,
        vacancy_id: str,
        until_dt: datetime,
        reason: str,
    ) -> None:
        self.repository.set_employer_cooldown(employer_id, vacancy_id, until_dt, reason=reason)
        if self.holding_resolver is not None:
            hkey = self.holding_resolver.resolve_holding(employer_id, employer_name)
            if hkey != employer_id:
                self.repository.set_employer_cooldown(hkey, vacancy_id, until_dt, reason=reason)

    def _record_transition(
        self,
        record: ApplicationRecord,
        to_state: ApplicationState,
        reason: str,
        metadata: dict[str, Any] | None = None,
        *,
        now: datetime | None = None,
        seen: tuple[str, str, float, datetime] | None = None,
        cooldown: tuple[str, str, datetime, str] | None = None,
        outbox: tuple[str, str, str, dict[str, Any], datetime] | None = None,
        manual_queue: tuple[str, str, str, str | None, datetime] | None = None,
    ) -> None:
        event = ApplicationStateMachine.transition(
            record, to_state, reason, metadata=metadata, now=now
        )
        atomic_fn = getattr(self.repository, "commit_transition_atomic", None)
        if callable(atomic_fn):
            atomic_fn(
                record,
                event,
                seen=seen,
                cooldown=cooldown,
                outbox=outbox,
                manual_queue=manual_queue,
            )
            return
        self.repository.save_application(record)
        self.repository.append_event(event)
        if seen is not None:
            self.repository.mark_seen(seen[0], seen[1], seen[2], now=seen[3])
        if cooldown is not None:
            self.repository.set_employer_cooldown(cooldown[0], cooldown[1], cooldown[2], reason=cooldown[3])
        if outbox is not None and hasattr(self.repository, "outbox_enqueue"):
            self.repository.outbox_enqueue(outbox[0], outbox[1], outbox[2], outbox[3], now=outbox[4])
        if manual_queue is not None:
            self.repository.add_manual_queue(
                manual_queue[0], manual_queue[1], preview=manual_queue[2], action_url=manual_queue[3], now=manual_queue[4]
            )

    def _check_budgets(self, now: datetime) -> None:
        day_count = self.repository.count_submitted_since(now - timedelta(days=1))
        if day_count >= self.policy.max_daily_applications:
            raise RateLimitExceededError(
                f"Достигнут дневной лимит откликов: {day_count}/{self.policy.max_daily_applications}"
            )
        if not self.daily_limiter.can_apply(now.timestamp()):
            raise RateLimitExceededError(
                f"Достигнут дневной лимит откликов (in-memory): "
                f"{self.daily_limiter.count(now.timestamp())}/{self.policy.max_daily_applications}"
            )
        hour_count = self.repository.count_submitted_since(now - timedelta(hours=1))
        if hour_count >= self.policy.max_hourly_applications:
            raise RateLimitExceededError(
                f"Достигнут часовой лимит откликов: {hour_count}/{self.policy.max_hourly_applications}"
            )

    def _send_guarded(
        self,
        record: ApplicationRecord,
        vacancy: Vacancy,
        draft: ApplicationDraft,
        report: JudgeReport,
        ref_now: datetime,
    ) -> PipelineItemResult:
        ts = ref_now.timestamp()
        if not (
            self.policy.mode is ExecutionMode.AUTO
            and self.policy.enable_real_apply
            and self.policy.auto_apply_enabled
            and report.deterministic_score is not None
            and report.deterministic_score >= self.policy.auto_min_score
            and not getattr(self.submitter, "requires_manual_submission", False)
        ):
            raise HumanInterventionRequired("AUTO_GUARDS_OFF", vacancy_id=vacancy.vacancy_id)

        tz = timezone(timedelta(hours=self.policy.timezone_offset_hours))
        if self.work_window is not None and not self.work_window.contains(ref_now.astimezone(tz)):
            self._record_transition(record, ApplicationState.PAUSED_HUMAN_ACTION, "OUTSIDE_WORK_WINDOW")
            return PipelineItemResult(
                vacancy_id=vacancy.vacancy_id,
                title=vacancy.title,
                employer_name=vacancy.employer_name,
                state=record.state,
                resume_id=draft.resume_id,
                tier1_score=record.tier1_score,
                judge_score=report.deterministic_score,
                reason="OUTSIDE_WORK_WINDOW",
            )

        if not self.circuit_breaker.allows(ts):
            self._record_transition(record, ApplicationState.PAUSED_HUMAN_ACTION, "CIRCUIT_OPEN")
            return PipelineItemResult(
                vacancy_id=vacancy.vacancy_id,
                title=vacancy.title,
                employer_name=vacancy.employer_name,
                state=record.state,
                resume_id=draft.resume_id,
                tier1_score=record.tier1_score,
                judge_score=report.deterministic_score,
                reason="CIRCUIT_OPEN",
                stop_cycle=True,
            )

        if not self.daily_limiter.can_apply(ts):
            self._record_transition(record, ApplicationState.PAUSED_HUMAN_ACTION, "DAILY_LIMIT_REACHED")
            return PipelineItemResult(
                vacancy_id=vacancy.vacancy_id,
                title=vacancy.title,
                employer_name=vacancy.employer_name,
                state=record.state,
                resume_id=draft.resume_id,
                tier1_score=record.tier1_score,
                judge_score=report.deterministic_score,
                reason="DAILY_LIMIT_REACHED",
                stop_cycle=True,
            )

        if not self.batch_limiter.can_apply():
            self._record_transition(record, ApplicationState.PAUSED_HUMAN_ACTION, "BATCH_LIMIT_REACHED")
            return PipelineItemResult(
                vacancy_id=vacancy.vacancy_id,
                title=vacancy.title,
                employer_name=vacancy.employer_name,
                state=record.state,
                resume_id=draft.resume_id,
                tier1_score=record.tier1_score,
                judge_score=report.deterministic_score,
                reason="BATCH_LIMIT_REACHED",
                stop_cycle=True,
            )

        self._record_transition(
            record,
            ApplicationState.APPROVED,
            "AUTO_APPROVED_BY_POLICY",
            now=ref_now,
        )

        try:
            submitted, artifact_path = self.submitter.prepare_or_submit(
                vacancy, draft, report, approve=True
            )
        except UncertainSubmissionError as exc:
            # Инвариант: неопределённость дороже пропуска — резервируем слот и открываем breaker
            self.circuit_breaker.record_uncertain(ts)
            self.daily_limiter.record(ts)
            self._record_transition(
                record,
                ApplicationState.UNCERTAIN,
                f"UNCERTAIN_POST: {exc}",
                now=ref_now,
                seen=(vacancy.vacancy_id, "uncertain", self._applied_ttl_sec(), ref_now),
                cooldown=(
                    vacancy.employer_id,
                    vacancy.vacancy_id,
                    ref_now + timedelta(days=self.policy.employer_cooldown_days),
                    "UNCERTAIN_SUBMISSION_GUARD",
                ),
                manual_queue=(
                    vacancy.vacancy_id,
                    "UNCERTAIN_SUBMISSION_CHECK",
                    vacancy.title,
                    vacancy.hh_url,
                    ref_now,
                ),
            )
            return PipelineItemResult(
                vacancy_id=vacancy.vacancy_id,
                title=vacancy.title,
                employer_name=vacancy.employer_name,
                state=record.state,
                resume_id=draft.resume_id,
                tier1_score=record.tier1_score,
                judge_score=report.deterministic_score,
                reason="UNCERTAIN_SUBMISSION",
                stop_cycle=True,
            )
        except HumanInterventionRequired as exc:
            self.challenge_cooldown.register(ts)
            if self.pacer is not None:
                self.pacer.on_challenge()
            self._record_transition(record, ApplicationState.PAUSED_HUMAN_ACTION, exc.reason)
            self.repository.add_manual_queue(
                vacancy.vacancy_id,
                exc.reason,
                preview=vacancy.title,
                action_url=exc.action_url or vacancy.hh_url,
                now=ref_now,
            )
            return PipelineItemResult(
                vacancy_id=vacancy.vacancy_id,
                title=vacancy.title,
                employer_name=vacancy.employer_name,
                state=record.state,
                resume_id=draft.resume_id,
                tier1_score=record.tier1_score,
                judge_score=report.deterministic_score,
                reason=exc.reason,
                stop_cycle=True,
            )
        except RateLimitExceededError as exc:
            self.circuit_breaker.record_failure(ts)
            self._record_transition(record, ApplicationState.PAUSED_HUMAN_ACTION, str(exc))
            return PipelineItemResult(
                vacancy_id=vacancy.vacancy_id,
                title=vacancy.title,
                employer_name=vacancy.employer_name,
                state=record.state,
                resume_id=draft.resume_id,
                tier1_score=record.tier1_score,
                judge_score=report.deterministic_score,
                reason="RATE_LIMIT_EXCEEDED",
                stop_cycle=True,
            )

        record.review_artifact_path = artifact_path
        if submitted:
            self.circuit_breaker.record_success()
            self.daily_limiter.record(ts)
            self.batch_limiter.record()
            if self.pacer is not None:
                self.pacer.record_apply()
            self._record_transition(record, ApplicationState.SUBMITTED, "SUBMITTED")
            self.repository.mark_seen(vacancy.vacancy_id, "applied", self._applied_ttl_sec(), now=ref_now)
            self.repository.set_employer_cooldown(
                vacancy.employer_id,
                vacancy.vacancy_id,
                ref_now + timedelta(days=self.policy.employer_cooldown_days),
                reason="APPLICATION_SUBMITTED",
            )
        else:
            self._record_transition(record, ApplicationState.PAUSED_HUMAN_ACTION, "SUBMITTER_NOT_CONFIRMED")

        return PipelineItemResult(
            vacancy_id=vacancy.vacancy_id,
            title=vacancy.title,
            employer_name=vacancy.employer_name,
            state=record.state,
            resume_id=draft.resume_id,
            tier1_score=record.tier1_score,
            judge_score=report.deterministic_score,
            reason=record.pause_reason or report.bucket.value,
            artifact_path=record.review_artifact_path,
        )

    def process_vacancy(
        self,
        vacancy: Vacancy,
        profile: CandidateProfile,
        now: datetime | None = None,
        *,
        batch_vacancies: list[Vacancy] | None = None,
    ) -> PipelineItemResult:
        ref_now = now or utc_now()
        existing = self.repository.get_application(vacancy.vacancy_id)
        if existing is not None and existing.state != ApplicationState.COOLDOWN_DEFERRED:
            saved = self.repository.get_vacancy(vacancy.vacancy_id)
            changed = saved is not None and dataclasses.replace(vacancy, published_at=saved.published_at) != saved
            recheckable = existing.state is ApplicationState.PAUSED_HUMAN_ACTION and existing.pause_reason in {
                "NO_CRITERIA", "QUALIFICATION_UNKNOWN",
            }
            with self._transaction():
                if saved is not None:
                    self.repository.observe_vacancy(vacancy, ref_now, previous=saved)
                if changed and (recheckable or existing.state in {ApplicationState.AWAITING_APPROVAL, ApplicationState.APPROVED}):
                    if recheckable:
                        self._record_transition(existing, ApplicationState.DISCOVERED, "VACANCY_UPDATED", now=ref_now)
                    self._record_transition(
                        existing, ApplicationState.PAUSED_HUMAN_ACTION, "VACANCY_CHANGED", now=ref_now,
                        manual_queue=(vacancy.vacancy_id, "VACANCY_CHANGED",
                                      "Условия изменились. Перед отправкой сверьте актуальную вакансию.", None, ref_now),
                    )
            vacancy = saved or vacancy
            return PipelineItemResult(
                vacancy_id=vacancy.vacancy_id,
                title=vacancy.title,
                employer_name=vacancy.employer_name,
                state=existing.state,
                resume_id=existing.resume_id,
                tier1_score=existing.tier1_score,
                judge_score=existing.judge_score,
                reason="VACANCY_CHANGED" if changed else "SKIPPED_DUPLICATE",
                artifact_path=existing.review_artifact_path,
            )

        if existing is None and self.repository.is_seen(vacancy.vacancy_id, now=ref_now):
            return PipelineItemResult(
                vacancy_id=vacancy.vacancy_id,
                title=vacancy.title,
                employer_name=vacancy.employer_name,
                state=ApplicationState.HARD_FILTERED,
                resume_id=None,
                tier1_score=None,
                judge_score=None,
                reason="SKIPPED_SEEN_TTL",
            )

        with self._transaction():
            before = self.repository.get_vacancy(vacancy.vacancy_id) if existing else None
            self.repository.upsert_vacancy(vacancy)
            self.repository.observe_vacancy(vacancy, ref_now, previous=before)
        if existing is None:
            record = ApplicationRecord(
                vacancy_id=vacancy.vacancy_id,
                employer_id=vacancy.employer_id,
                state=ApplicationState.DISCOVERED,
                created_at=ref_now,
                updated_at=ref_now,
            )
            self.repository.save_application(record)
        else:
            record = existing
            self._record_transition(record, ApplicationState.DISCOVERED, "COOLDOWN_RECHECK")

        return self._assess(record, vacancy, profile, ref_now, None)

    def recheck(
        self, vacancy_id: str, profile: CandidateProfile, *, requirement: str = "",
        now: datetime | None = None,
    ) -> PipelineItemResult:
        """Переоценка после уточнения. Не снимает ограничения платформы и не отправляет откликов."""
        ref = now or utc_now()
        with ExitStack() as artifacts, self._transaction():
            record = self._load_application(vacancy_id, ApplicationState.PAUSED_HUMAN_ACTION)
            vacancy = self.repository.get_vacancy(vacancy_id)
            if vacancy is None or record.pause_reason not in {"NO_CRITERIA", "QUALIFICATION_UNKNOWN"}:
                raise ValueError("Эту паузу нельзя снять повторной оценкой.")
            quote = requirement.strip()
            if record.pause_reason == "NO_CRITERIA":
                if not 2 <= len(quote) <= 100 or not re.search(
                    rf"(?<!\w){re.escape(quote)}(?!\w)", vacancy.description, re.I,
                ):
                    raise ValueError("Выберите требование из исходного описания вакансии (2–100 символов).")
                vacancy = dataclasses.replace(vacancy, reviewed_requirement=quote)
                self.repository.upsert_vacancy(vacancy)
            elif quote:
                raise ValueError("Сначала уточните сведения в профиле.")
            record.report_json = None
            record.fit_bucket = None
            self._record_transition(record, ApplicationState.DISCOVERED, "REVIEW_REQUESTED", now=ref)
            return self._assess(record, vacancy, profile, ref, artifacts)

    def _assess(
        self, record: ApplicationRecord, vacancy: Vacancy, profile: CandidateProfile,
        ref_now: datetime, review_files: ExitStack | None,
    ) -> PipelineItemResult:
        # 1. Tier 0 Gate (учитывает cooldown как по employer_id, так и по холдингу ATS)
        on_cooldown = self.repository.is_employer_on_cooldown(vacancy.employer_id, ref_now)
        if not on_cooldown and self.holding_resolver is not None:
            holding_key = self.holding_resolver.resolve_holding(vacancy.employer_id, vacancy.employer_name)
            if holding_key != vacancy.employer_id:
                on_cooldown = self.repository.is_employer_on_cooldown(holding_key, ref_now)
        t0 = self.tier0_filter.evaluate(
            vacancy,
            profile,
            employer_on_cooldown=on_cooldown,
            now=ref_now,
        )
        if not t0.passed and t0.target_state is not None:
            manual = t0.target_state is ApplicationState.PAUSED_HUMAN_ACTION
            seen = None
            if manual or t0.target_state is ApplicationState.HARD_FILTERED:
                seen = (vacancy.vacancy_id, "manual_queue" if manual else t0.reason,
                        self._applied_ttl_sec() if manual else self._filtered_ttl_sec(), ref_now)
            self._record_transition(
                record, t0.target_state, t0.reason, now=ref_now, seen=seen,
                manual_queue=(vacancy.vacancy_id, t0.reason, f"{vacancy.title} — {vacancy.employer_name}",
                              vacancy.response_url or vacancy.hh_url, ref_now) if manual else None,
            )
            return PipelineItemResult(
                vacancy_id=vacancy.vacancy_id,
                title=vacancy.title,
                employer_name=vacancy.employer_name,
                state=record.state,
                resume_id=None,
                tier1_score=None,
                judge_score=None,
                reason=t0.reason,
            )

        # 2. Tier 1 Fast Local Hybrid Scorer
        t1 = self.tier1_scorer.score(vacancy, profile, now=ref_now)
        record.tier1_score = t1.score
        if t1.score < self.policy.min_tier1_score:
            self._record_transition(
                record,
                ApplicationState.TIER1_REJECTED,
                f"TIER1_BELOW_MIN ({t1.score:.2f} < {self.policy.min_tier1_score:.2f})",
                metadata={"tier1": asdict(t1)},
            )
            self.repository.mark_seen(
                vacancy.vacancy_id, "tier1_rejected", self._filtered_ttl_sec(), now=ref_now
            )
            return PipelineItemResult(
                vacancy_id=vacancy.vacancy_id,
                title=vacancy.title,
                employer_name=vacancy.employer_name,
                state=record.state,
                resume_id=None,
                tier1_score=t1.score,
                judge_score=None,
                reason="TIER1_BELOW_MIN",
            )

        # 3. ResumeSlotSelector (защита от штрафа за размытие профиля)
        slot_selection = self.slot_selector.select(vacancy, profile, now=ref_now)
        slot = slot_selection.selected_slot
        record.resume_id = slot.resume_id

        # 4. Tier 2 Mirror HH-Judge
        report = self.judge.evaluate(vacancy, slot, profile)
        record.judge_score = report.deterministic_score
        record.fit_bucket = report.bucket
        record.cutoff_failed = report.cutoff_failed
        if report.deterministic_score is None:
            reason = "NO_CRITERIA" if not report.evaluations else "QUALIFICATION_UNKNOWN"
            record.report_json = serialize_report(report, slot_selection.candidates, profile)
            self._record_transition(
                record, ApplicationState.PAUSED_HUMAN_ACTION, reason, now=ref_now,
                metadata={"assessment": assessment_summary(report)},
                manual_queue=(vacancy.vacancy_id, reason, report.summary_50_words, None, ref_now),
            )
            return PipelineItemResult(
                vacancy.vacancy_id, vacancy.title, vacancy.employer_name, record.state,
                slot.resume_id, t1.score, None, reason,
            )
        if report.cutoff_failed or report.bucket == FitBucket.SKIP:
            record.report_json = serialize_report(report, slot_selection.candidates, profile)
            reason = "CUTOFF_VETO" if report.cutoff_failed else f"JUDGE_SKIP ({report.deterministic_score:.2f})"
            self._record_transition(record, ApplicationState.JUDGE_REJECTED, reason, now=ref_now,
                                    metadata={"assessment": assessment_summary(report)})
            self.repository.mark_seen(
                vacancy.vacancy_id, reason, self._filtered_ttl_sec(), now=ref_now
            )
            return PipelineItemResult(
                vacancy_id=vacancy.vacancy_id,
                title=vacancy.title,
                employer_name=vacancy.employer_name,
                state=record.state,
                resume_id=slot.resume_id,
                tier1_score=t1.score,
                judge_score=report.deterministic_score,
                reason=reason,
            )

        # В письмо попадают только цитаты из выбранного резюме.
        letter_style = "direct_tech_bullets"
        if self.bandit_router is not None and hasattr(self.repository, "bandit_get_arms"):
            slot_arms = [
                a for a in self.repository.bandit_get_arms() if a.resume_id == slot.resume_id
            ]
            if slot_arms:
                picked, _ = self.bandit_router.select_arm(slot_arms)
                letter_style = picked.letter_style

        draft = self.cover_letter_gen.draft(
            vacancy,
            slot,
            report,
            profile,
            letter_style=letter_style,
        )
        record.report_json = serialize_report(report, slot_selection.candidates, profile, draft)
        record.letter_style = letter_style
        record.cover_letter = draft.cover_letter
        record.lint_passed = draft.lint_result.passed
        self._record_transition(record, ApplicationState.DRAFTED, "DRAFT_CREATED", now=ref_now,
                                metadata={"assessment": assessment_summary(report)})

        if not draft.lint_result.passed:
            reason = f"ANTI_SLOP_FAILED: {'; '.join(draft.lint_result.issues)}"
            self._record_transition(
                record,
                ApplicationState.PAUSED_HUMAN_ACTION,
                reason,
                now=ref_now,
                manual_queue=(vacancy.vacancy_id, reason, vacancy.title, vacancy.hh_url, ref_now),
            )
            return PipelineItemResult(
                vacancy_id=vacancy.vacancy_id,
                title=vacancy.title,
                employer_name=vacancy.employer_name,
                state=record.state,
                resume_id=slot.resume_id,
                tier1_score=t1.score,
                judge_score=report.deterministic_score,
                reason=reason,
            )

        # 5b. Проверка перед постановкой в очередь
        if self.policy.enable_palermo_veto:
            veto = self.veto_gate.inspect(vacancy, draft, report, now=ref_now)
            if not veto.allowed:
                reason = f"PALERMO_VETO: {'; '.join(veto.veto_reasons)}"
                self._record_transition(
                    record,
                    ApplicationState.PAUSED_HUMAN_ACTION,
                    reason,
                    now=ref_now,
                    manual_queue=(vacancy.vacancy_id, reason, vacancy.title, vacancy.hh_url, ref_now),
                )
                return PipelineItemResult(
                    vacancy_id=vacancy.vacancy_id,
                    title=vacancy.title,
                    employer_name=vacancy.employer_name,
                    state=record.state,
                    resume_id=slot.resume_id,
                    tier1_score=t1.score,
                    judge_score=report.deterministic_score,
                    reason=reason,
                )

        # 5c. Независимая проверка пакета
        if self.enable_notary_gate:
            notary_policy = (
                dataclasses.replace(self.policy, mode=ExecutionMode.APPROVAL)
                if (
                    self.policy.mode is ExecutionMode.AUTO
                    and not (self.policy.enable_real_apply and self.policy.auto_apply_enabled)
                )
                else self.policy
            )
            notary_report = verify_application_package(
                [vacancy], notary_policy, drafts=[draft], profile=profile, now=ref_now
            )
            if not notary_report.passed:
                codes = ", ".join(v.code for v in notary_report.violations if not v.advisory)
                reason = f"NOTARY_REJECTED: {codes}"
                self._record_transition(
                    record,
                    ApplicationState.PAUSED_HUMAN_ACTION,
                    reason,
                    now=ref_now,
                    manual_queue=(vacancy.vacancy_id, reason, vacancy.title, vacancy.hh_url, ref_now),
                )
                return PipelineItemResult(
                    vacancy_id=vacancy.vacancy_id,
                    title=vacancy.title,
                    employer_name=vacancy.employer_name,
                    state=record.state,
                    resume_id=slot.resume_id,
                    tier1_score=t1.score,
                    judge_score=report.deterministic_score,
                    reason=reason,
                )

        mode = self.policy.mode
        if review_files is not None and mode is ExecutionMode.AUTO:
            mode = ExecutionMode.APPROVAL

        # 6a. Режим DRY_RUN — только превью, никаких побочных эффектов
        if mode is ExecutionMode.DRY_RUN:
            if self.notifier is not None:
                self.notifier.preview(vacancy, report.deterministic_score, draft.cover_letter)
            return PipelineItemResult(
                vacancy_id=vacancy.vacancy_id,
                title=vacancy.title,
                employer_name=vacancy.employer_name,
                state=record.state,
                resume_id=slot.resume_id,
                tier1_score=t1.score,
                judge_score=report.deterministic_score,
                reason="DRY_RUN",
            )

        # Канал уведомлений может одобрить черновик только после его записи в очередь.
        abstain_hitl = report.abstain_borderline
        guards_off = mode is ExecutionMode.AUTO and not (
            self.policy.enable_real_apply and self.policy.auto_apply_enabled
        )
        if (
            mode is ExecutionMode.APPROVAL
            or guards_off
            or getattr(self.submitter, "requires_manual_submission", False)
            or report.deterministic_score < self.policy.auto_min_score
            or abstain_hitl
        ):
            reason = "HITL_QUEUE_READY"
            if abstain_hitl:
                reason = "ABSTAIN_BORDERLINE_UNCERTAINTY"
            elif guards_off:
                reason = "AUTO_GUARDS_OFF"
            try:
                cd_until = ref_now + timedelta(days=self.policy.employer_cooldown_days)
                with self._review_transaction(record, vacancy, draft, report, enclosing=review_files):
                    self._record_transition(
                        record,
                        ApplicationState.AWAITING_APPROVAL,
                        reason,
                        now=ref_now,
                        cooldown=(vacancy.employer_id, vacancy.vacancy_id, cd_until, "AWAITING_APPROVAL_EMPLOYER_GUARD"),
                    )
                artifact_path = record.review_artifact_path
            except HumanInterventionRequired as exc:
                self._record_transition(record, ApplicationState.PAUSED_HUMAN_ACTION, exc.reason, now=ref_now)
                return PipelineItemResult(
                    vacancy_id=vacancy.vacancy_id,
                    title=vacancy.title,
                    employer_name=vacancy.employer_name,
                    state=record.state,
                    resume_id=slot.resume_id,
                    tier1_score=t1.score,
                    judge_score=report.deterministic_score,
                    reason=exc.reason,
                )

            if self.holding_resolver is not None:
                hkey = self.holding_resolver.resolve_holding(vacancy.employer_id, vacancy.employer_name)
                if hkey != vacancy.employer_id:
                    self.repository.set_employer_cooldown(
                        hkey, vacancy.vacancy_id, cd_until, reason="AWAITING_APPROVAL_EMPLOYER_GUARD"
                    )
            if self.notifier is not None and review_files is None:
                self.notifier.preview(vacancy, report.deterministic_score, draft.cover_letter)
                if not abstain_hitl and self.notifier.request_approval(
                    vacancy, report.deterministic_score, draft.cover_letter
                ):
                    record = self.approve_draft(
                        vacancy.vacancy_id, now=ref_now, profile=profile,
                        expected_revision=review_draft(record)["revision"],
                    )
                    reason = "HUMAN_APPROVED"
            return PipelineItemResult(
                vacancy_id=vacancy.vacancy_id,
                title=vacancy.title,
                employer_name=vacancy.employer_name,
                state=record.state,
                resume_id=slot.resume_id,
                tier1_score=t1.score,
                judge_score=report.deterministic_score,
                reason=report.bucket.value if reason == "HITL_QUEUE_READY" else reason,
                artifact_path=artifact_path,
            )

        return self._send_guarded(record, vacancy, draft, report, ref_now)

    def run_batch(
        self,
        vacancies: list[Vacancy],
        profile: CandidateProfile,
        now: datetime | None = None,
    ) -> list[PipelineItemResult]:
        results: list[PipelineItemResult] = []
        for vacancy in vacancies:
            res = self.process_vacancy(vacancy, profile, now=now, batch_vacancies=vacancies)
            results.append(res)
            if res.stop_cycle:
                break
        return results

    def _verify_and_consume_mandate(
        self,
        record: ApplicationRecord,
        ref_now: datetime,
        mandate: ApprovalMandate | None,
        draft_revision: str,
    ) -> ApprovalMandate:
        if self.mandate_authority is None:
            raise MandateError("MANDATE_AUTHORITY_MISSING", "MandateAuthority не настроен (fail-closed)")
        consume_fn = getattr(self.repository, "consume_nonce", None)
        if not callable(consume_fn):
            raise MandateError("NONCE_STORE_UNAVAILABLE", "Репозиторий не поддерживает consume_nonce")
        eff_mandate = (
            self.mandate_authority.issue(
                record.vacancy_id,
                record.resume_id or "default",
                record.cover_letter or "",
                draft_revision=draft_revision,
                now=ref_now,
            )
            if mandate is None
            else mandate
        )
        if eff_mandate.vacancy_id != record.vacancy_id or eff_mandate.resume_id != record.resume_id:
            raise MandateError("MANDATE_TARGET_MISMATCH", "Мандат выдан для другой вакансии или резюме")
        self.mandate_authority.verify_and_consume(
            eff_mandate,
            record.cover_letter or "",
            consume_nonce=consume_fn,
            draft_revision=draft_revision,
            now=ref_now,
        )
        return eff_mandate

    @contextmanager
    def _transaction(self) -> Iterator[None]:
        transaction = getattr(self.repository, "transaction", None)
        if callable(transaction):
            with transaction():
                yield
        else:
            yield

    @contextmanager
    def _review_transaction(
        self, record: ApplicationRecord, vacancy: Vacancy, draft: ApplicationDraft, report: JudgeReport,
        *, previous: ApplicationRecord | None = None, enclosing: ExitStack | None = None,
    ) -> Iterator[None]:
        # Файлы восстанавливаются и при ошибке выхода из SQLite-транзакции.
        with ExitStack() as local_files, self._transaction():
            artifacts = enclosing if enclosing is not None else local_files
            if previous is not None and self.repository.get_application(vacancy.vacancy_id) != previous:
                raise DraftChangedError("Карточка изменилась во время подготовки. Обновите очередь.")
            stage = getattr(self.submitter, "stage_review", None)
            publish: Callable[[], None] | None = None
            if callable(stage):
                record.review_artifact_path, publish = artifacts.enter_context(stage(vacancy, draft, report))
            else:
                _, record.review_artifact_path = self.submitter.prepare_or_submit(vacancy, draft, report, approve=False)
            yield
            if publish is not None:
                publish()

    def _load_application(self, vacancy_id: str, required: ApplicationState) -> ApplicationRecord:
        record = self.repository.get_application(vacancy_id)
        if record is None:
            raise KeyError(f"Отклик не найден: {vacancy_id}")
        if record.state is not required:
            raise IllegalStateTransitionError(record.state.value, required.value, "UNEXPECTED_DRAFT_STATE")
        return record

    def _approve(
        self, record: ApplicationRecord, now: datetime, mandate: ApprovalMandate | None,
        profile: CandidateProfile | None, expected_revision: str | None,
    ) -> ApprovalMandate:
        review = review_draft(record, profile)
        if review["status"] != "ready" or not record.lint_passed:
            raise DraftChangedError("Обновите черновик и сверьте его с текущим резюме.")
        if expected_revision is not None and expected_revision != review["revision"]:
            raise DraftChangedError("Письмо изменилось. Обновите очередь и проверьте текст заново.")
        verified = self._verify_and_consume_mandate(record, now, mandate, review["revision"])
        self._record_transition(
            record, ApplicationState.APPROVED, "HUMAN_APPROVED", now=now,
            metadata={"mandate_id": verified.mandate_id},
        )
        return verified

    def approve_draft(
        self,
        vacancy_id: str,
        now: datetime | None = None,
        *,
        mandate: ApprovalMandate | None = None,
        profile: CandidateProfile | None = None,
        expected_revision: str | None = None,
    ) -> ApplicationRecord:
        """Сверка версии, расходование мандата и одобрение проходят в одной транзакции."""
        with self._transaction():
            record = self._load_application(vacancy_id, ApplicationState.AWAITING_APPROVAL)
            self._approve(record, now or utc_now(), mandate, profile, expected_revision)
        return record

    def redraft_awaiting(
        self,
        vacancy: Vacancy,
        profile: CandidateProfile,
        now: datetime | None = None,
        *,
        letter_style: str | None = None,
        reselect_slot: bool = False,
        selected_fact_ids: frozenset[str] | None = None,
        expected_revision: str | None = None,
    ) -> ApplicationRecord:
        """Безопасно перегенерирует черновик и карточку ревью для `AWAITING_APPROVAL` без смены статуса и квоты."""
        ref_now = now or utc_now()
        record = self._load_application(vacancy.vacancy_id, ApplicationState.AWAITING_APPROVAL)
        previous = dataclasses.replace(record)
        if expected_revision is not None or selected_fact_ids is not None:
            review = review_draft(record, profile)
            if review["status"] != "ready" or expected_revision != review["revision"]:
                raise DraftChangedError("Перед обновлением письма проверьте актуальную карточку.")
        if selected_fact_ids is not None:
            if not selected_fact_ids or not selected_fact_ids <= {item["fact_id"] for item in review["evidence"]}:
                raise ValueError("Оставьте хотя бы один пример из текущего письма.")
            if reselect_slot or letter_style:
                raise ValueError("Сначала выберите резюме и стиль, затем уточните состав письма.")
            letter_style = record.letter_style
        selection = self.slot_selector.select(vacancy, profile, now=ref_now)
        slot = selection.selected_slot if reselect_slot or not record.resume_id else profile.get_slot(record.resume_id)
        chosen_style = (letter_style or "").strip()
        if not chosen_style:
            if self.bandit_router is not None and hasattr(self.repository, "bandit_get_arms"):
                slot_arms = [
                    a for a in self.repository.bandit_get_arms() if a.resume_id == slot.resume_id
                ]
                if slot_arms:
                    picked, _ = self.bandit_router.select_arm(slot_arms)
                    chosen_style = picked.letter_style
            if not chosen_style:
                chosen_style = record.letter_style or "direct_tech_bullets"
        report = self.judge.evaluate(vacancy, slot, profile)
        if report.deterministic_score is None:
            raise ValueError(report.summary_50_words)
        if report.cutoff_failed:
            raise ValueError("Новое резюме не проходит обязательные условия вакансии.")
        draft = self.cover_letter_gen.draft(
            vacancy,
            slot,
            report,
            profile,
            letter_style=chosen_style,
            selected_fact_ids=selected_fact_ids,
        )
        if not draft.lint_result.passed:
            raise ValueError(f"ANTI_SLOP_FAILED: {'; '.join(draft.lint_result.issues)}")
        if self.policy.enable_palermo_veto:
            veto = self.veto_gate.inspect(vacancy, draft, report, now=ref_now)
            if not veto.allowed:
                raise ValueError(f"PALERMO_VETO: {'; '.join(veto.veto_reasons)}")
        if self.enable_notary_gate:
            notary_policy = (
                dataclasses.replace(self.policy, mode=ExecutionMode.APPROVAL)
                if (
                    self.policy.mode is ExecutionMode.AUTO
                    and not (self.policy.enable_real_apply and self.policy.auto_apply_enabled)
                )
                else self.policy
            )
            notary_report = verify_application_package(
                [vacancy], notary_policy, drafts=[draft], profile=profile, now=ref_now
            )
            if not notary_report.passed:
                codes = ", ".join(v.code for v in notary_report.violations if not v.advisory)
                raise ValueError(f"NOTARY_REJECTED: {codes}")
        record.report_json = serialize_report(report, selection.candidates, profile, draft)
        record.fit_bucket = report.bucket
        record.cutoff_failed = report.cutoff_failed
        record.resume_id = slot.resume_id
        record.letter_style = chosen_style
        record.judge_score = report.deterministic_score
        record.cover_letter = draft.cover_letter
        record.lint_passed = draft.lint_result.passed
        with self._review_transaction(record, vacancy, draft, report, previous=previous):
            self._record_transition(
                record, ApplicationState.AWAITING_APPROVAL, "DRAFT_REGENERATED", now=ref_now,
                metadata={
                    "assessment": assessment_summary(report),
                    "resume_id": slot.resume_id,
                    "letter_style": chosen_style,
                    "chars": len(draft.cover_letter),
                },
            )
        return record

    def _confirm(self, record: ApplicationRecord, now: datetime, mandate_id: str | None = None) -> None:
        payload = {"resume_id": record.resume_id}
        if mandate_id is not None:
            payload["mandate_id"] = mandate_id
        self._record_transition(
            record, ApplicationState.SUBMITTED, "HUMAN_CONFIRMED_SUBMIT", now=now,
            seen=(record.vacancy_id, "applied", self._applied_ttl_sec(), now),
            cooldown=(
                record.employer_id, record.vacancy_id,
                now + timedelta(days=self.policy.employer_cooldown_days), "APPLICATION_SUBMITTED",
            ),
            outbox=(
                f"submit:{record.vacancy_id}", "APPLICATION_SUBMITTED", record.vacancy_id, payload, now,
            ),
        )

    def _approved_record(self, vacancy_id: str, expected_revision: str | None) -> ApplicationRecord:
        record = self._load_application(vacancy_id, ApplicationState.APPROVED)
        if expected_revision is not None and approval_revision(record) != expected_revision:
            raise DraftChangedError("Одобрение изменилось. Обновите очередь.")
        return record

    def revoke_approval(
        self, vacancy_id: str, *, expected_revision: str, now: datetime | None = None,
    ) -> ApplicationRecord:
        """Вернуть неотправленное письмо на проверку без расходования квоты."""
        if not expected_revision:
            raise DraftChangedError("Укажите версию одобрения.")
        with self._transaction():
            record = self._approved_record(vacancy_id, expected_revision)
            renew_review(record)
            self._record_transition(record, ApplicationState.AWAITING_APPROVAL, "APPROVAL_REVOKED", now=now)
        return record

    def confirm_submitted(
        self, vacancy_id: str, now: datetime | None = None, *, expected_revision: str | None = None,
    ) -> ApplicationRecord:
        """Шаг 2. Учесть ручную отправку на hh.ru после одобрения."""
        ref_now = now or utc_now()
        with self._transaction():
            record = self._approved_record(vacancy_id, expected_revision)
            self._check_budgets(ref_now)
            self._confirm(record, ref_now)
        self.daily_limiter.record(ref_now.timestamp())
        return record

    def approve_and_submit(
        self,
        vacancy_id: str,
        now: datetime | None = None,
        *,
        mandate: ApprovalMandate | None = None,
    ) -> ApplicationRecord:
        """Совместимость с интеграциями, где человек уже подтвердил оба действия."""
        ref_now = now or utc_now()
        with self._transaction():
            record = self._load_application(vacancy_id, ApplicationState.AWAITING_APPROVAL)
            self._check_budgets(ref_now)
            verified = self._approve(record, ref_now, mandate, None, None)
            self._confirm(record, ref_now, verified.mandate_id)
        self.daily_limiter.record(ref_now.timestamp())
        return record
