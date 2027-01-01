"""Open-Core монетизация, автономные лицензии Ed25519 и white-label досье консультанта.

ИНВАРИАНТ ПРОЕКТА:
- Ядро MIT (`OSS_CORE_FEATURES`) всегда остаётся бесплатным и разблокированным (`oss_core_always_free=True`).
- Коммерческие права доступа относятся только к опциональным надстройкам (облачный хостинг,
  white-label досье, мультиклиентские когорты, B2B A2A-проверка, корпоративный SLA).
- Проверка лицензий выполняется полностью автономно через RFC 8032 Ed25519 + RFC 8785 JCS
  без сетевой телеметрии и phone-home (подходит для 152-ФЗ и изолированных контуров).
- Все расчёты выручки и ROI — детерминированная модельная симуляция (`model_simulation_not_actual_revenue`),
  а не фактическая выручка или прогноз найма.
"""

from __future__ import annotations

import hashlib
import html
import math
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import Enum
from typing import Any, Final

from hh_agent.domain.models import CandidateProfile, Vacancy, parse_iso_dt, utc_now
from hh_agent.domain.salary_tax import mrot_info_for_date
from hh_agent.safety.jcs_merkle import canonicalize_jcs
from hh_agent.safety.vc_eddsa_jcs import (
    ed25519_public_key_from_seed,
    ed25519_sign,
    ed25519_verify,
)

from .express import analyze_vacancy_express
from .pii import PIIRedactor

ENTITLEMENT_SCHEMA_VERSION: Final = "hh-agent-entitlement/2027-v1"
ENTITLEMENT_PROOF_TYPE: Final = "Ed25519JcsEntitlementProof"
DATA_ORIGIN_SIMULATION: Final = "model_simulation_not_actual_revenue"
DOSSIER_CSP: Final = "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'"
MAX_BRAND_LEN: Final = 80
MAX_NOTE_LEN: Final = 400


class CommercialTier(str, Enum):
    """Уровни Open-Core; `OSS_FREE` всегда включает полное локальное ядро MIT."""

    OSS_FREE = "oss_free"
    PRO_SOLO = "pro_solo"
    CONSULTANT_SEAT = "consultant_seat"
    OUTPLACEMENT_COHORT = "outplacement_cohort"
    ENTERPRISE_A2A = "enterprise_a2a"


OSS_CORE_FEATURES: Final[tuple[str, ...]] = (
    "local_scoring_and_tier0_filters",
    "hh_8_reader_digital_twin",
    "zero_fabrication_cover_letters_and_ats_exports",
    "hitl_kanban_and_two_step_approval",
    "mcp_28_read_only_tools_and_a2a_card",
    "offline_career_feed_and_vacancy_inbox",
    "encrypted_free_backups_and_merkle_audit",
    "w3c_vc_ed25519_local_verification",
)

COMMERCIAL_ADDON_FEATURES: Final[dict[CommercialTier, tuple[str, ...]]] = {
    CommercialTier.OSS_FREE: (),
    CommercialTier.PRO_SOLO: (
        "managed_cloud_sync",
        "priority_byok_router",
        "telegram_stars_packs",
    ),
    CommercialTier.CONSULTANT_SEAT: (
        "managed_cloud_sync",
        "white_label_dossier",
        "multi_client_workspaces",
        "consultant_roi_reports",
    ),
    CommercialTier.OUTPLACEMENT_COHORT: (
        "white_label_dossier",
        "multi_client_workspaces",
        "consultant_roi_reports",
        "cohort_analytics",
        "bootcamp_lms_export",
    ),
    CommercialTier.ENTERPRISE_A2A: (
        "white_label_dossier",
        "multi_client_workspaces",
        "cohort_analytics",
        "employer_a2a_vc_verifier",
        "onprem_152fz_sla",
        "audit_export_siem",
    ),
}

PAYMENT_RAILS_2027: Final[dict[str, dict[str, Any]]] = {
    "sbp_yukassa": {
        "label": "СБП через ЮKassa",
        "estimated_fee_rate": 0.007,
        "fiscal_54fz_ready": True,
        "best_for": "pro_solo_and_audit_packs_ru",
        "rate_origin": "reference_assumption_verify_provider_tariff",
    },
    "bank_card_yukassa": {
        "label": "Банковские карты РФ / SberPay через ЮKassa",
        "estimated_fee_rate": 0.028,
        "fiscal_54fz_ready": True,
        "best_for": "recurring_web_subscriptions_ru",
        "rate_origin": "reference_assumption_verify_provider_tariff",
    },
    "telegram_stars": {
        "label": "Telegram Stars (Mini App / бот)",
        "estimated_fee_rate": 0.30,
        "fiscal_54fz_ready": False,
        "best_for": "impulse_one_off_micro_packs",
        "rate_origin": "reference_assumption_verify_provider_tariff",
    },
    "b2b_invoice_ru": {
        "label": "Безналичный расчёт (ИП / ООО, акт + ЭДО)",
        "estimated_fee_rate": 0.01,
        "fiscal_54fz_ready": True,
        "best_for": "consultant_outplacement_and_enterprise_b2b",
        "rate_origin": "reference_assumption_verify_provider_tariff",
    },
    "github_sponsors_global": {
        "label": "GitHub Sponsors / международная поддержка OSS",
        "estimated_fee_rate": 0.0,
        "fiscal_54fz_ready": False,
        "best_for": "oss_community_and_maintainer_funding",
        "rate_origin": "reference_assumption_verify_provider_tariff",
    },
}

RECOMMENDED_MONETIZATION_CATALOG_2027: Final[tuple[dict[str, Any], ...]] = (
    {
        "channel_id": "pro_solo_managed_cloud",
        "title": "Managed Pro Cloud (BYOK + синхронизация)",
        "segment": "B2C активные кандидаты (без DevOps)",
        "price_range_rub": "790–1 490 ₽ / мес",
        "cadence": "monthly",
        "recommended_rails": ["sbp_yukassa", "bank_card_yukassa"],
        "value_prop_vs_competitors": "1-клик HTTPS VPS/облако с изоляцией ПДн, автообновлением и 28 MCP-инструментами.",
        "oss_core_unaffected": True,
    },
    {
        "channel_id": "pay_per_use_audit_packs",
        "title": "Разовые пакеты глубокого разбора (anti-churn)",
        "segment": "B2C кандидаты в коротком цикле поиска",
        "price_range_rub": "490–1 990 ₽ / пакет",
        "cadence": "one_off",
        "recommended_rails": ["telegram_stars", "sbp_yukassa"],
        "value_prop_vs_competitors": "Снимает усталость от помесячных подписок: пакет проверок резюме, CAR/STAR и досье на 15–50 вакансий.",
        "oss_core_unaffected": True,
    },
    {
        "channel_id": "consultant_b2b_seat",
        "title": "Рабочее место карьерного консультанта (White-Label)",
        "segment": "B2B частные консультанты и агентства",
        "price_range_rub": "4 900–7 900 ₽ / мес за место",
        "cadence": "monthly",
        "recommended_rails": ["b2b_invoice_ru", "sbp_yukassa"],
        "value_prop_vs_competitors": "Печатные white-label HTML-досье с привязкой к фактам, экономия часов на разбор и Zero-Fabrication аудит.",
        "oss_core_unaffected": True,
    },
    {
        "channel_id": "outplacement_bootcamp_cohort",
        "title": "Когорты аутплейсмента и карьерных центров",
        "segment": "B2B2C буткемпы, вузы и провайдеры аутплейсмента",
        "price_range_rub": "49 000–95 000 ₽ / когорта",
        "cadence": "per_cohort",
        "recommended_rails": ["b2b_invoice_ru"],
        "value_prop_vs_competitors": "Сводный мониторинг пробелов навыков без раскрытия личных контактов и экспорт для LMS.",
        "oss_core_unaffected": True,
    },
    {
        "channel_id": "employer_a2a_vc_screening",
        "title": "Верификатор A2A и W3C VC для нанимающих команд",
        "segment": "B2B работодатели и HRTech",
        "price_range_rub": "39 000–89 000 ₽ / мес",
        "cadence": "monthly",
        "recommended_rails": ["b2b_invoice_ru"],
        "value_prop_vs_competitors": "Проверка криптографически подписанных аттестаций навыков (Ed25519) до раскрытия ПДн кандидата.",
        "oss_core_unaffected": True,
    },
    {
        "channel_id": "enterprise_onprem_152fz_sla",
        "title": "Enterprise On-Prem (152-ФЗ / air-gap SLA)",
        "segment": "Enterprise банки, телеком, госсектор",
        "price_range_rub": "240 000–900 000 ₽ / год",
        "cadence": "annual",
        "recommended_rails": ["b2b_invoice_ru"],
        "value_prop_vs_competitors": "Автономные лицензии Ed25519 без phone-home, журнал контроля EU AI Act Art. 14 и экспорт в SIEM.",
        "oss_core_unaffected": True,
    },
    {
        "channel_id": "plg_oss_distribution_and_sponsors",
        "title": "PLG-витрина, Product Radar и спонсорство OSS",
        "segment": "Сообщество разработчиков и ранние пользователи",
        "price_range_rub": "0 ₽ (ядро MIT) + донаты / спонсорство",
        "cadence": "voluntary",
        "recommended_rails": ["github_sponsors_global", "sbp_yukassa"],
        "value_prop_vs_competitors": "try.html без регистрации, запуск на Product Radar и каталоги MCP-плагинов питают верх воронки без paywall на базовый функционал.",
        "oss_core_unaffected": True,
    },
)

SIMULATION_DISCLAIMER_RU: Final = (
    "Все финансовые показатели являются детерминированной модельной симуляцией "
    "(model_simulation_not_actual_revenue) на допущениях конверсии и не представляют "
    "фактическую выручку или гарантию дохода. Ядро MIT остаётся полностью бесплатным."
)


def _esc(text: str) -> str:
    return html.escape(text, quote=True)


def _fail_result(
    reason: str,
    *,
    claimed_tier: str | None = None,
    holder_label: str = "",
    expires_at: str | None = None,
    entitlement_id: str | None = None,
) -> EntitlementVerificationResult:
    return EntitlementVerificationResult(
        valid=False,
        effective_tier=CommercialTier.OSS_FREE,
        claimed_tier=claimed_tier,
        reason=reason,
        holder_label=holder_label,
        seats_limit=1,
        active_clients_limit=0,
        commercial_features=(),
        oss_core_always_free=True,
        offline_only=True,
        expires_at=expires_at,
        entitlement_id=entitlement_id,
    )


@dataclass(frozen=True)
class EntitlementVerificationResult:
    """Результат автономной проверки коммерческой лицензии (fail-closed в `OSS_FREE`)."""

    valid: bool
    effective_tier: CommercialTier
    claimed_tier: str | None
    reason: str
    holder_label: str
    seats_limit: int
    active_clients_limit: int
    commercial_features: tuple[str, ...]
    oss_core_always_free: bool
    offline_only: bool
    expires_at: str | None
    entitlement_id: str | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "valid": self.valid,
            "effective_tier": self.effective_tier.value,
            "claimed_tier": self.claimed_tier,
            "reason": self.reason,
            "holder_label": self.holder_label,
            "seats_limit": self.seats_limit,
            "active_clients_limit": self.active_clients_limit,
            "commercial_features": list(self.commercial_features),
            "oss_core_always_free": self.oss_core_always_free,
            "offline_only": self.offline_only,
            "expires_at": self.expires_at,
            "entitlement_id": self.entitlement_id,
        }


def issue_commercial_entitlement(
    seed_32: bytes,
    *,
    entitlement_id: str,
    tier: CommercialTier,
    holder_label: str,
    issued_at: datetime,
    expires_at: datetime,
    seats_limit: int = 1,
    active_clients_limit: int = 0,
    payment_rail: str = "sbp_yukassa",
) -> dict[str, Any]:
    """Выпускает подписанный Ed25519/JCS коммерческий токен без сетевых вызовов."""
    if not entitlement_id.strip():
        raise ValueError("entitlement_id must be non-empty")
    if not holder_label.strip():
        raise ValueError("holder_label must be non-empty")
    if seats_limit < 1 or isinstance(seats_limit, bool):
        raise ValueError("seats_limit must be an integer >= 1")
    if active_clients_limit < 0 or isinstance(active_clients_limit, bool):
        raise ValueError("active_clients_limit must be an integer >= 0")
    issued_utc = issued_at.replace(tzinfo=UTC) if issued_at.tzinfo is None else issued_at.astimezone(UTC)
    expires_utc = expires_at.replace(tzinfo=UTC) if expires_at.tzinfo is None else expires_at.astimezone(UTC)
    if expires_utc <= issued_utc:
        raise ValueError("expires_at must be strictly after issued_at")

    payload: dict[str, Any] = {
        "schemaVersion": ENTITLEMENT_SCHEMA_VERSION,
        "entitlementId": entitlement_id.strip(),
        "tier": tier.value,
        "holderLabel": holder_label.strip()[:MAX_BRAND_LEN],
        "seatsLimit": int(seats_limit),
        "activeClientsLimit": int(active_clients_limit),
        "features": list(COMMERCIAL_ADDON_FEATURES[tier]),
        "issuedAt": issued_utc.isoformat(),
        "expiresAt": expires_utc.isoformat(),
        "paymentRail": payment_rail.strip() or "sbp_yukassa",
        "offlineOnly": True,
        "ossCoreAlwaysFree": True,
    }
    canonical = canonicalize_jcs(payload).encode("utf-8")
    sig = ed25519_sign(seed_32, canonical)
    pub_hex = ed25519_public_key_from_seed(seed_32).hex()
    return {
        "payload": payload,
        "proof": {
            "type": ENTITLEMENT_PROOF_TYPE,
            "publicKeyHex": pub_hex,
            "signatureHex": sig.hex(),
        },
    }


def verify_commercial_entitlement(
    token: Mapping[str, Any],
    *,
    trusted_public_keys_hex: Collection[str],
    now: datetime | None = None,
) -> EntitlementVerificationResult:
    """Проверяет автономную лицензию Ed25519/JCS (fail-closed в `OSS_FREE`, 0 сетевых вызовов)."""
    if not isinstance(token, Mapping):
        return _fail_result("INVALID_STRUCTURE")
    payload = token.get("payload")
    proof = token.get("proof")
    if not isinstance(payload, Mapping) or not isinstance(proof, Mapping):
        return _fail_result("INVALID_STRUCTURE")
    if payload.get("schemaVersion") != ENTITLEMENT_SCHEMA_VERSION:
        return _fail_result("UNSUPPORTED_SCHEMA")
    if proof.get("type") != ENTITLEMENT_PROOF_TYPE:
        return _fail_result("UNSUPPORTED_PROOF_TYPE")

    raw_tier = payload.get("tier")
    claimed_tier = str(raw_tier) if isinstance(raw_tier, str) else None
    holder = str(payload.get("holderLabel") or "").strip()[:MAX_BRAND_LEN]
    ent_id = str(payload.get("entitlementId") or "").strip() or None
    exp_raw = payload.get("expiresAt")
    iss_raw = payload.get("issuedAt")
    exp_str = str(exp_raw) if isinstance(exp_raw, str) else None

    pub_hex_raw = proof.get("publicKeyHex")
    sig_hex_raw = proof.get("signatureHex")
    if not isinstance(pub_hex_raw, str) or not isinstance(sig_hex_raw, str):
        return _fail_result("INVALID_PROOF_ENCODING", claimed_tier=claimed_tier, holder_label=holder, expires_at=exp_str, entitlement_id=ent_id)
    pub_hex = pub_hex_raw.strip().lower()
    trusted_norm = {str(k).strip().lower() for k in trusted_public_keys_hex if isinstance(k, str) and k.strip()}
    if pub_hex not in trusted_norm:
        return _fail_result("UNTRUSTED_ISSUER", claimed_tier=claimed_tier, holder_label=holder, expires_at=exp_str, entitlement_id=ent_id)

    if payload.get("ossCoreAlwaysFree") is not True:
        return _fail_result("OSS_INVARIANT_VIOLATED", claimed_tier=claimed_tier, holder_label=holder, expires_at=exp_str, entitlement_id=ent_id)

    try:
        tier = CommercialTier(raw_tier)
    except ValueError:
        return _fail_result("UNKNOWN_TIER", claimed_tier=claimed_tier, holder_label=holder, expires_at=exp_str, entitlement_id=ent_id)

    seats = payload.get("seatsLimit")
    clients = payload.get("activeClientsLimit")
    if (
        isinstance(seats, bool)
        or not isinstance(seats, int)
        or seats < 1
        or isinstance(clients, bool)
        or not isinstance(clients, int)
        or clients < 0
    ):
        return _fail_result("INVALID_QUOTA", claimed_tier=claimed_tier, holder_label=holder, expires_at=exp_str, entitlement_id=ent_id)

    if not isinstance(iss_raw, str) or not isinstance(exp_raw, str):
        return _fail_result("INVALID_TIMESTAMP", claimed_tier=claimed_tier, holder_label=holder, expires_at=exp_str, entitlement_id=ent_id)
    try:
        issued_dt = parse_iso_dt(iss_raw)
        expires_dt = parse_iso_dt(exp_raw)
    except ValueError:
        return _fail_result("INVALID_TIMESTAMP", claimed_tier=claimed_tier, holder_label=holder, expires_at=exp_str, entitlement_id=ent_id)
    if issued_dt is None or expires_dt is None:
        return _fail_result("INVALID_TIMESTAMP", claimed_tier=claimed_tier, holder_label=holder, expires_at=exp_str, entitlement_id=ent_id)
    if issued_dt.tzinfo is None:
        issued_dt = issued_dt.replace(tzinfo=UTC)
    if expires_dt.tzinfo is None:
        expires_dt = expires_dt.replace(tzinfo=UTC)

    ref = now or utc_now()
    if ref.tzinfo is None:
        ref = ref.replace(tzinfo=UTC)
    if ref < issued_dt:
        return _fail_result("NOT_YET_VALID", claimed_tier=claimed_tier, holder_label=holder, expires_at=expires_dt.isoformat(), entitlement_id=ent_id)
    if ref >= expires_dt:
        return _fail_result("EXPIRED", claimed_tier=claimed_tier, holder_label=holder, expires_at=expires_dt.isoformat(), entitlement_id=ent_id)

    try:
        pub_bytes = bytes.fromhex(pub_hex)
        sig_bytes = bytes.fromhex(sig_hex_raw.strip())
        canonical = canonicalize_jcs(dict(payload)).encode("utf-8")
    except ValueError:
        return _fail_result("INVALID_PROOF_ENCODING", claimed_tier=claimed_tier, holder_label=holder, expires_at=expires_dt.isoformat(), entitlement_id=ent_id)

    if not ed25519_verify(pub_bytes, canonical, sig_bytes):
        return _fail_result("INVALID_SIGNATURE", claimed_tier=claimed_tier, holder_label=holder, expires_at=expires_dt.isoformat(), entitlement_id=ent_id)

    allowed_features = set(COMMERCIAL_ADDON_FEATURES[tier])
    raw_features = payload.get("features")
    if not isinstance(raw_features, list) or not all(isinstance(item, str) for item in raw_features):
        return _fail_result("INVALID_FEATURES", claimed_tier=claimed_tier, holder_label=holder, expires_at=expires_dt.isoformat(), entitlement_id=ent_id)
    verified_features = tuple(item for item in raw_features if item in allowed_features)

    return EntitlementVerificationResult(
        valid=True,
        effective_tier=tier,
        claimed_tier=tier.value,
        reason="OK",
        holder_label=holder,
        seats_limit=seats,
        active_clients_limit=clients,
        commercial_features=verified_features,
        oss_core_always_free=True,
        offline_only=True,
        expires_at=expires_dt.isoformat(),
        entitlement_id=ent_id,
    )


def compute_consultant_roi(
    *,
    clients_per_month: int = 12,
    hours_saved_per_client: float = 2.5,
    consultant_hourly_rate_rub: int = 3500,
    seat_price_rub: int = 5900,
) -> dict[str, Any]:
    """Оценка окупаемости места карьерного консультанта (детерминированная симуляция)."""
    if clients_per_month <= 0:
        raise ValueError("clients_per_month must be > 0")
    if hours_saved_per_client <= 0:
        raise ValueError("hours_saved_per_client must be > 0")
    if consultant_hourly_rate_rub <= 0:
        raise ValueError("consultant_hourly_rate_rub must be > 0")
    if seat_price_rub <= 0:
        raise ValueError("seat_price_rub must be > 0")

    saved_hours = round(clients_per_month * hours_saved_per_client, 2)
    value_per_client = hours_saved_per_client * consultant_hourly_rate_rub
    value_saved_rub = round(saved_hours * consultant_hourly_rate_rub)
    net_gain_rub = value_saved_rub - seat_price_rub
    roi_multiple = round(value_saved_rub / seat_price_rub, 2)
    payback_clients = max(1, math.ceil(seat_price_rub / value_per_client))

    return {
        "data_origin": DATA_ORIGIN_SIMULATION,
        "clients_per_month": clients_per_month,
        "hours_saved_per_client": hours_saved_per_client,
        "consultant_hourly_rate_rub": consultant_hourly_rate_rub,
        "seat_price_rub": seat_price_rub,
        "saved_hours_month": saved_hours,
        "value_of_time_saved_rub": value_saved_rub,
        "net_monthly_gain_rub": net_gain_rub,
        "roi_multiple": roi_multiple,
        "payback_clients": payback_clients,
        "disclaimer_ru": SIMULATION_DISCLAIMER_RU,
    }


def _calc_scenario(
    *,
    monthly_active_oss_users: int,
    pro_conversion_rate: float,
    pack_buyers_rate: float,
    pro_price_rub: int,
    pack_price_rub: int,
    consultant_seats: int,
    consultant_seat_price_rub: int,
    outplacement_cohorts: int,
    cohort_price_rub: int,
    employer_a2a_accounts: int,
    employer_a2a_price_rub: int,
    enterprise_annual_contracts: int,
    enterprise_annual_price_rub: int,
    byok_cloud_cogs_rub: int,
    payment_fee_rate: float,
) -> dict[str, Any]:
    pro_users = int(round(monthly_active_oss_users * pro_conversion_rate))
    pack_buyers = int(round(monthly_active_oss_users * pack_buyers_rate))

    mrr_pro = pro_users * pro_price_rub
    mrr_packs = pack_buyers * pack_price_rub
    mrr_consultants = consultant_seats * consultant_seat_price_rub
    mrr_cohorts = outplacement_cohorts * cohort_price_rub
    mrr_employer_a2a = employer_a2a_accounts * employer_a2a_price_rub
    mrr_enterprise = int(round((enterprise_annual_contracts * enterprise_annual_price_rub) / 12))

    total_mrr = mrr_pro + mrr_packs + mrr_consultants + mrr_cohorts + mrr_employer_a2a + mrr_enterprise
    payment_fees = int(round(total_mrr * payment_fee_rate))
    cogs = (pro_users + consultant_seats) * byok_cloud_cogs_rub + outplacement_cohorts * 4500 + employer_a2a_accounts * 3000
    gross_profit = total_mrr - payment_fees - cogs
    gross_margin_pct = round((gross_profit / total_mrr) * 100, 1) if total_mrr > 0 else 0.0
    blended_arpu = round(total_mrr / monthly_active_oss_users, 1) if monthly_active_oss_users > 0 else 0.0

    return {
        "paying_pro_users": pro_users,
        "pack_buyers": pack_buyers,
        "by_channel_mrr_rub": {
            "pro_solo_managed_cloud": mrr_pro,
            "pay_per_use_audit_packs": mrr_packs,
            "consultant_b2b_seat": mrr_consultants,
            "outplacement_bootcamp_cohort": mrr_cohorts,
            "employer_a2a_vc_screening": mrr_employer_a2a,
            "enterprise_onprem_152fz_sla": mrr_enterprise,
            "plg_oss_distribution_and_sponsors": 0,
        },
        "total_mrr_rub": total_mrr,
        "annualized_run_rate_rub": total_mrr * 12,
        "payment_fees_rub": payment_fees,
        "cloud_and_support_cogs_rub": cogs,
        "gross_profit_rub": gross_profit,
        "gross_margin_pct": gross_margin_pct,
        "blended_arpu_per_mau_rub": blended_arpu,
    }


def simulate_monetization_unit_economics(
    *,
    monthly_active_oss_users: int = 1000,
    pro_conversion_rate: float = 0.04,
    pack_buyers_rate: float = 0.06,
    pro_price_rub: int = 990,
    pack_price_rub: int = 1490,
    consultant_seats: int = 15,
    consultant_seat_price_rub: int = 5900,
    outplacement_cohorts: int = 2,
    cohort_price_rub: int = 65000,
    employer_a2a_accounts: int = 2,
    employer_a2a_price_rub: int = 49000,
    enterprise_annual_contracts: int = 1,
    enterprise_annual_price_rub: int = 240000,
    byok_cloud_cogs_rub: int = 180,
    payment_fee_rate: float = 0.035,
) -> dict[str, Any]:
    """Детерминированная юнит-экономика 7 каналов Open-Core (симуляция, не фактическая выручка)."""
    if monthly_active_oss_users < 0:
        raise ValueError("monthly_active_oss_users must be >= 0")
    if not 0.0 <= pro_conversion_rate <= 1.0 or not 0.0 <= pack_buyers_rate <= 1.0:
        raise ValueError("Conversion rates must be in [0, 1]")
    if not 0.0 <= payment_fee_rate < 1.0:
        raise ValueError("payment_fee_rate must be in [0, 1)")

    base = _calc_scenario(
        monthly_active_oss_users=monthly_active_oss_users,
        pro_conversion_rate=pro_conversion_rate,
        pack_buyers_rate=pack_buyers_rate,
        pro_price_rub=pro_price_rub,
        pack_price_rub=pack_price_rub,
        consultant_seats=consultant_seats,
        consultant_seat_price_rub=consultant_seat_price_rub,
        outplacement_cohorts=outplacement_cohorts,
        cohort_price_rub=cohort_price_rub,
        employer_a2a_accounts=employer_a2a_accounts,
        employer_a2a_price_rub=employer_a2a_price_rub,
        enterprise_annual_contracts=enterprise_annual_contracts,
        enterprise_annual_price_rub=enterprise_annual_price_rub,
        byok_cloud_cogs_rub=byok_cloud_cogs_rub,
        payment_fee_rate=payment_fee_rate,
    )
    conservative = _calc_scenario(
        monthly_active_oss_users=max(1, int(round(monthly_active_oss_users * 0.5))),
        pro_conversion_rate=round(pro_conversion_rate * 0.5, 4),
        pack_buyers_rate=round(pack_buyers_rate * 0.5, 4),
        pro_price_rub=pro_price_rub,
        pack_price_rub=pack_price_rub,
        consultant_seats=max(0, consultant_seats // 3),
        consultant_seat_price_rub=consultant_seat_price_rub,
        outplacement_cohorts=0,
        cohort_price_rub=cohort_price_rub,
        employer_a2a_accounts=0,
        employer_a2a_price_rub=employer_a2a_price_rub,
        enterprise_annual_contracts=0,
        enterprise_annual_price_rub=enterprise_annual_price_rub,
        byok_cloud_cogs_rub=byok_cloud_cogs_rub,
        payment_fee_rate=payment_fee_rate,
    )
    scale = _calc_scenario(
        monthly_active_oss_users=monthly_active_oss_users * 3,
        pro_conversion_rate=min(1.0, round(pro_conversion_rate * 1.25, 4)),
        pack_buyers_rate=min(1.0, round(pack_buyers_rate * 1.25, 4)),
        pro_price_rub=pro_price_rub,
        pack_price_rub=pack_price_rub,
        consultant_seats=consultant_seats * 3,
        consultant_seat_price_rub=consultant_seat_price_rub,
        outplacement_cohorts=outplacement_cohorts * 3,
        cohort_price_rub=cohort_price_rub,
        employer_a2a_accounts=employer_a2a_accounts * 3,
        employer_a2a_price_rub=employer_a2a_price_rub,
        enterprise_annual_contracts=enterprise_annual_contracts * 3,
        enterprise_annual_price_rub=enterprise_annual_price_rub,
        byok_cloud_cogs_rub=byok_cloud_cogs_rub,
        payment_fee_rate=payment_fee_rate,
    )
    return {
        "data_origin": DATA_ORIGIN_SIMULATION,
        "oss_core_always_free": True,
        "monthly_active_oss_users": monthly_active_oss_users,
        "base": base,
        "scenarios": {
            "conservative": conservative,
            "base": base,
            "scale": scale,
        },
        "disclaimer_ru": SIMULATION_DISCLAIMER_RU,
    }


def build_monetization_overview(
    *,
    monthly_active_oss_users: int = 1000,
    consultant_seats: int = 15,
    clients_per_month: int = 12,
    consultant_hourly_rate_rub: int = 3500,
    active_tier: CommercialTier = CommercialTier.OSS_FREE,
) -> dict[str, Any]:
    """Полная сводка Open-Core монетизации, платёжных каналов и ROI консультанта."""
    return {
        "schema_version": "hh-agent-monetization-overview/2027-v1",
        "data_origin": DATA_ORIGIN_SIMULATION,
        "active_tier": active_tier.value,
        "oss_core_always_free": True,
        "offline_ed25519_entitlements": True,
        "oss_core_features": list(OSS_CORE_FEATURES),
        "channels_count": len(RECOMMENDED_MONETIZATION_CATALOG_2027),
        "channels": [dict(ch) for ch in RECOMMENDED_MONETIZATION_CATALOG_2027],
        "payment_rails": {k: dict(v) for k, v in PAYMENT_RAILS_2027.items()},
        "consultant_roi": compute_consultant_roi(
            clients_per_month=clients_per_month,
            consultant_hourly_rate_rub=consultant_hourly_rate_rub,
        ),
        "unit_economics": simulate_monetization_unit_economics(
            monthly_active_oss_users=monthly_active_oss_users,
            consultant_seats=consultant_seats,
        ),
        "disclaimer_ru": SIMULATION_DISCLAIMER_RU,
    }


def build_consultant_client_dossier_html(
    vacancy: Vacancy,
    profile: CandidateProfile,
    *,
    brand_name: str = "hh-agent Career Advisory",
    consultant_note: str = "",
    include_cover_letter_draft: bool = True,
    now: datetime | None = None,
) -> tuple[str, dict[str, Any]]:
    """Генерирует автономный печатный white-label HTML-отчёт для клиента консультанта.

    Строгий CSP (`default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'`),
    ноль `<script>`, ноль обработчиков `on*=`, ноль внешних сетевых ресурсов и полное экранирование XSS.
    """
    ref = now or utc_now()
    redactor = PIIRedactor(extra_names=[profile.full_name] if profile.full_name else ())
    clean_brand = redactor.redact(brand_name.strip()).text[:MAX_BRAND_LEN] or "hh-agent Career Advisory"
    clean_note = redactor.redact(consultant_note.strip()).text[:MAX_NOTE_LEN]

    report = analyze_vacancy_express(vacancy, profile, now=ref)
    scores = report.get("scores") or {}
    sal_norm = report.get("salary_normalized") or {}
    gap = report.get("keyword_gap_diff") or {}
    red_flags = report.get("red_flags") or {}
    coach = report.get("fact_coach") or {}
    letter = report.get("cover_letter") or {}

    mrot_rub, mrot_year = mrot_info_for_date(ref.date())
    mrot_label = f"{mrot_rub:,}".replace(",", " ")
    sal_text = "не указана"
    if isinstance(sal_norm, Mapping) and (sal_norm.get("rub_net_from") or sal_norm.get("rub_net_to")):
        lo_n = sal_norm.get("rub_net_from")
        hi_n = sal_norm.get("rub_net_to")
        fx_note = " (оценка по курсу)" if sal_norm.get("is_fx_estimate") else ""
        if lo_n and hi_n and lo_n != hi_n:
            sal_text = f"{int(lo_n):,} – {int(hi_n):,} ₽ на руки{fx_note}".replace(",", " ")
        elif lo_n and not hi_n:
            sal_text = f"от {int(lo_n):,} ₽ на руки{fx_note}".replace(",", " ")
        elif hi_n and not lo_n:
            sal_text = f"до {int(hi_n):,} ₽ на руки{fx_note}".replace(",", " ")
        else:
            single = int(lo_n or hi_n or 0)
            sal_text = f"{single:,} ₽ на руки{fx_note}".replace(",", " ")

    judge_pct = f"{round(float(scores['judge']) * 100)}%" if scores.get("judge") is not None else "—"
    ats_val = f"{scores['ats_score_10']}/10" if scores.get("ats_score_10") is not None else "—"
    exact_matches = list(gap.get("exact_matches") or [])
    gaps_list = list(gap.get("genuine_gaps") or [])
    findings = [f for f in (red_flags.get("findings") or []) if isinstance(f, Mapping)]

    note_block = (
        f'<section class="box"><h2>Комментарий консультанта</h2><p>{_esc(clean_note)}</p></section>'
        if clean_note
        else ""
    )

    def _chips(items: list[str], empty_label: str) -> str:
        if not items:
            return f'<p class="muted">{_esc(empty_label)}</p>'
        return '<div class="chips">' + "".join(f'<span class="chip">{_esc(str(x))}</span>' for x in items[:24]) + "</div>"

    flags_html = (
        "<ul>"
        + "".join(
            f'<li><strong>{_esc(str(f.get("code", "")))}</strong> — {_esc(str(f.get("explanation") or f.get("evidence") or ""))}'
            f' <span class="muted">({_esc(str(f.get("question_to_ask", "")))})</span></li>'
            for f in findings
        )
        + "</ul>"
        if findings
        else '<p class="muted">Явных красных флагов в тексте вакансии не обнаружено.</p>'
    )

    letter_block = ""
    if include_cover_letter_draft and letter.get("status") == "draft" and letter.get("text"):
        cited = ", ".join(str(fid) for fid in (letter.get("cited_fact_ids") or []))
        letter_block = (
            '<section class="box"><h2>Черновик сопроводительного письма (на фактах профиля)</h2>'
            f'<pre>{_esc(str(letter["text"]))}</pre>'
            f'<p class="muted">Цитируемые факты: {_esc(cited or "нет")}</p></section>'
        )

    css = (
        "body{font-family:system-ui,-apple-system,Segoe UI,Roboto,Arial,sans-serif;margin:0;padding:24px;"
        "background:#f8fafc;color:#0f172a;line-height:1.5}"
        ".wrap{max-width:860px;margin:0 auto;background:#fff;border:1px solid #cbd5e1;border-radius:10px;padding:24px}"
        ".brand{font-size:12px;letter-spacing:.06em;text-transform:uppercase;color:#0f4c81;font-weight:700}"
        "h1{margin:6px 0 4px;font-size:22px}h2{margin:0 0 8px;font-size:16px;color:#0f4c81}"
        ".meta{font-size:13px;color:#475569;margin-bottom:14px}"
        ".kpis{display:flex;gap:12px;flex-wrap:wrap;margin:14px 0}"
        ".kpi{flex:1 1 160px;border:1px solid #cbd5e1;border-radius:8px;padding:10px;background:#f1f5f9}"
        ".kpi b{display:block;font-size:18px;color:#0f172a}.kpi span{font-size:12px;color:#475569}"
        ".box{border-top:1px solid #e2e8f0;padding-top:14px;margin-top:14px}"
        ".chips{display:flex;flex-wrap:wrap;gap:6px}.chip{background:#e2e8f0;padding:3px 8px;border-radius:999px;font-size:12px}"
        ".muted{color:#475569;font-size:12px}pre{white-space:pre-wrap;background:#f1f5f9;padding:12px;border-radius:8px;"
        "font-family:inherit;font-size:13px}footer{margin-top:18px;padding-top:12px;border-top:1px solid #cbd5e1;"
        "font-size:11px;color:#475569}@media print{body{padding:0;background:#fff}.wrap{border:none;border-radius:0}}"
    )

    car_ratio = f"{round(float(coach.get('strong_car_ratio') or 0.0) * 100)}%"
    doc_html = (
        "<!doctype html>"
        '<html lang="ru"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f'<meta http-equiv="Content-Security-Policy" content="{DOSSIER_CSP}">'
        f"<title>{_esc(clean_brand)} — Досье по вакансии</title>"
        f"<style>{css}</style></head><body><main class=\"wrap\">"
        f'<div class="brand">{_esc(clean_brand)}</div>'
        f"<h1>{_esc(str(report.get('title') or vacancy.title))}</h1>"
        f'<div class="meta">{_esc(str(report.get("employer_name") or vacancy.employer_name))} · '
        f"{_esc(str(report.get('area') or vacancy.area))} · {_esc(str(report.get('work_format') or vacancy.work_format))} · "
        f"Дата анализа: {_esc(ref.date().isoformat())}</div>"
        '<div class="kpis">'
        f'<div class="kpi"><b>{_esc(str(report.get("verdict_ru") or report.get("verdict")))}</b><span>Решение</span></div>'
        f'<div class="kpi"><b>{_esc(judge_pct)}</b><span>Совпадение по критериям</span></div>'
        f'<div class="kpi"><b>{_esc(ats_val)}</b><span>ATS-оформление резюме</span></div>'
        f'<div class="kpi"><b>{_esc(sal_text)}</b><span>Оценка net (МРОТ-{mrot_year}: {mrot_label} ₽)</span></div>'
        "</div>"
        f"{note_block}"
        '<section class="box"><h2>Совпавшие навыки</h2>'
        f"{_chips(exact_matches, 'Прямые совпадения в тексте вакансии не выявлены.')}</section>"
        '<section class="box"><h2>Пробелы относительно вакансии</h2>'
        f"{_chips(gaps_list, 'Явных непокрытых ключевых навыков не обнаружено.')}</section>"
        '<section class="box"><h2>Флаги риска и вопросы работодателю</h2>'
        f"{flags_html}</section>"
        '<section class="box"><h2>Состояние фактов резюме (CAR/STAR)</h2>'
        f'<p>Проверено фактов: <strong>{int(coach.get("total_facts") or 0)}</strong> · '
        f'Доля сильных формулировок: <strong>{_esc(car_ratio)}</strong> · '
        f'Средняя оценка: <strong>{_esc(str(coach.get("average_score_10") or 0))}/10</strong>.</p></section>'
        f"{letter_block}"
        "<footer>Автоматически сформированный черновик для совместного разбора с кандидатом. "
        "Оценка не является прогнозом или гарантией найма и не заменяет юридическую консультацию. "
        "Локальное ядро hh-agent (MIT) бесплатно; документ не содержит внешних скриптов и сетевых ссылок.</footer>"
        "</main></body></html>"
    )
    digest = hashlib.sha256(doc_html.encode("utf-8")).hexdigest()
    meta: dict[str, Any] = {
        "vacancy_id": vacancy.vacancy_id,
        "verdict": str(report.get("verdict") or ""),
        "brand_name": clean_brand,
        "dossier_sha256": digest,
        "zero_external_assets": True,
        "csp": DOSSIER_CSP,
        "oss_core_always_free": True,
        "included_cover_letter": bool(letter_block),
    }
    return doc_html, meta
