"""Портативное резервное копирование и верифицированное восстановление рабочего пространства (stdlib)."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import sqlite3
import tempfile
import zipfile
import zlib
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from hh_agent import __version__
from hh_agent.domain.errors import SecurityViolationError

from .loaders import load_candidate_profile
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
        contextlib.closing(sqlite3.connect(src_db.resolve().as_uri() + "?mode=ro", uri=True)) as src_conn,
        contextlib.closing(sqlite3.connect(str(dst_db))) as dst_conn,
    ):
        src_conn.backup(dst_conn)


def _check_database(db: Path) -> dict[str, Any]:
    # Inspect the snapshot before opening the repository, which can initialise an empty database.
    try:
        with contextlib.closing(sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
            tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if not {"vacancies", "applications", "state_events"} <= tables:
                raise ValueError("В копии отсутствуют обязательные таблицы hh-agent")
            if conn.execute("PRAGMA quick_check").fetchone() != ("ok",) or conn.execute("PRAGMA foreign_key_check").fetchone():
                raise ValueError("Не пройдена проверка целостности SQLite")
        with SQLiteStateRepository(db) as repo:
            chain_ok, count, _ = repo.verify_audit_chain()
            consistent, mismatches = repo.verify_state_event_consistency()
            root, size = repo.get_audit_merkle_root()
    except sqlite3.Error as exc:
        raise ValueError("Не удалось прочитать базу резервной копии") from exc
    if not chain_ok or not consistent:
        raise ValueError("Состояния откликов и журнал не согласованы")
    return {
        "audit_chain_ok": chain_ok, "audit_events": count, "state_event_consistency_ok": consistent,
        "mismatches": mismatches, "merkle_root_sha256": root, "merkle_tree_size": size,
    }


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
    reserved = [src_db, *(Path(f"{src_db}{suffix}") for suffix in ("-wal", "-shm", "-journal"))]
    if profile_path is not None:
        reserved.append(Path(profile_path))
    if any(out_zip.resolve() == path.resolve() for path in reserved):
        raise ValueError("Путь архива совпадает с файлом рабочего пространства")
    out_zip.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="hh-backup-") as tmp:
        tmp_dir = Path(tmp)
        staged_db = tmp_dir / "hh_agent.db"
        _hot_copy_sqlite(src_db, staged_db)
        if staged_db.stat().st_size > _MAX_UNCOMPRESSED_BYTES:
            raise ValueError("База превышает допустимый размер копии 64 МиБ")
        integrity = _check_database(staged_db)
        db_bytes = staged_db.read_bytes()

        entries: list[tuple[str, bytes]] = [("hh_agent.db", db_bytes)]
        files_meta: dict[str, dict[str, Any]] = {
            "hh_agent.db": {"sha256": _sha256_bytes(db_bytes), "bytes": len(db_bytes)},
        }

        if profile_path is not None and Path(profile_path).is_file():
            prof_p = Path(profile_path)
            if prof_p.stat().st_size + len(db_bytes) > _MAX_UNCOMPRESSED_BYTES:
                raise ValueError("Профиль и база превышают допустимый размер копии 64 МиБ")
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
            "integrity": integrity,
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
            verify_workspace_backup(temporary)
            os.replace(temporary, out_zip)
        except Exception:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
            raise

    return {
        "out_zip": str(out_zip.resolve()),
        "files": sorted(files_meta.keys()),
        "integrity": integrity,
        "restore_verified": True,
    }


def _read_payloads(archive: Path) -> tuple[dict[str, bytes], dict[str, Any], str]:
    payloads: dict[str, bytes] = {}
    total_size = 0
    try:
        with zipfile.ZipFile(archive, "r") as zf:
            for info in zf.infolist():
                name = info.filename
                if name not in _ALLOWED_ARCHIVE_FILES or name in payloads or info.orig_filename != name:
                    raise SecurityViolationError("Недопустимая запись в архиве бэкапа или повтор имени")
                if info.flag_bits & 1 or info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                    raise ValueError("Неподдерживаемый тип записи ZIP")
                total_size += info.file_size
                if total_size > _MAX_UNCOMPRESSED_BYTES:
                    raise SecurityViolationError("Архив бэкапа превышает допустимый размер 64 МиБ")
                payloads[name] = zf.read(info)
    except (zipfile.BadZipFile, zlib.error, EOFError) as exc:
        raise ValueError("Повреждённый архив резервной копии") from exc
    if "manifest.json" not in payloads or "hh_agent.db" not in payloads:
        raise ValueError("В архиве бэкапа отсутствуют обязательные manifest.json или hh_agent.db")

    manifest = json.loads(payloads.pop("manifest.json").decode("utf-8"))
    if not isinstance(manifest, dict) or manifest.get("format") != "hh-agent-workspace-backup-v1":
        raise ValueError("Неподдерживаемый формат резервной копии")
    declared = manifest.get("files")
    if not isinstance(declared, dict) or set(declared) != payloads.keys():
        raise SecurityViolationError("Список файлов в manifest.json не совпадает с архивом")
    for name, data in payloads.items():
        meta = declared[name]
        if not isinstance(meta, dict) or _sha256_bytes(data) != meta.get("sha256"):
            raise SecurityViolationError(f"Контрольная сумма файла {name} не совпадает с manifest.json")
        if type(meta.get("bytes")) is not int or len(data) != meta["bytes"]:
            raise SecurityViolationError(f"Размер файла {name} не совпадает с manifest.json")
    integrity = manifest.get("integrity")
    if not isinstance(integrity, dict):
        raise SecurityViolationError("Нет данных о целостности базы в manifest.json")
    created = datetime.fromisoformat(str(manifest.get("created_at", "")))
    if created.tzinfo is None:
        raise ValueError("Время создания копии не содержит часового пояса")
    return payloads, integrity, created.astimezone(UTC).date().isoformat()


def _publish_new(files: dict[Path, bytes]) -> None:
    """Prepare both writes first. Exclusive links cannot overwrite a concurrently created target."""
    with contextlib.ExitStack() as cleanup:
        staged: dict[Path, Path] = {}
        for target, data in files.items():
            target.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(prefix=".restore-", dir=target.parent, delete=False) as stream:
                temp = Path(stream.name)
                cleanup.callback(temp.unlink, missing_ok=True)
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            staged[target] = temp
        published: list[Path] = []
        try:
            for target, temp in staged.items():
                os.link(temp, target)
                published.append(target)
        except OSError:
            for target in published:
                if target.exists() and target.samefile(staged[target]):
                    target.unlink()
            raise


def restore_workspace_backup(
    zip_path: str | Path,
    db_path: str | Path,
    *,
    profile_path: str | Path | None = None,
) -> dict[str, Any]:
    """Восстанавливает в новые файлы. Никогда не заменяет работающую базу и её WAL."""
    payloads, expected, created_day = _read_payloads(Path(zip_path))
    target_db = Path(db_path)
    target_prof = Path(profile_path) if profile_path is not None and "candidate_profile.json" in payloads else None
    sidecars = [Path(f"{target_db}{s}") for s in ("-wal", "-shm", "-journal")]
    if target_prof and target_prof.resolve() in {path.resolve() for path in [target_db, *sidecars]}:
        raise ValueError("Нужны разные пути для базы и профиля")
    if target_db.exists() or any(p.exists() for p in sidecars) or (target_prof and target_prof.exists()):
        raise FileExistsError("Для восстановления укажите новые пути к базе и профилю в пустом каталоге")

    with tempfile.TemporaryDirectory(prefix="hh-restore-") as tmp:
        db = Path(tmp) / "hh_agent.db"
        db.write_bytes(payloads["hh_agent.db"])
        checked = _check_database(db)
        if any(type(expected.get(k)) is not type(v) or expected[k] != v for k, v in checked.items()):
            raise SecurityViolationError("Состояние журнала или корень Меркла не совпадает с manifest.json")
        if "candidate_profile.json" in payloads:
            profile = Path(tmp) / "candidate_profile.json"
            profile.write_bytes(payloads["candidate_profile.json"])
            try:
                load_candidate_profile(profile)
            except (KeyError, ValueError, TypeError, AttributeError) as exc:
                raise ValueError("Профиль в архиве не прошёл проверку") from exc

    targets = {target_db: payloads["hh_agent.db"]}
    if target_prof:
        targets[target_prof] = payloads["candidate_profile.json"]
    _publish_new(targets)
    return {
        "restored_db": str(target_db.resolve()),
        "created_day_utc": created_day,
        "restored_profile": str(target_prof.resolve()) if target_prof else None,
        **checked,
    }


def verify_workspace_backup(zip_path: str | Path) -> dict[str, Any]:
    """Пробное восстановление без обращения к рабочим файлам и без вывода данных профиля."""
    with tempfile.TemporaryDirectory(prefix="hh-verify-") as tmp:
        db = Path(tmp) / "recovered.db"
        profile = Path(tmp) / "recovered.json"
        result = restore_workspace_backup(zip_path, db, profile_path=profile)
        checked = _check_database(db)
        if any(result[key] != value for key, value in checked.items()):
            raise SecurityViolationError("Состояние журнала изменилось при пробном восстановлении")
        if profile.exists():
            load_candidate_profile(profile)
        return {"restore_verified": True, "profile_included": profile.exists(),
                "created_day_utc": result["created_day_utc"], "audit_events": checked["audit_events"]}
