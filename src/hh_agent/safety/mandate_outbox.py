"""Подписанные мандаты одобрения (KonkovDV/Poruchenie) и модель Outbox (KonkovDV/Vesta).

Zero-PII мандат привязывает одобрение человека к `(vacancy_id, resume_id, SHA-256(cover_letter), draft_revision)`
с одноразовым `nonce` и сроком действия. Ошибка проверки подписи/срока/текста НЕ «сжигает» nonce.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import Enum

from hh_agent.domain.errors import MandateError
from hh_agent.domain.models import parse_iso_dt, utc_now

from .jcs_merkle import canonicalize_jcs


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
