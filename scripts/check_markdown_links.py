"""Проверка относительных ссылок и запрет локальных путей в Markdown-файлах.

Проверяет без сторонних зависимостей:
1. Отсутствие `file://` ссылок.
2. Отсутствие абсолютных путей Windows (`C:\\`, `C:/`).
3. Существование всех относительных Markdown-ссылок внутри репозитория.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKIP_DIRS = {".git", ".pytest_cache", "__pycache__", "outputs", "_site", ".venv", "venv", "build", "dist", ".cache", ".mcp-trash"}
FENCED_BLOCK_RE = re.compile(r"```.*?```", re.DOTALL)
LINK_RE = re.compile(r"!?\[[^\[\]\n]*\]\(([^)\n]+)\)")
WIN_DRIVE_RE = re.compile(r"(?<![A-Za-z])[A-Za-z]:[\\/][^\s)`\"']+")


def check_markdown_links(root: Path = ROOT) -> list[str]:
    errors: list[str] = []
    for path in sorted(root.rglob("*.md")):
        rel_parts = path.relative_to(root).parts
        if any(part in SKIP_DIRS or part.endswith(".egg-info") for part in rel_parts):
            continue
        rel = path.relative_to(root).as_posix()
        raw = path.read_text(encoding="utf-8", errors="ignore")
        cleaned = FENCED_BLOCK_RE.sub("", raw)

        for match in LINK_RE.finditer(cleaned):
            href = match.group(1).strip().split()[0].strip("<>")
            if href.startswith(("http://", "https://", "mailto:", "#")):
                continue
            if href.lower().startswith("file://"):
                errors.append(f"{rel}: запрещённая локальная ссылка {href}")
                continue
            if WIN_DRIVE_RE.search(href):
                errors.append(f"{rel}: абсолютный путь Windows в ссылке {href}")
                continue
            target_rel = href.split("#", 1)[0]
            if not target_rel:
                continue
            target = (path.parent / target_rel).resolve()
            if not target.exists():
                errors.append(f"{rel}: битая ссылка {href}")

        for line_no, line in enumerate(cleaned.splitlines(), start=1):
            if "file:///" in line.lower():
                errors.append(f"{rel}:{line_no}: найдена строка file:///")
            # Ignore regex/test examples describing Windows paths inside inline code when clearly not a link.
    return errors


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    errors = check_markdown_links()
    if errors:
        sys.stderr.write("Ошибки check_markdown_links:\n" + "\n".join(f"- {e}" for e in errors) + "\n")
        return 1
    print("MARKDOWN_LINKS OK: битых и локальных file:// ссылок не найдено")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
