"""Онлайн-распределение квоты (Dual Mirror Descent + Prefix Guard),
оптимальный изменяемый Recourse и сертификат монотонности Tier 1.

Перенесено из KonkovDV/provable-credit (`online.py`, `recourse.py`, `verify.py`).
"""

from __future__ import annotations

import dataclasses
import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from hh_agent.domain.models import CandidateProfile, ResumeSlot, Vacancy, VacancyTier, utc_now

from .scoring import Tier1HybridScorer, canonicalize_skill_phrase


@dataclass(frozen=True)
class OnlineDecision:
    vacancy_id: str
    tier: VacancyTier
    marginal_ev: float
    effective_score: float
    accepted: bool
    reason: str
    shadow_price_before: float
    shadow_price_after: float


class OnlineQuotaAllocator:
    """Онлайн-аллокатор суточной квоты с теневыми ценами и жёстким Prefix Guard.

    Метод Balseiro–Lu–Mirrokni (ICML 2020): теневая цена `lam` обновляется
    по *спросу* (`wants`), а не только по факту допуска, а Prefix Guard
    гарантирует невыход за `daily_cap` и квоты тиров при любом порядке потока.
    """

    def __init__(
        self,
        daily_cap: int,
        tier_shares: dict[VacancyTier, float],
        *,
        min_marginal_ev: float = 0.25,
        eta: float = 0.08,
        initial_lambda: float = 0.0,
        expected_daily_stream: int = 60,
    ) -> None:
        if daily_cap < 0:
            raise ValueError("daily_cap должен быть >= 0")
        self.daily_cap = daily_cap
        self.tier_shares = dict(tier_shares)
        self.min_marginal_ev = min_marginal_ev
        self.eta = eta
        self.expected_daily_stream = max(1, expected_daily_stream)

        self.lam_total: float = max(0.0, float(initial_lambda))
        self.lam_tier: dict[VacancyTier, float] = {t: 0.0 for t in tier_shares}
        self.used_total: int = 0
        self.used_tier: dict[VacancyTier, int] = {t: 0 for t in tier_shares}
        self.tier_cap: dict[VacancyTier, int] = {
            t: (max(1, math.ceil(daily_cap * share)) if (share > 0.0 and daily_cap > 0) else 0)
            for t, share in tier_shares.items()
        }
        self.blocked_by_guard: int = 0

    def decide(self, vacancy_id: str, tier: VacancyTier, marginal_ev: float) -> OnlineDecision:
        before = self.lam_total
        share = self.tier_shares.get(tier, 0.0)
        t_lam = self.lam_tier.get(tier, 0.0)
        net_score = marginal_ev - self.min_marginal_ev - self.lam_total - t_lam
        wants = (share > 0.0) and (marginal_ev >= self.min_marginal_ev) and (net_score >= 0.0)

        ratio = min(1.0, self.daily_cap / float(self.expected_daily_stream))
        c_total = 1.0 - ratio

        allowed_total = self.used_total < self.daily_cap
        allowed_tier = self.used_tier.get(tier, 0) < self.tier_cap.get(tier, 0)

        if share <= 0.0:
            accepted = False
            reason = "TIER_DISABLED"
        elif wants and allowed_total and allowed_tier:
            accepted = True
            self.used_total += 1
            self.used_tier[tier] = self.used_tier.get(tier, 0) + 1
            reason = "ACCEPTED"
        elif wants and not allowed_total:
            accepted = False
            self.blocked_by_guard += 1
            reason = "PREFIX_GUARD_DAILY_CAP"
        elif wants and not allowed_tier:
            accepted = False
            self.blocked_by_guard += 1
            reason = "PREFIX_GUARD_TIER_CAP"
        elif marginal_ev < self.min_marginal_ev:
            accepted = False
            reason = "BELOW_MIN_EV"
        else:
            accepted = False
            reason = "SHADOW_PRICE_CUTOFF"

        # Симметричный Dual Mirror Descent (g_t = x_t - rho) по спросу `wants`:
        # исключает храповик lam_tier и не душит TIER_A на длинном потоке.
        rho_tier = min(1.0, self.tier_cap.get(tier, 0) / float(self.expected_daily_stream))
        if wants:
            self.lam_total = max(0.0, self.lam_total + self.eta * c_total)
            self.lam_tier[tier] = max(0.0, t_lam + self.eta * (1.0 - rho_tier))
        else:
            self.lam_total = max(0.0, self.lam_total - self.eta * ratio)
            if tier in self.lam_tier:
                self.lam_tier[tier] = max(0.0, t_lam - self.eta * rho_tier)

        return OnlineDecision(
            vacancy_id=vacancy_id,
            tier=tier,
            marginal_ev=round(marginal_ev, 4),
            effective_score=round(net_score, 4),
            accepted=accepted,
            reason=reason,
            shadow_price_before=round(before, 6),
            shadow_price_after=round(self.lam_total, 6),
        )


@dataclass(frozen=True)
class RecourseResult:
    vacancy_id: str
    initial_score: float
    target_score: float
    feasible: bool
    min_cost: float | None
    projected_score: float
    actions: list[dict[str, Any]]
    immutable_blockers: list[str]


class ActionableRecourseEngine:
    """Точный перебор только изменяемых действий кандидата (без выдумывания навыков)."""

    def __init__(self, scorer: Tier1HybridScorer | None = None) -> None:
        self._scorer = scorer or Tier1HybridScorer()

    def find_recourse(
        self,
        vacancy: Vacancy,
        profile: CandidateProfile,
        *,
        target_score: float = 0.75,
        min_acceptable_salary: int | None = None,
        now: datetime | None = None,
    ) -> RecourseResult:
        ref = now or utc_now()
        base_bd = self._scorer.score(vacancy, profile, now=ref)
        initial = base_bd.score

        immutable: list[str] = []
        if base_bd.seniority_penalty > 0:
            immutable.append(f"SENIORITY_GAP (penalty=-{base_bd.seniority_penalty:.2f})")
        if "irrelevant_stack_cap" in base_bd.contributions:
            immutable.append("IRRELEVANT_STACK_CAP")
        if (
            vacancy.work_format.lower() == "office"
            and vacancy.area.strip().lower() != profile.city.strip().lower()
        ):
            immutable.append(f"LOCATION_MISMATCH ({vacancy.area} != {profile.city})")

        if initial >= target_score:
            return RecourseResult(
                vacancy_id=vacancy.vacancy_id,
                initial_score=initial,
                target_score=target_score,
                feasible=True,
                min_cost=0.0,
                projected_score=initial,
                actions=[],
                immutable_blockers=immutable,
            )

        # Список подтверждённых навыков кандидата, которых ещё нет в key_skills слотов
        slot_skill_tokens: set[str] = set()
        for slot in profile.resume_slots:
            for sk in slot.key_skills:
                slot_skill_tokens.update(canonicalize_skill_phrase(sk))

        verified_pool: list[str] = []
        for vs in profile.verified_skills:
            verified_pool.append(vs.skill)
        for fact in profile.evidence_facts:
            verified_pool.extend(fact.skills)

        vac_skill_tokens: set[str] = set()
        for sk in vacancy.key_skills:
            vac_skill_tokens.update(canonicalize_skill_phrase(sk))

        surface_candidates: list[str] = []
        seen_tok: set[str] = set()
        for sk in verified_pool:
            toks = canonicalize_skill_phrase(sk)
            key = ",".join(sorted(toks))
            if toks and (toks & vac_skill_tokens) and not toks.issubset(slot_skill_tokens) and key not in seen_tok:
                surface_candidates.append(sk)
                seen_tok.add(key)
        surface_candidates = surface_candidates[:2]

        has_stale_slot = any(
            (ref - slot.updated_at).total_seconds() / 86400.0 > 7.0
            for slot in profile.resume_slots
        )
        can_switch_slot = len(profile.resume_slots) > 1

        # Генерация комбинаций изменяемых действий
        bump_options = [False, True] if has_stale_slot else [False]
        switch_options = [False, True] if can_switch_slot else [False]
        salary_options = [0, 1]  # 0: без снижения, 1: -10% (не ниже min_acceptable_salary / 85%)
        surface_subsets: list[tuple[str, ...]] = [()]
        for sk in surface_candidates:
            surface_subsets.append((sk,))
        if len(surface_candidates) == 2:
            surface_subsets.append((surface_candidates[0], surface_candidates[1]))

        best_feasible: tuple[float, float, list[dict[str, Any]]] | None = None
        best_overall_score = initial
        best_overall_actions: list[dict[str, Any]] = []
        best_overall_cost = 0.0

        for do_bump in bump_options:
            for do_switch in switch_options:
                for sal_step in salary_options:
                    for surfaced in surface_subsets:
                        actions: list[dict[str, Any]] = []
                        cost = 0.0
                        new_slots: list[ResumeSlot] = []
                        changed_salary = False

                        for idx, slot in enumerate(profile.resume_slots):
                            updated = slot
                            if do_bump:
                                updated = dataclasses.replace(updated, updated_at=ref)
                            if surfaced:
                                updated = dataclasses.replace(
                                    updated,
                                    key_skills=tuple(dict.fromkeys((*updated.key_skills, *surfaced))),
                                )
                            if sal_step == 1 and updated.desired_salary_rub is not None:
                                floor_sal = (
                                    min_acceptable_salary
                                    if min_acceptable_salary is not None
                                    else int(updated.desired_salary_rub * 0.85)
                                )
                                candidate_sal = max(floor_sal, int(updated.desired_salary_rub * 0.90))
                                if candidate_sal < updated.desired_salary_rub:
                                    updated = dataclasses.replace(updated, desired_salary_rub=candidate_sal)
                                    changed_salary = True
                            if do_switch and idx == 0 and len(profile.resume_slots) > 1:
                                # Помечаем смену основного слота на более релевантный из имеющихся
                                pass
                            new_slots.append(updated)

                        if do_bump:
                            actions.append({"action": "bump_resume_freshness", "cost": 0.5})
                            cost += 0.5
                        if do_switch:
                            # Проверяем переключение приоритетного слота (отражается в стоимости только если меняет порядок)
                            alt_slots = list(reversed(new_slots))
                            new_slots = alt_slots
                            actions.append({"action": "switch_resume_slot", "cost": 1.0})
                            cost += 1.0
                        if sal_step == 1:
                            if not changed_salary:
                                continue
                            actions.append({"action": "adjust_desired_salary", "delta": "-10%", "cost": 1.5})
                            cost += 1.5
                        for sk in surfaced:
                            actions.append({"action": "surface_verified_skill", "skill": sk, "cost": 1.2})
                            cost += 1.2

                        mutated_profile = dataclasses.replace(profile, resume_slots=tuple(new_slots))
                        new_score = self._scorer.score(vacancy, mutated_profile, now=ref).score

                        if new_score > best_overall_score:
                            best_overall_score = new_score
                            best_overall_actions = actions
                            best_overall_cost = cost

                        if new_score >= target_score and (
                            best_feasible is None
                            or cost < best_feasible[0]
                            or (abs(cost - best_feasible[0]) < 1e-9 and new_score > best_feasible[1])
                        ):
                            best_feasible = (cost, new_score, actions)

        if best_feasible is not None:
            return RecourseResult(
                vacancy_id=vacancy.vacancy_id,
                initial_score=initial,
                target_score=target_score,
                feasible=True,
                min_cost=round(best_feasible[0], 2),
                projected_score=round(best_feasible[1], 4),
                actions=best_feasible[2],
                immutable_blockers=immutable,
            )

        return RecourseResult(
            vacancy_id=vacancy.vacancy_id,
            initial_score=initial,
            target_score=target_score,
            feasible=False,
            min_cost=None if best_overall_cost == 0.0 else None,
            projected_score=round(best_overall_score, 4),
            actions=best_overall_actions,
            immutable_blockers=immutable,
        )


@dataclass(frozen=True)
class MonotonicityCertificate:
    certified: bool
    checked_pairs: int
    counterexamples: list[str]


def verify_tier1_monotonicity(
    profile: CandidateProfile,
    vacancies: Sequence[Vacancy],
    now: datetime | None = None,
) -> MonotonicityCertificate:
    """Проверяет отсутствие нарушений монотонности скоринга Tier1HybridScorer.

    Три инварианта на каждой вакансии:
    1) добавление подтверждённого навыка вакансии в профиль не снижает скор;
    2) повышение потолка зарплаты (+50 000 ₽) не снижает скор;
    3) омоложение даты публикации (на 7 дней, не позже `now`) не снижает скор.
    """
    ref = now or utc_now()
    scorer = Tier1HybridScorer()
    checked = 0
    counterexamples: list[str] = []
    eps = 1e-6

    for v in vacancies:
        base_score = scorer.score(v, profile, now=ref).score

        # (a) Добавление существующего навыка вакансии в key_skills первого слота
        if v.key_skills and profile.resume_slots:
            first = profile.resume_slots[0]
            new_slot = dataclasses.replace(
                first,
                key_skills=tuple(dict.fromkeys((*first.key_skills, v.key_skills[0]))),
            )
            mut_profile = dataclasses.replace(
                profile,
                resume_slots=(new_slot, *profile.resume_slots[1:]),
            )
            after_skill = scorer.score(v, mut_profile, now=ref).score
            checked += 1
            if after_skill + eps < base_score:
                counterexamples.append(
                    f"{v.vacancy_id}:SKILL_DROP ({base_score:.4f} -> {after_skill:.4f})"
                )

        # (b) Повышение зарплаты на +50 000 ₽
        if v.salary is not None and v.salary.currency.upper() in {"RUR", "RUB"}:
            bumped_sal = dataclasses.replace(
                v.salary,
                from_amount=(v.salary.from_amount + 50_000) if v.salary.from_amount is not None else 50_000,
                to_amount=(v.salary.to_amount + 50_000) if v.salary.to_amount is not None else None,
            )
            mut_v = dataclasses.replace(v, salary=bumped_sal)
            after_sal = scorer.score(mut_v, profile, now=ref).score
            checked += 1
            if after_sal + eps < base_score:
                counterexamples.append(
                    f"{v.vacancy_id}:SALARY_DROP ({base_score:.4f} -> {after_sal:.4f})"
                )

        # (c) Более свежая публикация (+7 дней, но <= ref)
        fresher_dt = min(ref, v.published_at + timedelta(days=7))
        if fresher_dt > v.published_at:
            mut_v = dataclasses.replace(v, published_at=fresher_dt)
            after_fresh = scorer.score(mut_v, profile, now=ref).score
            checked += 1
            if after_fresh + eps < base_score:
                counterexamples.append(
                    f"{v.vacancy_id}:FRESHNESS_DROP ({base_score:.4f} -> {after_fresh:.4f})"
                )

    return MonotonicityCertificate(
        certified=not counterexamples,
        checked_pairs=checked,
        counterexamples=counterexamples,
    )
