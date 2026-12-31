"""Тесты автоимпорта JSON/CSV карьерных фидов в VacancyInbox и цикла scripts/auto_cycle.py."""

from __future__ import annotations

import json
import secrets
import sys
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path

from hh_agent.domain.models import ApplicationPolicy, Vacancy
from hh_agent.infrastructure.loaders import load_candidate_profile
from hh_agent.infrastructure.vacancy_inbox import VacancyInbox
from hh_agent.interfaces.web_dashboard import create_web_dashboard_server

ROOT = Path(__file__).resolve().parents[1]


def test_vacancy_inbox_ingests_json_and_csv_feeds_with_dedup_and_cap(tmp_path: Path) -> None:
    inbox_dir = tmp_path / "inbox"
    inbox_dir.mkdir()
    now_iso = datetime.now(UTC).isoformat()
    stale_iso = (datetime.now(UTC) - timedelta(days=90)).isoformat()

    json_feed = {
        "jobs": [
            {
                "id": "j-open-1",
                "title": "Python Backend",
                "company": "SynthCorp",
                "description": "Python, FastAPI, PostgreSQL",
                "work_format": "remote",
                "published_at": now_iso,
                "is_open": True,
            },
            {
                "id": "j-closed",
                "title": "Closed Role",
                "company": "SynthCorp",
                "description": "Python",
                "published_at": now_iso,
                "status": "closed",
            },
            {
                "id": "j-stale",
                "title": "Old Role",
                "company": "SynthCorp",
                "description": "Python",
                "published_at": stale_iso,
                "is_open": True,
            },
        ]
    }
    (inbox_dir / "career.json").write_text(json.dumps(json_feed, ensure_ascii=False), encoding="utf-8")

    csv_lines = [
        "id,title,company,description,work_format,published_at,is_open",
        f"c-open-1,Go Engineer,SynthCorp,Go and Docker,remote,{now_iso},true",
        f"c-closed,Archived Go,SynthCorp,Go,remote,{now_iso},false",
    ]
    (inbox_dir / "career.csv").write_text("\n".join(csv_lines) + "\n", encoding="utf-8")

    # Каталог и бинарный NUL-файл не ломают очередь
    (inbox_dir / "bad.json").write_bytes(b'{"jobs":[]}\x00')

    # Фид больше лимита _MAX_FEED_VACANCIES (64)
    big_jobs = [
        {
            "id": f"bulk-{i}",
            "title": f"Role {i}",
            "company": "BulkCorp",
            "description": f"Python engineering role {i}",
            "published_at": now_iso,
            "is_open": True,
        }
        for i in range(80)
    ]
    (inbox_dir / "bulk.json").write_text(json.dumps({"jobs": big_jobs}), encoding="utf-8")

    seen: set[str] = set()

    def ingest(vac: Vacancy) -> str:
        if vac.vacancy_id in seen:
            return "duplicate"
        seen.add(vac.vacancy_id)
        return "processed"

    inbox = VacancyInbox(inbox_dir, ingest, profile_ready=lambda: True)
    inbox.scan()  # первый снимок (ожидание стабильного stamp)
    inbox.scan()  # обработка
    st = inbox.status()
    assert st["state"] == "watching"
    assert st["processed"] == 66  # 1 (career.json) + 1 (career.csv) + 64 (bulk cap)
    assert st["invalid"] == 1  # bad.json with NUL byte
    assert all(vid.startswith("inbox_") for vid in seen)

    # Повторное сканирование не переобрабатывает файлы
    inbox.scan()
    assert inbox.status()["processed"] == 66


def test_auto_cycle_loopback_zero_pii_and_hitl_guard(tmp_path: Path) -> None:
    if str(ROOT / "scripts") not in sys.path:
        sys.path.insert(0, str(ROOT / "scripts"))
    import auto_cycle

    token = secrets.token_urlsafe(24)
    env_file = tmp_path / ".env"
    env_file.write_text(f"HH_AGENT_MCP_TOKEN={token}\n", encoding="utf-8")
    profile = load_candidate_profile(ROOT / "data" / "fixtures" / "candidate_profile.example.json")
    db_path = tmp_path / "cycle.db"
    profile_path = tmp_path / "profile.json"
    profile_path.write_text(
        (ROOT / "data" / "fixtures" / "candidate_profile.example.json").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    server, _runtime = create_web_dashboard_server(
        policy=ApplicationPolicy(),
        profile=profile,
        profile_path=profile_path,
        db_path=db_path,
        review_dir=tmp_path / "review",
        auth_token=token,
        enable_mcp=True,
        llm_mode="heuristic",
        host="127.0.0.1",
        port=0,
    )
    thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
    thread.start()
    out_file = tmp_path / "auto_cycle_latest.json"
    try:
        report = auto_cycle.run_auto_cycle(
            port=int(server.server_port),
            env_file=env_file,
            no_docker_exec=True,
            skip_clients=True,
            require_backup=False,
            out_path=out_file,
        )
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)

    assert report["ok"] is True
    assert report["zero_pii"] is True
    assert report["hitl_enforced"] is True
    assert out_file.is_file()
    raw = out_file.read_text(encoding="utf-8")
    assert token not in raw
    assert "cover_letter" not in raw
    assert "employer_name" not in raw
    assert json.loads(raw)["schema_version"] == "hh-agent-auto-cycle/v1"
