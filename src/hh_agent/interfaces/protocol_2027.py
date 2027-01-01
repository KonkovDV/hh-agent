"""Публичная Zero-PII A2A-карточка кандидата и экспорт/проверка W3C VC 2.0 `eddsa-jcs-2022`."""

from __future__ import annotations

import base64
import hashlib
import json
from collections.abc import Collection, Mapping, Sequence
from datetime import datetime
from typing import Any

from hh_agent.application.a2a_protocol import A2A_HANDSHAKE_PROTOCOL
from hh_agent.application.pii import PIIRedactor
from hh_agent.application.pii import redact_public_fields as redact_public_fields
from hh_agent.domain.models import ApplicationPolicy, CandidateProfile, VerificationLevel, utc_now
from hh_agent.safety.jcs_merkle import canonicalize_jcs
from hh_agent.safety.mandate_outbox import SUPPORTED_CLOUD_AGENT_PLATFORMS
from hh_agent.safety.vc_eddsa_jcs import (
    TrustedIssuerRegistry,
    ed25519_public_key_from_seed,
    ed25519_sign,
    ed25519_verify,
    public_key_to_did_key,
    sign_vc_eddsa_jcs_2022,
    verify_vc_eddsa_jcs_2022,
)

VERIFIABLE_LEVELS = frozenset(
    {
        VerificationLevel.ETK_VERIFIED,
        VerificationLevel.GOSUSLUGI_SKILL,
        VerificationLevel.HH_TEST,
        VerificationLevel.GITHUB_PUBLIC,
    }
)


def _canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def build_public_claim_summary(profile: CandidateProfile) -> dict[str, Any]:
    """Публикует только счётчики. Свободный текст может содержать личные сведения."""
    counts: dict[str, int] = {}
    for fact in profile.evidence_facts:
        if fact.verification_status in VERIFIABLE_LEVELS:
            level = fact.verification_status.value
            counts[level] = counts.get(level, 0) + 1
    return {"status": "unsigned_local_mvp", "credentialCount": sum(counts.values()), "bySource": counts}


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _card_input(card: Mapping[str, Any], key: bytes) -> tuple[str, bytes]:
    # Detached JWS over the final public payload. Never use an embedded trust anchor.
    header = {"alg": "EdDSA", "kid": public_key_to_did_key(key)}
    protected = _b64url(canonicalize_jcs(header).encode())
    body = {k: v for k, v in card.items() if k != "signatures"}
    payload = _b64url(canonicalize_jcs(body).encode())
    return protected, (protected + "." + payload).encode("ascii")


def verify_agent_card_signature(card: Mapping[str, Any], trusted_public_key: bytes) -> bool:
    """Verify the single EdDSA signature emitted by this exporter with a pinned key."""
    signatures = card.get("signatures")
    if not isinstance(signatures, list) or len(signatures) != 1 or len(trusted_public_key) != 32:
        return False
    entry = signatures[0]
    if not isinstance(entry, dict) or set(entry) != {"protected", "signature"}:
        return False
    encoded = entry["signature"]
    if not isinstance(encoded, str) or len(encoded) != 86:
        return False
    try:
        protected, message = _card_input(card, trusted_public_key)
        signature = base64.b64decode(encoded + "==", altchars=b"-_", validate=True)
        return (
            entry["protected"] == protected and _b64url(signature) == encoded
            and ed25519_verify(trusted_public_key, message, signature)
        )
    except (ValueError, TypeError, OverflowError, RecursionError):
        return False


def build_a2a_agent_card(
    profile: CandidateProfile,
    policy: ApplicationPolicy | None = None,
    *,
    signing_seed: bytes | None = None,
    signed_credentials: Sequence[Mapping[str, Any]] = (),
    trusted_issuers: TrustedIssuerRegistry | None = None,
    revoked_credential_ids: Collection[str] = (),
    now: datetime | None = None,
) -> dict[str, Any]:
    """Строго Zero-PII карточка кандидата-агента (без ФИО, email, телефона, Telegram).

    По умолчанию локальные записи честно помечаются `supportsW3CVerifiableClaims: False`.
    Флаг включается только при наличии криптографически проверенных W3C VC 2.0 `eddsa-jcs-2022`
    аттестаций от эмитентов из `TrustedIssuerRegistry`.
    """
    pol = policy or ApplicationPolicy()
    roles = sorted({slot.professional_role for slot in profile.resume_slots})
    verified = sorted({vs.skill for vs in profile.verified_skills if vs.source in VERIFIABLE_LEVELS})

    verified_vc_count = 0
    verified_issuers: set[str] = set()
    if signed_credentials and trusted_issuers is not None:
        ref = now or utc_now()
        for cred in signed_credentials:
            res = verify_vc_eddsa_jcs_2022(
                cred,
                trusted_issuers=trusted_issuers,
                revoked_ids=revoked_credential_ids,
                now=ref,
            )
            if res.valid:
                verified_vc_count += 1
                verified_issuers.add(res.issuer_did)

    card = {
        "schemaVersion": "a2a-candidate-card/2027-draft-1",
        "agentId": f"urn:hh-agent:candidate:{hashlib.sha256(profile.candidate_id.encode('utf-8')).hexdigest()[:16]}",
        "capabilities": {
            "protocols": ["mcp/2025-11-25", "mcp/2024-11-05", "a2a-draft-2027", A2A_HANDSHAKE_PROTOCOL],
            "mcpEndpoint": "/mcp",
            "humanInTheLoop": True,
            "supportsStructuredRubricReply": True,
            "supportsW3CVerifiableClaims": verified_vc_count > 0,
            "supportsUnsignedClaimExport": True,
            "a2aHandshake": {
                "protocol": A2A_HANDSHAKE_PROTOCOL,
                "cryptosuite": "eddsa-jcs-2022",
                "verifiedCredentialCount": verified_vc_count,
                "verifiedIssuerCount": len(verified_issuers),
                "selectiveDisclosure": "zero_pii_until_mutual_consent_mandate",
            },
            "cloudAgentRuntimes": sorted(SUPPORTED_CLOUD_AGENT_PLATFORMS),
        },
        "targetRoles": roles,
        "yearsExperience": profile.total_years_experience,
        "workFormats": list(pol.allowed_work_formats),
        "city": profile.city,
        "verifiedSkills": verified,
        "minNetSalaryRub": pol.min_salary_rub,
        "privacy": {
            "zeroPiiExport": True,
            "ruCloudOnly": pol.ru_cloud_only,
            "contactDisclosurePolicy": "after_explicit_human_consent_only",
        },
    }
    public = redact_public_fields(card, profile)
    if signing_seed is not None:
        protected, message = _card_input(public, ed25519_public_key_from_seed(signing_seed))
        public["signatures"] = [{"protected": protected, "signature": _b64url(ed25519_sign(signing_seed, message))}]
    return public


def build_vc_claim_bundle(
    profile: CandidateProfile,
    issuer_did: str = "did:web:local.hh-agent.invalid",
) -> dict[str, Any]:
    """Собирает неподписанные черновики фактов (`unsigned_local_mvp`). Подлинность источника не проверяется."""
    issued_at = utc_now().isoformat()
    credentials: list[dict[str, Any]] = []
    for fact in profile.evidence_facts:
        if fact.verification_status not in VERIFIABLE_LEVELS:
            continue
        subject = {
            "id": f"urn:fact:{fact.fact_id}",
            "category": fact.category,
            "claim": fact.exact_claim,
            "personalRole": fact.personal_role,
            "skills": list(fact.skills),
            "verificationLevel": fact.verification_status.value,
        }
        digest = hashlib.sha256(_canonical_json(subject).encode("utf-8")).hexdigest()
        credentials.append(
            {
                "@context": ["https://www.w3.org/ns/credentials/v2"],
                "type": ["VerifiableCredential", "SkillEvidenceCredential"],
                "issuer": issuer_did,
                "validFrom": issued_at,
                "credentialSubject": subject,
                "proofPlaceholder": {
                    "type": "DataIntegrityProof",
                    "cryptosuite": "eddsa-jcs-2022",
                    "status": "unsigned_local_mvp",
                    "claimDigestSha256": digest,
                },
            }
        )
    return {
        "schemaVersion": "w3c-vc-bundle/2.0",
        "issuer": issuer_did,
        "status": "unsigned_local_mvp",
        "credentialCount": len(credentials),
        "credentials": credentials,
    }


def build_signed_vc_claim_bundle(
    profile: CandidateProfile,
    issuer_seed_32: bytes,
    *,
    issuer_did: str | None = None,
    allowed_levels: Collection[VerificationLevel] = VERIFIABLE_LEVELS,
    valid_from: datetime | None = None,
    valid_until: datetime | None = None,
) -> dict[str, Any]:
    """Подписывает Zero-PII аттестации навыков эмитентом по W3C VC 2.0 `eddsa-jcs-2022` (RFC 8032 + RFC 8785)."""
    ref = valid_from or utc_now()
    pub_key = ed25519_public_key_from_seed(issuer_seed_32)
    eff_did = issuer_did or public_key_to_did_key(pub_key)
    level_set = set(allowed_levels) - {VerificationLevel.SELF_DECLARED}
    redactor = PIIRedactor(extra_names=[profile.full_name] if profile.full_name else [])
    agent_urn = f"urn:hh-agent:candidate:{hashlib.sha256(profile.candidate_id.encode('utf-8')).hexdigest()[:16]}"

    signed_creds: list[dict[str, Any]] = []
    for fact in profile.evidence_facts:
        if fact.verification_status not in level_set:
            continue
        safe_role = fact.personal_role
        for secret in (profile.full_name, profile.email, profile.phone, profile.telegram):
            if secret.strip():
                safe_role = safe_role.replace(secret.strip(), "[contact]")
        safe_role = redactor.redact(safe_role).text
        raw_cred: dict[str, Any] = {
            "@context": ["https://www.w3.org/ns/credentials/v2"],
            "id": f"urn:vc:{eff_did}:{fact.fact_id}",
            "type": ["VerifiableCredential", "SkillEvidenceCredential"],
            "issuer": eff_did,
            "validFrom": ref.isoformat(),
            "credentialSubject": {
                "id": agent_urn,
                "factRef": f"urn:fact:{fact.fact_id}",
                "category": fact.category,
                "personalRole": safe_role,
                "skills": list(fact.skills),
                "yearsOfExperience": fact.years_of_experience,
                "verificationLevel": fact.verification_status.value,
            },
        }
        if valid_until is not None:
            raw_cred["validUntil"] = valid_until.isoformat()
        signed_creds.append(sign_vc_eddsa_jcs_2022(raw_cred, issuer_seed_32, created=ref))

    return {
        "schemaVersion": "w3c-vc-bundle/2.0",
        "issuer": eff_did,
        "cryptosuite": "eddsa-jcs-2022",
        "status": "signed_eddsa_jcs_2022",
        "zeroPii": True,
        "credentialCount": len(signed_creds),
        "credentials": signed_creds,
    }


def verify_vc_claim_bundle(
    bundle: Mapping[str, Any],
    *,
    trusted_issuers: TrustedIssuerRegistry,
    revoked_ids: Collection[str] = (),
    now: datetime | None = None,
) -> dict[str, Any]:
    """Проверяет набор W3C VC 2.0 `eddsa-jcs-2022` против реестра доверенных эмитентов и списка отзыва."""
    raw_creds = bundle.get("credentials")
    creds = raw_creds if isinstance(raw_creds, Sequence) else ()
    results = [
        verify_vc_eddsa_jcs_2022(c, trusted_issuers=trusted_issuers, revoked_ids=revoked_ids, now=now)
        for c in creds
        if isinstance(c, Mapping)
    ]
    valid_count = sum(1 for r in results if r.valid)
    return {
        "allValid": bool(results) and valid_count == len(results),
        "totalCount": len(results),
        "validCount": valid_count,
        "results": [
            {
                "credentialId": r.credential_id,
                "issuer": r.issuer_did,
                "valid": r.valid,
                "reasonCode": r.reason_code,
                "verifiedSkills": list(r.verified_skills),
                "verificationLevel": r.verification_level,
                "claimDigestSha256": r.claim_digest_sha256,
            }
            for r in results
        ],
    }
