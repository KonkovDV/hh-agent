"""Конечный автомат (FSM) жизненного цикла отклика."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from .errors import IllegalStateTransitionError
from .models import ApplicationRecord, ApplicationState, StateEvent, utc_now

ALLOWED_TRANSITIONS: dict[ApplicationState, frozenset[ApplicationState]] = {
    ApplicationState.DISCOVERED: frozenset(
        {
            ApplicationState.HARD_FILTERED,
            ApplicationState.TIER1_REJECTED,
            ApplicationState.JUDGE_REJECTED,
            ApplicationState.COOLDOWN_DEFERRED,
            ApplicationState.PAUSED_HUMAN_ACTION,
            ApplicationState.DRAFTED,
            ApplicationState.WITHDRAWN,
        }
    ),
    ApplicationState.COOLDOWN_DEFERRED: frozenset(
        {
            ApplicationState.DISCOVERED,
            ApplicationState.WITHDRAWN,
        }
    ),
    ApplicationState.DRAFTED: frozenset(
        {
            ApplicationState.AWAITING_APPROVAL,
            ApplicationState.APPROVED,
            ApplicationState.PAUSED_HUMAN_ACTION,
            ApplicationState.WITHDRAWN,
        }
    ),
    ApplicationState.AWAITING_APPROVAL: frozenset(
        {
            ApplicationState.AWAITING_APPROVAL,
            ApplicationState.APPROVED,
            ApplicationState.PAUSED_HUMAN_ACTION,
            ApplicationState.WITHDRAWN,
        }
    ),
    ApplicationState.PAUSED_HUMAN_ACTION: frozenset(
        {
            ApplicationState.DISCOVERED,
            ApplicationState.DRAFTED,
            ApplicationState.AWAITING_APPROVAL,
            ApplicationState.SUBMITTED,
            ApplicationState.WITHDRAWN,
        }
    ),
    ApplicationState.APPROVED: frozenset(
        {
            ApplicationState.AWAITING_APPROVAL,
            ApplicationState.SUBMITTED,
            ApplicationState.UNCERTAIN,
            ApplicationState.PAUSED_HUMAN_ACTION,
            ApplicationState.WITHDRAWN,
        }
    ),
    ApplicationState.UNCERTAIN: frozenset(
        {
            ApplicationState.VIEWED,
            ApplicationState.CHAT_AI_FOLLOWUP,
            ApplicationState.INVITED,
            ApplicationState.REJECTED,
            ApplicationState.WITHDRAWN,
        }
    ),
    ApplicationState.SUBMITTED: frozenset(
        {
            ApplicationState.VIEWED,
            ApplicationState.CHAT_AI_FOLLOWUP,
            ApplicationState.INVITED,
            ApplicationState.REJECTED,
            ApplicationState.WITHDRAWN,
        }
    ),
    ApplicationState.VIEWED: frozenset(
        {
            ApplicationState.CHAT_AI_FOLLOWUP,
            ApplicationState.INVITED,
            ApplicationState.REJECTED,
            ApplicationState.WITHDRAWN,
        }
    ),
    ApplicationState.CHAT_AI_FOLLOWUP: frozenset(
        {
            ApplicationState.VIEWED,
            ApplicationState.INVITED,
            ApplicationState.REJECTED,
            ApplicationState.WITHDRAWN,
        }
    ),
    ApplicationState.HARD_FILTERED: frozenset(),
    ApplicationState.TIER1_REJECTED: frozenset(),
    ApplicationState.JUDGE_REJECTED: frozenset(),
    ApplicationState.INVITED: frozenset(),
    ApplicationState.REJECTED: frozenset(),
    ApplicationState.WITHDRAWN: frozenset(),
}

TERMINAL_STATES: frozenset[ApplicationState] = frozenset(
    state for state, nxt in ALLOWED_TRANSITIONS.items() if not nxt
)


class ApplicationStateMachine:
    """Гарантирует валидность всех переходов и порождает журнал StateEvent."""

    @staticmethod
    def can_transition(from_state: ApplicationState, to_state: ApplicationState) -> bool:
        return to_state in ALLOWED_TRANSITIONS.get(from_state, frozenset())

    @staticmethod
    def transition(
        record: ApplicationRecord,
        to_state: ApplicationState,
        reason: str,
        metadata: dict[str, Any] | None = None,
        *,
        now: datetime | None = None,
    ) -> StateEvent:
        from_state = record.state
        regenerating = from_state is to_state is ApplicationState.AWAITING_APPROVAL
        revoking = from_state is ApplicationState.APPROVED and to_state is ApplicationState.AWAITING_APPROVAL
        if (
            not ApplicationStateMachine.can_transition(from_state, to_state)
            or regenerating != (reason == "DRAFT_REGENERATED")
            or revoking != (reason == "APPROVAL_REVOKED")
        ):
            raise IllegalStateTransitionError(from_state.value, to_state.value, reason)

        ts = now or utc_now()
        record.state = to_state
        record.updated_at = ts
        if to_state in {ApplicationState.SUBMITTED, ApplicationState.UNCERTAIN}:
            record.counts_toward_limit = True
            if record.submitted_at is None:
                record.submitted_at = ts
        if to_state == ApplicationState.PAUSED_HUMAN_ACTION:
            record.pause_reason = reason
        elif from_state is ApplicationState.PAUSED_HUMAN_ACTION or to_state in {
            ApplicationState.APPROVED, ApplicationState.SUBMITTED, ApplicationState.DRAFTED,
        }:
            record.pause_reason = None

        return StateEvent(
            vacancy_id=record.vacancy_id,
            from_state=from_state,
            to_state=to_state,
            reason=reason,
            metadata=metadata or {},
            created_at=ts,
        )
