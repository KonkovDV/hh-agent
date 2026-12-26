"""Кроссплатформенный instance_lock (msvcrt.locking на Windows, fcntl.flock на POSIX)."""

from __future__ import annotations

import os
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from hh_agent.domain.errors import AlreadyRunningError


@contextmanager
def instance_lock(path: str | Path) -> Iterator[None]:
    """Эксклюзивный неблокирующий lock на процесс (защита от двойного запуска)."""
    p = Path(path).expanduser()
    p.parent.mkdir(parents=True, exist_ok=True)
    flags = os.O_CREAT | os.O_RDWR
    fd = os.open(str(p), flags, 0o600)
    locked = False
    try:
        if sys.platform == "win32":
            import msvcrt

            if os.fstat(fd).st_size == 0:
                os.write(fd, b"1")
            os.lseek(fd, 0, os.SEEK_SET)
            try:
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                locked = True
            except OSError as exc:
                raise AlreadyRunningError(f"Другой процесс hh-agent уже удерживает {p}") from exc
        else:
            import fcntl

            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                locked = True
            except OSError as exc:
                raise AlreadyRunningError(f"Другой процесс hh-agent уже удерживает {p}") from exc

        yield
    finally:
        if locked:
            try:
                if sys.platform == "win32":
                    import msvcrt

                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
        os.close(fd)
