"""Единый детерминированный шлюз проверок для ИИ-агентов (0 токенов LLM, stdlib-only).

Сжимает 10–15 отдельных вызовов инструментов до 1 команды с параллельным выполнением
и компактным JSON-выводом (<= 80 токенов при успехе, <= 450 токенов при сбое).

Профили:
- `--tier fast`: ruff + инкрементальный mypy + затронутые тесты + check_mutations --changed (2–5 с).
- `--tier pr`: полный параллельный QA-гейт (ruff, mypy --strict, pytest --cov>=82,
  параллельные мутации, lint_claims, check_markdown_links, check_offline, check_api_pivot,
  check_skill_budget, check_try.mjs, сборка и проверка _site во временной папке).
- `--tier release`: `--tier pr` + сборка/проверка sdist/wheel + pre-flight проверка ключа подписи тега.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
MAX_FAILURES_REPORTED = 3
MAX_SNIPPET_CHARS = 320


@dataclass(frozen=True)
class GateCheck:
    name: str
    cmd: tuple[str, ...]
    timeout_s: int = 180


@dataclass(frozen=True)
class GateOutcome:
    name: str
    ok: bool
    returncode: int
    elapsed_s: float
    snippet: str = ""


def _shared_cache_root(root: Path = ROOT) -> Path:
    """Возвращает общий каталог кэша (разделяемый между git worktree)."""
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "--git-common-dir"],
            cwd=root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            common = Path(proc.stdout.strip())
            if not common.is_absolute():
                common = (root / common).resolve()
            return common.parent / ".cache"
    except (OSError, subprocess.TimeoutExpired):
        return root / ".cache"
    return root / ".cache"


def build_shared_env(root: Path = ROOT) -> dict[str, str]:
    cache_root = _shared_cache_root(root)
    env = dict(os.environ)
    env["PYTHONPATH"] = str(root / "src")
    env.setdefault("MYPY_CACHE_DIR", str(cache_root / "mypy"))
    env.setdefault("RUFF_CACHE_DIR", str(cache_root / "ruff"))
    env.setdefault("PYTHONUTF8", "1")
    return env


def detect_changed_files(root: Path = ROOT, base_ref: str | None = None) -> list[str]:
    """Возвращает список изменённых и неотслеживаемых файлов (POSIX-пути)."""
    paths: set[str] = set()
    cmds: list[tuple[bool, list[str]]] = [(True, ["git", "-c", "core.quotepath=false", "status", "--porcelain", "-uall"])]
    if base_ref:
        if base_ref.startswith("-"):
            raise ValueError(f"Invalid base_ref: {base_ref!r}")
        cmds.append((False, ["git", "-c", "core.quotepath=false", "diff", "--name-only", base_ref, "--"]))
    for is_status, cmd in cmds:
        try:
            proc = subprocess.run(
                cmd,
                cwd=root,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=10,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            continue
        if proc.returncode != 0:
            continue
        for raw_line in proc.stdout.splitlines():
            line = raw_line.strip()
            if not line:
                continue
            if is_status:
                rel = raw_line[3:].strip()
                if " -> " in rel:
                    rel = rel.split(" -> ", 1)[1].strip()
            else:
                rel = line
            rel = rel.strip('"').replace("\\", "/")
            if rel:
                paths.add(rel)
    return sorted(paths)


def select_fast_tests(changed_files: list[str], root: Path = ROOT) -> list[str]:
    """Подбирает минимальный релевантный набор тестов под изменённые файлы."""
    tests: set[str] = set()
    for rel in changed_files:
        if rel.startswith("tests/test_") and rel.endswith(".py") and (root / rel).is_file():
            tests.add(rel)
        elif rel.startswith("src/hh_agent/") and rel.endswith(".py"):
            tests.add("tests/test_safety_boundaries.py")
            if rel.startswith(("src/hh_agent/safety/", "src/hh_agent/domain/")):
                tests.update({"tests/test_architecture_boundaries.py", "tests/test_red_team.py"})
            stem = Path(rel).stem
            if stem in {"nlp_guard", "requirements", "radar_tools", "skill_graph"}:
                tests.add("tests/test_negated_skill_lists.py")
            elif stem in {"mcp_server", "mcp_http", "mcp_bridge", "mcp_framing"}:
                tests.add("tests/test_mcp_agents.py")
            elif stem == "monetization":
                tests.add("tests/test_v1210_monetization_and_consultant.py")
            elif stem == "storage_sqlite":
                tests.add("tests/test_pipeline_and_storage.py")
            elif stem == "web_dashboard" or rel.startswith("src/hh_agent/interfaces/web/"):
                tests.add("tests/test_v1200_jcs_speedup_and_web_2027.py")
                if rel.startswith("src/hh_agent/interfaces/web/"):
                    tests.add("tests/test_feed_integrity.py")
            elif stem == "cli":
                tests.add("tests/test_local_workflow.py")
            for cand in sorted((root / "tests").glob("test_*.py")):
                if stem in cand.stem:
                    tests.add(cand.relative_to(root).as_posix())
            if rel.startswith("src/hh_agent/interfaces/cli_cmd/"):
                tests.update({"tests/test_local_workflow.py", "tests/test_cli_modularization.py"})
        elif rel == "tests/negation_parity_cases.json":
            tests.add("tests/test_negated_skill_lists.py")
        elif rel.startswith(("site/", "scripts/build_site.py", "scripts/verify_site.py", "scripts/lint_claims.py", "scripts/check_markdown_links.py")):
            tests.add("tests/test_site_and_repo_hygiene.py")
        elif rel.startswith("examples/skills/") or rel in {
            "scripts/check_skill_budget.py",
            "scripts/gen_repo_map.py",
            "scripts/agent_gate.py",
            "scripts/check_mutations.py",
        }:
            tests.add("tests/test_v1210_2027_live_hardening.py")
            if rel == "scripts/check_mutations.py":
                tests.add("tests/test_safety_boundaries.py")
    if not tests:
        tests.add("tests/test_safety_boundaries.py")
    return sorted(tests)


def _trim_output(stdout: str, stderr: str) -> str:
    combined = "\n".join(part.strip() for part in (stdout, stderr) if part and part.strip()).strip()
    if len(combined) <= MAX_SNIPPET_CHARS:
        return combined
    return "..." + combined[-(MAX_SNIPPET_CHARS - 3) :].lstrip()


def _run_check(check: GateCheck, *, root: Path, env: dict[str, str]) -> GateOutcome:
    t0 = time.perf_counter()
    try:
        proc = subprocess.run(
            list(check.cmd),
            cwd=root,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=check.timeout_s,
            check=False,
        )
        ok = proc.returncode == 0
        if ok:
            snippet = ""
        else:
            combined = "\n".join(part.strip() for part in (proc.stdout, proc.stderr) if part and part.strip()).strip()
            snippet = _distill_failure_snippet(combined)
        return GateOutcome(check.name, ok, proc.returncode, round(time.perf_counter() - t0, 2), snippet)
    except FileNotFoundError:
        return GateOutcome(check.name, False, 127, round(time.perf_counter() - t0, 2), f"Missing executable: {check.cmd[0]}")
    except (OSError, subprocess.TimeoutExpired) as exc:
        return GateOutcome(check.name, False, 124, round(time.perf_counter() - t0, 2), str(exc)[:MAX_SNIPPET_CHARS])


def _run_site_bundle(*, root: Path, env: dict[str, str]) -> GateOutcome:
    t0 = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix="hh-agent-site-") as tmp:
        steps = (
            (sys.executable, "scripts/build_site.py", "--out", tmp),
            (sys.executable, "scripts/verify_site.py", tmp),
            (sys.executable, "scripts/lint_claims.py", tmp),
        )
        for cmd in steps:
            res = _run_check(GateCheck("site", cmd, timeout_s=120), root=root, env=env)
            if not res.ok:
                return GateOutcome("site", False, res.returncode, round(time.perf_counter() - t0, 2), res.snippet)
    return GateOutcome("site", True, 0, round(time.perf_counter() - t0, 2))


def _verify_signing_key_ready(root: Path, env: dict[str, str], t0: float) -> GateOutcome:
    def fail(message: str) -> GateOutcome:
        return GateOutcome("dist_and_signing", False, 1, round(time.perf_counter() - t0, 2), message)

    def query(*args: str) -> str:
        return subprocess.run(
            args, cwd=root, env=env, capture_output=True, text=True, encoding="utf-8",
            timeout=20, check=True,
        ).stdout.strip()

    try:
        key = query("git", "config", "--get", "user.signingkey")
        if not key:
            return fail("user.signingkey is empty")
        if query("git", "config", "--get", "gpg.format") != "ssh":
            return fail("Release preflight requires SSH signing")
        if key.startswith("key::"):
            public = key.removeprefix("key::")
        else:
            path = Path(key).expanduser()
            if not path.is_absolute():
                path = root / path
            if not path.name.endswith(".pub"):
                path = Path(str(path) + ".pub")
            if not path.is_file():
                return fail("Missing .pub file for user.signingkey")
            public = path.read_text(encoding="utf-8").strip()
        login = query("gh", "api", "user", "--jq", ".login")
        if not re.fullmatch(r"[a-zA-Z0-9-]+", login):
            return fail("Cannot identify GitHub signer")
        registered = query("gh", "api", f"users/{login}/ssh_signing_keys", "--paginate", "--jq", ".[].key")
        identity = public.split()[:2]
        if len(identity) != 2 or not any(line.split()[:2] == identity for line in registered.splitlines()):
            return fail("user.signingkey is not registered as a GitHub SSH Signing Key")
        # Sign a disposable Git object without updating a branch or creating a tag.
        probe = query("git", "commit-tree", "-S", "HEAD^{tree}", "-m", "hh-agent signing preflight")
        query("git", "verify-commit", probe)
    except (OSError, subprocess.SubprocessError, UnicodeError) as exc:
        return fail(f"SSH signing preflight failed ({type(exc).__name__}). Check Git, gh auth and allowedSignersFile.")
    return GateOutcome("dist_and_signing", True, 0, round(time.perf_counter() - t0, 2))


def _run_dist_and_signing(*, root: Path, env: dict[str, str]) -> GateOutcome:
    t0 = time.perf_counter()
    egg_info = root / "src" / "hh_agent.egg-info"
    existed_before = egg_info.exists()
    with tempfile.TemporaryDirectory(prefix="hh-agent-dist-") as tmp:
        for cmd in (
            (sys.executable, "-m", "build", "--no-isolation", "--outdir", tmp),
            (sys.executable, "scripts/verify_dist.py", tmp),
        ):
            res = _run_check(GateCheck("dist", cmd, timeout_s=180), root=root, env=env)
            if not res.ok:
                if not existed_before and egg_info.exists():
                    shutil.rmtree(egg_info, ignore_errors=True)
                return GateOutcome("dist", False, res.returncode, round(time.perf_counter() - t0, 2), res.snippet)
    if not existed_before and egg_info.exists():
        shutil.rmtree(egg_info, ignore_errors=True)
    return _verify_signing_key_ready(root, env, t0)


def build_checks(
    tier: str,
    *,
    root: Path = ROOT,
    base_ref: str | None = None,
    workers: str = "auto",
    pytest_tmp: Path | None = None,
) -> list[GateCheck]:
    py = sys.executable
    cache_root = _shared_cache_root(root)
    pytest_cache_args: tuple[str, ...] = ("-o", f"cache_dir={cache_root / 'pytest'}")
    basetemp_args: tuple[str, ...] = ("--basetemp", str(pytest_tmp)) if pytest_tmp is not None else ()
    if tier == "fast":
        changed = detect_changed_files(root, base_ref=base_ref)
        changed_py = [p for p in changed if p.endswith(".py") and (root / p).is_file()]
        changed_src = [p for p in changed_py if p.startswith("src/hh_agent/")]
        tests = select_fast_tests(changed, root=root)
        mut_cmd: tuple[str, ...] = (
            (py, "scripts/check_mutations.py", "--changed", "--targeted", "--base-ref", base_ref, "--workers", workers)
            if base_ref
            else (py, "scripts/check_mutations.py", "--changed", "--targeted", "--workers", workers)
        )
        checks: list[GateCheck] = [
            GateCheck("pytest_fast", (py, "-m", "pytest", "-q", "--tb=short", *pytest_cache_args, *basetemp_args, *tests), timeout_s=120),
            GateCheck("mutations_changed", mut_cmd, timeout_s=120),
            GateCheck("skill_budget", (py, "scripts/check_skill_budget.py"), timeout_s=30),
        ]
        if changed_py:
            checks.insert(0, GateCheck("ruff", (py, "-m", "ruff", "check", *changed_py), timeout_s=60))
        if changed_src:
            checks.append(GateCheck("mypy_changed", (py, "-m", "mypy", "--strict", *changed_src), timeout_s=90))
        if any(
            p.endswith((".md", ".cff"))
            or p in {"src/hh_agent/__init__.py", "src/hh_agent/interfaces/mcp_server.py", "src/hh_agent/application/sandbox_eval.py"}
            or p in {"pyproject.toml", "BANNED_CLAIMS.txt", "data/fixtures/holdout_multidomain.json", "scripts/lint_claims.py", "scripts/check_mutations.py"}
            for p in changed
        ):
            checks.append(GateCheck("lint_claims", (py, "scripts/lint_claims.py"), timeout_s=60))
            checks.append(GateCheck("markdown_links", (py, "scripts/check_markdown_links.py"), timeout_s=60))
        if any(p.startswith(("site/try.", "scripts/check_try.mjs", "tests/negation_parity_cases.json")) for p in changed):
            checks.append(GateCheck("try_js", ("node", "scripts/check_try.mjs"), timeout_s=60))
        return checks

    checks = [
        GateCheck("ruff", (py, "-m", "ruff", "check", "src", "tests", "scripts"), timeout_s=90),
        GateCheck("mypy", (py, "-m", "mypy", "--strict", "src/hh_agent"), timeout_s=180),
        GateCheck(
            "pytest",
            (py, "-m", "pytest", "-q", "--tb=short", *pytest_cache_args, *basetemp_args, "--cov=hh_agent", "--cov-branch", "--cov-fail-under=82"),
            timeout_s=300,
        ),
        GateCheck(
            "mutations",
            (
                py,
                "scripts/check_mutations.py",
                "--workers",
                str(max(1, min((os.cpu_count() or 2) // 2, 4))) if workers == "auto" else workers,
            ),
            timeout_s=240,
        ),
        GateCheck("lint_claims", (py, "scripts/lint_claims.py"), timeout_s=60),
        GateCheck("markdown_links", (py, "scripts/check_markdown_links.py"), timeout_s=60),
        GateCheck("offline", (py, "-S", "scripts/check_offline.py"), timeout_s=60),
        GateCheck("api_pivot", (py, "scripts/check_api_pivot.py"), timeout_s=60),
        GateCheck("skill_budget", (py, "scripts/check_skill_budget.py"), timeout_s=30),
    ]
    checks.append(GateCheck("try_js", ("node", "scripts/check_try.mjs"), timeout_s=60))
    return checks


def _distill_failure_snippet(raw: str) -> str:
    if not raw:
        return ""
    scripts_dir = str(Path(__file__).resolve().parent)
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    from log_distill import distill_log

    return str(distill_log(raw, profile="auto", max_lines=16, max_bytes=480, redact=True)["text"])


def format_compact_report(tier: str, outcomes: list[GateOutcome], total_elapsed_s: float) -> dict[str, Any]:
    """Возвращает строго ограниченный по размеру отчёт (<= 80 токенов при PASS, дистиллированный при FAIL)."""
    passed = [o.name for o in outcomes if o.ok]
    failed = [o for o in outcomes if not o.ok]
    report: dict[str, Any] = {
        "ok": not failed,
        "tier": tier,
        "passed": len(passed),
        "total": len(outcomes),
        "elapsed_s": round(total_elapsed_s, 2),
    }
    if failed:
        report["failed_count"] = len(failed)
        report["failures"] = [
            {"name": o.name, "rc": o.returncode, "err": _distill_failure_snippet(o.snippet)}
            for o in failed[:MAX_FAILURES_REPORTED]
        ]
    return report


def run_gate(
    tier: str,
    *,
    root: Path = ROOT,
    base_ref: str | None = None,
    workers: str = "auto",
) -> dict[str, Any]:
    t0 = time.perf_counter()
    env = build_shared_env(root)
    pytest_tmp = _shared_cache_root(root) / f"pytest_tmp_{os.getpid()}_{tier}"
    shutil.rmtree(pytest_tmp, ignore_errors=True)
    pytest_tmp.parent.mkdir(parents=True, exist_ok=True)
    env["COVERAGE_FILE"] = str(pytest_tmp / ".coverage")
    checks = build_checks(tier, root=root, base_ref=base_ref, workers=workers, pytest_tmp=pytest_tmp)
    max_workers = max(1, min(len(checks) + 2, (os.cpu_count() or 2)))

    outcomes: list[GateOutcome] = []
    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
            futures = [pool.submit(_run_check, chk, root=root, env=env) for chk in checks]
            if tier in {"pr", "release"}:
                futures.append(pool.submit(_run_site_bundle, root=root, env=env))
            # dist/signing выполняется после завершения пула, чтобы build не гонялся с pytest/mypy за egg-info.
            # (sequential dist_and_signing below)
            for fut in concurrent.futures.as_completed(futures):
                outcomes.append(fut.result())
        if tier == "release":
            outcomes.append(_run_dist_and_signing(root=root, env=env))
    finally:
        shutil.rmtree(pytest_tmp, ignore_errors=True)

    outcomes.sort(key=lambda o: o.name)
    return format_compact_report(tier, outcomes, time.perf_counter() - t0)


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tier", choices=("fast", "pr", "release"), default="fast")
    parser.add_argument("--base-ref", help="Опорный git ref для выбора изменённых файлов в --tier fast")
    parser.add_argument("--workers", default="auto", help="Потоки для check_mutations.py (auto или N)")
    parser.add_argument("--json", action="store_true", help="Компактный JSON-вывод в одну строку")
    args = parser.parse_args(argv)
    report = run_gate(args.tier, root=ROOT, base_ref=args.base_ref, workers=args.workers)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, separators=(",", ":")))
    else:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
