"""ThompsonSamplingRouter: адаптивный выбор стратегии (resume_slot, letter_style)."""

from __future__ import annotations

import random

from hh_agent.domain.models import ApplicationState, BanditArmStats

DEFAULT_LETTER_STYLES: tuple[str, ...] = (
    "direct_tech_bullets",
    "osint_problem_fit",
    "concise_star",
)

# Награды воронки для обновления Beta(alpha, beta) (legacy одношаговый метод)
OUTCOME_REWARD_DELTAS: dict[ApplicationState, tuple[float, float]] = {
    ApplicationState.INVITED: (1.0, 0.0),
    ApplicationState.CHAT_AI_FOLLOWUP: (0.4, 0.0),
    ApplicationState.VIEWED: (0.15, 0.0),
    ApplicationState.REJECTED: (0.0, 1.0),
}

# Монотонная шкала кумулятивного кредита одной заявки (исключает двойной учёт воронки)
OUTCOME_CUMULATIVE_CREDIT: dict[ApplicationState, float] = {
    ApplicationState.VIEWED: 0.15,
    ApplicationState.CHAT_AI_FOLLOWUP: 0.45,
    ApplicationState.INVITED: 1.0,
    ApplicationState.REJECTED: 0.0,
}


class ThompsonSamplingRouter:
    """Beta-Bernoulli Thompson Sampling на stdlib `random.betavariate`.

    Поддерживает нестационарное забывание (Discounted Thompson Sampling,
    Raj & Kalyani 2017) и инкрементальный учёт воронки с цензурированием
    отложенного отклика (right-censored delayed feedback).
    """

    @staticmethod
    def make_arm_id(resume_id: str, letter_style: str) -> str:
        return f"{resume_id}::{letter_style}"

    @staticmethod
    def decay_arm(arm: BanditArmStats, gamma: float = 0.96) -> BanditArmStats:
        """Экспоненциальное забывание к априорному Beta(1, 1)."""
        g = min(1.0, max(0.01, float(gamma)))
        new_alpha = round(1.0 + g * (arm.alpha - 1.0), 4)
        new_beta = round(1.0 + g * (arm.beta - 1.0), 4)
        new_mean = round(new_alpha / max(1e-6, new_alpha + new_beta), 4)
        return BanditArmStats(
            arm_id=arm.arm_id,
            resume_id=arm.resume_id,
            letter_style=arm.letter_style,
            alpha=new_alpha,
            beta=new_beta,
            posterior_mean=new_mean,
            pulls=arm.pulls,
            sampled_value=arm.sampled_value,
        )

    @staticmethod
    def select_arm(
        arms: list[BanditArmStats],
        rng: random.Random | None = None,
    ) -> tuple[BanditArmStats, list[BanditArmStats]]:
        if not arms:
            raise ValueError("Список рук бандита пуст")
        gen = rng or random.Random()
        scored: list[BanditArmStats] = []
        for arm in arms:
            sample = round(gen.betavariate(max(0.01, arm.alpha), max(0.01, arm.beta)), 6)
            mean = round(arm.alpha / max(1e-6, arm.alpha + arm.beta), 4)
            scored.append(
                BanditArmStats(
                    arm_id=arm.arm_id,
                    resume_id=arm.resume_id,
                    letter_style=arm.letter_style,
                    alpha=arm.alpha,
                    beta=arm.beta,
                    posterior_mean=mean,
                    pulls=arm.pulls,
                    sampled_value=sample,
                )
            )
        scored.sort(key=lambda a: (a.sampled_value, a.posterior_mean), reverse=True)
        return scored[0], scored

    @staticmethod
    def update_arm(arm: BanditArmStats, outcome: ApplicationState) -> BanditArmStats:
        d_alpha, d_beta = OUTCOME_REWARD_DELTAS.get(outcome, (0.0, 0.0))
        new_alpha = round(arm.alpha + d_alpha, 4)
        new_beta = round(arm.beta + d_beta, 4)
        new_pulls = arm.pulls + (1 if (d_alpha > 0 or d_beta > 0) else 0)
        new_mean = round(new_alpha / max(1e-6, new_alpha + new_beta), 4)
        return BanditArmStats(
            arm_id=arm.arm_id,
            resume_id=arm.resume_id,
            letter_style=arm.letter_style,
            alpha=new_alpha,
            beta=new_beta,
            posterior_mean=new_mean,
            pulls=new_pulls,
            sampled_value=arm.sampled_value,
        )

    @classmethod
    def update_arm_incremental(
        cls,
        arm: BanditArmStats,
        outcome: ApplicationState,
        prev_outcome: ApplicationState | None = None,
        *,
        age_days: float | None = None,
        maturity_days: float = 7.0,
        discount_gamma: float | None = None,
        pull_already_counted: bool | None = None,
    ) -> BanditArmStats:
        """Обновляет руку по приращению кредита воронки без двойного счёта одной заявки.

        - Если заявка в `SUBMITTED`/`VIEWED` и `age_days < maturity_days`, молчание
          НЕ считается отказом (right-censored delayed feedback).
        - Если заявка провисела в `SUBMITTED` не менее `maturity_days`, фиксируется `beta += 1.0`.
        - При переходе `SUBMITTED -> VIEWED -> CHAT_AI_FOLLOWUP -> INVITED` (или `REJECTED`)
          `pulls` инкрементируется ровно один раз (когда `pull_already_counted` False или
          `prev_outcome in {None, ApplicationState.SUBMITTED}`), а к `alpha`/`beta` прибавляется
          только приращение кредита.
        """
        base = cls.decay_arm(arm, discount_gamma) if discount_gamma is not None else arm
        d_alpha = 0.0
        d_beta = 0.0
        add_pull = 0
        first_pull = (
            (not pull_already_counted)
            if pull_already_counted is not None
            else (prev_outcome in {None, ApplicationState.SUBMITTED})
        )

        if outcome == ApplicationState.SUBMITTED:
            if age_days is not None and age_days >= maturity_days and first_pull:
                d_beta = 1.0
                add_pull = 1
            # Иначе: заявка ещё не созрела — ничего не штрафуем
        elif outcome == ApplicationState.REJECTED:
            prev_credit = OUTCOME_CUMULATIVE_CREDIT.get(prev_outcome, 0.0) if prev_outcome is not None else 0.0
            d_beta = max(0.0, 1.0 - prev_credit)
            if first_pull:
                add_pull = 1
        elif outcome in OUTCOME_CUMULATIVE_CREDIT:
            new_credit = OUTCOME_CUMULATIVE_CREDIT[outcome]
            prev_credit = OUTCOME_CUMULATIVE_CREDIT.get(prev_outcome, 0.0) if prev_outcome is not None else 0.0
            d_alpha = max(0.0, new_credit - prev_credit)
            if first_pull:
                add_pull = 1

        new_alpha = round(base.alpha + d_alpha, 4)
        new_beta = round(base.beta + d_beta, 4)
        new_pulls = base.pulls + add_pull
        new_mean = round(new_alpha / max(1e-6, new_alpha + new_beta), 4)
        return BanditArmStats(
            arm_id=base.arm_id,
            resume_id=base.resume_id,
            letter_style=base.letter_style,
            alpha=new_alpha,
            beta=new_beta,
            posterior_mean=new_mean,
            pulls=new_pulls,
            sampled_value=base.sampled_value,
        )
