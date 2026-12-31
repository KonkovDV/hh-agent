"""Локальный импортёр публичных JSON/CSV фидов карьерных страниц без OAuth и скрапинга.

Поддерживает нормализованные выгрузки карьерных страниц компаний (Open Career Index,
Greenhouse/Lever/Ashby-подобные схемы): дедупликация с отчётом created/matched/updated,
правило свежести и закрытие снятых вакансий (`WITHDRAWN`) без удаления истории откликов.
Никаких сетевых обращений: читается только локальный файл с проверкой symlinks и лимита размера.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import stat
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from hh_agent.domain.models import (
    ApplicationState,
    SalaryRange,
    Vacancy,
    parse_iso_dt,
    utc_now,
)
from hh_agent.domain.state_machine import ApplicationStateMachine
from hh_agent.safety.jcs_merkle import canonicalize_jcs
from hh_agent.safety.prompt_guard import safe_slug
from hh_agent.safety.url_guard import sanitize_external_action_url

from .storage_sqlite import SQLiteStateRepository

_MAX_FEED_BYTES = 16 * 1024 * 1024
_CLOSED_STATUSES = frozenset({"closed", "archived", "filled", "expired", "inactive", "removed"})
_WITHDRAWABLE_STATES = frozenset(
    {
        ApplicationState.DISCOVERED,
        ApplicationState.COOLDOWN_DEFERRED,
        ApplicationState.DRAFTED,
        ApplicationState.AWAITING_APPROVAL,
        ApplicationState.APPROVED,
        ApplicationState.PAUSED_HUMAN_ACTION,
    }
)


@dataclass(frozen=True)
class CareerFeedImportReport:
    """Zero-PII отчёт о дедупликации и свежести импорта (без локальных абсолютных путей)."""

    source_origin: str
    as_of: str
    max_age_days: int
    total_rows: int
    created_ids: tuple[str, ...]
    matched_unchanged_ids: tuple[str, ...]
    updated_ids: tuple[str, ...]
    closed_removed_ids: tuple[str, ...]
    stale_removed_ids: tuple[str, ...]
    invalid_rows: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "source_origin": self.source_origin,
            "as_of": self.as_of,
            "max_age_days": self.max_age_days,
            "total_rows": self.total_rows,
            "created_count": len(self.created_ids),
            "matched_unchanged_count": len(self.matched_unchanged_ids),
            "updated_count": len(self.updated_ids),
            "closed_removed_count": len(self.closed_removed_ids),
            "stale_removed_count": len(self.stale_removed_ids),
            "created_ids": list(self.created_ids),
            "matched_unchanged_ids": list(self.matched_unchanged_ids),
            "updated_ids": list(self.updated_ids),
            "closed_removed_ids": list(self.closed_removed_ids),
            "stale_removed_ids": list(self.stale_removed_ids),
            "invalid_rows": self.invalid_rows,
        }


def _read_regular_text(path: Path) -> str:
    if path.is_symlink() or path.is_junction():
        raise ValueError("Символические ссылки и junction запрещены")
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("Ожидается обычный файл фида")
    if info.st_size <= 0 or info.st_size > _MAX_FEED_BYTES:
        raise ValueError(f"Размер фида должен быть в диапазоне 1..{_MAX_FEED_BYTES} байт")
    with path.open("rb") as stream:
        raw = stream.read(_MAX_FEED_BYTES + 1)
    if len(raw) > _MAX_FEED_BYTES or b"\x00" in raw:
        raise ValueError("Некорректный или слишком большой файл фида")
    return raw.decode("utf-8-sig")


def _parse_optional_int(value: Any) -> int | None:
    if value is None or value == "" or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value > 0 else None
    text = str(value).strip().replace(" ", "").replace("\u00a0", "")
    if not text:
        return None
    num = int(text)
    return num if num > 0 else None


def _parse_bool(value: Any, *, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    low = str(value).strip().casefold()
    if low in {"1", "true", "yes", "да"}:
        return True
    if low in {"0", "false", "no", "нет"}:
        return False
    return default


def _parse_skills(value: Any) -> tuple[str, ...]:
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        return tuple(str(x).strip() for x in value if str(x).strip())
    if isinstance(value, str) and value.strip():
        sep = "|" if "|" in value else ","
        return tuple(part.strip() for part in value.split(sep) if part.strip())
    return ()


def _load_feed_rows(path: Path) -> tuple[str, list[dict[str, Any]]]:
    text = _read_regular_text(path)
    ext = path.suffix.lower()
    if ext == ".csv":
        reader = csv.DictReader(io.StringIO(text))
        if reader.fieldnames is None:
            raise ValueError("Пустой CSV-фид")
        return "career_feed_csv", [dict(row) for row in reader]
    if ext == ".json":
        data = json.loads(text)
        if isinstance(data, list):
            rows = data
        elif isinstance(data, dict):
            candidate = data.get("jobs") if isinstance(data.get("jobs"), list) else data.get("vacancies")
            if not isinstance(candidate, list):
                raise ValueError("JSON-фид должен быть массивом или содержать ключ jobs/vacancies")
            rows = candidate
        else:
            raise ValueError("Некорректный корневой формат JSON-фида")
        return "career_feed_json", [r for r in rows if isinstance(r, dict)]
    raise ValueError("Поддерживаются только локальные .json и .csv файлы фидов")


def _single_line(value: str) -> str:
    return " ".join(value.replace("\x00", "").splitlines()).strip()


def _vacancy_content_hash(vac: Vacancy) -> str:
    sal = None
    if vac.salary is not None:
        sal = {
            "from": vac.salary.from_amount,
            "to": vac.salary.to_amount,
            "currency": vac.salary.currency,
            "gross": vac.salary.gross,
        }
    payload = {
        "title": vac.title,
        "employer_name": vac.employer_name,
        "area": vac.area,
        "work_format": vac.work_format,
        "salary": sal,
        "key_skills": list(vac.key_skills),
        "description": vac.description,
        "archived": vac.archived,
    }
    return hashlib.sha256(canonicalize_jcs(payload).encode("utf-8")).hexdigest()


def _normalize_row(row: Mapping[str, Any], *, ref_now: datetime, max_age_days: int) -> tuple[Vacancy, bool, bool, str]:
    """Возвращает `(vacancy, is_closed, is_stale, source_url)`."""
    title = str(row.get("title") or "").strip()
    description = str(row.get("description") or row.get("content") or "").strip()
    if not title or not description:
        raise ValueError("Отсутствует title или description")
    company = str(row.get("company") or row.get("employer_name") or "Unknown Company").strip()
    raw_id = str(row.get("id") or row.get("external_id") or row.get("vacancy_id") or "").strip()
    source_key = f"{company.casefold()}|{raw_id}" if raw_id else f"{company.casefold()}|{title.casefold()}|{description[:200]}"
    vid = safe_slug("career_" + hashlib.sha256(source_key.encode("utf-8")).hexdigest()[:24], "vacancy_id")
    emp_id = safe_slug("emp_cp_" + hashlib.sha256(company.casefold().encode("utf-8")).hexdigest()[:16], "employer_id")

    location = str(row.get("location") or row.get("area") or "Удалённо").strip()
    wf_raw = str(row.get("work_format") or row.get("workplace_type") or "").strip().lower()
    if "remote" in wf_raw or "удал" in wf_raw or "удал" in location.casefold():
        work_format = "remote"
    elif "hybrid" in wf_raw or "гибр" in wf_raw:
        work_format = "hybrid"
    else:
        work_format = wf_raw or "office"

    sal_from = _parse_optional_int(row.get("salary_from"))
    sal_to = _parse_optional_int(row.get("salary_to"))
    currency = str(row.get("currency") or "RUR").strip().upper()
    gross = _parse_bool(row.get("gross"), default=False)
    salary = (
        SalaryRange(from_amount=sal_from, to_amount=sal_to, currency=currency, gross=gross)
        if (sal_from is not None or sal_to is not None)
        else None
    )

    pub_dt = parse_iso_dt(row.get("published_at") or row.get("updated_at")) or ref_now
    status_low = str(row.get("status") or "open").strip().casefold()
    is_open_raw = row.get("is_open")
    closed_by_flag = (
        is_open_raw is not None
        and str(is_open_raw).strip() != ""
        and _parse_bool(is_open_raw, default=True) is False
    )
    closed = (status_low in _CLOSED_STATUSES) or closed_by_flag
    stale = (ref_now - pub_dt) > timedelta(days=max_age_days)
    raw_url = str(row.get("url") or row.get("hosted_url") or "").strip()
    url = sanitize_external_action_url(raw_url) or ""

    vac = Vacancy(
        vacancy_id=vid,
        employer_id=emp_id,
        employer_name=company,
        title=title,
        area=location,
        work_format=work_format,
        professional_role=str(row.get("role") or title).strip(),
        key_skills=_parse_skills(row.get("skills") or row.get("key_skills")),
        description=description,
        published_at=pub_dt,
        salary=salary,
        archived=closed or stale,
    )
    return vac, closed, stale, url


def _write_inbox_markdown(out_dir: Path, vac: Vacancy, *, source_url: str = "") -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    if out_dir.is_symlink() or out_dir.is_junction():
        raise ValueError("Каталог out_inbox_dir не должен быть ссылкой")
    lines = [
        f"# {_single_line(vac.title)}",
        f"Компания: {_single_line(vac.employer_name)}",
        f"Локация: {_single_line(vac.area)} ({_single_line(vac.work_format)})",
    ]
    if vac.salary is not None:
        lo = str(vac.salary.from_amount) if vac.salary.from_amount else ""
        hi = str(vac.salary.to_amount) if vac.salary.to_amount else ""
        lines.append(
            f"Зарплата: {lo}-{hi} {_single_line(vac.salary.currency)} ({'gross' if vac.salary.gross else 'net'})"
        )
    if vac.key_skills:
        clean_skills = [_single_line(s) for s in vac.key_skills if _single_line(s)]
        if clean_skills:
            lines.append(f"Навыки: {', '.join(clean_skills)}")
    safe_url = sanitize_external_action_url(source_url)
    if safe_url:
        lines.append(f"URL: {_single_line(safe_url)}")
    lines.extend(["", vac.description])
    target = out_dir / f"{vac.vacancy_id}.md"
    tmp = out_dir / f".{vac.vacancy_id}.part"
    if target.is_symlink() or target.is_junction() or tmp.is_symlink() or tmp.is_junction():
        raise ValueError("Целевой или временный файл inbox не должен быть ссылкой")
    with tmp.open("w", encoding="utf-8", newline="\n") as fh:
        fh.write("\n".join(lines) + "\n")
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, target)


def _archive_and_withdraw(
    repository: SQLiteStateRepository,
    vac: Vacancy,
    *,
    reason: str,
    now: datetime,
) -> None:
    existing_vac = repository.get_vacancy(vac.vacancy_id)
    archived_vac = replace(existing_vac or vac, archived=True)
    repository.upsert_vacancy(archived_vac)
    record = repository.get_application(vac.vacancy_id)
    if record is not None and record.state in _WITHDRAWABLE_STATES:
        event = ApplicationStateMachine.transition(record, ApplicationState.WITHDRAWN, reason, now=now)
        repository.commit_transition_atomic(record, event)


def import_career_feed(
    input_path: Path,
    *,
    repository: SQLiteStateRepository | None = None,
    out_inbox_dir: Path | None = None,
    max_age_days: int = 30,
    now: datetime | None = None,
) -> CareerFeedImportReport:
    """Импортирует локальный JSON/CSV фид карьерных страниц с отчётом дедупликации и закрытия."""
    if max_age_days < 1:
        raise ValueError("max_age_days должен быть >= 1")
    ref_now = now or utc_now()
    source_origin, rows = _load_feed_rows(Path(input_path))

    created: list[str] = []
    matched: list[str] = []
    updated: list[str] = []
    closed_ids: list[str] = []
    stale_ids: list[str] = []
    invalid_rows = 0
    seen_in_batch: dict[str, str] = {}

    for row in rows:
        try:
            vac, is_closed, is_stale, source_url = _normalize_row(row, ref_now=ref_now, max_age_days=max_age_days)
        except (ValueError, TypeError):
            invalid_rows += 1
            continue

        content_hash = _vacancy_content_hash(vac)
        prev_hash = seen_in_batch.get(vac.vacancy_id)
        if prev_hash is not None and prev_hash == content_hash and not is_closed and not is_stale:
            matched.append(vac.vacancy_id)
            continue
        seen_in_batch[vac.vacancy_id] = content_hash

        if is_closed:
            closed_ids.append(vac.vacancy_id)
            if repository is not None:
                _archive_and_withdraw(repository, vac, reason="FEED_VACANCY_CLOSED", now=ref_now)
            continue
        if is_stale:
            stale_ids.append(vac.vacancy_id)
            if repository is not None:
                _archive_and_withdraw(repository, vac, reason="FEED_VACANCY_STALE", now=ref_now)
            continue

        if repository is not None:
            existing = repository.get_vacancy(vac.vacancy_id)
            if existing is None:
                repository.upsert_vacancy(vac)
                created.append(vac.vacancy_id)
                if out_inbox_dir is not None:
                    _write_inbox_markdown(out_inbox_dir, vac, source_url=source_url)
            elif _vacancy_content_hash(existing) == content_hash:
                matched.append(vac.vacancy_id)
            else:
                repository.upsert_vacancy(vac)
                updated.append(vac.vacancy_id)
                if out_inbox_dir is not None:
                    _write_inbox_markdown(out_inbox_dir, vac, source_url=source_url)
        else:
            created.append(vac.vacancy_id)
            if out_inbox_dir is not None:
                _write_inbox_markdown(out_inbox_dir, vac, source_url=source_url)

    return CareerFeedImportReport(
        source_origin=source_origin,
        as_of=ref_now.isoformat(),
        max_age_days=max_age_days,
        total_rows=len(rows),
        created_ids=tuple(created),
        matched_unchanged_ids=tuple(matched),
        updated_ids=tuple(updated),
        closed_removed_ids=tuple(closed_ids),
        stale_removed_ids=tuple(stale_ids),
        invalid_rows=invalid_rows,
    )
