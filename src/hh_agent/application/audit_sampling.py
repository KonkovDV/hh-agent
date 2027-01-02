"""Weighted audit sampling with reproducible seed and provenance digest (Efraimidis-Spirakis).

The seed can be an externally committed future value (for example, a hash of a block
published after the selection list was fixed), making the sample unpredictable for the
party being audited while still verifiable after the fact.
"""

from __future__ import annotations

import hashlib
import math
import random
from collections.abc import Sequence
from dataclasses import dataclass


@dataclass(frozen=True)
class AuditSample[T]:
    selected: tuple[T, ...]
    sample_size: int
    seed_sha256: str
    selection_commitment_sha256: str


def _seed_to_int(seed: bytes | int | str) -> int:
    if isinstance(seed, bool):
        raise ValueError("seed must be bytes, int or str")
    if isinstance(seed, int):
        return seed
    raw = seed if isinstance(seed, bytes) else seed.encode("utf-8")
    return int.from_bytes(hashlib.sha256(raw).digest(), "big")


def weighted_sample_without_replacement[T](
    items: Sequence[T],
    weights: Sequence[float],
    sample_size: int,
    *,
    seed: bytes | int | str,
) -> AuditSample[T]:
    """Select sample_size items with probability proportional to weights (Efraimidis-Spirakis)."""
    if len(items) != len(weights):
        raise ValueError("items and weights must have the same length")
    if not 1 <= sample_size <= len(items):
        raise ValueError("sample_size must be between 1 and len(items)")
    if any(not math.isfinite(w) or w <= 0.0 for w in weights):
        raise ValueError("all weights must be positive finite numbers")
    seed_int = _seed_to_int(seed)
    rng = random.Random(seed_int)
    keyed: list[tuple[float, int, T]] = []
    for index, (item, weight) in enumerate(zip(items, weights, strict=True)):
        # log(u) / w is monotone-equivalent to Efraimidis-Spirakis key u ** (1 / w).
        key = math.log(max(rng.random(), 1e-300)) / float(weight)
        keyed.append((key, index, item))
    keyed.sort(key=lambda row: (row[0], row[1]), reverse=True)
    selected = tuple(item for _, _, item in keyed[:sample_size])
    commitment = hashlib.sha256(
        repr((list(items), [float(w) for w in weights], sample_size)).encode("utf-8")
    ).hexdigest()
    return AuditSample(
        selected=selected,
        sample_size=sample_size,
        seed_sha256=hashlib.sha256(str(seed_int).encode("ascii")).hexdigest(),
        selection_commitment_sha256=commitment,
    )
