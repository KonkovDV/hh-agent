"""Сценарии повторного просмотра и границы локальных транспортов."""

from __future__ import annotations

import io
import json
import socket
import threading
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import Mock

import pytest

from hh_agent.application.cover_letter import AntiSlopLinter, CoverLetterGenerator
from hh_agent.application.draft_review import approval_revision, review_draft
from hh_agent.application.local_heuristics import LocalHeuristicLLMProvider
from hh_agent.application.mirror_judge import MirrorHHJudge
from hh_agent.domain.errors import DraftChangedError, IllegalStateTransitionError, MandateError, UnsafeUrlError
from hh_agent.domain.models import ApplicationPolicy, ApplicationRecord, ApplicationState, Verdict
from hh_agent.domain.state_machine import ApplicationStateMachine
from hh_agent.infrastructure import submitter_hitl
from hh_agent.infrastructure.loaders import load_candidate_profile, load_vacancies
from hh_agent.infrastructure.runtime_config import import_resume_text_to_profile
from hh_agent.infrastructure.storage_sqlite import SQLiteStateRepository
from hh_agent.interfaces import cli, mcp_bridge
from hh_agent.interfaces.mcp_framing import MAX_MESSAGE_BYTES, FramingError
from hh_agent.interfaces.mcp_server import read_jsonrpc_message
from hh_agent.safety.notary import NotaryViolation, verify_application_package
from hh_agent.safety.url_guard import check_url_syntax, ensure_safe_url

NOW = datetime.fromisoformat(cli.FIXTURE_TIME)
WAITING = ApplicationState.AWAITING_APPROVAL


@pytest.fixture
def pending(tmp_path):
    profile = load_candidate_profile(cli.DEFAULT_PROFILE_PATH)
    vacancy = load_vacancies("data/fixtures/sample_vacancies.json")[0]
    with SQLiteStateRepository(tmp_path / "queue.db") as repo:
        pipe, _, _ = cli._build_pipeline(ApplicationPolicy(), repo, tmp_path / "cards")
        assert pipe.process_vacancy(vacancy, profile, now=NOW).state is WAITING
        yield pipe, repo, vacancy, profile


def test_only_redraft_can_repeat_the_waiting_state():
    record = ApplicationRecord("v", "e", state=WAITING)
    assert ApplicationStateMachine.can_transition(WAITING, WAITING)
    event = ApplicationStateMachine.transition(record, WAITING, "DRAFT_REGENERATED", now=NOW)
    assert event.from_state is event.to_state is WAITING and event.created_at == NOW
    assert not record.counts_toward_limit
    with pytest.raises(IllegalStateTransitionError):
        ApplicationStateMachine.transition(record, WAITING, "other")
    with pytest.raises(IllegalStateTransitionError):
        ApplicationStateMachine.transition(record, ApplicationState.APPROVED, "DRAFT_REGENERATED")


@pytest.mark.parametrize("failure", ["write_json", "commit"])
def test_failed_redraft_restores_both_files_and_database(pending, tmp_path, monkeypatch, failure):
    pipe, repo, vacancy, profile = pending
    old = repo.get_application(vacancy.vacancy_id)
    history = repo.list_events(vacancy.vacancy_id)
    folder = tmp_path / "cards"
    before = {p.name: p.read_bytes() for p in folder.iterdir()}
    assert len(before) == 2
    if failure == "commit":
        transaction = repo.transaction

        @contextmanager
        def fail_commit():
            with transaction():
                yield
                if Path(old.review_artifact_path).read_bytes() != before[Path(old.review_artifact_path).name]:
                    raise OSError("commit")

        # Ошибка после публикации обоих файлов, пока SQLite ещё может откатиться.
        monkeypatch.setattr(pipe, "_transaction", fail_commit)
    else:
        rename = submitter_hitl.os.replace

        def fail_second(src, dst):
            if Path(src).suffix == ".json":
                raise OSError("write_json")
            rename(src, dst)

        monkeypatch.setattr(submitter_hitl.os, "replace", fail_second)
    with pytest.raises(OSError, match=failure):
        pipe.redraft_awaiting(vacancy, profile, now=NOW, letter_style="concise_star")
    assert repo.get_application(vacancy.vacancy_id) == old
    assert repo.list_events(vacancy.vacancy_id) == history
    assert repo.verify_audit_chain()[0] and repo.verify_state_event_consistency() == (True, [])
    assert {p.name: p.read_bytes() for p in folder.iterdir()} == before


def test_review_keeps_only_selected_quotes_and_rejects_stale_versions(pending):
    pipe, repo, vacancy, profile = pending
    vid = vacancy.vacancy_id
    record = repo.get_application(vid)
    first = review_draft(record, profile)
    keep, omit = first["evidence"][:2]
    for choice in (frozenset(), frozenset({"missing"})):
        with pytest.raises(ValueError):
            pipe.redraft_awaiting(vacancy, profile, now=NOW, selected_fact_ids=choice, expected_revision=first["revision"])
    changed = pipe.redraft_awaiting(
        vacancy, profile, now=NOW, selected_fact_ids=frozenset({keep["fact_id"]}), expected_revision=first["revision"]
    )
    second = review_draft(repo.get_application(vid), profile)
    assert first["revision"] != second["revision"]
    assert second["evidence"] == [keep]
    assert keep["exact_claim"] in changed.cover_letter and omit["exact_claim"] not in changed.cover_letter
    card = json.loads(Path(changed.review_artifact_path).with_suffix(".json").read_text(encoding="utf-8"))
    assert card["evidence"] == [keep] and card["cited_fact_ids"] == [keep["fact_id"]]
    with pytest.raises(DraftChangedError):
        pipe.approve_draft(vid, now=NOW, expected_revision=first["revision"])
    with pytest.raises(DraftChangedError):
        pipe.redraft_awaiting(vacancy, profile, now=NOW, expected_revision=first["revision"])
    assert repo.get_application(vid).state is WAITING
    assert pipe.approve_draft(vid, now=NOW, expected_revision=second["revision"]).state is ApplicationState.APPROVED
    assert repo.outbox_list() == []


def test_unavailable_or_changed_sources_require_new_review(pending):
    pipe, repo, vacancy, profile = pending
    row = repo.get_application(vacancy.vacancy_id)
    assert review_draft(replace(row, report_json="{}"), profile)["status"] == "unavailable"
    assert review_draft(replace(row, report_json="{"), profile)["status"] == "unavailable"
    assert review_draft(replace(row, cover_letter="changed"), profile)["status"] == "changed"
    other = replace(profile, evidence_facts=tuple(replace(f, exact_claim="changed") for f in profile.evidence_facts))
    assert review_draft(row, other) == {"status": "profile_changed"}
    with pytest.raises(DraftChangedError):
        pipe.approve_draft(row.vacancy_id, profile=other, now=NOW)


def test_period_change_blocks_approval_without_changing_a_quote(pending):
    pipe, repo, vacancy, profile = pending
    vid = vacancy.vacancy_id
    record = repo.get_application(vid)
    used = profile.get_slot(record.resume_id).experience_variant_ids
    original = review_draft(record, profile)
    different = replace(profile, experience_variants=tuple(
        replace(v, start_date="2010-01") if v.variant_id in used else v for v in profile.experience_variants
    ))
    assert review_draft(record, different) == {"status": "profile_changed"}
    with pytest.raises(DraftChangedError):
        pipe.approve_draft(vid, now=NOW, profile=different, expected_revision=original["revision"])
    assert repo.get_application(vid) == record
    same = replace(profile, resume_slots=tuple(replace(slot, updated_at=NOW) for slot in profile.resume_slots))
    assert review_draft(record, same) == original


def test_revoke_invalidates_old_mandate_and_receipt_even_for_identical_letter(pending):
    pipe, repo, vacancy, profile = pending
    vid = vacancy.vacancy_id
    row = repo.get_application(vid)
    first = review_draft(row, profile)["revision"]
    auth = pipe.mandate_authority
    signed = auth.issue(vid, row.resume_id, row.cover_letter, draft_revision=first, now=NOW)
    unbound = auth.issue(vid, row.resume_id, row.cover_letter, now=NOW)
    with pytest.raises(MandateError, match="DRAFT_REVISION_MISMATCH"):
        pipe.approve_draft(vid, mandate=unbound, now=NOW)
    approved = pipe.approve_draft(vid, profile=profile, expected_revision=first, now=NOW)
    receipt = approval_revision(approved)
    with pytest.raises(DraftChangedError):
        pipe.revoke_approval(vid, expected_revision="stale", now=NOW)
    reopened = pipe.revoke_approval(vid, expected_revision=receipt, now=NOW)
    assert reopened.state is WAITING and not reopened.counts_toward_limit
    assert reopened.cover_letter == row.cover_letter and repo.outbox_list() == []
    second = review_draft(reopened, profile)["revision"]
    assert first != second
    with pytest.raises(DraftChangedError):
        pipe.approve_draft(vid, profile=profile, expected_revision=first, now=NOW)
    with pytest.raises(MandateError, match="DRAFT_REVISION_MISMATCH"):
        pipe.approve_and_submit(vid, mandate=signed, now=NOW)
    with pytest.raises(MandateError, match="INVALID_SIGNATURE"):
        pipe.approve_draft(vid, mandate=replace(signed, draft_revision=second), now=NOW)
    assert repo.consume_nonce(signed.nonce)
    approved = pipe.approve_draft(vid, expected_revision=second, profile=profile, now=NOW)
    with pytest.raises(DraftChangedError):
        pipe.confirm_submitted(vid, expected_revision=receipt, now=NOW)
    assert repo.outbox_list() == []
    current = approval_revision(approved)
    assert pipe.confirm_submitted(vid, expected_revision=current, now=NOW).counts_toward_limit
    with pytest.raises(IllegalStateTransitionError):
        pipe.revoke_approval(vid, expected_revision=current, now=NOW)
    assert len(repo.outbox_list()) == 1
    assert repo.verify_audit_chain()[0] and repo.verify_state_event_consistency() == (True, [])


def test_same_letter_after_regeneration_still_needs_a_new_mandate(pending):
    pipe, repo, vacancy, profile = pending
    old = repo.get_application(vacancy.vacancy_id)
    revision = review_draft(old, profile)["revision"]
    signed = pipe.mandate_authority.issue(
        old.vacancy_id, old.resume_id, old.cover_letter, draft_revision=revision, now=NOW,
    )
    new = pipe.redraft_awaiting(vacancy, profile, letter_style=old.letter_style, now=NOW)
    assert new.cover_letter == old.cover_letter
    assert review_draft(new, profile)["revision"] != revision
    with pytest.raises(MandateError, match="DRAFT_REVISION_MISMATCH"):
        pipe.approve_draft(old.vacancy_id, now=NOW, profile=profile, mandate=signed)
    assert repo.get_application(old.vacancy_id).state is WAITING


def test_revoke_rollback_preserves_approved_revision(pending, monkeypatch):
    pipe, repo, vacancy, profile = pending
    vid = vacancy.vacancy_id
    approved = pipe.approve_draft(vid, profile=profile, now=NOW)
    with pytest.raises(IllegalStateTransitionError):
        ApplicationStateMachine.transition(replace(approved), WAITING, "other", now=NOW)
    with monkeypatch.context() as patch:
        patch.setattr(repo, "append_event", Mock(side_effect=RuntimeError("rollback")))
        with pytest.raises(RuntimeError, match="rollback"):
            pipe.revoke_approval(vid, expected_revision=approval_revision(approved), now=NOW)
    assert repo.get_application(vid) == approved
    assert repo.outbox_list() == [] and repo.verify_state_event_consistency() == (True, [])


def test_mandate_target_and_atomic_consumption(pending, monkeypatch):
    pipe, repo, vacancy, _ = pending
    row = repo.get_application(vacancy.vacancy_id)
    for vid, rid in (("other", row.resume_id), (row.vacancy_id, "other")):
        wrong = pipe.mandate_authority.issue(vid, rid, row.cover_letter, now=NOW)
        with pytest.raises(MandateError, match="MANDATE_TARGET_MISMATCH"):
            pipe.approve_draft(row.vacancy_id, mandate=wrong, now=NOW)
        assert repo.consume_nonce(wrong.nonce)
    mandate = pipe.mandate_authority.issue(
        row.vacancy_id, row.resume_id, row.cover_letter, draft_revision=review_draft(row)["revision"], now=NOW,
    )
    with monkeypatch.context() as patch:
        patch.setattr(repo, "append_event", Mock(side_effect=RuntimeError("rollback")))
        with pytest.raises(RuntimeError, match="rollback"):
            pipe.approve_draft(row.vacancy_id, mandate=mandate, now=NOW)
    assert repo.get_application(row.vacancy_id).state is WAITING
    pipe.approve_draft(row.vacancy_id, mandate=mandate, now=NOW)
    assert not repo.consume_nonce(mandate.nonce)


def test_cli_approval_never_counts_as_submission(pending, tmp_path, capsys):
    _, repo, vacancy, _ = pending
    args = ["--db", str(tmp_path / "queue.db"), "--vacancy-id", vacancy.vacancy_id]
    capsys.readouterr()
    assert cli.main(["review-draft", *args]) == 0
    doc = json.loads(capsys.readouterr().out)
    assert doc["status"] == "ready" and doc["evidence"]
    assert cli.main(["approve", *args, "--revision", doc["revision"], "--review-dir", str(tmp_path / "cards")]) == 0
    approved = repo.get_application(vacancy.vacancy_id)
    assert approved.state is ApplicationState.APPROVED and approved.submitted_at is None
    assert not approved.counts_toward_limit and not repo.outbox_list()
    capsys.readouterr()
    assert cli.main(["review-draft", *args]) == 0
    receipt = json.loads(capsys.readouterr().out)["approval_revision"]
    assert cli.main([
        "revoke-approval", *args, "--approval-revision", receipt, "--review-dir", str(tmp_path / "cards"),
    ]) == 0
    assert repo.get_application(vacancy.vacancy_id).state is WAITING
    assert not repo.outbox_list()


def test_letters_use_full_claims_without_model_prose_and_notary_checks_quotes():
    profile = load_candidate_profile(cli.DEFAULT_PROFILE_PATH)
    slot = profile.resume_slots[0]
    vacancy = load_vacancies("data/fixtures/sample_vacancies.json")[0]
    policy = ApplicationPolicy()
    report = MirrorHHJudge(LocalHeuristicLLMProvider(), policy).evaluate(vacancy, slot, profile)
    model = Mock()
    model.generate_cover_letter.side_effect = AssertionError("unexpected generation")
    generator = CoverLetterGenerator(model, AntiSlopLinter(policy))
    draft = generator.draft(vacancy, slot, report, profile, letter_style="concise_star")
    assert len(draft.evidence) == len(draft.cited_fact_ids) == 1
    source = draft.evidence[0]
    assert source.exact_claim in draft.cover_letter and source.personal_role in draft.cover_letter
    assert verify_application_package([vacancy], policy, drafts=[draft], profile=profile, now=NOW).passed
    edited = replace(draft, cover_letter=draft.cover_letter.replace(source.exact_claim, "X" * len(source.exact_claim)))
    note = NotaryViolation("HINT", "info", vacancy.vacancy_id, "ok", "none", advisory=True)
    for hints in ([], [note]):
        result = verify_application_package([vacancy], policy, drafts=[edited], profile=profile, now=NOW, advisory_notes=hints)
        assert not result.passed
        assert "LETTER_EVIDENCE_MISMATCH" in {violation.code for violation in result.violations}
    appended = replace(draft, cover_letter=draft.cover_letter + "\nРуководил отделом из 50 человек.")
    result = verify_application_package([vacancy], policy, drafts=[appended], profile=profile, now=NOW)
    assert not result.passed
    assert "LETTER_EVIDENCE_MISMATCH" in {violation.code for violation in result.violations}
    partial = replace(report, evaluations=[replace(ev, verdict=Verdict.PARTIALLY) for ev in report.evaluations])
    draft = generator.draft(vacancy, slot, partial, profile)
    assert not draft.cover_letter and not draft.cited_fact_ids and not draft.lint_result.passed


def test_import_preserves_qualifiers_and_never_uses_age_as_tenure():
    claim = "Тестировал сервисы на Python. " + "Дорабатывал тестовый стенд. " * 13 + "Не работал с Kubernetes."
    profile = import_resume_text_to_profile(f"Разработчик\nВозраст 34 года\n- {claim}")
    assert profile.total_years_experience == 0
    assert profile.evidence_facts[0].exact_claim == claim
    assert "kubernetes" not in profile.all_known_skills()
    hh = import_resume_text_to_profile(json.dumps({"experience": [{"description": claim}]}))
    assert hh.evidence_facts[0].exact_claim == claim
    profile = import_resume_text_to_profile("Инженер\nОпыт работы 6 лет\n- Не работал с Kubernetes в продакшене.")
    vacancy = replace(load_vacancies("data/fixtures/sample_vacancies.json")[0],
                      description="Опыт от 3 лет", key_skills=("Kubernetes",))
    report = MirrorHHJudge(LocalHeuristicLLMProvider(), ApplicationPolicy()).evaluate(
        vacancy, profile.resume_slots[0], profile
    )
    years = next(e for e in report.evaluations if e.criterion_id == "req_years")
    assert years.verdict is Verdict.YES and years.source == "profile.total_years_experience" and not years.cited_fact_ids
    assert next(e for e in report.evaluations if e.criterion_text == "Kubernetes").verdict is Verdict.NO


class _ShortRead(io.BytesIO):
    def read(self, size=-1):
        return super().read(min(2, size))


def test_bridge_and_server_read_partial_utf8_frames_and_preserve_next_message():
    data = '{"id":"пример"}'.encode()
    frame = f"Content-Type: application/json\r\nContent-Length: {len(data)}\r\n\r\n".encode() + data + b'{"id":2}\n'
    for reader, kind in ((read_jsonrpc_message, True), (mcp_bridge._read_framed_message, "lsp")):
        stream = _ShortRead(frame)
        assert reader(stream) == ({"id": "пример"}, kind)
        assert reader(stream)[0] == {"id": 2}
        assert reader(stream) is None


@pytest.mark.parametrize("bad", [
    b"Content-Length: 16777217\r\n\r\n", b"Content-Length: -1\n\n",
    b"Content-Length: 3\n\n{}", b"Content-Length: 2\nContent-Length: 2\n\n{}",
    b"Content-Length: 2\n", b"Content-Length: 2\nX:" + b"x" * 4096 + b"\n\n{}",
])
def test_invalid_framing_stops_before_forwarding(bad, monkeypatch):
    with pytest.raises(FramingError):
        read_jsonrpc_message(io.BytesIO(bad))
    forward = Mock(side_effect=AssertionError("unexpected request"))
    monkeypatch.setattr(mcp_bridge.StreamableHTTPBridge, "forward", forward)
    assert mcp_bridge.serve_stdio_bridge(stdin=io.BytesIO(bad), stdout=io.BytesIO()) == 1
    forward.assert_not_called()


def test_stdio_size_boundary_and_remote_https(monkeypatch):
    assert MAX_MESSAGE_BYTES == 16 * 1024 * 1024
    monkeypatch.setattr("hh_agent.interfaces.mcp_framing.MAX_MESSAGE_BYTES", 8)
    assert read_jsonrpc_message(io.BytesIO(b'{"id":1}\r\n')) == ({"id": 1}, False)
    with pytest.raises(FramingError):
        read_jsonrpc_message(io.BytesIO(b'{"id":12}\n'))
    for url in ("http://[::1]/mcp", "http://localhost:8787/mcp", "https://mcp.example.org/mcp"):
        assert mcp_bridge.StreamableHTTPBridge(url).mcp_url == url
    with pytest.raises(ValueError, match="HTTPS"):
        mcp_bridge.StreamableHTTPBridge("http://mcp.example.org/mcp")


@pytest.mark.parametrize("address", ["100.100.100.200", "fd00:ec2::254", "::ffff:100.100.100.200"])
def test_cloud_metadata_is_blocked_without_banning_overlay_networks(monkeypatch, address):
    host = f"[{address}]" if ":" in address else address
    for allow in (False, True):
        with pytest.raises(UnsafeUrlError):
            check_url_syntax(f"https://{host}", allow_private=allow)
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **kw: [(0, 0, 0, "", (address, 443))])
    with pytest.raises(UnsafeUrlError):
        ensure_safe_url("https://model.example.org", allow_private=True)
    for url in ("https://100.64.0.7", "https://[fd00:12::5]"):
        assert check_url_syntax(url, allow_private=True) == url

def test_bridge_does_not_follow_redirects(monkeypatch):
    paths = []

    class Endpoint(BaseHTTPRequestHandler):
        def do_POST(self):
            # Drain the POST before closing, otherwise Windows can reset the connection before the 302 arrives.
            self.rfile.read(int(self.headers["Content-Length"]))
            paths.append(self.path)
            self.send_response(302)
            self.send_header("Location", "/other")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_GET(self):
            paths.append(self.path)
            self.send_response(200)
            self.end_headers()

    monkeypatch.setenv("HH_AGENT_MCP_TOKEN", "example")
    with HTTPServer(("127.0.0.1", 0), Endpoint) as server:
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            bridge = mcp_bridge.StreamableHTTPBridge(f"http://127.0.0.1:{server.server_port}/mcp")
            assert bridge._http_call("POST", {})[0] == 302
            assert paths == ["/mcp"]
        finally:
            server.shutdown()
            worker.join(timeout=3)
