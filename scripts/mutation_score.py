"""Lightweight deterministic operator-mutation score for critical hh-agent modules.

Unlike ``check_mutations.py`` (47 hand-authored boundary cases), this script generates
comparison-operator mutants automatically with stdlib AST and runs a focused test file
for each module. It is intentionally conservative: single-operator comparisons only,
deterministic sampling per module, isolated temporary package copies.
"""

from __future__ import annotations

import argparse
import ast
import concurrent.futures
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]

TARGETS: tuple[tuple[str, str, int], ...] = (
    ("safety/notary.py", "tests/test_safety_boundaries.py tests/test_konkovdv_sota.py tests/test_deep_seams.py", 6),
    ("application/calibration.py", "tests/test_properties_and_contracts_v160.py tests/test_deep_seams.py tests/test_audit_fixes_v150.py tests/test_audit_remediation_2027.py", 6),
    ("application/bandit.py", "tests/test_deep_seams.py tests/test_audit_fixes_v150.py tests/test_sota_integration.py tests/test_audit_remediation_2027.py", 6),
    ("safety/jcs_merkle.py", "tests/test_konkovdv_sota.py tests/test_properties_and_contracts_v160.py tests/test_deep_seams.py", 6),
    ("domain/salary_tax.py", "tests/test_red_team.py tests/test_properties_and_contracts_v160.py tests/test_safety_boundaries.py tests/test_audit_remediation_2027.py", 6),
)

_OP_TEXT: dict[type[ast.cmpop], str] = {
    ast.Lt: "<",
    ast.LtE: "<=",
    ast.Gt: ">",
    ast.GtE: ">=",
    ast.Eq: "==",
    ast.NotEq: "!=",
    ast.Is: "is",
    ast.IsNot: "is not",
    ast.In: "in",
    ast.NotIn: "not in",
}
_NEGATION: dict[str, str] = {
    "<": "<=",
    "<=": "<",
    ">": ">=",
    ">=": ">",
    "==": "!=",
    "!=": "==",
    "is": "is not",
    "is not": "is",
    "in": "not in",
    "not in": "in",
}
_OP_RE = re.compile(r"<=|>=|==|!=|<|>|\bis\s+not\b|\bis\b|\bnot\s+in\b|\bin\b")


def _offset(lines: list[str], lineno: int, col: int) -> int:
    return sum(len(line) for line in lines[: lineno - 1]) + col


def iter_mutants(rel_path: str) -> list[tuple[str, str, int, int]]:
    """Return (replacement_text, original_operator, start, end) for single-operator comparisons."""
    path = ROOT / "src" / "hh_agent" / rel_path
    source = path.read_text(encoding="utf-8")
    lines = source.splitlines(keepends=True)
    tree = ast.parse(source, filename=str(path))
    found: list[tuple[int, int, str, str]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Compare) or len(node.ops) != 1:
            continue
        left = node.left
        comparator = node.comparators[0]
        if not hasattr(left, "end_lineno") or not hasattr(left, "end_col_offset"):
            continue
        start = _offset(lines, left.end_lineno, left.end_col_offset)
        end = _offset(lines, comparator.lineno, comparator.col_offset)
        if start < 0 or end <= start:
            continue
        segment = source[start:end]
        match = _OP_RE.search(segment)
        if not match:
            continue
        original_token = _OP_TEXT.get(type(node.ops[0]))
        if original_token is None:
            continue
        start += match.start()
        end = start + (match.end() - match.start())
        replacement = _NEGATION[original_token]
        found.append((start, end, original_token, replacement))
    # deterministic order by source location, unique
    found.sort()
    unique: set[tuple[int, int]] = set()
    result: list[tuple[str, str, int, int]] = []
    for start, end, original, replacement in found:
        if (start, end) in unique:
            continue
        unique.add((start, end))
        result.append((replacement, original, start, end))
    return result, source, path


def _run_tests(temp_src: Path, test_files: str) -> bool:
    test_args = test_files.split()
    env = dict(os.environ)
    env["PYTHONPATH"] = str(temp_src)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
    env["PYTEST_ADDOPTS"] = ""
    basetemp = temp_src / f"pytest_{os.getpid()}_{time.monotonic_ns()}"
    cmd = [
        sys.executable, "-B", "-m", "pytest", "-q", "-x", "--tb=no",
        "-p", "no:cacheprovider", "-o", "pythonpath=",
        "--basetemp", str(basetemp), *test_args,
    ]
    try:
        proc = subprocess.run(
            cmd, cwd=ROOT, env=env, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=90, check=False,
        )
        return proc.returncode == 0
    finally:
        shutil.rmtree(basetemp, ignore_errors=True)


def _run_one(task: tuple[str, str, int, str, str, int, int, str]) -> dict[str, Any]:
    rel_path, test_file, index, replacement, original, start, end, source = task
    with tempfile.TemporaryDirectory(prefix="hh-mut-score-") as tmp:
        tmp_path = Path(tmp)
        temp_src = tmp_path / "src"
        shutil.copytree(ROOT / "src" / "hh_agent", temp_src / "hh_agent")
        mutated = source[:start] + replacement + source[end:]
        (temp_src / "hh_agent" / rel_path).write_text(mutated, encoding="utf-8")
        passed = _run_tests(temp_src, test_file)
    return {
        "file": rel_path,
        "test": test_file,
        "index": index,
        "from": original,
        "to": replacement,
        "status": "killed" if not passed else "survived",
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--limit", type=int, default=0, help="Max mutants per file (0 = target default)")
    parser.add_argument("--workers", type=int, default=4, help="Parallel mutation workers (default: 4)")
    args = parser.parse_args(argv)
    t0 = time.perf_counter()
    tasks: list[tuple[str, str, int, str, str, int, int, str]] = []
    for rel_path, test_file, default_limit in TARGETS:
        mutants, source, _path = iter_mutants(rel_path)
        limit = args.limit if args.limit > 0 else default_limit
        for index, (replacement, original, start, end) in enumerate(mutants[:limit]):
            tasks.append((rel_path, test_file, index, replacement, original, start, end, source))
    workers = max(1, min(int(args.workers), len(tasks) or 1))
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        details = list(pool.map(_run_one, tasks))
    details.sort(key=lambda item: (item["file"], item["index"]))
    killed = sum(1 for item in details if item["status"] == "killed")
    total = len(details)
    score = round(killed / total, 4) if total else 0.0
    report = {
        "ok": total > 0,
        "killed": killed,
        "total": total,
        "score": score,
        "workers": workers,
        "elapsed_s": round(time.perf_counter() - t0, 2),
        "mutants": details,
    }
    if args.json:
        print(json.dumps(report, ensure_ascii=False))
    else:
        print(f"auto mutation score: {killed}/{total} = {score:.2%} in {report['elapsed_s']}s")
        for item in details:
            if item["status"] == "survived":
                print(f"SURVIVED {item['file']}: {item['from']} -> {item['to']} (test {item['test']})")
    return 0 if total > 0 else 1

if __name__ == "__main__":
    raise SystemExit(main())
