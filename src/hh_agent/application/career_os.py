"""Персональная карьерная ОС (Personal Career OS): непрерывное управление карьерой в эпоху облачных агентов и A2A.

В отличие от разовых утилит поиска работы, Personal Career OS работает на всём жизненном цикле специалиста:
- `PASSIVE_RADAR` (работает, 90% карьеры): 0 исходящих откликов, стелс-защита от деанонимизации текущим работодателем
  через Zero-PII A2A, мониторинг рыночных квартилей и одного навыка с максимальным рычагом (`career-gap`);
- `SELECTIVE_UPGRADE` (работает, открыт к точечному росту): снайперский лимит <= 3/день, порог +15% net RUB;
- `ACTIVE_PRECISION` (активный переход): адресный портфель 15–18/день под `PolicyEnvelopeMandate`;
- `CALM_RECOVERY` (после сокращения / защита от выгорания): <= 5 вакансий и <= 45 мин/день, щит календарный МРОТ (28 935 ₽ с 01.01.2027, 357-ФЗ, 27 093 ₽ в 2026 году) и анти-скам.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import replace
from datetime import datetime
from enum import Enum
from typing import Any, Final

from hh_agent.domain.models import (
    ApplicationPolicy,
    CandidateProfile,
    Vacancy,
    VerificationLevel,
    utc_now,
)
from hh_agent.safety.mandate_outbox import (
    SUPPORTED_CLOUD_AGENT_PLATFORMS,
    compute_profile_ledger_sha256,
)
from hh_agent.safety.vc_eddsa_jcs import (
    TrustedIssuerRegistry,
    verify_vc_eddsa_jcs_2022,
)

from .a2a_protocol import (
    A2AVacancyInquiry,
    build_agent_morning_brief,
    evaluate_a2a_inquiry,
)
from .fact_coach import audit_fact_ledger_star_car
from .market_intelligence import compute_salary_quartiles, compute_sector_arbitrage
from .skill_graph import analyze_career_gap


class CareerLifecycleMode(str, Enum):
    PASSIVE_RADAR = "passive_radar"
    SELECTIVE_UPGRADE = "selective_upgrade"
    ACTIVE_PRECISION = "active_precision"
    CALM_RECOVERY = "calm_recovery"


_MODE_PARAMS: Final[dict[CareerLifecycleMode, dict[str, Any]]] = {
    CareerLifecycleMode.PASSIVE_RADAR: {
        "outbound_daily_cap": 0,
        "inbound_a2a_enabled": True,
        "net_uplift_multiplier": 1.25,
        "min_deterministic_score": 88.0,
        "max_human_minutes_per_day": 10,
        "allow_auto_contact_release": False,
    },
    CareerLifecycleMode.SELECTIVE_UPGRADE: {
        "outbound_daily_cap": 3,
        "inbound_a2a_enabled": True,
        "net_uplift_multiplier": 1.15,
        "min_deterministic_score": 85.0,
        "max_human_minutes_per_day": 25,
        "allow_auto_contact_release": False,
    },
    CareerLifecycleMode.ACTIVE_PRECISION: {
        "outbound_daily_cap": 18,
        "inbound_a2a_enabled": True,
        "net_uplift_multiplier": 1.0,
        "min_deterministic_score": 78.0,
        "max_human_minutes_per_day": 90,
        "allow_auto_contact_release": False,
    },
    CareerLifecycleMode.CALM_RECOVERY: {
        "outbound_daily_cap": 5,
        "inbound_a2a_enabled": True,
        "net_uplift_multiplier": 1.0,
        "min_deterministic_score": 75.0,
        "max_human_minutes_per_day": 45,
        "allow_auto_contact_release": False,
    },
}


def count_unbacked_skill_tags(profile: CandidateProfile) -> dict[str, list[str]]:
    """Находит теги навыков в слотах резюме, не подкреплённые ни одним фактом опыта этого слота."""
    result: dict[str, list[str]] = {}
    for slot in profile.resume_slots:
        slot_facts = profile.facts_for_slot(slot)
        backed_tokens = {sk.casefold() for f in slot_facts for sk in f.skills}
        corpus = " ".join(f.exact_claim.casefold() for f in slot_facts)
        unbacked: list[str] = []
        for tag in slot.key_skills:
            low = tag.strip().casefold()
            if not low:
                continue
            if low not in backed_tokens and low not in corpus:
                unbacked.append(tag)
        if unbacked:
            result[slot.resume_id] = unbacked
    return result


def compute_spence_signal_index(
    profile: CandidateProfile,
    *,
    strong_car_ratio: float,
    verified_vc_count: int = 0,
    unbacked_tags_count: int = 0,
) -> dict[str, Any]:
    """Оценивает индекс дороговизны сигнала Спенса `Sigma_Spence in [0, 1]` против ИИ-шума (`workslop`).

    Учитывает барьер имитации каждого утверждения:
    - голословные плашки навыков без контекста (`unbacked_skill_tags`) штрафуют сигнал;
    - пассивные `self_declared` обязанности дают низкий вес `0.20`;
    - структурные CAR/STAR факты с методом и компромиссом — `0.55`;
    - факты с внешними источниками (`github_public`, `hh_test`, `etk_verified`, `gosuslugi_skill`) — `0.80`;
    - криптографически подписанные аттестации W3C VC 2.0 `eddsa-jcs-2022` — `1.00`.
    """
    total_facts = len(profile.evidence_facts)
    if total_facts == 0:
        return {"spenceSignalIndex": 0.0, "tier": "empty_ledger", "imitationResistance": "none"}

    external_facts = sum(
        1 for f in profile.evidence_facts if f.verification_status is not VerificationLevel.SELF_DECLARED
    )
    self_facts = total_facts - external_facts
    clamped_car = max(0.0, min(1.0, float(strong_car_ratio)))
    vc_capped = min(total_facts, max(0, int(verified_vc_count)))
    ext_non_vc = max(0, external_facts - vc_capped)

    strong_self = self_facts * clamped_car
    weak_self = self_facts * (1.0 - clamped_car)

    weighted_sum = (
        1.00 * vc_capped
        + 0.80 * ext_non_vc
        + 0.55 * strong_self
        + 0.20 * weak_self
    )
    raw_score = weighted_sum / float(total_facts)
    dilution_penalty = min(0.25, 0.03 * max(0, int(unbacked_tags_count)))
    index_val = round(max(0.0, min(1.0, raw_score - dilution_penalty)), 4)

    if index_val >= 0.75:
        tier, resistance = "cryptographic_and_artifact_backed", "high"
    elif index_val >= 0.45:
        tier, resistance = "structured_engineering_evidence", "medium"
    else:
        tier, resistance = "low_cost_declarative_text", "low"
    return {
        "spenceSignalIndex": index_val,
        "tier": tier,
        "imitationResistance": resistance,
        "dilutionPenalty": round(dilution_penalty, 4),
    }


def vacancy_to_a2a_inquiry(vacancy: Vacancy, *, challenge_nonce: str) -> A2AVacancyInquiry:
    """Преобразует вакансию в типизированный A2A-запрос для фонового аудита Career OS."""
    sal = vacancy.salary
    return A2AVacancyInquiry(
        inquiry_id=vacancy.vacancy_id,
        employer_id=vacancy.employer_id,
        employer_name=vacancy.employer_name,
        role_title=vacancy.title,
        description=vacancy.description,
        work_format=vacancy.work_format,
        area=vacancy.area,
        challenge_nonce=challenge_nonce,
        key_skills=vacancy.key_skills,
        salary_from=sal.from_amount if sal else None,
        salary_to=sal.to_amount if sal else None,
        currency=sal.currency if sal else "RUR",
        gross=sal.gross if sal else True,
        has_mandatory_test=vacancy.has_test,
        external_form_url=vacancy.response_url,
        employer_trusted=vacancy.employer_trusted,
    )


def evaluate_personal_career_os(
    profile: CandidateProfile,
    vacancies: Sequence[Vacancy],
    *,
    mode: CareerLifecycleMode = CareerLifecycleMode.ACTIVE_PRECISION,
    policy: ApplicationPolicy | None = None,
    current_net_salary_rub: int | None = None,
    signed_credentials: Sequence[Mapping[str, Any]] = (),
    trusted_issuers: TrustedIssuerRegistry | None = None,
    revoked_credential_ids: Collection[str] = (),
    previous_known_digests: Collection[str] = (),
    challenge_nonce: str = "career_os_2027_state_diff_nonce",
    now: datetime | None = None,
) -> dict[str, Any]:
    """Строит целостный Zero-PII снимок состояния Personal Career OS для человека и облачных агентов."""
    ref = now or utc_now()
    base_policy = policy or ApplicationPolicy()
    params = _MODE_PARAMS[mode]

    baseline_net = max(int(current_net_salary_rub or 0), int(base_policy.min_salary_rub or 0))
    effective_min_net = round(baseline_net * float(params["net_uplift_multiplier"])) if baseline_net > 0 else 0
    effective_daily_cap = (
        0
        if params["outbound_daily_cap"] == 0
        else min(int(params["outbound_daily_cap"]), max(1, int(base_policy.max_daily_applications)))
    )
    effective_score_floor = max(float(params["min_deterministic_score"]), float(base_policy.auto_min_score))
    effective_policy = replace(base_policy, min_salary_rub=effective_min_net)

    # 1. Аудит доказательной базы (Master Fact Ledger + CAR/STAR + W3C VC 2.0)
    ledger_sha256 = compute_profile_ledger_sha256(profile)
    coach = audit_fact_ledger_star_car(profile)
    unbacked_by_slot = count_unbacked_skill_tags(profile)
    total_unbacked = sum(len(v) for v in unbacked_by_slot.values())

    verifiable_facts = sum(
        1 for f in profile.evidence_facts if f.verification_status is not VerificationLevel.SELF_DECLARED
    )
    self_declared_facts = len(profile.evidence_facts) - verifiable_facts

    verified_vc_count = 0
    if signed_credentials and trusted_issuers is not None:
        for cred in signed_credentials:
            if verify_vc_eddsa_jcs_2022(
                cred,
                trusted_issuers=trusted_issuers,
                revoked_ids=revoked_credential_ids,
                now=ref,
            ).valid:
                verified_vc_count += 1

    # 2. Рыночная телеметрия и граф навыков (компенсационный дрейф + рычаг обучения)
    quartiles = compute_salary_quartiles(
        vacancies,
        candidate_target_rub=effective_min_net or None,
        as_of=ref,
    )
    sector_arbitrage = compute_sector_arbitrage(vacancies, as_of=ref)
    gap_report = analyze_career_gap(profile, vacancies)

    # 3. Zero-PII A2A оценка потока и Morning Brief с baseline-diff
    presentations = [
        evaluate_a2a_inquiry(
            vacancy_to_a2a_inquiry(vac, challenge_nonce=f"{challenge_nonce}_{idx}"),
            profile,
            policy=effective_policy,
            signed_credentials=signed_credentials,
            trusted_issuers=trusted_issuers,
            revoked_credential_ids=revoked_credential_ids,
            now=ref,
        )
        for idx, vac in enumerate(vacancies)
    ]
    morning_brief = build_agent_morning_brief(
        presentations,
        previous_known_digests=previous_known_digests,
    )

    # 4. Приоритизированные действия Personal Career OS без выдумывания фактов
    next_actions: list[str] = []
    strong_ratio = float(coach.get("strong_car_ratio") or 0.0)
    spence = compute_spence_signal_index(
        profile,
        strong_car_ratio=strong_ratio,
        verified_vc_count=verified_vc_count,
        unbacked_tags_count=total_unbacked,
    )
    if strong_ratio < 0.6:
        next_actions.append(
            "Усилить записи опыта по CAR/STAR (hh-agent coach-facts): уточнить личный вклад и метод измерения без фабрикации цифр."
        )
    if total_unbacked > 0:
        next_actions.append(
            f"Подкрепить фактами опыта или убрать {total_unbacked} неподтверждённых тегов навыков в слотах резюме."
        )
    if gap_report.top_unlock_skill:
        next_actions.append(
            f"Рычаг роста: навык «{gap_report.top_unlock_skill}» закрывает единственный пробел сразу в {gap_report.top_unlock_count} вакансиях."
        )
    if morning_brief["humanActionRequiredCount"] > 0:
        next_actions.append(
            f"Ответить на {morning_brief['humanActionRequiredCount']} точечных уточнений по обязательным условиям (PAUSED_CANDIDATE_ACTION)."
        )
    if not next_actions:
        next_actions.append("Доказательная база согласована; контур готов к фоновому мониторингу и A2A-проверкам.")

    return {
        "schemaVersion": "hh-agent-personal-career-os/2027-v1",
        "zeroPii": True,
        "lifecyclePosture": {
            "mode": mode.value,
            "outboundDailyCap": effective_daily_cap,
            "inboundA2aEnabled": bool(params["inbound_a2a_enabled"]),
            "effectiveMinNetRub": effective_min_net,
            "minDeterministicScore": effective_score_floor,
            "maxHumanMinutesPerDay": int(params["max_human_minutes_per_day"]),
            "stealthEmployerProtection": True,
            "autoContactReleaseAllowed": bool(params["allow_auto_contact_release"]),
        },
        "evidenceVaultHealth": {
            "profileLedgerSha256": ledger_sha256,
            "totalFacts": len(profile.evidence_facts),
            "verifiableSourceFacts": verifiable_facts,
            "selfDeclaredFacts": self_declared_facts,
            "cryptographicallyVerifiedVcCount": verified_vc_count,
            "strongCarStarRatio": strong_ratio,
            "unbackedSkillTagsCount": total_unbacked,
            "spenceSignal": spence,
        },
        "marketAndSkillLeverage": {
            "salaryQuartilesNetRub": {
                "shown": quartiles.get("shown", False),
                "n": quartiles.get("n", 0),
                "p25": quartiles.get("p25_net_rub"),
                "median": quartiles.get("median_net_rub"),
                "p75": quartiles.get("p75_net_rub"),
                "candidateBand": quartiles.get("candidate_band"),
            },
            "sectorArbitrage": sector_arbitrage,
            "topLeverageSkill": gap_report.top_unlock_skill,
            "singleSkillUnlockedVacancies": gap_report.top_unlock_count,
        },
        "agenticOperations": {
            "supportedCloudRuntimes": sorted(SUPPORTED_CLOUD_AGENT_PLATFORMS),
            "morningBrief": morning_brief,
        },
        "prioritizedActions": next_actions,
    }
