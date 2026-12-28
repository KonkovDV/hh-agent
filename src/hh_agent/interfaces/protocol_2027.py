"""Публичная карточка и локальный экспорт фактов без подписи эмитента."""

from __future__ import annotations

import hashlib
import json
from typing import Any

from hh_agent.application.pii import PIIRedactor
from hh_agent.domain.models import ApplicationPolicy, CandidateProfile, VerificationLevel, utc_now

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


def redact_public_fields(data: dict[str, Any], profile: CandidateProfile | None) -> dict[str, Any]:
    """Маскирует контакты и имя, в том числе в заголовках и названиях навыков."""
    redactor = PIIRedactor(extra_names=[profile.full_name] if profile else [])
    contacts = (profile.email, profile.phone, profile.telegram) if profile else ()

    def clean(value: Any) -> Any:
        if isinstance(value, str):
            for contact in contacts:
                if contact.strip():
                    value = value.replace(contact.strip(), "[contact]")
            return redactor.redact(value).text
        if isinstance(value, list):
            return [clean(item) for item in value]
        if isinstance(value, dict):
            return {k: clean(v) for k, v in value.items()}
        return value

    return {key: clean(value) for key, value in data.items()}


def build_public_claim_summary(profile: CandidateProfile) -> dict[str, Any]:
    """Публикует только счётчики. Свободный текст может содержать личные сведения."""
    counts: dict[str, int] = {}
    for fact in profile.evidence_facts:
        if fact.verification_status in VERIFIABLE_LEVELS:
            level = fact.verification_status.value
            counts[level] = counts.get(level, 0) + 1
    return {"status": "unsigned_local_mvp", "credentialCount": sum(counts.values()), "bySource": counts}


def build_a2a_agent_card(
    profile: CandidateProfile,
    policy: ApplicationPolicy | None = None,
) -> dict[str, Any]:
    """Строго zero-PII карточка кандидата-агента (без ФИО, email, телефона, Telegram)."""
    pol = policy or ApplicationPolicy()
    roles = sorted({slot.professional_role for slot in profile.resume_slots})
    verified = sorted({vs.skill for vs in profile.verified_skills if vs.source in VERIFIABLE_LEVELS})
    card = {
        "schemaVersion": "a2a-candidate-card/2027-draft-1",
        "agentId": f"urn:hh-agent:candidate:{hashlib.sha256(profile.candidate_id.encode('utf-8')).hexdigest()[:16]}",
        "capabilities": {
            "protocols": ["mcp/2025-11-25", "mcp/2024-11-05", "a2a-draft-2027"],
            "mcpEndpoint": "/mcp",
            "humanInTheLoop": True,
            "supportsStructuredRubricReply": True,
            "supportsW3CVerifiableClaims": False,
            "supportsUnsignedClaimExport": True,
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
    return redact_public_fields(card, profile)


def build_vc_claim_bundle(
    profile: CandidateProfile,
    issuer_did: str = "did:web:local.hh-agent.invalid",
) -> dict[str, Any]:
    """Собирает черновики с указанным источником. Подлинность источника не проверяется."""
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
    bundle = {
        "schemaVersion": "w3c-vc-bundle/2.0",
        "issuer": issuer_did,
        "status": "unsigned_local_mvp",
        "credentialCount": len(credentials),
        "credentials": credentials,
    }
    return bundle
