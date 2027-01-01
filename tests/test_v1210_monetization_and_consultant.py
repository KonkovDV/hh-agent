"""Тесты Open-Core монетизации, автономных лицензий Ed25519 и white-label досье консультанта."""

from __future__ import annotations

import copy
import json
import threading
import urllib.error
import urllib.request
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import quote

import pytest

from hh_agent.application.monetization import (
    DATA_ORIGIN_SIMULATION,
    DOSSIER_CSP,
    OSS_CORE_FEATURES,
    CommercialTier,
    build_consultant_client_dossier_html,
    build_monetization_overview,
    compute_consultant_roi,
    issue_commercial_entitlement,
    simulate_monetization_unit_economics,
    verify_commercial_entitlement,
)
from hh_agent.domain.models import ApplicationPolicy, SalaryRange, Vacancy
from hh_agent.infrastructure.loaders import load_candidate_profile
from hh_agent.infrastructure.storage_sqlite import SQLiteStateRepository
from hh_agent.interfaces.cli import main as cli_main
from hh_agent.interfaces.web_dashboard import create_web_dashboard_server
from hh_agent.safety.jcs_merkle import canonicalize_jcs
from hh_agent.safety.vc_eddsa_jcs import ed25519_public_key_from_seed, ed25519_sign

ROOT = Path(__file__).resolve().parents[1]


def _make_sample_vacancy(now: datetime) -> Vacancy:
    return Vacancy(
        vacancy_id="v_mon_1",
        employer_id="emp_mon_1",
        employer_name="Учебный Финтех",
        title="Senior Python Engineer",
        area="Москва",
        work_format="remote",
        professional_role="Разработчик",
        key_skills=("Python", "PostgreSQL", "Docker"),
        description="Нужен опыт с Python, PostgreSQL, Docker и REST API. Оклад 260 000 - 320 000 руб. на руки.",
        published_at=now,
        salary=SalaryRange(260_000, 320_000, "RUR", False),
    )


def test_ed25519_entitlement_roundtrip_and_fail_closed_checks() -> None:
    seed = bytes(range(10, 42))
    pub_hex = ed25519_public_key_from_seed(seed).hex()
    issued = datetime(2027, 1, 1, 9, 0, tzinfo=UTC)
    expires = issued + timedelta(days=30)

    for tier in CommercialTier:
        token = issue_commercial_entitlement(
            seed,
            entitlement_id=f"ent_{tier.value}",
            tier=tier,
            holder_label="Тестовый Консультант",
            issued_at=issued,
            expires_at=expires,
            seats_limit=2,
            active_clients_limit=10,
        )
        res = verify_commercial_entitlement(
            token,
            trusted_public_keys_hex=(pub_hex,),
            now=issued + timedelta(days=1),
        )
        assert res.valid is True
        assert res.effective_tier is tier
        assert res.oss_core_always_free is True
        assert res.offline_only is True

    valid_tok = issue_commercial_entitlement(
        seed,
        entitlement_id="ent_tamper",
        tier=CommercialTier.CONSULTANT_SEAT,
        holder_label="Консультант",
        issued_at=issued,
        expires_at=expires,
    )

    tampered = copy.deepcopy(valid_tok)
    tampered["payload"]["seatsLimit"] = 99
    r_tamper = verify_commercial_entitlement(tampered, trusted_public_keys_hex=(pub_hex,), now=issued)
    assert r_tamper.valid is False
    assert r_tamper.reason == "INVALID_SIGNATURE"
    assert r_tamper.effective_tier is CommercialTier.OSS_FREE
    assert r_tamper.commercial_features == ()

    r_exp = verify_commercial_entitlement(valid_tok, trusted_public_keys_hex=(pub_hex,), now=expires)
    assert r_exp.valid is False
    assert r_exp.reason == "EXPIRED"

    r_early = verify_commercial_entitlement(
        valid_tok, trusted_public_keys_hex=(pub_hex,), now=issued - timedelta(seconds=1)
    )
    assert r_early.valid is False
    assert r_early.reason == "NOT_YET_VALID"

    other_pub = ed25519_public_key_from_seed(bytes(range(42, 74))).hex()
    r_untrusted = verify_commercial_entitlement(valid_tok, trusted_public_keys_hex=(other_pub,), now=issued)
    assert r_untrusted.valid is False
    assert r_untrusted.reason == "UNTRUSTED_ISSUER"

    r_bad_struct = verify_commercial_entitlement({}, trusted_public_keys_hex=(pub_hex,), now=issued)
    assert r_bad_struct.valid is False
    assert r_bad_struct.reason == "INVALID_STRUCTURE"

    bad_payload = copy.deepcopy(valid_tok["payload"])
    bad_payload["ossCoreAlwaysFree"] = False
    bad_sig = ed25519_sign(seed, canonicalize_jcs(bad_payload).encode("utf-8"))
    r_oss = verify_commercial_entitlement(
        {"payload": bad_payload, "proof": {**valid_tok["proof"], "signatureHex": bad_sig.hex()}},
        trusted_public_keys_hex=(pub_hex,),
        now=issued,
    )
    assert r_oss.valid is False
    assert r_oss.reason == "OSS_INVARIANT_VIOLATED"
    assert r_oss.oss_core_always_free is True

    bad_quota_payload = copy.deepcopy(valid_tok["payload"])
    bad_quota_payload["seatsLimit"] = 0
    bad_q_sig = ed25519_sign(seed, canonicalize_jcs(bad_quota_payload).encode("utf-8"))
    r_quota = verify_commercial_entitlement(
        {"payload": bad_quota_payload, "proof": {**valid_tok["proof"], "signatureHex": bad_q_sig.hex()}},
        trusted_public_keys_hex=(pub_hex,),
        now=issued,
    )
    assert r_quota.valid is False
    assert r_quota.reason == "INVALID_QUOTA"


def test_monetization_catalog_unit_economics_and_consultant_roi() -> None:
    overview = build_monetization_overview(
        monthly_active_oss_users=1000,
        consultant_seats=15,
        clients_per_month=12,
        consultant_hourly_rate_rub=3500,
    )
    assert overview["data_origin"] == DATA_ORIGIN_SIMULATION
    assert overview["oss_core_always_free"] is True
    assert overview["offline_ed25519_entitlements"] is True
    assert overview["channels_count"] == 7
    assert len(overview["channels"]) == 7
    assert all(ch["oss_core_unaffected"] is True for ch in overview["channels"])
    assert set(OSS_CORE_FEATURES) == set(overview["oss_core_features"])

    roi = compute_consultant_roi(
        clients_per_month=12,
        hours_saved_per_client=2.5,
        consultant_hourly_rate_rub=3500,
        seat_price_rub=5900,
    )
    assert roi["saved_hours_month"] == 30.0
    assert roi["value_of_time_saved_rub"] == 105_000
    assert roi["net_monthly_gain_rub"] == 99_100
    assert roi["payback_clients"] == 1
    assert roi["data_origin"] == DATA_ORIGIN_SIMULATION

    econ = simulate_monetization_unit_economics(monthly_active_oss_users=1000, consultant_seats=15)
    s_cons = econ["scenarios"]["conservative"]["total_mrr_rub"]
    s_base = econ["scenarios"]["base"]["total_mrr_rub"]
    s_scale = econ["scenarios"]["scale"]["total_mrr_rub"]
    assert s_cons <= s_base <= s_scale
    assert econ["base"]["gross_margin_pct"] > 0


def test_white_label_consultant_dossier_security_and_pii_redaction() -> None:
    now = datetime(2027, 1, 1, 12, 0, tzinfo=UTC)
    profile = load_candidate_profile(ROOT / "data" / "fixtures" / "candidate_profile.example.json")
    vac = _make_sample_vacancy(now)

    doc_html, meta = build_consultant_client_dossier_html(
        vac,
        profile,
        brand_name='<script>alert("xss")</script> CareerLab',
        consultant_note='Уточнить вилку; личный +7 999 123-45-67 и coach@example.org " onclick="evil()',
        now=now,
    )
    assert DOSSIER_CSP in doc_html
    assert "<script>" not in doc_html
    assert "&lt;script&gt;alert(&quot;xss&quot;)&lt;/script&gt;" in doc_html
    assert "&quot; onclick=&quot;evil()" in doc_html
    assert "+7 999 123-45-67" not in doc_html
    assert "coach@example.org" not in doc_html
    assert "[PII_PHONE_" in doc_html
    assert "[PII_EMAIL_" in doc_html
    assert "260 000" in doc_html
    assert "28 935" in doc_html
    assert "не является прогнозом или гарантией найма" in doc_html
    assert meta["csp"] == DOSSIER_CSP
    assert meta["zero_external_assets"] is True
    assert meta["oss_core_always_free"] is True


def test_cli_monetization_entitlement_and_dossier_commands(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    rc_plan = cli_main(["monetization-plan", "--oss-users", "500", "--consultant-seats", "10"])
    assert rc_plan == 0
    plan_data = json.loads(capsys.readouterr().out)
    assert plan_data["channels_count"] == 7
    assert plan_data["data_origin"] == DATA_ORIGIN_SIMULATION

    seed = bytes(range(20, 52))
    pub_hex = ed25519_public_key_from_seed(seed).hex()
    issued = datetime(2027, 1, 1, 0, 0, tzinfo=UTC)
    token = issue_commercial_entitlement(
        seed,
        entitlement_id="ent_cli_1",
        tier=CommercialTier.PRO_SOLO,
        holder_label="CLI User",
        issued_at=issued,
        expires_at=issued + timedelta(days=15),
    )
    tok_path = tmp_path / "ent.json"
    tok_path.write_text(json.dumps(token), encoding="utf-8")

    rc_ok = cli_main(
        [
            "verify-entitlement",
            "--file",
            str(tok_path),
            "--public-key-hex",
            pub_hex,
            "--now",
            "2027-01-05T00:00:00+00:00",
        ]
    )
    assert rc_ok == 0
    assert json.loads(capsys.readouterr().out)["valid"] is True

    rc_exp = cli_main(
        [
            "verify-entitlement",
            "--file",
            str(tok_path),
            "--public-key-hex",
            pub_hex,
            "--now",
            "2027-02-01T00:00:00+00:00",
        ]
    )
    assert rc_exp == 2
    assert json.loads(capsys.readouterr().out)["reason"] == "EXPIRED"

    vac_file = tmp_path / "vac.json"
    vac_file.write_text(
        json.dumps(
            {
                "vacancy_id": "v_cli_dos",
                "employer_id": "e_cli",
                "employer_name": "Тестовый работодатель",
                "title": "Python Backend",
                "area": "Москва",
                "work_format": "remote",
                "description": "Python, PostgreSQL, Docker, 250000 руб. на руки",
                "key_skills": ["Python", "PostgreSQL"],
                "salary": {"amount": 250000, "currency": "RUR", "gross": False},
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    out_html = tmp_path / "dossier.html"
    rc_dos = cli_main(
        [
            "consultant-dossier",
            "--profile",
            str(ROOT / "data" / "fixtures" / "candidate_profile.example.json"),
            "--vacancy-file",
            str(vac_file),
            "--brand",
            "Demo Advisory",
            "--out",
            str(out_html),
        ]
    )
    assert rc_dos == 0
    meta = json.loads(capsys.readouterr().out)
    assert meta["vacancy_id"] == "v_cli_dos"
    assert out_html.is_file()
    assert "Demo Advisory" in out_html.read_text(encoding="utf-8")


def test_web_monetization_overview_and_consultant_dossier_routes(tmp_path: Path) -> None:
    now = datetime(2027, 1, 1, 12, 0, tzinfo=UTC)
    db_path = tmp_path / "web_mon.db"
    profile = load_candidate_profile(ROOT / "data" / "fixtures" / "candidate_profile.example.json")
    vac = _make_sample_vacancy(now)
    with SQLiteStateRepository(db_path) as repo:
        repo.upsert_vacancy(vac)

    token = "test-secret-bearer-token"
    server, _runtime = create_web_dashboard_server(
        policy=ApplicationPolicy(),
        profile=profile,
        db_path=db_path,
        review_dir=tmp_path / "reviews",
        host="127.0.0.1",
        port=0,
        auth_token=token,
    )
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base = f"http://127.0.0.1:{port}"
        with pytest.raises(urllib.error.HTTPError) as exc_unauth:
            urllib.request.urlopen(f"{base}/api/monetization/overview", timeout=5)
        assert exc_unauth.value.code == 401

        req_ov = urllib.request.Request(
            f"{base}/api/monetization/overview",
            headers={"Authorization": f"Bearer {token}"},
        )
        with urllib.request.urlopen(req_ov, timeout=5) as resp:
            assert resp.status == 200
            assert resp.headers.get("Cache-Control") == "no-store"
            data = json.loads(resp.read().decode("utf-8"))
        assert data["channels_count"] == 7
        assert data["oss_core_always_free"] is True

        with pytest.raises(urllib.error.HTTPError) as exc_dos_unauth:
            urllib.request.urlopen(f"{base}/api/consultant-dossier/{vac.vacancy_id}", timeout=5)
        assert exc_dos_unauth.value.code == 401

        req_404 = urllib.request.Request(
            f"{base}/api/consultant-dossier/missing_vid",
            headers={"Authorization": f"Bearer {token}"},
        )
        with pytest.raises(urllib.error.HTTPError) as exc_404:
            urllib.request.urlopen(req_404, timeout=5)
        assert exc_404.value.code == 404

        brand_q = quote("<script>alert(1)</script> Advisory")
        req_dos = urllib.request.Request(
            f"{base}/api/consultant-dossier/{vac.vacancy_id}?brand={brand_q}&preview=1",
            headers={"Authorization": f"Bearer {token}"},
        )
        with urllib.request.urlopen(req_dos, timeout=5) as resp_d:
            assert resp_d.status == 200
            assert resp_d.headers.get("Content-Security-Policy") == DOSSIER_CSP
            assert resp_d.headers.get("Cache-Control") == "no-store"
            body = resp_d.read().decode("utf-8")
        assert "<script>" not in body
        assert "&lt;script&gt;alert(1)&lt;/script&gt;" in body
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
