"""Anytime-valid e-process for bounded sequential observations (Ville's inequality)."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

_DEFAULT_LAMBDAS: tuple[float, ...] = tuple(i / 20.0 for i in range(1, 19))


@dataclass(frozen=True)
class EProcessResult:
    e_value: float
    threshold: float
    rejected: bool
    observations: int
    lambda_grid: tuple[float, ...]
    trajectory: tuple[float, ...]


def compute_betting_e_process(
    observations: Sequence[float],
    *,
    null_mean: float,
    alpha: float = 0.05,
    lambdas: Sequence[float] = _DEFAULT_LAMBDAS,
) -> EProcessResult:
    """One-sided e-process for H0: E[X] <= null_mean with X in [0, 1].

    Wealth for each betting fraction lambda multiplies by 1 + lambda * (x - null_mean).
    Averaging the non-negative martingales gives an e-value; rejecting at e >= 1/alpha
    controls type-I error at any stopping time by Ville's inequality.
    """
    if not observations:
        raise ValueError("observations must not be empty")
    if not 0.0 <= null_mean <= 1.0:
        raise ValueError("null_mean must be in [0, 1]")
    if not 0.0 < alpha < 1.0:
        raise ValueError("alpha must be in (0, 1)")
    if not lambdas or any(not math.isfinite(lam) or lam <= 0.0 or lam >= 1.0 for lam in lambdas):
        raise ValueError("lambdas must be in (0, 1)")
    if any(not math.isfinite(x) or x < 0.0 or x > 1.0 for x in observations):
        raise ValueError("observations must be finite and in [0, 1]")
    wealths = [1.0 for _ in lambdas]
    trajectory: list[float] = []
    for x in observations:
        for i, lam in enumerate(lambdas):
            factor = 1.0 + lam * (x - null_mean)
            wealths[i] *= max(0.0, factor)
        trajectory.append(sum(wealths) / len(wealths))
    e_value = trajectory[-1]
    threshold = 1.0 / alpha
    return EProcessResult(
        e_value=round(e_value, 6),
        threshold=round(threshold, 6),
        rejected=e_value >= threshold,
        observations=len(observations),
        lambda_grid=tuple(lambdas),
        trajectory=tuple(round(v, 6) for v in trajectory),
    )
