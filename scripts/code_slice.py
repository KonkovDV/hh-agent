"""Точечное AST-чтение кода и карта изменённых символов (0 токенов LLM, stdlib `ast`).

Позволяет ИИ-агентам получать скелеты файлов (`--outline`), срезы конкретных
функций/классов только с нужными импортами (`--symbol`), AST-точные ссылки (`--refs`)
и список затронутых символов из `git diff` (`--diff-symbols`).
"""

from __future__ import annotations

import argparse
import ast
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
_HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")


def _format_signature(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    prefix = "async def " if isinstance(node, ast.AsyncFunctionDef) else "def "
    args_src = ast.unparse(node.args)
    ret = f" -> {ast.unparse(node.returns)}" if node.returns is not None else ""
    doc = ast.get_docstring(node, clean=True) or ""
    first_doc = f"  # {doc.splitlines()[0][:72]}" if doc else ""
    return f"{prefix}{node.name}({args_src}){ret}  L{node.lineno}-L{node.end_lineno}{first_doc}"


def outline_file(path: Path, *, include_private: bool = False) -> list[str]:
    """Возвращает компактный AST-скелет классов и функций без тел."""
    src = path.read_text(encoding="utf-8")
    tree = ast.parse(src, filename=str(path))
    rows: list[str] = []
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            if not include_private and node.name.startswith("_"):
                continue
            rows.append(f"C:{node.name}  L{node.lineno}-L{node.end_lineno}")
            for child in node.body:
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    if not include_private and child.name.startswith("_"):
                        continue
                    rows.append(f"  {_format_signature(child)}")
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if not include_private and node.name.startswith("_"):
                continue
            rows.append(_format_signature(node))
    return rows


def _find_symbol_node(tree: ast.Module, symbol: str) -> ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef | None:
    if "." in symbol:
        cls_name, meth_name = symbol.split(".", 1)
        for node in tree.body:
            if isinstance(node, ast.ClassDef) and node.name == cls_name:
                for child in node.body:
                    if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) and child.name == meth_name:
                        return child
        return None
    for node in tree.body:
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == symbol:
            return node
    return None


def _referenced_imports(tree: ast.Module, target: ast.AST) -> list[str]:
    used: set[str] = set()
    for node in ast.walk(target):
        if isinstance(node, ast.Name):
            used.add(node.id)
    selected: list[str] = []
    for node in tree.body:
        if isinstance(node, ast.Import):
            hits = [a for a in node.names if (a.asname or a.name.split(".", 1)[0]) in used]
            if hits:
                items = ", ".join(f"{a.name} as {a.asname}" if a.asname else a.name for a in hits)
                selected.append(f"import {items}")
        elif isinstance(node, ast.ImportFrom):
            hits = [a for a in node.names if (a.asname or a.name) in used]
            if hits:
                dots = "." * node.level
                mod = node.module or ""
                items = ", ".join(f"{a.name} as {a.asname}" if a.asname else a.name for a in hits)
                selected.append(f"from {dots}{mod} import {items}")
    return selected


def slice_symbol(path: Path, symbol: str, *, with_imports: bool = False) -> str:
    """Извлекает исходный код конкретного класса, функции или `Class.method`."""
    src = path.read_text(encoding="utf-8")
    lines = src.splitlines()
    tree = ast.parse(src, filename=str(path))
    target = _find_symbol_node(tree, symbol)
    if target is None or target.end_lineno is None:
        raise ValueError(f"Symbol '{symbol}' not found in {path}")
    out: list[str] = []
    if with_imports:
        imps = _referenced_imports(tree, target)
        if imps:
            out.append("# referenced imports:")
            out.extend(imps)
            out.append("")
    out.append(f"# {path.as_posix()}::{symbol} (L{target.lineno}-L{target.end_lineno})")
    for ln in range(target.lineno, target.end_lineno + 1):
        out.append(f"{ln:4d}: {lines[ln - 1]}")
    return "\n".join(out)


def find_references(symbol: str, *, base_dir: Path, root: Path = ROOT, max_hits: int = 30) -> list[str]:
    """Ищет AST-ссылки на идентификатор или атрибут, игнорируя строки и комментарии."""
    hits: list[str] = []
    if not base_dir.is_dir():
        return hits
    for py_file in sorted(base_dir.rglob("*.py")):
        try:
            src = py_file.read_text(encoding="utf-8")
            if symbol not in src:
                continue
            tree = ast.parse(src, filename=str(py_file))
        except (OSError, SyntaxError, UnicodeDecodeError):
            continue
        lines = src.splitlines()
        rel = py_file.relative_to(root).as_posix() if py_file.is_relative_to(root) else py_file.as_posix()
        seen_lines: set[int] = set()
        for node in ast.walk(tree):
            line_no: int | None = None
            if (isinstance(node, ast.Name) and node.id == symbol) or (
                isinstance(node, ast.Attribute) and node.attr == symbol
            ):
                line_no = node.lineno
            if line_no is None or line_no in seen_lines:
                continue
            seen_lines.add(line_no)
            hits.append(f"{rel}:{line_no}: {lines[line_no - 1].strip()}")
            if len(hits) >= max_hits:
                return hits
    return hits


def _parse_diff_changed_lines(diff_text: str) -> dict[str, list[int]]:
    changed: dict[str, list[int]] = {}
    cur_file: str | None = None
    for ln in diff_text.splitlines():
        if ln.startswith("+++ b/"):
            cur_file = ln[6:].strip()
            changed.setdefault(cur_file, [])
        elif ln.startswith("@@ ") and cur_file is not None:
            m = _HUNK_RE.match(ln)
            if m:
                start = int(m.group(1))
                count = int(m.group(2)) if m.group(2) is not None else 1
                if count == 0:
                    changed[cur_file].append(start)
                else:
                    changed[cur_file].extend(range(start, start + count))
    return changed


def map_diff_symbols(base_ref: str | None = None, *, root: Path = ROOT) -> list[dict[str, Any]]:
    """Отображает изменённые строки `git diff -U0` в конкретные AST-символы."""
    cmd = ["git", "-c", "core.quotepath=false", "diff", "-U0"]
    if base_ref:
        if base_ref.startswith("-"):
            raise ValueError(f"Invalid base_ref: {base_ref!r}")
        cmd.extend([base_ref, "--"])
    diff_text = subprocess.run(
        cmd,
        cwd=root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True,
    ).stdout
    changed_map = _parse_diff_changed_lines(diff_text)
    results: list[dict[str, Any]] = []
    for rel, line_nums in sorted(changed_map.items()):
        if not rel.endswith(".py"):
            continue
        fp = root / rel
        if not fp.is_file():
            continue
        try:
            tree = ast.parse(fp.read_text(encoding="utf-8"), filename=str(fp))
        except (OSError, SyntaxError, UnicodeDecodeError):
            continue
        hits: dict[tuple[str, int, int], None] = {}
        for ln in line_nums:
            matched: str | None = None
            span = (ln, ln)
            for node in tree.body:
                if isinstance(node, ast.ClassDef) and node.end_lineno and node.lineno <= ln <= node.end_lineno:
                    matched = node.name
                    span = (node.lineno, node.end_lineno)
                    for child in node.body:
                        if (
                            isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef))
                            and child.end_lineno
                            and child.lineno <= ln <= child.end_lineno
                        ):
                            matched = f"{node.name}.{child.name}"
                            span = (child.lineno, child.end_lineno)
                            break
                    break
                if (
                    isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                    and node.end_lineno
                    and node.lineno <= ln <= node.end_lineno
                ):
                    matched = node.name
                    span = (node.lineno, node.end_lineno)
                    break
            hits[(matched or "<module>", span[0], span[1])] = None
        for sym, start, end in hits:
            results.append({"file": rel, "symbol": sym, "start_line": start, "end_line": end})
    return results


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--outline", type=Path, help="Компактный AST-скелет .py файла")
    group.add_argument("--symbol", help="Срез формата PATH::SYMBOL или PATH::Class.method")
    group.add_argument("--refs", help="AST-поиск ссылок на идентификатор/атрибут")
    group.add_argument("--diff-symbols", nargs="?", const="", help="Символы, затронутые git diff [BASE_REF]")
    parser.add_argument("--include-private", action="store_true")
    parser.add_argument("--with-imports", action="store_true")
    parser.add_argument("--dir", type=Path, default=Path("src/hh_agent"))
    parser.add_argument("--max-hits", type=int, default=30)
    args = parser.parse_args(argv)

    if args.outline is not None:
        print("\n".join(outline_file(args.outline, include_private=args.include_private)))
        return 0
    if args.symbol is not None:
        if "::" not in args.symbol:
            raise SystemExit("Expected PATH::SYMBOL")
        rel_path, sym = args.symbol.split("::", 1)
        print(slice_symbol(Path(rel_path), sym, with_imports=args.with_imports))
        return 0
    if args.refs is not None:
        base_dir = args.dir if args.dir.is_absolute() else ROOT / args.dir
        print("\n".join(find_references(args.refs, base_dir=base_dir, root=ROOT, max_hits=args.max_hits)))
        return 0
    base_ref = args.diff_symbols or None
    print(json.dumps(map_diff_symbols(base_ref, root=ROOT), ensure_ascii=False, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
