"""Проверенные ежедневные копии локальной панели. Один писатель на каталог."""

from __future__ import annotations

import threading
from collections.abc import Callable
from datetime import UTC, date, datetime
from pathlib import Path

from hh_agent.domain.errors import HHAgentError

from .backup import verify_workspace_backup


class DailyBackups:
    """One verified snapshot per UTC day, seven weekday slots in a dedicated directory."""

    def __init__(
        self,
        directory: Path,
        create: Callable[[Path], bool],
        *,
        offhost_hook: Callable[[Path, date], bool] | None = None,
    ) -> None:
        self.directory = directory / "hh-agent-daily-v1"
        self._create = create
        self._offhost_hook = offhost_hook
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._worker = threading.Thread(target=self._run, name="hh-daily-backups", daemon=True)
        self._state = "starting"
        self._last_day: date | None = None
        self._stamp: tuple[int, int, int] | None = None
        self._offhost_state = "disabled" if offhost_hook is None else "pending"
        self._offhost_day: date | None = None
        self._offhost_stamp: tuple[int, int, int] | None = None

    def start(self) -> None:
        self._worker.start()

    def stop(self) -> None:
        self._stop.set()
        self._worker.join()

    def status(self) -> dict[str, str | None]:
        with self._lock:
            return {"state": self._state, "verified_day_utc": self._last_day.isoformat() if self._last_day else None}

    def offhost_status(self) -> dict[str, bool | str | None]:
        with self._lock:
            return {
                "enabled": self._offhost_hook is not None,
                "state": self._offhost_state,
                "synced_day_utc": self._offhost_day.isoformat() if self._offhost_day else None,
            }

    def _run(self) -> None:
        while not self._stop.is_set():
            self.check_day(datetime.now(UTC).date())
            self._stop.wait(300)

    @staticmethod
    def _file_stamp(path: Path) -> tuple[int, int, int]:
        info = path.stat(follow_symlinks=False)
        return info.st_ino, info.st_size, info.st_mtime_ns

    def check_day(self, day: date) -> None:
        target = self.directory / f"day-{day.isoweekday()}.zip"
        with self._lock:
            if self._state == "checking":
                return
            if self._last_day == day and self._state == "verified":
                try:
                    if self._file_stamp(target) == self._stamp:
                        return
                except OSError:
                    pass  # The previously verified file has moved or become unavailable.
            self._state = "checking"
        stamp = None
        try:
            self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            if self.directory.is_symlink() or target.is_symlink():
                raise ValueError("Unexpected link in managed backup path")
            # A restart must not count a file as healthy based on its name or mtime alone.
            current = False
            if target.is_file():
                try:
                    result = verify_workspace_backup(target)
                    current = result["profile_included"] and result["created_day_utc"] == day.isoformat()
                except (ValueError, OSError, HHAgentError):
                    current = False
            state = "verified" if current or self._create(target) else "waiting_for_workspace"
            if state == "verified":
                stamp = self._file_stamp(target)
        except Exception:
            # No file paths, profile fields or exception details in the status endpoint.
            state = "retrying"
        with self._lock:
            self._state = state
            if state == "verified":
                self._last_day = day
                self._stamp = stamp
            should_sync = (
                state == "verified"
                and stamp is not None
                and self._offhost_hook is not None
                and (
                    self._offhost_day != day
                    or self._offhost_stamp != stamp
                    or self._offhost_state != "synced"
                )
            )
            hook = self._offhost_hook if should_sync else None

        if hook is not None and stamp is not None:
            try:
                synced = bool(hook(target, day))
            except Exception:
                synced = False
            with self._lock:
                if synced:
                    self._offhost_state = "synced"
                    self._offhost_day = day
                    self._offhost_stamp = stamp
                else:
                    self._offhost_state = "retrying"
