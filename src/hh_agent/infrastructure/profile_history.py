"""Замена локального профиля и история сохранённых версий."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import tempfile
import threading
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from hh_agent.domain.errors import DraftChangedError
from hh_agent.domain.models import CandidateProfile

from .loaders import candidate_profile_from_dict

_LOCK = threading.RLock()
_HISTORY_LIMIT = 10
# До v1.12 включительно идентификатор содержал только секунды и 12 знаков контрольной суммы.
_ID = re.compile(r"[0-9]{8}T[0-9]{6}(?:Z_[0-9a-f]{12}|\.[0-9]{6}Z_[0-9a-f]{64})")


def file_revision(path: str | Path) -> str | None:
    """Отсутствующий файл отличается от пустого. Остальные ошибки чтения прерывают импорт."""
    try:
        with Path(path).open("rb") as stream:
            return hashlib.file_digest(stream, "sha256").hexdigest()
    except FileNotFoundError:
        return None


def _snapshot_dir(target: Path) -> Path:
    directory = target.parent / f".{target.stem}_snapshots"
    if directory.is_symlink() or directory.is_junction():
        raise ValueError("Каталог версий профиля не должен быть ссылкой.")
    return directory


def _timestamp(snapshot_id: str) -> datetime:
    if not _ID.fullmatch(snapshot_id):
        raise ValueError("Некорректный идентификатор снимка")
    stamp = snapshot_id.partition("_")[0]
    fmt = "%Y%m%dT%H%M%S.%fZ" if "." in stamp else "%Y%m%dT%H%M%SZ"
    return datetime.strptime(stamp, fmt).replace(tzinfo=UTC)


def _metadata(snapshot_id: str, raw: bytes) -> dict[str, Any]:
    created = _timestamp(snapshot_id)
    digest = hashlib.sha256(raw).hexdigest()
    if not digest.startswith(snapshot_id.partition("_")[2]):
        raise ValueError("Содержимое версии профиля не соответствует контрольной сумме.")
    return {"snapshot_id": snapshot_id, "created_at": created.isoformat(), "sha256": digest, "bytes": len(raw)}


def list_profile_snapshots(profile_path: str | Path) -> list[dict[str, Any]]:
    """Метаданные читаемых версий от новых к старым. Посторонние файлы не участвуют в ротации."""
    with _LOCK:
        directory = _snapshot_dir(Path(profile_path))
        items = []
        for path in directory.glob("*.json"):
            if not _ID.fullmatch(path.stem) or path.is_symlink() or not path.is_file():
                continue
            try:
                items.append(_metadata(path.stem, path.read_bytes()))
            except (ValueError, FileNotFoundError):
                continue
        return sorted(items, key=lambda item: item["created_at"], reverse=True)


@contextmanager
def _stage(directory: Path, raw: bytes) -> Iterator[Path]:
    directory.mkdir(parents=True, exist_ok=True)
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(mode="wb", prefix=".profile-", dir=directory, delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        yield temporary
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _prepare_snapshot(
    target: Path,
    raw: bytes,
    existing: list[dict[str, Any]],
) -> tuple[dict[str, Any], Path | None]:
    digest = hashlib.sha256(raw).hexdigest()
    if existing and existing[0]["sha256"] == digest:
        return existing[0], None
    now = datetime.now(UTC)
    if existing:
        latest = datetime.fromisoformat(existing[0]["created_at"])
        now = max(now, latest + timedelta(microseconds=1))
    snapshot_id = f"{now:%Y%m%dT%H%M%S.%fZ}_{digest}"
    directory = _snapshot_dir(target)
    path = directory / f"{snapshot_id}.json"
    if path.exists() or path.is_symlink():
        raise DraftChangedError("Версия с такой датой уже существует. Повторите сравнение.")
    with _stage(directory, raw) as temporary:
        os.replace(temporary, path)
    return _metadata(snapshot_id, raw), path


def _prune(directory: Path, stale: list[dict[str, Any]]) -> None:
    for item in stale:
        path = directory / f"{item['snapshot_id']}.json"
        try:
            if not path.is_symlink() and file_revision(path) == item["sha256"]:
                path.unlink()
        except OSError:
            logging.getLogger(__name__).warning("Не удалось удалить старую версию профиля.")


def save_profile_snapshot(profile_path: str | Path, *, max_snapshots: int = _HISTORY_LIMIT) -> dict[str, Any] | None:
    """Снимок без изменения рабочего профиля, в том числе перед восстановлением из ZIP."""
    target = Path(profile_path)
    with _LOCK:
        if not target.is_file():
            return None
        existing = list_profile_snapshots(target)
        info, created = _prepare_snapshot(target, target.read_bytes(), existing)
        _prune(_snapshot_dir(target), existing[max(1, max_snapshots) - int(created is not None) :])
        return info


def _replace_profile(target: Path, raw: bytes, expected_revision: str | None, keep_snapshot: bool = True) -> None:
    with _LOCK, _stage(target.parent, raw) as temporary:
        try:
            previous = target.read_bytes()
        except FileNotFoundError:
            previous = None
        revision = hashlib.sha256(previous).hexdigest() if previous is not None else None
        if revision != expected_revision:
            raise DraftChangedError("Файл профиля изменился. Повторите сравнение перед заменой.")
        if previous == raw:
            return

        created = None
        directory = _snapshot_dir(target)
        new_dir = not directory.exists()
        try:
            if keep_snapshot and previous is not None:
                existing = list_profile_snapshots(target)
                _, created = _prepare_snapshot(target, previous, existing)
            if file_revision(target) != revision:
                raise DraftChangedError("Профиль изменился во время сохранения. Повторите сравнение.")
            os.replace(temporary, target)
        except BaseException:
            if created is not None:
                created.unlink(missing_ok=True)
            if new_dir:
                with suppress(OSError):
                    directory.rmdir()
            raise
        # Не удаляем старые снимки до успешной замены. Ошибка очистки не отменяет сохранение.
        if created is not None:
            _prune(directory, existing[_HISTORY_LIMIT - 1 :])


@dataclass(frozen=True)
class ProfileSnapshot:
    snapshot_id: str
    profile: CandidateProfile
    raw: bytes

    def restore(self, target: Path, *, expected_revision: str | None) -> dict[str, Any]:
        """Возвращает ровно те байты, из которых был разобран профиль."""
        _replace_profile(target, self.raw, expected_revision)
        return {
            "restored_snapshot_id": self.snapshot_id,
            "revision": hashlib.sha256(self.raw).hexdigest(),
            "slots_count": len(self.profile.resume_slots),
            "facts_count": len(self.profile.evidence_facts),
        }


def read_profile_snapshot(profile_path: str | Path, snapshot_id: str) -> ProfileSnapshot:
    snapshot_id = snapshot_id.strip()
    _timestamp(snapshot_id)
    path = _snapshot_dir(Path(profile_path)) / f"{snapshot_id}.json"
    if path.is_symlink() or not path.is_file():
        raise ValueError("Версия профиля не найдена. Обновите список.")
    raw = path.read_bytes()
    _metadata(snapshot_id, raw)
    try:
        restored = candidate_profile_from_dict(json.loads(raw.decode("utf-8")))
    except (ValueError, KeyError, TypeError, AttributeError, OverflowError) as exc:
        raise ValueError("Не удалось прочитать профиль из выбранной версии.") from exc
    return ProfileSnapshot(snapshot_id, restored, raw)


def rollback_profile_snapshot(
    profile_path: str | Path,
    snapshot_id: str,
    *,
    expected_revision: str | None = None,
) -> dict[str, Any]:
    target = Path(profile_path)
    if expected_revision is None:
        expected_revision = file_revision(target)
    return read_profile_snapshot(target, snapshot_id).restore(target, expected_revision=expected_revision)


def save_profile_json(
    profile: CandidateProfile,
    out_path: str | Path,
    *,
    expected_revision: str | None = None,
    keep_snapshot: bool = True,
) -> Path:
    """Создаёт новый файл или заменяет указанную ревизию профиля."""
    payload = {
        "candidate_id": profile.candidate_id,
        "full_name": profile.full_name,
        "email": profile.email,
        "phone": profile.phone,
        "telegram": profile.telegram,
        "city": profile.city,
        "metro": profile.metro,
        "education": profile.education,
        "total_years_experience": profile.total_years_experience,
        "gosuslugi_verified": profile.gosuslugi_verified,
        "verified_skills": [{"skill": vs.skill, "source": vs.source.value} for vs in profile.verified_skills],
        "experience_variants": [
            {
                "variant_id": v.variant_id,
                "company": v.company,
                "role_title": v.role_title,
                "version_label": v.version_label,
                "start_date": v.start_date,
                "end_date": v.end_date,
                "is_own_project": v.is_own_project,
            }
            for v in profile.experience_variants
        ],
        "resume_slots": [
            {
                "resume_id": s.resume_id,
                "title": s.title,
                "professional_role": s.professional_role,
                "visible_to_all": s.visible_to_all,
                "experience_variant_ids": list(s.experience_variant_ids),
                "key_skills": list(s.key_skills),
                "work_format": s.work_format,
                "desired_salary_rub": s.desired_salary_rub,
                "updated_at": s.updated_at.isoformat(),
            }
            for s in profile.resume_slots
        ],
        "evidence_facts": [
            {
                "fact_id": f.fact_id,
                "experience_variant_id": f.experience_variant_id,
                "category": f.category,
                "exact_claim": f.exact_claim,
                "personal_role": f.personal_role,
                "skills": list(f.skills),
                "years_of_experience": f.years_of_experience,
                "verification_status": f.verification_status.value,
            }
            for f in profile.evidence_facts
        ],
    }
    target = Path(out_path)
    serialized = json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    _replace_profile(target, serialized.encode("utf-8"), expected_revision, keep_snapshot)
    return target
