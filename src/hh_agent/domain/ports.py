"""Порты (Protocol) гексагональной архитектуры hh-agent."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Protocol

from .models import (
    ApplicationDraft,
    ApplicationRecord,
    CandidateProfile,
    CriterionEvaluation,
    EvidenceFact,
    JudgeReport,
    ManualQueueItem,
    ResumeSlot,
    SearchQuerySpec,
    StateEvent,
    Vacancy,
    VacancyRequirement,
)


class VacancySourcePort(Protocol):
    def fetch_vacancies(self, query: SearchQuerySpec | None = None) -> list[Vacancy]:
        ...


class LLMProviderPort(Protocol):
    def extract_requirements(self, vacancy: Vacancy) -> list[VacancyRequirement]:
        ...

    def evaluate_criterion(
        self,
        requirement: VacancyRequirement,
        facts: list[EvidenceFact],
        slot: ResumeSlot,
        profile: CandidateProfile,
    ) -> CriterionEvaluation:
        ...

    def generate_cover_letter(
        self,
        vacancy: Vacancy,
        slot: ResumeSlot,
        judge_report: JudgeReport,
        facts: list[EvidenceFact],
        profile: CandidateProfile,
    ) -> str:
        ...

    def generate_chat_reply(
        self,
        question: str,
        relevant_facts: list[EvidenceFact],
    ) -> str:
        ...


class ApplicationSubmitterPort(Protocol):
    def prepare_or_submit(
        self,
        vacancy: Vacancy,
        draft: ApplicationDraft,
        judge_report: JudgeReport,
        approve: bool = False,
    ) -> tuple[bool, str | None]:
        """Возвращает (submitted_now, artifact_path)."""
        ...


class StateRepositoryPort(Protocol):
    def commit_transition_atomic(
        self,
        record: ApplicationRecord,
        event: StateEvent,
        *,
        seen: tuple[str, str, float, datetime] | None = None,
        cooldown: tuple[str, str, datetime, str] | None = None,
        outbox: tuple[str, str, str, dict[str, Any], datetime] | None = None,
        manual_queue: tuple[str, str, str, str | None, datetime] | None = None,
    ) -> None:
        ...

    def upsert_vacancy(self, vacancy: Vacancy) -> None:
        ...

    def observe_vacancy(self, vacancy: Vacancy, now: datetime, previous: Vacancy | None = None) -> None:
        ...

    def get_vacancy(self, vacancy_id: str) -> Vacancy | None:
        ...

    def get_application(self, vacancy_id: str) -> ApplicationRecord | None:
        ...

    def save_application(self, record: ApplicationRecord) -> None:
        ...

    def append_event(self, event: StateEvent) -> None:
        ...

    def is_employer_on_cooldown(self, employer_id: str, now: datetime) -> bool:
        ...

    def set_employer_cooldown(
        self,
        employer_id: str,
        vacancy_id: str,
        cooldown_until: datetime,
        reason: str,
    ) -> None:
        ...

    def count_submitted_since(self, since: datetime) -> int:
        ...

    def list_applications(self) -> list[ApplicationRecord]:
        ...

    def get_funnel_stats(self) -> dict[str, Any]:
        ...

    def save_chat_message(
        self,
        vacancy_id: str,
        direction: str,
        text: str,
        cited_fact_ids: list[str],
        escalated: bool,
    ) -> None:
        ...

    def save_eval_run(
        self,
        run_id: str,
        config_name: str,
        q_at_k: float,
        precision_at_k: float,
        recall_at_k: float,
        token_savings_ratio: float,
        details: dict[str, Any],
    ) -> None:
        ...

    def mark_seen(self, vacancy_id: str, reason: str, ttl_sec: float, now: datetime | None = None) -> None:
        ...

    def is_seen(self, vacancy_id: str, now: datetime | None = None) -> bool:
        ...

    def add_manual_queue(
        self,
        vacancy_id: str,
        reason: str,
        preview: str = "",
        action_url: str | None = None,
        now: datetime | None = None,
    ) -> None:
        ...

    def list_manual_queue(self) -> list[ManualQueueItem]:
        ...

    def mark_manual_viewed(self, vacancy_id: str) -> None:
        ...

    def remove_manual_queue(self, vacancy_id: str) -> bool:
        ...

    def kv_get(self, key: str) -> str | None:
        ...

    def kv_set(self, key: str, value: str) -> None:
        ...

    def counted_timestamps_since(self, since: datetime) -> list[float]:
        ...


class NotificationPort(Protocol):
    def preview(self, vacancy: Vacancy, score: float | None, letter: str | None) -> None:
        ...

    def request_approval(self, vacancy: Vacancy, score: float | None, letter: str | None) -> bool:
        ...

    def report(self, text: str) -> None:
        ...
