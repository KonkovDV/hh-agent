"""Offline acceptance test. Uses only a synthetic profile and a temporary loopback server."""

from __future__ import annotations

import hashlib
import http.client
import io
import json
import os
import re
import secrets
import sys
import tempfile
import threading
import time
import zipfile
from contextlib import chdir
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from hh_agent.infrastructure.backup import restore_workspace_backup  # noqa: E402
from hh_agent.infrastructure.loaders import load_candidate_profile, load_policy  # noqa: E402
from hh_agent.infrastructure.storage_sqlite import SQLiteStateRepository  # noqa: E402
from hh_agent.interfaces.web_dashboard import create_web_dashboard_server  # noqa: E402

FACTS = (
    "Разработал на Python и FastAPI сервис обработки учебных заявок и REST API.",
    "Оптимизировал запросы SQL к PostgreSQL и добавил кэширование в Redis.",
    "Настроил сборку Docker и автоматические проверки на pytest для каждого релиза.",
)
RESUME = {
    "title": "Python Backend Developer", "area": {"name": "Москва"},
    "skill_set": ["Python", "FastAPI", "PostgreSQL", "Docker", "Redis", "SQL", "pytest"],
    "experience": [{"company": "Учебная лаборатория", "position": "Python Backend Developer",
                    "start": "2020-01-01", "end": "2025-01-01", "description": "\n".join(FACTS)}],
}


def require(ok: bool, message: str) -> None:
    if not ok:
        raise RuntimeError(message)


def _exercise() -> dict[str, Any]:
    policy = load_policy(ROOT / "config/config.example.toml")
    require(not policy.auto_apply_enabled and not policy.enable_real_apply, "Submission must be disabled")
    profile = load_candidate_profile(ROOT / "data/fixtures/candidate_profile.example.json")
    db, profile_file, inbox = Path("cycle.db"), Path("profile.json"), Path("inbox")
    inbox.mkdir()
    token = secrets.token_urlsafe()
    server, runtime = create_web_dashboard_server(
        policy=policy, profile=profile, profile_path=profile_file, db_path=db,
        review_dir=Path("review"), auth_token=token, enable_mcp=True, llm_mode="heuristic",
        host="127.0.0.1", port=0,
    )
    def local_connections_only(event: str, args: tuple[Any, ...]) -> None:
        if event == "socket.connect" and args[1] != server.server_address:
            raise RuntimeError("Unexpected network connection during offline check")

    sys.addaudithook(local_connections_only)
    thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
    thread.start()
    client = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=10)
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}

    def request(path: str, data: dict[str, Any] | None = None, status: int = 200) -> Any:
        body = json.dumps(data, ensure_ascii=False).encode() if data is not None else None
        client.request("POST" if data is not None else "GET", path, body, headers)
        response = client.getresponse()
        raw = response.read()
        require(response.status == status, f"{path}: HTTP {response.status}, expected {status}")
        return json.loads(raw) if response.headers.get_content_type() == "application/json" else raw

    try:
        page = request("/").decode()
        csrf = re.search(r'name="hh-csrf" content="([a-f0-9]+)"', page)
        if not csrf:
            raise RuntimeError("Missing CSRF token on dashboard")
        headers["X-HH-Agent-CSRF"] = csrf[1]
        source = {"raw_text": json.dumps(RESUME, ensure_ascii=False), "format": "json"}
        preview = request("/api/profile/preview", source)
        require(not profile_file.exists(), "Preview unexpectedly saved a profile")
        imported = request("/api/profile/import", {**source, "revision": preview["revision"]})
        require(imported["facts_count"] == len(FACTS) and profile_file.is_file(), "Missing imported evidence")
        job = {
            "@type": "JobPosting", "identifier": "cycle-1", "title": RESUME["title"],
            "hiringOrganization": {"name": "Учебный работодатель"}, "jobLocationType": "TELECOMMUTE",
            "description": "Разработка на Python. Требования: Python, FastAPI, PostgreSQL, Redis, Docker, SQL, pytest.",
            "baseSalary": {"currency": "RUB", "value": {"minValue": 320000, "maxValue": 360000}},
            "validThrough": "2099-01-01",
        }
        html = '<script type="application/ld+json">' + json.dumps(job) + "</script>"
        for name in ("first.html", "copy.html"):
            (inbox / name).write_text(html, encoding="utf-8")
        runtime.start_inbox(inbox)
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            status = request("/api/inbox/status")
            if status.get("processed") == 1 and status.get("duplicates") == 1:
                break
            time.sleep(0.2)
        else:
            raise RuntimeError(f"Inbox did not deduplicate the vacancy: {status}")
        state = request("/api/state")
        require(state["funnel"]["by_state"] == {"AWAITING_APPROVAL": 1}, f"Queue: {state['funnel']['by_state']}")
        item, = state["review_items"]
        vid, review = item["vacancy_id"], item["review"]
        require(review["status"] == "ready" and bool(review["evidence"]), "Draft has no evidence")
        base = f"/api/applications/{vid}"
        require(request(f"/api/ats-verify/{vid}?channels=")["passed"], "ATS round trip failed")
        request(base + "/approve", {"revision": "stale"}, 409)
        approved = request(base + "/approve", {"revision": review["revision"]})
        require(approved["state"] == "APPROVED", "Approval failed")
        require(request("/api/state")["funnel"]["counted_last_24h"] == 0, "Approval consumed quota")
        request(base + "/confirm-sent", {"approval_revision": "stale"}, 409)
        request(base + "/outcome", {"outcome": "INVITED"}, 400)
        with zipfile.ZipFile(io.BytesIO(request(base + "/bundle?channels="))) as bundle:
            manifest = json.loads(bundle.read("bundle_manifest.json"))
            require(manifest["truth_grounded"] and manifest["all_letter_facts_in_resume"], "Unlinked evidence")
            require(manifest["approval_revision"] == approved["approval_revision"], "Bundle revision mismatch")
            require(not manifest["contact_scope"]["shared_channels"], "Unexpected contacts in bundle")
            require(set(manifest["files"]) == {"resume.docx", "resume.json", "resume.html", "cover_letter.txt"},
                    "Incomplete application bundle")
            for name, entry in manifest["files"].items():
                require(hashlib.sha256(bundle.read(name)).hexdigest() == entry["sha256"], f"Invalid {name}")
        # Simulate the user's receipt only in this throwaway database. No submission adapter is called.
        receipt = {"approval_revision": approved["approval_revision"]}
        require(request(base + "/confirm-sent", receipt)["state"] == "SUBMITTED", "Receipt failed")
        for outcome in ["VIEWED", "INVITED"]:
            require(request(base + "/outcome", {"outcome": outcome})["state"] == outcome, outcome)
        pack = request("/api/prep/pack", {"vacancy_id": vid})
        question = pack["mock_questions"][0]
        feedback = request("/api/prep/evaluate", {
            "vacancy_id": vid, "question_id": question["question_id"], "revision": pack["revision"],
            "answer_text": FACTS[0],
        })
        require("score_10" in feedback, "No feedback")
        start = (datetime.now(UTC) + timedelta(days=1)).isoformat(timespec="minutes")
        meeting, = request("/api/meetings", {
            "action": "save", "vacancy_id": vid, "stage": "manager", "minutes": 30, "start": start,
        })["meetings"]
        require("DTSTART:" in meeting["calendar"], "Missing calendar event")
        require(request("/api/backup/status")["state"] == "disabled", "Unexpected backup job")
        runtime.start_daily_backups(Path("daily"))
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            daily = request("/api/backup/status")
            if daily["state"] not in ("starting", "checking"):
                break
            time.sleep(0.1)
        require(daily["state"] == "verified", "Daily backup not verified")
        daily_zip, = Path("daily").glob("hh-agent-daily-v1/day-*.zip")
        restore_workspace_backup(daily_zip, "daily.db", profile_path="daily.json")
        require(load_candidate_profile("daily.json") == load_candidate_profile(profile_file), "Daily profile mismatch")
        backup = Path("backup.zip")
        backup.write_bytes(request("/api/workspace/backup"))
        restore_workspace_backup(backup, "restored.db", profile_path="restored.json")
        require(load_candidate_profile("restored.json") == load_candidate_profile(profile_file), "Profile mismatch")
        with SQLiteStateRepository(db) as original, SQLiteStateRepository("restored.db") as restored:
            funnel = restored.get_funnel_stats()
            require(funnel == original.get_funnel_stats(), "Funnel mismatch after restore")
            require(funnel["by_state"] == {"INVITED": 1} and funnel["counted_last_24h"] == 1, "Quota mismatch")
            require(restored.verify_state_event_consistency()[0], "State log mismatch")
            count = restored.assert_audit_chain_intact()
            require(restored.get_audit_merkle_root() == original.get_audit_merkle_root(), "Audit root mismatch")
            with SQLiteStateRepository("daily.db") as scheduled:
                require(scheduled.get_audit_merkle_root() == original.get_audit_merkle_root(), "Daily log mismatch")
        return {"synthetic": True, "external_submissions": 0, "facts": imported["facts_count"],
                "duplicates": status["duplicates"], "bundle_files": len(manifest["files"]),
                "ats_passed": True, "simulated_outcome": "INVITED", "interview_feedback": True,
                "calendar": True, "daily_backup_verified": True, "restored_audit_events": count}
    finally:
        client.close()
        if runtime.inbox is not None:
            runtime.inbox.stop()
        if runtime.backups is not None:
            runtime.backups.stop()
        runtime.autopilot.stop()
        server.shutdown()
        server.server_close()
        thread.join()


if __name__ == "__main__":
    if len(sys.argv) != 1:
        sys.exit("This check accepts no external profile, database or server.")
    for key in list(os.environ):
        if key.startswith(("HH_", "TG_", "LLM_")):
            del os.environ[key]
    with tempfile.TemporaryDirectory(prefix="hh-cycle-") as tmp, chdir(tmp):
        print(json.dumps(_exercise(), ensure_ascii=False, indent=2))
