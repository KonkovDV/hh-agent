"""Тесты Personal Career OS, облачных агентов (Claude Duet, Dots, Muse, Grok Bot), W3C VC Ed25519-JCS и A2A."""

from __future__ import annotations

import dataclasses
import json
import secrets
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from hh_agent.application.a2a_protocol import (
    A2ADecision,
    A2AEmployerCommitment,
    A2ASalaryProbeGuard,
    A2AVacancyInquiry,
    build_cloud_agent_profile,
    evaluate_a2a_inquiry,
    evaluate_bilateral_zopa,
    inquiry_from_dict,
    release_a2a_contacts_with_consent,
)
from hh_agent.application.career_os import (
    CareerLifecycleMode,
    compute_spence_signal_index,
    evaluate_personal_career_os,
)
from hh_agent.application.filters import Tier0Filter
from hh_agent.domain.errors import MandateError
from hh_agent.domain.models import ApplicationPolicy, VerificationLevel
from hh_agent.infrastructure.loaders import load_candidate_profile, load_json, vacancy_from_dict
from hh_agent.interfaces import cli
from hh_agent.interfaces.protocol_2027 import (
    build_a2a_agent_card,
    build_signed_vc_claim_bundle,
    build_vc_claim_bundle,
    verify_vc_claim_bundle,
)
from hh_agent.safety.mandate_outbox import (
    MandateAuthority,
    compute_profile_ledger_sha256,
)
from hh_agent.safety.vc_eddsa_jcs import (
    TrustedIssuer,
    TrustedIssuerRegistry,
    did_key_to_public_key,
    ed25519_public_key_from_seed,
    ed25519_sign,
    ed25519_verify,
    public_key_to_did_key,
    verify_vc_eddsa_jcs_2022,
)

FIXED_NOW = datetime(2026, 12, 29, 12, 0, tzinfo=UTC)


def test_rfc8032_ed25519_official_vectors_and_malleability_guards() -> None:
    # Официальный вектор RFC 8032 Section 7.1 TEST 1 (пустое сообщение)
    seed1 = bytes.fromhex("9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60")
    expected_pub1 = bytes.fromhex("d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a")
    expected_sig1 = bytes.fromhex(
        "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e06522490155"
        "5fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b"
    )
    pub1 = ed25519_public_key_from_seed(seed1)
    assert pub1 == expected_pub1
    sig1 = ed25519_sign(seed1, b"")
    assert sig1 == expected_sig1
    assert ed25519_verify(pub1, b"", sig1) is True
    assert ed25519_verify(pub1, b"tampered", sig1) is False

    # Официальный вектор RFC 8032 Section 7.1 TEST 2 (1 байт 0x72)
    seed2 = bytes.fromhex("4ccd089b28ff96da9db6c346ec114e0f5b8a319f35aba624da8cf6ed4fb8a6fb")
    expected_pub2 = bytes.fromhex("3d4017c3e843895a92b70aa74d1b7ebc9c982ccf2ec4968cc0cd55f12af4660c")
    expected_sig2 = bytes.fromhex(
        "92a009a9f0d4cab8720e820b5f642540a2b27b5416503f8fb3762223ebdb69da"
        "085ac1e43e15996e458f3613d0f11d8c387b2eaeb4302aeeb00d291612bb0c00"
    )
    assert ed25519_public_key_from_seed(seed2) == expected_pub2
    assert ed25519_sign(seed2, b"\x72") == expected_sig2
    assert ed25519_verify(expected_pub2, b"\x72", expected_sig2) is True

    # Проверка round-trip did:key:z6Mk...
    did = public_key_to_did_key(pub1)
    assert did.startswith("did:key:z6Mk")
    assert did_key_to_public_key(did) == pub1

    # Отклонение публичного ключа малого порядка (нейтральная точка y=1, x=0)
    neutral_pub = (1).to_bytes(32, "little")
    assert ed25519_verify(neutral_pub, b"", sig1) is False

    # Отклонение пластичной подписи S + L >= L
    l_order = (1 << 252) + 27742317777372353535851937790883648493
    s_orig = int.from_bytes(sig1[32:], "little")
    malleable_s = (s_orig + l_order).to_bytes(32, "little")
    assert ed25519_verify(pub1, b"", sig1[:32] + malleable_s) is False


def test_w3c_vc_eddsa_jcs_2022_trusted_issuer_revocation_and_self_sign_rejection() -> None:
    profile = load_candidate_profile("data/fixtures/candidate_profile.example.json")
    issuer_seed = bytes(range(1, 33))
    issuer_pub = ed25519_public_key_from_seed(issuer_seed)
    issuer_did = public_key_to_did_key(issuer_pub)

    registry = TrustedIssuerRegistry(
        [
            TrustedIssuer(
                issuer_did=issuer_did,
                display_name="Accredited Assessment Issuer",
                public_key_32=issuer_pub,
                allowed_levels=frozenset(
                    {
                        VerificationLevel.ETK_VERIFIED,
                        VerificationLevel.GOSUSLUGI_SKILL,
                        VerificationLevel.HH_TEST,
                        VerificationLevel.GITHUB_PUBLIC,
                    }
                ),
            )
        ]
    )

    signed_bundle = build_signed_vc_claim_bundle(
        profile,
        issuer_seed,
        valid_from=FIXED_NOW - timedelta(days=1),
        valid_until=FIXED_NOW + timedelta(days=90),
    )
    assert signed_bundle["status"] == "signed_eddsa_jcs_2022"
    assert signed_bundle["credentialCount"] > 0

    # Zero-PII в подписанном пакете
    serialized = json.dumps(signed_bundle, ensure_ascii=False)
    for secret_pii in (profile.full_name, profile.email, profile.phone, profile.telegram):
        assert secret_pii not in serialized

    verified = verify_vc_claim_bundle(signed_bundle, trusted_issuers=registry, now=FIXED_NOW)
    assert verified["allValid"] is True

    # Неподписанный локальный черновик остаётся unsigned_local_mvp и отвергается верификатором
    unsigned_bundle = build_vc_claim_bundle(profile)
    unsigned_check = verify_vc_claim_bundle(unsigned_bundle, trusted_issuers=registry, now=FIXED_NOW)
    assert unsigned_check["allValid"] is False
    assert unsigned_check["results"][0]["reasonCode"] == "UNSIGNED_PLACEHOLDER"

    # Самоподписанная аттестация неизвестным ключом кандидата отвергается (UNTRUSTED_ISSUER)
    rogue_seed = bytes(range(33, 65))
    rogue_bundle = build_signed_vc_claim_bundle(profile, rogue_seed, valid_from=FIXED_NOW - timedelta(hours=1))
    rogue_check = verify_vc_claim_bundle(rogue_bundle, trusted_issuers=registry, now=FIXED_NOW)
    assert rogue_check["allValid"] is False
    assert rogue_check["results"][0]["reasonCode"] == "UNTRUSTED_ISSUER"

    # Подделка поля после подписи ломает JCS-подпись
    tampered_cred = json.loads(json.dumps(signed_bundle["credentials"][0]))
    tampered_cred["credentialSubject"]["skills"].append("QuantumTeleportation")
    tampered_res = verify_vc_eddsa_jcs_2022(tampered_cred, trusted_issuers=registry, now=FIXED_NOW)
    assert tampered_res.valid is False
    assert tampered_res.reason_code == "INVALID_PROOF_SIGNATURE"

    # Отзыв сертификата блокирует проверку
    revoked_id = signed_bundle["credentials"][0]["id"]
    rev_res = verify_vc_eddsa_jcs_2022(
        signed_bundle["credentials"][0],
        trusted_issuers=registry,
        revoked_ids={revoked_id},
        now=FIXED_NOW,
    )
    assert rev_res.valid is False
    assert rev_res.reason_code == "CREDENTIAL_REVOKED"

    # A2A Agent Card переключает supportsW3CVerifiableClaims=True ТОЛЬКО при валидных VC
    default_card = build_a2a_agent_card(profile)
    assert default_card["capabilities"]["supportsW3CVerifiableClaims"] is False
    verified_card = build_a2a_agent_card(
        profile,
        signed_credentials=signed_bundle["credentials"],
        trusted_issuers=registry,
        now=FIXED_NOW,
    )
    assert verified_card["capabilities"]["supportsW3CVerifiableClaims"] is True
    assert verified_card["capabilities"]["a2aHandshake"]["verifiedCredentialCount"] == signed_bundle["credentialCount"]


def test_policy_envelope_mandate_for_cloud_agents_revokes_on_ledger_drift_and_unknown() -> None:
    profile = load_candidate_profile("data/fixtures/candidate_profile.example.json")
    auth = MandateAuthority(secrets.token_bytes(32))
    slot_id = profile.resume_slots[0].resume_id

    env = auth.issue_policy_envelope(
        profile,
        agent_platform="claude-duet",
        allowed_resume_ids=(slot_id,),
        min_deterministic_score=80.0,
        min_net_salary_rub=180_000,
        max_total_dispatches=5,
        max_daily_dispatches=2,
        ttl_hours=72,
        now=FIXED_NOW,
    )
    assert env.profile_ledger_sha256 == compute_profile_ledger_sha256(profile)

    child = auth.derive_child_mandate(
        env,
        profile=profile,
        vacancy_id="vac_01",
        resume_id=slot_id,
        cover_letter="Проверенное письмо по фактам",
        deterministic_score=86.5,
        offered_net_rub=210_000,
        notary_passed=True,
        draft_revision="rev_1",
        used_total=0,
        used_daily=0,
        now=FIXED_NOW + timedelta(hours=2),
    )
    consumed: set[str] = set()
    auth.verify_and_consume(
        child,
        "Проверенное письмо по фактам",
        consume_nonce=lambda n: False if n in consumed else (consumed.add(n) or True),
        draft_revision="rev_1",
        now=FIXED_NOW + timedelta(hours=2, minutes=5),
    )

    # Эпистемическая неопределённость (score=None / Kleene UNKNOWN) обязана блокировать автовыпуск
    with pytest.raises(MandateError) as exc_unk:
        auth.derive_child_mandate(
            env,
            profile=profile,
            vacancy_id="vac_02",
            resume_id=slot_id,
            cover_letter="Текст",
            deterministic_score=None,
            offered_net_rub=220_000,
            notary_passed=True,
            now=FIXED_NOW + timedelta(hours=2),
        )
    assert exc_unk.value.code == "ENVELOPE_ABSTAIN_UNKNOWN"

    # Исчерпание суточной квоты блокирует выпуск
    with pytest.raises(MandateError) as exc_q:
        auth.derive_child_mandate(
            env,
            profile=profile,
            vacancy_id="vac_03",
            resume_id=slot_id,
            cover_letter="Текст",
            deterministic_score=90.0,
            offered_net_rub=220_000,
            notary_passed=True,
            used_daily=2,
            now=FIXED_NOW + timedelta(hours=2),
        )
    assert exc_q.value.code == "ENVELOPE_QUOTA_EXCEEDED"

    # Малейшая правка факта в Master Fact Ledger автоматически инвалидирует конверт
    altered_fact = dataclasses.replace(profile.evidence_facts[0], exact_claim="Изменённое утверждение опыта")
    drifted_profile = dataclasses.replace(
        profile,
        evidence_facts=(altered_fact, *profile.evidence_facts[1:]),
    )
    with pytest.raises(MandateError) as exc_drift:
        auth.derive_child_mandate(
            env,
            profile=drifted_profile,
            vacancy_id="vac_04",
            resume_id=slot_id,
            cover_letter="Текст",
            deterministic_score=92.0,
            offered_net_rub=220_000,
            notary_passed=True,
            now=FIXED_NOW + timedelta(hours=2),
        )
    assert exc_drift.value.code == "LEDGER_FINGERPRINT_MISMATCH"


def test_bilateral_a2a_handshake_zero_pii_and_mutual_consent_contact_escrow() -> None:
    profile = load_candidate_profile("data/fixtures/candidate_profile.example.json")
    policy = dataclasses.replace(ApplicationPolicy(), min_salary_rub=180_000)
    issuer_seed = bytes(range(10, 42))
    issuer_pub = ed25519_public_key_from_seed(issuer_seed)
    issuer_did = public_key_to_did_key(issuer_pub)
    registry = TrustedIssuerRegistry(
        [
            TrustedIssuer(
                issuer_did=issuer_did,
                display_name="Trusted GitHub & Test Verifier",
                public_key_32=issuer_pub,
                allowed_levels=frozenset(
                    {
                        VerificationLevel.ETK_VERIFIED,
                        VerificationLevel.GOSUSLUGI_SKILL,
                        VerificationLevel.HH_TEST,
                        VerificationLevel.GITHUB_PUBLIC,
                    }
                ),
            )
        ]
    )
    vc_bundle = build_signed_vc_claim_bundle(profile, issuer_seed, valid_from=FIXED_NOW - timedelta(days=2))

    inquiry_ok = A2AVacancyInquiry(
        inquiry_id="inq_fintech_2027",
        employer_id="emp_fintech",
        employer_name="Fintech Core",
        role_title="Senior Python Backend Engineer",
        description="Обязательно: Python, PostgreSQL, SQL. Удалённая разработка сервисов.",
        work_format="REMOTE",
        area="Москва",
        challenge_nonce="challenge_nonce_fintech_2027_abcdef",
        key_skills=("Python", "PostgreSQL", "SQL"),
        salary_from=300_000,
        salary_to=380_000,
        currency="RUR",
        gross=True,
    )
    pres = evaluate_a2a_inquiry(
        inquiry_ok,
        profile,
        policy=policy,
        signed_credentials=vc_bundle["credentials"],
        trusted_issuers=registry,
        now=FIXED_NOW,
    )
    assert pres.decision is A2ADecision.QUALIFIED_ZERO_PII
    assert pres.contacts_withheld is True
    assert pres.verified_credentials_used >= 1
    pres_json = json.dumps(pres.to_dict(), ensure_ascii=False)
    for private_field in ("settlementNetRub", "employerBandNetRub", "min_salary_rub", "candidate_min_net_rub"):
        assert private_field not in pres_json
    for pii in (profile.full_name, profile.email, profile.phone, profile.telegram):
        assert pii not in pres_json

    # Запрос с нераспознанным обязательным дипломом (при пустом поле образования) уходит на паузу, а не лжёт
    no_edu_profile = dataclasses.replace(
        profile,
        education="",
        evidence_facts=tuple(f for f in profile.evidence_facts if f.category != "education"),
    )
    inquiry_degree = dataclasses.replace(
        inquiry_ok,
        inquiry_id="inq_degree_gap",
        description="Обязательно: высшее образование и Python.",
    )
    pres_gap = evaluate_a2a_inquiry(inquiry_degree, no_edu_profile, policy=policy, now=FIXED_NOW)
    assert pres_gap.decision is A2ADecision.PAUSED_CANDIDATE_ACTION

    # Эскроу контактов: конверт с allow_auto_contact_release=False обязан запретить автовыдачу ПДн
    auth = MandateAuthority(secrets.token_bytes(32))
    env_no_pii = auth.issue_policy_envelope(
        profile,
        agent_platform="openai-dots",
        min_deterministic_score=70.0,
        min_net_salary_rub=180_000,
        allow_auto_contact_release=False,
        now=FIXED_NOW,
    )
    commitment = A2AEmployerCommitment(
        inquiry_id=pres.inquiry_id,
        challenge_nonce=pres.challenge_nonce,
        intent="INTERVIEW_INVITE",
        committed_gross_amount=320_000,
        currency="RUR",
        gross=True,
    )
    used_nonces: set[str] = set()
    consume = lambda n: False if n in used_nonces else (used_nonces.add(n) or True)  # noqa: E731

    with pytest.raises(MandateError) as exc_auto:
        release_a2a_contacts_with_consent(
            pres,
            commitment,
            profile,
            policy=policy,
            authority=auth,
            consume_nonce=consume,
            policy_envelope=env_no_pii,
            allowed_channels=("email",),
            now=FIXED_NOW,
        )
    assert exc_auto.value.code == "A2A_AUTO_CONTACT_RELEASE_DISABLED"

    # С явным человеческим ApprovalMandate раскрывается ровно запрошенный канал email (без телефона!)
    consent_stmt = f"a2a-contact-release:{pres.inquiry_id}:{pres.presentation_digest_sha256}:email"
    explicit_mandate = auth.issue(
        vacancy_id=f"a2a_{pres.inquiry_id}",
        resume_id=profile.resume_slots[0].resume_id,
        cover_letter=consent_stmt,
        draft_revision=pres.presentation_digest_sha256,
        now=FIXED_NOW,
    )
    for amount, gross, currency, reason in (
        (179_999, False, "RUR", "A2A_COMMITMENT_BELOW_NET_FLOOR"),
        (207_058, True, "RUB", "A2A_COMMITMENT_BELOW_NET_FLOOR"),
        (8_000, False, "USD", "A2A_RUB_COMMITMENT_REQUIRED"),
    ):
        below = dataclasses.replace(commitment, committed_gross_amount=amount, gross=gross, currency=currency)
        with pytest.raises(MandateError) as rejected:
            release_a2a_contacts_with_consent(
                pres, below, profile, policy=policy, authority=auth, consume_nonce=consume,
                approval_mandate=explicit_mandate, allowed_channels=("email",), now=FIXED_NOW,
            )
        assert rejected.value.code == reason
        assert not used_nonces
    commitment = dataclasses.replace(commitment, committed_gross_amount=180_000, gross=False)
    receipt = release_a2a_contacts_with_consent(
        pres,
        commitment,
        profile,
        policy=policy,
        authority=auth,
        consume_nonce=consume,
        approval_mandate=explicit_mandate,
        allowed_channels=("email",),
        now=FIXED_NOW,
    )
    assert receipt.released_channels == {"email": profile.email}
    assert "phone" not in receipt.released_channels

    # Повторное использование того же мандата блокируется (NONCE_REPLAYED)
    with pytest.raises(MandateError) as exc_rep:
        release_a2a_contacts_with_consent(
            pres,
            commitment,
            profile,
            policy=policy,
            authority=auth,
            consume_nonce=consume,
            approval_mandate=explicit_mandate,
            allowed_channels=("email",),
            now=FIXED_NOW,
        )
    assert exc_rep.value.code == "NONCE_REPLAYED"


def test_personal_career_os_modes_cloud_profiles_morning_brief_and_cli(
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    profile = load_candidate_profile("data/fixtures/candidate_profile.example.json")
    vacs = [vacancy_from_dict(v) for v in load_json("data/fixtures/sample_vacancies_osint.json")]

    # Проверяем все 4 облачные платформы: Claude Duet, OpenAI Dots, Meta Muse, xAI Grok Bot
    for platform in ("claude-duet", "openai-dots", "meta-muse", "xai-grok-bot"):
        cfg = build_cloud_agent_profile(platform, mcp_url="https://hh.example.test/mcp")
        assert cfg["containsSecret"] is False
        all_worker_tools = [t for w in cfg["workers"] for t in w["allowedMcpTools"]]
        assert len(all_worker_tools) == 28
        assert len(set(all_worker_tools)) == 28

    # Режим PASSIVE_RADAR (работающий специалист): 0 исходящих откликов и порог +25% net RUB
    passive = evaluate_personal_career_os(
        profile,
        vacs,
        mode=CareerLifecycleMode.PASSIVE_RADAR,
        current_net_salary_rub=240_000,
        now=FIXED_NOW,
    )
    assert passive["zeroPii"] is True
    assert passive["lifecyclePosture"]["outboundDailyCap"] == 0
    assert passive["lifecyclePosture"]["effectiveMinNetRub"] == 300_000
    assert passive["lifecyclePosture"]["stealthEmployerProtection"] is True

    # Baseline state diff (паттерн Claude Duet Morning Brief): повторный запуск пропускает неизменившиеся карточки
    first_digests = passive["agenticOperations"]["morningBrief"]["currentStateDigests"]
    second = evaluate_personal_career_os(
        profile,
        vacs,
        mode=CareerLifecycleMode.PASSIVE_RADAR,
        current_net_salary_rub=240_000,
        previous_known_digests=first_digests,
        now=FIXED_NOW,
    )
    assert second["agenticOperations"]["morningBrief"]["newDeltaCount"] == 0
    assert second["agenticOperations"]["morningBrief"]["unchangedSkippedByDiff"] == len(vacs)

    # Проверка CLI команд career-os, cloud-agent-config и a2a-handshake
    assert cli.main(["cloud-agent-config", "--platform", "claude-duet"]) == 0
    out_duet = json.loads(capsys.readouterr().out)
    assert out_duet["platform"] == "claude-duet"
    assert out_duet["platformRuntime"]["proactiveCadence"] == "scheduled_polling_baseline_state_diff"

    assert cli.main(["career-os", "--mode", "selective_upgrade", "--current-net-rub", "200000"]) == 0
    out_cos = json.loads(capsys.readouterr().out)
    assert out_cos["lifecyclePosture"]["mode"] == "selective_upgrade"
    assert out_cos["lifecyclePosture"]["effectiveMinNetRub"] == 230_000

    inq_file = tmp_path / "inquiry.json"
    inq_file.write_text(
        json.dumps(
            {
                "inquiry_id": "cli_inq_01",
                "employer_name": "Cloud Systems",
                "role_title": "Python Engineer",
                "description": "Python, SQL, PostgreSQL",
                "work_format": "REMOTE",
                "salary_from": 260000,
                "salary_to": 320000,
                "challenge_nonce": "cli_nonce_2027_abcdef1234",
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    assert cli.main(["a2a-handshake", "--inquiry-file", str(inq_file)]) == 0
    out_a2a = json.loads(capsys.readouterr().out)
    assert out_a2a["inquiry_id"] == "cli_inq_01"
    assert out_a2a["contacts_withheld"] is True


def test_salary_decisions_use_whole_rubles_before_display_rounding() -> None:
    profile = load_candidate_profile("data/fixtures/candidate_profile.example.json")
    query = A2AVacancyInquiry(
        inquiry_id="salary", employer_id="lab", employer_name="Lab", role_title="Python Developer",
        description="Python, PostgreSQL", work_format="remote", area="Москва",
        challenge_nonce="salary_comparison_nonce", salary_from=160_000, salary_to=207_058, gross=True,
    )
    for cap, floor, passed in ((207_058, 180_000, False), (207_059, 180_000, True), (207_061, 180_001, True)):
        policy = ApplicationPolicy(min_salary_rub=floor)
        inquiry = dataclasses.replace(query, salary_to=cap)
        assert Tier0Filter(policy).evaluate(inquiry.to_vacancy(now=FIXED_NOW), profile).passed is passed
        report = evaluate_a2a_inquiry(inquiry, profile, policy=policy, now=FIXED_NOW)
        assert (report.reason_code == "NET_SALARY_BELOW_FLOOR") is not passed
    for lo, hi in ((170_000, None), (300_000, 250_000)):
        report = evaluate_a2a_inquiry(
            dataclasses.replace(query, salary_from=lo, salary_to=hi), profile,
            policy=ApplicationPolicy(min_salary_rub=180_000), now=FIXED_NOW,
        )
        assert report.decision is A2ADecision.PAUSED_CANDIDATE_ACTION
        assert report.contacts_withheld and not report.requirement_proofs
    for malformed in ({"salary_to": True}, {"gross": "false"}, {"salary_from": 0}, {"salary_to": 150_000.9}):
        with pytest.raises(ValueError):
            inquiry_from_dict(malformed)


def test_integer_nash_matches_exhaustive_search_on_short_bands() -> None:
    for floor in range(199_998, 200_024):
        for lo in range(200_001, 200_009):
            for hi in (lo, lo + 1, lo + 12, 200_049):
                result = evaluate_bilateral_zopa(
                    candidate_min_net_rub=floor, employer_from_amount=lo, employer_to_amount=hi, gross=False,
                )
                feasible = range(max(lo, floor), hi + 1)
                optimum = max(feasible, key=lambda s: ((s - floor) * (hi - s), s), default=None)
                assert result["settlementNetRub"] == optimum
                assert result["zopaExists"] is bool(feasible)
                assert result["localOnly"]


def test_incomplete_salary_information_cannot_settle_or_exhaust_probes() -> None:
    guard = A2ASalaryProbeGuard(max_failed_probes=1)
    for lo, hi in ((None, None), (None, 90_000), (90_000, None), (90_002, 90_001), (0, 90_000)):
        result = evaluate_bilateral_zopa(
            candidate_min_net_rub=180_000, employer_from_amount=lo, employer_to_amount=hi,
            gross=False, probe_guard=guard, employer_id="lab",
        )
        assert result["zopaExists"] is None and result["settlementNetRub"] is None
    assert not guard.is_locked("lab")
    anonymous = evaluate_bilateral_zopa(
        candidate_min_net_rub=180_000, employer_from_amount=200_000, employer_to_amount=300_000,
        probe_guard=guard, employer_id="  ",
    )
    assert anonymous["status"] == "EMPLOYER_ID_REQUIRED"
    foreign = evaluate_bilateral_zopa(
        candidate_min_net_rub=180_000, employer_from_amount=1_000_000, employer_to_amount=1_100_000,
        currency="KZT", gross=False,
    )
    assert foreign["isFxEstimate"] and foreign["employerBandNetRub"] == [190_000, 209_000]


def test_spence_signal_index_and_bilateral_nash_zopa_anti_probing() -> None:
    profile = load_candidate_profile("data/fixtures/candidate_profile.example.json")

    # Индекс Спенса монотонно растёт при добавлении криптографических W3C VC и падает от голословных тегов
    low_sig = compute_spence_signal_index(profile, strong_car_ratio=0.1, verified_vc_count=0, unbacked_tags_count=6)
    high_sig = compute_spence_signal_index(
        profile,
        strong_car_ratio=0.9,
        verified_vc_count=len(profile.evidence_facts),
        unbacked_tags_count=0,
    )
    assert high_sig["spenceSignalIndex"] > low_sig["spenceSignalIndex"]
    assert high_sig["imitationResistance"] == "high"

    # Торг Нэша: защита кандидата от занижения, когда вилка компании уже выше его минимума
    generous = evaluate_bilateral_zopa(
        candidate_min_net_rub=220_000,
        employer_from_amount=300_000,
        employer_to_amount=360_000,
        currency="RUR",
        gross=False,
    )
    assert generous["zopaExists"] is True
    assert generous["settlementNetRub"] == 300_000
    assert generous["candidateProtectedByEmployerFloor"] is True
    assert generous["candidateFloorDisclosed"] is False

    # Симметричный оптимум Нэша при частичном пересечении: (240k + 320k) / 2 = 280k net
    overlap = evaluate_bilateral_zopa(
        candidate_min_net_rub=240_000,
        employer_from_amount=200_000,
        employer_to_amount=320_000,
        currency="RUR",
        gross=False,
    )
    assert overlap["zopaExists"] is True
    assert overlap["settlementNetRub"] == 280_000

    # Защита от бинарного зондирования дна зарплаты ботом одного и того же работодателя
    guard = A2ASalaryProbeGuard(max_failed_probes=2)
    p1 = evaluate_bilateral_zopa(
        candidate_min_net_rub=250_000,
        employer_from_amount=180_000,
        employer_to_amount=190_000,
        gross=False,
        probe_guard=guard,
        employer_id="emp_prober",
    )
    assert p1["status"] == "NO_ZOPA_BELOW_CANDIDATE_FLOOR"
    p2 = evaluate_bilateral_zopa(
        candidate_min_net_rub=250_000,
        employer_from_amount=200_000,
        employer_to_amount=210_000,
        gross=False,
        probe_guard=guard,
        employer_id="emp_prober",
    )
    assert p2["status"] == "A2A_SALARY_ORACLE_LOCKED"
    # Даже высокий третий запрос от заблокированного оракула отвергается до сброса сессии
    p3 = evaluate_bilateral_zopa(
        candidate_min_net_rub=250_000,
        employer_from_amount=400_000,
        employer_to_amount=500_000,
        gross=False,
        probe_guard=guard,
        employer_id="emp_prober",
    )
    assert p3["status"] == "A2A_SALARY_ORACLE_LOCKED"
