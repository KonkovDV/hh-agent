"""Обработка отдельных файлов вакансий в локальной папке без сетевого доступа."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import stat
import threading
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

from hh_agent.application.radar_tools import TelegramVacancyParser, parse_hh_jobposting_html
from hh_agent.domain.models import Vacancy, utc_now

from .career_page_import import _normalize_row

_MAX_BYTES = 4 * 1024 * 1024
_MAX_FEED_VACANCIES = 64
_BATCH = 8
_EXTENSIONS = {".html", ".htm", ".txt", ".md", ".json", ".csv"}
_Stamp = tuple[int, int, int]


def _stamp(info: os.stat_result) -> _Stamp:
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not 0 < info.st_size <= _MAX_BYTES:
        raise ValueError("Требуется отдельный непустой файл до 4 МиБ")
    # На Windows st_ctime у lstat и fstat имеет разный смысл после перезаписи.
    return info.st_ino, info.st_size, info.st_mtime_ns


def _parse_feed_text(text: str, ext: str, *, max_age_days: int = 30) -> list[Vacancy]:
    rows: list[dict[str, Any]]
    if ext == ".csv":
        reader = csv.DictReader(io.StringIO(text))
        if reader.fieldnames is None:
            raise ValueError("Пустой CSV-фид")
        rows = [dict(row) for row in reader]
    else:
        data = json.loads(text)
        if isinstance(data, list):
            raw_rows = data
        elif isinstance(data, dict):
            candidate = data.get("jobs") if isinstance(data.get("jobs"), list) else data.get("vacancies")
            if not isinstance(candidate, list):
                raise ValueError("JSON-фид должен быть массивом или содержать ключ jobs/vacancies")
            raw_rows = candidate
        else:
            raise ValueError("Некорректный корневой формат JSON-фида")
        rows = [r for r in raw_rows if isinstance(r, dict)]

    ref_now = utc_now()
    parsed: list[Vacancy] = []
    for row in rows:
        try:
            vac, is_closed, is_stale, _url = _normalize_row(row, ref_now=ref_now, max_age_days=max_age_days)
        except (ValueError, TypeError, OverflowError):
            continue
        if is_closed or is_stale:
            continue
        if len(parsed) >= _MAX_FEED_VACANCIES:
            break
        key = hashlib.sha256(f"feed:{vac.vacancy_id}".encode()).hexdigest()[:32]
        parsed.append(replace(vac, vacancy_id="inbox_" + key))
    if not parsed:
        raise ValueError("В фиде нет открытых актуальных вакансий")
    return parsed


def _parse_single_text(path: Path, text: str) -> Vacancy:
    if path.suffix.lower() in {".html", ".htm"} or "<script" in text.lower():
        result = parse_hh_jobposting_html(text)
        if result["status"] not in {"OPEN", "CLOSED_EXPIRED"}:
            raise ValueError("Нет JobPosting")
        vacancy: Vacancy = result["vacancy"]
        if not vacancy.description.strip():
            raise ValueError("Нет описания вакансии")
        identity = "html:" + vacancy.vacancy_id
    else:
        if len(text) > 100_000:
            raise ValueError("Слишком длинное текстовое описание")
        vacancy = TelegramVacancyParser().parse_raw_post(text, source="inbox", channel="local").vacancy
        identity = "text:" + text
    # Внешний identifier не попадает в имена файлов или ключи записей официального API.
    key = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:32]
    return replace(vacancy, vacancy_id="inbox_" + key)


def _parse_entries(path: Path, stamp: _Stamp) -> list[Vacancy]:
    # Сверяем открытый дескриптор с записью каталога до и после чтения.
    if path.is_symlink() or path.is_junction():
        raise ValueError("Ссылки не поддерживаются")
    with path.open("rb") as stream:
        if _stamp(os.fstat(stream.fileno())) != stamp:
            raise OSError("Файл заменён")
        data = stream.read(_MAX_BYTES + 1)
        if len(data) != stamp[1] or _stamp(os.fstat(stream.fileno())) != stamp:
            raise OSError("Файл изменился")
    text = data.decode("utf-8-sig").strip()
    if not text or "\x00" in text:
        raise ValueError("Пустой или двоичный файл")
    ext = path.suffix.lower()
    if ext in {".json", ".csv"}:
        return _parse_feed_text(text, ext)
    return [_parse_single_text(path, text)]


def _parse(path: Path, stamp: _Stamp) -> Vacancy:
    return _parse_entries(path, stamp)[0]


class VacancyInbox:
    """Один читатель. Два одинаковых снимка файла перед разбором, повторы обрабатывает SQLite."""

    def __init__(
        self, directory: Path, ingest: Callable[[Vacancy], str], *, profile_ready: Callable[[], bool],
    ) -> None:
        self._profile_ready = profile_ready
        self.directory = directory
        self._ingest = ingest
        self._stop = threading.Event()
        self._worker = threading.Thread(target=self._run, name="hh-inbox", daemon=True)
        self._pending: dict[Path, _Stamp] = {}
        self._done: dict[Path, tuple[_Stamp, tuple[str, ...]]] = {}
        self._status: dict[str, Any] = {"state": "starting"}

    def start(self) -> None:
        self._worker.start()

    def stop(self) -> None:
        self._stop.set()
        if self._worker.is_alive():
            self._worker.join(timeout=15)

    def status(self) -> dict[str, Any]:
        return dict(self._status)

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self.scan()
            except Exception:
                # Не выводим имена файлов и содержимое локальных данных в журнал.
                self._status = {"state": "error"}
            self._stop.wait(5)
        self._status = {"state": "stopped"}

    def scan(self) -> None:
        if self.directory.is_symlink() or self.directory.is_junction() or not self.directory.is_dir():
            self._status = {"state": "missing"}
            return
        if not self._profile_ready():
            self._status = {"state": "profile_required"}
            return
        if (self.directory / ".pause").exists():
            self._pending.clear()
            self._status = {"state": "paused"}
            return

        pending: dict[Path, _Stamp] = {}
        done: dict[Path, tuple[_Stamp, tuple[str, ...]]] = {}
        invalid = retries = attempts = 0
        for path in sorted(self.directory.iterdir()):
            if self._stop.is_set():
                return
            if path.name.startswith(".") or path.suffix.lower() not in _EXTENSIONS:
                continue
            try:
                stamp = _stamp(path.lstat())
            except ValueError:
                invalid += 1
                continue
            except OSError:
                retries += 1
                continue
            previous = self._done.get(path)
            if previous and previous[0] == stamp:
                done[path] = previous
                continue
            if self._pending.get(path) != stamp or attempts >= _BATCH:
                pending[path] = stamp
                continue

            attempts += 1
            try:
                vacancies = _parse_entries(path, stamp)
            except (ValueError, OverflowError, TypeError, RecursionError):
                done[path] = (stamp, ("invalid",))
                continue
            except OSError:
                retries += 1
                continue
            item_outcomes: list[str] = []
            failed = False
            for vacancy in vacancies:
                try:
                    item_outcomes.append(self._ingest(vacancy))
                except Exception:
                    # Временный сбой хранилища не должен помечать файл обработанным.
                    retries += 1
                    failed = True
                    break
            if not failed:
                done[path] = (stamp, tuple(item_outcomes))

        self._pending, self._done = pending, done
        outcomes = [item for entry in done.values() for item in entry[1]]
        self._status = {
            "state": "watching",
            "pending": len(pending),
            "processed": outcomes.count("processed"),
            "duplicates": outcomes.count("duplicate"),
            "invalid": invalid + outcomes.count("invalid"),
            "retrying": retries,
        }
