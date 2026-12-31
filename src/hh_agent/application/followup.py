"""График follow-up напоминаний и черновики писем строго в режиме HITL (draft-only)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from hh_agent.domain.models import ApplicationRecord, ApplicationState, CandidateProfile, utc_now

from .claim_verifier import ClaimVerifier
from .pii import PIIRedactor
from .story_bank import StoryBank

_ACTIVE_FOLLOWUP_STATES = frozenset(
    {
        ApplicationState.SUBMITTED,
        ApplicationState.VIEWED,
        ApplicationState.CHAT_AI_FOLLOWUP,
        ApplicationState.INVITED,
    }
)


@dataclass(frozen=True)
class FollowupRule:
    stage: str
    delay_days: int
    action_code: str
    title: str


@dataclass(frozen=True)
class FollowupAction:
    vacancy_id: str
    action_code: str
    stage: str
    due_at: str
    overdue_days: int
    title: str
    auto_send: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "vacancy_id": self.vacancy_id,
            "action_code": self.action_code,
            "stage": self.stage,
            "due_at": self.due_at,
            "overdue_days": self.overdue_days,
            "title": self.title,
            "auto_send": self.auto_send,
        }


DEFAULT_FOLLOWUP_RULES: tuple[FollowupRule, ...] = (
    FollowupRule("SUBMITTED", 3, "FIRST_FOLLOWUP", "Первый follow-up после отправки (3 дня без ответа)"),
    FollowupRule("INVITED", 7, "INTERVIEW_DEBRIEF", "Дебриф и уточнение статуса после интервью (7 дней тишины)"),
    FollowupRule(
        "OFFER_STAGE",
        14,
        "COMPETING_OFFER_LEVERAGE",
        "Уточнение решения по офферу / учёт альтернативных предложений (14 дней тишины)",
    ),
)


def _scrub_pii(text: str, profile: CandidateProfile) -> str:
    cleaned = text
    for secret in (profile.full_name, profile.email, profile.phone, profile.telegram):
        if secret.strip():
            cleaned = cleaned.replace(secret.strip(), "[redacted]")
    return PIIRedactor(extra_names=(profile.full_name,) if profile.full_name else ()).redact(cleaned).text


class FollowupCadence:
    """Рассчитывает сроки напоминаний и готовит черновики без автоматической отправки."""

    def __init__(self, rules: Sequence[FollowupRule] = DEFAULT_FOLLOWUP_RULES) -> None:
        self.rules: tuple[FollowupRule, ...] = tuple(rules)

    def compute_followup_schedule(
        self,
        application: ApplicationRecord,
        *,
        now: datetime | None = None,
        stage_override: str | None = None,
    ) -> list[FollowupAction]:
        if application.state is ApplicationState.PAUSED_HUMAN_ACTION:
            return []
        if application.state not in _ACTIVE_FOLLOWUP_STATES:
            return []

        ref_now = now or utc_now()
        if stage_override == "OFFER_STAGE":
            stage = "OFFER_STAGE"
            anchor = application.updated_at or application.submitted_at or application.created_at
        elif application.state is ApplicationState.INVITED:
            stage = "INVITED"
            anchor = application.updated_at or application.submitted_at or application.created_at
        else:
            stage = "SUBMITTED"
            anchor = application.submitted_at or application.updated_at or application.created_at

        actions: list[FollowupAction] = []
        for rule in self.rules:
            if rule.stage != stage:
                continue
            due_dt = anchor + timedelta(days=rule.delay_days)
            overdue = max(0, int((ref_now - due_dt).total_seconds() // 86400))
            actions.append(
                FollowupAction(
                    vacancy_id=application.vacancy_id,
                    action_code=rule.action_code,
                    stage=rule.stage,
                    due_at=due_dt.isoformat(),
                    overdue_days=overdue,
                    title=rule.title,
                    auto_send=False,
                )
            )
        return actions

    def generate_followup_draft(
        self,
        application: ApplicationRecord,
        action: FollowupAction,
        profile: CandidateProfile,
        story_bank: StoryBank | None = None,
    ) -> dict[str, Any]:
        if application.state is ApplicationState.PAUSED_HUMAN_ACTION:
            raise ValueError("FOLLOWUP_BLOCKED_BY_PAUSE")

        facts = list(profile.evidence_facts)
        if application.resume_id:
            try:
                slot = profile.get_slot(application.resume_id)
                slot_facts = profile.facts_for_slot(slot)
                if slot_facts:
                    facts = slot_facts
            except KeyError:
                pass
        if not facts:
            raise ValueError("NO_EVIDENCE_FACTS")

        cited_facts = facts[:1]
        if story_bank is not None and story_bank.stories:
            picked = story_bank.select_stories_for_question(action.title, n=1)
            if picked:
                fact_map = {f.fact_id: f for f in profile.evidence_facts}
                story_facts = [fact_map[fid] for fid in picked[0].fact_ids if fid in fact_map]
                if story_facts:
                    cited_facts = story_facts[:2]

        body_evidence = " ".join(f.exact_claim.strip() for f in cited_facts if f.exact_claim.strip())
        if action.action_code == "INTERVIEW_DEBRIEF":
            intro = "Здравствуйте! Благодарю за встречу. Подскажите, пожалуйста, на каком этапе находится решение."
        elif action.action_code == "COMPETING_OFFER_LEVERAGE":
            intro = "Здравствуйте! У меня приближаются сроки решения по другим переговорам, буду признателен за обновление."
        else:
            intro = "Здравствуйте! Направляю короткое напоминание по своему отклику и остаюсь на связи."

        raw_draft = f"{intro} {body_evidence}".strip()
        check = ClaimVerifier().verify(body_evidence, cited_facts)
        if not check.passed:
            raise ValueError(f"FOLLOWUP_UNGROUNDED:{','.join(check.issues)}")

        return {
            "vacancy_id": application.vacancy_id,
            "action_code": action.action_code,
            "stage": action.stage,
            "due_at": action.due_at,
            "draft_only": True,
            "auto_send": False,
            "cited_fact_ids": [f.fact_id for f in cited_facts],
            "draft_text": _scrub_pii(raw_draft, profile),
            "zero_pii": True,
        }
