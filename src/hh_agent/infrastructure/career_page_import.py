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

from hh_agent.application.draft_review import pause_changed_draft
from hh_agent.domain.models import (
    ApplicationState,
    SalaryRange,
    Vacancy,
    parse_iso_dt,
    utc_now,
)
from hh_agent.domain.state_machine import ApplicationStateMachine
from hh_agent.safety.prompt_guard import safe_slug
from hh_agent.safety.url_guard import sanitize_external_action_url

from .storage_sqlite import SQLiteStateRepository

_MAX_FEED_BYTES = 16 * 1024 * 1024
_CLOSED_STATUSES = frozenset({"closed", "archived", "filled", "expired", "inactive", "removed", "withdrawn"})
_OPEN_STATUSES = frozenset({"", "open", "active", "published", "live"})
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
    if value is None or value == "":
        return None
    text = str(value).strip().replace(" ", "").replace("\u00a0", "")
    if not text:
        return None
    num = int(text)
    if not 0 < num <= 2**63 - 1:
        raise ValueError("Некорректная сумма")
    return num


def _parse_bool(value: Any, *, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if value is None or value == "":
        return default
    low = str(value).strip().casefold()
    if low in {"1", "true", "yes", "да"}:
        return True
    if low in {"0", "false", "no", "нет"}:
        return False
    raise ValueError("Неизвестное логическое значение в строке вакансии")


def _parse_skills(value: Any) -> tuple[str, ...]:
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        return tuple(str(x).strip() for x in value if str(x).strip())
    if isinstance(value, str) and value.strip():
        sep = "|" if "|" in value else ","
        return tuple(part.strip() for part in value.split(sep) if part.strip())
    return ()


def parse_feed_rows(text: str, ext: str) -> list[dict[str, Any]]:
    """Одинаковые правила для файла в папке, загрузки в панели и CLI."""
    if ext == ".csv":
        try:
            reader = csv.DictReader(io.StringIO(text), strict=True)
            headers = reader.fieldnames
            if not headers or len(set(headers)) != len(headers) or not all(headers):
                raise ValueError("Пустой или неоднозначный заголовок CSV")
            return [dict(row) if None not in row else {} for row in reader]
        except csv.Error as exc:
            raise ValueError("Некорректная структура CSV") from exc
    if ext != ".json":
        raise ValueError("Поддерживаются только локальные .json и .csv файлы фидов")
    try:
        rows = json.loads(text)
    except RecursionError as exc:
        raise ValueError("Слишком глубокая вложенность JSON") from exc
    if isinstance(rows, dict):
        rows = rows["jobs"] if isinstance(rows.get("jobs"), list) else rows.get("vacancies")
    if not isinstance(rows, list):
        raise ValueError("JSON-фид должен быть массивом или содержать ключ jobs/vacancies")
    # Учитываем также некорректные элементы в total_rows и invalid_rows.
    return [row if isinstance(row, dict) else {} for row in rows]


def _single_line(value: str) -> str:
    return " ".join(value.replace("\x00", "").splitlines()).strip()


def _feed_date(row: Mapping[str, Any], default: datetime) -> datetime:
    for key in ("published_at", "updated_at"):
        raw = row.get(key)
        if raw is None or raw == "":
            continue
        if not isinstance(raw, str):
            raise ValueError("Ожидается дата в формате ISO 8601")
        return parse_iso_dt(raw) or default
    return default


def _is_closed(row: Mapping[str, Any]) -> bool:
    status = str(row.get("status", "")).strip().casefold()
    if status in _CLOSED_STATUSES or _parse_bool(row.get("archived")) or not _parse_bool(row.get("is_open"), default=True):
        return True
    if status not in _OPEN_STATUSES:
        raise ValueError("Неизвестный статус вакансии")
    return False


def normalize_feed_row(row: Mapping[str, Any], *, ref_now: datetime, max_age_days: int) -> tuple[Vacancy, bool, bool, str]:
    """Возвращает `(vacancy, is_closed, is_stale, source_url)`."""
    closed = _is_closed(row)
    company = str(row.get("company") or row.get("employer_name") or "Unknown Company").strip()
    raw_id = str(row.get("id") or row.get("external_id") or row.get("vacancy_id") or "").strip()
    title = row.get("title")
    description = row.get("description") or row.get("content")
    if not isinstance(title, str) or not isinstance(description, str) or not title.strip() or not description.strip():
        if not (closed and raw_id and company and company != "Unknown Company"):
            raise ValueError("Отсутствует title или description")
        # Для снятия ранее загруженной позиции достаточно компании и устойчивого ID.
        title, description = "", ""
    title, description = title.strip(), description.strip()
    source_key = f"{company.casefold()}|{raw_id}" if raw_id else f"{company.casefold()}|{title.casefold()}|{description[:200]}"
    vid = safe_slug("career_" + hashlib.sha256(source_key.encode("utf-8")).hexdigest()[:24], "vacancy_id")
    emp_id = safe_slug("emp_cp_" + hashlib.sha256(company.casefold().encode("utf-8")).hexdigest()[:16], "employer_id")

    location = str(row.get("location") or row.get("area") or "").strip()
    wf_raw = str(row.get("work_format") or row.get("workplace_type") or "").strip().lower()
    source = wf_raw or location.casefold()
    if "hybrid" in source or "гибр" in source:
        work_format = "hybrid"
    elif "remote" in source or "удал" in source:
        work_format = "remote"
    elif wf_raw in {"onsite", "on-site", "офис"}:
        work_format = "office"
    else:
        work_format = wf_raw or ("office" if location else "unknown")

    sal_from = _parse_optional_int(row.get("salary_from"))
    sal_to = _parse_optional_int(row.get("salary_to"))
    if sal_from is not None and sal_to is not None and sal_from > sal_to:
        raise ValueError("Границы зарплаты перепутаны")
    currency = str(row.get("currency") or "RUR").strip().upper()
    gross = _parse_bool(row.get("gross"), default=False)
    salary = (
        SalaryRange(from_amount=sal_from, to_amount=sal_to, currency=currency, gross=gross)
        if (sal_from is not None or sal_to is not None)
        else None
    )

    pub_dt = _feed_date(row, ref_now)
    raw_response = str(row.get("response_url") or "").strip()
    response_url = sanitize_external_action_url(raw_response)
    if raw_response and not response_url:
        raise ValueError("Некорректная ссылка для отклика")
    stale = (ref_now - pub_dt) > timedelta(days=max_age_days)
    raw_url = str(row.get("url") or row.get("hosted_url") or "").strip()
    url = sanitize_external_action_url(raw_url) or ""

    vac = Vacancy(
        vacancy_id=vid,
        employer_id=emp_id,
        employer_name=company,
        title=title,
        area=location or ("Удалённо" if work_format == "remote" else "Не указано"),
        work_format=work_format,
        professional_role=str(row.get("role") or title).strip(),
        key_skills=_parse_skills(row.get("skills") or row.get("key_skills")),
        description=description,
        published_at=pub_dt,
        salary=salary,
        has_test=_parse_bool(row.get("has_test")),
        response_url=response_url,
        response_letter_required=_parse_bool(row.get("response_letter_required")),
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


def _store_row(
    repository: SQLiteStateRepository, vacancy: Vacancy, *, closed: bool, now: datetime,
) -> str:
    """Сравнение, история, актуальные условия и остановка старого отклика фиксируются вместе."""
    vid = vacancy.vacancy_id
    with repository.transaction():
        previous = repository.get_vacancy(vid)
        if previous is not None and not vacancy.archived and replace(vacancy, published_at=previous.published_at) == previous:
            return "matched"
        record = repository.get_application(vid)
        if vacancy.archived:
            if previous is None and not vacancy.title:
                return "archived"
            current = replace(previous or vacancy, archived=True)
            repository.upsert_vacancy(current)
            repository.observe_vacancy(current, now, previous=previous)
            if record is not None and record.state in _WITHDRAWABLE_STATES:
                reason = "FEED_VACANCY_CLOSED" if closed else "FEED_VACANCY_STALE"
                event = ApplicationStateMachine.transition(record, ApplicationState.WITHDRAWN, reason, now=now)
                repository.commit_transition_atomic(record, event)
            return "archived"

        repository.upsert_vacancy(vacancy)
        repository.observe_vacancy(vacancy, now, previous=previous)
        if record is not None:
            pause_changed_draft(repository, record, now)
        return "updated" if previous is not None else "created"


def reconcile_inbox_updates(repository: SQLiteStateRepository, updates: list[tuple[Vacancy, bool]]) -> None:
    """За пределами очереди первичной оценки обновляем только уже известные вакансии."""
    now = utc_now()
    with repository.transaction():
        known = repository.open_vacancy_states([vac.vacancy_id for vac, _ in updates])
        for vac, closed in updates:
            if vac.vacancy_id in known:
                _store_row(repository, vac, closed=closed, now=now)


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
    ext = input_path.suffix.lower()
    rows = parse_feed_rows(_read_regular_text(input_path), ext)
    source_origin = "career_feed_csv" if ext == ".csv" else "career_feed_json"

    created: list[str] = []
    matched: list[str] = []
    updated: list[str] = []
    closed_ids: list[str] = []
    stale_ids: list[str] = []
    invalid_rows = 0
    seen_in_batch: dict[str, Vacancy] = {}
    normalized: list[tuple[Vacancy, bool, bool, str]] = []
    unavailable: set[str] = set()

    for row in rows:
        try:
            item = normalize_feed_row(row, ref_now=ref_now, max_age_days=max_age_days)
        except (ValueError, TypeError, OverflowError):
            invalid_rows += 1
            continue
        normalized.append(item)
        if item[0].archived:
            unavailable.add(item[0].vacancy_id)

    for vac, is_closed, is_stale, source_url in normalized:
        vid = vac.vacancy_id
        if vid in unavailable and not vac.archived:
            invalid_rows += 1
            continue
        if repository is not None:
            outcome = _store_row(repository, vac, closed=is_closed, now=ref_now)
        else:
            # При отсутствии БД сравниваем только строки в этой выгрузке.
            previous = seen_in_batch.get(vid)
            outcome = "matched" if previous == vac else "created"
            seen_in_batch[vid] = vac

        if is_closed:
            closed_ids.append(vid)
        elif is_stale:
            stale_ids.append(vid)
        elif outcome == "matched":
            matched.append(vid)
        else:
            (updated if outcome == "updated" else created).append(vid)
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
