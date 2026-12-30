"""Чистая stdlib-реализация RFC 8032 Ed25519 и W3C VC 2.0 Data Integrity `eddsa-jcs-2022`.

ИНВАРИАНТ СЛОЯ SAFETY: модуль не импортирует `hh_agent.application.*`, `infrastructure.*`, `interfaces.*`
и не требует сторонних библиотек (`dependencies = []`).
Проверяет криптографическую подпись внешних аттестаций навыков, срок действия, статус отзыва
и принадлежность эмитента к белому списку `TrustedIssuerRegistry` (fail-closed против самоподписи).

ГРАНИЦЫ КРИПТОГРАФИИ:
- Подпись локальная, НЕ constant-time (атаки по побочным каналам / side-channel вне модели угроз проекта).
- Проверка `ed25519_verify` — cofactorless по RFC 8032 §5.1.7 (`[s]B == R + [k]A`), с явным отклонением
  публичных ключей малого порядка (`8 * A == O`) и проверкой каноничности скаляра `0 <= S < L`.
"""

from __future__ import annotations

import hashlib
import secrets
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final

from hh_agent.domain.models import VerificationLevel, parse_iso_dt, utc_now

from .jcs_merkle import canonicalize_jcs

W3C_VC_V2_CONTEXT: Final = "https://www.w3.org/ns/credentials/v2"
EDDSA_JCS_2022_SUITE: Final = "eddsa-jcs-2022"
DATA_INTEGRITY_PROOF_TYPE: Final = "DataIntegrityProof"

# Параметры скрученной кривой Эдвардса Curve25519 по RFC 8032 Section 5.1
_P: Final = (1 << 255) - 19
_L: Final = (1 << 252) + 27742317777372353535851937790883648493
_D: Final = (-121665 * pow(121666, _P - 2, _P)) % _P
_TWO_D: Final = (2 * _D) % _P
_SQRT_M1: Final = pow(2, (_P - 1) // 4, _P)

_B58_ALPHABET: Final = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
_B58_INDEX: Final = {ch: idx for idx, ch in enumerate(_B58_ALPHABET)}
_ED25519_MULTICODEC_PREFIX: Final = b"\xed\x01"

_ExtPoint = tuple[int, int, int, int]
_NEUTRAL_POINT: Final[_ExtPoint] = (0, 1, 1, 0)


def _recover_x(y: int, sign: int) -> int:
    if y < 0 or y >= _P:
        raise ValueError("Координата y вне поля F_p")
    y2 = (y * y) % _P
    u = (y2 - 1) % _P
    v = (_D * y2 + 1) % _P
    v3 = (v * v * v) % _P
    v7 = (v3 * v3 * v) % _P
    x = (u * v3 * pow(u * v7 % _P, (_P - 5) // 8, _P)) % _P
    check = (v * x * x) % _P
    if check == u:
        pass
    elif check == (-u) % _P:
        x = (x * _SQRT_M1) % _P
    else:
        raise ValueError("Точка не лежит на кривой Ed25519")
    if x == 0 and sign == 1:
        raise ValueError("Каноническое кодирование запрещает -0 по RFC 8032")
    if (x & 1) != sign:
        x = _P - x
    return x


def _make_base_point() -> _ExtPoint:
    by = (4 * pow(5, _P - 2, _P)) % _P
    bx = _recover_x(by, 0)
    return (bx, by, 1, (bx * by) % _P)


_BASE_POINT: Final[_ExtPoint] = _make_base_point()


def _point_add(p1: _ExtPoint, p2: _ExtPoint) -> _ExtPoint:
    x1, y1, z1, t1 = p1
    x2, y2, z2, t2 = p2
    a = ((y1 - x1) * (y2 - x2)) % _P
    b = ((y1 + x1) * (y2 + x2)) % _P
    c = (t1 * _TWO_D * t2) % _P
    d = (2 * z1 * z2) % _P
    e = (b - a) % _P
    f = (d - c) % _P
    g = (d + c) % _P
    h = (b + a) % _P
    return ((e * f) % _P, (g * h) % _P, (f * g) % _P, (e * h) % _P)


def _scalar_mult(scalar: int, point: _ExtPoint) -> _ExtPoint:
    acc = _NEUTRAL_POINT
    addend = point
    k = scalar
    while k > 0:
        if k & 1:
            acc = _point_add(acc, addend)
        addend = _point_add(addend, addend)
        k >>= 1
    return acc


def _encode_point(point: _ExtPoint) -> bytes:
    x, y, z, _ = point
    z_inv = pow(z, _P - 2, _P)
    aff_x = (x * z_inv) % _P
    aff_y = (y * z_inv) % _P
    encoded = aff_y | ((aff_x & 1) << 255)
    return encoded.to_bytes(32, "little")


def _decode_point(raw: bytes) -> _ExtPoint:
    if len(raw) != 32:
        raise ValueError("Публичный ключ/точка Ed25519 должна быть ровно 32 байта")
    val = int.from_bytes(raw, "little")
    sign = (val >> 255) & 1
    y = val & ((1 << 255) - 1)
    x = _recover_x(y, sign)
    return (x, y, 1, (x * y) % _P)


def _clamp_seed(seed_32: bytes) -> tuple[int, bytes]:
    if len(seed_32) != 32:
        raise ValueError("Приватный seed Ed25519 должен быть ровно 32 байта")
    digest = hashlib.sha512(seed_32).digest()
    clamped = bytearray(digest[:32])
    clamped[0] &= 248
    clamped[31] &= 127
    clamped[31] |= 64
    return int.from_bytes(clamped, "little"), digest[32:64]


def generate_ed25519_seed() -> bytes:
    """Генерирует криптостойкий 32-байтовый seed Ed25519 через `secrets.token_bytes(32)`."""
    return secrets.token_bytes(32)


def ed25519_public_key_from_seed(seed_32: bytes) -> bytes:
    """Вычисляет 32-байтовый публичный ключ Ed25519 из 32-байтового seed по RFC 8032."""
    secret_scalar, _ = _clamp_seed(seed_32)
    return _encode_point(_scalar_mult(secret_scalar, _BASE_POINT))


def ed25519_sign(seed_32: bytes, message: bytes) -> bytes:
    """Формирует детерминированную 64-байтовую подпись Ed25519 по RFC 8032."""
    secret_scalar, prefix = _clamp_seed(seed_32)
    pub_bytes = _encode_point(_scalar_mult(secret_scalar, _BASE_POINT))
    r_scalar = int.from_bytes(hashlib.sha512(prefix + message).digest(), "little") % _L
    r_bytes = _encode_point(_scalar_mult(r_scalar, _BASE_POINT))
    k_scalar = int.from_bytes(hashlib.sha512(r_bytes + pub_bytes + message).digest(), "little") % _L
    s_scalar = (r_scalar + k_scalar * secret_scalar) % _L
    return r_bytes + s_scalar.to_bytes(32, "little")


def ed25519_verify(public_key_32: bytes, message: bytes, signature_64: bytes) -> bool:
    """Проверяет 64-байтовую подпись Ed25519 (cofactorless RFC 8032 §5.1.7, `0 <= S < L`, без `8 * A == O`)."""
    if len(public_key_32) != 32 or len(signature_64) != 64:
        return False
    r_bytes = signature_64[:32]
    s_scalar = int.from_bytes(signature_64[32:], "little")
    if s_scalar < 0 or s_scalar >= _L:
        return False
    try:
        r_pt = _decode_point(r_bytes)
        a_pt = _decode_point(public_key_32)
    except ValueError:
        return False
    # Отклоняем публичные ключи малого порядка (8 * A == O)
    if _encode_point(_scalar_mult(8, a_pt)) == _encode_point(_NEUTRAL_POINT):
        return False
    k_scalar = int.from_bytes(hashlib.sha512(r_bytes + public_key_32 + message).digest(), "little") % _L
    lhs = _scalar_mult(s_scalar, _BASE_POINT)
    rhs = _point_add(r_pt, _scalar_mult(k_scalar, a_pt))
    return _encode_point(lhs) == _encode_point(rhs)


def encode_multibase_b58btc(data: bytes) -> str:
    """Кодирует байты в multibase base58btc с префиксом `z` (спецификация W3C Data Integrity)."""
    if not data:
        return "z"
    leading_zeros = 0
    for b in data:
        if b == 0:
            leading_zeros += 1
        else:
            break
    num = int.from_bytes(data, "big")
    chars: list[str] = []
    while num > 0:
        num, rem = divmod(num, 58)
        chars.append(_B58_ALPHABET[rem])
    return "z" + ("1" * leading_zeros) + "".join(reversed(chars))


def decode_multibase_b58btc(encoded: str) -> bytes:
    """Декодирует multibase base58btc строку (`z...`) в исходные байты."""
    if not encoded.startswith("z"):
        raise ValueError("Ожидается префикс multibase base58btc 'z'")
    body = encoded[1:]
    if not body:
        return b""
    leading_ones = 0
    for ch in body:
        if ch == "1":
            leading_ones += 1
        else:
            break
    num = 0
    for ch in body:
        digit = _B58_INDEX.get(ch)
        if digit is None:
            raise ValueError(f"Недопустимый символ base58btc: {ch!r}")
        num = num * 58 + digit
    raw = b"" if num == 0 else num.to_bytes((num.bit_length() + 7) // 8, "big")
    return (b"\x00" * leading_ones) + raw


def public_key_to_did_key(public_key_32: bytes) -> str:
    """Формирует стандартный идентификатор `did:key:z6Mk...` из 32-байтового ключа Ed25519."""
    if len(public_key_32) != 32:
        raise ValueError("Публичный ключ Ed25519 должен быть 32 байта")
    return "did:key:" + encode_multibase_b58btc(_ED25519_MULTICODEC_PREFIX + public_key_32)


def did_key_to_public_key(did_key: str) -> bytes:
    """Извлекает 32-байтовый ключ Ed25519 из `did:key:z6Mk...`."""
    if not did_key.startswith("did:key:z"):
        raise ValueError("Неподдерживаемый формат did:key")
    payload = decode_multibase_b58btc(did_key[len("did:key:"):])
    if len(payload) != 34 or not payload.startswith(_ED25519_MULTICODEC_PREFIX):
        raise ValueError("Ожидается multicodec-ключ Ed25519 (0xed01, 32 байта)")
    return payload[2:]


@dataclass(frozen=True)
class TrustedIssuer:
    issuer_did: str
    display_name: str
    public_key_32: bytes
    allowed_levels: frozenset[VerificationLevel]

    def __post_init__(self) -> None:
        if len(self.public_key_32) != 32:
            raise ValueError("TrustedIssuer.public_key_32 должен быть 32 байта")
        if VerificationLevel.SELF_DECLARED in self.allowed_levels:
            raise ValueError("TrustedIssuer не может удостоверять уровень self_declared")


class TrustedIssuerRegistry:
    """Fail-closed реестр доверенных внешних эмитентов аттестаций навыков (W3C VC 2.0)."""

    def __init__(self, issuers: Collection[TrustedIssuer] = ()) -> None:
        self._by_did: dict[str, TrustedIssuer] = {item.issuer_did: item for item in issuers}

    def get(self, issuer_did: str) -> TrustedIssuer | None:
        return self._by_did.get(issuer_did)

    def __len__(self) -> int:
        return len(self._by_did)


@dataclass(frozen=True)
class VCVerificationResult:
    valid: bool
    reason_code: str
    issuer_did: str
    credential_id: str
    claim_digest_sha256: str
    verified_skills: tuple[str, ...] = ()
    verification_level: str = ""


def _eddsa_jcs_signing_input(unsecured_doc: Mapping[str, Any], proof_options: Mapping[str, Any]) -> bytes:
    """Строит 64-байтовый вход подписи по W3C Data Integrity `eddsa-jcs-2022` Section 3.3."""
    options_hash = hashlib.sha256(canonicalize_jcs(dict(proof_options)).encode("utf-8")).digest()
    doc_hash = hashlib.sha256(canonicalize_jcs(dict(unsecured_doc)).encode("utf-8")).digest()
    return options_hash + doc_hash


def sign_vc_eddsa_jcs_2022(
    credential: Mapping[str, Any],
    seed_32: bytes,
    *,
    verification_method: str | None = None,
    created: datetime | None = None,
    proof_purpose: str = "assertionMethod",
) -> dict[str, Any]:
    """Подписывает W3C Verifiable Credential v2.0 криптосюитой `eddsa-jcs-2022`."""
    unsecured = {
        k: v for k, v in credential.items() if k not in {"proof", "proofPlaceholder"}
    }
    pub_key = ed25519_public_key_from_seed(seed_32)
    issuer_did = str(unsecured.get("issuer", "")).strip() or public_key_to_did_key(pub_key)
    unsecured["issuer"] = issuer_did
    vm = verification_method or f"{issuer_did}#keys-1"
    created_iso = (created or utc_now()).isoformat()
    proof_options: dict[str, Any] = {
        "@context": W3C_VC_V2_CONTEXT,
        "type": DATA_INTEGRITY_PROOF_TYPE,
        "cryptosuite": EDDSA_JCS_2022_SUITE,
        "verificationMethod": vm,
        "created": created_iso,
        "proofPurpose": proof_purpose,
    }
    sig_input = _eddsa_jcs_signing_input(unsecured, proof_options)
    sig_bytes = ed25519_sign(seed_32, sig_input)
    signed = dict(unsecured)
    signed["proof"] = {
        **proof_options,
        "proofValue": encode_multibase_b58btc(sig_bytes),
    }
    return signed


def verify_vc_eddsa_jcs_2022(
    credential: Mapping[str, Any],
    *,
    trusted_issuers: TrustedIssuerRegistry,
    revoked_ids: Collection[str] = (),
    expected_purpose: str = "assertionMethod",
    now: datetime | None = None,
) -> VCVerificationResult:
    """Детерминированная проверка W3C VC 2.0 `eddsa-jcs-2022` с контролем эмитента и отзыва."""
    ref = now or utc_now()
    issuer_did = str(credential.get("issuer", "")).strip()
    subject_raw = credential.get("credentialSubject")
    subject = subject_raw if isinstance(subject_raw, Mapping) else {}
    cred_id = str(credential.get("id") or subject.get("id") or "").strip()
    unsecured = {k: v for k, v in credential.items() if k != "proof"}
    if "proofPlaceholder" in unsecured:
        return VCVerificationResult(False, "UNSIGNED_PLACEHOLDER", issuer_did, cred_id, "")

    try:
        claim_digest = hashlib.sha256(canonicalize_jcs(dict(subject)).encode("utf-8")).hexdigest()
    except ValueError:
        return VCVerificationResult(False, "NON_CANONICAL_SUBJECT", issuer_did, cred_id, "")

    contexts = credential.get("@context")
    if not isinstance(contexts, list) or W3C_VC_V2_CONTEXT not in contexts:
        return VCVerificationResult(False, "INVALID_VC_CONTEXT", issuer_did, cred_id, claim_digest)

    if cred_id and cred_id in revoked_ids:
        return VCVerificationResult(False, "CREDENTIAL_REVOKED", issuer_did, cred_id, claim_digest)

    issuer = trusted_issuers.get(issuer_did)
    if issuer is None:
        return VCVerificationResult(False, "UNTRUSTED_ISSUER", issuer_did, cred_id, claim_digest)

    valid_from = parse_iso_dt(credential.get("validFrom"))
    if valid_from is None or ref < valid_from:
        return VCVerificationResult(False, "CREDENTIAL_NOT_YET_VALID", issuer_did, cred_id, claim_digest)

    valid_until_raw = credential.get("validUntil")
    if valid_until_raw is not None:
        valid_until = parse_iso_dt(valid_until_raw)
        if valid_until is None or ref >= valid_until:
            return VCVerificationResult(False, "CREDENTIAL_EXPIRED", issuer_did, cred_id, claim_digest)

    level_raw = str(subject.get("verificationLevel", "")).strip()
    try:
        level_enum = VerificationLevel(level_raw)
    except ValueError:
        return VCVerificationResult(False, "UNKNOWN_VERIFICATION_LEVEL", issuer_did, cred_id, claim_digest)
    if level_enum not in issuer.allowed_levels:
        return VCVerificationResult(False, "ISSUER_LEVEL_NOT_AUTHORIZED", issuer_did, cred_id, claim_digest)

    proof_raw = credential.get("proof")
    if not isinstance(proof_raw, Mapping):
        return VCVerificationResult(False, "MISSING_PROOF", issuer_did, cred_id, claim_digest)
    if (
        proof_raw.get("type") != DATA_INTEGRITY_PROOF_TYPE
        or proof_raw.get("cryptosuite") != EDDSA_JCS_2022_SUITE
        or proof_raw.get("proofPurpose") != expected_purpose
    ):
        return VCVerificationResult(False, "UNSUPPORTED_CRYPTOSUITE", issuer_did, cred_id, claim_digest)

    vm = str(proof_raw.get("verificationMethod", ""))
    if not (vm == issuer_did or vm.startswith(issuer_did + "#")):
        return VCVerificationResult(False, "VERIFICATION_METHOD_MISMATCH", issuer_did, cred_id, claim_digest)

    proof_value = str(proof_raw.get("proofValue", ""))
    try:
        sig_bytes = decode_multibase_b58btc(proof_value)
        proof_options = {k: v for k, v in proof_raw.items() if k != "proofValue"}
        sig_input = _eddsa_jcs_signing_input(unsecured, proof_options)
    except ValueError:
        return VCVerificationResult(False, "MALFORMED_PROOF_ENCODING", issuer_did, cred_id, claim_digest)

    if not ed25519_verify(issuer.public_key_32, sig_input, sig_bytes):
        return VCVerificationResult(False, "INVALID_PROOF_SIGNATURE", issuer_did, cred_id, claim_digest)

    raw_skills = subject.get("skills")
    skills = tuple(str(s) for s in raw_skills if str(s).strip()) if isinstance(raw_skills, list) else ()
    return VCVerificationResult(
        valid=True,
        reason_code="VERIFIED_EDDSA_JCS_2022",
        issuer_did=issuer_did,
        credential_id=cred_id,
        claim_digest_sha256=claim_digest,
        verified_skills=skills,
        verification_level=level_enum.value,
    )
