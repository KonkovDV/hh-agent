"""Обработка отдельных файлов вакансий в локальной папке без сетевого доступа."""

from __future__ import annotations

import hashlib
import os
import stat
import threading
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

from hh_agent.application.radar_tools import TelegramVacancyParser, parse_hh_jobposting_html
from hh_agent.domain.models import Vacancy

_MAX_BYTES = 4 * 1024 * 1024
_BATCH = 8
_EXTENSIONS = {".html", ".htm", ".txt", ".md"}
_Stamp = tuple[int, int, int]


def _stamp(info: os.stat_result) -> _Stamp:
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not 0 < info.st_size <= _MAX_BYTES:
        raise ValueError("Требуется отдельный непустой файл до 4 МиБ")
    # На Windows st_ctime у lstat и fstat имеет разный смысл после перезаписи.
    return info.st_ino, info.st_size, info.st_mtime_ns


def _parse(path: Path, stamp: _Stamp) -> Vacancy:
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
        self._done: dict[Path, tuple[_Stamp, str]] = {}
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
        done: dict[Path, tuple[_Stamp, str]] = {}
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
                vacancy = _parse(path, stamp)
            except (ValueError, OverflowError, TypeError, RecursionError):
                done[path] = (stamp, "invalid")
                continue
            except OSError:
                retries += 1
                continue
            try:
                outcome = self._ingest(vacancy)
            except Exception:
                # Временный сбой хранилища не должен помечать файл обработанным.
                retries += 1
                continue
            done[path] = (stamp, outcome)

        self._pending, self._done = pending, done
        outcomes = [item[1] for item in done.values()]
        self._status = {
            "state": "watching",
            "pending": len(pending),
            "processed": outcomes.count("processed"),
            "duplicates": outcomes.count("duplicate"),
            "invalid": invalid + outcomes.count("invalid"),
            "retrying": retries,
        }
