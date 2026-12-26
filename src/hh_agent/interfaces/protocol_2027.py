"""Протоколы 2027 года: zero-PII A2A Agent Card и W3C Verifiable Credentials 2.0 Bundle.

Формат VC вдохновлён `KonkovDV/fsp-talent` (`docs/adr/0007-w3c-verifiable-credentials.md`):
RFC 8785-совместимая канонизация (сортировка ключей, компактный JSON) + SHA-256 digest.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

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


def build_a2a_agent_card(
    profile: CandidateProfile,
    policy: ApplicationPolicy | None = None,
) -> dict[str, Any]:
    """Строго zero-PII карточка кандидата-агента (без ФИО, email, телефона, Telegram)."""
    pol = policy or ApplicationPolicy()
    roles = sorted({slot.professional_role for slot in profile.resume_slots})
    verified = sorted({vs.skill for vs in profile.verified_skills if vs.source in VERIFIABLE_LEVELS})
    return {
        "schemaVersion": "a2a-candidate-card/2027-draft-1",
        "agentId": f"urn:hh-agent:candidate:{hashlib.sha256(profile.candidate_id.encode('utf-8')).hexdigest()[:16]}",
        "capabilities": {
            "protocols": ["mcp/2025-11-25", "mcp/2024-11-05", "a2a-draft-2027"],
            "mcpEndpoint": "/mcp",
            "humanInTheLoop": True,
            "supportsStructuredRubricReply": True,
            "supportsW3CVerifiableClaims": True,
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


def build_vc_claim_bundle(
    profile: CandidateProfile,
    issuer_did: str = "did:web:local.hh-agent.invalid",
) -> dict[str, Any]:
    """Формирует W3C VC 2.0 Claim Bundle только для проверяемых фактов (без self_declared)."""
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
        "credentialCount": len(credentials),
        "credentials": credentials,
    }
    return bundle
