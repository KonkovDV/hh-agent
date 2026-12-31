"""Учения по восстановлению резервной копии hh-agent во временном каталоге (Zero-PII)."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from hh_agent.domain.errors import HHAgentError  # noqa: E402
from hh_agent.infrastructure.backup import restore_workspace_backup  # noqa: E402
from hh_agent.infrastructure.loaders import load_candidate_profile  # noqa: E402
from hh_agent.infrastructure.storage_sqlite import SQLiteStateRepository  # noqa: E402


def find_latest_backup(backup_dir: Path) -> Path:
    candidates = sorted(
        [*backup_dir.glob("hh-agent-daily-v1/day-*.zip"), *backup_dir.glob("day-*.zip")],
        key=lambda p: p.stat().st_mtime_ns,
        reverse=True,
    )
    if not candidates:
        raise FileNotFoundError("В указанном каталоге не найдены архивы day-*.zip")
    return candidates[0]


def run_restore_drill(backup_path: Path) -> dict[str, Any]:
    """Восстанавливает архив в новый temp-каталог и проверяет целостность журнала и профиля."""
    started = time.perf_counter()
    backup_sha256 = hashlib.sha256(backup_path.read_bytes()).hexdigest()
    with tempfile.TemporaryDirectory(prefix="hh-restore-drill-") as tmp:
        tmp_dir = Path(tmp)
        temp_db = tmp_dir / "drill.db"
        temp_profile = tmp_dir / "drill_profile.json"
        restored = restore_workspace_backup(backup_path, temp_db, profile_path=temp_profile)
        with SQLiteStateRepository(temp_db) as repo:
            chain_ok, event_count, _ = repo.verify_audit_chain()
            consistent, _ = repo.verify_state_event_consistency()
            merkle_root, merkle_size = repo.get_audit_merkle_root()
        profile_included = temp_profile.is_file()
        if profile_included:
            load_candidate_profile(temp_profile)
        ok = bool(chain_ok and consistent)
        elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)
        return {
            "ok": ok,
            "drill_passed": ok,
            "backup_sha256": backup_sha256,
            "created_day_utc": restored["created_day_utc"],
            "profile_included": profile_included,
            "audit_events": event_count,
            "state_event_consistency_ok": consistent,
            "merkle_tree_size": merkle_size,
            "merkle_root_sha256": merkle_root,
            "touched_live_workspace": False,
            "elapsed_ms": elapsed_ms,
        }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--backup", type=Path, help="Путь к .zip архиву резервной копии")
    group.add_argument("--backup-dir", type=Path, help="Каталог с ежедневными копиями day-*.zip")
    args = parser.parse_args(argv)
    try:
        target = args.backup if args.backup is not None else find_latest_backup(args.backup_dir)
        report = run_restore_drill(target)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, HHAgentError):
        print(
            json.dumps(
                {
                    "ok": False,
                    "drill_passed": False,
                    "error": "restore_drill_failed",
                    "touched_live_workspace": False,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 1
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
