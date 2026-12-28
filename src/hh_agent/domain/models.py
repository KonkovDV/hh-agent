"""Доменные модели hh-agent, отражающие устройство движка hh.ru (2026–2028)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import Enum
from typing import Any

from .salary_tax import net_monthly


def utc_now() -> datetime:
    return datetime.now(UTC)


def parse_iso_dt(value: str | datetime | None) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    normalized = value.replace("Z", "+00:00")
    dt = datetime.fromisoformat(normalized)
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


class ExecutionMode(str, Enum):
    DRY_RUN = "dry_run"
    APPROVAL = "approval"
    AUTO = "auto"


class ApplicationState(str, Enum):
    DISCOVERED = "DISCOVERED"
    HARD_FILTERED = "HARD_FILTERED"
    TIER1_REJECTED = "TIER1_REJECTED"
    JUDGE_REJECTED = "JUDGE_REJECTED"
    COOLDOWN_DEFERRED = "COOLDOWN_DEFERRED"
    PAUSED_HUMAN_ACTION = "PAUSED_HUMAN_ACTION"
    DRAFTED = "DRAFTED"
    AWAITING_APPROVAL = "AWAITING_APPROVAL"
    APPROVED = "APPROVED"
    SUBMITTED = "SUBMITTED"
    UNCERTAIN = "UNCERTAIN"
    VIEWED = "VIEWED"
    CHAT_AI_FOLLOWUP = "CHAT_AI_FOLLOWUP"
    INVITED = "INVITED"
    REJECTED = "REJECTED"
    WITHDRAWN = "WITHDRAWN"


class VerificationLevel(str, Enum):
    ETK_VERIFIED = "etk_verified"
    GOSUSLUGI_SKILL = "gosuslugi_skill"
    HH_TEST = "hh_test"
    GITHUB_PUBLIC = "github_public"
    SELF_DECLARED = "self_declared"


class Verdict(str, Enum):
    YES = "yes"
    PARTIALLY = "partially"
    NO = "no"
    UNKNOWN = "unknown"


class FitBucket(str, Enum):
    STRONG_FIT = "STRONG_FIT"
    CONSIDER = "CONSIDER"
    SKIP = "SKIP"
    REVIEW = "REVIEW"


class VacancyTier(str, Enum):
    TIER_S_SNIPER = "TIER_S_SNIPER"
    TIER_A_PRECISION = "TIER_A_PRECISION"
    TIER_B_EXPLORE = "TIER_B_EXPLORE"
    TIER_C_SKIP = "TIER_C_SKIP"


class GhostJobStatus(str, Enum):
    ACTIVE_FRESH = "ACTIVE_FRESH"
    CHRONIC_NICHE_DEFICIT = "CHRONIC_NICHE_DEFICIT"
    GHOST_RISK = "GHOST_RISK"


@dataclass(frozen=True)
class VerifiedSkill:
    skill: str
    source: VerificationLevel


@dataclass(frozen=True)
class EvidenceFact:
    fact_id: str
    experience_variant_id: str
    category: str
    exact_claim: str
    personal_role: str
    skills: tuple[str, ...] = ()
    years_of_experience: float = 0.0
    verification_status: VerificationLevel = VerificationLevel.SELF_DECLARED


@dataclass(frozen=True)
class ExperienceVariant:
    variant_id: str
    company: str
    role_title: str
    version_label: str
    start_date: str
    end_date: str | None = None
    is_own_project: bool = False


@dataclass(frozen=True)
class ResumeSlot:
    resume_id: str
    title: str
    professional_role: str
    visible_to_all: bool
    experience_variant_ids: tuple[str, ...]
    key_skills: tuple[str, ...]
    work_format: str
    desired_salary_rub: int | None
    updated_at: datetime


@dataclass(frozen=True)
class CandidateProfile:
    candidate_id: str
    full_name: str
    email: str
    phone: str
    telegram: str
    city: str
    metro: str
    education: str
    total_years_experience: float
    gosuslugi_verified: bool
    verified_skills: tuple[VerifiedSkill, ...]
    experience_variants: tuple[ExperienceVariant, ...]
    resume_slots: tuple[ResumeSlot, ...]
    evidence_facts: tuple[EvidenceFact, ...]

    def facts_for_slot(self, slot: ResumeSlot) -> list[EvidenceFact]:
        variant_set = set(slot.experience_variant_ids)
        return [
            fact
            for fact in self.evidence_facts
            if fact.experience_variant_id in variant_set
            or fact.category in {"education", "conditions"}
        ]

    def all_known_skills(self) -> set[str]:
        skills: set[str] = set()
        for slot in self.resume_slots:
            skills.update(slot.key_skills)
        for fact in self.evidence_facts:
            skills.update(fact.skills)
        for vs in self.verified_skills:
            skills.add(vs.skill)
        return skills

    def get_slot(self, resume_id: str) -> ResumeSlot:
        for slot in self.resume_slots:
            if slot.resume_id == resume_id:
                return slot
        raise KeyError(f"ResumeSlot не найден: {resume_id}")


@dataclass(frozen=True)
class SalaryRange:
    from_amount: int | None = None
    to_amount: int | None = None
    currency: str = "RUR"
    gross: bool = False

    def net_from(self) -> int | None:
        if self.from_amount is None:
            return None
        if self.gross and self.currency.upper() in {"RUR", "RUB"}:
            return net_monthly(self.from_amount)
        return self.from_amount

    def net_to(self) -> int | None:
        if self.to_amount is None:
            return None
        if self.gross and self.currency.upper() in {"RUR", "RUB"}:
            return net_monthly(self.to_amount)
        return self.to_amount


@dataclass(frozen=True)
class Vacancy:
    vacancy_id: str
    employer_id: str
    employer_name: str
    title: str
    area: str
    work_format: str
    professional_role: str
    key_skills: tuple[str, ...]
    description: str
    published_at: datetime
    salary: SalaryRange | None = None
    has_test: bool = False
    response_url: str | None = None
    response_letter_required: bool = False
    archived: bool = False
    employer_trusted: bool | None = None
    employer_accredited_it: bool | None = None
    # Локальное уточнение не меняет условия исходного объявления при повторном импорте.
    reviewed_requirement: str = field(default="", compare=False)

    @property
    def hh_url(self) -> str:
        return f"https://hh.ru/vacancy/{self.vacancy_id}"


@dataclass(frozen=True)
class VacancyRequirement:
    criterion_id: str
    text: str
    is_mandatory: bool = True
    is_cutoff: bool = False
    required_skills: tuple[str, ...] = ()
    min_years: float | None = None
    is_compound: bool = False
    sub_parts: tuple[str, ...] = ()
    qualification: str = ""
    vacancy_quote: str = ""


@dataclass(frozen=True)
class LetterEvidence:
    fact_id: str
    exact_claim: str
    personal_role: str
    verification_status: str
    criteria: tuple[str, ...]


@dataclass
class CriterionEvaluation:
    criterion_id: str
    criterion_text: str
    is_mandatory: bool
    is_cutoff: bool
    verdict: Verdict
    source: str
    cited_fact_ids: tuple[str, ...]
    verbatim_quote: str
    reasoning: str
    rubric_flags: tuple[str, ...] = ()
    vacancy_quote: str = ""


@dataclass
class JudgeReport:
    vacancy_id: str
    resume_id: str
    evaluations: list[CriterionEvaluation]
    deterministic_score: float | None
    mandatory_pass_ratio: float | None
    cutoff_failed: bool
    bucket: FitBucket
    rubric_warnings: list[str]
    summary_50_words: str
    proactive_chat_gaps: list[dict[str, str]]
    not_checked: list[str] = field(default_factory=list)
    verification_lift: float = 0.0
    calibrated_invite_prob: float | None = None
    abstain_borderline: bool = False
    ungrounded_quotes_rejected: int = 0


@dataclass
class LintResult:
    passed: bool
    issues: list[str]
    ai_slop_hits: list[str]
    jd_overlap_ratio: float
    ungrounded_skills: list[str]
    char_count: int


@dataclass
class ApplicationDraft:
    vacancy_id: str
    resume_id: str
    cover_letter: str
    lint_result: LintResult
    cited_fact_ids: list[str]
    proactive_chat_qa: list[dict[str, str]]
    evidence: tuple[LetterEvidence, ...] = ()
    letter_style: str = "direct_tech_bullets"


@dataclass(frozen=True)
class ChatQuestion:
    vacancy_id: str
    text: str
    sender: str = "hh_ai_assistant"


@dataclass
class ChatDraftReply:
    reply_text: str
    cited_fact_ids: list[str]
    needs_human_escalation: bool
    escalation_reason: str | None
    sla_minutes: int


@dataclass(frozen=True)
class ApplicationPolicy:
    mode: ExecutionMode = ExecutionMode.APPROVAL
    enable_real_apply: bool = False  # Guard 1: без него реальная отправка запрещена
    auto_apply_enabled: bool = False  # Guard 2: автоподача только при обоих флагах
    auto_min_score: float = 0.85
    min_tier1_score: float = 0.35
    strong_fit_threshold: float = 0.75
    consider_threshold: float = 0.55
    max_daily_applications: int = 25
    max_hourly_applications: int = 5
    batch_size: int = 12
    work_window_start_hour: int = 9
    work_window_end_hour: int = 21
    employer_cooldown_days: int = 14
    seen_applied_ttl_days: int = 30
    seen_filtered_ttl_days: int = 7
    min_salary_rub: int = 160000
    allowed_work_formats: tuple[str, ...] = ("remote", "hybrid", "office")
    require_city_match_for_onsite: bool = True
    blacklisted_employers: tuple[str, ...] = ()
    exclude_regexes: tuple[str, ...] = ()
    include_regexes: tuple[str, ...] = ()
    require_hitl_approval: bool = True
    pause_on_test: bool = True
    pause_on_external_url: bool = True
    cover_letter_min_chars: int = 250
    cover_letter_max_chars: int = 1100
    max_jd_ngram_overlap: float = 0.28
    dilution_penalty_weight: float = 0.20
    breaker_failure_threshold: int = 3
    breaker_reset_after_sec: float = 1800.0
    pacing_base_delay: tuple[float, float] = (3.5, 6.5)
    pacing_long_pause_chance: float = 0.059
    pacing_long_pause: tuple[float, float] = (14.0, 36.0)
    pacing_micro_rest_every: tuple[int, int] = (25, 40)
    pacing_micro_rest: tuple[float, float] = (40.0, 100.0)
    pacing_rest_after_applies: tuple[int, int] = (10, 12)
    pacing_rest_seconds: tuple[float, float] = (180.0, 300.0)
    timezone_offset_hours: int = 3  # МСК для WorkWindow
    ru_cloud_only: bool = True  # 152-ФЗ ст. 12 защита от трансграничной передачи ПДн
    allow_private_llm_url: bool = True  # явное разрешение локальной Ollama
    data_retention_days: int = 14  # TTL очистки raw_json (152-ФЗ ст. 5 ч. 7)
    ghost_job_max_age_days: int = 30
    enable_palermo_veto: bool = True


@dataclass(frozen=True)
class VetoDecision:
    allowed: bool
    veto_reasons: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True)
class EmployerOSINTDossier:
    employer_id: str
    employer_name: str
    target_vacancy_id: str
    open_vacancies_count: int
    sibling_titles: tuple[str, ...]
    inferred_infra_stack: tuple[str, ...]
    hidden_constraints: tuple[str, ...]
    salary_transparency_ratio: float
    ghost_status: GhostJobStatus
    ghost_reasons: tuple[str, ...]
    inn_valid: bool | None
    employer_health_score: float
    recommended_tier: VacancyTier
    expected_value_score: float
    sniper_brief: str
    employer_trusted: bool | None = None
    ai_inflated_jd: bool = False


@dataclass(frozen=True)
class RRFRankedVacancy:
    vacancy_id: str
    title: str
    rrf_score: float
    ranks: dict[str, int]
    bm25_score: float
    tier1_score: float


@dataclass(frozen=True)
class CalibrationReport:
    brier_score: float
    ece: float
    sample_size: int
    points: list[tuple[float, float]]


@dataclass(frozen=True)
class BanditArmStats:
    arm_id: str
    resume_id: str
    letter_style: str
    alpha: float
    beta: float
    posterior_mean: float
    pulls: int
    sampled_value: float = 0.0


@dataclass(frozen=True)
class ManualQueueItem:
    vacancy_id: str
    reason: str
    preview: str
    action_url: str | None
    viewed: bool
    created_at: datetime


@dataclass
class StateEvent:
    vacancy_id: str
    from_state: ApplicationState | None
    to_state: ApplicationState
    reason: str
    metadata: dict[str, Any] = field(default_factory=dict)
    created_at: datetime = field(default_factory=utc_now)


@dataclass
class ApplicationRecord:
    vacancy_id: str
    employer_id: str
    state: ApplicationState = ApplicationState.DISCOVERED
    resume_id: str | None = None
    tier1_score: float | None = None
    judge_score: float | None = None
    fit_bucket: FitBucket | None = None
    cutoff_failed: bool = False
    cover_letter: str | None = None
    lint_passed: bool = False
    pause_reason: str | None = None
    review_artifact_path: str | None = None
    report_json: str | None = None
    created_at: datetime = field(default_factory=utc_now)
    updated_at: datetime = field(default_factory=utc_now)
    submitted_at: datetime | None = None
    counts_toward_limit: bool = False
    letter_style: str = "direct_tech_bullets"
    bandit_pull_counted: bool = False


@dataclass(frozen=True)
class ProfileAuditFinding:
    code: str
    severity: str  # "info" | "warning" | "critical"
    target_id: str
    message: str
    recommendation: str


@dataclass(frozen=True)
class SearchQuerySpec:
    text: str
    area: str | None = None
    date_from: datetime | None = None
    date_to: datetime | None = None
    salary_from: int | None = None
    salary_to: int | None = None
    only_with_salary: bool = False
    page: int = 0
    per_page: int = 100
    shard_tag: str = "root"
