"""Тесты пакета готовности v1.17.0: credentials_import, check_api_pivot и агентная таксономия."""

from __future__ import annotations

import importlib.util
import json
import sys
from dataclasses import replace
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest

from hh_agent.application.skill_graph import (
    AGENTIC_SKILL_DEMAND_WEIGHTS,
    SKILL_IMPLIES,
    analyze_career_gap,
    build_candidate_skill_trust,
    score_directed_skill_coverage,
)
from hh_agent.domain.models import (
    CandidateProfile,
    EvidenceFact,
    ExperienceVariant,
    ResumeSlot,
    Vacancy,
    VerificationLevel,
    VerifiedSkill,
)
from hh_agent.infrastructure.credentials_import import (
    import_credentials_to_profile,
    resolve_credential_level,
)
from hh_agent.infrastructure.loaders import load_candidate_profile
from hh_agent.infrastructure.profile_history import save_profile_json
from hh_agent.interfaces.cli import main as cli_main
from hh_agent.safety.vc_eddsa_jcs import (
    TrustedIssuer,
    TrustedIssuerRegistry,
    ed25519_public_key_from_seed,
    public_key_to_did_key,
    sign_vc_eddsa_jcs_2022,
)

ROOT = Path(__file__).resolve().parents[1]


def _load_script(name: str) -> Any:
    path = ROOT / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"repo_v1170_{name}", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def _sample_profile(now: datetime) -> CandidateProfile:
    return CandidateProfile(
        candidate_id="cand_v1170",
        full_name="Тест Кандидат",
        email="cand@example.org",
        phone="+70000000000",
        telegram="@cand_v1170",
        city="Москва",
        metro="",
        education="Высшее",
        total_years_experience=4.0,
        gosuslugi_verified=False,
        verified_skills=(VerifiedSkill("Python", VerificationLevel.GITHUB_PUBLIC),),
        experience_variants=(
            ExperienceVariant("exp_1", "Учебная Фирма", "Backend Dev", "v1", "2022-01"),
        ),
        resume_slots=(
            ResumeSlot(
                "slot_1",
                "Python Developer",
                "Разработчик",
                True,
                ("exp_1",),
                ("Python", "FastAPI"),
                "remote",
                220_000,
                now,
            ),
        ),
        evidence_facts=(
            EvidenceFact(
                "f_py",
                "exp_1",
                "backend",
                "Разработал API на Python и FastAPI.",
                "Автор",
                ("Python", "FastAPI"),
                4.0,
                VerificationLevel.SELF_DECLARED,
            ),
        ),
    )


def test_credentials_import_aliases_w3c_vc_and_cli_roundtrip(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    now = datetime(2027, 1, 10, 12, 0, tzinfo=UTC)
    assert resolve_credential_level("gosuslugi_etk") is VerificationLevel.ETK_VERIFIED
    assert resolve_credential_level("hh_certified") is VerificationLevel.HH_TEST
    assert resolve_credential_level("gosuslugi_skill") is VerificationLevel.GOSUSLUGI_SKILL
    with pytest.raises(ValueError, match="CREDENTIAL_SOURCE_SELF_DECLARED_FORBIDDEN"):
        resolve_credential_level("self_declared")
    with pytest.raises(ValueError, match="UNSUPPORTED_CREDENTIAL_SOURCE"):
        resolve_credential_level("random_blog")

    profile = _sample_profile(now)
    creds_json = tmp_path / "creds.json"
    creds_json.write_text(
        json.dumps(
            {
                "credentials": [
                    {"source": "gosuslugi_etk", "skills": ["Python"], "fact_id": "f_py"},
                    {"source": "hh_certified", "skills": ["FastAPI", "PostgreSQL"]},
                    {"source": "self_declared", "skills": ["FakeSkill"]},
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    updated, rep = import_credentials_to_profile(
        profile,
        creds_json,
        upgrade_matching_facts=True,
        now=now,
    )
    assert rep.imported_records == 2
    assert rep.rejected_count == 1
    assert rep.cryptographically_verified_count == 0
    assert rep.local_declared_count == 2
    assert rep.gosuslugi_verified is True
    assert rep.facts_upgraded_count == 1
    assert "Python" in rep.upgraded_skills
    assert "FastAPI" in rep.added_skills
    assert "PostgreSQL" in rep.added_skills
    assert "FakeSkill" not in {vs.skill for vs in updated.verified_skills}
    by_skill = {vs.skill: vs.source for vs in updated.verified_skills}
    assert by_skill["Python"] is VerificationLevel.ETK_VERIFIED
    assert by_skill["FastAPI"] is VerificationLevel.HH_TEST
    assert updated.evidence_facts[0].verification_status is VerificationLevel.ETK_VERIFIED

    # W3C VC 2.0 eddsa-jcs-2022 cryptographic import
    seed = bytes(range(1, 33))
    pub = ed25519_public_key_from_seed(seed)
    did = public_key_to_did_key(pub)
    registry = TrustedIssuerRegistry(
        (
            TrustedIssuer(
                issuer_did=did,
                display_name="Trusted Test Issuer",
                public_key_32=pub,
                allowed_levels=frozenset({VerificationLevel.GOSUSLUGI_SKILL}),
            ),
        )
    )
    unsigned_vc = {
        "@context": ["https://www.w3.org/ns/credentials/v2"],
        "id": "urn:uuid:cred-v1170-1",
        "type": ["VerifiableCredential", "SkillAttestation"],
        "issuer": did,
        "validFrom": "2026-01-01T00:00:00Z",
        "validUntil": "2028-01-01T00:00:00Z",
        "credentialSubject": {
            "id": "urn:hh-agent:cand_v1170",
            "verificationLevel": "gosuslugi_skill",
            "skills": ["Docker"],
        },
    }
    signed_vc = sign_vc_eddsa_jcs_2022(
        unsigned_vc,
        seed_32=seed,
        verification_method=f"{did}#key-1",
        created=datetime(2027, 1, 1, 0, 0, tzinfo=UTC),
    )
    vc_file = tmp_path / "vc.json"
    vc_file.write_text(json.dumps([signed_vc], ensure_ascii=False), encoding="utf-8")

    _, rep_no_reg = import_credentials_to_profile(profile, vc_file, now=now)
    assert rep_no_reg.imported_records == 0
    assert rep_no_reg.rejected_reasons == ("TRUSTED_ISSUER_REGISTRY_REQUIRED",)

    upd_vc, rep_vc = import_credentials_to_profile(profile, vc_file, trusted_issuers=registry, now=now)
    assert rep_vc.cryptographically_verified_count == 1
    assert rep_vc.local_declared_count == 0
    assert any(vs.skill == "Docker" and vs.source is VerificationLevel.GOSUSLUGI_SKILL for vs in upd_vc.verified_skills)

    # CLI preview -> confirm roundtrip with CSV
    prof_path = tmp_path / "profile.json"
    save_profile_json(profile, prof_path, expected_revision=None, keep_snapshot=False)
    creds_csv = tmp_path / "creds.csv"
    creds_csv.write_text("source,skills\nhh_certified,PostgreSQL|Docker\n", encoding="utf-8")

    rc_prev = cli_main(
        ["import-credentials", "--input", str(creds_csv), "--profile", str(prof_path), "--preview", "--now", now.isoformat()]
    )
    assert rc_prev == 0
    prev_out = json.loads(capsys.readouterr().out)
    assert prev_out["preview"] is True
    rev = prev_out["revision"]

    rc_fail = cli_main(["import-credentials", "--input", str(creds_csv), "--profile", str(prof_path), "--now", now.isoformat()])
    assert rc_fail == 1
    _ = capsys.readouterr()

    rc_conf = cli_main(
        ["import-credentials", "--input", str(creds_csv), "--profile", str(prof_path), "--confirm", rev, "--now", now.isoformat()]
    )
    assert rc_conf == 0
    conf_out = json.loads(capsys.readouterr().out)
    assert conf_out["saved"] is True
    reloaded = load_candidate_profile(prof_path)
    assert "PostgreSQL" in {vs.skill for vs in reloaded.verified_skills}


def test_agentic_taxonomy_and_demand_weights_in_career_gap(capsys: pytest.CaptureFixture[str]) -> None:
    now = datetime(2027, 1, 10, 12, 0, tzinfo=UTC)
    assert "mcp" in SKILL_IMPLIES and "llm-agents" in SKILL_IMPLIES["mcp"]
    assert AGENTIC_SKILL_DEMAND_WEIGHTS["mcp"] > 1.0

    profile = _sample_profile(now)
    vac_mcp = Vacancy(
        "v_mcp",
        "e1",
        "Учебная 1",
        "AI Platform Engineer",
        "Москва",
        "remote",
        "Разработчик",
        ("Python", "Model Context Protocol"),
        "Разработка MCP-серверов на Python.",
        now,
    )
    vac_redis = Vacancy(
        "v_redis",
        "e2",
        "Учебная 2",
        "Backend Engineer",
        "Москва",
        "remote",
        "Разработчик",
        ("Python", "Redis"),
        "Разработка сервисов на Python и Redis.",
        now,
    )
    rep_plain = analyze_career_gap(profile, [vac_redis, vac_mcp], use_demand_weights=False)
    assert rep_plain.demand_weights_applied is False
    assert {g.skill for g in rep_plain.ranked_gaps} == {"mcp", "redis"}
    assert all(g.demand_weight == 1.0 for g in rep_plain.ranked_gaps)

    vac_ans = Vacancy("v_ans", "e3", "Учебная 3", "DevOps", "Москва", "remote", "DevOps", ("Python", "Ansible"), "Ansible", now)
    vac_orch = Vacancy("v_orch", "e4", "Учебная 4", "AI Agents", "Москва", "remote", "AI", ("Python", "LangGraph"), "LangGraph", now)
    rep_no_w = analyze_career_gap(profile, [vac_ans, vac_orch], use_demand_weights=False)
    assert rep_no_w.top_unlock_skill == "ansible"
    rep_w = analyze_career_gap(profile, [vac_ans, vac_orch], use_demand_weights=True)
    assert rep_w.demand_weights_applied is True
    assert rep_w.top_unlock_skill == "orchestration"
    assert rep_w.ranked_gaps[0].demand_weight == AGENTIC_SKILL_DEMAND_WEIGHTS["orchestration"]
    assert "эвристические" in rep_w.demand_weights_note.lower()

    mcp_prof = replace(
        profile,
        verified_skills=(VerifiedSkill("Model Context Protocol", VerificationLevel.HH_TEST),),
    )
    trust = build_candidate_skill_trust(mcp_prof)
    assert trust["mcp"] == "verified_badge"
    cov = score_directed_skill_coverage(["ИИ-агенты"], trust)
    assert "llm-agents" in cov.matched_implied

    rc = cli_main(["career-gap", "--demand-weights"])
    assert rc == 0
    cli_out = json.loads(capsys.readouterr().out)
    assert cli_out["demand_weights_applied"] is True


def test_check_api_pivot_script_offline_and_lint_claims(monkeypatch: pytest.MonkeyPatch) -> None:
    pivot_mod = _load_script("check_api_pivot")
    rep = pivot_mod.run_api_pivot_check(live=False, as_of=date(2027, 2, 8))
    assert rep["ok"] is True
    assert rep["live_probe_executed"] is False
    assert rep["offline_channels_ready"] is True
    assert rep["career_feed_smoke_created"] == 1
    assert rep["advisory"]["after_cutoff"] is True

    monkeypatch.setattr(
        pivot_mod.OfficialHHApiClient,
        "health_check",
        lambda self: {"ok": False, "status": "challenge_or_forbidden", "error": "403"},
    )
    rep_live = pivot_mod.run_api_pivot_check(live=True, as_of=date(2027, 2, 9))
    assert rep_live["live_probe_executed"] is True
    assert rep_live["live_probe"]["migration_required"] is True

    lint_mod = _load_script("lint_claims")
    assert lint_mod.check_api_pivot_claims() == []
