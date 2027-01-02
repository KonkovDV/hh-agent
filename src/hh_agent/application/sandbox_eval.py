"""Локальное сравнение отбора и порядка выдачи на размеченных вакансиях."""

from __future__ import annotations

import hashlib
import json
import math
import random
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from itertools import groupby
from typing import Final

from hh_agent.domain.models import ApplicationPolicy, CandidateProfile, FitBucket, Vacancy, utc_now
from hh_agent.domain.ports import LLMProviderPort
from hh_agent.safety.jcs_merkle import canonicalize_jcs

from .filters import Tier0Filter
from .mirror_judge import MirrorHHJudge
from .scoring import (
    DEFAULT_TECH_TAXONOMY,
    ResumeSlotSelector,
    TechTaxonomy,
    Tier1HybridScorer,
    compute_batch_mixed_domain_flag,
    reorder_allowed,
)

__all__ = [
    "DEFAULT_TECH_TAXONOMY",
    "HOLDOUT_DATASET_JCS_SHA256",
    "HOLDOUT_DATASET_SHA256",
    "HOLDOUT_PREREGISTERED_CONFIG",
    "HOLDOUT_PREREGISTERED_PARAMS",
    "OUTCOME_GAIN",
    "OUTCOME_UTILITY",
    "PowerAnalysisResult",
    "SandboxComparison",
    "SandboxConfig",
    "SandboxEvaluator",
    "SandboxItem",
    "SandboxMetrics",
    "TechTaxonomy",
    "ThresholdMeasurement",
    "TostEquivalenceResult",
    "compute_batch_mixed_domain_flag",
    "compute_holdout_jcs_sha256",
    "compute_paired_power_sample_size",
    "compute_tost_equivalence",
    "reorder_allowed",
    "verify_holdout_bytes",
]

OUTCOME_UTILITY: dict[str, float] = {
    "invited": 1.0,
    "considered": 0.5,
    "rejected": 0.1,
    "irrelevant": 0.0,
}

OUTCOME_GAIN: dict[str, float] = {
    "invited": 3.0,
    "considered": 1.0,
    "rejected": 0.0,
    "irrelevant": 0.0,
}


@dataclass(frozen=True)
class SandboxItem:
    vacancy: Vacancy
    ground_truth_outcome: str
    domain: str = ""
    mixed_domain_flag: bool = False


@dataclass(frozen=True)
class SandboxConfig:
    name: str
    policy: ApplicationPolicy
    use_tier1_gate: bool = True
    use_mirror_judge: bool = True
    reorder_by_requirements: bool = True
    apply_queue_threshold: bool = False
    tier1_blend_weight: float = 0.0
    min_criteria_for_reorder: int = 0
    selective_reorder: bool = False
    t_dom: float = 0.25
    dominant_share_threshold: float = 0.50
    min_active_domains_for_mixed: int = 3

    def __post_init__(self) -> None:
        if not 0.0 <= self.tier1_blend_weight <= 1.0:
            raise ValueError("tier1_blend_weight must be between 0.0 and 1.0")
        if self.min_criteria_for_reorder < 0:
            raise ValueError("min_criteria_for_reorder must be >= 0")
        if not 0.0 <= self.t_dom <= 1.0:
            raise ValueError("t_dom must be between 0.0 and 1.0")
        if not 0.0 < self.dominant_share_threshold <= 1.0:
            raise ValueError("dominant_share_threshold must be in (0.0, 1.0]")
        if self.min_active_domains_for_mixed < 2:
            raise ValueError("min_active_domains_for_mixed must be >= 2")


HOLDOUT_DATASET_SHA256: Final[str] = "059a4eae95565ad11b99c87570fb3874e0b28a5a4be74876b97e2213857de412"
HOLDOUT_DATASET_JCS_SHA256: Final[str] = "b52eef44ec2ddb902d33e6a35dbc8a0313314e415a2a1548a278b72457efb429"


def verify_holdout_bytes(
    raw_bytes: bytes,
    *,
    expected_sha256: str | None = HOLDOUT_DATASET_SHA256,
) -> str:
    """Сверяет канонический LF SHA-256 файла holdout с закреплённым якорем пре-регистрации."""
    digest = hashlib.sha256(raw_bytes.replace(b"\r\n", b"\n")).hexdigest()
    if expected_sha256 is not None and digest != expected_sha256:
        raise ValueError(f"HOLDOUT_SHA256_MISMATCH: expected={expected_sha256}, actual={digest}")
    return digest


def compute_holdout_jcs_sha256(raw_bytes: bytes) -> str:
    """Возвращает канонический RFC 8785 (JCS) SHA-256 JSON-набора holdout."""
    parsed = json.loads(raw_bytes.decode("utf-8"))
    return hashlib.sha256(canonicalize_jcs(parsed).encode("utf-8")).hexdigest()


HOLDOUT_PREREGISTERED_PARAMS: dict[str, int | float] = {
    "t_dom": 0.25,
    "min_criteria": 5,
    "tier1_blend_weight": 0.5,
    "dominant_share_threshold": 0.50,
    "min_active_domains_for_mixed": 3,
    "tier0_floor_rub": 160000,
    "min_tier1_score": 0.35,
}

HOLDOUT_PREREGISTERED_CONFIG = SandboxConfig(
    name="selective_cascade",
    policy=ApplicationPolicy(min_salary_rub=160000, min_tier1_score=0.35),
    use_tier1_gate=True,
    use_mirror_judge=True,
    reorder_by_requirements=True,
    tier1_blend_weight=0.5,
    min_criteria_for_reorder=5,
    selective_reorder=True,
    t_dom=0.25,
    dominant_share_threshold=0.50,
    min_active_domains_for_mixed=3,
)


@dataclass(frozen=True)
class _Candidate:
    item: SandboxItem
    tier1: float
    judge: float | None
    criteria: int

    def score(self, config: SandboxConfig, threshold: int) -> float:
        if self.judge is None or not config.reorder_by_requirements or self.criteria < threshold:
            return self.tier1
        w = config.tier1_blend_weight
        return round(w * self.tier1 + (1.0 - w) * self.judge, 6) if w else self.judge


@dataclass(frozen=True)
class SandboxMetrics:
    config_name: str
    k: int
    q_at_k: float
    ndcg_at_k: float
    precision_at_k: float
    recall_at_k: float
    llm_calls: int
    total_vacancies: int
    token_savings_ratio: float
    selected_ids: tuple[str, ...]
    per_item_gains: tuple[float, ...] = ()
    tie_averaged_ndcg: float = 0.0
    ranked_count: int = 0
    abstained_count: int = 0
    abstention_ratio: float = 0.0
    batch_mixed_domain: bool = False


@dataclass(frozen=True)
class ThresholdMeasurement:
    min_criteria: int
    eligible: int
    metrics: SandboxMetrics


@dataclass(frozen=True)
class SandboxComparison:
    baseline: SandboxMetrics
    tuned: SandboxMetrics
    delta_q_at_k: float
    delta_ndcg_at_k: float
    delta_precision_at_k: float
    delta_recall_at_k: float
    delta_token_savings: float
    gain_ci95: tuple[float, float] = (0.0, 0.0)
    sign_flip_p_value: float = 1.0
    promotion_approved: bool = False

    @property
    def ndcg_ci95(self) -> tuple[float, float]:
        """Совместимость со старым API. Интервал относится к разности вкладов вакансий."""
        return self.gain_ci95


def _dcg(gains: list[float]) -> float:
    return sum((gain / math.log2(idx + 2)) for idx, gain in enumerate(gains))


def _expected_dcg(scored: list[tuple[float, SandboxItem]], k: int) -> float:
    """Усреднить выигрыш по всем перестановкам внутри групп равных баллов.

    В последнюю группу входят и вакансии за границей K. На каждую занятую
    позицию приходится средний выигрыш всей группы (McSherry и Najork, 2008).
    """
    gains: list[float] = []
    for _, group in groupby(scored, key=lambda pair: pair[0]):
        values = [OUTCOME_GAIN[item.ground_truth_outcome] for _, item in group]
        gains.extend([sum(values) / len(values)] * min(len(values), k - len(gains)))
        if len(gains) == k:
            break
    return _dcg(gains)


@dataclass(frozen=True)
class TostEquivalenceResult:
    """Результат парного TOST-теста эквивалентности в пределах заданного допуска `margin`."""

    n: int
    mean_diff: float
    std_diff: float
    margin: float
    alpha: float
    t_lower: float | None
    p_lower: float
    t_upper: float | None
    p_upper: float
    tost_p_value: float
    equivalent: bool
    zero_variance: bool = False
    informative_judge_test: bool = True
    interpretation_code: str = "standard_tost"


@dataclass(frozen=True)
class PowerAnalysisResult:
    """Оценка минимального размера выборки для парного эксперимента."""

    sigma: float
    delta: float
    alpha: float
    power: float
    paired_diff_sd: bool
    z_alpha: float
    z_beta: float
    required_n: int
    required_n_exact_t: int | None = None


def _betacf(a: float, b: float, x: float) -> float:
    """Модифицированный метод Ленца для цепной дроби неполной бета-функции (Numerical Recipes)."""
    max_iter = 200
    eps = 3.0e-12
    fpmin = 1.0e-300
    qab = a + b
    qap = a + 1.0
    qam = a - 1.0
    c = 1.0
    d = 1.0 - qab * x / qap
    if abs(d) < fpmin:
        d = fpmin
    d = 1.0 / d
    h = d
    for m in range(1, max_iter + 1):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        if abs(d) < fpmin:
            d = fpmin
        c = 1.0 + aa / c
        if abs(c) < fpmin:
            c = fpmin
        d = 1.0 / d
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        if abs(d) < fpmin:
            d = fpmin
        c = 1.0 + aa / c
        if abs(c) < fpmin:
            c = fpmin
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < eps:
            break
    return h


def _regularized_incomplete_beta(x: float, a: float, b: float) -> float:
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    bt = math.exp(
        math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b) + a * math.log(x) + b * math.log(1.0 - x)
    )
    if x < (a + 1.0) / (a + b + 2.0):
        return bt * _betacf(a, b, x) / a
    return 1.0 - bt * _betacf(b, a, 1.0 - x) / b


def _student_t_sf(t_stat: float, df: int) -> float:
    """Хвостовая вероятность P(T_df > t_stat) для распределения Стьюдента на чистом stdlib."""
    if df <= 0:
        raise ValueError("df must be positive")
    if t_stat == 0.0:
        return 0.5
    x = df / (df + t_stat * t_stat)
    tail = 0.5 * _regularized_incomplete_beta(x, df / 2.0, 0.5)
    return tail if t_stat > 0.0 else 1.0 - tail


def _student_t_ppf(p: float, df: int) -> float:
    """Квантиль распределения Стьюдента P(T_df <= t) = p бисекцией по `_student_t_sf`."""
    if not 0.0 < p < 1.0:
        raise ValueError("p must be strictly between 0 and 1")
    if p == 0.5:
        return 0.0
    if p < 0.5:
        return -_student_t_ppf(1.0 - p, df)
    target_sf = 1.0 - p
    lo, hi = 0.0, 1.0
    while _student_t_sf(hi, df) > target_sf and hi < 1e6:
        hi *= 2.0
    for _ in range(80):
        mid = 0.5 * (lo + hi)
        if _student_t_sf(mid, df) > target_sf:
            lo = mid
        else:
            hi = mid
        if hi - lo < 1e-10:
            break
    return 0.5 * (lo + hi)


def _norm_cdf(z: float) -> float:
    return 0.5 * (1.0 + math.erf(z / math.sqrt(2.0)))


def _norm_ppf(p: float) -> float:
    """Квантиль стандартного нормального распределения бисекцией с точностью 1e-12."""
    if not 0.0 < p < 1.0:
        raise ValueError("p must be strictly between 0 and 1")
    lo, hi = -10.0, 10.0
    for _ in range(100):
        mid = 0.5 * (lo + hi)
        if _norm_cdf(mid) < p:
            lo = mid
        else:
            hi = mid
        if hi - lo < 1e-12:
            break
    return 0.5 * (lo + hi)


def compute_tost_equivalence(
    diffs: Sequence[float],
    *,
    margin: float = 0.02,
    alpha: float = 0.05,
) -> TostEquivalenceResult:
    """Двусторонний парный тест эквивалентности TOST (H0: |mu| >= margin против H1: |mu| < margin)."""
    n = len(diffs)
    if n < 2:
        raise ValueError("TOST requires at least 2 paired differences")
    if margin <= 0.0 or not math.isfinite(margin):
        raise ValueError("margin must be positive and finite")
    if not 0.0 < alpha < 0.5:
        raise ValueError("alpha must be in (0, 0.5)")
    mean_d = sum(diffs) / n
    var_d = sum((d - mean_d) ** 2 for d in diffs) / (n - 1)
    std_d = math.sqrt(max(0.0, var_d))
    if std_d <= 1e-15:
        inside = abs(mean_d) < margin
        p_val = 0.0 if inside else 1.0
        is_trivial_zero = abs(mean_d) <= 1e-15
        informative = not is_trivial_zero
        interpretation = (
            "zero_variance_trivial_equivalence_check_abstention"
            if is_trivial_zero
            else "zero_variance_constant_shift"
        )
        return TostEquivalenceResult(
            n=n,
            mean_diff=round(mean_d, 6),
            std_diff=0.0,
            margin=float(margin),
            alpha=float(alpha),
            t_lower=None,
            p_lower=p_val,
            t_upper=None,
            p_upper=p_val,
            tost_p_value=p_val,
            equivalent=inside,
            zero_variance=True,
            informative_judge_test=informative,
            interpretation_code=interpretation,
        )
    se = std_d / math.sqrt(n)
    df = n - 1
    t_lower = (mean_d + margin) / se
    t_upper = (mean_d - margin) / se
    p_lower = _student_t_sf(t_lower, df)
    p_upper = 1.0 - _student_t_sf(t_upper, df)
    p_tost = max(p_lower, p_upper)
    return TostEquivalenceResult(
        n=n,
        mean_diff=round(mean_d, 6),
        std_diff=round(std_d, 6),
        margin=float(margin),
        alpha=float(alpha),
        t_lower=round(t_lower, 6),
        p_lower=round(p_lower, 6),
        t_upper=round(t_upper, 6),
        p_upper=round(p_upper, 6),
        tost_p_value=round(p_tost, 6),
        equivalent=p_tost < alpha,
        zero_variance=False,
    )


def compute_paired_power_sample_size(
    sigma: float,
    delta: float,
    *,
    alpha: float = 0.05,
    power: float = 0.80,
    paired_diff_sd: bool = False,
) -> PowerAnalysisResult:
    """Минимальный размер выборки: n = ceil((z_{1-alpha/2} + z_{1-beta})^2 * c * sigma^2 / delta^2).

    При `paired_diff_sd=False` используется консервативный коэффициент `c = 2` (для общего SD наблюдений);
    при `paired_diff_sd=True` передаётся SD парных разностей (`c = 1`).
    """
    if sigma <= 0.0 or not math.isfinite(sigma):
        raise ValueError("sigma must be positive and finite")
    if delta <= 0.0 or not math.isfinite(delta):
        raise ValueError("delta must be positive and finite")
    if not 0.0 < alpha < 1.0:
        raise ValueError("alpha must be in (0, 1)")
    if not 0.0 < power < 1.0:
        raise ValueError("power must be in (0, 1)")
    z_alpha = _norm_ppf(1.0 - alpha / 2.0)
    z_beta = _norm_ppf(power)
    factor = 1.0 if paired_diff_sd else 2.0
    raw_n = ((z_alpha + z_beta) ** 2) * factor * (sigma * sigma) / (delta * delta)
    req_z = max(2, math.ceil(raw_n - 1e-12))
    req_t = req_z
    while req_t < 10_000:
        df = req_t - 1
        t_alpha = _student_t_ppf(1.0 - alpha / 2.0, df)
        t_beta = _student_t_ppf(power, df)
        needed = ((t_alpha + t_beta) ** 2) * factor * (sigma * sigma) / (delta * delta)
        if req_t >= needed - 1e-12:
            break
        req_t += 1
    return PowerAnalysisResult(
        sigma=round(sigma, 6),
        delta=round(delta, 6),
        alpha=float(alpha),
        power=float(power),
        paired_diff_sd=paired_diff_sd,
        z_alpha=round(z_alpha, 6),
        z_beta=round(z_beta, 6),
        required_n=req_z,
        required_n_exact_t=req_t,
    )


def _bootstrap_ci95(diffs: list[float], n_boot: int = 2000, seed: int = 2026) -> tuple[float, float]:
    if not diffs:
        return (0.0, 0.0)
    rng = random.Random(seed)
    n = len(diffs)
    means: list[float] = []
    for _ in range(n_boot):
        sample = [diffs[rng.randrange(n)] for _ in range(n)]
        means.append(sum(sample) / n)
    means.sort()
    lo = means[int(0.025 * (n_boot - 1))]
    hi = means[int(0.975 * (n_boot - 1))]
    return (round(lo, 4), round(hi, 4))


def min_achievable_sign_flip_p(n: int) -> float | None:
    """Минимально достижимое двустороннее p-значение парного sign-flip теста: 2 / 2^n."""
    if n <= 0:
        return None
    return round(min(1.0, 2.0 / float(1 << min(n, 30))), 6)


def _paired_sign_flip_p_value(diffs: list[float], n_perm: int = 2000, seed: int = 2026) -> float:
    non_zero = [d for d in diffs if abs(d) > 1e-12]
    m = len(non_zero)
    if m == 0:
        return 1.0
    observed_sum = abs(sum(non_zero))
    if m <= 12:
        half = 1 << (m - 1)
        extreme_half = 0
        for mask in range(half):
            signed_sum = non_zero[0]
            for bit in range(1, m):
                signed_sum += non_zero[bit] if (mask & (1 << (bit - 1))) else -non_zero[bit]
            if abs(signed_sum) >= observed_sum - 1e-12:
                extreme_half += 1
        return round((2 * extreme_half) / (1 << m), 4)
    observed = observed_sum / m
    rng = random.Random(seed)
    extreme = 0
    for _ in range(n_perm):
        perm_mean = abs(sum((d if rng.random() < 0.5 else -d) for d in non_zero) / m)
        if perm_mean >= observed - 1e-12:
            extreme += 1
    return round((extreme + 1) / (n_perm + 1), 4)


class SandboxEvaluator:
    """Попарно сравнивает две конфигурации агента на одном размеченном датасете."""

    def __init__(self, llm_factory: Callable[[], LLMProviderPort]) -> None:
        self.llm_factory = llm_factory

    def evaluate_config(
        self,
        config: SandboxConfig,
        items: list[SandboxItem],
        profile: CandidateProfile,
        k: int = 5,
        now: datetime | None = None,
    ) -> SandboxMetrics:
        candidates, calls = self._prepare(config, items, profile, k, now)
        return self._rank(config, items, candidates, calls, k, config.min_criteria_for_reorder)

    def sweep_criteria(
        self, config: SandboxConfig, items: list[SandboxItem], profile: CandidateProfile,
        k: int = 5, now: datetime | None = None,
    ) -> tuple[ThresholdMeasurement, ...]:
        """Replay every distinct threshold on one frozen set of assessments, without tuning the policy."""
        if not config.use_mirror_judge or not config.reorder_by_requirements:
            raise ValueError("A threshold sweep requires requirement-based reordering")
        candidates, calls = self._prepare(config, items, profile, k, now)
        # For a row with c criteria the ordering rule switches only at c + 1.
        thresholds = {0, 3, 5, 7, config.min_criteria_for_reorder}
        thresholds.update(c.criteria + 1 for c in candidates)
        return tuple(
            ThresholdMeasurement(
                threshold, sum(c.criteria >= threshold for c in candidates),
                self._rank(config, items, candidates, calls, k, threshold),
            )
            for threshold in sorted(thresholds)
        )

    def _prepare(
        self, config: SandboxConfig, items: list[SandboxItem], profile: CandidateProfile,
        k: int, now: datetime | None,
    ) -> tuple[list[_Candidate], int]:
        if k <= 0:
            raise ValueError("k must be positive")
        if len({item.vacancy.vacancy_id for item in items}) != len(items):
            raise ValueError("Duplicate vacancy_id in sandbox dataset")
        if any(item.ground_truth_outcome not in OUTCOME_GAIN for item in items):
            raise ValueError("Unknown ground_truth_outcome in sandbox dataset")
        ref_now = now or utc_now()
        tier0 = Tier0Filter(config.policy)
        tier1 = Tier1HybridScorer()
        selector = ResumeSlotSelector(config.policy.dilution_penalty_weight)
        judge = MirrorHHJudge(self.llm_factory(), config.policy)

        llm_calls = 0
        candidates: list[_Candidate] = []

        for item in items:
            t0 = tier0.evaluate(item.vacancy, profile, now=ref_now)
            if not t0.passed:
                continue

            t1 = tier1.score(item.vacancy, profile, now=ref_now)
            if config.use_tier1_gate and t1.score < config.policy.min_tier1_score:
                continue

            if config.use_mirror_judge:
                llm_calls += 1
                slot = selector.select(item.vacancy, profile, now=ref_now).selected_slot
                report = judge.evaluate(item.vacancy, slot, profile)
                if report.deterministic_score is None or report.cutoff_failed or (config.apply_queue_threshold and report.bucket == FitBucket.SKIP):
                    continue
                candidates.append(_Candidate(item, t1.score, report.deterministic_score, len(report.evaluations)))
            else:
                candidates.append(_Candidate(item, t1.score, None, 0))
        return candidates, llm_calls

    @staticmethod
    def _rank(
        config: SandboxConfig, items: list[SandboxItem], candidates: list[_Candidate],
        llm_calls: int, k: int, threshold: int,
    ) -> SandboxMetrics:
        batch_mixed = False
        abstained_count = 0
        if config.selective_reorder:
            batch_mixed = compute_batch_mixed_domain_flag(
                [(c.item.vacancy, c.item.domain) for c in candidates],
                taxonomy=DEFAULT_TECH_TAXONOMY,
                min_active_domains=config.min_active_domains_for_mixed,
                dominant_share_threshold=config.dominant_share_threshold,
            )
            scored_items: list[tuple[float, SandboxItem]] = []
            for c in candidates:
                allowed = reorder_allowed(
                    c.item.vacancy,
                    c.criteria,
                    t_dom=config.t_dom,
                    min_criteria=threshold,
                    taxonomy=DEFAULT_TECH_TAXONOMY,
                    domain=c.item.domain,
                    mixed_domain_flag=c.item.mixed_domain_flag or batch_mixed,
                )
                if allowed:
                    scored_items.append((c.score(config, threshold), c.item))
                else:
                    abstained_count += 1
                    scored_items.append((c.tier1, c.item))
        else:
            scored_items = [(c.score(config, threshold), c.item) for c in candidates]
        pred_map = {item.vacancy.vacancy_id: score for score, item in scored_items}
        scored_items.sort(key=lambda pair: pair[0], reverse=True)
        top_k = scored_items[:k]

        utilities = [OUTCOME_UTILITY.get(it.ground_truth_outcome, 0.0) for _, it in top_k]
        q_at_k = sum(utilities) / max(1, k)

        gains_top_k = [OUTCOME_GAIN.get(it.ground_truth_outcome, 0.0) for _, it in top_k]
        ideal_gains = sorted(
            (OUTCOME_GAIN.get(it.ground_truth_outcome, 0.0) for it in items),
            reverse=True,
        )[:k]
        idcg = _dcg(ideal_gains)
        ndcg_at_k = _dcg(gains_top_k) / idcg if idcg > 0 else 0.0

        relevant_total = sum(
            1 for it in items if it.ground_truth_outcome in {"invited", "considered"}
        )
        relevant_in_top = sum(
            1 for _, it in top_k if it.ground_truth_outcome in {"invited", "considered"}
        )
        precision_at_k = relevant_in_top / max(1, len(top_k)) if top_k else 0.0
        recall_at_k = relevant_in_top / max(1, relevant_total) if relevant_total else 0.0
        token_savings = 1.0 - (llm_calls / max(1, len(items)))

        # По-вакансионный нормированный вклад в качество (на max(OUTCOME_GAIN)=3.0 для TOST/sign-flip)
        max_gain = max(OUTCOME_GAIN.values()) or 1.0
        per_item = tuple(
            pred_map.get(it.vacancy.vacancy_id, 0.0) * (OUTCOME_GAIN.get(it.ground_truth_outcome, -1.0) / max_gain)
            for it in items
        )

        return SandboxMetrics(
            config_name=config.name,
            k=k,
            q_at_k=round(q_at_k, 4),
            ndcg_at_k=round(ndcg_at_k, 4),
            precision_at_k=round(precision_at_k, 4),
            recall_at_k=round(recall_at_k, 4),
            llm_calls=llm_calls,
            total_vacancies=len(items),
            token_savings_ratio=round(max(0.0, token_savings), 4),
            selected_ids=tuple(it.vacancy.vacancy_id for _, it in top_k),
            per_item_gains=per_item,
            tie_averaged_ndcg=round(_expected_dcg(scored_items, k) / idcg, 4) if idcg else 0.0,
            ranked_count=len(scored_items),
            abstained_count=abstained_count,
            abstention_ratio=round(abstained_count / max(1, len(candidates)), 4) if candidates else 0.0,
            batch_mixed_domain=batch_mixed,
        )

    def compare(
        self,
        baseline: SandboxConfig,
        tuned: SandboxConfig,
        items: list[SandboxItem],
        profile: CandidateProfile,
        k: int = 5,
        now: datetime | None = None,
    ) -> SandboxComparison:
        now = now or utc_now()
        b = self.evaluate_config(baseline, items, profile, k=k, now=now)
        t = self.evaluate_config(tuned, items, profile, k=k, now=now)
        diffs = [tg - bg for tg, bg in zip(t.per_item_gains, b.per_item_gains, strict=True)]
        ci95 = _bootstrap_ci95(diffs)
        p_val = _paired_sign_flip_p_value(diffs)
        promoted = (
            t.ndcg_at_k >= b.ndcg_at_k
            and t.tie_averaged_ndcg >= b.tie_averaged_ndcg
            and ci95[0] > 0.0
            and p_val < 0.05
        )

        return SandboxComparison(
            baseline=b,
            tuned=t,
            delta_q_at_k=round(t.q_at_k - b.q_at_k, 4),
            delta_ndcg_at_k=round(t.ndcg_at_k - b.ndcg_at_k, 4),
            delta_precision_at_k=round(t.precision_at_k - b.precision_at_k, 4),
            delta_recall_at_k=round(t.recall_at_k - b.recall_at_k, 4),
            delta_token_savings=round(t.token_savings_ratio - b.token_savings_ratio, 4),
            gain_ci95=ci95,
            sign_flip_p_value=p_val,
            promotion_approved=promoted,
        )
