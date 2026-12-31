"""Двусторонний протокол Agent-to-Agent (A2A) и профили облачных агентов (Claude Duet, Dots, Muse, Grok Bot).

Заменяет слепую пересылку PDF/HTML-резюме четырёхфазным Zero-PII рукопожатием:
1. Публичная карточка возможностей `/.well-known/agent.json` без ФИО и контактов.
2. Структурированный запрос работодателя `A2AVacancyInquiry` с анти-replay `challenge_nonce`.
3. Детерминированная `A2ACapabilityPresentation` (трёхзначная логика Клини + W3C VC `eddsa-jcs-2022`).
4. Эскроу раскрытия контактов `release_a2a_contacts_with_consent` строго по взаимному согласию и мандату.
"""

from __future__ import annotations

import hashlib
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from typing import Any, Final

from hh_agent.domain.errors import MandateError
from hh_agent.domain.models import (
    ApplicationPolicy,
    ApplicationState,
    CandidateProfile,
    SalaryRange,
    Vacancy,
    Verdict,
    utc_now,
)
from hh_agent.domain.salary_tax import whole_net_rub
from hh_agent.safety.jcs_merkle import canonicalize_jcs
from hh_agent.safety.mandate_outbox import (
    SUPPORTED_CLOUD_AGENT_PLATFORMS,
    ApprovalMandate,
    MandateAuthority,
    PolicyEnvelopeMandate,
)
from hh_agent.safety.vc_eddsa_jcs import (
    TrustedIssuerRegistry,
    VCVerificationResult,
    verify_vc_eddsa_jcs_2022,
)

from .filters import Tier0Filter
from .local_heuristics import LocalHeuristicLLMProvider
from .mirror_judge import MirrorHHJudge
from .pii import PIIRedactor
from .radar_tools import VacancyRedFlagDetector
from .scoring import ResumeSlotSelector

A2A_HANDSHAKE_PROTOCOL: Final = "a2a-hiring-handshake/2027-v1"
_MIN_CHALLENGE_NONCE_LEN: Final = 16
_ALLOWED_CONTACT_CHANNELS: Final = frozenset({"email", "telegram", "phone"})

_ROLE_SCOUT_TOOLS: Final = (
    "parse_telegram_vacancy",
    "rank_vacancies_rrf",
    "osint_employer",
    "get_market_pulse_and_quartiles",
)
_ROLE_ANALYST_TOOLS: Final = (
    "audit_unified_profile",
    "simulate_hh_8_readers",
    "select_resume_slot",
    "score_vacancy",
    "verify_with_notary",
    "compute_recourse",
    "plan_daily_portfolio",
    "compare_offers_and_scorecard",
    "analyze_career_gap",
    "analyze_contract_clauses",
    "compute_salary_gap",
)
_ROLE_PREP_TOOLS: Final = (
    "adapt_resume_ats",
    "draft_cover_letter",
    "lint_cover_letter",
    "draft_chat_reply",
    "build_interview_prep",
    "adapt_interview_story",
    "plan_followup_schedule",
    "export_a2a_agent_card",
    "export_sarif_audit",
    "get_funnel_stats",
    "get_kanban_board",
    "diagnose_funnel",
    "audit_system_seams",
)


class A2ADecision(str, Enum):
    QUALIFIED_ZERO_PII = "QUALIFIED_ZERO_PII"
    DECLINED_POLICY = "DECLINED_POLICY"
    DECLINED_REQUIREMENT_MISMATCH = "DECLINED_REQUIREMENT_MISMATCH"
    PAUSED_CANDIDATE_ACTION = "PAUSED_CANDIDATE_ACTION"


@dataclass(frozen=True)
class A2AVacancyInquiry:
    """Структурированный запрос возможностей от агента работодателя."""

    inquiry_id: str
    employer_id: str
    employer_name: str
    role_title: str
    description: str
    work_format: str
    area: str
    challenge_nonce: str
    key_skills: tuple[str, ...] = ()
    salary_from: int | None = None
    salary_to: int | None = None
    currency: str = "RUR"
    gross: bool = True
    has_mandatory_test: bool = False
    external_form_url: str | None = None
    employer_trusted: bool | None = None

    def to_vacancy(self, *, now: datetime | None = None) -> Vacancy:
        if len(self.challenge_nonce.strip()) < _MIN_CHALLENGE_NONCE_LEN:
            raise ValueError(f"challenge_nonce должен содержать >= {_MIN_CHALLENGE_NONCE_LEN} символов")
        if not self.inquiry_id.strip():
            raise ValueError("inquiry_id не может быть пустым")
        sal = (
            SalaryRange(
                from_amount=self.salary_from,
                to_amount=self.salary_to,
                currency=self.currency,
                gross=self.gross,
            )
            if (self.salary_from is not None or self.salary_to is not None)
            else None
        )
        return Vacancy(
            vacancy_id=f"a2a_{self.inquiry_id.strip()}",
            employer_id=self.employer_id.strip() or "emp_a2a_unknown",
            employer_name=self.employer_name.strip() or "Unknown Employer",
            title=self.role_title.strip(),
            area=self.area.strip() or "Москва",
            work_format=self.work_format.strip() or "REMOTE",
            professional_role=self.role_title.strip(),
            key_skills=self.key_skills,
            description=self.description.strip(),
            published_at=now or utc_now(),
            salary=sal,
            has_test=self.has_mandatory_test,
            response_url=self.external_form_url,
            employer_trusted=self.employer_trusted,
        )


@dataclass(frozen=True)
class A2ARequirementProof:
    """Zero-PII доказательство по одному требованию без раскрытия сырого текста резюме и контактов."""

    criterion_id: str
    criterion_text: str
    is_mandatory: bool
    verdict: str
    attestation_tier: str  # "cryptographically_verified_vc" | "profile_registry_unverified" | "none"
    verified_vc_digests: tuple[str, ...]
    verified_issuer_dids: tuple[str, ...]


@dataclass(frozen=True)
class A2ACapabilityPresentation:
    """Ответ агента кандидата: строго без ФИО, телефона, почты и Telegram."""

    protocol: str
    inquiry_id: str
    challenge_nonce: str
    candidate_agent_id: str
    decision: A2ADecision
    reason_code: str
    selected_slot_role: str
    deterministic_score: float | None
    requirement_proofs: tuple[A2ARequirementProof, ...]
    verified_credentials_used: int
    red_flag_codes: tuple[str, ...]
    contacts_withheld: bool
    human_escalation_prompt: str
    presentation_digest_sha256: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "protocol": self.protocol,
            "inquiry_id": self.inquiry_id,
            "challenge_nonce": self.challenge_nonce,
            "candidate_agent_id": self.candidate_agent_id,
            "decision": self.decision.value,
            "reason_code": self.reason_code,
            "selected_slot_role": self.selected_slot_role,
            "deterministic_score": self.deterministic_score,
            "requirement_proofs": [
                {
                    "criterion_id": p.criterion_id,
                    "criterion_text": p.criterion_text,
                    "is_mandatory": p.is_mandatory,
                    "verdict": p.verdict,
                    "attestation_tier": p.attestation_tier,
                    "verified_vc_digests": list(p.verified_vc_digests),
                    "verified_issuer_dids": list(p.verified_issuer_dids),
                }
                for p in self.requirement_proofs
            ],
            "verified_credentials_used": self.verified_credentials_used,
            "red_flag_codes": list(self.red_flag_codes),
            "contacts_withheld": self.contacts_withheld,
            "human_escalation_prompt": self.human_escalation_prompt,
            "presentation_digest_sha256": self.presentation_digest_sha256,
        }


@dataclass(frozen=True)
class A2AEmployerCommitment:
    """Встречное обязательство работодателя перед раскрытием контактов."""

    inquiry_id: str
    challenge_nonce: str
    intent: str  # Ожидается "INTERVIEW_INVITE"
    committed_gross_amount: int
    currency: str = "RUR"
    gross: bool = True


@dataclass(frozen=True)
class A2AContactReleaseReceipt:
    inquiry_id: str
    mandate_id: str
    released_channels: dict[str, str]
    presentation_digest_sha256: str
    receipt_digest_sha256: str


def _candidate_agent_urn(profile: CandidateProfile) -> str:
    digest = hashlib.sha256(profile.candidate_id.encode("utf-8")).hexdigest()[:16]
    return f"urn:hh-agent:candidate:{digest}"


def _scrub_pii_str(value: str, profile: CandidateProfile, redactor: PIIRedactor) -> str:
    cleaned = value
    for secret in (profile.full_name, profile.email, profile.phone, profile.telegram):
        if secret.strip():
            cleaned = cleaned.replace(secret.strip(), "[redacted]")
    return redactor.redact(cleaned).text


def inquiry_from_dict(raw: Mapping[str, Any]) -> A2AVacancyInquiry:
    skills_raw = raw.get("key_skills") or ()
    skills = tuple(str(s) for s in skills_raw if str(s).strip()) if isinstance(skills_raw, Sequence) and not isinstance(skills_raw, str) else ()
    sal_from = raw.get("salary_from")
    sal_to = raw.get("salary_to")
    gross = raw.get("gross", True)
    if type(gross) is not bool:
        raise ValueError("gross должен быть логическим значением")
    if any(x is not None and (type(x) is not int or x <= 0) for x in (sal_from, sal_to)):
        raise ValueError("Границы зарплаты должны быть положительными целыми числами")
    return A2AVacancyInquiry(
        inquiry_id=str(raw.get("inquiry_id") or raw.get("vacancy_id") or ""),
        employer_id=str(raw.get("employer_id") or "emp_a2a_01"),
        employer_name=str(raw.get("employer_name") or "Employer"),
        role_title=str(raw.get("role_title") or raw.get("title") or ""),
        description=str(raw.get("description") or ""),
        work_format=str(raw.get("work_format") or "REMOTE"),
        area=str(raw.get("area") or "Москва"),
        challenge_nonce=str(raw.get("challenge_nonce") or ""),
        key_skills=skills,
        salary_from=sal_from,
        salary_to=sal_to,
        currency=str(raw.get("currency", "RUR")),
        gross=gross,
        has_mandatory_test=bool(raw.get("has_mandatory_test", raw.get("has_test", False))),
        external_form_url=str(raw["external_form_url"]) if raw.get("external_form_url") else None,
        employer_trusted=bool(raw["employer_trusted"]) if raw.get("employer_trusted") is not None else None,
    )


def evaluate_a2a_inquiry(
    inquiry: A2AVacancyInquiry,
    profile: CandidateProfile,
    *,
    policy: ApplicationPolicy | None = None,
    signed_credentials: Sequence[Mapping[str, Any]] = (),
    trusted_issuers: TrustedIssuerRegistry | None = None,
    revoked_credential_ids: Collection[str] = (),
    now: datetime | None = None,
) -> A2ACapabilityPresentation:
    """Выполняет детерминированную Zero-PII оценку A2A-запроса работодателя."""
    ref = now or utc_now()
    eff_policy = policy or ApplicationPolicy()
    vacancy = inquiry.to_vacancy(now=ref)
    redactor = PIIRedactor(extra_names=[profile.full_name] if profile.full_name else [])
    agent_urn = _candidate_agent_urn(profile)

    red_report = VacancyRedFlagDetector().analyze(vacancy)
    flag_codes = tuple(f.code for f in red_report.findings)
    blocking_flags = {"PAYMENT_FROM_CANDIDATE", "BELOW_MROT_2026", "BELOW_MROT_2027"}
    if blocking_flags.intersection(flag_codes):
        return _finalize_presentation(
            inquiry=inquiry,
            agent_urn=agent_urn,
            decision=A2ADecision.DECLINED_POLICY,
            reason_code="SAFETY_RED_FLAG_BLOCKED",
            slot_role="",
            score=None,
            proofs=(),
            vc_count=0,
            flag_codes=flag_codes,
            escalation="",
        )

    # Проверяем мультивалютную/НДФЛ зарплату до раскрытия любых доказательств
    if vacancy.salary is not None and eff_policy.min_salary_rub > 0:
        sal = vacancy.salary
        upper_net = whole_net_rub(sal.to_amount, sal.currency, gross=sal.gross)
        lower_net = whole_net_rub(sal.from_amount, sal.currency, gross=sal.gross)
        if (
            (sal.to_amount is not None and upper_net is None)
            or (sal.from_amount is not None and lower_net is None)
            or (sal.from_amount is not None and sal.to_amount is not None and sal.from_amount > sal.to_amount)
            or (upper_net is None and lower_net is not None and lower_net < eff_policy.min_salary_rub)
        ):
            return _finalize_presentation(
                inquiry=inquiry, agent_urn=agent_urn, decision=A2ADecision.PAUSED_CANDIDATE_ACTION,
                reason_code="SALARY_NEEDS_REVIEW", slot_role="", score=None, proofs=(),
                vc_count=0, flag_codes=flag_codes, escalation="Уточните валюту и границы зарплаты.",
            )
        if upper_net is not None and upper_net < eff_policy.min_salary_rub:
            return _finalize_presentation(
                inquiry=inquiry,
                agent_urn=agent_urn,
                decision=A2ADecision.DECLINED_POLICY,
                reason_code="NET_SALARY_BELOW_FLOOR",
                slot_role="",
                score=None,
                proofs=(),
                vc_count=0,
                flag_codes=flag_codes,
                escalation="",
            )

    tier0 = Tier0Filter(eff_policy).evaluate(vacancy, profile, now=ref)
    slot = ResumeSlotSelector(eff_policy.dilution_penalty_weight).select(vacancy, profile, now=ref).selected_slot
    safe_role = _scrub_pii_str(slot.professional_role, profile, redactor)

    if not tier0.passed:
        code = tier0.reason.partition(":")[0].partition(" ")[0] or "TIER0_BLOCKED"
        if tier0.target_state is ApplicationState.PAUSED_HUMAN_ACTION:
            return _finalize_presentation(
                inquiry=inquiry,
                agent_urn=agent_urn,
                decision=A2ADecision.PAUSED_CANDIDATE_ACTION,
                reason_code=code,
                slot_role=safe_role,
                score=None,
                proofs=(),
                vc_count=0,
                flag_codes=flag_codes,
                escalation=f"Требуется ручное решение кандидата по вакансии ({code}).",
            )
        return _finalize_presentation(
            inquiry=inquiry,
            agent_urn=agent_urn,
            decision=A2ADecision.DECLINED_POLICY,
            reason_code=code,
            slot_role=safe_role,
            score=None,
            proofs=(),
            vc_count=0,
            flag_codes=flag_codes,
            escalation="",
        )

    registry = trusted_issuers or TrustedIssuerRegistry()
    verified_vcs: list[VCVerificationResult] = []
    for cred in signed_credentials:
        res = verify_vc_eddsa_jcs_2022(
            cred,
            trusted_issuers=registry,
            revoked_ids=revoked_credential_ids,
            now=ref,
        )
        if res.valid:
            verified_vcs.append(res)

    vc_by_skill: dict[str, list[VCVerificationResult]] = {}
    for vc in verified_vcs:
        for sk in vc.verified_skills:
            vc_by_skill.setdefault(sk.casefold(), []).append(vc)

    judge = MirrorHHJudge(LocalHeuristicLLMProvider(), eff_policy)
    report = judge.evaluate(vacancy, slot, profile)

    proofs: list[A2ARequirementProof] = []
    used_digests: set[str] = set()
    has_mandatory_unknown = False
    has_mandatory_no = False

    fact_map = {f.fact_id: f for f in profile.evidence_facts}
    for ev in report.evaluations:
        if ev.is_mandatory and ev.verdict is Verdict.UNKNOWN:
            has_mandatory_unknown = True
        elif ev.is_mandatory and ev.verdict is Verdict.NO:
            has_mandatory_no = True

        matched_vcs: list[VCVerificationResult] = []
        crit_low = ev.criterion_text.casefold()
        for sk_low, vc_list in vc_by_skill.items():
            if sk_low in crit_low:
                matched_vcs.extend(vc_list)
        for fid in ev.cited_fact_ids:
            fact = fact_map.get(fid)
            if fact is not None:
                for f_sk in fact.skills:
                    matched_vcs.extend(vc_by_skill.get(f_sk.casefold(), ()))

        unique_digests = tuple(dict.fromkeys(v.claim_digest_sha256 for v in matched_vcs))
        unique_issuers = tuple(dict.fromkeys(v.issuer_did for v in matched_vcs))
        used_digests.update(unique_digests)

        if ev.verdict in {Verdict.YES, Verdict.PARTIALLY}:
            tier = "cryptographically_verified_vc" if unique_digests else "profile_registry_unverified"
        else:
            tier = "none"

        proofs.append(
            A2ARequirementProof(
                criterion_id=ev.criterion_id,
                criterion_text=_scrub_pii_str(ev.criterion_text, profile, redactor),
                is_mandatory=ev.is_mandatory,
                verdict=ev.verdict.value,
                attestation_tier=tier,
                verified_vc_digests=unique_digests,
                verified_issuer_dids=unique_issuers,
            )
        )

    if has_mandatory_no or report.cutoff_failed:
        return _finalize_presentation(
            inquiry=inquiry,
            agent_urn=agent_urn,
            decision=A2ADecision.DECLINED_REQUIREMENT_MISMATCH,
            reason_code="MANDATORY_REQUIREMENT_UNMET",
            slot_role=safe_role,
            score=report.deterministic_score,
            proofs=tuple(proofs),
            vc_count=len(used_digests),
            flag_codes=flag_codes,
            escalation="",
        )

    if has_mandatory_unknown or report.deterministic_score is None:
        return _finalize_presentation(
            inquiry=inquiry,
            agent_urn=agent_urn,
            decision=A2ADecision.PAUSED_CANDIDATE_ACTION,
            reason_code="EPISTEMIC_ABSTAIN_UNKNOWN",
            slot_role=safe_role,
            score=None,
            proofs=tuple(proofs),
            vc_count=len(used_digests),
            flag_codes=flag_codes,
            escalation="В запросе работодателя есть обязательное условие без сведений в профиле; нужен ответ кандидата.",
        )

    return _finalize_presentation(
        inquiry=inquiry,
        agent_urn=agent_urn,
        decision=A2ADecision.QUALIFIED_ZERO_PII,
        reason_code="ALL_MANDATORY_VERIFIED_ZERO_PII",
        slot_role=safe_role,
        score=report.deterministic_score,
        proofs=tuple(proofs),
        vc_count=len(used_digests),
        flag_codes=flag_codes,
        escalation="",
    )


def _finalize_presentation(
    *,
    inquiry: A2AVacancyInquiry,
    agent_urn: str,
    decision: A2ADecision,
    reason_code: str,
    slot_role: str,
    score: float | None,
    proofs: tuple[A2ARequirementProof, ...],
    vc_count: int,
    flag_codes: tuple[str, ...],
    escalation: str,
) -> A2ACapabilityPresentation:
    digest_payload = {
        "protocol": A2A_HANDSHAKE_PROTOCOL,
        "inquiry_id": inquiry.inquiry_id,
        "challenge_nonce": inquiry.challenge_nonce,
        "candidate_agent_id": agent_urn,
        "decision": decision.value,
        "reason_code": reason_code,
        "deterministic_score": score,
        "proofs": [
            {
                "criterion_id": p.criterion_id,
                "verdict": p.verdict,
                "attestation_tier": p.attestation_tier,
                "verified_vc_digests": list(p.verified_vc_digests),
            }
            for p in proofs
        ],
    }
    digest = hashlib.sha256(canonicalize_jcs(digest_payload).encode("utf-8")).hexdigest()
    return A2ACapabilityPresentation(
        protocol=A2A_HANDSHAKE_PROTOCOL,
        inquiry_id=inquiry.inquiry_id,
        challenge_nonce=inquiry.challenge_nonce,
        candidate_agent_id=agent_urn,
        decision=decision,
        reason_code=reason_code,
        selected_slot_role=slot_role,
        deterministic_score=score,
        requirement_proofs=proofs,
        verified_credentials_used=vc_count,
        red_flag_codes=flag_codes,
        contacts_withheld=True,
        human_escalation_prompt=escalation,
        presentation_digest_sha256=digest,
    )


def release_a2a_contacts_with_consent(
    presentation: A2ACapabilityPresentation,
    commitment: A2AEmployerCommitment,
    profile: CandidateProfile,
    *,
    policy: ApplicationPolicy,
    authority: MandateAuthority,
    consume_nonce: Any,
    approval_mandate: ApprovalMandate | None = None,
    policy_envelope: PolicyEnvelopeMandate | None = None,
    envelope_revoked: bool = False,
    envelope_used_total: int = 0,
    envelope_used_daily: int = 0,
    allowed_channels: Collection[str] = ("email",),
    now: datetime | None = None,
) -> A2AContactReleaseReceipt:
    """Раскрывает выбранные каналы связи ТОЛЬКО при взаимном обязательстве и проверенном мандате."""
    ref = now or utc_now()
    if presentation.decision is not A2ADecision.QUALIFIED_ZERO_PII:
        raise MandateError("A2A_NOT_QUALIFIED", "Контакты не могут быть раскрыты для неподтверждённой карточки")
    if (
        commitment.inquiry_id != presentation.inquiry_id
        or commitment.challenge_nonce != presentation.challenge_nonce
    ):
        raise MandateError("A2A_CHALLENGE_MISMATCH", "Несовпадение inquiry_id или challenge_nonce")
    if commitment.intent != "INTERVIEW_INVITE":
        raise MandateError("A2A_INTENT_REQUIRED", "Требуется подтверждённое приглашение INTERVIEW_INVITE")

    # An offline exchange-rate estimate is insufficient to release contacts.
    if not isinstance(commitment.currency, str) or commitment.currency.strip().upper() not in {"RUR", "RUB"}:
        raise MandateError("A2A_RUB_COMMITMENT_REQUIRED", "Для передачи контактов нужна сумма в рублях")
    committed_net = whole_net_rub(commitment.committed_gross_amount, commitment.currency, gross=commitment.gross)
    if committed_net is None or committed_net < policy.min_salary_rub:
        raise MandateError("A2A_COMMITMENT_BELOW_NET_FLOOR", "Предложенная сумма ниже нетто-порога кандидата")

    channels = sorted(set(allowed_channels) & _ALLOWED_CONTACT_CHANNELS)
    if not channels:
        raise MandateError("A2A_EMPTY_CONTACT_SCOPE", "Не выбран ни один разрешённый канал связи")

    consent_statement = f"a2a-contact-release:{presentation.inquiry_id}:{presentation.presentation_digest_sha256}:{','.join(channels)}"
    slot_id = profile.resume_slots[0].resume_id if profile.resume_slots else "default_slot"

    mandate_to_verify = approval_mandate
    if mandate_to_verify is None:
        if policy_envelope is None:
            raise MandateError("A2A_CONSENT_MANDATE_REQUIRED", "Требуется мандат согласия кандидата")
        if not policy_envelope.allow_auto_contact_release:
            raise MandateError(
                "A2A_AUTO_CONTACT_RELEASE_DISABLED",
                "Раскрытие ПДн запрещено политикой конверта без отдельного подтверждения человека",
            )
        mandate_to_verify = authority.derive_child_mandate(
            policy_envelope,
            profile=profile,
            vacancy_id=f"a2a_{presentation.inquiry_id}",
            resume_id=slot_id,
            cover_letter=consent_statement,
            deterministic_score=presentation.deterministic_score,
            offered_net_rub=committed_net,
            notary_passed=True,
            draft_revision=presentation.presentation_digest_sha256,
            used_total=envelope_used_total,
            used_daily=envelope_used_daily,
            is_revoked=envelope_revoked,
            now=ref,
        )

    authority.verify_and_consume(
        mandate_to_verify,
        consent_statement,
        consume_nonce=consume_nonce,
        draft_revision=presentation.presentation_digest_sha256,
        now=ref,
    )

    released: dict[str, str] = {}
    if "email" in channels and profile.email.strip():
        released["email"] = profile.email.strip()
    if "telegram" in channels and profile.telegram.strip():
        released["telegram"] = profile.telegram.strip()
    if "phone" in channels and profile.phone.strip():
        released["phone"] = profile.phone.strip()
    if not released:
        raise MandateError("A2A_NO_CONTACTS_AVAILABLE", "В профиле отсутствуют запрошенные каналы связи")

    receipt_payload = {
        "inquiry_id": presentation.inquiry_id,
        "mandate_id": mandate_to_verify.mandate_id,
        "channels": sorted(released.keys()),
        "presentation_digest_sha256": presentation.presentation_digest_sha256,
    }
    receipt_digest = hashlib.sha256(canonicalize_jcs(receipt_payload).encode("utf-8")).hexdigest()
    return A2AContactReleaseReceipt(
        inquiry_id=presentation.inquiry_id,
        mandate_id=mandate_to_verify.mandate_id,
        released_channels=released,
        presentation_digest_sha256=presentation.presentation_digest_sha256,
        receipt_digest_sha256=receipt_digest,
    )


def build_cloud_agent_profile(
    platform: str,
    *,
    mcp_url: str = "http://127.0.0.1:8787/mcp",
    inbox_dir: str = "data/private/vacancies",
) -> dict[str, Any]:
    """Строит Zero-Secret манифест автономной работы для облачных VM-агентов (Dots, Muse, Grok Bot)."""
    norm = platform.strip().lower()
    if norm not in SUPPORTED_CLOUD_AGENT_PLATFORMS:
        raise ValueError(f"Неподдерживаемая платформа облачного агента: {platform!r}")

    base = {
        "schemaVersion": "hh-agent-cloud-vm-governance/2027-v1",
        "platform": norm,
        "containsSecret": False,
        "mcp": {
            "endpoint": mcp_url,
            "authEnvVar": "HH_AGENT_MCP_TOKEN",
            "protocolVersion": "2025-11-25",
            "zeroPiiResources": True,
        },
        "intakeContract": {
            "inboxDirectory": inbox_dir,
            "atomicWritePattern": "write *.part -> fsync -> rename to *.html|*.md|*.txt",
            "preFilterCommand": "hh-agent check-vacancy-html --file <page.html>",
            "compactTriageCommand": "hh-agent express --vacancy-file <file> --compact",
            "emergencyPauseSentinel": f"{inbox_dir}/.pause",
        },
        "deterministicSafetyInvariants": {
            "notaryOffEqualsOn": True,
            "epistemicAbstainOnUnknown": True,
            "policyEnvelopeRequiredForHandsOff": True,
            "autoContactReleaseDefault": False,
            "revokeEnvelopeOn": ["PROFILE_LEDGER_CHANGED", "UNCERTAIN", "HTTP_403", "EMPLOYER_TEST_REQUIRED"],
        },
        "workers": [
            {"role": "scout", "allowedMcpTools": list(_ROLE_SCOUT_TOOLS)},
            {"role": "analyst", "allowedMcpTools": list(_ROLE_ANALYST_TOOLS)},
            {"role": "prep_and_audit", "allowedMcpTools": list(_ROLE_PREP_TOOLS)},
        ],
    }
    if norm == "claude-duet":
        base["platformRuntime"] = {
            "orchestrator": "Anthropic Claude Duet Dedicated Cloud Linux VM",
            "proactiveCadence": "scheduled_polling_baseline_state_diff",
            "morningBriefCommand": "hh-agent a2a-handshake --morning-brief",
            "hitlApprovalBinding": "MandateAuthority + PolicyEnvelopeMandate",
            "quotaConservation": "express_compact_and_zero_token_inbox_prefilter",
        }
    elif norm == "xai-grok-bot":
        base["platformRuntime"] = {
            "orchestrator": "Grok Bot Multi-Agent Cloud VM",
            "skillDiscovery": ".agents/skills/hh-agent/SKILL.md",
            "privacyModeZdr": True,
            "enforceAllowedToolsPerTeammate": True,
        }
    elif norm == "openai-dots":
        base["platformRuntime"] = {
            "orchestrator": "OpenAI Dots Dedicated Linux Computer",
            "backgroundPersistence": "multi_day_async_vm",
            "tokenBudgetGuard": "express_compact_76_88_pct_utf8_reduction",
        }
    elif norm == "meta-muse":
        base["platformRuntime"] = {
            "orchestrator": "Meta Muse Secure VM + Sentinel",
            "sentinelEscalationTriggers": [
                "PAUSED_HUMAN_ACTION",
                "PAUSED_CANDIDATE_ACTION",
                "A2A_CONSENT_MANDATE_REQUIRED",
                "UNCERTAIN",
            ],
            "messengerDigestMode": "exception_only",
        }
    else:
        base["platformRuntime"] = {
            "orchestrator": "Self-Hosted Caddy HTTPS VPS MCP Node",
            "tlsRequired": True,
        }
    return base


class A2ASalaryProbeGuard:
    """Лимит отказов на один employer_id в пределах времени жизни этого экземпляра."""

    def __init__(self, *, max_failed_probes: int = 2) -> None:
        if max_failed_probes < 1:
            raise ValueError("max_failed_probes должен быть >= 1")
        self.max_failed_probes = max_failed_probes
        self._failed_by_employer: dict[str, int] = {}

    def is_locked(self, employer_id: str) -> bool:
        key = employer_id.strip().lower()
        return self._failed_by_employer.get(key, 0) >= self.max_failed_probes

    def record_outcome(self, employer_id: str, *, zopa_exists: bool) -> bool:
        """Возвращает True, если после текущего ответа включилась блокировка оракула."""
        key = employer_id.strip().lower()
        if not key:
            return False
        if not zopa_exists:
            self._failed_by_employer[key] = self._failed_by_employer.get(key, 0) + 1
        return self.is_locked(key)


def evaluate_bilateral_zopa(
    *,
    candidate_min_net_rub: int,
    employer_from_amount: int | None,
    employer_to_amount: int | None,
    currency: str = "RUR",
    gross: bool = True,
    probe_guard: A2ASalaryProbeGuard | None = None,
    employer_id: str = "",
) -> dict[str, Any]:
    """Локальная оценка в целых рублях. По сумме сделки можно судить о минимуме кандидата."""
    def no_settlement(status: str, exists: bool | None = None) -> dict[str, Any]:
        return {
            "status": status,
            "zopaExists": exists,
            "settlementNetRub": None,
            "candidateFloorDisclosed": False,
            "localOnly": True,
        }

    if probe_guard is not None:
        if not employer_id.strip():
            return no_settlement("EMPLOYER_ID_REQUIRED")
        if probe_guard.is_locked(employer_id):
            return no_settlement("A2A_SALARY_ORACLE_LOCKED")

    if type(candidate_min_net_rub) is not int or candidate_min_net_rub < 0:
        return no_settlement("INVALID_CANDIDATE_FLOOR")
    if employer_from_amount is None and employer_to_amount is None:
        return no_settlement("EMPLOYER_RANGE_UNSPECIFIED")
    if employer_from_amount is None or employer_to_amount is None:
        return no_settlement("EMPLOYER_RANGE_INCOMPLETE")

    low = whole_net_rub(employer_from_amount, currency, gross=gross)
    high = whole_net_rub(employer_to_amount, currency, gross=gross)
    if low is None or high is None or low <= 0 or employer_from_amount > employer_to_amount:
        return no_settlement("UNSUPPORTED_OR_INVALID_RANGE")

    if high < candidate_min_net_rub:
        if probe_guard and probe_guard.record_outcome(employer_id, zopa_exists=False):
            return no_settlement("A2A_SALARY_ORACLE_LOCKED")
        return no_settlement("NO_ZOPA_BELOW_CANDIDATE_FLOOR", False)

    # The product (s - minimum) * (high - s) peaks at the midpoint.
    # Of two equal integer optima, choose the one favourable to the candidate.
    midpoint = (candidate_min_net_rub + high + 1) // 2
    return {
        "status": "ZOPA_NASH_SETTLED",
        "zopaExists": True,
        "settlementNetRub": max(low, midpoint),
        "employerBandNetRub": [low, high],
        "candidateProtectedByEmployerFloor": low > midpoint,
        "candidateFloorDisclosed": False,
        "isFxEstimate": currency.strip().upper() not in {"RUB", "RUR"},
        "localOnly": True,
    }


def build_agent_morning_brief(
    presentations: Sequence[A2ACapabilityPresentation],
    *,
    previous_known_digests: Collection[str] = (),
) -> dict[str, Any]:
    """Строит Zero-PII сводку `Morning Brief` с baseline-diff для проактивных агентов (Claude Duet, Dots, Muse)."""
    seen = set(previous_known_digests)
    deltas = [p for p in presentations if p.presentation_digest_sha256 not in seen]

    qualified: list[dict[str, Any]] = []
    needs_human: list[dict[str, Any]] = []
    declined_counts: dict[str, int] = {}

    for item in deltas:
        if item.decision is A2ADecision.QUALIFIED_ZERO_PII:
            qualified.append(
                {
                    "inquiry_id": item.inquiry_id,
                    "selected_slot_role": item.selected_slot_role,
                    "deterministic_score": item.deterministic_score,
                    "verified_credentials_used": item.verified_credentials_used,
                    "presentation_digest_sha256": item.presentation_digest_sha256,
                }
            )
        elif item.decision is A2ADecision.PAUSED_CANDIDATE_ACTION:
            needs_human.append(
                {
                    "inquiry_id": item.inquiry_id,
                    "reason_code": item.reason_code,
                    "prompt": item.human_escalation_prompt,
                    "presentation_digest_sha256": item.presentation_digest_sha256,
                }
            )
        else:
            declined_counts[item.reason_code] = declined_counts.get(item.reason_code, 0) + 1

    qualified.sort(key=lambda x: float(x["deterministic_score"] or 0.0), reverse=True)
    return {
        "schemaVersion": "hh-agent-morning-brief/2027-v1",
        "zeroPii": True,
        "totalEvaluated": len(presentations),
        "unchangedSkippedByDiff": len(presentations) - len(deltas),
        "newDeltaCount": len(deltas),
        "qualifiedReadyCount": len(qualified),
        "humanActionRequiredCount": len(needs_human),
        "qualifiedTop": qualified,
        "humanActionItems": needs_human,
        "declinedByReason": declined_counts,
        "currentStateDigests": sorted(p.presentation_digest_sha256 for p in presentations),
    }
