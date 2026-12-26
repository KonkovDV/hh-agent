"""CycleRunner: планировщик циклов с инъектируемым sleeper и остановкой по stop_cycle."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime

from hh_agent.domain.errors import HHAgentError
from hh_agent.domain.models import ApplicationState, CandidateProfile, SearchQuerySpec
from hh_agent.domain.ports import VacancySourcePort
from hh_agent.safety import BatchLimiter, PacingController

from .pipeline import ApplicationPipeline

log = logging.getLogger(__name__)


@dataclass
class CycleSummary:
    counts: dict[str, int] = field(default_factory=dict)
    stopped_reason: str | None = None
    processed: int = 0

    def bump(self, status: str) -> None:
        self.counts[status] = self.counts.get(status, 0) + 1
        self.processed += 1


class CycleRunner:
    """Обходит поисковые запросы с человеческим пейсингом и безопасной остановкой цикла."""

    def __init__(
        self,
        source: VacancySourcePort,
        pipeline: ApplicationPipeline,
        pacer: PacingController,
        queries: Iterable[SearchQuerySpec] | None = None,
        batch_limiter: BatchLimiter | None = None,
        sleeper: Callable[[float], None] = time.sleep,
    ) -> None:
        self._source = source
        self._pipeline = pipeline
        self._pacer = pacer
        self._queries: list[SearchQuerySpec | None] = list(queries) if queries is not None else [None]
        self._batch = batch_limiter
        self._sleeper = sleeper

    def run_cycle(
        self,
        profile: CandidateProfile,
        now: datetime | None = None,
    ) -> CycleSummary:
        summary = CycleSummary()
        if self._batch is not None:
            self._batch.reset()

        for query in self._queries:
            try:
                vacancies = self._source.fetch_vacancies(query)
            except HHAgentError as exc:
                summary.stopped_reason = f"search_error:{type(exc).__name__}"
                return summary

            for vacancy in vacancies:
                self._sleeper(self._pacer.vacancy_delay())
                result = self._pipeline.process_vacancy(vacancy, profile, now=now)
                summary.bump(result.state.value)
                if result.state is ApplicationState.SUBMITTED:
                    rest = self._pacer.rest_after_apply()
                    if rest > 0:
                        self._sleeper(rest)
                if result.stop_cycle:
                    summary.stopped_reason = result.reason
                    return summary
        return summary

    def run_forever(
        self,
        profile: CandidateProfile,
        interval_sec: float,
        max_cycles: int | None = None,
        now: datetime | None = None,
    ) -> list[CycleSummary]:
        summaries: list[CycleSummary] = []
        cycle_idx = 0
        while True:
            summary = self.run_cycle(profile, now=now)
            summaries.append(summary)
            log.info("цикл %d завершён: %s, останов: %s", cycle_idx + 1, summary.counts, summary.stopped_reason)
            cycle_idx += 1
            if max_cycles is not None and cycle_idx >= max_cycles:
                return summaries
            self._sleeper(interval_sec)
