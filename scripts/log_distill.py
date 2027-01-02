"""Детерминированный дистиллятор логов (0 токенов LLM, чистый Python 3.12+ stdlib).

Сжимает шумные логи pytest / GitHub Actions (`gh run watch`, `gh pr checks --watch`) /
`python -m build` / Docker, сохраняя первопричины ошибок, трассировки кода репозитория
и финальные сводки, с fail-closed редакцией секретов и ПДн.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]

# Строго линейные регулярные выражения (без полиномиального backtracking).
_ANSI_CSI_RE = re.compile(r"\x1b\[[0-9;?]{0,32}[ -/]{0,4}[@-~]")
_ANSI_OSC_RE = re.compile(r"\x1b\][^\x07\x1b]{0,256}(?:\x07|\x1b\\)")
_ISO_TS_PREFIX_RE = re.compile(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d{1,9})?Z?[ \t]+")
_REDACT_MARK = "[" + "REDACTED" + "]"
_REDACT_PEM_MARK = "[" + "REDACTED_PRIVATE_KEY" + "]"
_BEARER_RE = re.compile(r"(?i)\bBearer[ \t]+[A-Za-z0-9._\-+/=]{8,512}")
_BASIC_AUTH_RE = re.compile(r"(?i)\b(Authorization[ \t]*:[ \t]*Basic[ \t]+)[A-Za-z0-9+/=]{8,512}")
_PEM_BLOCK_RE = re.compile(
    r"-----BEGIN [A-Z0-9 ]{0,32}PRIVATE KEY-----[\s\S]{0,8192}?-----END [A-Z0-9 ]{0,32}PRIVATE KEY-----"
)
_PEM_HEADER_RE = re.compile(r"-----BEGIN [A-Z0-9 ]{0,32}PRIVATE KEY-----")
_GH_TOKEN_RE = re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{16,120}|github_pat_[A-Za-z0-9_]{20,160})\b")
_API_KEY_RE = re.compile(
    r"\b(?:sk-[A-Za-z0-9_\-]{20,160}|AIza[0-9A-Za-z_\-]{20,120}|AQ\.Ab[0-9A-Za-z_\-]{16,160}|"
    r"xox[baprs]-[A-Za-z0-9\-]{10,120}|glpat-[A-Za-z0-9_\-]{16,120})\b"
)
_ENV_SECRET_RE = re.compile(
    r"(?i)\b((?:HH_AGENT_MCP_TOKEN|TG_BOT_TOKEN|HH_ACCESS_TOKEN|HH_REFRESH_TOKEN|HH_CLIENT_SECRET|"
    r"[A-Z0-9_]{0,32}(?:API_KEY|ACCESS_TOKEN|REFRESH_TOKEN|CLIENT_SECRET|SECRET|TOKEN|PASSWORD|PASSWD))[ \t]*=[ \t]*[\"']?)"
    r"([^\s\"']{6,512})([\"']?)"
)
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+\-]{1,64}@[A-Za-z0-9.\-]{1,120}\.[A-Za-z]{2,12}\b")
_PHONE_RE = re.compile(
    r"(?<![A-Za-zА-Яа-яЁё0-9_])(?<![A-Za-zА-Яа-яЁё0-9_]-)"
    r"(?:\+\d{1,3}(?:[ \t\-()]{0,2}\d){8,13}|[78][ \t\-()]{0,2}\d{3}[ \t\-()]{0,2}\d{3}[ \t\-]{0,2}\d{2}[ \t\-]{0,2}\d{2})"
    r"(?![A-Za-zА-Яа-яЁё0-9_])"
)
_WATCH_HEADER_RE = re.compile(r"^Refreshing (?:run|checks) status every \d{1,4} seconds\.")
_PYTEST_SUMMARY_RE = re.compile(r"\b\d+\s+(?:passed|failed|error|errors|skipped|xfailed|xpassed)\b")
_BUILD_CHATTER_PREFIXES = (
    "copying ",
    "creating ",
    "adding '",
    "reading manifest ",
    "writing manifest ",
    "running egg_info",
    "removing build\\",
    "removing build/",
)
_DOCKER_PROGRESS_RE = re.compile(r"^#\d{1,3}\s+(?:\[[^\]]{1,40}\]\s+|DONE\s|CACHED\b|sha256:|\d+\.\d+s\b)")
_LIB_FRAME_MARKERS = ("site-packages", "dist-packages", "_pytest", "pluggy", "<frozen ")
_REPO_FRAME_MARKERS = ("src/hh_agent", "src\\hh_agent", "tests/", "tests\\", "scripts/", "scripts\\")
_ERROR_RE = re.compile(r"(?i)(?:\b(?:error|exception|traceback|failed|assertionerror|importerror|typeerror|syntaxerror|fatal|critical)\b|^E\s+|^\s*X\s+)")
_WARN_RE = re.compile(r"(?i)(?:\b(?:warning|warn|deprecated)\b)")


def strip_ansi_and_cr(text: str) -> str:
    """Удаляет ANSI escape-коды и схлопывает перезаписи строк через `\\r` (прогресс-бары)."""
    cleaned = _ANSI_OSC_RE.sub("", text)
    cleaned = _ANSI_CSI_RE.sub("", cleaned)
    cleaned = cleaned.replace("\r\n", "\n")
    out_lines: list[str] = []
    for raw_line in cleaned.split("\n"):
        if "\r" in raw_line:
            parts = [p for p in raw_line.split("\r") if p]
            out_lines.append(parts[-1] if parts else "")
        else:
            out_lines.append(raw_line)
    return "\n".join(out_lines)


def redact_log_secrets(text: str) -> str:
    """Fail-closed маскировка токенов, `.env`-присваиваний, PEM-ключей, Basic Auth, email и телефонов в логах."""
    out = _PEM_BLOCK_RE.sub(_REDACT_PEM_MARK, text)
    out = _PEM_HEADER_RE.sub(_REDACT_PEM_MARK, out)
    out = _BEARER_RE.sub(f"Bearer {_REDACT_MARK}", out)
    out = _BASIC_AUTH_RE.sub(rf"\1{_REDACT_MARK}", out)
    out = _GH_TOKEN_RE.sub("[" + "REDACTED_GH_TOKEN" + "]", out)
    out = _API_KEY_RE.sub("[" + "REDACTED_API_KEY" + "]", out)
    out = _ENV_SECRET_RE.sub(rf"\1{_REDACT_MARK}\3", out)
    out = _EMAIL_RE.sub("[" + "REDACTED_EMAIL" + "]", out)
    out = _PHONE_RE.sub("[" + "REDACTED_PHONE" + "]", out)
    return out


def _detect_profile(lines: list[str]) -> str:
    sample = "\n".join(lines[:120])
    if any(_WATCH_HEADER_RE.match(ln) for ln in lines):
        return "ci"
    if "short test summary info" in sample or "=== FAILURES ===" in sample or "=== ERRORS ===" in sample:
        return "pytest"
    if any(ln.lower().startswith("copying ") or ln.lower().startswith("adding '") for ln in lines[:160]):
        return "build"
    if sum(1 for ln in lines[:80] if ln.startswith("#") and "[" in ln) >= 3:
        return "docker"
    return "generic"


def collapse_watch_frames(lines: list[str]) -> list[str]:
    """Для `gh run watch` / `gh pr checks --watch` оставляет только последний кадр."""
    starts = [idx for idx, ln in enumerate(lines) if _WATCH_HEADER_RE.match(ln.strip())]
    if len(starts) <= 1:
        return lines
    prefix = lines[: starts[0]]
    last_frame = lines[starts[-1] + 1 :]
    collapsed = len(starts) - 1
    note = [f"[collapsed {collapsed} watch refresh frame(s)]"]
    return [*prefix, *note, *last_frame]


def distill_pytest_log(lines: list[str]) -> list[str]:
    """Сохраняет сбои, кадры кода репозитория и сводку; схлопывает стеки библиотек."""
    out: list[str] = []
    lib_streak = 0
    in_summary = False
    in_failure_block = False

    def flush_lib() -> None:
        nonlocal lib_streak
        if lib_streak > 0:
            out.append(f"  [collapsed {lib_streak} library traceback line(s)]")
            lib_streak = 0

    for ln in lines:
        stripped = ln.strip()
        if "=== FAILURES ===" in ln or "=== ERRORS ===" in ln:
            flush_lib()
            in_failure_block = True
            out.append(ln)
            continue
        if "short test summary info" in ln:
            flush_lib()
            in_summary = True
            in_failure_block = False
            out.append(ln)
            continue
        if in_summary or _PYTEST_SUMMARY_RE.search(ln):
            flush_lib()
            out.append(ln)
            continue
        if in_failure_block:
            is_lib = any(m in ln for m in _LIB_FRAME_MARKERS)
            is_repo = any(m in ln for m in _REPO_FRAME_MARKERS)
            if is_lib and not is_repo:
                lib_streak += 1
                continue
            if lib_streak > 0 and stripped.startswith(("^^^^", "return ", "raise ", "File ")) and not is_repo:
                lib_streak += 1
                continue
            flush_lib()
            if (
                is_repo
                or stripped.startswith(("___", "E ", "E\t", ">", "assert ", "FAILED ", "ERROR "))
                or _ERROR_RE.search(ln)
                or (stripped and not stripped.startswith("|"))
            ):
                out.append(ln)
            continue
        if _ERROR_RE.search(ln) or stripped.startswith(("FAILED ", "ERROR ", "Required test coverage")):
            out.append(ln)
    flush_lib()
    return out if out else lines[-20:]


def distill_build_log(lines: list[str]) -> list[str]:
    """Схлопывает потоки `copying` / `creating` / `adding` в счётчики."""
    out: list[str] = []
    counts: dict[str, int] = {}

    def flush_counts() -> None:
        if not counts:
            return
        parts = [f"{k}×{v}" for k, v in sorted(counts.items())]
        out.append(f"[collapsed build chatter: {', '.join(parts)}]")
        counts.clear()

    for ln in lines:
        low = ln.strip().lower()
        matched_prefix = next((p for p in _BUILD_CHATTER_PREFIXES if low.startswith(p)), None)
        if matched_prefix is not None and not _ERROR_RE.search(ln) and not _WARN_RE.search(ln):
            key = matched_prefix.strip().rstrip("'")
            counts[key] = counts.get(key, 0) + 1
            continue
        flush_counts()
        out.append(ln)
    flush_counts()
    return out


def distill_docker_log(lines: list[str]) -> list[str]:
    """Схлопывает пошаговые логи сборки Docker, оставляя ошибки, итоги и хэш образа."""
    out: list[str] = []
    progress_count = 0

    def flush_prog() -> None:
        nonlocal progress_count
        if progress_count > 0:
            out.append(f"[collapsed {progress_count} docker build progress line(s)]")
            progress_count = 0

    for ln in lines:
        if _DOCKER_PROGRESS_RE.match(ln.strip()) and not _ERROR_RE.search(ln) and not _WARN_RE.search(ln):
            progress_count += 1
            continue
        flush_prog()
        out.append(ln)
    flush_prog()
    return out


def deduplicate_lines(lines: list[str]) -> list[str]:
    """Схлопывает подряд идущие дубликаты (с игнорированием ISO-меток времени в начале строки)."""
    out: list[str] = []
    prev_norm: str | None = None
    prev_raw = ""
    streak = 0

    def flush() -> None:
        nonlocal streak
        if prev_norm is not None:
            suffix = f"  [×{streak}]" if streak > 1 else ""
            out.append(f"{prev_raw}{suffix}")
        streak = 0

    for ln in lines:
        norm = _ISO_TS_PREFIX_RE.sub("", ln).rstrip()
        if prev_norm is not None and norm == prev_norm:
            streak += 1
            continue
        flush()
        prev_norm = norm
        prev_raw = ln.rstrip()
        streak = 1
    flush()
    return out


def _cap_output(lines: list[str], *, max_lines: int, max_bytes: int) -> list[str]:
    result = lines
    if max_lines > 0 and len(result) > max_lines:
        head_n = max(1, (max_lines - 1) // 2)
        tail_n = max(1, max_lines - 1 - head_n)
        omitted = len(result) - head_n - tail_n
        result = [*result[:head_n], f"[... omitted {omitted} line(s) ...]", *result[-tail_n:]]
    if max_bytes > 0:
        rendered = "\n".join(result)
        if len(rendered.encode("utf-8")) > max_bytes:
            kept: list[str] = []
            budget = max(64, max_bytes - 48)
            used = 0
            # Сохраняем приоритетно начало (первопричина) и хвост (итог).
            tail_reserve = budget // 2
            head_budget = budget - tail_reserve
            tail_kept: list[str] = []
            for ln in result:
                size = len((ln + "\n").encode("utf-8"))
                if used + size > head_budget and kept:
                    break
                kept.append(ln)
                used += size
            tail_used = 0
            for ln in reversed(result[len(kept) :]):
                size = len((ln + "\n").encode("utf-8"))
                if tail_used + size > tail_reserve and tail_kept:
                    break
                tail_kept.append(ln)
                tail_used += size
            tail_kept.reverse()
            omitted_b = len(result) - len(kept) - len(tail_kept)
            if omitted_b > 0:
                result = [*kept, f"[... truncated {omitted_b} line(s) to byte cap ...]", *tail_kept]
            else:
                result = [*kept, *tail_kept]
    return result


def distill_log(
    text: str,
    *,
    profile: str = "auto",
    max_lines: int = 80,
    max_bytes: int = 8192,
    redact: bool = True,
) -> dict[str, Any]:
    """Сжимает лог и возвращает компактную статистику экономии байт/токенов."""
    bytes_in = len(text.encode("utf-8"))
    cleaned_text = strip_ansi_and_cr(text)
    if redact:
        cleaned_text = _PEM_BLOCK_RE.sub(_REDACT_PEM_MARK, cleaned_text)
    raw_lines = cleaned_text.splitlines()
    lines_in = len(raw_lines)

    work = [redact_log_secrets(ln) for ln in raw_lines] if redact else list(raw_lines)
    chosen = _detect_profile(work) if profile == "auto" else profile

    stat_lines = work
    if chosen == "ci":
        work = collapse_watch_frames(work)
        stat_lines = work
    elif chosen == "pytest":
        work = distill_pytest_log(work)
    elif chosen == "build":
        work = distill_build_log(work)
    elif chosen == "docker":
        work = distill_docker_log(work)

    work = deduplicate_lines([ln for ln in work if ln.strip() or chosen == "pytest"])
    work = _cap_output(work, max_lines=max_lines, max_bytes=max_bytes)

    distilled = "\n".join(work)
    bytes_out = len(distilled.encode("utf-8"))
    tokens_in = max(1, (bytes_in + 3) // 4) if bytes_in else 0
    tokens_out = (bytes_out + 3) // 4 if bytes_out else 0
    savings_pct = round((1.0 - (bytes_out / bytes_in)) * 100.0, 1) if bytes_in > 0 else 0.0

    error_count = sum(1 for ln in stat_lines if _ERROR_RE.search(ln))
    warning_count = sum(1 for ln in stat_lines if _WARN_RE.search(ln))
    return {
        "profile": chosen,
        "lines_in": lines_in,
        "lines_out": len(work),
        "bytes_in": bytes_in,
        "bytes_out": bytes_out,
        "approx_tokens_saved": max(0, tokens_in - tokens_out),
        "savings_pct": savings_pct,
        "error_count": error_count,
        "warning_count": warning_count,
        "text": distilled,
    }


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--file", type=Path, help="Входной файл лога (по умолчанию stdin)")
    parser.add_argument(
        "--profile",
        choices=("auto", "pytest", "ci", "build", "docker", "generic"),
        default="auto",
    )
    parser.add_argument("--max-lines", type=int, default=80)
    parser.add_argument("--max-bytes", type=int, default=8192)
    parser.add_argument("--keep-secrets", action="store_true", help="Отключить редакцию токенов/ПДн")
    parser.add_argument("--json", action="store_true", help="Вернуть компактный JSON с метриками сжатия")
    args = parser.parse_args(argv)
    raw = args.file.read_text(encoding="utf-8", errors="replace") if args.file is not None else sys.stdin.read()
    report = distill_log(
        raw,
        profile=args.profile,
        max_lines=args.max_lines,
        max_bytes=args.max_bytes,
        redact=not args.keep_secrets,
    )
    if args.json:
        print(json.dumps(report, ensure_ascii=False, separators=(",", ":")))
    else:
        sys.stdout.write(report["text"] + ("\n" if report["text"] else ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
