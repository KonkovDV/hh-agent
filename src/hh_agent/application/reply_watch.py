"""Детерминированный классификатор ответов работодателя (Reply Watch, HITL)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum
from typing import Any

from hh_agent.domain.models import ApplicationRecord, ApplicationState


class ReplyCategory(str, Enum):
    INTERVIEW_INVITE = "INTERVIEW_INVITE"
    REJECTION = "REJECTION"
    REQUEST_MORE_INFO = "REQUEST_MORE_INFO"
    SALARY_QUESTION = "SALARY_QUESTION"
    GHOST = "GHOST"


@dataclass(frozen=True)
class ReplyClassification:
    category: ReplyCategory
    confidence: float
    matched_signals: tuple[str, ...]
    negated_signals: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "category": self.category.value,
            "confidence": self.confidence,
            "matched_signals": list(self.matched_signals),
            "negated_signals": list(self.negated_signals),
        }


@dataclass(frozen=True)
class TrackerUpdateSuggestion:
    vacancy_id: str
    current_state: str
    suggested_state: str
    category: ReplyCategory
    applied: bool
    requires_human_confirmation: bool
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "vacancy_id": self.vacancy_id,
            "current_state": self.current_state,
            "suggested_state": self.suggested_state,
            "category": self.category.value,
            "applied": self.applied,
            "requires_human_confirmation": self.requires_human_confirmation,
            "reason": self.reason,
        }


_NEG_WINDOW_RE = re.compile(r"\b(?:не|нет|без|пока\s+не|not|no|cannot|can't|unable|decline|declined)\b", re.IGNORECASE)
_INTERVIEW_TERMS = (
    "приглашаем",
    "пригласить",
    "собеседован",
    "интервью",
    "техническ",
    "выберите слот",
    "созвон",
    "interview",
    "invite",
    "schedule a call",
)
_REJECTION_TERMS = (
    "отказ",
    "к сожалению",
    "не готовы",
    "другого кандидата",
    "позиция закрыта",
    "не подходите",
    "не сможем",
    "unfortunately",
    "reject",
    "decided to move forward with another",
    "not proceed",
)
_SALARY_TERMS = (
    "зарплат",
    "ожидания по доходу",
    "ожидания по зп",
    "вилка",
    "на руки",
    "до вычета",
    "компенсац",
    "salary",
    "compensation",
    "expected pay",
    "gross",
    "net",
)
_INFO_TERMS = (
    "уточните",
    "подскажите",
    "пришлите",
    "расскажите подробнее",
    "портфолио",
    "дополнительн",
    "вопрос",
    "clarify",
    "share more",
    "could you",
    "details",
    "availability",
)
_SILENCE_MARKERS = ("", "тишина", "нет ответа", "no response", "silence")


def _find_hits(low: str, terms: tuple[str, ...]) -> tuple[list[str], list[str]]:
    positive: list[str] = []
    negated: list[str] = []
    for term in terms:
        pos = low.find(term)
        if pos < 0:
            continue
        prefix = low[max(0, pos - 28) : pos]
        if _NEG_WINDOW_RE.search(prefix):
            negated.append(term)
        else:
            positive.append(term)
    return positive, negated


class ReplyClassifier:
    """Классифицирует текст ответа работодателя без LLM и без автоизменения трекера."""

    def classify_reply(
        self,
        text: str,
        *,
        days_since_last_contact: int | None = None,
    ) -> ReplyClassification:
        raw = text.strip()
        low = raw.lower()
        if low in _SILENCE_MARKERS:
            if days_since_last_contact is not None and days_since_last_contact >= 30:
                return ReplyClassification(
                    category=ReplyCategory.GHOST,
                    confidence=0.95,
                    matched_signals=(f"SILENCE_{days_since_last_contact}_DAYS",),
                    negated_signals=(),
                )
            return ReplyClassification(
                category=ReplyCategory.REQUEST_MORE_INFO,
                confidence=0.0,
                matched_signals=("SILENCE_BELOW_30_DAYS",),
                negated_signals=(),
            )

        rej_pos, _ = _find_hits(low, _REJECTION_TERMS)
        int_pos, int_neg = _find_hits(low, _INTERVIEW_TERMS)
        sal_pos, _ = _find_hits(low, _SALARY_TERMS)
        info_pos, _ = _find_hits(low, _INFO_TERMS)

        # Отрицание приглашения («не готовы пригласить на собеседование») трактуется как отказ.
        if rej_pos or (int_neg and not int_pos):
            signals = tuple(dict.fromkeys([*rej_pos, *(f"not:{t}" for t in int_neg)]))
            return ReplyClassification(ReplyCategory.REJECTION, 0.9, signals, tuple(int_neg))
        if sal_pos:
            return ReplyClassification(ReplyCategory.SALARY_QUESTION, 0.85, tuple(sal_pos), tuple(int_neg))
        if int_pos:
            return ReplyClassification(ReplyCategory.INTERVIEW_INVITE, 0.9, tuple(int_pos), tuple(int_neg))
        if info_pos:
            return ReplyClassification(ReplyCategory.REQUEST_MORE_INFO, 0.75, tuple(info_pos), tuple(int_neg))
        return ReplyClassification(ReplyCategory.REQUEST_MORE_INFO, 0.4, ("UNCLASSIFIED_REPLY",), tuple(int_neg))

    def suggest_tracker_update(
        self,
        application: ApplicationRecord,
        reply_class: ReplyClassification,
    ) -> TrackerUpdateSuggestion:
        mapping: dict[ReplyCategory, str] = {
            ReplyCategory.INTERVIEW_INVITE: ApplicationState.INVITED.value,
            ReplyCategory.REJECTION: ApplicationState.REJECTED.value,
            ReplyCategory.REQUEST_MORE_INFO: ApplicationState.CHAT_AI_FOLLOWUP.value,
            ReplyCategory.SALARY_QUESTION: ApplicationState.CHAT_AI_FOLLOWUP.value,
            ReplyCategory.GHOST: application.state.value,
        }
        suggested_state = mapping[reply_class.category]
        auto_update_tracker = False
        if auto_update_tracker:
            application.state = ApplicationState(suggested_state)
        return TrackerUpdateSuggestion(
            vacancy_id=application.vacancy_id,
            current_state=application.state.value,
            suggested_state=suggested_state,
            category=reply_class.category,
            applied=auto_update_tracker,
            requires_human_confirmation=not auto_update_tracker,
            reason=f"Предложение по категории {reply_class.category.value}; требуется подтверждение человека.",
        )
