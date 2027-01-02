"""Детерминированный генератор компактной карты символов репозитория (Python stdlib `ast`).

Позволяет ИИ-агентам (Codex / Antigravity / Claude) находить точные диапазоны строк
функций и классов с первого шага без чтения целиком монолитов (`web_dashboard.py`, `cli.py`, `mcp_server.py`).
"""

from __future__ import annotations

import argparse
import ast
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DIRS = ("src/hh_agent", "scripts")
MAX_METHODS_PER_CLASS = 8
MAX_SYMBOLS_PER_FILE = 18


def _format_file_symbols(path: Path, root: Path, *, with_ranges: bool = False) -> str | None:
    try:
        src = path.read_text(encoding="utf-8")
        tree = ast.parse(src, filename=str(path))
    except (OSError, SyntaxError, UnicodeDecodeError):
        return None

    rel = path.relative_to(root).as_posix()
    lines_count = len(src.splitlines())
    entries: list[str] = []

    for node in tree.body:
        if isinstance(node, ast.ClassDef) and not node.name.startswith("_"):
            methods = [
                n.name
                for n in node.body
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and not n.name.startswith("_")
            ]
            tail = ""
            if methods:
                shown = ",".join(methods[:MAX_METHODS_PER_CLASS])
                if len(methods) > MAX_METHODS_PER_CLASS:
                    shown += f",+{len(methods) - MAX_METHODS_PER_CLASS}"
                tail = f"({shown})"
            loc = f"{node.lineno}-{node.end_lineno}" if with_ranges and node.end_lineno else str(node.lineno)
            entries.append(f"C:{node.name}:{loc}{tail}")
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and not node.name.startswith("_"):
            loc = f"{node.lineno}-{node.end_lineno}" if with_ranges and node.end_lineno else str(node.lineno)
            entries.append(f"{node.name}:{loc}")

    if not entries:
        return None
    if len(entries) > MAX_SYMBOLS_PER_FILE:
        extra = len(entries) - MAX_SYMBOLS_PER_FILE
        entries = [*entries[:MAX_SYMBOLS_PER_FILE], f"+{extra}"]
    return f"{rel} ({lines_count}L): {', '.join(entries)}"


def build_repo_map(
    root: Path = ROOT,
    subdirs: tuple[str, ...] = DEFAULT_DIRS,
    *,
    with_ranges: bool = False,
    query: str | None = None,
) -> str:
    """Строит компактный детерминированный индекс публичных классов и функций."""
    q = query.casefold() if query else None
    rows: list[str] = ["# hh-agent symbol map (path (lines): C:Class:line(methods), func:line)"]
    for sub in subdirs:
        base = root / sub
        if not base.is_dir():
            continue
        for py_file in sorted(base.rglob("*.py")):
            if py_file.name == "__init__.py":
                continue
            line = _format_file_symbols(py_file, root, with_ranges=with_ranges)
            if line and (q is None or q in line.casefold()):
                rows.append(line)
    return "\n".join(rows) + "\n"


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, help="Записать карту в файл (например outputs/repo_map.txt)")
    parser.add_argument("--src-only", action="store_true", help="Индексировать только src/hh_agent")
    parser.add_argument("--ranges", action="store_true", help="Показывать диапазоны строк start-end")
    parser.add_argument("--query", help="Фильтр строк карты по подстроке (регистронезависимый)")
    args = parser.parse_args(argv)
    subdirs = ("src/hh_agent",) if args.src_only else DEFAULT_DIRS
    rendered = build_repo_map(ROOT, subdirs=subdirs, with_ranges=args.ranges, query=args.query)
    if args.out is not None:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(rendered, encoding="utf-8", newline="\n")
    else:
        sys.stdout.write(rendered)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
