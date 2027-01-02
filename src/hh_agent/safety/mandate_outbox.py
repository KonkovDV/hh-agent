"""Подписанные мандаты одобрения (KonkovDV/Poruchenie) и модель Outbox (KonkovDV/Vesta).

Zero-PII мандат привязывает одобрение человека к `(vacancy_id, resume_id, SHA-256(cover_letter), draft_revision)`
с одноразовым `nonce` и сроком действия. Ошибка проверки подписи/срока/текста НЕ «сжигает» nonce.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import Enum

from hh_agent.domain.errors import MandateError
from hh_agent.domain.models import CandidateProfile, parse_iso_dt, utc_now

from .jcs_merkle import canonicalize_jcs

SUPPORTED_CLOUD_AGENT_PLATFORMS = frozenset(
    {"claude-duet", "openai-dots", "meta-muse", "xai-grok-bot", "vps-mcp"}
)
_MAX_ENVELOPE_TTL_HOURS = 168


def compute_profile_ledger_sha256(profile: CandidateProfile) -> str:
    """Канонический JCS SHA-256 отпечаток Master Fact Ledger и значимых полей слотов профиля.

    Любая правка фактов опыта, личной роли, уровня верификации или значимых полей слота
    (роль, видимость, формат работы, желаемая зарплата) меняет хэш и автоматически отзывает
    ранее выданный `PolicyEnvelopeMandate`. Техническое `updated_at` не входит в отпечаток.
    """
    payload = {
        "candidate_id": profile.candidate_id,
        "education": profile.education,
        "total_years_experience": profile.total_years_experience,
        "slots": [
            {
                "resume_id": s.resume_id,
                "title": s.title,
                "professional_role": s.professional_role,
                "visible_to_all": s.visible_to_all,
                "work_format": s.work_format,
                "desired_salary_rub": s.desired_salary_rub,
                "experience_variant_ids": list(s.experience_variant_ids),
                "key_skills": sorted(s.key_skills),
            }
            for s in sorted(profile.resume_slots, key=lambda x: x.resume_id)
        ],
        "verified_skills": [
            {"skill": vs.skill, "source": vs.source.value}
            for vs in sorted(profile.verified_skills, key=lambda x: (x.skill, x.source.value))
        ],
        "evidence_facts": [
            {
                "fact_id": f.fact_id,
                "experience_variant_id": f.experience_variant_id,
                "category": f.category,
                "exact_claim": f.exact_claim,
                "personal_role": f.personal_role,
                "skills": list(f.skills),
                "years_of_experience": f.years_of_experience,
                "verification_status": f.verification_status.value,
            }
            for f in sorted(profile.evidence_facts, key=lambda x: x.fact_id)
        ],
    }
    return hashlib.sha256(canonicalize_jcs(payload).encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class PolicyEnvelopeMandate:
    """Делегированный корневой мандат-конверт для облачных агентов (Dots, Muse, Grok Bot)."""

    envelope_id: str
    agent_platform: str
    profile_ledger_sha256: str
    allowed_resume_ids: tuple[str, ...]
    min_deterministic_score: float
    min_net_salary_rub: int
    max_total_dispatches: int
    max_daily_dispatches: int
    allow_auto_contact_release: bool
    envelope_nonce: str
    issued_at: str
    expires_at: str
    signature_hmac: str


class OutboxStatus(str, Enum):
    PENDING = "PENDING"
    DISPATCHED = "DISPATCHED"
    DEAD_LETTER = "DEAD_LETTER"


@dataclass(frozen=True)
class ApprovalMandate:
    mandate_id: str
    vacancy_id: str
    resume_id: str
    cover_letter_sha256: str
    nonce: str
    issued_at: str
    expires_at: str
    signature_hmac: str
    draft_revision: str = ""


@dataclass(frozen=True)
class OutboxEvent:
    idempotency_key: str
    event_type: str
    vacancy_id: str
    payload_json: str
    status: OutboxStatus
    attempts: int
    last_error: str | None
    created_at: datetime
    dispatched_at: datetime | None


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()


def safe_equal_str(left: str, right: str) -> bool:
    """Сравнение в постоянном времени для произвольных Unicode-строк (фикс K-01 из Mandat)."""
    return hmac.compare_digest(
        left.encode("utf-8", "surrogatepass"),
        right.encode("utf-8", "surrogatepass"),
    )


_safe_equal_str = safe_equal_str


class MandateAuthority:
    """Выпуск и проверка HMAC-SHA256 мандатов одобрения поверх JCS-канонизации."""

    def __init__(self, signing_key: bytes) -> None:
        if len(signing_key) < 32:
            raise MandateError("WEAK_SIGNING_KEY", "ключ подписи должен быть >= 32 байт")
        self._key = bytes(signing_key)

    def _compute_signature(
        self,
        *,
        mandate_id: str,
        vacancy_id: str,
        resume_id: str,
        cover_letter_sha256: str,
        draft_revision: str,
        nonce: str,
        issued_at: str,
        expires_at: str,
    ) -> str:
        payload = {
            "mandate_id": mandate_id,
            "vacancy_id": vacancy_id,
            "resume_id": resume_id,
            "cover_letter_sha256": cover_letter_sha256,
            "draft_revision": draft_revision,
            "nonce": nonce,
            "issued_at": issued_at,
            "expires_at": expires_at,
        }
        canonical = canonicalize_jcs(payload).encode("utf-8")
        return hmac.new(self._key, canonical, hashlib.sha256).hexdigest()

    def issue(
        self,
        vacancy_id: str,
        resume_id: str,
        cover_letter: str,
        *,
        draft_revision: str = "",
        ttl_minutes: int = 30,
        now: datetime | None = None,
    ) -> ApprovalMandate:
        ref = now or utc_now()
        mandate_id = "MND-" + secrets.token_hex(6).upper()
        nonce = secrets.token_hex(16)
        letter_digest = _sha256_text(cover_letter)
        issued_iso = ref.isoformat()
        expires_iso = (ref + timedelta(minutes=max(1, ttl_minutes))).isoformat()
        sig = self._compute_signature(
            mandate_id=mandate_id,
            vacancy_id=vacancy_id,
            resume_id=resume_id,
            cover_letter_sha256=letter_digest,
            draft_revision=draft_revision,
            nonce=nonce,
            issued_at=issued_iso,
            expires_at=expires_iso,
        )
        return ApprovalMandate(
            mandate_id=mandate_id,
            vacancy_id=vacancy_id,
            resume_id=resume_id,
            cover_letter_sha256=letter_digest,
            draft_revision=draft_revision,
            nonce=nonce,
            issued_at=issued_iso,
            expires_at=expires_iso,
            signature_hmac=sig,
        )

    def verify_and_consume(
        self,
        mandate: ApprovalMandate,
        cover_letter: str,
        *,
        consume_nonce: Callable[[str], bool],
        draft_revision: str = "",
        now: datetime | None = None,
    ) -> None:
        ref = now or utc_now()
        expected_sig = self._compute_signature(
            mandate_id=mandate.mandate_id,
            vacancy_id=mandate.vacancy_id,
            resume_id=mandate.resume_id,
            cover_letter_sha256=mandate.cover_letter_sha256,
            draft_revision=mandate.draft_revision,
            nonce=mandate.nonce,
            issued_at=mandate.issued_at,
            expires_at=mandate.expires_at,
        )
        if not _safe_equal_str(mandate.signature_hmac, expected_sig):
            raise MandateError("INVALID_SIGNATURE", "подпись мандата не совпала")

        expires_dt = parse_iso_dt(mandate.expires_at)
        if expires_dt is None or ref >= expires_dt:
            raise MandateError("MANDATE_EXPIRED", f"мандат {mandate.mandate_id} истёк")

        actual_digest = _sha256_text(cover_letter)
        if not _safe_equal_str(actual_digest, mandate.cover_letter_sha256):
            raise MandateError("COVER_LETTER_TAMPERED", "текст письма изменён после одобрения")

        if not _safe_equal_str(mandate.draft_revision, draft_revision):
            raise MandateError("DRAFT_REVISION_MISMATCH", "мандат относится к другой версии черновика")
        if consume_nonce(mandate.nonce) is not True:
            raise MandateError("NONCE_REPLAYED", f"nonce мандата {mandate.mandate_id} уже использован")

    def _compute_envelope_signature(
        self,
        *,
        envelope_id: str,
        agent_platform: str,
        profile_ledger_sha256: str,
        allowed_resume_ids: Sequence[str],
        min_deterministic_score: float,
        min_net_salary_rub: int,
        max_total_dispatches: int,
        max_daily_dispatches: int,
        allow_auto_contact_release: bool,
        envelope_nonce: str,
        issued_at: str,
        expires_at: str,
    ) -> str:
        payload = {
            "envelope_id": envelope_id,
            "agent_platform": agent_platform,
            "profile_ledger_sha256": profile_ledger_sha256,
            "allowed_resume_ids": list(allowed_resume_ids),
            "min_deterministic_score": float(min_deterministic_score),
            "min_net_salary_rub": int(min_net_salary_rub),
            "max_total_dispatches": int(max_total_dispatches),
            "max_daily_dispatches": int(max_daily_dispatches),
            "allow_auto_contact_release": bool(allow_auto_contact_release),
            "envelope_nonce": envelope_nonce,
            "issued_at": issued_at,
            "expires_at": expires_at,
        }
        canonical = canonicalize_jcs(payload).encode("utf-8")
        return hmac.new(self._key, canonical, hashlib.sha256).hexdigest()

    def issue_policy_envelope(
        self,
        profile: CandidateProfile,
        *,
        agent_platform: str,
        allowed_resume_ids: Sequence[str] | None = None,
        min_deterministic_score: float = 80.0,
        min_net_salary_rub: int = 0,
        max_total_dispatches: int = 30,
        max_daily_dispatches: int = 10,
        ttl_hours: int = 168,
        allow_auto_contact_release: bool = False,
        now: datetime | None = None,
    ) -> PolicyEnvelopeMandate:
        """Выпускает корневой бюджетный мандат-конверт для облачного агента (Duet, Dots, Muse, Grok Bot)."""
        norm_platform = agent_platform.strip().lower()
        if norm_platform not in SUPPORTED_CLOUD_AGENT_PLATFORMS:
            raise MandateError("UNSUPPORTED_AGENT_PLATFORM", f"неизвестная платформа {agent_platform!r}")
        if not 1 <= ttl_hours <= _MAX_ENVELOPE_TTL_HOURS:
            raise MandateError("INVALID_ENVELOPE_TTL", f"ttl_hours должен быть в диапазоне 1..{_MAX_ENVELOPE_TTL_HOURS}")
        if not 50.0 <= float(min_deterministic_score) <= 100.0:
            raise MandateError("INVALID_ENVELOPE_SCORE_FLOOR", "min_deterministic_score должен быть в 50..100")
        if max_daily_dispatches < 1 or max_total_dispatches < max_daily_dispatches:
            raise MandateError("INVALID_ENVELOPE_QUOTA", "некорректные квоты max_daily_dispatches / max_total_dispatches")

        profile_slots = {s.resume_id for s in profile.resume_slots}
        chosen_slots = tuple(dict.fromkeys(allowed_resume_ids if allowed_resume_ids is not None else sorted(profile_slots)))
        if not chosen_slots or any(sid not in profile_slots for sid in chosen_slots):
            raise MandateError("INVALID_ENVELOPE_SLOTS", "список разрешённых слотов пуст или не принадлежит профилю")

        ref = now or utc_now()
        envelope_id = "ENV-" + secrets.token_hex(6).upper()
        env_nonce = secrets.token_hex(16)
        ledger_hash = compute_profile_ledger_sha256(profile)
        issued_iso = ref.isoformat()
        expires_iso = (ref + timedelta(hours=ttl_hours)).isoformat()
        sig = self._compute_envelope_signature(
            envelope_id=envelope_id,
            agent_platform=norm_platform,
            profile_ledger_sha256=ledger_hash,
            allowed_resume_ids=chosen_slots,
            min_deterministic_score=float(min_deterministic_score),
            min_net_salary_rub=max(0, int(min_net_salary_rub)),
            max_total_dispatches=int(max_total_dispatches),
            max_daily_dispatches=int(max_daily_dispatches),
            allow_auto_contact_release=bool(allow_auto_contact_release),
            envelope_nonce=env_nonce,
            issued_at=issued_iso,
            expires_at=expires_iso,
        )
        return PolicyEnvelopeMandate(
            envelope_id=envelope_id,
            agent_platform=norm_platform,
            profile_ledger_sha256=ledger_hash,
            allowed_resume_ids=chosen_slots,
            min_deterministic_score=float(min_deterministic_score),
            min_net_salary_rub=max(0, int(min_net_salary_rub)),
            max_total_dispatches=int(max_total_dispatches),
            max_daily_dispatches=int(max_daily_dispatches),
            allow_auto_contact_release=bool(allow_auto_contact_release),
            envelope_nonce=env_nonce,
            issued_at=issued_iso,
            expires_at=expires_iso,
            signature_hmac=sig,
        )

    def verify_policy_envelope(
        self,
        envelope: PolicyEnvelopeMandate,
        profile: CandidateProfile,
        *,
        is_revoked: bool = False,
        now: datetime | None = None,
    ) -> None:
        ref = now or utc_now()
        expected_sig = self._compute_envelope_signature(
            envelope_id=envelope.envelope_id,
            agent_platform=envelope.agent_platform,
            profile_ledger_sha256=envelope.profile_ledger_sha256,
            allowed_resume_ids=envelope.allowed_resume_ids,
            min_deterministic_score=envelope.min_deterministic_score,
            min_net_salary_rub=envelope.min_net_salary_rub,
            max_total_dispatches=envelope.max_total_dispatches,
            max_daily_dispatches=envelope.max_daily_dispatches,
            allow_auto_contact_release=envelope.allow_auto_contact_release,
            envelope_nonce=envelope.envelope_nonce,
            issued_at=envelope.issued_at,
            expires_at=envelope.expires_at,
        )
        if not _safe_equal_str(envelope.signature_hmac, expected_sig):
            raise MandateError("INVALID_ENVELOPE_SIGNATURE", "подпись конверта политики не совпала")
        if is_revoked:
            raise MandateError("ENVELOPE_REVOKED", f"конверт {envelope.envelope_id} отозван")
        expires_dt = parse_iso_dt(envelope.expires_at)
        if expires_dt is None or ref >= expires_dt:
            raise MandateError("ENVELOPE_EXPIRED", f"конверт {envelope.envelope_id} истёк")
        current_ledger = compute_profile_ledger_sha256(profile)
        if not _safe_equal_str(current_ledger, envelope.profile_ledger_sha256):
            raise MandateError(
                "LEDGER_FINGERPRINT_MISMATCH",
                "профиль кандидата изменился после подписания конверта; требуется перевыпуск",
            )

    def derive_child_mandate(
        self,
        envelope: PolicyEnvelopeMandate,
        *,
        profile: CandidateProfile,
        vacancy_id: str,
        resume_id: str,
        cover_letter: str,
        deterministic_score: float | None,
        offered_net_rub: int | None,
        notary_passed: bool,
        draft_revision: str = "",
        used_total: int = 0,
        used_daily: int = 0,
        is_revoked: bool = False,
        now: datetime | None = None,
    ) -> ApprovalMandate:
        """Выпускает дочерний одноразовый `ApprovalMandate` строго внутри границ конверта."""
        ref = now or utc_now()
        self.verify_policy_envelope(envelope, profile, is_revoked=is_revoked, now=ref)
        if resume_id not in envelope.allowed_resume_ids:
            raise MandateError("SLOT_NOT_AUTHORIZED", f"слот {resume_id!r} не разрешён конвертом")
        if deterministic_score is None:
            raise MandateError(
                "ENVELOPE_ABSTAIN_UNKNOWN",
                "эпистемическая неопределённость (UNKNOWN/null) требует участия кандидата",
            )
        if deterministic_score < envelope.min_deterministic_score:
            raise MandateError("SCORE_BELOW_ENVELOPE_FLOOR", "оценка ниже порога конверта")
        if offered_net_rub is not None and offered_net_rub < envelope.min_net_salary_rub:
            raise MandateError("SALARY_BELOW_ENVELOPE_FLOOR", "зарплата на руки ниже порога конверта")
        if not notary_passed:
            raise MandateError("NOTARY_VETOED", "изолированный нотариус отклонил пакет")
        if used_daily >= envelope.max_daily_dispatches or used_total >= envelope.max_total_dispatches:
            raise MandateError("ENVELOPE_QUOTA_EXCEEDED", "исчерпан бюджет откликов конверта")
        return self.issue(
            vacancy_id=vacancy_id,
            resume_id=resume_id,
            cover_letter=cover_letter,
            draft_revision=draft_revision,
            now=ref,
        )
