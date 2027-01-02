"""Run the complete deterministic verification suite for hh-agent.

Sequential wrapper around fast checks, full PR gate, cycle smoke, live dashboard/Codex
bridge checks, benchmark and developer mutation score. Outputs compact JSON; no secrets.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
PYTHON = sys.executable

CHECKS: tuple[tuple[str, tuple[str, ...], int], ...] = (
    ("try_js", ("node", "scripts/check_try.mjs"), 120),
    ("lint_claims", (PYTHON, "scripts/lint_claims.py"), 120),
    ("markdown_links", (PYTHON, "scripts/check_markdown_links.py"), 120),
    ("offline", (PYTHON, "-S", "scripts/check_offline.py"), 120),
    ("api_pivot", (PYTHON, "scripts/check_api_pivot.py"), 120),
    ("skill_budget", (PYTHON, "scripts/check_skill_budget.py"), 120),
    ("cycle", (PYTHON, "scripts/check_cycle.py"), 300),
    ("runtime", (PYTHON, "scripts/check_runtime.py"), 180),
    ("codex", (PYTHON, "scripts/check_codex.py"), 180),
    ("benchmark", (PYTHON, "scripts/benchmark_local.py", "--size", "2000"), 300),
    ("mutation_score", (PYTHON, "scripts/mutation_score.py", "--json"), 300),
    ("pr_gate", (PYTHON, "scripts/agent_gate.py", "--tier", "pr", "--json"), 600),
)


def _last_line(text: str) -> str:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return lines[-1][:240] if lines else ""


def run_checks(*, skip_live: bool = False) -> dict[str, Any]:
    started = time.perf_counter()
    results: list[dict[str, Any]] = []
    for name, cmd, timeout in CHECKS:
        if skip_live and name in {"runtime", "codex"}:
            results.append({"name": name, "ok": True, "skipped": True})
            continue
        t0 = time.perf_counter()
        try:
            proc = subprocess.run(
                list(cmd), cwd=ROOT, capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=timeout, check=False,
            )
            ok = proc.returncode == 0
            summary = _last_line(proc.stdout) if ok else _last_line(proc.stderr or proc.stdout)
        except (OSError, subprocess.TimeoutExpired) as exc:
            ok = False
            summary = str(exc)[:240]
        results.append({
            "name": name, "ok": ok,
            "elapsed_s": round(time.perf_counter() - t0, 2),
            "summary": summary,
        })
    failed = [item for item in results if not item["ok"]]
    return {
        "ok": not failed,
        "passed": len(results) - len(failed),
        "total": len(results),
        "elapsed_s": round(time.perf_counter() - started, 2),
        "checks": results,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--skip-live", action="store_true", help="Skip runtime/Codex live checks")
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    report = run_checks(skip_live=args.skip_live)
    if args.json:
        print(json.dumps(report, ensure_ascii=False))
    else:
        status = "OK" if report["ok"] else "FAILED"
        print(f"ALL CHECKS {status}: {report['passed']}/{report['total']} in {report['elapsed_s']}s")
        for item in report["checks"]:
            mark = "SKIP" if item.get("skipped") else ("PASS" if item["ok"] else "FAIL")
            print(f"[{mark}] {item['name']}: {item.get('summary', '')}")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
