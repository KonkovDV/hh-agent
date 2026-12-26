"""QueryShardingPlanner: обход лимита глубины выдачи hh.ru API (2 000 записей)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import timedelta

from hh_agent.domain.models import SearchQuerySpec

DEFAULT_SALARY_BUCKETS: tuple[tuple[int | None, int | None], ...] = (
    (None, 100_000),
    (100_000, 180_000),
    (180_000, 280_000),
    (280_000, 450_000),
    (450_000, None),
)


@dataclass(frozen=True)
class ShardPlanReport:
    shards: list[SearchQuerySpec]
    estimated_total: int
    worst_case_truncated: int
    coverage_lower_bound: float
    warnings: list[str]


class QueryShardingPlanner:
    """Рекурсивно дробит SearchQuerySpec по времени, а затем по зарплатным бакетам."""

    def __init__(
        self,
        max_depth: int = 2000,
        min_window_minutes: int = 60,
        max_recursion_depth: int = 6,
        salary_buckets: tuple[tuple[int | None, int | None], ...] = DEFAULT_SALARY_BUCKETS,
    ) -> None:
        self.max_depth = max_depth
        self.min_window_minutes = min_window_minutes
        self.max_recursion_depth = max_recursion_depth
        self.salary_buckets = salary_buckets

    def plan_shards(
        self,
        query: SearchQuerySpec,
        total_found: int,
        count_fn: Callable[[SearchQuerySpec], int] | None = None,
        _depth: int = 0,
    ) -> list[SearchQuerySpec]:
        if total_found <= self.max_depth or _depth >= self.max_recursion_depth:
            return [query]

        # 1. Предпочитаем деление временного окна пополам
        if query.date_from is not None and query.date_to is not None:
            span = query.date_to - query.date_from
            if span > timedelta(minutes=self.min_window_minutes):
                mid = query.date_from + span / 2
                left = replace(query, date_to=mid, shard_tag=f"{query.shard_tag}.L{_depth}")
                right = replace(query, date_from=mid, shard_tag=f"{query.shard_tag}.R{_depth}")
                result: list[SearchQuerySpec] = []
                for sub in (left, right):
                    sub_count = count_fn(sub) if count_fn is not None else max(1, total_found // 2)
                    result.extend(self.plan_shards(sub, sub_count, count_fn=count_fn, _depth=_depth + 1))
                return result

        # 2. Fallback: дробление по зарплатным бакетам (только если ещё не шардировали по ЗП)
        if query.salary_from is None and query.salary_to is None:
            shards: list[SearchQuerySpec] = []
            for idx, (s_from, s_to) in enumerate(self.salary_buckets):
                shards.append(
                    replace(
                        query,
                        salary_from=s_from,
                        salary_to=s_to,
                        only_with_salary=True,
                        shard_tag=f"{query.shard_tag}.S{idx}",
                    )
                )
            # Сохраняем отдельный бакет без указанной зарплаты
            shards.append(
                replace(
                    query,
                    salary_from=None,
                    salary_to=None,
                    only_with_salary=False,
                    shard_tag=f"{query.shard_tag}.SNONE",
                )
            )
            return shards

        return [query]

    def plan_shards_audited(
        self,
        query: SearchQuerySpec,
        total_found: int,
        count_fn: Callable[[SearchQuerySpec], int] | None = None,
    ) -> ShardPlanReport:
        """Планирует шарды с оценкой потерь усечения (> max_depth) и предупреждениями API."""
        shards = self.plan_shards(query, total_found, count_fn=count_fn)
        warnings: list[str] = []
        uses_salary_fallback = any(sh.shard_tag.endswith(".SNONE") for sh in shards)
        if uses_salary_fallback:
            warnings.append(
                "ONLY_WITH_SALARY_FALSE_SUPERSET: бакет .SNONE (only_with_salary=False) в api.hh.ru "
                "возвращает надмножество всех вакансий (и с ЗП, и без ЗП) — требуется дедупликация по vacancy_id."
            )

        if count_fn is not None:
            per_shard = [count_fn(sh) for sh in shards]
            worst_truncated = sum(max(0, c - self.max_depth) for c in per_shard)
            if worst_truncated > 0:
                warnings.append(f"DEPTH_TRUNCATION_RISK: возможное усечение до {worst_truncated} вакансий.")
        else:
            # Без count_fn оцениваем наихудший остаток, если шардов недостаточно для покрытия total_found
            cap = len(shards) * self.max_depth
            worst_truncated = max(0, total_found - cap)
            if total_found > self.max_depth and len(shards) == 1:
                warnings.append(
                    f"SINGLE_SHARD_OVERFLOW: {total_found} > {self.max_depth}, дальнейшее деление невозможно."
                )

        coverage_lb = (
            1.0
            if total_found <= 0
            else round(max(0.0, 1.0 - float(worst_truncated) / float(total_found)), 4)
        )
        return ShardPlanReport(
            shards=shards,
            estimated_total=max(0, total_found),
            worst_case_truncated=worst_truncated,
            coverage_lower_bound=coverage_lb,
            warnings=warnings,
        )
