"""Поведение при локальном запуске, ручной отправке и экспорте резюме."""

from __future__ import annotations

import dataclasses
import json
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock

import pytest

from hh_agent.application.ats_templates import escape_latex
from hh_agent.application.filters import Tier0Filter
from hh_agent.application.resume_adapter import ZeroFabricationResumeAdapter
from hh_agent.domain.errors import ConfigValidationError
from hh_agent.domain.models import ApplicationPolicy, ApplicationState, ExecutionMode
from hh_agent.infrastructure.loaders import load_candidate_profile, load_policy, load_vacancies
from hh_agent.infrastructure.notifiers import TelegramInteractiveBot, TelegramNotifier
from hh_agent.infrastructure.runtime_config import import_resume_text_to_profile
from hh_agent.infrastructure.storage_sqlite import SQLiteStateRepository
from hh_agent.interfaces import cli, web_dashboard
from hh_agent.interfaces.mcp_server import MCPToolRegistry
from hh_agent.interfaces.protocol_2027 import build_a2a_agent_card, build_vc_claim_bundle
from hh_agent.safety.notary import verify_application_package

NOW = datetime.fromisoformat(cli.FIXTURE_TIME)


def test_offline_workflow_in_isolated_process(tmp_path: Path) -> None:
    script = Path(__file__).resolve().parents[1] / "scripts/check_cycle.py"
    result = subprocess.run(
        [sys.executable, "-I", "-B", "-S", str(script)],
        cwd=tmp_path, stdout=subprocess.PIPE, check=True, timeout=60,
    )
    report = json.loads(result.stdout)
    assert report["synthetic"] and report["external_submissions"] == 0
    assert report["facts"] == 3 and report["duplicates"] == 1 and report["bundle_files"] == 4
    assert report["ats_passed"] and report["interview_feedback"] and report["calendar"]
    assert report["restored_audit_events"] > 0 and report["simulated_outcome"] == "INVITED"
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("suffix", ["toml", "json"])
@pytest.mark.parametrize("key", ["enable_real_apply", "auto_apply_enabled", "ru_cloud_only", "allow_private_llm_url"])
def test_quoted_false_is_invalid(tmp_path: Path, suffix: str, key: str) -> None:
    section = "app" if key.endswith(("apply", "enabled")) else "safety"
    policy = tmp_path / f"policy.{suffix}"
    policy.write_text(f'[{section}]\n{key} = "false"' if suffix == "toml" else json.dumps({key: "false"}))
    with pytest.raises(ConfigValidationError, match=key):
        load_policy(policy)


def test_required_manual_steps_cannot_be_disabled(tmp_path: Path) -> None:
    profile = load_candidate_profile(cli.DEFAULT_PROFILE_PATH)
    vacancy = load_vacancies("data/fixtures/sample_vacancies.json")[0]
    policy = ApplicationPolicy(pause_on_test=False, pause_on_external_url=False)
    for item in (
        dataclasses.replace(vacancy, has_test=True),
        dataclasses.replace(vacancy, response_url="https://example.org"),
    ):
        assert Tier0Filter(policy).evaluate(item, profile).target_state is ApplicationState.PAUSED_HUMAN_ACTION
        report = verify_application_package([item], policy, now=NOW)
        assert "TEST_OR_EXTERNAL_REQUIRES_HITL" in {v.code for v in report.violations}
    bad = tmp_path / "policy.toml"
    bad.write_text("[app]\npause_on_test = false")
    with pytest.raises(ConfigValidationError, match="pause_on_"):
        load_policy(bad)


def test_local_auto_does_not_record_a_submission_and_telegram_has_two_steps(tmp_path: Path) -> None:
    profile = load_candidate_profile(cli.DEFAULT_PROFILE_PATH)
    vacancy = load_vacancies("data/fixtures/sample_vacancies.json")[0]
    policy = ApplicationPolicy(
        mode=ExecutionMode.AUTO, enable_real_apply=True, auto_apply_enabled=True, auto_min_score=0.7
    )
    bot = TelegramInteractiveBot(TelegramNotifier("test", "1", admin_user_id="1"))
    with SQLiteStateRepository(tmp_path / "test.db") as repo:
        pipe, _, _ = cli._build_pipeline(policy, repo, tmp_path / "review")
        item = pipe.process_vacancy(vacancy, profile, now=NOW)
        assert item.state is ApplicationState.AWAITING_APPROVAL
        assert item.artifact_path
        artifact = json.loads(Path(item.artifact_path).with_suffix(".json").read_text(encoding="utf-8"))
        assert artifact["submitted_by_human"] is False

        def send(command: str, chat_type: str = "private") -> None:
            message = {"chat": {"id": 1, "type": chat_type}, "from": {"id": 1}, "text": f"/{command} {item.vacancy_id}"}
            bot.handle_update({"message": message}, pipeline=pipe, repo=repo, profile=profile)

        send("sent")
        assert repo.get_application(item.vacancy_id).state is ApplicationState.AWAITING_APPROVAL
        send("approve")
        send("sent", "group")
        draft = repo.get_application(item.vacancy_id)
        assert draft.state is ApplicationState.APPROVED and draft.submitted_at is None
        send("sent")
        assert repo.get_application(item.vacancy_id).state is ApplicationState.SUBMITTED
        assert repo.verify_state_event_consistency() == (True, [])
        assert repo.verify_audit_chain()[0]


def test_notifier_only_approves_with_mandate(tmp_path: Path) -> None:
    profile = load_candidate_profile(cli.DEFAULT_PROFILE_PATH)
    vacancy = load_vacancies("data/fixtures/sample_vacancies.json")[0]
    with SQLiteStateRepository(tmp_path / "test.db") as repo:
        notifier = Mock()
        notifier.request_approval.return_value = True
        policy = ApplicationPolicy(enable_real_apply=True)
        pipe, _, _ = cli._build_pipeline(policy, repo, tmp_path / "review", notifier=notifier)
        item = pipe.process_vacancy(vacancy, profile, now=NOW)
        assert item.state is ApplicationState.APPROVED
        event = repo.list_events(item.vacancy_id)[-1]
        assert json.loads(event["metadata_json"])["mandate_id"]
        assert repo.count_submitted_since(NOW) == 0


def test_import_does_not_invent_location_tenure_or_employer() -> None:
    empty = import_resume_text_to_profile('{"title":"QA"}')
    assert not empty.experience_variants and not empty.evidence_facts
    for text in (
        '{"experience":[{"description":"Разрабатывал сервисы на Python"}]}',
        "QA\n- Разрабатывал сервисы на Python",
    ):
        profile = import_resume_text_to_profile(text)
        assert not profile.city and not profile.resume_slots[0].work_format
        variant = profile.experience_variants[0]
        assert not variant.company and not variant.start_date and not variant.role_title
        assert profile.evidence_facts[0].verification_status.value == "self_declared"
        assert build_vc_claim_bundle(profile)["credentialCount"] == 0


def test_resume_exports_retain_claims_and_only_selected_contacts(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    profile = load_candidate_profile(cli.DEFAULT_PROFILE_PATH)
    vac = next(
        v for v in load_vacancies("data/fixtures/sample_vacancies_osint.json") if v.vacancy_id == "osint_fintech_fresh"
    )
    pkg = ZeroFabricationResumeAdapter().adapt(vac, profile, now=NOW)
    html, tex, jr = [tmp_path / f"cv.{suffix}" for suffix in ("html", "tex", "json")]
    assert (
        cli.main(
            [
                "adapt-resume",
                "--vacancy-id",
                vac.vacancy_id,
                "--contact-scope",
                "email",
                "--out-html",
                str(html),
                "--out-tex",
                str(tex),
                "--out-json-resume",
                str(jr),
            ]
        )
        == 0
    )
    result = json.loads(capsys.readouterr().out)
    assert pkg.tailored_bullets
    assert [r["fact_id"] for r in result["evidence"]] == [b["fact_id"] for b in pkg.tailored_bullets]
    for path in (html, tex, jr):
        output = path.read_text(encoding="utf-8")
        assert profile.email in output
        assert profile.phone not in output and profile.telegram not in output
    work = json.loads(jr.read_text(encoding="utf-8"))["work"]
    latex = tex.read_text(encoding="utf-8")
    sources = {fact.fact_id: fact for fact in profile.evidence_facts}
    for bullet in pkg.tailored_bullets:
        claim = sources[bullet["fact_id"]].exact_claim
        assert claim and escape_latex(claim) in latex
        assert any(bullet["role_title"] == job["position"] and claim in job["highlights"] for job in work)
    assert "ATS Readiness" not in html.read_text(encoding="utf-8")


def test_mcp_metadata_excludes_free_text_and_contacts_in_unexpected_fields() -> None:
    profile = load_candidate_profile(cli.DEFAULT_PROFILE_PATH)
    slot = dataclasses.replace(profile.resume_slots[0], title=profile.email, professional_role=profile.phone)
    private = "private project notes"
    facts = tuple(
        dataclasses.replace(f, exact_claim=private, personal_role=profile.telegram) for f in profile.evidence_facts
    )
    profile = dataclasses.replace(profile, resume_slots=(slot,), evidence_facts=facts, city=profile.full_name)
    registry = MCPToolRegistry(policy=ApplicationPolicy(), profile=profile)
    card = registry.call_tool("export_a2a_agent_card", {})
    assert card["verifiableCredentials"]["credentialCount"] > 0
    for item in ["profile/summary", "a2a/agent-card", f"slots/{slot.resume_id}"]:
        _, data = registry._read_resource(f"hh-agent://{item}")
        json.loads(data)
        for text in (data, json.dumps(card, ensure_ascii=False)):
            assert all(
                s not in text for s in (profile.email, profile.phone, profile.telegram, profile.full_name, private)
            )


def test_local_claims_are_marked_unsigned() -> None:
    profile = load_candidate_profile(cli.DEFAULT_PROFILE_PATH)
    card = build_a2a_agent_card(profile)
    assert card["capabilities"]["supportsW3CVerifiableClaims"] is False
    bundle = build_vc_claim_bundle(profile)
    assert bundle["status"] == "unsigned_local_mvp"
    assert all("proof" not in cred for cred in bundle["credentials"])


def test_web_does_not_save_into_tracked_fixture(monkeypatch: pytest.MonkeyPatch) -> None:
    serve = Mock()
    monkeypatch.setattr(web_dashboard, "serve_web_dashboard", serve)
    assert web_dashboard.main_cli(["--profile", cli.DEFAULT_PROFILE_PATH]) == 0
    assert serve.call_args.kwargs["profile_path"] == Path(cli.LOCAL_PROFILE_PATH)


def test_invalid_profile_or_live_source_fails_before_network(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    api = Mock(side_effect=AssertionError("unexpected network access"))
    monkeypatch.setattr(cli, "OfficialHHApiClient", api)
    path = tmp_path / "bad-profile.json"
    for content in ("", "{}"):
        path.write_text(content)
        assert cli.main(["doctor", "--live", "--profile", str(path)]) == 1
    with pytest.raises(SystemExit) as exc:
        cli.main(["run", "--fixture", "--live"])
    assert exc.value.code == 2
    assert cli.main(["run", "--live", "--now", cli.FIXTURE_TIME]) == 1
    assert cli.main(["sync-live", "--policy", str(tmp_path / "missing.toml"), "--query", "QA"]) == 1
    api.assert_not_called()


def test_docker_copies_only_example_configs() -> None:
    dockerfile = Path("deploy/Dockerfile").read_text(encoding="utf-8")
    assert "COPY config/config.example.toml config/policy.example.json ./config/" in dockerfile
    assert "COPY config " not in dockerfile
    ignore = Path(".dockerignore").read_text(encoding="utf-8").splitlines()
    assert "**" in ignore and "!config/" not in ignore


def test_docker_includes_packaged_dictionaries() -> None:
    rules = Path(".dockerignore").read_text(encoding="utf-8").splitlines()
    data = Path("src/hh_agent/data")
    resources = {f"!{path.as_posix()}" for path in data.iterdir() if path.suffix in {".csv", ".json"}}
    assert "!src/hh_agent/data/esco_ru_snapshot.csv" in resources
    assert resources <= set(rules)
    assert "!src/hh_agent/data/*" not in rules
