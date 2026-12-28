"""Портативное резервное копирование и верифицированное восстановление рабочего пространства (stdlib)."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import sqlite3
import tempfile
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from hh_agent import __version__
from hh_agent.domain.errors import SecurityViolationError

from .loaders import load_candidate_profile
from .runtime_config import save_profile_snapshot
from .storage_sqlite import SQLiteStateRepository

_ALLOWED_ARCHIVE_FILES: frozenset[str] = frozenset(
    {"manifest.json", "hh_agent.db", "candidate_profile.json"}
)
_MAX_UNCOMPRESSED_BYTES = 64 * 1024 * 1024


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _hot_copy_sqlite(src_db: Path, dst_db: Path) -> None:
    """WAL-безопасное онлайн-копирование SQLite через встроенный Backup API."""
    dst_db.parent.mkdir(parents=True, exist_ok=True)
    with (
        contextlib.closing(sqlite3.connect(str(src_db))) as src_conn,
        contextlib.closing(sqlite3.connect(str(dst_db))) as dst_conn,
    ):
        src_conn.backup(dst_conn)


def export_workspace_backup(
    db_path: str | Path,
    out_zip_path: str | Path,
    *,
    profile_path: str | Path | None = None,
) -> dict[str, Any]:
    """Создаёт портативный `.zip` бэкап SQLite (WAL-safe) и профиля с SHA-256 манифестом."""
    src_db = Path(db_path)
    if not src_db.is_file():
        raise FileNotFoundError(f"База данных не найдена: {src_db}")

    out_zip = Path(out_zip_path)
    out_zip.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="hh-backup-") as tmp:
        tmp_dir = Path(tmp)
        staged_db = tmp_dir / "hh_agent.db"
        _hot_copy_sqlite(src_db, staged_db)
        db_bytes = staged_db.read_bytes()

        with SQLiteStateRepository(staged_db) as repo:
            chain_ok, chain_cnt, _ = repo.verify_audit_chain()
            cons_ok, mismatches = repo.verify_state_event_consistency()
            merkle_hex, tree_size = repo.get_audit_merkle_root()
        if not chain_ok or not cons_ok:
            raise ValueError(
                f"Отказ бэкапа: нарушена целостность БД (audit_chain_ok={chain_ok}, consistency_ok={cons_ok})"
            )

        entries: list[tuple[str, bytes]] = [("hh_agent.db", db_bytes)]
        files_meta: dict[str, dict[str, Any]] = {
            "hh_agent.db": {"sha256": _sha256_bytes(db_bytes), "bytes": len(db_bytes)},
        }

        if profile_path is not None and Path(profile_path).is_file():
            prof_p = Path(profile_path)
            # Проверяем валидность профиля перед включением в архив.
            load_candidate_profile(prof_p)
            prof_bytes = prof_p.read_bytes()
            entries.append(("candidate_profile.json", prof_bytes))
            files_meta["candidate_profile.json"] = {
                "sha256": _sha256_bytes(prof_bytes),
                "bytes": len(prof_bytes),
            }

        manifest: dict[str, Any] = {
            "format": "hh-agent-workspace-backup-v1",
            "version": __version__,
            "created_at": datetime.now(UTC).isoformat(),
            "files": files_meta,
            "integrity": {
                "audit_chain_ok": chain_ok,
                "audit_events": chain_cnt,
                "state_event_consistency_ok": cons_ok,
                "mismatches": mismatches,
                "merkle_root_sha256": merkle_hex,
                "merkle_tree_size": tree_size,
            },
        }
        manifest_bytes = (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8")

        temporary: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="wb", prefix=".backup-", dir=out_zip.parent, delete=False,
            ) as stream:
                temporary = Path(stream.name)
                with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                    for name, data in [("manifest.json", manifest_bytes), *entries]:
                        info = zipfile.ZipInfo(filename=name, date_time=(2026, 1, 1, 0, 0, 0))
                        info.compress_type = zipfile.ZIP_DEFLATED
                        zf.writestr(info, data)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, out_zip)
        except Exception:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
            raise

    return {
        "out_zip": str(out_zip.resolve()),
        "files": sorted(files_meta.keys()),
        "integrity": manifest["integrity"],
    }


def restore_workspace_backup(
    zip_path: str | Path,
    db_path: str | Path,
    *,
    profile_path: str | Path | None = None,
) -> dict[str, Any]:
    """Верифицирует SHA-256 и целостность архива, затем атомарно восстанавливает БД и профиль."""
    archive_path = Path(zip_path)
    if not archive_path.is_file():
        raise FileNotFoundError(f"Архив резервной копии не найден: {archive_path}")

    with zipfile.ZipFile(archive_path, "r") as zf:
        infos = zf.infolist()
        if not infos:
            raise ValueError("Пустой архив резервной копии")
        total_size = 0
        payloads: dict[str, bytes] = {}
        for info in infos:
            name = info.filename
            if name not in _ALLOWED_ARCHIVE_FILES or info.is_dir() or ".." in name or "/" in name or "\\" in name:
                raise SecurityViolationError(f"Недопустимая запись в архиве бэкапа: {name!r}")
            total_size += info.file_size
            if total_size > _MAX_UNCOMPRESSED_BYTES:
                raise SecurityViolationError("Архив бэкапа превышает допустимый размер 64 МиБ")
            payloads[name] = zf.read(info)

    if "manifest.json" not in payloads or "hh_agent.db" not in payloads:
        raise ValueError("В архиве бэкапа отсутствуют обязательные manifest.json или hh_agent.db")

    manifest = json.loads(payloads["manifest.json"].decode("utf-8"))
    if manifest.get("format") != "hh-agent-workspace-backup-v1":
        raise ValueError("Неподдерживаемый формат резервной копии")

    declared_files = manifest.get("files")
    if not isinstance(declared_files, dict) or "hh_agent.db" not in declared_files:
        raise ValueError("Некорректный список файлов в manifest.json")

    for fname, meta in declared_files.items():
        if fname not in payloads:
            raise ValueError(f"В архиве отсутствует заявленный файл: {fname}")
        actual_hash = _sha256_bytes(payloads[fname])
        if actual_hash != meta.get("sha256"):
            raise SecurityViolationError(f"Контрольная сумма файла {fname} не совпадает с manifest.json")

    # Проверяем восстановленную БД и профиль во временной директории до записи.
    with tempfile.TemporaryDirectory(prefix="hh-restore-") as tmp:
        tmp_dir = Path(tmp)
        staged_db = tmp_dir / "hh_agent.db"
        staged_db.write_bytes(payloads["hh_agent.db"])
        with SQLiteStateRepository(staged_db) as repo:
            chain_ok, chain_cnt, _ = repo.verify_audit_chain()
            cons_ok, mismatches = repo.verify_state_event_consistency()
            merkle_hex, tree_size = repo.get_audit_merkle_root()
        if not chain_ok or not cons_ok:
            raise ValueError(
                f"Отказ восстановления: архивная БД повреждена (audit_chain_ok={chain_ok}, consistency_ok={cons_ok})"
            )

        expected_merkle = (manifest.get("integrity") or {}).get("merkle_root_sha256")
        if expected_merkle and merkle_hex != expected_merkle:
            raise SecurityViolationError("Корень Меркла восстановленной БД не совпадает с manifest.json")

        restored_profile = False
        if profile_path is not None and "candidate_profile.json" in payloads:
            staged_prof = tmp_dir / "candidate_profile.json"
            staged_prof.write_bytes(payloads["candidate_profile.json"])
            load_candidate_profile(staged_prof)
            restored_profile = True

        # Атомарная запись БД (и очистка устаревших WAL/SHM sidecar-файлов)
        target_db = Path(db_path)
        target_db.parent.mkdir(parents=True, exist_ok=True)
        tmp_db_target: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="wb", prefix=".restore-db-", dir=target_db.parent, delete=False,
            ) as stream:
                tmp_db_target = Path(stream.name)
                stream.write(payloads["hh_agent.db"])
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(tmp_db_target, target_db)
            for suffix in ("-wal", "-shm"):
                Path(f"{target_db}{suffix}").unlink(missing_ok=True)
        except Exception:
            if tmp_db_target is not None:
                tmp_db_target.unlink(missing_ok=True)
            raise

        if restored_profile and profile_path is not None:
            target_prof = Path(profile_path)
            target_prof.parent.mkdir(parents=True, exist_ok=True)
            if target_prof.is_file():
                save_profile_snapshot(target_prof)
            tmp_prof_target: Path | None = None
            try:
                with tempfile.NamedTemporaryFile(
                    mode="wb", prefix=".restore-prof-", dir=target_prof.parent, delete=False,
                ) as stream:
                    tmp_prof_target = Path(stream.name)
                    stream.write(payloads["candidate_profile.json"])
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(tmp_prof_target, target_prof)
            except Exception:
                if tmp_prof_target is not None:
                    tmp_prof_target.unlink(missing_ok=True)
                raise

    return {
        "restored_db": str(Path(db_path).resolve()),
        "restored_profile": str(Path(profile_path).resolve()) if (restored_profile and profile_path) else None,
        "audit_events": chain_cnt,
        "merkle_root_sha256": merkle_hex,
        "merkle_tree_size": tree_size,
        "mismatches": mismatches,
    }
