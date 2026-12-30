"""Регрессионные тесты v1.12.0: 1-проходный Express, SQLite прагмы, онлайн-сайт try.html и HTTPS VPS-стек."""

from __future__ import annotations

import json
import re
import threading
import urllib.request
from datetime import UTC, datetime
from pathlib import Path

import pytest

from hh_agent.application.express import analyze_vacancy_express
from hh_agent.domain.models import ApplicationPolicy, ExecutionMode
from hh_agent.infrastructure.loaders import load_candidate_profile, load_vacancies
from hh_agent.infrastructure.storage_sqlite import SQLiteStateRepository
from hh_agent.interfaces.cli import main as cli_main
from hh_agent.interfaces.web_dashboard import create_web_dashboard_server

ROOT = Path(__file__).resolve().parents[1]
REF_NOW = datetime(2026, 12, 26, 15, 0, tzinfo=UTC)


def test_express_single_pass_engine_cli_and_web_api(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    prof = load_candidate_profile(ROOT / "data/fixtures/candidate_profile.example.json")
    vacs = load_vacancies(ROOT / "data/fixtures/sample_vacancies_osint.json")
    target = vacs[0]

    # 1. Прямой вызов 1-проходного движка
    res = analyze_vacancy_express(target, prof, now=REF_NOW)
    assert res["vacancy_id"] == target.vacancy_id
    assert res["verdict"] in {
        "APPLY_STRONG",
        "APPLY_CONSIDER",
        "NEEDS_CLARIFICATION",
        "SKIP_OR_LOW_FIT",
        "HARD_FILTERED",
    }
    assert res["scores"]["ats_score_10"] > 0.0
    assert res["scores"]["truth_grounded"] is True
    assert res["ai_assistant_audit"] is not None
    assert "predicted_folder_ru" in res["ai_assistant_audit"]
    assert "keyword_gap_diff" in res
    assert "cover_letter" in res and isinstance(res["next_steps"], list) and res["next_steps"]
    assert res["elapsed_ms"] >= 0.0

    # 2. CLI `hh-agent express --vacancy-id` и `--vacancy-file`
    assert cli_main(["express", "--vacancy-id", target.vacancy_id, "--now", REF_NOW.isoformat()]) == 0
    cli_out = json.loads(capsys.readouterr().out)
    assert cli_out["vacancy_id"] == target.vacancy_id
    assert cli_out["scores"]["ats_score_10"] == res["scores"]["ats_score_10"]

    job_txt = tmp_path / "job.txt"
    job_txt.write_text(
        "Python Backend Developer, Москва, удалённо, 250-320к net.\n"
        "Требования: Python, FastAPI, PostgreSQL, Docker.\n",
        encoding="utf-8",
    )
    assert cli_main(["express", "--vacancy-file", str(job_txt), "--now", REF_NOW.isoformat()]) == 0
    file_out = json.loads(capsys.readouterr().out)
    assert "verdict" in file_out and "cover_letter" in file_out

    # 3. Web `POST /api/express` + кнопка `#btn-express-run` без inline <script>
    srv, runtime = create_web_dashboard_server(
        policy=ApplicationPolicy(mode=ExecutionMode.APPROVAL),
        profile=prof,
        db_path=tmp_path / "exp.db",
        review_dir=tmp_path / "rw_exp",
        host="127.0.0.1",
        port=0,
        llm_mode="heuristic",
    )
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        html_body = urllib.request.urlopen(f"{base}/").read().decode("utf-8")
        assert 'id="btn-express-run"' in html_body
        assert not re.search(r"<script(?![^>]*\bsrc=)", html_body, re.IGNORECASE)
        m_csrf = re.search(r'<meta name="hh-csrf" content="([0-9a-f]+)">', html_body)
        assert m_csrf is not None
        req = urllib.request.Request(
            f"{base}/api/express",
            data=json.dumps({"description": job_txt.read_text(encoding="utf-8")}).encode("utf-8"),
            method="POST",
            headers={"Content-Type": "application/json", "X-HH-Agent-CSRF": m_csrf.group(1)},
        )
        web_out = json.loads(urllib.request.urlopen(req).read().decode("utf-8"))
        assert web_out["verdict"] in {"APPLY_STRONG", "APPLY_CONSIDER", "NEEDS_CLARIFICATION", "SKIP_OR_LOW_FIT", "HARD_FILTERED"}
        assert "elapsed_ms" in web_out
    finally:
        runtime.autopilot.stop()
        srv.shutdown()
        srv.server_close()


def test_sqlite_performance_pragmas_and_https_vps_deploy_assets(tmp_path: Path) -> None:
    db_path = tmp_path / "perf.db"
    with SQLiteStateRepository(db_path) as repo:
        mode = str(repo._conn.execute("PRAGMA journal_mode;").fetchone()[0]).lower()
        busy = int(repo._conn.execute("PRAGMA busy_timeout;").fetchone()[0])
        fk = int(repo._conn.execute("PRAGMA foreign_keys;").fetchone()[0])
    assert mode == "wal"
    assert busy >= 5000
    assert fk == 1

    # Проверяем наличие и ключевые директивы 24/7 HTTPS-деплоя
    compose_https = (ROOT / "deploy" / "docker-compose.https.yml").read_text(encoding="utf-8")
    caddyfile = (ROOT / "deploy" / "Caddyfile").read_text(encoding="utf-8")
    caddy_dockerfile = (ROOT / "deploy" / "Caddy.Dockerfile").read_text(encoding="utf-8")
    deploy_sh = (ROOT / "deploy" / "deploy-vps.sh").read_text(encoding="utf-8")
    assert "caddy:" in compose_https and "Caddy.Dockerfile" in compose_https
    assert "--allowed-host" in compose_https and "--with-mcp" in compose_https
    images = re.findall(r"^FROM caddy:(\d+\.\d+\.\d+)(-builder)?-alpine@sha256:[0-9a-f]{64}\b", caddy_dockerfile, re.M)
    assert len(images) == 2
    version = images[0][0]
    assert images == [(version, "-builder"), (version, "")]
    assert f"xcaddy build v{version} " in caddy_dockerfile
    assert re.search(r"--with github\.com/mholt/caddy-ratelimit@[0-9a-f]{40}\b", caddy_dockerfile)
    assert "caddy validate" in caddy_dockerfile
    assert "8787:8787" not in compose_https
    for route, limit in (("mcp", 60), ("api", 120)):
        zone = caddyfile.split(f"zone {route}_limit {{", 1)[1].split("zone ", 1)[0]
        assert f"path /{route} /{route}/*" in zone
        assert "key {remote_host}" in zone and f"events {limit}" in zone and "window 1m" in zone
    assert "Strict-Transport-Security" in caddyfile and "reverse_proxy hh-agent-web:8787" in caddyfile
    assert "docker-compose.https.yml" in deploy_sh and "ensure_env_mcp_token" in deploy_sh
    assert "--wait " in deploy_sh and "chmod 600 .env" in deploy_sh


def test_github_pages_browser_try_app_csp_and_no_innerhtml() -> None:
    try_html = (ROOT / "site" / "try.html").read_text(encoding="utf-8")
    try_js = (ROOT / "site" / "try.js").read_text(encoding="utf-8")
    assert "connect-src 'none'" in try_html
    assert "script-src 'self'" in try_html
    assert not re.search(r"<script(?![^>]*\bsrc=)", try_html, re.IGNORECASE)
    assert "innerHTML" not in try_js
    assert "calcNetMonthly2026" in try_js
