"""Общее чтение сообщений MCP из бинарного потока сервера и моста."""

from __future__ import annotations

import json
from typing import Any, BinaryIO, Final

MAX_MESSAGE_BYTES: Final = 16 * 1024 * 1024
_MAX_HEADER_LINES: Final = 32
_MAX_HEADER_BYTES: Final = 4096


class FramingError(ValueError):
    """Границы сообщения неизвестны. Продолжать чтение потока нельзя."""


def _read_length(stream: BinaryIO, line: bytes) -> int:
    size = None
    for _ in range(_MAX_HEADER_LINES):
        if len(line) > _MAX_HEADER_BYTES or not line.endswith(b"\n"):
            raise FramingError("Invalid or truncated header")
        name, sep, raw = line.partition(b":")
        if not sep or not name.strip():
            raise FramingError("Invalid framing header")
        if name.strip().lower() == b"content-length":
            raw = raw.strip()
            if size is not None or not raw.isdigit():
                raise FramingError("Duplicate or invalid Content-Length")
            digits = raw.lstrip(b"0")
            if not digits or len(digits) > len(str(MAX_MESSAGE_BYTES)) or int(digits) > MAX_MESSAGE_BYTES:
                raise FramingError("Content-Length outside allowed range")
            size = int(digits)
        line = stream.readline(_MAX_HEADER_BYTES + 1)
        if line in {b"\r\n", b"\n"}:
            if size is None:
                raise FramingError("Missing Content-Length")
            return size
    raise FramingError("Too many framing headers")


def read_frame(stream: BinaryIO) -> tuple[Any, bool] | None:
    """Возвращает JSON и признак Content-Length. Чистый EOF возможен только между сообщениями."""
    while True:
        line = stream.readline(MAX_MESSAGE_BYTES + 3)
        if not line:
            return None
        if len(line.removesuffix(b"\n").removesuffix(b"\r")) > MAX_MESSAGE_BYTES:
            raise FramingError("JSON-RPC line exceeds size limit")
        if not line.strip():
            continue
        if not line.lstrip().lower().startswith((b"content-length:", b"content-type:")):
            return json.loads(line.decode("utf-8")), False
        length = _read_length(stream, line)
        body = bytearray()
        while len(body) < length:
            chunk = stream.read(length - len(body))
            if not chunk:
                raise FramingError("Truncated Content-Length JSON-RPC message")
            body.extend(chunk)
        return json.loads(body.decode("utf-8")), True
