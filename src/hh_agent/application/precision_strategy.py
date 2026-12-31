"""Precision-First движок управления портфелем откликов (2026–2028).

Реализует три связанных компонента теории решений:
1. `PrecisionPortfolioPlanner` — суточный выбор портфеля с учётом `marginal_ev`,
   OSINT-фильтра `GHOST_RISK` / `CHRONIC_NICHE_DEFICIT`, лимитов долей тиров
   (S / A / B) и backpressure (нагрузка интервью и очередь HITL-ревью).
2. `FunnelDiagnosticsEngine` — диагностика утечек воронки по 8 «читателям» hh.ru
   с правилом стоп-крана при обрушении конверсии `VIEWED -> INVITED`.
3. `StrategySimulator` — воспроизводимый расчёт ожидаемой карьерной полезности
   `U(pi, N)` с конечным потоком релевантных вакансий `M_rel`, риском блокировки
   аккаунта `S(N, T)`, капом пропускной способности интервью и выгоранием ATS.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime
from enum import Enum

from hh_agent.domain.models import (
    CandidateProfile,
    EmployerOSINTDossier,
    GhostJobStatus,
    RRFRankedVacancy,
    Vacancy,
    VacancyTier,
    utc_now,
)

from .employer_osint import EmployerOSINTEngine
from .radar_tools import VacancyRedFlagDetector
from .rrf_ranker import ReciprocalRankFusionRanker
from .scoring import Tier1HybridScorer


class SearchRegime(str, Enum):
    NICHE_SNIPER = "niche_sniper"
    CORE_PRECISION = "core_precision"
    COLD_START_EXPLORE = "cold_start_explore"
    PASSIVE_UPGRADE = "passive_upgrade"
    CALM_PACE = "calm_pace"


@dataclass(frozen=True)
class RegimeSpec:
    regime: SearchRegime
    daily_min: int
    daily_max: int
    tier_shares: dict[VacancyTier, float]
    min_marginal_ev: float
    weekly_interview_capacity: int
    max_active_pending_reviews: int
    description: str
    max_human_minutes: float | None = None
    block_critical_red_flags: bool = False


REGIME_PRESETS: dict[SearchRegime, RegimeSpec] = {
    SearchRegime.NICHE_SNIPER: RegimeSpec(
        regime=SearchRegime.NICHE_SNIPER,
        daily_min=2,
        daily_max=6,
        tier_shares={
            VacancyTier.TIER_S_SNIPER: 0.50,
            VacancyTier.TIER_A_PRECISION: 0.40,
            VacancyTier.TIER_B_EXPLORE: 0.10,
        },
        min_marginal_ev=0.35,
        weekly_interview_capacity=5,
        max_active_pending_reviews=8,
        description="Узкая ниша с дефицитом ролей (3–6 качественных вакансий в день, фокус на OSINT и адресность).",
    ),
    SearchRegime.CORE_PRECISION: RegimeSpec(
        regime=SearchRegime.CORE_PRECISION,
        daily_min=10,
        daily_max=25,
        tier_shares={
            VacancyTier.TIER_S_SNIPER: 0.15,
            VacancyTier.TIER_A_PRECISION: 0.65,
            VacancyTier.TIER_B_EXPLORE: 0.20,
        },
        min_marginal_ev=0.25,
        weekly_interview_capacity=7,
        max_active_pending_reviews=12,
        description="Основной IT-рынок 2026–2028: precision-first баланс 10–25 адресных откликов/день.",
    ),
    SearchRegime.COLD_START_EXPLORE: RegimeSpec(
        regime=SearchRegime.COLD_START_EXPLORE,
        daily_min=20,
        daily_max=45,
        tier_shares={
            VacancyTier.TIER_S_SNIPER: 0.10,
            VacancyTier.TIER_A_PRECISION: 0.55,
            VacancyTier.TIER_B_EXPLORE: 0.35,
        },
        min_marginal_ev=0.18,
        weekly_interview_capacity=10,
        max_active_pending_reviews=18,
        description="Холодный старт (первые 10–14 дней) для калибровки Thompson Sampling и проверки гипотез ролей.",
    ),
    SearchRegime.PASSIVE_UPGRADE: RegimeSpec(
        regime=SearchRegime.PASSIVE_UPGRADE,
        daily_min=1,
        daily_max=5,
        tier_shares={
            VacancyTier.TIER_S_SNIPER: 0.70,
            VacancyTier.TIER_A_PRECISION: 0.30,
            VacancyTier.TIER_B_EXPLORE: 0.00,
        },
        min_marginal_ev=0.55,
        weekly_interview_capacity=3,
        max_active_pending_reviews=5,
        description="Пассивный апгрейд текущей позиции: только Tier S/A с высоким EV, без экспериментов Tier B.",
    ),
    SearchRegime.CALM_PACE: RegimeSpec(
        regime=SearchRegime.CALM_PACE,
        daily_min=2,
        daily_max=5,
        tier_shares={
            VacancyTier.TIER_S_SNIPER: 0.60,
            VacancyTier.TIER_A_PRECISION: 0.40,
            VacancyTier.TIER_B_EXPLORE: 0.00,
        },
        min_marginal_ev=0.30,
        weekly_interview_capacity=4,
        max_active_pending_reviews=6,
        description="Спокойный темп (бережный поиск без выгорания): до 5 вакансий и <= 45 мин/день, блок МРОТ/обмана.",
        max_human_minutes=45.0,
        block_critical_red_flags=True,
    ),
}


@dataclass(frozen=True)
class PlannedApplication:
    vacancy_id: str
    employer_id: str
    title: str
    tier: VacancyTier
    ghost_status: GhostJobStatus
    tier1_score: float
    judge_score: float | None
    rrf_score: float
    employer_health_score: float
    fit_probability: float
    expected_invite_prob: float
    marginal_ev: float
    estimated_minutes: float
    reasons: tuple[str, ...]


@dataclass(frozen=True)
class PortfolioAllocationPlan:
    regime: SearchRegime
    effective_daily_cap: int
    selected: list[PlannedApplication]
    allocated_by_tier: dict[str, int]
    skipped_reasons: dict[str, str]
    expected_daily_invites: float
    estimated_human_minutes: float
    stopped_reason: str | None


@dataclass(frozen=True)
class DiagnosticRecommendation:
    code: str
    severity: str  # "info" | "warning" | "critical"
    metric_name: str
    metric_value: float
    message: str
    action: str
    pause_sending: bool = False


@dataclass(frozen=True)
class StrategySimulationResult:
    strategy_name: str
    daily_volume: int
    horizon_days: int
    daily_relevant_supply: int
    total_applications: int
    expected_invites_raw: float
    expected_invites_attended: float
    expected_quality_offers: float
    survival_probability: float
    burned_employers: float
    human_hours_total: float
    avg_invite_rate: float
    net_career_utility: float


@dataclass(frozen=True)
class _StrategyProfile:
    name: str
    daily_volume: int
    quality_multiplier: float
    spam_invite_floor: float
    daily_account_hazard: float
    hours_per_application: float
    sla_attendance_factor: float
    offer_quality_multiplier: float


_DEFAULT_STRATEGIES: tuple[_StrategyProfile, ...] = (
    _StrategyProfile(
        name="blind_spray_200",
        daily_volume=200,
        quality_multiplier=0.58,
        spam_invite_floor=0.022,
        daily_account_hazard=0.022,
        hours_per_application=0.008,
        sla_attendance_factor=0.62,
        offer_quality_multiplier=0.55,
    ),
    _StrategyProfile(
        name="semi_filtered_60",
        daily_volume=60,
        quality_multiplier=0.80,
        spam_invite_floor=0.008,
        daily_account_hazard=0.0065,
        hours_per_application=0.025,
        sla_attendance_factor=0.82,
        offer_quality_multiplier=0.80,
    ),
    _StrategyProfile(
        name="precision_first_18",
        daily_volume=18,
        quality_multiplier=1.12,
        spam_invite_floor=0.002,
        daily_account_hazard=0.0008,
        hours_per_application=0.055,
        sla_attendance_factor=0.97,
        offer_quality_multiplier=1.18,
    ),
    _StrategyProfile(
        name="pure_sniper_3",
        daily_volume=3,
        quality_multiplier=1.28,
        spam_invite_floor=0.000,
        daily_account_hazard=0.0001,
        hours_per_application=0.180,
        sla_attendance_factor=1.00,
        offer_quality_multiplier=1.35,
    ),
)


class PrecisionPortfolioPlanner:
    """Формирует суточный портфель откликов по маржинальной ожидаемой полезности."""

    _TIER_PRIORITY: tuple[VacancyTier, ...] = (
        VacancyTier.TIER_S_SNIPER,
        VacancyTier.TIER_A_PRECISION,
        VacancyTier.TIER_B_EXPLORE,
    )

    def __init__(
        self,
        osint_engine: EmployerOSINTEngine | None = None,
        rrf_ranker: ReciprocalRankFusionRanker | None = None,
        tier1_scorer: Tier1HybridScorer | None = None,
    ) -> None:
        self._osint = osint_engine or EmployerOSINTEngine()
        self._rrf = rrf_ranker or ReciprocalRankFusionRanker()
        self._tier1 = tier1_scorer or Tier1HybridScorer()
        self._red_flags = VacancyRedFlagDetector()

    def build_daily_plan(
        self,
        vacancies: list[Vacancy],
        profile: CandidateProfile,
        *,
        regime: SearchRegime = SearchRegime.CORE_PRECISION,
        osint_dossiers: dict[str, EmployerOSINTDossier] | None = None,
        rrf_ranked: list[RRFRankedVacancy] | None = None,
        judge_scores: dict[str, float] | None = None,
        excluded: dict[str, str] | None = None,
        active_interviews_week: int = 0,
        active_pending_reviews: int = 0,
        now: datetime | None = None,
    ) -> PortfolioAllocationPlan:
        ref = now or utc_now()
        spec = REGIME_PRESETS[regime]
        # Исключаем до ранжирования, чтобы закрытые вакансии не влияли на позиции остальных.
        skipped = dict(excluded or {})
        for vacancy in vacancies:
            if vacancy.archived:
                skipped[vacancy.vacancy_id] = "ARCHIVED"
        vacancies = [v for v in vacancies if v.vacancy_id not in skipped]

        # Backpressure 1: календарь интервью переполнен -> пропускаем только экстренный Tier S (<= 2)
        sniper_only_cap = False
        stopped_reason: str | None = None
        if active_interviews_week >= spec.weekly_interview_capacity:
            effective_cap = min(2, spec.daily_max)
            sniper_only_cap = True
            stopped_reason = "INTERVIEW_BANDWIDTH_SATURATED"
        # Backpressure 2: очередь HITL-ревью переполнена -> стоп новых черновиков
        elif active_pending_reviews >= spec.max_active_pending_reviews:
            for v in vacancies:
                skipped[v.vacancy_id] = "REVIEW_QUEUE_BACKPRESSURE"
            return PortfolioAllocationPlan(
                regime=regime,
                effective_daily_cap=0,
                selected=[],
                allocated_by_tier={t.value: 0 for t in self._TIER_PRIORITY},
                skipped_reasons=skipped,
                expected_daily_invites=0.0,
                estimated_human_minutes=0.0,
                stopped_reason="REVIEW_QUEUE_BACKPRESSURE",
            )
        else:
            effective_cap = spec.daily_max

        rrf_items = rrf_ranked if rrf_ranked is not None else self._rrf.rank(vacancies, profile, now=ref)
        rrf_map = {item.vacancy_id: item.rrf_score for item in rrf_items}

        candidates_by_tier: dict[VacancyTier, list[PlannedApplication]] = {
            t: [] for t in self._TIER_PRIORITY
        }
        ev_cutoff_hits = 0

        for v in vacancies:
            dossier = (
                osint_dossiers[v.vacancy_id]
                if osint_dossiers and v.vacancy_id in osint_dossiers
                else self._osint.analyze(v, vacancies, now=ref)
            )
            t1 = self._tier1.score(v, profile, now=ref)

            if dossier.ghost_status is GhostJobStatus.GHOST_RISK:
                skipped[v.vacancy_id] = "GHOST_RISK"
                continue
            if spec.block_critical_red_flags:
                rf_report = self._red_flags.analyze(v)
                blocked_codes = [
                    f.code for f in rf_report.findings if f.code in {"PAYMENT_FROM_CANDIDATE", "BELOW_MROT_2026", "BELOW_MROT_2027"}
                ]
                if blocked_codes:
                    skipped[v.vacancy_id] = f"CALM_PACE_SAFETY_FILTER:{','.join(blocked_codes)}"
                    continue
            if dossier.recommended_tier is VacancyTier.TIER_C_SKIP:
                skipped[v.vacancy_id] = "TIER_C_SKIP"
                continue
            if "irrelevant_stack_cap" in t1.contributions:
                skipped[v.vacancy_id] = "IRRELEVANT_STACK"
                continue
            if t1.score < 0.35:
                skipped[v.vacancy_id] = f"LOW_TIER1_{t1.score:.2f}"
                continue

            tier = dossier.recommended_tier
            if sniper_only_cap and tier is not VacancyTier.TIER_S_SNIPER:
                skipped[v.vacancy_id] = "INTERVIEW_BANDWIDTH_SATURATED"
                continue
            if spec.tier_shares.get(tier, 0.0) <= 0.0:
                skipped[v.vacancy_id] = "TIER_DISABLED_BY_REGIME"
                continue

            j_score = judge_scores.get(v.vacancy_id) if judge_scores else None
            fit_prob = (
                max(0.0, min(1.0, 0.70 * j_score + 0.30 * t1.score))
                if j_score is not None
                else t1.score
            )
            salary_factor = 0.75 + 0.45 * t1.salary_score
            age_hours = max(0.0, (ref - v.published_at).total_seconds() / 3600.0)
            if age_hours <= 12.0:
                first_wave_bonus = 1.15
                wave_tag = "FIRST_WAVE_12H"
            elif age_hours <= 48.0:
                first_wave_bonus = 1.06
                wave_tag = "FRESH_48H"
            elif dossier.ghost_status is GhostJobStatus.CHRONIC_NICHE_DEFICIT:
                first_wave_bonus = 1.04
                wave_tag = "NICHE_DEFICIT"
            else:
                first_wave_bonus = 0.95
                wave_tag = "STANDARD_AGE"

            effort_cost = 0.14 if v.has_test else (0.06 if v.response_letter_required else 0.04)
            rep_burn_risk = max(0.0, (0.65 - fit_prob) * 0.25)
            marginal_ev = round(
                fit_prob * salary_factor * dossier.employer_health_score * first_wave_bonus
                - effort_cost
                - rep_burn_risk,
                4,
            )

            if marginal_ev < spec.min_marginal_ev:
                skipped[v.vacancy_id] = f"MARGINAL_EV_CUTOFF_{marginal_ev:.2f}"
                ev_cutoff_hits += 1
                continue

            invite_prob = round(
                min(
                    0.35,
                    max(
                        0.01,
                        (0.02 + 0.16 * fit_prob * dossier.employer_health_score)
                        * (1.15 if age_hours <= 12.0 else 1.0),
                    ),
                ),
                4,
            )
            est_min = 12.0 if v.has_test else (4.5 if tier is VacancyTier.TIER_S_SNIPER else (3.0 if tier is VacancyTier.TIER_A_PRECISION else 2.0))
            reasons = (
                tier.value,
                dossier.ghost_status.value,
                wave_tag,
                "HAS_TEST_LOW_SPAM" if v.has_test else "DIRECT_APPLY",
            )
            candidates_by_tier[tier].append(
                PlannedApplication(
                    vacancy_id=v.vacancy_id,
                    employer_id=v.employer_id,
                    title=v.title,
                    tier=tier,
                    ghost_status=dossier.ghost_status,
                    tier1_score=t1.score,
                    judge_score=round(j_score, 4) if j_score is not None else None,
                    rrf_score=round(rrf_map.get(v.vacancy_id, 0.0), 6),
                    employer_health_score=dossier.employer_health_score,
                    fit_probability=round(fit_prob, 4),
                    expected_invite_prob=invite_prob,
                    marginal_ev=marginal_ev,
                    estimated_minutes=est_min,
                    reasons=reasons,
                )
            )

        for tier_key in self._TIER_PRIORITY:
            candidates_by_tier[tier_key].sort(key=lambda c: (c.marginal_ev, c.rrf_score), reverse=True)

        # Проход 1: квотирование по долям тиров (при saturated - только Tier S)
        tier_caps: dict[VacancyTier, int] = {}
        if sniper_only_cap:
            tier_caps = {
                VacancyTier.TIER_S_SNIPER: effective_cap,
                VacancyTier.TIER_A_PRECISION: 0,
                VacancyTier.TIER_B_EXPLORE: 0,
            }
        else:
            for tier_key in self._TIER_PRIORITY:
                share = spec.tier_shares.get(tier_key, 0.0)
                tier_caps[tier_key] = max(1, math.ceil(effective_cap * share)) if (share > 0.0 and effective_cap > 0) else 0

        selected: list[PlannedApplication] = []
        leftover: list[PlannedApplication] = []
        for tier_key in self._TIER_PRIORITY:
            pool = candidates_by_tier[tier_key]
            cap = tier_caps[tier_key]
            taken = pool[:cap]
            selected.extend(taken)
            leftover.extend(pool[cap:])

        # Если сумма округлённых квот превысила effective_cap — режем по (EV, RRF)
        if len(selected) > effective_cap:
            selected.sort(key=lambda c: (c.marginal_ev, c.rrf_score), reverse=True)
            for dropped in selected[effective_cap:]:
                skipped[dropped.vacancy_id] = "DAILY_QUOTA_REACHED"
            selected = selected[:effective_cap]

        # Проход 2: перенос свободных слотов на лучшие оставшиеся разрешённые вакансии
        if len(selected) < effective_cap and leftover:
            leftover.sort(key=lambda c: (c.marginal_ev, c.rrf_score), reverse=True)
            room = effective_cap - len(selected)
            selected.extend(leftover[:room])
            for dropped in leftover[room:]:
                skipped[dropped.vacancy_id] = "DAILY_QUOTA_REACHED"
        else:
            for dropped in leftover:
                skipped[dropped.vacancy_id] = "DAILY_QUOTA_REACHED"

        selected.sort(key=lambda c: (c.marginal_ev, c.rrf_score), reverse=True)
        if spec.max_human_minutes is not None:
            within_budget: list[PlannedApplication] = []
            used_minutes = 0.0
            budget_hit = False
            for item in selected:
                if used_minutes + item.estimated_minutes <= spec.max_human_minutes + 1e-9:
                    within_budget.append(item)
                    used_minutes += item.estimated_minutes
                else:
                    skipped[item.vacancy_id] = "CALM_PACE_TIME_BUDGET_45M"
                    budget_hit = True
            selected = within_budget
            if budget_hit and stopped_reason is None:
                stopped_reason = "CALM_PACE_TIME_BUDGET_45M"

        allocated_by_tier = {t.value: 0 for t in self._TIER_PRIORITY}
        for item in selected:
            allocated_by_tier[item.tier.value] += 1

        if stopped_reason is None:
            if len(selected) >= effective_cap and effective_cap > 0:
                stopped_reason = "DAILY_QUOTA_REACHED"
            elif ev_cutoff_hits > 0:
                stopped_reason = "MARGINAL_EV_CUTOFF"

        return PortfolioAllocationPlan(
            regime=regime,
            effective_daily_cap=effective_cap,
            selected=selected,
            allocated_by_tier=allocated_by_tier,
            skipped_reasons=skipped,
            expected_daily_invites=round(sum(c.expected_invite_prob for c in selected), 4),
            estimated_human_minutes=round(sum(c.estimated_minutes for c in selected), 2),
            stopped_reason=stopped_reason,
        )


class FunnelDiagnosticsEngine:
    """Диагностика утечек воронки по 8 «читателям» hh.ru и автостоп при коллапсе."""

    _SUBMITTED_STATES = ("SUBMITTED", "VIEWED", "CHAT_AI_FOLLOWUP", "INVITED", "REJECTED", "WITHDRAWN")
    _VIEWED_STATES = ("VIEWED", "CHAT_AI_FOLLOWUP", "INVITED")

    def diagnose(
        self,
        by_state: dict[str, int],
        *,
        avg_chat_sla_min: float | None = None,
    ) -> list[DiagnosticRecommendation]:
        recs: list[DiagnosticRecommendation] = []
        submitted = sum(by_state.get(s, 0) for s in self._SUBMITTED_STATES)
        viewed = sum(by_state.get(s, 0) for s in self._VIEWED_STATES)
        chat_total = by_state.get("CHAT_AI_FOLLOWUP", 0)
        invited = by_state.get("INVITED", 0)
        paused = by_state.get("PAUSED_HUMAN_ACTION", 0)
        total = sum(by_state.values())

        if submitted < 10:
            recs.append(
                DiagnosticRecommendation(
                    code="INSUFFICIENT_SAMPLE_KEEP_COLLECTING",
                    severity="info",
                    metric_name="submitted_count",
                    metric_value=float(submitted),
                    message=f"Недостаточно данных ({submitted} отправок < 10) для статистически значимой коррекции стратегии.",
                    action="Продолжайте сбор выборки в режиме CORE_PRECISION или COLD_START_EXPLORE.",
                )
            )

        if submitted >= 15:
            view_rate = viewed / max(1, submitted)
            if view_rate < 0.25:
                recs.append(
                    DiagnosticRecommendation(
                        code="LOW_VIEW_RATE",
                        severity="warning",
                        metric_name="view_rate",
                        metric_value=round(view_rate, 4),
                        message=f"Низкая доля просмотров: {view_rate * 100:.1f}% ({viewed}/{submitted} < 25%).",
                        action="Проверьте свежесть резюме (окно 42 дн., поднятие раз в 4 ч), релевантность заголовков и попадание в первую волну: `hh-agent check-profile`.",
                    )
                )

        if viewed >= 10:
            view_to_invite = invited / max(1, viewed)
            if view_to_invite < 0.04:
                recs.append(
                    DiagnosticRecommendation(
                        code="LOW_VIEW_TO_INVITE_PAUSE_AND_AUDIT",
                        severity="critical",
                        metric_name="view_to_invite_rate",
                        metric_value=round(view_to_invite, 4),
                        message=f"Обрушение конверсии VIEWED -> INVITED: {view_to_invite * 100:.1f}% ({invited}/{viewed} < 4%).",
                        action="Немедленно остановите отправку новых откликов. Проверьте Mirror HH-Judge, письма, вилку ЗП и размытие ResumeSlot: `hh-agent eval-sandbox` и `hh-agent check-profile`.",
                        pause_sending=True,
                    )
                )

        if chat_total >= 3:
            chat_to_invite = invited / max(1, chat_total)
            if (avg_chat_sla_min is not None and avg_chat_sla_min > 30.0) or chat_to_invite < 0.25:
                val = avg_chat_sla_min if (avg_chat_sla_min is not None and avg_chat_sla_min > 30.0) else chat_to_invite
                metric = "avg_chat_sla_min" if (avg_chat_sla_min is not None and avg_chat_sla_min > 30.0) else "chat_to_invite_rate"
                recs.append(
                    DiagnosticRecommendation(
                        code="SLOW_AI_CHAT_SLA",
                        severity="warning",
                        metric_name=metric,
                        metric_value=round(val, 4),
                        message="Потеря конверсии в ИИ-чате работодателя (высокий SLA ответа или низкий переход в приглашение).",
                        action="Сократите время ответа до < 15 минут через `hh-agent chat-draft` и прикладывайте проактивный Q&A-блок к Tier S/A.",
                    )
                )

        if total >= 5:
            paused_share = paused / max(1, total)
            if paused_share > 0.40:
                recs.append(
                    DiagnosticRecommendation(
                        code="MANUAL_QUEUE_BOTTLENECK",
                        severity="warning",
                        metric_name="paused_share",
                        metric_value=round(paused_share, 4),
                        message=f"Узкое место ручной очереди: {paused_share * 100:.1f}% ({paused}/{total} > 40%) находятся в PAUSED_HUMAN_ACTION.",
                        action="Разберите очередь через `hh-agent queue` и ужесточите Tier 0 отсев нерелевантных тестовых/внешних вакансий.",
                    )
                )

        return recs


class StrategySimulator:
    """Симулятор стратегий отклика с убывающей отдачи потока M_rel и риском блокировки."""

    def compare_strategies(
        self,
        horizon_days: int = 60,
        daily_relevant_supply: int = 18,
        base_top_p: float = 0.14,
        *,
        daily_interview_cap: float = 1.2,
    ) -> list[StrategySimulationResult]:
        if horizon_days <= 0 or daily_relevant_supply <= 0:
            raise ValueError("horizon_days и daily_relevant_supply должны быть положительными")

        results: list[StrategySimulationResult] = []
        for sp in _DEFAULT_STRATEGIES:
            survival = math.exp(-horizon_days * sp.daily_account_hazard)
            # Среднее число активных дней до возможной блокировки аккаунта
            if sp.daily_account_hazard > 0:
                expected_active_days = (1.0 - survival) / sp.daily_account_hazard
            else:
                expected_active_days = float(horizon_days)

            daily_invites = 0.0
            daily_quality_offer_weight = 0.0
            daily_burned_raw = 0.0
            for rank_idx in range(sp.daily_volume):
                fit = math.exp(-rank_idx / float(daily_relevant_supply))
                p_inv = min(
                    0.35,
                    sp.quality_multiplier * (base_top_p * fit + sp.spam_invite_floor),
                )
                daily_invites += p_inv

                # Качественный оффер зависит и от точности попадания, и от глубины подготовки
                p_offer_given_inv = 0.065 * sp.offer_quality_multiplier * (0.20 + 0.80 * fit)
                daily_quality_offer_weight += p_inv * p_offer_given_inv

                # Отклик ниже fit < 0.45 оставляет токсичный след в ATS (Talantix/Huntflow) на 90–180 дней
                if fit < 0.45:
                    daily_burned_raw += (0.45 - fit) / 0.45

            # Учёт пропускной способности календаря интервью и SLA в ИИ-чатах
            attendance_cap_ratio = (
                min(1.0, daily_interview_cap / daily_invites) if daily_invites > 0 else 1.0
            )
            effective_attendance = attendance_cap_ratio * sp.sla_attendance_factor

            total_apps = int(round(sp.daily_volume * expected_active_days))
            invites_raw = daily_invites * expected_active_days
            invites_attended = invites_raw * effective_attendance
            quality_offers = daily_quality_offer_weight * expected_active_days * effective_attendance

            # Насыщение выгорания: повторяющиеся работодатели на горизонте T
            burned_employers = 420.0 * (1.0 - math.exp(-daily_burned_raw * expected_active_days / 420.0))
            human_hours = total_apps * sp.hours_per_application + invites_attended * 0.75
            avg_invite_rate = invites_raw / max(1, total_apps)

            # Чистая карьерная полезность:
            # +100 за ожидаемый качественный оффер, -0.14 за выжженного работодателя,
            # -0.22 за час затрат человека, +12 * survival (цена сохранённого аккаунта и истории)
            net_utility = (
                100.0 * quality_offers
                - 0.14 * burned_employers
                - 0.22 * human_hours
                + 12.0 * survival
            )

            results.append(
                StrategySimulationResult(
                    strategy_name=sp.name,
                    daily_volume=sp.daily_volume,
                    horizon_days=horizon_days,
                    daily_relevant_supply=daily_relevant_supply,
                    total_applications=total_apps,
                    expected_invites_raw=round(invites_raw, 2),
                    expected_invites_attended=round(invites_attended, 2),
                    expected_quality_offers=round(quality_offers, 3),
                    survival_probability=round(survival, 4),
                    burned_employers=round(burned_employers, 1),
                    human_hours_total=round(human_hours, 1),
                    avg_invite_rate=round(avg_invite_rate, 4),
                    net_career_utility=round(net_utility, 2),
                )
            )
        results.sort(key=lambda r: r.net_career_utility, reverse=True)
        return results
