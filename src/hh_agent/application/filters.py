"""Tier 0: детерминированный гейт (regex, архив, ЧС, ЗП, формат, Cooldown, пауза на тест/URL)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from hh_agent.domain.models import ApplicationPolicy, ApplicationState, CandidateProfile, Vacancy
from hh_agent.domain.salary_tax import whole_net_rub
from hh_agent.safety.prompt_guard import validate_safe_regex

from .ghost_jobs import detect_repost


@dataclass(frozen=True)
class Tier0Decision:
    passed: bool
    target_state: ApplicationState | None
    reason: str
    advisory_flags: tuple[str, ...] = ()


class Tier0Filter:
    """Быстрая бесплатная фильтрация до любых скоринговых и LLM-операций."""

    def __init__(self, policy: ApplicationPolicy) -> None:
        self.policy = policy
        self._blacklist = {item.strip().lower() for item in policy.blacklisted_employers if item.strip()}
        self._exclude_rx = [validate_safe_regex(p) for p in policy.exclude_regexes]
        self._include_rx = [validate_safe_regex(p) for p in policy.include_regexes]

    def evaluate(
        self,
        vacancy: Vacancy,
        profile: CandidateProfile,
        employer_on_cooldown: bool = False,
        now: datetime | None = None,
        existing_vacancies: Sequence[Vacancy] = (),
    ) -> Tier0Decision:
        _ = now  # оставлено для совместимости интерфейса и будущих временных правил

        if vacancy.has_test:
            return Tier0Decision(False, ApplicationState.PAUSED_HUMAN_ACTION, "EMPLOYER_TEST_REQUIRED")

        if vacancy.response_url:
            return Tier0Decision(False, ApplicationState.PAUSED_HUMAN_ACTION, "EXTERNAL_RESPONSE_URL")

        if vacancy.archived:
            return Tier0Decision(False, ApplicationState.HARD_FILTERED, "ARCHIVED")

        if (
            vacancy.employer_id.strip().lower() in self._blacklist
            or vacancy.employer_name.strip().lower() in self._blacklist
        ):
            return Tier0Decision(False, ApplicationState.HARD_FILTERED, "BLACKLISTED_EMPLOYER")

        combined_text = f"{vacancy.title}\n{vacancy.employer_name}\n{vacancy.description}"
        for rx in self._exclude_rx:
            if rx.search(combined_text):
                return Tier0Decision(False, ApplicationState.HARD_FILTERED, f"EXCLUDE_REGEX:{rx.pattern}")
        if self._include_rx and not any(rx.search(combined_text) for rx in self._include_rx):
            return Tier0Decision(False, ApplicationState.HARD_FILTERED, "INCLUDE_REGEX_MISS")

        if employer_on_cooldown:
            return Tier0Decision(False, ApplicationState.COOLDOWN_DEFERRED, "EMPLOYER_COOLDOWN_ACTIVE")

        # Проверка зарплатной вилки (конвертация gross -> net для RUR/RUB)
        if self.policy.min_salary_rub > 0 and vacancy.salary is not None:
            currency = vacancy.salary.currency.strip().upper()
            if currency in {"RUR", "RUB"}:
                net_to = whole_net_rub(vacancy.salary.to_amount, currency, gross=vacancy.salary.gross)
                if vacancy.salary.to_amount is not None and net_to is None:
                    return Tier0Decision(False, ApplicationState.PAUSED_HUMAN_ACTION, "SALARY_NEEDS_REVIEW")
                if net_to is not None and net_to < self.policy.min_salary_rub:
                    return Tier0Decision(
                        False,
                        ApplicationState.HARD_FILTERED,
                        f"SALARY_BELOW_MIN ({net_to} < {self.policy.min_salary_rub})",
                    )

        # Формат работы и регион
        allowed_formats = {fmt.lower() for fmt in self.policy.allowed_work_formats}
        vac_format = vacancy.work_format.lower()
        if vac_format not in allowed_formats:
            return Tier0Decision(False, ApplicationState.HARD_FILTERED, f"WORK_FORMAT_DISALLOWED ({vac_format})")

        if (
            self.policy.require_city_match_for_onsite
            and vac_format in {"office", "hybrid"}
            and vacancy.area.strip().lower() != profile.city.strip().lower()
        ):
            return Tier0Decision(
                False,
                ApplicationState.HARD_FILTERED,
                f"CITY_MISMATCH ({vacancy.area} != {profile.city})",
            )

        ghost = detect_repost(
            vacancy,
            existing_vacancies,
            now=now,
            stale_days=self.policy.ghost_job_max_age_days,
        )
        if ghost.hard_block:
            return Tier0Decision(
                False,
                ApplicationState.HARD_FILTERED,
                "GHOST_JOB_BLOCKED",
                advisory_flags=ghost.advisory_flags,
            )
        return Tier0Decision(True, None, "PASSED_TIER0", advisory_flags=ghost.advisory_flags)
