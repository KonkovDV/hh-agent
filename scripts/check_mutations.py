"""Run boundary tests against one seeded defect at a time, outside the working tree."""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import queue
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from xml.etree import ElementTree

ROOT = Path(__file__).resolve().parents[1]
TEST = "test_safety_boundaries.py"
# Each replacement must be unique and fail the intended test by assertion.
CASES = (
    ("safety/notary.py", "warning_count > 0", "warning_count > 1", "test_one_warning_changes_outcome"),
    ("safety/mandate_outbox.py", "max(1, ttl_minutes)", "max(2, ttl_minutes)", "test_minimum_mandate_lifetime"),
    ("safety/jcs_merkle.py", "abs(value) > MAX_SAFE_INT", "abs(value) > MAX_SAFE_INT + 1", "test_json_integer_range"),
    ("safety/url_guard.py", "100.100.100.200", "100.100.100.202", "test_metadata_exception_is_narrow"),
    ("interfaces/mcp_framing.py", "int(digits) > MAX_MESSAGE_BYTES", "int(digits) > MAX_MESSAGE_BYTES + 1",
     "test_frame_limit_is_inclusive"),
    ("infrastructure/daily_backups.py", "result = verify_workspace_backup(target)",
     'result = {"profile_included": True, "created_day_utc": day.isoformat()}',
     "test_daily_backup_verifies_existing_slot_on_restart"),
    ("infrastructure/backup.py", "any(p.exists() for p in sidecars)", "False",
     "test_restore_refuses_live_wal_sidecar"),
    ("domain/salary_tax.py", "return _annual_net(amount) // 12 if gross else amount",
     "return net_monthly(amount) if gross else amount",
     "test_whole_net_rub_does_not_round_before_comparison"),
    ("application/a2a_protocol.py", "return self._failed_by_employer.get(key, 0) >= self.max_failed_probes",
     "return False",
     "test_probe_guard_locks_after_max_failed_probes"),
    ("application/story_bank.py", "if not check.passed:", "if False:",
     "test_story_bank_adapt_enforces_claim_verifier"),
    ("application/followup.py",
     "if application.state is ApplicationState.PAUSED_HUMAN_ACTION:\n            return []\n        if application.state not in _ACTIVE_FOLLOWUP_STATES:\n            return []",
     "if application.state not in _ACTIVE_FOLLOWUP_STATES and application.state is not ApplicationState.PAUSED_HUMAN_ACTION:\n            return []",
     "test_followup_blocks_paused_human_action"),
    ("application/reply_watch.py", "auto_update_tracker = False", "auto_update_tracker = True",
     "test_reply_watch_never_mutates_application_state"),
    ("application/ghost_jobs.py", "ghost_hard_block = False", "ghost_hard_block = True",
     "test_ghost_jobs_is_advisory_not_hard_block"),
    ("application/offer_stage.py", "delta_net_rub = offered_net - desired",
     "delta_net_rub = int(round((offered_net - desired) / 100) * 100)",
     "test_salary_gap_uses_exact_whole_rubles"),
    ("application/offer_stage.py", "contract_disclaimer = LEGAL_DISCLAIMER", 'contract_disclaimer = ""',
     "test_contract_companion_includes_disclaimer"),
    ("application/skill_graph.py", "if expected_sha256 is not None and digest != expected_sha256:", "if False:",
     "test_esco_snapshot_verifies_sha256"),
    ("safety/prompt_guard.py",
     'cleaned, sanitized_count = _SPOTLIGHT_DELIMITER_RE.subn(" [DELIM_ESCAPED] ", cleaned)',
     "sanitized_count = 0",
     "test_spotlight_neutralizes_delimiters"),
    ("application/sandbox_eval.py",
     "if expected_sha256 is not None and digest != expected_sha256:",
     "if False:",
     "test_holdout_sha256_pin_fails_closed"),
    ("domain/salary_tax.py",
     "if ref >= eff_date:",
     "if ref > eff_date:",
     "test_mrot_2027_effective_date_boundary_is_inclusive"),
    ("infrastructure/credentials_import.py",
     'raise ValueError("CREDENTIAL_SOURCE_SELF_DECLARED_FORBIDDEN")',
     "return VerificationLevel.SELF_DECLARED",
     "test_credentials_import_rejects_self_declared"),
    ("infrastructure/hh_api_adapter.py",
     "after_cutoff = ref_date >= HH_API_VACANCY_POLICY_DATE",
     "after_cutoff = ref_date > HH_API_VACANCY_POLICY_DATE",
     "test_api_pivot_cutoff_date_is_inclusive"),
    ("interfaces/attestation_export.py",
     "if str(k) in _OVERSIGHT_SAFE_META_KEYS",
     "if True",
     "test_oversight_log_strips_pii_metadata"),
    ("application/market_intelligence.py",
     "if len(vals) < eff_min_cell:",
     "if len(vals) < 1:",
     "test_sector_arbitrage_enforces_min_cell"),
    ("application/pii.py",
     '_ID_CHAR = r"A-Za-zА-Яа-яЁё0-9_"',
     '_ID_CHAR = r"0-9"',
     "test_pii_phone_redaction_preserves_hex_ids"),
    ("application/radar_tools.py",
     "elif m_single:",
     "elif False:",
     "test_telegram_parser_extracts_single_rub_salary"),
    ("application/radar_tools.py",
     '_REMOTE_FORMAT_RE = re.compile(r"\\b(?:удаленн[а-я]*|удаленк[а-я]*|remote|telecommute)\\b")',
     '_REMOTE_FORMAT_RE = re.compile(r"\\b(?:удаленк[а-я]*|remote|telecommute)\\b")',
     "test_work_format_detects_udalenno_without_false_positive_on_deleted"),
    ("application/radar_tools.py",
     'v.split(";", 1)[0].strip().lower() == "application/ld+json"',
     'v.strip().lower() == "application/ld+json"',
     "test_html_jobposting_parser_handles_ld_json_charset_and_strips_tags"),
    ("application/offer_stage.py",
     "if newlines >= 2:",
     "if newlines >= 3:",
     "test_contract_splitter_splits_paragraphs_and_sentences_linearly"),
    ("infrastructure/vacancy_inbox.py",
     "_MAX_FEED_VACANCIES = 64",
     "_MAX_FEED_VACANCIES = 0",
     "test_vacancy_inbox_ingests_json_csv_feed_and_skips_closed_rows"),
    ("safety/jcs_merkle.py",
     "if not text.isascii():",
     "if False:",
     "test_jcs_fast_string_rejects_lone_surrogate"),
    ("interfaces/web/runtime.py",
     'if not raw_bytes or len(raw_bytes) > _MAX_FEED_UPLOAD_BYTES or b"\\x00" in raw_bytes:',
     "if False:",
     "test_web_career_feed_upload_rejects_nul_and_oversized"),
    ("infrastructure/notifiers.py",
     "safe_title = redactor.redact(vacancy.title).text",
     "safe_title = vacancy.title",
     "test_console_notifier_redacts_embedded_pii"),
    ("application/radar_tools.py",
     "skills = tuple(sorted(extract_positive_tech_terms(text, _PARSER_TECH_TERMS, _PARSER_SYNONYM_MAP)))",
     'skills = tuple(sorted(extract_positive_tech_terms(text, frozenset({"python", "docker"}), {})))',
     "test_telegram_parser_extracts_agentic_skills_with_negex"),
    ("infrastructure/loaders.py",
     "if lo is None and hi is None and fallback_amt is not None:",
     "if False:",
     "test_vacancy_from_dict_accepts_salary_amount_shorthand"),
    ("application/precision_strategy.py",
     '_SUBMITTED_STATES = ("SUBMITTED", "VIEWED", "CHAT_AI_FOLLOWUP", "INVITED", "REJECTED")',
     '_SUBMITTED_STATES = ("SUBMITTED", "VIEWED", "CHAT_AI_FOLLOWUP", "INVITED", "REJECTED", "WITHDRAWN")',
     "test_funnel_diagnostics_excludes_withdrawn_from_submitted_count"),
    ("application/monetization.py",
     "if ref >= expires_dt:",
     "if ref > expires_dt:",
     "test_commercial_entitlement_fails_closed_on_tamper_and_expiry"),
    ("application/monetization.py",
     'if payload.get("ossCoreAlwaysFree") is not True:',
     "if False:",
     "test_commercial_entitlement_preserves_oss_core_always_free"),
    ("application/monetization.py",
     "return html.escape(text, quote=True)",
     "return text",
     "test_consultant_dossier_escapes_html_and_forbids_scripts"),
    ("application/nlp_guard.py",
     "elif suffix:",
     "elif suffix and i > first:",
     "test_suffix_negex_blocks_not_required_and_preserves_conjunction_left"),
    ("application/radar_tools.py",
     'skills = tuple(sorted(extract_positive_tech_terms(f"{title}\\n{desc}", _PARSER_TECH_TERMS, _PARSER_SYNONYM_MAP)))',
     'skills = tuple(sorted(extract_positive_tech_terms(f"{title}\\n{desc}", frozenset({"python", "docker"}), {})))',
     "test_html_jobposting_extracts_agentic_skills"),
    ("application/nlp_guard.py",
     "if completed or (positive and i == first):",
     "if positive and i == first:",
     "test_negated_list_stops_at_positive_group"),
    ("application/nlp_guard.py", "if prefix:\n            start = first", "if prefix:\n            start = i",
     "test_prefix_list_keeps_scope_across_commas"),
    ("infrastructure/career_page_import.py", "pause_changed_draft(repository, record, now)", "pass",
     "test_changed_feed_pauses_approved_draft"),
    ("infrastructure/storage_sqlite.py", "ing <= cutoff and row", "ing < cutoff and row",
     "test_retention_deadline_is_inclusive"),
    ("application/blind_eval.py", "denom = len(categories) - 1", "denom = len(categories)",
     "test_gwet_ac1_handles_prevalence_paradox"),
    ("application/blind_eval.py",
     "qwk_ok = quadratic_weighted_kappa is not None and quadratic_weighted_kappa >= 0.60",
     "qwk_ok = True",
     "test_c1_agreement_gate_rejects_low_kappa"),
    ("application/sandbox_eval.py", "informative = not is_trivial_zero", "informative = True",
     "test_tost_zero_variance_marks_non_informative_abstention"),
    ("interfaces/mcp_server.py",
     "self._handlers = {name: self._handlers[name] for name in TOOL_PROFILES[tool_profile]}",
     "pass",
     "test_mcp_tool_profile_blocks_out_of_profile_tools"),
    ("interfaces/protocol_2027.py",
     "and ed25519_verify(trusted_public_key, message, signature)",
     "and True",
     "test_agent_card_signature_rejects_forged_bytes"),
    ("infrastructure/storage_sqlite.py",
     'self._conn.execute("PRAGMA secure_delete=ON;")',
     'self._conn.execute("PRAGMA secure_delete=OFF;")',
     "test_sqlite_enables_secure_delete_pragma"),
    ("scripts/log_distill.py",
     r"""[ \t]*=[ \t]*[\"']?)""",
     r"[ \t]*=[ \t]*)",
     "test_log_distill_redacts_quoted_env_secrets"),
    ("scripts/check_skill_budget.py",
     "if detect_prompt_injection(text):",
     "if False:",
     "test_skill_budget_blocks_prompt_injection"),
)


def _target_path(work_dir: Path, module: str) -> Path:
    return work_dir / module if module.startswith("scripts/") else work_dir / "hh_agent" / module


def _clear_pyc(src_path: Path) -> None:
    cache_dir = src_path.parent / "__pycache__"
    if cache_dir.is_dir():
        for pyc in cache_dir.glob(f"{src_path.stem}.*.pyc"):
            pyc.unlink(missing_ok=True)


def check(directory: Path, expected_failure: str | None, *, targeted: bool = False) -> None:
    report = directory / "results.xml"
    report.unlink(missing_ok=True)
    basetemp = directory / ".pytest_tmp"
    shutil.rmtree(basetemp, ignore_errors=True)
    cmd = [
        sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
        "--basetemp", str(basetemp), "--junitxml", str(report),
    ]
    if targeted and expected_failure is not None:
        cmd.extend(["-k", expected_failure])
    cmd.append(TEST)
    result = subprocess.run(
        cmd,
        cwd=directory, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
        env={
            **os.environ,
            "PYTHONPATH": str(directory),
            "HH_AGENT_SCRIPTS_DIR": str(directory / "scripts"),
            "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
            "PYTEST_ADDOPTS": "",
        },
    )
    cases = ElementTree.parse(report).findall(".//testcase") if report.exists() else []
    failures = {case.get("name"): case.find("failure") for case in cases if case.find("failure") is not None}
    expected_present = (
        {expected_failure}
        if targeted and expected_failure is not None
        else {item[-1] for item in CASES}
    )
    if (
        result.returncode != int(expected_failure is not None)
        or not expected_present <= {case.get("name") for case in cases}
        or any(case.find("error") is not None or case.find("skipped") is not None for case in cases)
        or set(failures) != ({expected_failure} if expected_failure else set())
        or any(not f.get("message", "").startswith(("assert ", "AssertionError: assert ", "Failed: DID NOT RAISE")) for f in failures.values())
    ):
        messages = [f.get("message") for f in failures.values()]
        raise SystemExit(f"Unexpected result for {expected_failure or 'baseline'}: {messages}\n{result.stdout}\n{result.stderr}")


def _resolve_workers(raw: str) -> int:
    if raw.strip().lower() == "auto":
        return max(1, min(os.cpu_count() or 1, 8))
    val = int(raw)
    if val < 1:
        raise ValueError("--workers must be >= 1")
    return val


def _changed_modules(base_ref: str | None = None) -> set[str]:
    changed: set[str] = set()
    cmds: list[tuple[bool, list[str]]] = [(True, ["git", "-c", "core.quotepath=false", "status", "--porcelain", "-uall"])]
    if base_ref:
        if base_ref.startswith("-"):
            raise ValueError(f"Invalid base_ref: {base_ref!r}")
        cmds.append((False, ["git", "-c", "core.quotepath=false", "diff", "--name-only", base_ref, "--"]))
    for is_status, cmd in cmds:
        try:
            proc = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)
        except OSError:
            continue
        if proc.returncode != 0:
            continue
        for raw in proc.stdout.splitlines():
            if not raw.strip():
                continue
            rel = raw[3:].strip() if is_status else raw.strip()
            if " -> " in rel:
                rel = rel.split(" -> ", 1)[1].strip()
            rel = rel.strip('"').replace("\\", "/")
            if rel.startswith("src/hh_agent/"):
                changed.add(rel.removeprefix("src/hh_agent/"))
            elif rel in {"scripts/log_distill.py", "scripts/check_skill_budget.py"}:
                changed.add(rel)
            elif rel in {f"tests/{TEST}", "scripts/check_mutations.py"}:
                return {module for module, _, _, _ in CASES}
    return changed


def _run_case_in_place(
    work_dir: Path,
    case: tuple[str, str, str, str],
    *,
    targeted: bool = False,
) -> tuple[str, str]:
    mod, old_snip, new_snip, test_name = case
    src_path = _target_path(work_dir, mod)
    orig_src = src_path.read_text(encoding="utf-8")
    if orig_src.count(old_snip) != 1:
        raise SystemExit(f"Expected one occurrence of {old_snip!r} in {mod}")
    _clear_pyc(src_path)
    src_path.write_text(orig_src.replace(old_snip, new_snip), encoding="utf-8")
    try:
        check(work_dir, test_name, targeted=targeted)
    finally:
        src_path.write_text(orig_src, encoding="utf-8")
        _clear_pyc(src_path)
    return mod, test_name


def _run_case_pooled(
    dir_pool: queue.Queue[Path],
    case: tuple[str, str, str, str],
    *,
    targeted: bool = False,
) -> tuple[str, str]:
    work_dir = dir_pool.get()
    try:
        return _run_case_in_place(work_dir, case, targeted=targeted)
    finally:
        dir_pool.put(work_dir)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--count", action="store_true", help="Вывести число граничных мутаций и выйти")
    parser.add_argument("--workers", default="1", help="Число параллельных воркеров (1, N или auto)")
    parser.add_argument("--changed", action="store_true", help="Запустить только мутации изменённых файлов")
    parser.add_argument("--base-ref", help="Опорный git ref для --changed")
    parser.add_argument("--targeted", action="store_true", help="Гонять только целевой тест мутации (-k) для fast-цикла")
    parser.add_argument("--json", action="store_true", help="Вывести компактный JSON-итог")
    args = parser.parse_args(argv)

    if args.count:
        print(len(CASES))
        return 0

    t0 = time.perf_counter()
    selected = list(CASES)
    if args.changed:
        touched = _changed_modules(base_ref=args.base_ref)
        selected = [c for c in CASES if c[0] in touched]
        if not selected:
            elapsed = round(time.perf_counter() - t0, 2)
            if args.json:
                print(
                    json.dumps(
                        {"ok": True, "detected": 0, "total": len(CASES), "workers": 1, "elapsed_s": elapsed},
                        separators=(",", ":"),
                    )
                )
            else:
                print("Detected 0/0 seeded defects (no mutated modules changed)")
            return 0

    workers = _resolve_workers(args.workers)
    with tempfile.TemporaryDirectory(prefix="hh-agent-check-") as temp_root:
        root_tmp = Path(temp_root)
        base_dir = root_tmp / "base"
        base_dir.mkdir()
        pkg_dir = base_dir / "hh_agent"
        shutil.copytree(ROOT / "src/hh_agent", pkg_dir, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        scripts_dst = base_dir / "scripts"
        scripts_dst.mkdir()
        for script_name in ("log_distill.py", "check_skill_budget.py"):
            shutil.copyfile(ROOT / "scripts" / script_name, scripts_dst / script_name)
        shutil.copyfile(ROOT / "tests" / TEST, base_dir / TEST)
        check(base_dir, None)
        if workers == 1 or len(selected) <= 1:
            for case in selected:
                mod, tname = _run_case_in_place(base_dir, case, targeted=args.targeted)
                if not args.json:
                    print(f"Detected: {mod} ({tname})")
        else:
            n_workers = min(workers, len(selected))
            dir_pool: queue.Queue[Path] = queue.Queue()
            dir_pool.put(base_dir)
            for idx in range(1, n_workers):
                wdir = root_tmp / f"worker_{idx}"
                shutil.copytree(base_dir, wdir, ignore=shutil.ignore_patterns("results.xml", ".pytest_tmp"))
                dir_pool.put(wdir)
            with concurrent.futures.ThreadPoolExecutor(max_workers=n_workers) as pool:
                futures = [pool.submit(_run_case_pooled, dir_pool, case, targeted=args.targeted) for case in selected]
                for fut in futures:
                    mod, tname = fut.result()
                    if not args.json:
                        print(f"Detected: {mod} ({tname})")
    elapsed = round(time.perf_counter() - t0, 2)
    if args.json:
        print(
            json.dumps(
                {"ok": True, "detected": len(selected), "total": len(CASES), "workers": workers, "elapsed_s": elapsed},
                separators=(",", ":"),
            )
        )
    else:
        print(f"Detected {len(selected)}/{len(selected)} seeded defects")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
