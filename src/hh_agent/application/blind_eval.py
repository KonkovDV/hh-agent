"""Слепая мультипрофессиональная разметка и выбор порядка выдачи (C1/C2/C4)."""

from __future__ import annotations

import hashlib
import math
import random
from collections import defaultdict
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from datetime import datetime
from itertools import groupby
from typing import Any

from hh_agent.domain.models import (
    ApplicationPolicy,
    CandidateProfile,
    FitBucket,
    Vacancy,
    utc_now,
)
from hh_agent.domain.ports import LLMProviderPort
from hh_agent.safety.jcs_merkle import canonicalize_jcs

from .filters import Tier0Filter
from .mirror_judge import MirrorHHJudge
from .pii import redact_public_fields
from .sandbox_eval import _bootstrap_ci95, _paired_sign_flip_p_value, min_achievable_sign_flip_p
from .scoring import ResumeSlotSelector, Tier1HybridScorer

BASELINE_STRATEGY_NAME = "filtered_tier1"
RELEVANCE_CATEGORIES: tuple[int, ...] = (0, 1, 2)
RELEVANCE_GAIN: dict[int, float] = {
    0: 0.0,  # не подходит
    1: 1.0,  # пограничный случай
    2: 3.0,  # подходит
}
_VALID_RECONCILED_STATUSES = frozenset({"unanimous", "adjudicated", "unresolved"})


@dataclass(frozen=True)
class BlindEvalPair:
    pair_id: str
    profession: str
    profile_id: str
    profile: CandidateProfile
    vacancy: Vacancy
    canonical_profile_id: str = ""
    group_id: str = ""
    relocation_mode: str = ""
    salary_floor_mode: str = ""
    work_format_slice: str = ""

    def __post_init__(self) -> None:
        if not self.canonical_profile_id.strip():
            object.__setattr__(self, "canonical_profile_id", self.profile_id)
        if not self.group_id.strip():
            object.__setattr__(self, "group_id", self.pair_id)


@dataclass(frozen=True)
class BlindBundle:
    bundle_id: str
    data_origin: str
    pairs: tuple[BlindEvalPair, ...]


@dataclass(frozen=True)
class ReviewerLabel:
    pair_id: str
    relevance: int
    mandatory_violation: bool
    has_unknown_gap: bool
    note: str = ""

    def __post_init__(self) -> None:
        if not self.pair_id.strip():
            raise ValueError("INVALID_PAIR_ID")
        if type(self.relevance) is not int or self.relevance not in RELEVANCE_GAIN:
            raise ValueError("INVALID_RELEVANCE")
        if type(self.mandatory_violation) is not bool or type(self.has_unknown_gap) is not bool:
            raise ValueError("INVALID_LABEL_FLAG")


@dataclass(frozen=True)
class ReviewerSheet:
    reviewer_id: str
    dataset_sha256: str
    labels: tuple[ReviewerLabel, ...]


@dataclass(frozen=True)
class ReconciledLabel:
    pair_id: str
    relevance: int | None
    mandatory_violation: bool | None
    has_unknown_gap: bool | None
    status: str
    reviewer_a_relevance: int
    reviewer_b_relevance: int
    reviewer_a_mandatory_violation: bool
    reviewer_b_mandatory_violation: bool
    reviewer_a_has_unknown_gap: bool
    reviewer_b_has_unknown_gap: bool
    adjudication_note: str = ""

    def __post_init__(self) -> None:
        if self.status not in _VALID_RECONCILED_STATUSES:
            raise ValueError("INVALID_RECONCILED_STATUS")
        a = ReviewerLabel(self.pair_id, self.reviewer_a_relevance, self.reviewer_a_mandatory_violation,
                          self.reviewer_a_has_unknown_gap)
        b = ReviewerLabel(self.pair_id, self.reviewer_b_relevance, self.reviewer_b_mandatory_violation,
                          self.reviewer_b_has_unknown_gap)
        if (a == b) != (self.status == "unanimous"):
            raise ValueError("INCONSISTENT_REVIEWERS")
        if self.status == "unresolved":
            if (self.relevance, self.mandatory_violation, self.has_unknown_gap) != (None, None, None):
                raise ValueError("UNRESOLVED_WITH_DECISION")
        else:
            if self.relevance is None or self.mandatory_violation is None or self.has_unknown_gap is None:
                raise ValueError("INCOMPLETE_DECISION")
            final = ReviewerLabel(self.pair_id, self.relevance, self.mandatory_violation, self.has_unknown_gap)
            if self.status == "unanimous" and final != a:
                raise ValueError("INCONSISTENT_UNANIMOUS_LABEL")


@dataclass(frozen=True)
class AgreementReport:
    total_pairs: int
    exact_agreement_rate: float
    cohen_kappa: float | None
    quadratic_weighted_kappa: float | None
    mandatory_violation_agreement_rate: float
    disagreement_pair_ids: tuple[str, ...]
    per_profession: dict[str, dict[str, Any]]
    gwet_ac1: float | None = None
    gwet_ac2: float | None = None
    krippendorff_alpha_interval: float | None = None
    krippendorff_alpha_ordinal: float | None = None
    mandatory_violation_gwet_ac1: float | None = None
    c1_gate_status: str = "RUBRIC_REVISION_REQUIRED"
    c1_gate_reasons: tuple[str, ...] = ()
    pilot_sample_adequacy: str = "underpowered_smoke"


@dataclass(frozen=True)
class RankingStrategy:
    name: str
    reorder_by_requirements: bool
    tier1_blend_weight: float = 0.0
    min_criteria_for_reorder: int = 0
    apply_queue_threshold: bool = False

    def __post_init__(self) -> None:
        if not self.name.strip():
            raise ValueError("INVALID_STRATEGY_NAME")
        if not 0.0 <= self.tier1_blend_weight <= 1.0:
            raise ValueError("tier1_blend_weight must be between 0.0 and 1.0")
        if self.min_criteria_for_reorder < 0:
            raise ValueError("min_criteria_for_reorder must be >= 0")


@dataclass(frozen=True)
class ProfileStrategyMetrics:
    profession: str
    profile_id: str
    strategy: str
    total_pairs: int
    ranked_count: int
    tie_averaged_ndcg: float | None
    suitable_total: int
    false_exclusions: int
    false_exclusion_rate: float | None
    manual_review_count: int
    manual_review_rate: float | None
    missed_mandatory_violations: int
    selected_pair_ids: tuple[str, ...]


@dataclass(frozen=True)
class ProfessionStrategySummary:
    profession: str
    strategy: str
    total_profiles: int
    evaluable_profiles: int
    mean_tie_averaged_ndcg: float | None
    mean_false_exclusion_rate: float | None
    total_false_exclusions: int
    mean_manual_review_rate: float | None
    total_manual_reviews: int
    total_missed_mandatory_violations: int


@dataclass(frozen=True)
class ProfessionPromotionDecision:
    profession: str
    decision: str
    selected_strategy: str
    baseline_mean_ndcg: float | None
    selected_mean_ndcg: float | None
    reasons: tuple[str, ...]
    candidate_rejections: dict[str, tuple[str, ...]]
    delta_ndcg_ci95: tuple[float, float] | None = None
    sign_flip_p_value: float | None = None
    min_achievable_p_value: float | None = None
    underpowered_for_alpha_005: bool = False
    ci_low_sample_warning: bool = False
    baseline_manual_review_rate: float | None = None
    c1_diagnostic_verdict: str = "ELIGIBLE_FOR_EMPIRICAL_COMPARISON"


@dataclass(frozen=True)
class IntentSliceSummary:
    """Ортогональный разрез nDCG@k по намерению кандидата (relocation, salary floor, work format)."""

    axis: str
    slice_value: str
    strategy: str
    total_pairs: int
    ranked_count: int
    tie_averaged_ndcg: float | None


@dataclass(frozen=True)
class BlindEvalReport:
    bundle_id: str
    data_origin: str
    dataset_sha256: str
    labels_sha256: str
    k: int
    as_of: str
    profile_metrics: tuple[ProfileStrategyMetrics, ...]
    profession_summaries: tuple[ProfessionStrategySummary, ...]
    decisions: tuple[ProfessionPromotionDecision, ...]
    reveal_receipt: dict[str, Any]
    intent_summaries: tuple[IntentSliceSummary, ...] = ()


def _resolve_pair_intents(pair: BlindEvalPair) -> dict[str, str]:
    wf_raw = (pair.work_format_slice or pair.vacancy.work_format or "").strip().casefold()
    if "remote" in wf_raw or "удал" in wf_raw:
        work_format = "remote"
    elif "hybrid" in wf_raw or "гибр" in wf_raw:
        work_format = "hybrid"
    else:
        work_format = "office"

    if pair.relocation_mode.strip():
        relocation = pair.relocation_mode.strip().casefold()
    elif work_format == "remote" or pair.profile.city.strip().casefold() == pair.vacancy.area.strip().casefold():
        relocation = "local"
    else:
        relocation = "relocation_ready"

    if pair.salary_floor_mode.strip():
        salary_floor = pair.salary_floor_mode.strip().casefold()
    elif pair.vacancy.salary is not None and (
        pair.vacancy.salary.from_amount is not None or pair.vacancy.salary.to_amount is not None
    ):
        salary_floor = "with_floor"
    else:
        salary_floor = "no_floor"

    return {
        "relocation_mode": relocation,
        "salary_floor_mode": salary_floor,
        "work_format_slice": work_format,
    }


@dataclass(frozen=True)
class _AssessedPair:
    pair: BlindEvalPair
    tier0_passed: bool
    tier1_score: float
    tier1_passed: bool
    judge_score: float | None
    cutoff_failed: bool
    bucket: FitBucket | None
    criteria_count: int


def _zero_pii_profile(profile: CandidateProfile) -> dict[str, Any]:
    """Обезличенное представление профиля без ФИО, email, телефона и Telegram."""
    return {
        "target_titles": sorted({s.title for s in profile.resume_slots}),
        "city": profile.city,
        "experience_years": profile.total_years_experience,
        "work_formats": sorted({s.work_format for s in profile.resume_slots}),
        "evidence_claims": [f.exact_claim for f in profile.evidence_facts],
    }


def _vacancy_public_dict(vacancy: Vacancy) -> dict[str, Any]:
    salary: dict[str, Any] | None = None
    if vacancy.salary is not None:
        salary = {
            "from_amount": vacancy.salary.from_amount,
            "to_amount": vacancy.salary.to_amount,
            "currency": vacancy.salary.currency,
            "gross": vacancy.salary.gross,
        }
    return {
        "vacancy_id": vacancy.vacancy_id,
        "title": vacancy.title,
        "employer_name": vacancy.employer_name,
        "area": vacancy.area,
        "work_format": vacancy.work_format,
        "salary": salary,
        "key_skills": list(vacancy.key_skills),
        "description": vacancy.description,
        "archived": vacancy.archived,
        "has_test": vacancy.has_test,
        "external_form": bool(vacancy.response_url),
        "reviewed_requirement": vacancy.reviewed_requirement,
    }


def _review_context(pair: BlindEvalPair) -> dict[str, Any]:
    return redact_public_fields({
        "profession": pair.profession,
        "profile": _zero_pii_profile(pair.profile),
        "vacancy": _vacancy_public_dict(pair.vacancy),
    }, pair.profile)


def _check_codes(profile: CandidateProfile, *codes: str) -> None:
    # Replacing identifiers would break joins and could collapse two different pairs.
    raw = {"codes": list(codes)}
    if redact_public_fields(raw, profile) != raw:
        raise ValueError("USE_PSEUDONYMOUS_CODES")


def validate_blind_bundle(bundle: BlindBundle) -> None:
    """Проверяет уникальность пар, запрет двойного учёта версий профиля и разбиение групп."""
    if not bundle.bundle_id.strip():
        raise ValueError("EMPTY_BUNDLE_ID")
    if not bundle.data_origin.strip():
        raise ValueError("EMPTY_DATA_ORIGIN")
    if not bundle.pairs:
        raise ValueError("EMPTY_BUNDLE_PAIRS")

    seen_pair_ids: set[str] = set()
    seen_canonical_pairs: set[tuple[str, str]] = set()
    canonical_by_profile: dict[str, str] = {}
    group_professions: dict[str, str] = {}

    for pair in bundle.pairs:
        _check_codes(pair.profile, bundle.bundle_id, bundle.data_origin, pair.pair_id, pair.profile_id,
                     pair.profession, pair.canonical_profile_id, pair.group_id, pair.relocation_mode,
                     pair.salary_floor_mode, pair.work_format_slice)
        if not pair.pair_id.strip():
            raise ValueError("EMPTY_PAIR_ID")
        if not pair.profession.strip():
            raise ValueError("EMPTY_PROFESSION")
        if not pair.profile_id.strip():
            raise ValueError("EMPTY_PROFILE_ID")
        if pair.pair_id in seen_pair_ids:
            raise ValueError("DUPLICATE_PAIR_ID")
        seen_pair_ids.add(pair.pair_id)

        canon_key = (pair.canonical_profile_id, pair.vacancy.vacancy_id)
        if canon_key in seen_canonical_pairs:
            raise ValueError("DUPLICATE_CANONICAL_PROFILE_VACANCY")
        seen_canonical_pairs.add(canon_key)
        if canonical_by_profile.setdefault(pair.profile_id, pair.canonical_profile_id) != pair.canonical_profile_id:
            raise ValueError("INCONSISTENT_CANONICAL_PROFILE")

        prev_prof = group_professions.get(pair.group_id)
        if prev_prof is not None and prev_prof != pair.profession:
            raise ValueError("GROUP_SPANS_PROFESSIONS")
        group_professions[pair.group_id] = pair.profession


def _ranking_inputs(pair: BlindEvalPair) -> dict[str, Any]:
    """Internal fingerprint material only. Never export the full profile or the external URL."""
    profile = asdict(pair.profile)
    for field in ("candidate_id", "full_name", "email", "phone", "telegram"):
        del profile[field]
    for slot in profile["resume_slots"]:
        slot["updated_at"] = slot["updated_at"].isoformat()
    vacancy = asdict(pair.vacancy)
    vacancy["published_at"] = pair.vacancy.published_at.isoformat()
    vacancy["response_url"] = bool(pair.vacancy.response_url)
    return {
        "pair_id": pair.pair_id, "profession": pair.profession, "profile_id": pair.profile_id,
        "canonical_profile_id": pair.canonical_profile_id, "group_id": pair.group_id,
        "intents": _resolve_pair_intents(pair), "profile": profile, "vacancy": vacancy,
    }


def compute_bundle_sha256(bundle: BlindBundle) -> str:
    """Bind annotations to ranking inputs, including eligibility rules and intent slices."""
    validate_blind_bundle(bundle)
    payload = {
        "schema": "blind-eval-v2",
        "bundle_id": bundle.bundle_id,
        "data_origin": bundle.data_origin,
        "pairs": [_ranking_inputs(p) for p in sorted(bundle.pairs, key=lambda p: p.pair_id)],
    }
    return hashlib.sha256(canonicalize_jcs(payload).encode("utf-8")).hexdigest()


def export_blind_packet(bundle: BlindBundle, reviewer_id: str, seed: int = 2026) -> dict[str, Any]:
    """Экспортирует анкету с маскированием контактов, без баллов и вердиктов программы."""
    if not reviewer_id.strip():
        raise ValueError("EMPTY_REVIEWER_ID")
    dataset_sha = compute_bundle_sha256(bundle)
    for pair in bundle.pairs:
        _check_codes(pair.profile, reviewer_id)
    rng_seed = int(hashlib.sha256(f"{dataset_sha}:{reviewer_id}:{seed}".encode()).hexdigest()[:16], 16)
    rng = random.Random(rng_seed)
    ordered = sorted(bundle.pairs, key=lambda p: p.pair_id)
    rng.shuffle(ordered)
    return {
        "bundle_id": bundle.bundle_id,
        "data_origin": bundle.data_origin,
        "dataset_sha256": dataset_sha,
        "reviewer_id": reviewer_id,
        "instructions": {
            "relevance_scale": {
                "0": "не подходит",
                "1": "пограничный случай",
                "2": "подходит",
            },
            "flags": ["mandatory_violation", "has_unknown_gap"],
        },
        "labels": [
            {
                "pair_id": p.pair_id,
                **_review_context(p),
                "relevance": None,
                "mandatory_violation": None,
                "has_unknown_gap": None,
                "note": "",
            }
            for p in ordered
        ],
    }


def _cohen_kappas(
    a_vals: list[int],
    b_vals: list[int],
    categories: tuple[int, ...] = RELEVANCE_CATEGORIES,
) -> tuple[float | None, float | None]:
    n = len(a_vals)
    if n == 0 or len(b_vals) != n:
        return None, None
    count_a = {c: 0 for c in categories}
    count_b = {c: 0 for c in categories}
    observed: dict[tuple[int, int], int] = defaultdict(int)
    for av, bv in zip(a_vals, b_vals, strict=True):
        count_a[av] += 1
        count_b[bv] += 1
        observed[(av, bv)] += 1

    p_o = sum(observed[(c, c)] for c in categories) / n
    p_e = sum((count_a[c] / n) * (count_b[c] / n) for c in categories)
    kappa: float | None = None
    if abs(1.0 - p_e) >= 1e-12:
        kappa = round((p_o - p_e) / (1.0 - p_e), 4)

    span = float(max(categories) - min(categories))
    if span <= 0.0:
        return kappa, None
    span_sq = span * span
    num = sum((((i - j) ** 2) / span_sq) * observed[(i, j)] for i in categories for j in categories)
    den = sum((((i - j) ** 2) / span_sq) * (count_a[i] * count_b[j] / n) for i in categories for j in categories)
    weighted: float | None = None
    if den >= 1e-12:
        weighted = round(1.0 - (num / den), 4)
    return kappa, weighted


def _gwet_ac1(
    a_vals: list[int],
    b_vals: list[int],
    categories: tuple[int, ...] = RELEVANCE_CATEGORIES,
) -> float | None:
    """Коэффициент согласия Gwet's AC1 (устойчив к парадоксу распространённости)."""
    n = len(a_vals)
    if n == 0 or len(b_vals) != n or len(categories) < 2:
        return None
    count_a = {c: 0 for c in categories}
    count_b = {c: 0 for c in categories}
    matches = 0
    for av, bv in zip(a_vals, b_vals, strict=True):
        count_a[av] += 1
        count_b[bv] += 1
        if av == bv:
            matches += 1
    p_o = matches / n
    denom = len(categories) - 1
    pis = [(count_a[c] + count_b[c]) / (2.0 * n) for c in categories]
    p_e_ac1 = sum(pi_c * (1.0 - pi_c) for pi_c in pis) / denom
    if abs(1.0 - p_e_ac1) < 1e-12:
        return None
    return round((p_o - p_e_ac1) / (1.0 - p_e_ac1), 4)


def _gwet_ac2(
    a_vals: list[int],
    b_vals: list[int],
    categories: tuple[int, ...] = RELEVANCE_CATEGORIES,
) -> float | None:
    """Порядковый коэффициент согласия Gwet's AC2 с квадратичными весами (Gwet, 2008/2014)."""
    n = len(a_vals)
    q = len(categories)
    if n == 0 or len(b_vals) != n or q < 2:
        return None
    span = float(max(categories) - min(categories))
    if span <= 0.0:
        return None
    span_sq = span * span
    count_a = {c: 0 for c in categories}
    count_b = {c: 0 for c in categories}
    w_obs = 0.0
    for av, bv in zip(a_vals, b_vals, strict=True):
        count_a[av] += 1
        count_b[bv] += 1
        w_obs += 1.0 - ((av - bv) ** 2) / span_sq
    p_a = w_obs / n
    t_w = sum(1.0 - ((c1 - c2) ** 2) / span_sq for c1 in categories for c2 in categories)
    pis = [(count_a[c] + count_b[c]) / (2.0 * n) for c in categories]
    p_e = (t_w / (q * (q - 1))) * sum(pi_c * (1.0 - pi_c) for pi_c in pis)
    if abs(1.0 - p_e) < 1e-12:
        return None
    return round((p_a - p_e) / (1.0 - p_e), 4)


def _krippendorff_alpha_ordinal(
    a_vals: list[int],
    b_vals: list[int],
    categories: tuple[int, ...] = RELEVANCE_CATEGORIES,
) -> float | None:
    """Порядковый коэффициент надёжности Криппендорфа (Krippendorff, 2011) для 2 полных разметчиков."""
    n = len(a_vals)
    if n == 0 or len(b_vals) != n or len(categories) < 2:
        return None
    ordered_cats = tuple(sorted(categories))
    idx_map = {c: idx for idx, c in enumerate(ordered_cats)}
    freq = {c: 0 for c in ordered_cats}
    for av, bv in zip(a_vals, b_vals, strict=True):
        freq[av] += 1
        freq[bv] += 1
    m = 2 * n
    if m <= 1:
        return None

    def _delta_sq(c1: int, c2: int) -> float:
        if c1 == c2:
            return 0.0
        lo, hi = idx_map[c1], idx_map[c2]
        if lo > hi:
            lo, hi = hi, lo
        span_sum = sum(freq[ordered_cats[g]] for g in range(lo, hi + 1))
        val = span_sum - 0.5 * (freq[c1] + freq[c2])
        return val * val

    d_o = sum(_delta_sq(av, bv) for av, bv in zip(a_vals, b_vals, strict=True)) / n
    d_e_num = sum(freq[c1] * freq[c2] * _delta_sq(c1, c2) for c1 in ordered_cats for c2 in ordered_cats)
    d_e = d_e_num / (m * (m - 1))
    if d_e < 1e-12:
        return None
    return round(1.0 - (d_o / d_e), 4)


def _krippendorff_alpha_interval(a_vals: list[int], b_vals: list[int]) -> float | None:
    """Интервальный коэффициент надёжности Криппендорфа для 2 полных разметчиков."""
    n = len(a_vals)
    if n == 0 or len(b_vals) != n:
        return None
    d_o = sum((av - bv) ** 2 for av, bv in zip(a_vals, b_vals, strict=True)) / n
    pooled = [*a_vals, *b_vals]
    m = len(pooled)
    if m <= 1:
        return None
    mean_u = sum(pooled) / m
    d_e = (2.0 / (m - 1)) * sum((u - mean_u) ** 2 for u in pooled)
    if d_e < 1e-12:
        return None
    return round(1.0 - (d_o / d_e), 4)


def _evaluate_c1_agreement_gate(
    *,
    total_pairs: int,
    exact_agreement_rate: float,
    cohen_kappa: float | None,
    quadratic_weighted_kappa: float | None,
    gwet_ac1: float | None,
    gwet_ac2: float | None = None,
    mandatory_violation_gwet_ac1: float | None = None,
) -> tuple[str, tuple[str, ...], str]:
    if total_pairs >= 30:
        adequacy = "full_c1_adequate"
    elif total_pairs >= 10:
        adequacy = "pilot_adequate"
    else:
        adequacy = "underpowered_smoke"
    reasons: list[str] = []
    qwk_ok = quadratic_weighted_kappa is not None and quadratic_weighted_kappa >= 0.60
    eff_ac = gwet_ac2 if gwet_ac2 is not None else gwet_ac1
    paradox_suspected = (
        (cohen_kappa is None or cohen_kappa < 0.60)
        and eff_ac is not None
        and eff_ac >= 0.75
        and exact_agreement_rate >= 0.85
    )
    if qwk_ok:
        status = "READY_FOR_EVALUATION"
    elif paradox_suspected:
        status = "STRATIFIED_SAMPLING_REQUIRED"
        reasons.append("LOW_OR_UNDEFINED_QUADRATIC_KAPPA")
    else:
        status = "RUBRIC_REVISION_REQUIRED"
        reasons.append("LOW_OR_UNDEFINED_QUADRATIC_KAPPA")
    if paradox_suspected:
        reasons.append("PREVALENCE_PARADOX_SUSPECTED")
    if mandatory_violation_gwet_ac1 is not None and mandatory_violation_gwet_ac1 < 0.60:
        reasons.append("LOW_MANDATORY_VIOLATION_AGREEMENT")
    if adequacy == "underpowered_smoke":
        reasons.append("PILOT_SAMPLE_UNDERPOWERED")
    return status, tuple(reasons), adequacy


def _index_sheet(sheet: ReviewerSheet, expected_ids: set[str], dataset_sha: str) -> dict[str, ReviewerLabel]:
    if sheet.dataset_sha256 != dataset_sha:
        raise ValueError("DATASET_SHA256_MISMATCH")
    indexed: dict[str, ReviewerLabel] = {}
    for label in sheet.labels:
        if label.pair_id in indexed:
            raise ValueError("PAIR_SET_MISMATCH")
        indexed[label.pair_id] = label
    if set(indexed) != expected_ids:
        raise ValueError("PAIR_SET_MISMATCH")
    return indexed


def _subset_agreement(
    pair_ids: list[str],
    map_a: dict[str, ReviewerLabel],
    map_b: dict[str, ReviewerLabel],
) -> dict[str, Any]:
    total = len(pair_ids)
    exact = 0
    mv_agree = 0
    a_rel: list[int] = []
    b_rel: list[int] = []
    a_mv: list[int] = []
    b_mv: list[int] = []
    disagreements: list[str] = []
    for pid in pair_ids:
        la = map_a[pid]
        lb = map_b[pid]
        a_rel.append(la.relevance)
        b_rel.append(lb.relevance)
        a_mv.append(int(la.mandatory_violation))
        b_mv.append(int(lb.mandatory_violation))
        if la.mandatory_violation == lb.mandatory_violation:
            mv_agree += 1
        if (la.relevance, la.mandatory_violation, la.has_unknown_gap) == (
            lb.relevance,
            lb.mandatory_violation,
            lb.has_unknown_gap,
        ):
            exact += 1
        else:
            disagreements.append(pid)
    kappa, w_kappa = _cohen_kappas(a_rel, b_rel)
    ac1 = _gwet_ac1(a_rel, b_rel)
    ac2 = _gwet_ac2(a_rel, b_rel)
    alpha_iv = _krippendorff_alpha_interval(a_rel, b_rel)
    alpha_ord = _krippendorff_alpha_ordinal(a_rel, b_rel)
    mv_ac1 = _gwet_ac1(a_mv, b_mv, categories=(0, 1))
    exact_rate = round(exact / total, 4) if total else 0.0
    gate_status, gate_reasons, sample_adequacy = _evaluate_c1_agreement_gate(
        total_pairs=total,
        exact_agreement_rate=exact_rate,
        cohen_kappa=kappa,
        quadratic_weighted_kappa=w_kappa,
        gwet_ac1=ac1,
        gwet_ac2=ac2,
        mandatory_violation_gwet_ac1=mv_ac1,
    )
    return {
        "total_pairs": total,
        "exact_agreement_rate": exact_rate,
        "cohen_kappa": kappa,
        "quadratic_weighted_kappa": w_kappa,
        "gwet_ac1": ac1,
        "gwet_ac2": ac2,
        "krippendorff_alpha_interval": alpha_iv,
        "krippendorff_alpha_ordinal": alpha_ord,
        "mandatory_violation_gwet_ac1": mv_ac1,
        "c1_gate_status": gate_status,
        "c1_gate_reasons": list(gate_reasons),
        "pilot_sample_adequacy": sample_adequacy,
        "mandatory_violation_agreement_rate": round(mv_agree / total, 4) if total else 0.0,
        "disagreement_pair_ids": disagreements,
    }


def reconcile_reviewer_sheets(
    bundle: BlindBundle,
    sheet_a: ReviewerSheet,
    sheet_b: ReviewerSheet,
    adjudications: dict[str, ReviewerLabel] | None = None,
) -> tuple[AgreementReport, dict[str, ReconciledLabel]]:
    """Сверяет независимые листы двух рецензентов, считает kappa и применяет арбитраж."""
    dataset_sha = compute_bundle_sha256(bundle)
    if (
        not sheet_a.reviewer_id.strip()
        or not sheet_b.reviewer_id.strip()
        or sheet_a.reviewer_id.strip() == sheet_b.reviewer_id.strip()
    ):
        raise ValueError("DISTINCT_REVIEWERS_REQUIRED")

    expected_ids = {p.pair_id for p in bundle.pairs}
    map_a = _index_sheet(sheet_a, expected_ids, dataset_sha)
    map_b = _index_sheet(sheet_b, expected_ids, dataset_sha)
    adj_map = adjudications or {}
    for adj_pid, adj_label in adj_map.items():
        if adj_pid not in expected_ids or adj_label.pair_id != adj_pid:
            raise ValueError("INVALID_ADJUDICATION")

    ordered_ids = sorted(expected_ids)
    overall = _subset_agreement(ordered_ids, map_a, map_b)
    by_prof_ids: dict[str, list[str]] = defaultdict(list)
    for pair in sorted(bundle.pairs, key=lambda p: (p.profession, p.pair_id)):
        by_prof_ids[pair.profession].append(pair.pair_id)
    per_profession = {
        prof: _subset_agreement(pids, map_a, map_b)
        for prof, pids in sorted(by_prof_ids.items())
    }

    reconciled: dict[str, ReconciledLabel] = {}
    for pid in ordered_ids:
        la = map_a[pid]
        lb = map_b[pid]
        same = (la.relevance, la.mandatory_violation, la.has_unknown_gap) == (
            lb.relevance,
            lb.mandatory_violation,
            lb.has_unknown_gap,
        )
        if same:
            reconciled[pid] = ReconciledLabel(
                pair_id=pid,
                relevance=la.relevance,
                mandatory_violation=la.mandatory_violation,
                has_unknown_gap=la.has_unknown_gap,
                status="unanimous",
                reviewer_a_relevance=la.relevance,
                reviewer_b_relevance=lb.relevance,
                reviewer_a_mandatory_violation=la.mandatory_violation,
                reviewer_b_mandatory_violation=lb.mandatory_violation,
                reviewer_a_has_unknown_gap=la.has_unknown_gap,
                reviewer_b_has_unknown_gap=lb.has_unknown_gap,
            )
        elif pid in adj_map:
            adj = adj_map[pid]
            reconciled[pid] = ReconciledLabel(
                pair_id=pid,
                relevance=adj.relevance,
                mandatory_violation=adj.mandatory_violation,
                has_unknown_gap=adj.has_unknown_gap,
                status="adjudicated",
                reviewer_a_relevance=la.relevance,
                reviewer_b_relevance=lb.relevance,
                reviewer_a_mandatory_violation=la.mandatory_violation,
                reviewer_b_mandatory_violation=lb.mandatory_violation,
                reviewer_a_has_unknown_gap=la.has_unknown_gap,
                reviewer_b_has_unknown_gap=lb.has_unknown_gap,
                adjudication_note=adj.note,
            )
        else:
            reconciled[pid] = ReconciledLabel(
                pair_id=pid,
                relevance=None,
                mandatory_violation=None,
                has_unknown_gap=None,
                status="unresolved",
                reviewer_a_relevance=la.relevance,
                reviewer_b_relevance=lb.relevance,
                reviewer_a_mandatory_violation=la.mandatory_violation,
                reviewer_b_mandatory_violation=lb.mandatory_violation,
                reviewer_a_has_unknown_gap=la.has_unknown_gap,
                reviewer_b_has_unknown_gap=lb.has_unknown_gap,
            )

    agreement = AgreementReport(
        total_pairs=overall["total_pairs"],
        exact_agreement_rate=overall["exact_agreement_rate"],
        cohen_kappa=overall["cohen_kappa"],
        quadratic_weighted_kappa=overall["quadratic_weighted_kappa"],
        mandatory_violation_agreement_rate=overall["mandatory_violation_agreement_rate"],
        disagreement_pair_ids=tuple(overall["disagreement_pair_ids"]),
        per_profession=per_profession,
        gwet_ac1=overall["gwet_ac1"],
        gwet_ac2=overall["gwet_ac2"],
        krippendorff_alpha_interval=overall["krippendorff_alpha_interval"],
        krippendorff_alpha_ordinal=overall["krippendorff_alpha_ordinal"],
        mandatory_violation_gwet_ac1=overall["mandatory_violation_gwet_ac1"],
        c1_gate_status=overall["c1_gate_status"],
        c1_gate_reasons=tuple(overall["c1_gate_reasons"]),
        pilot_sample_adequacy=overall["pilot_sample_adequacy"],
    )
    return agreement, reconciled


def default_ranking_strategies() -> tuple[RankingStrategy, ...]:
    """Базовый и сравниваемые порядки ранжирования после общих фильтров."""
    return (
        RankingStrategy(BASELINE_STRATEGY_NAME, reorder_by_requirements=False),
        RankingStrategy("requirements_reorder", reorder_by_requirements=True, min_criteria_for_reorder=0),
        RankingStrategy(
            "hybrid_50_50",
            reorder_by_requirements=True,
            tier1_blend_weight=0.5,
            min_criteria_for_reorder=0,
        ),
        RankingStrategy("criteria_guarded_5", reorder_by_requirements=True, min_criteria_for_reorder=5),
    )


def _dcg(gains: list[float]) -> float:
    return sum(gain / math.log2(idx + 2) for idx, gain in enumerate(gains))


def _tie_averaged_ndcg(scored_gains: list[tuple[float, float]], k: int) -> float | None:
    """nDCG@k с усреднением равных баллов, включая позиции за границей k (McSherry & Najork, 2008)."""
    if not scored_gains:
        return None
    ideal_gains = sorted((gain for _, gain in scored_gains), reverse=True)[:k]
    idcg = _dcg(ideal_gains)
    if idcg <= 0.0:
        return None
    ordered = sorted(scored_gains, key=lambda pair: pair[0], reverse=True)
    gains: list[float] = []
    for _, group in groupby(ordered, key=lambda pair: pair[0]):
        values = [gain for _, gain in group]
        avg_gain = sum(values) / len(values)
        gains.extend([avg_gain] * min(len(values), k - len(gains)))
        if len(gains) == k:
            break
    return round(_dcg(gains) / idcg, 4)


def _mean_non_none(values: Sequence[float | None]) -> float | None:
    present = [v for v in values if v is not None]
    if not present:
        return None
    return round(sum(present) / len(present), 4)


def _compute_labels_sha256(reconciled: dict[str, ReconciledLabel]) -> str:
    payload = [
        {
            "pair_id": pid,
            "relevance": lbl.relevance,
            "mandatory_violation": lbl.mandatory_violation,
            "has_unknown_gap": lbl.has_unknown_gap,
            "status": lbl.status,
        }
        for pid, lbl in sorted(reconciled.items())
    ]
    return hashlib.sha256(canonicalize_jcs(payload).encode("utf-8")).hexdigest()


def _strategy_score(item: _AssessedPair, strategy: RankingStrategy) -> float | None:
    """Возвращает числовой балл для ранжирования либо None для исключения / ручного просмотра."""
    if not item.tier0_passed or not item.tier1_passed or item.cutoff_failed:
        return None
    if item.judge_score is None:
        return None
    if strategy.apply_queue_threshold and item.bucket == FitBucket.SKIP:
        return None
    if not strategy.reorder_by_requirements or item.criteria_count < strategy.min_criteria_for_reorder:
        return item.tier1_score
    w = strategy.tier1_blend_weight
    return round(w * item.tier1_score + (1.0 - w) * item.judge_score, 6) if w else item.judge_score


def evaluate_blind_bundle(
    bundle: BlindBundle,
    reconciled: dict[str, ReconciledLabel],
    llm_factory: Callable[[], LLMProviderPort],
    policy: ApplicationPolicy,
    strategies: Sequence[RankingStrategy] | None = None,
    k: int = 5,
    now: datetime | None = None,
    min_profiles_per_profession: int = 2,
    app_version: str = "",
) -> BlindEvalReport:
    """Однопроходное сравнение стратегий на согласованной слепой разметке и правило C4."""
    if k <= 0:
        raise ValueError("k must be positive")
    if min_profiles_per_profession < 1:
        raise ValueError("min_profiles_per_profession must be >= 1")
    dataset_sha = compute_bundle_sha256(bundle)
    expected_ids = {p.pair_id for p in bundle.pairs}
    if set(reconciled) != expected_ids:
        raise ValueError("LABEL_SET_MISMATCH")
    for pid, lbl in reconciled.items():
        if pid != lbl.pair_id:
            raise ValueError("LABEL_PAIR_ID_MISMATCH")
        if (
            lbl.status == "unresolved"
            or lbl.relevance is None
            or lbl.mandatory_violation is None
            or lbl.has_unknown_gap is None
        ):
            raise ValueError("UNRESOLVED_DISAGREEMENTS")

    strategy_list = tuple(strategies) if strategies is not None else default_ranking_strategies()
    if not strategy_list:
        raise ValueError("EMPTY_STRATEGIES")
    names = [s.name for s in strategy_list]
    if len(set(names)) != len(names):
        raise ValueError("DUPLICATE_STRATEGY_NAME")
    if BASELINE_STRATEGY_NAME not in names:
        raise ValueError("BASELINE_STRATEGY_MISSING")

    ref_now = now or utc_now()
    tier0 = Tier0Filter(policy)
    tier1 = Tier1HybridScorer()
    selector = ResumeSlotSelector(policy.dilution_penalty_weight)
    judge = MirrorHHJudge(llm_factory(), policy)

    assessed: list[_AssessedPair] = []
    for pair in sorted(bundle.pairs, key=lambda item: (item.profession, item.profile_id, item.pair_id)):
        t0 = tier0.evaluate(pair.vacancy, pair.profile, now=ref_now)
        t1 = tier1.score(pair.vacancy, pair.profile, now=ref_now)
        t1_passed = t1.score >= policy.min_tier1_score
        judge_score: float | None = None
        cutoff_failed = False
        bucket: FitBucket | None = None
        criteria_count = 0
        if t0.passed and t1_passed:
            slot = selector.select(pair.vacancy, pair.profile, now=ref_now).selected_slot
            report = judge.evaluate(pair.vacancy, slot, pair.profile)
            judge_score = report.deterministic_score
            cutoff_failed = report.cutoff_failed
            bucket = report.bucket
            criteria_count = len(report.evaluations)
        assessed.append(
            _AssessedPair(
                pair=pair,
                tier0_passed=t0.passed,
                tier1_score=t1.score,
                tier1_passed=t1_passed,
                judge_score=judge_score,
                cutoff_failed=cutoff_failed,
                bucket=bucket,
                criteria_count=criteria_count,
            )
        )

    grouped_profiles: dict[tuple[str, str], list[_AssessedPair]] = defaultdict(list)
    for item in assessed:
        grouped_profiles[(item.pair.profession, item.pair.canonical_profile_id)].append(item)

    profile_metrics: list[ProfileStrategyMetrics] = []
    metrics_by_prof_strat: dict[tuple[str, str], list[ProfileStrategyMetrics]] = defaultdict(list)
    for strategy in strategy_list:
        for (profession, profile_id), grp in sorted(grouped_profiles.items()):
            scored_items: list[tuple[float, str, float]] = []
            suitable_total = 0
            false_exclusions = 0
            manual_reviews = 0
            missed_mandatory = 0
            for item in grp:
                lbl = reconciled[item.pair.pair_id]
                assert lbl.relevance is not None and lbl.mandatory_violation is not None
                is_suitable = lbl.relevance == 2
                if is_suitable:
                    suitable_total += 1
                hard_excluded = not item.tier0_passed or not item.tier1_passed or item.cutoff_failed
                is_manual_review = (not hard_excluded) and item.judge_score is None
                skip_excluded = (
                    (not hard_excluded)
                    and (not is_manual_review)
                    and strategy.apply_queue_threshold
                    and item.bucket == FitBucket.SKIP
                )
                if is_manual_review:
                    manual_reviews += 1
                elif hard_excluded or skip_excluded:
                    if is_suitable:
                        false_exclusions += 1
                else:
                    score = _strategy_score(item, strategy)
                    assert score is not None
                    scored_items.append((score, item.pair.pair_id, RELEVANCE_GAIN[lbl.relevance]))
                    if lbl.mandatory_violation:
                        missed_mandatory += 1

            scored_items.sort(key=lambda row: (-row[0], row[1]))
            ndcg = _tie_averaged_ndcg([(row[0], row[2]) for row in scored_items], k)
            pm = ProfileStrategyMetrics(
                profession=profession,
                profile_id=profile_id,
                strategy=strategy.name,
                total_pairs=len(grp),
                ranked_count=len(scored_items),
                tie_averaged_ndcg=ndcg,
                suitable_total=suitable_total,
                false_exclusions=false_exclusions,
                false_exclusion_rate=round(false_exclusions / suitable_total, 4) if suitable_total > 0 else None,
                manual_review_count=manual_reviews,
                manual_review_rate=round(manual_reviews / len(grp), 4) if grp else None,
                missed_mandatory_violations=missed_mandatory,
                selected_pair_ids=tuple(row[1] for row in scored_items[:k]),
            )
            profile_metrics.append(pm)
            metrics_by_prof_strat[(profession, strategy.name)].append(pm)

    professions = sorted({item.pair.profession for item in assessed})
    summaries: list[ProfessionStrategySummary] = []
    summary_map: dict[tuple[str, str], ProfessionStrategySummary] = {}
    for profession in professions:
        for strategy in strategy_list:
            plist = metrics_by_prof_strat[(profession, strategy.name)]
            evaluable = sum(1 for pm in plist if pm.tie_averaged_ndcg is not None)
            summary = ProfessionStrategySummary(
                profession=profession,
                strategy=strategy.name,
                total_profiles=len(plist),
                evaluable_profiles=evaluable,
                mean_tie_averaged_ndcg=_mean_non_none([pm.tie_averaged_ndcg for pm in plist]),
                mean_false_exclusion_rate=_mean_non_none([pm.false_exclusion_rate for pm in plist]),
                total_false_exclusions=sum(pm.false_exclusions for pm in plist),
                mean_manual_review_rate=_mean_non_none([pm.manual_review_rate for pm in plist]),
                total_manual_reviews=sum(pm.manual_review_count for pm in plist),
                total_missed_mandatory_violations=sum(pm.missed_mandatory_violations for pm in plist),
            )
            summaries.append(summary)
            summary_map[(profession, strategy.name)] = summary

    decisions: list[ProfessionPromotionDecision] = []
    for profession in professions:
        base_summary = summary_map[(profession, BASELINE_STRATEGY_NAME)]
        base_by_prof = {pm.profile_id: pm for pm in metrics_by_prof_strat[(profession, BASELINE_STRATEGY_NAME)]}
        candidate_rejections: dict[str, tuple[str, ...]] = {}
        passing: list[ProfessionStrategySummary] = []

        if base_summary.evaluable_profiles < min_profiles_per_profession:
            decisions.append(
                ProfessionPromotionDecision(
                    profession=profession,
                    decision="keep_filtered_tier1",
                    selected_strategy=BASELINE_STRATEGY_NAME,
                    baseline_mean_ndcg=base_summary.mean_tie_averaged_ndcg,
                    selected_mean_ndcg=base_summary.mean_tie_averaged_ndcg,
                    reasons=("INSUFFICIENT_PROFILES",),
                    candidate_rejections={},
                    baseline_manual_review_rate=base_summary.mean_manual_review_rate,
                    c1_diagnostic_verdict="INSUFFICIENT_PROFILES",
                )
            )
            continue

        base_manual_rate = base_summary.mean_manual_review_rate
        c1_verdict = (
            "PROFILE_EXTRACTION_BOTTLENECK"
            if base_manual_rate is not None and base_manual_rate > 0.50
            else "ELIGIBLE_FOR_EMPIRICAL_COMPARISON"
        )
        non_base_summaries: list[ProfessionStrategySummary] = []

        for strategy in strategy_list:
            if strategy.name == BASELINE_STRATEGY_NAME:
                continue
            cand_summary = summary_map[(profession, strategy.name)]
            non_base_summaries.append(cand_summary)
            cand_by_prof = {pm.profile_id: pm for pm in metrics_by_prof_strat[(profession, strategy.name)]}
            reasons: list[str] = []
            if (
                cand_summary.mean_tie_averaged_ndcg is None
                or base_summary.mean_tie_averaged_ndcg is None
                or cand_summary.mean_tie_averaged_ndcg <= base_summary.mean_tie_averaged_ndcg
            ):
                reasons.append("NO_MEAN_NDCG_GAIN")
            if any(
                base_pm.tie_averaged_ndcg is not None
                and (
                    cand_by_prof[pid].tie_averaged_ndcg is None
                    or (cand_by_prof[pid].tie_averaged_ndcg or 0.0) < base_pm.tie_averaged_ndcg
                )
                for pid, base_pm in base_by_prof.items()
            ):
                reasons.append("PROFILE_NDCG_REGRESSION")
            if any(
                cand_by_prof[pid].false_exclusions > base_pm.false_exclusions
                for pid, base_pm in base_by_prof.items()
            ):
                reasons.append("NEW_FALSE_EXCLUSIONS")
            if any(
                cand_by_prof[pid].manual_review_count > base_pm.manual_review_count
                for pid, base_pm in base_by_prof.items()
            ):
                reasons.append("MANUAL_REVIEW_INCREASE")
            if any(
                cand_by_prof[pid].missed_mandatory_violations > base_pm.missed_mandatory_violations
                for pid, base_pm in base_by_prof.items()
            ):
                reasons.append("MISSED_MANDATORY_INCREASE")

            if reasons:
                candidate_rejections[strategy.name] = tuple(reasons)
            else:
                passing.append(cand_summary)

        if passing:
            passing.sort(
                key=lambda s: (-(s.mean_tie_averaged_ndcg or 0.0), s.total_false_exclusions, s.strategy)
            )
            winner = passing[0]
            best_for_ci: ProfessionStrategySummary | None = winner
        elif non_base_summaries:
            ranked_cands = [s for s in non_base_summaries if s.mean_tie_averaged_ndcg is not None]
            best_for_ci = (
                sorted(ranked_cands, key=lambda s: (-(s.mean_tie_averaged_ndcg or 0.0), s.strategy))[0]
                if ranked_cands
                else None
            )
        else:
            best_for_ci = None

        delta_ci95: tuple[float, float] | None = None
        sign_flip_p: float | None = None
        min_p: float | None = None
        underpowered_alpha = False
        ci_low_sample = False
        if best_for_ci is not None:
            best_by_prof = {pm.profile_id: pm for pm in metrics_by_prof_strat[(profession, best_for_ci.strategy)]}
            diffs = [
                best_by_prof[pid].tie_averaged_ndcg - base_pm.tie_averaged_ndcg  # type: ignore[operator]
                for pid, base_pm in sorted(base_by_prof.items())
                if base_pm.tie_averaged_ndcg is not None and best_by_prof[pid].tie_averaged_ndcg is not None
            ]
            if len(diffs) >= 2:
                delta_ci95 = _bootstrap_ci95(diffs)
                sign_flip_p = _paired_sign_flip_p_value(diffs)
                min_p = min_achievable_sign_flip_p(len(diffs))
                underpowered_alpha = min_p is not None and min_p >= 0.05
                ci_low_sample = len(diffs) < 6

        if passing:
            winner = passing[0]
            decisions.append(
                ProfessionPromotionDecision(
                    profession=profession,
                    decision="promote",
                    selected_strategy=winner.strategy,
                    baseline_mean_ndcg=base_summary.mean_tie_averaged_ndcg,
                    selected_mean_ndcg=winner.mean_tie_averaged_ndcg,
                    reasons=("ALL_C4_CRITERIA_MET",),
                    candidate_rejections=candidate_rejections,
                    delta_ndcg_ci95=delta_ci95,
                    sign_flip_p_value=sign_flip_p,
                    min_achievable_p_value=min_p,
                    underpowered_for_alpha_005=underpowered_alpha,
                    ci_low_sample_warning=ci_low_sample,
                    baseline_manual_review_rate=base_manual_rate,
                    c1_diagnostic_verdict=c1_verdict,
                )
            )
        else:
            decisions.append(
                ProfessionPromotionDecision(
                    profession=profession,
                    decision="keep_filtered_tier1",
                    selected_strategy=BASELINE_STRATEGY_NAME,
                    baseline_mean_ndcg=base_summary.mean_tie_averaged_ndcg,
                    selected_mean_ndcg=base_summary.mean_tie_averaged_ndcg,
                    reasons=("NO_CANDIDATE_PASSED_C4",),
                    candidate_rejections=candidate_rejections,
                    delta_ndcg_ci95=delta_ci95,
                    sign_flip_p_value=sign_flip_p,
                    min_achievable_p_value=min_p,
                    underpowered_for_alpha_005=underpowered_alpha,
                    ci_low_sample_warning=ci_low_sample,
                    baseline_manual_review_rate=base_manual_rate,
                    c1_diagnostic_verdict=c1_verdict,
                )
            )

    labels_sha = _compute_labels_sha256(reconciled)
    protocol_payload = {
        "evaluated_at": ref_now.isoformat(),
        "k": k,
        "min_profiles_per_profession": min_profiles_per_profession,
        "strategies": [
            {
                "name": s.name,
                "reorder_by_requirements": s.reorder_by_requirements,
                "tier1_blend_weight": s.tier1_blend_weight,
                "min_criteria_for_reorder": s.min_criteria_for_reorder,
                "apply_queue_threshold": s.apply_queue_threshold,
            }
            for s in strategy_list
        ],
        "policy": {
            "min_salary_rub": policy.min_salary_rub,
            "min_tier1_score": policy.min_tier1_score,
            "dilution_penalty_weight": policy.dilution_penalty_weight,
            "strong_fit_threshold": policy.strong_fit_threshold,
            "consider_threshold": policy.consider_threshold,
            "blacklisted_employers": sorted(policy.blacklisted_employers),
            "exclude_regexes": list(policy.exclude_regexes),
            "include_regexes": list(policy.include_regexes),
            "allowed_work_formats": sorted(policy.allowed_work_formats),
            "require_city_match_for_onsite": policy.require_city_match_for_onsite,
            "ghost_job_max_age_days": policy.ghost_job_max_age_days,
        },
    }
    protocol_sha = hashlib.sha256(canonicalize_jcs(protocol_payload).encode("utf-8")).hexdigest()
    reveal_receipt: dict[str, Any] = {
        "dataset_sha256": dataset_sha,
        "labels_sha256": labels_sha,
        "protocol_sha256": protocol_sha,
        "evaluated_at": ref_now.isoformat(),
        "app_version": app_version,
        "single_reveal_warning": "Контрольную разметку раскрывают один раз. Для повторной настройки нужен новый набор.",
    }
    intent_summaries: list[IntentSliceSummary] = []
    for strategy in strategy_list:
        by_axis_slice: dict[tuple[str, str], list[_AssessedPair]] = defaultdict(list)
        for item in assessed:
            intents = _resolve_pair_intents(item.pair)
            for axis, val in intents.items():
                by_axis_slice[(axis, val)].append(item)
        for (axis, slice_val), slist in sorted(by_axis_slice.items()):
            scored_slice: list[tuple[float, str, float]] = []
            for item in slist:
                lbl = reconciled[item.pair.pair_id]
                assert lbl.relevance is not None
                sc = _strategy_score(item, strategy)
                if sc is not None:
                    scored_slice.append((sc, item.pair.pair_id, RELEVANCE_GAIN[lbl.relevance]))
            scored_slice.sort(key=lambda row: (-row[0], row[1]))
            intent_summaries.append(
                IntentSliceSummary(
                    axis=axis,
                    slice_value=slice_val,
                    strategy=strategy.name,
                    total_pairs=len(slist),
                    ranked_count=len(scored_slice),
                    tie_averaged_ndcg=_tie_averaged_ndcg([(r[0], r[2]) for r in scored_slice], k),
                )
            )

    return BlindEvalReport(
        bundle_id=bundle.bundle_id,
        data_origin=bundle.data_origin,
        dataset_sha256=dataset_sha,
        labels_sha256=labels_sha,
        k=k,
        as_of=ref_now.isoformat(),
        profile_metrics=tuple(profile_metrics),
        profession_summaries=tuple(summaries),
        decisions=tuple(decisions),
        reveal_receipt=reveal_receipt,
        intent_summaries=tuple(intent_summaries),
    )


def reviewer_sheet_from_dict(data: dict[str, Any], *, bundle: BlindBundle | None = None) -> ReviewerSheet:
    """Читает заполненный лист рецензента из JSON."""
    if not isinstance(data, dict) or not isinstance(data.get("reviewer_id"), str):
        raise ValueError("INVALID_REVIEWER_SHEET")
    labels_raw = data.get("labels")
    if not isinstance(labels_raw, list):
        raise ValueError("INVALID_LABELS_LIST")
    pairs = {p.pair_id: p for p in bundle.pairs} if bundle is not None else {}
    for row in labels_raw:
        if (not isinstance(row, dict) or not isinstance(row.get("pair_id"), str)
                or not {"relevance", "mandatory_violation", "has_unknown_gap"} <= row.keys()):
            raise ValueError("INVALID_REVIEWER_ROW")
        if bundle is not None:
            pair = pairs.get(row["pair_id"])
            if pair is None or any(row.get(k) != v for k, v in _review_context(pair).items()):
                raise ValueError("REVIEW_CONTEXT_MISMATCH")
    labels = tuple(
        ReviewerLabel(
            pair_id=str(row["pair_id"]),
            relevance=row["relevance"],
            mandatory_violation=row["mandatory_violation"],
            has_unknown_gap=row["has_unknown_gap"],
            note=str(row.get("note", "")),
        )
        for row in labels_raw
    )
    return ReviewerSheet(
        reviewer_id=str(data.get("reviewer_id", "")),
        dataset_sha256=str(data.get("dataset_sha256", "")),
        labels=labels,
    )


def agreement_report_to_dict(report: AgreementReport) -> dict[str, Any]:
    return {
        "total_pairs": report.total_pairs,
        "exact_agreement_rate": report.exact_agreement_rate,
        "cohen_kappa": report.cohen_kappa,
        "quadratic_weighted_kappa": report.quadratic_weighted_kappa,
        "gwet_ac1": report.gwet_ac1,
        "gwet_ac2": report.gwet_ac2,
        "krippendorff_alpha_interval": report.krippendorff_alpha_interval,
        "krippendorff_alpha_ordinal": report.krippendorff_alpha_ordinal,
        "mandatory_violation_gwet_ac1": report.mandatory_violation_gwet_ac1,
        "c1_gate_status": report.c1_gate_status,
        "c1_gate_reasons": list(report.c1_gate_reasons),
        "pilot_sample_adequacy": report.pilot_sample_adequacy,
        "mandatory_violation_agreement_rate": report.mandatory_violation_agreement_rate,
        "disagreement_pair_ids": list(report.disagreement_pair_ids),
        "per_profession": report.per_profession,
    }


def reconciled_labels_to_dict(reconciled: dict[str, ReconciledLabel]) -> dict[str, dict[str, Any]]:
    return {
        pid: {
            "pair_id": lbl.pair_id,
            "relevance": lbl.relevance,
            "mandatory_violation": lbl.mandatory_violation,
            "has_unknown_gap": lbl.has_unknown_gap,
            "status": lbl.status,
            "reviewer_a_relevance": lbl.reviewer_a_relevance,
            "reviewer_b_relevance": lbl.reviewer_b_relevance,
            "reviewer_a_mandatory_violation": lbl.reviewer_a_mandatory_violation,
            "reviewer_b_mandatory_violation": lbl.reviewer_b_mandatory_violation,
            "reviewer_a_has_unknown_gap": lbl.reviewer_a_has_unknown_gap,
            "reviewer_b_has_unknown_gap": lbl.reviewer_b_has_unknown_gap,
            "adjudication_note": lbl.adjudication_note,
        }
        for pid, lbl in sorted(reconciled.items())
    }


def reconciled_labels_from_dict(data: dict[str, Any]) -> dict[str, ReconciledLabel]:
    raw_map = data["reconciled"] if "reconciled" in data and isinstance(data["reconciled"], dict) else data
    result: dict[str, ReconciledLabel] = {}
    for pid, row in raw_map.items():
        if not isinstance(row, dict) or not isinstance(pid, str) or row.get("pair_id") != pid:
            raise ValueError("INVALID_RECONCILED_ENTRY")
        if not {"status", "reviewer_a_relevance", "reviewer_b_relevance", "reviewer_a_mandatory_violation",
                "reviewer_b_mandatory_violation", "reviewer_a_has_unknown_gap", "reviewer_b_has_unknown_gap"} <= row.keys():
            raise ValueError("INCOMPLETE_RECONCILED_ENTRY")
        result[str(pid)] = ReconciledLabel(
            pair_id=str(row["pair_id"]),
            relevance=row.get("relevance"),
            mandatory_violation=row.get("mandatory_violation"),
            has_unknown_gap=row.get("has_unknown_gap"),
            status=str(row["status"]),
            reviewer_a_relevance=row["reviewer_a_relevance"],
            reviewer_b_relevance=row["reviewer_b_relevance"],
            reviewer_a_mandatory_violation=row["reviewer_a_mandatory_violation"],
            reviewer_b_mandatory_violation=row["reviewer_b_mandatory_violation"],
            reviewer_a_has_unknown_gap=row["reviewer_a_has_unknown_gap"],
            reviewer_b_has_unknown_gap=row["reviewer_b_has_unknown_gap"],
            adjudication_note=str(row.get("adjudication_note", "")),
        )
    return result


def blind_eval_report_to_dict(report: BlindEvalReport) -> dict[str, Any]:
    return {
        "bundle_id": report.bundle_id,
        "data_origin": report.data_origin,
        "dataset_sha256": report.dataset_sha256,
        "labels_sha256": report.labels_sha256,
        "k": report.k,
        "as_of": report.as_of,
        "profile_metrics": [
            {
                "profession": m.profession,
                "profile_id": m.profile_id,
                "strategy": m.strategy,
                "total_pairs": m.total_pairs,
                "ranked_count": m.ranked_count,
                "tie_averaged_ndcg": m.tie_averaged_ndcg,
                "suitable_total": m.suitable_total,
                "false_exclusions": m.false_exclusions,
                "false_exclusion_rate": m.false_exclusion_rate,
                "manual_review_count": m.manual_review_count,
                "manual_review_rate": m.manual_review_rate,
                "missed_mandatory_violations": m.missed_mandatory_violations,
                "selected_pair_ids": list(m.selected_pair_ids),
            }
            for m in report.profile_metrics
        ],
        "profession_summaries": [
            {
                "profession": s.profession,
                "strategy": s.strategy,
                "total_profiles": s.total_profiles,
                "evaluable_profiles": s.evaluable_profiles,
                "mean_tie_averaged_ndcg": s.mean_tie_averaged_ndcg,
                "mean_false_exclusion_rate": s.mean_false_exclusion_rate,
                "total_false_exclusions": s.total_false_exclusions,
                "mean_manual_review_rate": s.mean_manual_review_rate,
                "total_manual_reviews": s.total_manual_reviews,
                "total_missed_mandatory_violations": s.total_missed_mandatory_violations,
            }
            for s in report.profession_summaries
        ],
        "decisions": [
            {
                "profession": d.profession,
                "decision": d.decision,
                "selected_strategy": d.selected_strategy,
                "baseline_mean_ndcg": d.baseline_mean_ndcg,
                "selected_mean_ndcg": d.selected_mean_ndcg,
                "reasons": list(d.reasons),
                "candidate_rejections": {k: list(v) for k, v in d.candidate_rejections.items()},
                "delta_ndcg_ci95": list(d.delta_ndcg_ci95) if d.delta_ndcg_ci95 is not None else None,
                "sign_flip_p_value": d.sign_flip_p_value,
                "min_achievable_p_value": d.min_achievable_p_value,
                "underpowered_for_alpha_005": d.underpowered_for_alpha_005,
                "ci_low_sample_warning": d.ci_low_sample_warning,
                "baseline_manual_review_rate": d.baseline_manual_review_rate,
                "c1_diagnostic_verdict": d.c1_diagnostic_verdict,
            }
            for d in report.decisions
        ],
        "reveal_receipt": report.reveal_receipt,
        "intent_summaries": [
            {
                "axis": s.axis,
                "slice_value": s.slice_value,
                "strategy": s.strategy,
                "total_pairs": s.total_pairs,
                "ranked_count": s.ranked_count,
                "tie_averaged_ndcg": s.tie_averaged_ndcg,
            }
            for s in report.intent_summaries
        ],
    }
