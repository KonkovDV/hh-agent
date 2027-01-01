"""Run boundary tests against one seeded defect at a time, outside the working tree."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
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
    ("interfaces/web_dashboard.py",
     'if not raw_bytes or len(raw_bytes) > _MAX_FEED_UPLOAD_BYTES or b"\\x00" in raw_bytes:',
     "if False:",
     "test_web_career_feed_upload_rejects_nul_and_oversized"),
    ("infrastructure/notifiers.py",
     "safe_title = redactor.redact(vacancy.title).text",
     "safe_title = vacancy.title",
     "test_console_notifier_redacts_embedded_pii"),
    ("application/radar_tools.py",
     "skills = tuple(sorted(extract_positive_tech_terms(text, _PARSER_TECH_TERMS, _PARSER_SYNONYM_MAP)))",
     "skills = tuple(sorted(extract_positive_tech_terms(text, KNOWN_TECH_TERMS, SYNONYM_MAP)))",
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
)


def check(directory: Path, expected_failure: str | None) -> None:
    report = directory / "results.xml"
    report.unlink(missing_ok=True)
    basetemp = directory / ".pytest_tmp"
    shutil.rmtree(basetemp, ignore_errors=True)
    result = subprocess.run(
        [
            sys.executable, "-B", "-m", "pytest", "-q", "-p", "no:cacheprovider",
            "--basetemp", str(basetemp), "--junitxml", str(report), TEST,
        ],
        cwd=directory, capture_output=True, text=True, timeout=60,
        env={**os.environ, "PYTHONPATH": str(directory), "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1", "PYTEST_ADDOPTS": ""},
    )
    cases = ElementTree.parse(report).findall(".//testcase") if report.exists() else []
    failures = {case.get("name"): case.find("failure") for case in cases if case.find("failure") is not None}
    if (
        result.returncode != int(expected_failure is not None)
        or not {item[-1] for item in CASES} <= {case.get("name") for case in cases}
        or any(case.find("error") is not None or case.find("skipped") is not None for case in cases)
        or set(failures) != ({expected_failure} if expected_failure else set())
        or any(not f.get("message", "").startswith(("assert ", "AssertionError: assert ", "Failed: DID NOT RAISE")) for f in failures.values())
    ):
        messages = [f.get("message") for f in failures.values()]
        raise SystemExit(f"Unexpected result for {expected_failure or 'baseline'}: {messages}\n{result.stdout}\n{result.stderr}")


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="hh-agent-check-") as temp:
        directory = Path(temp)
        package = directory / "hh_agent"
        shutil.copytree(ROOT / "src/hh_agent", package, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        shutil.copyfile(ROOT / "tests" / TEST, directory / TEST)
        check(directory, None)
        for module, old, new, test in CASES:
            source = package / module
            original = source.read_text(encoding="utf-8")
            if original.count(old) != 1:
                raise SystemExit(f"Expected one occurrence of {old!r} in {module}")
            source.write_text(original.replace(old, new), encoding="utf-8")
            try:
                check(directory, test)
            finally:
                source.write_text(original, encoding="utf-8")
            print(f"Detected: {module} ({test})")
    print(f"Detected {len(CASES)}/{len(CASES)} seeded defects")


if __name__ == "__main__":
    main()
