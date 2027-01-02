"""IsotonicCalibrator (PAVA), Brier Score, ECE и Selective Abstention (2026–2027 LLM-Judge)."""

from __future__ import annotations

import math

from hh_agent.domain.models import CalibrationReport


def wilson_interval(successes: float, n: int, z: float = 1.96) -> tuple[float, float]:
    """Приближённый доверительный интервал Уилсона для биномиальной доли на малых выборках."""
    if n <= 0:
        return (0.0, 1.0)
    p = min(1.0, max(0.0, float(successes) / float(n)))
    z2 = z * z
    denom = 1.0 + z2 / float(n)
    center = (p + z2 / (2.0 * n)) / denom
    half = (z * math.sqrt((p * (1.0 - p) + z2 / (4.0 * n)) / float(n))) / denom
    return (round(max(0.0, center - half), 4), round(min(1.0, center + half), 4))


class SplitConformalClassifier:
    """Split Conformal Prediction (Vovk et al.) на чистом Python stdlib.

    Строит конечно-выборочное множество предсказаний `{0}`, `{1}` или `{0, 1}`
    с гарантией покрытия `>= 1 - alpha` без допущений о распределении оценок.
    """

    def __init__(self) -> None:
        self._q_hat: float | None = None
        self._alpha: float = 0.10

    @property
    def is_fitted(self) -> bool:
        return self._q_hat is not None

    def fit(
        self,
        cal_scores: list[float],
        cal_labels: list[int],
        alpha: float = 0.10,
    ) -> dict[str, float]:
        if len(cal_scores) != len(cal_labels) or not cal_scores:
            raise ValueError("cal_scores и cal_labels должны быть непустыми и одинаковой длины")
        if not (0.0 < alpha < 1.0):
            raise ValueError("alpha должен лежать в (0, 1)")
        n = len(cal_scores)
        nonconf: list[float] = []
        for s, y in zip(cal_scores, cal_labels, strict=True):
            if isinstance(y, bool) or y not in (0, 1):
                raise ValueError(f"cal_labels должен содержать только 0 или 1, получено: {y!r}")
            p = min(1.0, max(0.0, float(s)))
            nonconf.append(1.0 - p if int(y) == 1 else p)
        nonconf.sort()
        rank = math.ceil((n + 1) * (1.0 - alpha))
        self._q_hat = float("inf") if rank > n else nonconf[max(0, rank - 1)]
        self._alpha = alpha
        return {
            "alpha": round(alpha, 4),
            "q_hat": round(self._q_hat, 4),
            "sample_size": float(n),
            "coverage_target": round(1.0 - alpha, 4),
            "low_sample_warning": 1.0 if n < 20 else 0.0,
        }

    def predict_set(self, score: float) -> set[int]:
        if self._q_hat is None:
            return {0, 1}
        p = min(1.0, max(0.0, float(score)))
        pred: set[int] = set()
        if (1.0 - p) <= self._q_hat:
            pred.add(1)
        if p <= self._q_hat:
            pred.add(0)
        return pred

    def should_abstain(self, score: float) -> bool:
        """Возвращает True при неопределённости (множество `{0, 1}` или пустое)."""
        return len(self.predict_set(score)) != 1


class IsotonicCalibrator:
    """Pool Adjacent Violators Algorithm (PAVA) на чистом Python stdlib.

    Превращает некалиброванный балл `MirrorHHJudge` [0..1] в монотонную
    калиброванную вероятность приглашения `P(invite | score)`.
    """

    def __init__(self) -> None:
        self._points: list[tuple[float, float]] = []

    @property
    def is_fitted(self) -> bool:
        return bool(self._points)

    def fit(self, scores: list[float], labels: list[float]) -> CalibrationReport:
        if len(scores) != len(labels) or not scores:
            raise ValueError("scores и labels должны быть непустыми и одинаковой длины")

        paired = sorted(zip(scores, labels, strict=True), key=lambda pair: pair[0])
        # Каждый блок: [sum_y, count, max_x]
        blocks: list[list[float]] = []
        for x, y in paired:
            blocks.append([float(y), 1.0, float(x)])
            while len(blocks) >= 2:
                prev_mean = blocks[-2][0] / blocks[-2][1]
                curr_mean = blocks[-1][0] / blocks[-1][1]
                if prev_mean <= curr_mean:
                    break
                # Нарушение монотонности -> объединяем соседние блоки
                last = blocks.pop()
                blocks[-1][0] += last[0]
                blocks[-1][1] += last[1]
                blocks[-1][2] = max(blocks[-1][2], last[2])

        self._points = [(blk[2], round(blk[0] / blk[1], 6)) for blk in blocks]

        probs = [self.predict_proba(x) for x in scores]
        brier = sum((p - y) ** 2 for p, y in zip(probs, labels, strict=True)) / len(labels)
        ece = self._expected_calibration_error(probs, labels, n_bins=5)

        return CalibrationReport(
            brier_score=round(brier, 4),
            ece=round(ece, 4),
            sample_size=len(scores),
            points=list(self._points),
        )

    def predict_proba(self, score: float) -> float:
        if not self._points:
            return round(min(1.0, max(0.0, score)), 4)
        for max_x, prob in self._points:
            if score <= max_x:
                return round(min(1.0, max(0.0, prob)), 4)
        return round(min(1.0, max(0.0, self._points[-1][1])), 4)

    @staticmethod
    def should_abstain(prob: float, low: float = 0.35, high: float = 0.55) -> bool:
        return low <= prob <= high

    @staticmethod
    def _expected_calibration_error(probs: list[float], labels: list[float], n_bins: int = 5) -> float:
        n = len(probs)
        ece = 0.0
        for b in range(n_bins):
            lo = b / n_bins
            hi = (b + 1) / n_bins
            idx = [
                i for i, p in enumerate(probs)
                if (lo <= p < hi) or (b == n_bins - 1 and p == 1.0)
            ]
            if not idx:
                continue
            avg_conf = sum(probs[i] for i in idx) / len(idx)
            avg_acc = sum(labels[i] for i in idx) / len(idx)
            ece += (len(idx) / n) * abs(avg_conf - avg_acc)
        return ece
