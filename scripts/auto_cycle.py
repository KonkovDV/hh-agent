"""Сквозной регламентный цикл hh-agent (Zero-PII, строгий двухшаговый HITL).

Последовательно проверяет и обслуживает живой локальный стек:
1) доступность панели /health (с опциональным --ensure-docker через start-docker.ps1 -NoBuild),
2) диагностику панели, бэкапов и MCP-мостов через scripts/check_runtime.py,
3) рекомендацию по переходу API hh.ru (2027-02-08),
4) Zero-PII снимок VacancyInbox, воронки, очереди AWAITING_APPROVAL/PAUSED_HUMAN_ACTION и ghost-jobs,
5) verify-consistency (и опциональные purge 152-ФЗ / restore-drill последнего day-*.zip) в контейнере,
6) строгий инвариант manual_submission == true и атомарную запись отчёта JSON.
"""

from __future__ import annotations

import argparse
import http.client
import json
import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "scripts")]

import check_runtime  # noqa: E402

from hh_agent import __version__  # noqa: E402
from hh_agent.infrastructure.hh_api_adapter import hh_api_access_advisory  # noqa: E402
from hh_agent.infrastructure.mcp_client import read_mcp_token  # noqa: E402

_MAX_HTTP_BYTES = 1024 * 1024
_DEFAULT_DB = "/home/hhagent/outputs/hh_agent.db"
_DEFAULT_BACKUPS = "/home/hhagent/backups"
_CONTAINER_DRILL_CODE = r"""
import hashlib, json, pathlib, tempfile
from hh_agent.infrastructure.backup import restore_workspace_backup
from hh_agent.infrastructure.loaders import load_candidate_profile
from hh_agent.infrastructure.storage_sqlite import SQLiteStateRepository

bdir = pathlib.Path("/home/hhagent/backups")
cands = sorted(
    [*bdir.glob("hh-agent-daily-v1/day-*.zip"), *bdir.glob("day-*.zip")],
    key=lambda p: p.stat().st_mtime_ns,
    reverse=True,
)
if not cands:
    print(json.dumps({"ok": False, "error": "no_backup_archives", "touched_live_workspace": False}))
    raise SystemExit(1)
target = cands[0]
sha = hashlib.sha256(target.read_bytes()).hexdigest()
with tempfile.TemporaryDirectory(prefix="hh-auto-drill-") as tmp:
    tdir = pathlib.Path(tmp)
    db = tdir / "drill.db"
    prof = tdir / "drill_profile.json"
    restored = restore_workspace_backup(target, db, profile_path=prof)
    with SQLiteStateRepository(db) as repo:
        chain_ok, events, _ = repo.verify_audit_chain()
        cons_ok, _ = repo.verify_state_event_consistency()
        root_hex, tree_size = repo.get_audit_merkle_root()
    prof_ok = prof.is_file()
    if prof_ok:
        load_candidate_profile(prof)
    ok = bool(chain_ok and cons_ok)
    print(json.dumps({
        "ok": ok,
        "backup_sha256": sha,
        "created_day_utc": restored["created_day_utc"],
        "profile_included": prof_ok,
        "audit_events": events,
        "state_event_consistency_ok": cons_ok,
        "merkle_tree_size": tree_size,
        "merkle_root_sha256": root_hex,
        "touched_live_workspace": False,
    }))
    raise SystemExit(0 if ok else 1)
"""


def _get_json(port: int, path: str, token: str = "") -> dict[str, Any]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        conn.request("GET", path, headers=headers)
        resp = conn.getresponse()
        if resp.status != 200:
            raise RuntimeError(f"HTTP_{resp.status}")
        raw = resp.read(_MAX_HTTP_BYTES + 1)
        if len(raw) > _MAX_HTTP_BYTES:
            raise RuntimeError("RESPONSE_TOO_LARGE")
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise RuntimeError("EXPECTED_JSON_OBJECT")
        return data
    finally:
        conn.close()


def _probe_health(port: int) -> bool:
    try:
        health = _get_json(port, "/health")
        return health.get("status") == "ok" and health.get("server") == "hh-agent-web"
    except (OSError, ValueError, RuntimeError, http.client.HTTPException):
        return False


def _ensure_docker_running(port: int) -> dict[str, Any]:
    if _probe_health(port):
        return {"attempted": False, "healthy": True}
    launcher = ROOT / "start-docker.ps1"
    if not launcher.is_file():
        return {"attempted": False, "healthy": False, "error": "launcher_missing"}
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(launcher), "-NoBuild"],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            timeout=180,
        )
    except (OSError, subprocess.SubprocessError):
        return {"attempted": True, "healthy": False, "error": "launcher_failed"}
    healthy = proc.returncode == 0 and _probe_health(port)
    return {"attempted": True, "healthy": healthy, "returncode": proc.returncode}


def _safe_inbox(raw: dict[str, Any]) -> dict[str, Any]:
    keys = ("state", "pending", "processed", "duplicates", "invalid", "retrying")
    return {k: raw.get(k) for k in keys if k in raw}


def _safe_pending_items(state_payload: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    funnel_raw = state_payload.get("funnel") if isinstance(state_payload.get("funnel"), dict) else {}
    funnel = {
        "total_vacancies": funnel_raw.get("total_vacancies", 0),
        "by_state": funnel_raw.get("by_state", {}),
        "counted_last_24h": funnel_raw.get("counted_last_24h", 0),
        "manual_queue_size": funnel_raw.get("manual_queue_size", 0),
    }
    age_by_id: dict[str, float] = {}
    kanban = state_payload.get("kanban") if isinstance(state_payload.get("kanban"), dict) else {}
    columns = kanban.get("columns") if isinstance(kanban.get("columns"), dict) else {}
    for cards in columns.values():
        if not isinstance(cards, list):
            continue
        for card in cards:
            if isinstance(card, dict) and isinstance(card.get("vacancy_id"), str):
                age_val = card.get("age_hours")
                if isinstance(age_val, (int, float)):
                    age_by_id[card["vacancy_id"]] = float(age_val)

    pending: list[dict[str, Any]] = []
    review_items = state_payload.get("review_items") if isinstance(state_payload.get("review_items"), list) else []
    for item in review_items:
        if not isinstance(item, dict):
            continue
        st = str(item.get("state") or "")
        if st not in {"AWAITING_APPROVAL", "PAUSED_HUMAN_ACTION"}:
            continue
        vid = str(item.get("vacancy_id") or "")
        age_hours = age_by_id.get(vid, 0.0)
        pending.append(
            {
                "vacancy_id": vid,
                "state": st,
                "judge_score": item.get("judge_score"),
                "age_hours": round(age_hours, 1),
                "stale_over_24h": age_hours >= 24.0,
            }
        )
    return funnel, pending


def _docker_exec_json(container: str, cmd: list[str], *, timeout: int = 60) -> dict[str, Any]:
    proc = subprocess.run(
        ["docker", "exec", container, *cmd],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"DOCKER_EXEC_EXIT_{proc.returncode}")
    data = json.loads(proc.stdout)
    if not isinstance(data, dict):
        raise RuntimeError("EXPECTED_JSON_OBJECT")
    return data


def _write_atomic_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".part")
    data = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    tmp.write_text(data, encoding="utf-8", newline="\n")
    os.replace(tmp, path)


def run_auto_cycle(
    *,
    port: int = 8787,
    env_file: Path = ROOT / ".env",
    container: str = "deploy-hh-agent-web-1",
    ensure_docker: bool = False,
    purge_expired: bool = False,
    retention_days: int = 14,
    restore_drill: bool = False,
    no_docker_exec: bool = False,
    skip_clients: bool = False,
    require_backup: bool = True,
    out_path: Path | None = None,
) -> dict[str, Any]:
    """Выполняет полный Zero-PII цикл обслуживания без автоодобрения и без автоотправки."""
    if retention_days < 0:
        raise ValueError("retention_days must be non-negative")
    self_heal = _ensure_docker_running(port) if ensure_docker else {"attempted": False, "healthy": _probe_health(port)}
    client_mode = "none" if skip_clients else "all"
    runtime = check_runtime.diagnose(port, client_mode, env_file, require_backup=require_backup)
    api_advisory = hh_api_access_advisory(has_oauth_token=bool(runtime.get("hh_token_present")))

    inbox: dict[str, Any] = {"state": "unavailable"}
    funnel: dict[str, Any] = {"total_vacancies": 0, "by_state": {}, "counted_last_24h": 0, "manual_queue_size": 0}
    pending_review: list[dict[str, Any]] = []
    ghost_jobs: dict[str, Any] = {"scanned": 0, "flagged": 0}
    readiness_2027: dict[str, Any] = {"available": False}
    snapshot_ok = False

    token = read_mcp_token(env_file) if env_file.is_file() else ""
    if runtime.get("dashboard") == "ok" and token:
        try:
            inbox = _safe_inbox(_get_json(port, "/api/inbox/status", token))
            state_payload = _get_json(port, "/api/state", token)
            funnel, pending_review = _safe_pending_items(state_payload)
            ghost_raw = _get_json(port, "/api/ghost-jobs/scan", token)
            ghost_jobs = {
                "scanned": int(ghost_raw.get("scanned") or 0),
                "flagged": int(ghost_raw.get("flagged") or 0),
            }
            snapshot_ok = True
        except (OSError, ValueError, TypeError, RuntimeError, http.client.HTTPException):
            snapshot_ok = False
        try:
            r27 = _get_json(port, "/api/readiness-2027", token)
            prov = r27.get("model_provenance") if isinstance(r27.get("model_provenance"), dict) else {}
            ov = r27.get("oversight_summary") if isinstance(r27.get("oversight_summary"), dict) else {}
            sg = r27.get("screening_gaps") if isinstance(r27.get("screening_gaps"), dict) else {}
            readiness_2027 = {
                "available": True,
                "mrot": r27.get("mrot"),
                "model_provenance": {
                    "origin_tier": prov.get("origin_tier"),
                    "is_local": prov.get("is_local"),
                    "ru_cloud_allowlisted": prov.get("ru_cloud_allowlisted"),
                },
                "oversight_summary": {
                    "summary": ov.get("summary"),
                    "merkle_tree_size": ov.get("merkle_tree_size"),
                    "log_sha256": ov.get("log_sha256"),
                },
                "screening_gaps": {
                    "checked_cards": sg.get("checked_cards"),
                    "cards_with_gaps": sg.get("cards_with_gaps"),
                },
            }
        except (OSError, ValueError, TypeError, RuntimeError, http.client.HTTPException):
            readiness_2027 = {"available": False}

    integrity: dict[str, Any] = {"checked": False}
    integrity_ok = True
    if not no_docker_exec:
        try:
            raw_cons = _docker_exec_json(container, ["hh-agent", "verify-consistency", "--db", _DEFAULT_DB])
            integrity = {
                "checked": True,
                "ok": bool(raw_cons.get("ok")),
                "audit_chain_ok": bool(raw_cons.get("audit_chain_ok")),
                "state_event_consistency_ok": bool(raw_cons.get("state_event_consistency_ok")),
                "merkle_tree_size": raw_cons.get("merkle_tree_size"),
                "merkle_root_sha256": raw_cons.get("merkle_root_sha256"),
            }
            integrity_ok = bool(integrity["ok"])
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
            integrity = {"checked": True, "ok": False, "error": "verify_consistency_failed"}
            integrity_ok = False

    purge_result: dict[str, Any] = {"executed": False}
    if purge_expired and not no_docker_exec:
        try:
            proc = subprocess.run(
                ["docker", "exec", container, "hh-agent", "purge", "--db", _DEFAULT_DB, "--retention-days", str(retention_days)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=60,
            )
            purge_result = {"executed": True, "ok": proc.returncode == 0, "retention_days": retention_days}
        except (OSError, subprocess.SubprocessError):
            purge_result = {"executed": True, "ok": False, "error": "purge_failed"}

    drill: dict[str, Any] = {"executed": False}
    drill_ok = True
    if restore_drill and not no_docker_exec:
        try:
            drill_raw = _docker_exec_json(container, ["python", "-I", "-B", "-c", _CONTAINER_DRILL_CODE], timeout=90)
            drill = {"executed": True, **drill_raw}
            drill_ok = bool(drill_raw.get("ok"))
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
            drill = {"executed": True, "ok": False, "error": "restore_drill_failed", "touched_live_workspace": False}
            drill_ok = False

    hitl_enforced = bool(runtime.get("manual_submission", False))
    purge_ok = (not purge_result.get("executed")) or bool(purge_result.get("ok"))
    ok = bool(runtime.get("ok") and snapshot_ok and hitl_enforced and integrity_ok and purge_ok and drill_ok)

    report: dict[str, Any] = {
        "schema_version": "hh-agent-auto-cycle/v1",
        "version": __version__,
        "checked_at_utc": datetime.now(UTC).isoformat(),
        "zero_pii": True,
        "ok": ok,
        "hitl_enforced": hitl_enforced,
        "self_heal": self_heal,
        "runtime": runtime,
        "api_pivot": {
            "policy_effective_date": api_advisory["policy_effective_date"],
            "days_until_cutoff": api_advisory["days_until_cutoff"],
            "status": api_advisory["status"],
        },
        "inbox": inbox,
        "funnel": funnel,
        "pending_review_count": len(pending_review),
        "pending_review": pending_review,
        "ghost_jobs": ghost_jobs,
        "readiness_2027": readiness_2027,
        "integrity": integrity,
        "purge": purge_result,
        "restore_drill": drill,
    }
    if out_path is not None:
        _write_atomic_json(out_path, report)
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument("--env-file", type=Path, default=ROOT / ".env")
    parser.add_argument("--container", default="deploy-hh-agent-web-1")
    parser.add_argument("--ensure-docker", action="store_true")
    parser.add_argument("--purge-expired", action="store_true")
    parser.add_argument("--retention-days", type=int, default=14)
    parser.add_argument("--restore-drill", action="store_true")
    parser.add_argument("--no-docker-exec", action="store_true")
    parser.add_argument("--skip-clients", action="store_true")
    parser.add_argument("--no-require-backup", action="store_true")
    parser.add_argument("--out", type=Path, default=ROOT / "outputs" / "auto_cycle_latest.json")
    args = parser.parse_args(argv)
    if not 1 <= args.port <= 65535:
        parser.error("Invalid port")
    report = run_auto_cycle(
        port=args.port,
        env_file=args.env_file,
        container=args.container,
        ensure_docker=args.ensure_docker,
        purge_expired=args.purge_expired,
        retention_days=args.retention_days,
        restore_drill=args.restore_drill,
        no_docker_exec=args.no_docker_exec,
        skip_clients=args.skip_clients,
        require_backup=not args.no_require_backup,
        out_path=args.out,
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
