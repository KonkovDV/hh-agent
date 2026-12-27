"""ApplicationPipeline: оркестратор полного жизненного цикла отклика с SOTA Safety Harness."""

from __future__ import annotations

import dataclasses
import json
import secrets
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from hh_agent.domain.errors import (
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
    StateEvent,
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
        manual_approval: bool = False,
    ) -> PipelineItemResult:
        ts = ref_now.timestamp()

        if not self.policy.enable_real_apply:
            _, artifact_path = self.submitter.prepare_or_submit(vacancy, draft, report, approve=False)
            record.review_artifact_path = artifact_path
            cd_until = ref_now + timedelta(days=self.policy.employer_cooldown_days)
            self._record_transition(
                record,
                ApplicationState.AWAITING_APPROVAL,
                "REAL_APPLY_GUARD_OFF",
                now=ref_now,
                cooldown=(vacancy.employer_id, vacancy.vacancy_id, cd_until, "AWAITING_APPROVAL_EMPLOYER_GUARD"),
            )
            if self.holding_resolver is not None:
                hkey = self.holding_resolver.resolve_holding(vacancy.employer_id, vacancy.employer_name)
                if hkey != vacancy.employer_id:
                    self.repository.set_employer_cooldown(
                        hkey, vacancy.vacancy_id, cd_until, reason="AWAITING_APPROVAL_EMPLOYER_GUARD"
                    )
            return PipelineItemResult(
                vacancy_id=vacancy.vacancy_id,
                title=vacancy.title,
                employer_name=vacancy.employer_name,
                state=record.state,
                resume_id=draft.resume_id,
                tier1_score=record.tier1_score,
                judge_score=report.deterministic_score,
                reason="REAL_APPLY_GUARD_OFF",
                artifact_path=artifact_path,
            )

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
            "HUMAN_APPROVED" if manual_approval else "AUTO_APPROVED_BY_POLICY",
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

    def _effective_mode(self) -> ExecutionMode:
        # Обратная совместимость: если старые конфиги явно передали require_hitl_approval=False без смены mode
        if not self.policy.require_hitl_approval and self.policy.mode is ExecutionMode.APPROVAL:
            return ExecutionMode.AUTO
        return self.policy.mode

    def process_vacancy(
        self,
        vacancy: Vacancy,
        profile: CandidateProfile,
        now: datetime | None = None,
        *,
        batch_vacancies: list[Vacancy] | None = None,
    ) -> PipelineItemResult:
        ref_now = now or utc_now()
        self.repository.upsert_vacancy(vacancy)

        existing = self.repository.get_application(vacancy.vacancy_id)
        if existing is not None and existing.state != ApplicationState.COOLDOWN_DEFERRED:
            return PipelineItemResult(
                vacancy_id=vacancy.vacancy_id,
                title=vacancy.title,
                employer_name=vacancy.employer_name,
                state=existing.state,
                resume_id=existing.resume_id,
                tier1_score=existing.tier1_score,
                judge_score=existing.judge_score,
                reason="SKIPPED_DUPLICATE",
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
            self._record_transition(record, t0.target_state, t0.reason)
            if t0.target_state == ApplicationState.HARD_FILTERED:
                self.repository.mark_seen(
                    vacancy.vacancy_id, t0.reason, self._filtered_ttl_sec(), now=ref_now
                )
            elif t0.target_state == ApplicationState.PAUSED_HUMAN_ACTION:
                action_url = vacancy.response_url or vacancy.hh_url
                self.repository.add_manual_queue(
                    vacancy.vacancy_id,
                    t0.reason,
                    preview=f"{vacancy.title} — {vacancy.employer_name}",
                    action_url=action_url,
                    now=ref_now,
                )
                self.repository.mark_seen(
                    vacancy.vacancy_id, "manual_queue", self._applied_ttl_sec(), now=ref_now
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
        record.report_json = json.dumps(
            {
                "deterministic_score": report.deterministic_score,
                "mandatory_pass_ratio": report.mandatory_pass_ratio,
                "cutoff_failed": report.cutoff_failed,
                "bucket": report.bucket.value,
                "rubric_warnings": report.rubric_warnings,
                "not_checked": report.not_checked,
                "verification_lift": report.verification_lift,
                "summary_50_words": report.summary_50_words,
                "slot_candidates": slot_selection.candidates,
                "evaluations": [
                    {
                        "criterion_id": e.criterion_id,
                        "criterion_text": e.criterion_text,
                        "verdict": e.verdict.value,
                        "cited_fact_ids": list(e.cited_fact_ids),
                        "verbatim_quote": e.verbatim_quote,
                        "rubric_flags": list(e.rubric_flags),
                    }
                    for e in report.evaluations
                ],
                "proactive_chat_gaps": report.proactive_chat_gaps,
            },
            ensure_ascii=False,
        )

        if report.cutoff_failed or report.bucket == FitBucket.SKIP:
            reason = "CUTOFF_VETO" if report.cutoff_failed else f"JUDGE_SKIP ({report.deterministic_score:.2f})"
            self._record_transition(record, ApplicationState.JUDGE_REJECTED, reason)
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

        # 5. Cover Letter (OSINT + Thompson Sampling при подключении) + Anti-Slop Linter (6 проверок)
        osint_hint: str | None = None
        if self.osint_engine is not None:
            dossier = self.osint_engine.analyze(
                vacancy, batch_vacancies or [vacancy], now=ref_now
            )
            osint_hint = dossier.sniper_brief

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
            osint_hint=osint_hint,
        )
        record.letter_style = letter_style
        record.cover_letter = draft.cover_letter
        record.lint_passed = draft.lint_result.passed
        self._record_transition(record, ApplicationState.DRAFTED, "DRAFT_CREATED", now=ref_now)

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

        # 5b. Независимый Red-Team Veto Gate (Palermo из GPTHEIST)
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

        # 5c. Независимый fail-closed Notary Gate (SynAPS-RepairFlow + AeroBIM OFF == ON)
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

        mode = self._effective_mode()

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

        # 6b. Режим APPROVAL, скор ниже порога или Selective Abstention (пограничная неопределённость)
        abstain_hitl = bool(report.abstain_borderline)
        needs_approval = (
            mode is ExecutionMode.APPROVAL
            or report.deterministic_score < self.policy.auto_min_score
            or abstain_hitl
        )
        if needs_approval:
            hitl_reason = "ABSTAIN_BORDERLINE_UNCERTAINTY" if abstain_hitl else report.bucket.value
            if self.notifier is not None:
                self.notifier.preview(vacancy, report.deterministic_score, draft.cover_letter)
                if not abstain_hitl and self.notifier.request_approval(
                    vacancy, report.deterministic_score, draft.cover_letter
                ):
                    return self._send_guarded(record, vacancy, draft, report, ref_now, manual_approval=True)
            try:
                _, artifact_path = self.submitter.prepare_or_submit(
                    vacancy, draft, report, approve=False
                )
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

            record.review_artifact_path = artifact_path
            cd_until = ref_now + timedelta(days=self.policy.employer_cooldown_days)
            self._record_transition(
                record,
                ApplicationState.AWAITING_APPROVAL,
                "ABSTAIN_BORDERLINE_UNCERTAINTY" if abstain_hitl else "HITL_QUEUE_READY",
                now=ref_now,
                cooldown=(vacancy.employer_id, vacancy.vacancy_id, cd_until, "AWAITING_APPROVAL_EMPLOYER_GUARD"),
            )
            if self.holding_resolver is not None:
                hkey = self.holding_resolver.resolve_holding(vacancy.employer_id, vacancy.employer_name)
                if hkey != vacancy.employer_id:
                    self.repository.set_employer_cooldown(
                        hkey, vacancy.vacancy_id, cd_until, reason="AWAITING_APPROVAL_EMPLOYER_GUARD"
                    )
            return PipelineItemResult(
                vacancy_id=vacancy.vacancy_id,
                title=vacancy.title,
                employer_name=vacancy.employer_name,
                state=record.state,
                resume_id=slot.resume_id,
                tier1_score=t1.score,
                judge_score=report.deterministic_score,
                reason=hitl_reason,
                artifact_path=artifact_path,
            )

        # 6c. Режим AUTO — требует ОБА guard-флага (enable_real_apply И auto_apply_enabled)
        if not (self.policy.enable_real_apply and self.policy.auto_apply_enabled):
            if self.notifier is not None:
                self.notifier.preview(vacancy, report.deterministic_score, draft.cover_letter)
            _, artifact_path = self.submitter.prepare_or_submit(vacancy, draft, report, approve=False)
            record.review_artifact_path = artifact_path
            self._record_transition(record, ApplicationState.AWAITING_APPROVAL, "AUTO_GUARDS_OFF")
            self.repository.set_employer_cooldown(
                vacancy.employer_id,
                vacancy.vacancy_id,
                ref_now + timedelta(days=self.policy.employer_cooldown_days),
                reason="AWAITING_APPROVAL_EMPLOYER_GUARD",
            )
            return PipelineItemResult(
                vacancy_id=vacancy.vacancy_id,
                title=vacancy.title,
                employer_name=vacancy.employer_name,
                state=record.state,
                resume_id=slot.resume_id,
                tier1_score=t1.score,
                judge_score=report.deterministic_score,
                reason="AUTO_GUARDS_OFF",
                artifact_path=artifact_path,
            )

        return self._send_guarded(record, vacancy, draft, report, ref_now, manual_approval=False)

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
                now=ref_now,
            )
            if mandate is None
            else mandate
        )
        self.mandate_authority.verify_and_consume(
            eff_mandate,
            record.cover_letter or "",
            consume_nonce=consume_fn,
            now=ref_now,
        )
        return eff_mandate

    def approve_draft(
        self,
        vacancy_id: str,
        now: datetime | None = None,
        *,
        mandate: ApprovalMandate | None = None,
    ) -> ApplicationRecord:
        """Шаг 1 двухфазного HITL: криптографически одобрить черновик без списания суточной квоты."""
        ref_now = now or utc_now()
        record = self.repository.get_application(vacancy_id)
        if record is None:
            raise KeyError(f"Отклик не найден: {vacancy_id}")
        verified = self._verify_and_consume_mandate(record, ref_now, mandate)
        self._record_transition(
            record,
            ApplicationState.APPROVED,
            "HUMAN_APPROVED",
            now=ref_now,
            metadata={"mandate_id": verified.mandate_id},
        )
        return record

    def _run_in_tx(self, fn: Any) -> None:
        tx_fn = getattr(self.repository, "transaction", None)
        if callable(tx_fn):
            with tx_fn():
                fn()
        else:
            fn()

    def redraft_awaiting(
        self,
        vacancy: Vacancy,
        profile: CandidateProfile,
        now: datetime | None = None,
        *,
        letter_style: str | None = None,
        reselect_slot: bool = False,
    ) -> ApplicationRecord:
        """Безопасно перегенерирует черновик и карточку ревью для `AWAITING_APPROVAL` без смены статуса и квоты."""
        ref_now = now or utc_now()
        record = self.repository.get_application(vacancy.vacancy_id)
        if record is None:
            raise KeyError(f"Отклик не найден: {vacancy.vacancy_id}")
        if record.state is not ApplicationState.AWAITING_APPROVAL:
            raise IllegalStateTransitionError(
                record.state.value,
                record.state.value,
                "REDRAFT_REQUIRES_AWAITING_APPROVAL",
            )
        if reselect_slot or not record.resume_id:
            slot = self.slot_selector.select(vacancy, profile, now=ref_now).selected_slot
        else:
            slot = profile.get_slot(record.resume_id)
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
        osint_hint: str | None = None
        if self.osint_engine is not None:
            osint_hint = self.osint_engine.analyze(vacancy, [vacancy], now=ref_now).sniper_brief
        draft = self.cover_letter_gen.draft(
            vacancy,
            slot,
            report,
            profile,
            letter_style=chosen_style,
            osint_hint=osint_hint,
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
        _, artifact_path = self.submitter.prepare_or_submit(vacancy, draft, report, approve=False)
        record.resume_id = slot.resume_id
        record.letter_style = chosen_style
        record.judge_score = report.deterministic_score
        record.cover_letter = draft.cover_letter
        record.lint_passed = draft.lint_result.passed
        record.review_artifact_path = artifact_path
        record.updated_at = ref_now

        def _commit() -> None:
            event = StateEvent(
                vacancy_id=record.vacancy_id,
                from_state=ApplicationState.AWAITING_APPROVAL,
                to_state=ApplicationState.AWAITING_APPROVAL,
                reason="DRAFT_REGENERATED",
                metadata={
                    "resume_id": slot.resume_id,
                    "letter_style": chosen_style,
                    "chars": len(draft.cover_letter),
                },
                created_at=ref_now,
            )
            atomic_fn = getattr(self.repository, "commit_transition_atomic", None)
            if callable(atomic_fn):
                atomic_fn(record, event)
            else:
                self.repository.save_application(record)
                self.repository.append_event(event)

        self._run_in_tx(_commit)
        return record

    def confirm_submitted(
        self,
        vacancy_id: str,
        now: datetime | None = None,
    ) -> ApplicationRecord:
        """Шаг 2 двухфазного HITL: подтвердить фактическую ручную отправку на hh.ru (`APPROVED -> SUBMITTED`)."""
        ref_now = now or utc_now()
        record = self.repository.get_application(vacancy_id)
        if record is None:
            raise KeyError(f"Отклик не найден: {vacancy_id}")
        if record.state is not ApplicationState.APPROVED:
            raise IllegalStateTransitionError(
                record.state.value,
                ApplicationState.SUBMITTED.value,
                "CONFIRM_REQUIRES_APPROVED",
            )
        self._check_budgets(ref_now)
        cd_until = ref_now + timedelta(days=self.policy.employer_cooldown_days)

        def _commit() -> None:
            self._record_transition(
                record,
                ApplicationState.SUBMITTED,
                "HUMAN_CONFIRMED_SUBMIT",
                now=ref_now,
                seen=(vacancy_id, "applied", self._applied_ttl_sec(), ref_now),
                cooldown=(record.employer_id, record.vacancy_id, cd_until, "APPLICATION_SUBMITTED"),
                outbox=(
                    f"submit:{vacancy_id}",
                    "APPLICATION_SUBMITTED",
                    vacancy_id,
                    {"resume_id": record.resume_id},
                    ref_now,
                ),
            )

        self._run_in_tx(_commit)
        self.daily_limiter.record(ref_now.timestamp())
        return record

    def approve_and_submit(
        self,
        vacancy_id: str,
        now: datetime | None = None,
        *,
        mandate: ApprovalMandate | None = None,
    ) -> ApplicationRecord:
        ref_now = now or utc_now()
        record = self.repository.get_application(vacancy_id)
        if record is None:
            raise KeyError(f"Отклик не найден: {vacancy_id}")
        self._check_budgets(ref_now)
        verified = self._verify_and_consume_mandate(record, ref_now, mandate)
        cd_until = ref_now + timedelta(days=self.policy.employer_cooldown_days)

        def _commit() -> None:
            self._record_transition(
                record,
                ApplicationState.APPROVED,
                "HUMAN_APPROVED",
                now=ref_now,
                metadata={"mandate_id": verified.mandate_id},
            )
            self._record_transition(
                record,
                ApplicationState.SUBMITTED,
                "HUMAN_CONFIRMED_SUBMIT",
                now=ref_now,
                seen=(vacancy_id, "applied", self._applied_ttl_sec(), ref_now),
                cooldown=(record.employer_id, record.vacancy_id, cd_until, "APPLICATION_SUBMITTED"),
                outbox=(
                    f"submit:{vacancy_id}",
                    "APPLICATION_SUBMITTED",
                    vacancy_id,
                    {
                        "resume_id": record.resume_id,
                        "mandate_id": verified.mandate_id,
                    },
                    ref_now,
                ),
            )

        self._run_in_tx(_commit)
        self.daily_limiter.record(ref_now.timestamp())
        return record
