"""Тесты конечного автомата ApplicationStateMachine."""

from __future__ import annotations

import pytest

from hh_agent.domain.errors import IllegalStateTransitionError
from hh_agent.domain.models import ApplicationRecord, ApplicationState
from hh_agent.domain.state_machine import TERMINAL_STATES, ApplicationStateMachine


def test_valid_hitl_lifecycle() -> None:
    record = ApplicationRecord(vacancy_id="v1", employer_id="e1")
    e1 = ApplicationStateMachine.transition(record, ApplicationState.DRAFTED, "ok")
    assert e1.from_state == ApplicationState.DISCOVERED
    assert record.state == ApplicationState.DRAFTED

    ApplicationStateMachine.transition(record, ApplicationState.AWAITING_APPROVAL, "hitl")
    ApplicationStateMachine.transition(record, ApplicationState.APPROVED, "user ok")
    ApplicationStateMachine.transition(record, ApplicationState.SUBMITTED, "sent")
    assert record.submitted_at is not None

    ApplicationStateMachine.transition(record, ApplicationState.CHAT_AI_FOLLOWUP, "ai q")
    ApplicationStateMachine.transition(record, ApplicationState.INVITED, "invite")
    assert record.state == ApplicationState.INVITED


def test_illegal_transition_raises() -> None:
    record = ApplicationRecord(vacancy_id="v2", employer_id="e2")
    with pytest.raises(IllegalStateTransitionError):
        ApplicationStateMachine.transition(record, ApplicationState.SUBMITTED, "skip approval")


def test_terminal_states_block_further_transitions() -> None:
    for term in TERMINAL_STATES:
        record = ApplicationRecord(vacancy_id="vt", employer_id="et", state=term)
        with pytest.raises(IllegalStateTransitionError):
            ApplicationStateMachine.transition(record, ApplicationState.DRAFTED, "reopen")


def test_pause_and_resume_flow() -> None:
    record = ApplicationRecord(vacancy_id="vp", employer_id="ep")
    ApplicationStateMachine.transition(record, ApplicationState.PAUSED_HUMAN_ACTION, "EMPLOYER_TEST_REQUIRED")
    assert record.pause_reason == "EMPLOYER_TEST_REQUIRED"
    ApplicationStateMachine.transition(record, ApplicationState.SUBMITTED, "done manually")
    assert record.pause_reason is None
    assert record.state == ApplicationState.SUBMITTED
