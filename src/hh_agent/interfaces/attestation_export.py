"""OASIS SARIF 2.1.0 и in-toto Statement v1 экспортёры (KonkovDV/AeroBIM).

Соблюдает ADR-001: консультативные (advisory) находки всегда получают
`level="none"`, `kind="informational"` и `writes_summary_passed=False`.
Заявление in-toto честно помечается `unsigned_digest_receipt` (без подписи CA/KMS).
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Final

from hh_agent import __version__
from hh_agent.application.precision_strategy import DiagnosticRecommendation
from hh_agent.domain.models import ProfileAuditFinding, utc_now
from hh_agent.safety.jcs_merkle import canonicalize_jcs
from hh_agent.safety.notary import NotaryReport

SARIF_VERSION: Final = "2.1.0"
SARIF_SCHEMA_URI: Final = "https://json.schemastore.org/sarif-2.1.0.json"
SARIF_TOOL_NAME: Final = "hh-agent"

IN_TOTO_STATEMENT_TYPE: Final = "https://in-toto.io/Statement/v1"
HH_AGENT_PREDICATE_TYPE: Final = "https://hh-agent.local/attestation/evidence/v1"

_SHA256_RE: Final = re.compile(r"^[0-9a-f]{64}$")


def _validate_subject_name(name: str) -> str:
    cleaned = name.strip()
    if (
        not cleaned
        or cleaned != name
        or "/" in cleaned
        or "\\" in cleaned
        or ".." in cleaned
        or cleaned in {".", ".."}
    ):
        raise ValueError(f"небезопасное имя subject в in-toto: {name!r}")
    return cleaned


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _stable_fingerprint(*parts: str) -> str:
    return hashlib.sha256(canonicalize_jcs(list(parts)).encode("utf-8")).hexdigest()


def _level_and_kind(severity: str, *, advisory: bool) -> tuple[str, str]:
    if advisory:
        return ("none", "informational")
    sev = severity.lower()
    if sev in {"error", "critical"}:
        return ("error", "fail")
    if sev == "warning":
        return ("warning", "fail")
    return ("none", "informational")


def build_sarif_report(
    *,
    profile_findings: Sequence[ProfileAuditFinding] = (),
    notary_report: NotaryReport | None = None,
    diagnostics: Sequence[DiagnosticRecommendation] = (),
    tool_version: str = __version__,
    reproducibility_hash: str | None = None,
) -> dict[str, Any]:
    """Строит канонический OASIS SARIF 2.1.0 отчёт из аудита профиля, нотариуса и диагностики."""
    rules_by_id: dict[str, dict[str, Any]] = {}
    rule_indices: dict[str, int] = {}
    results: list[dict[str, Any]] = []

    def _register_rule(rule_id: str, description: str, default_level: str) -> int:
        if rule_id not in rules_by_id:
            rule_indices[rule_id] = len(rules_by_id)
            rules_by_id[rule_id] = {
                "id": rule_id,
                "shortDescription": {"text": description},
                "defaultConfiguration": {"level": "note" if default_level == "none" else default_level},
            }
        return rule_indices[rule_id]

    for pf in profile_findings:
        rule_id = f"HH-PROFILE-{pf.code}"
        level, kind = _level_and_kind(pf.severity, advisory=False)
        r_idx = _register_rule(rule_id, pf.message, level)
        fp = _stable_fingerprint(rule_id, pf.target_id, pf.message)
        results.append(
            {
                "ruleId": rule_id,
                "ruleIndex": r_idx,
                "level": level,
                "kind": kind,
                "message": {"text": f"{pf.message} Совет: {pf.recommendation}"},
                "partialFingerprints": {"primaryLocationLineHash": fp},
                "locations": [{"logicalLocations": [{"name": pf.target_id, "kind": "resumeSlot"}]}],
                "properties": {"origin": "deterministic", "writes_summary_passed": False},
            }
        )

    if notary_report is not None:
        for v in notary_report.violations:
            rule_id = f"HH-NOTARY-{v.code}"
            level, kind = _level_and_kind(v.severity, advisory=v.advisory)
            r_idx = _register_rule(rule_id, v.message, level)
            fp = _stable_fingerprint(rule_id, v.target_id, v.message, str(v.advisory))
            results.append(
                {
                    "ruleId": rule_id,
                    "ruleIndex": r_idx,
                    "level": level,
                    "kind": kind,
                    "message": {"text": f"{v.message} ({v.suggested_relaxation})"},
                    "partialFingerprints": {"primaryLocationLineHash": fp},
                    "locations": [{"logicalLocations": [{"name": v.target_id, "kind": "application"}]}],
                    "properties": {
                        "origin": "advisory" if v.advisory else "deterministic",
                        "advisory": v.advisory,
                        "writes_summary_passed": False,
                    },
                }
            )

    for rec in diagnostics:
        rule_id = f"HH-FUNNEL-{rec.code}"
        level, kind = _level_and_kind(rec.severity, advisory=False)
        r_idx = _register_rule(rule_id, rec.message, level)
        fp = _stable_fingerprint(rule_id, rec.metric_name, str(rec.metric_value))
        results.append(
            {
                "ruleId": rule_id,
                "ruleIndex": r_idx,
                "level": level,
                "kind": kind,
                "message": {"text": f"{rec.message} Действие: {rec.action}"},
                "partialFingerprints": {"primaryLocationLineHash": fp},
                "locations": [{"logicalLocations": [{"name": rec.metric_name, "kind": "funnelMetric"}]}],
                "properties": {
                    "origin": "deterministic",
                    "pause_sending": rec.pause_sending,
                    "writes_summary_passed": False,
                },
            }
        )

    ordered_rules = [
        rule for _idx, rule in sorted(((idx, rules_by_id[k]) for k, idx in rule_indices.items()))
    ]
    outcome_val = notary_report.outcome.value if notary_report is not None else "PASS"
    passed_val = notary_report.passed if notary_report is not None else True

    return {
        "$schema": SARIF_SCHEMA_URI,
        "version": SARIF_VERSION,
        "runs": [
            {
                "tool": {
                    "driver": {
                        "name": SARIF_TOOL_NAME,
                        "version": tool_version,
                        "rules": ordered_rules,
                    }
                },
                "invocations": [
                    {
                        "executionSuccessful": outcome_val != "BLOCKED",
                        "endTimeUtc": utc_now().isoformat(),
                        "properties": {
                            "summary_passed": bool(passed_val),
                            "summary_outcome": outcome_val,
                            "reproducibility_hash": reproducibility_hash,
                            "writes_summary_passed": False,
                        },
                    }
                ],
                "results": results,
            }
        ],
    }


def render_sarif_json(
    *,
    profile_findings: Sequence[ProfileAuditFinding] = (),
    notary_report: NotaryReport | None = None,
    diagnostics: Sequence[DiagnosticRecommendation] = (),
    tool_version: str = __version__,
    reproducibility_hash: str | None = None,
) -> str:
    payload = build_sarif_report(
        profile_findings=profile_findings,
        notary_report=notary_report,
        diagnostics=diagnostics,
        tool_version=tool_version,
        reproducibility_hash=reproducibility_hash,
    )
    return json.dumps(payload, ensure_ascii=False, indent=2) + "\n"


def build_in_toto_statement(
    *,
    bundle_dir: Path,
    subject_files: Sequence[str],
    run_id: str,
    code_version: str = __version__,
    outcome: str = "PASS",
    summary_passed: bool = True,
    merkle_root_hex: str | None = None,
    generated_at: str | None = None,
) -> dict[str, Any]:
    """Создаёт неподписанную квитанцию целостности in-toto Statement v1."""
    if not subject_files:
        raise ValueError("subject_files не должен быть пустым")
    root = bundle_dir.resolve()
    seen: set[str] = set()
    subjects: list[dict[str, Any]] = []
    for raw_name in sorted(subject_files):
        name = _validate_subject_name(raw_name)
        if name in seen:
            raise ValueError(f"дубликат subject в in-toto: {name!r}")
        seen.add(name)
        target = (root / name).resolve()
        try:
            target.relative_to(root)
        except ValueError as exc:
            raise ValueError(f"subject {name!r} выходит за пределы каталога") from exc
        if not target.is_file():
            raise ValueError(f"файл subject отсутствует: {name!r}")
        subjects.append({"name": name, "digest": {"sha256": _sha256_file(target)}})

    repro_hash = hashlib.sha256(canonicalize_jcs(subjects).encode("utf-8")).hexdigest()
    return {
        "_type": IN_TOTO_STATEMENT_TYPE,
        "subject": subjects,
        "predicateType": HH_AGENT_PREDICATE_TYPE,
        "predicate": {
            "run_id": run_id,
            "code_version": code_version,
            "generated_at": generated_at or utc_now().isoformat(),
            "reproducibility_hash": repro_hash,
            "merkle_root_sha256": merkle_root_hex,
            "verdict": {
                "summary_passed": bool(summary_passed),
                "derived_outcome": outcome,
            },
            "writes_summary_passed": False,
            "signature_status": "unsigned_digest_receipt",
        },
    }


def verify_in_toto_statement(
    statement: Mapping[str, Any],
    *,
    bundle_dir: Path,
) -> tuple[bool, list[str]]:
    """Независимая оффлайн-проверка in-toto Statement v1 против файлов на диске."""
    errors: list[str] = []
    if statement.get("_type") != IN_TOTO_STATEMENT_TYPE:
        errors.append(f"in-toto _type mismatch: {statement.get('_type')!r}")
    if statement.get("predicateType") != HH_AGENT_PREDICATE_TYPE:
        errors.append(f"in-toto predicateType mismatch: {statement.get('predicateType')!r}")

    raw_subjects = statement.get("subject")
    if not isinstance(raw_subjects, list) or not raw_subjects:
        errors.append("in-toto subject list missing or empty")
        raw_subjects = []

    root = bundle_dir.resolve()
    seen: set[str] = set()
    for entry in raw_subjects:
        if not isinstance(entry, Mapping):
            errors.append("in-toto subject entry must be an object")
            continue
        raw_name = entry.get("name")
        if not isinstance(raw_name, str):
            errors.append("in-toto subject name missing")
            continue
        try:
            name = _validate_subject_name(raw_name)
        except ValueError as exc:
            errors.append(str(exc))
            continue
        if name in seen:
            errors.append(f"duplicate subject: {name!r}")
            continue
        seen.add(name)

        digest_obj = entry.get("digest")
        declared = digest_obj.get("sha256") if isinstance(digest_obj, Mapping) else None
        if not isinstance(declared, str) or not _SHA256_RE.match(declared.lower()):
            errors.append(f"subject[{name}]: invalid sha256 digest")
            continue
        target = (root / name).resolve()
        try:
            target.relative_to(root)
        except ValueError:
            errors.append(f"subject[{name}]: escapes bundle_dir")
            continue
        if not target.is_file():
            errors.append(f"subject missing: {name}")
            continue
        if _sha256_file(target) != declared.lower():
            errors.append(f"subject digest mismatch: {name}")

    predicate = statement.get("predicate")
    if not isinstance(predicate, Mapping):
        errors.append("in-toto predicate missing")
    elif predicate.get("writes_summary_passed") is not False:
        errors.append("in-toto predicate writes_summary_passed must be false")

    return (not errors, errors)


_OVERSIGHT_STATES: Final[frozenset[str]] = frozenset({
    "APPROVED",
    "SUBMITTED",
    "PAUSED_HUMAN_ACTION",
    "WITHDRAWN",
    "AWAITING_APPROVAL",
})
_OVERSIGHT_REASONS: Final[frozenset[str]] = frozenset({
    "APPROVAL_REVOKED",
    "HUMAN_APPROVED",
    "MANUAL_SUBMIT_CONFIRMED",
    "DRAFT_REGENERATED",
})
_OVERSIGHT_SAFE_META_KEYS: Final[frozenset[str]] = frozenset({
    "approval_revision",
    "review_revision",
    "mandate_id",
    "nonce",
    "channel",
    "pause_reason",
    "source",
    "auto_submitted",
    "revoked",
    "counts_toward_limit",
})


def build_human_oversight_log(
    events: Sequence[Mapping[str, Any]],
    *,
    merkle_root_hex: str | None = None,
    code_version: str = __version__,
    generated_at: str | None = None,
) -> dict[str, Any]:
    """Строит обезличенный журнал человеческого контроля (структурный ориентир EU AI Act Art. 14)."""
    entries: list[dict[str, Any]] = []
    approvals = 0
    revocations = 0
    manual_submissions = 0
    human_pauses = 0
    withdrawals = 0

    for ev in events:
        to_state = str(ev.get("to_state") or "")
        from_state = str(ev.get("from_state")) if ev.get("from_state") is not None else None
        reason = str(ev.get("reason") or "")
        reason_up = reason.upper()
        if not (
            to_state in _OVERSIGHT_STATES
            or reason in _OVERSIGHT_REASONS
            or "APPROV" in reason_up
            or "PAUSE" in reason_up
            or "MANUAL" in reason_up
        ):
            continue

        raw_meta: Mapping[str, Any] = {}
        meta_field = ev.get("metadata")
        meta_json = ev.get("metadata_json")
        if isinstance(meta_field, Mapping):
            raw_meta = meta_field
        elif isinstance(meta_json, str) and meta_json.strip():
            try:
                decoded = json.loads(meta_json)
                if isinstance(decoded, Mapping):
                    raw_meta = decoded
            except ValueError:
                raw_meta = {}

        safe_meta = {
            str(k): v
            for k, v in raw_meta.items()
            if str(k) in _OVERSIGHT_SAFE_META_KEYS
        }

        if to_state == "APPROVED":
            approvals += 1
        if reason == "APPROVAL_REVOKED" or (from_state == "APPROVED" and to_state == "AWAITING_APPROVAL"):
            revocations += 1
        if to_state == "SUBMITTED":
            manual_submissions += 1
        if to_state == "PAUSED_HUMAN_ACTION":
            human_pauses += 1
        if to_state == "WITHDRAWN":
            withdrawals += 1

        entries.append(
            {
                "id": int(ev.get("id") or 0),
                "vacancy_id": str(ev.get("vacancy_id") or ""),
                "from_state": from_state,
                "to_state": to_state,
                "reason": reason,
                "created_at": str(ev.get("created_at") or ""),
                "event_hash": str(ev.get("event_hash") or ""),
                "metadata": safe_meta,
            }
        )

    log_sha256 = hashlib.sha256(canonicalize_jcs(entries).encode("utf-8")).hexdigest()
    override_rate = round(revocations / approvals, 4) if approvals > 0 else 0.0
    return {
        "schemaVersion": "hh-agent-human-oversight-log/2027-v1",
        "referenceFramework": "EU AI Act Art. 14 structural oversight trail (informational, not legal certification)",
        "zeroPii": True,
        "code_version": code_version,
        "generated_at": generated_at or utc_now().isoformat(),
        "merkle_root_sha256": merkle_root_hex,
        "log_sha256": log_sha256,
        "summary": {
            "total_events_inspected": len(events),
            "oversight_events_count": len(entries),
            "approvals": approvals,
            "revocations": revocations,
            "manual_submissions": manual_submissions,
            "human_pauses": human_pauses,
            "withdrawals": withdrawals,
            "override_or_revoke_rate": override_rate,
        },
        "entries": entries,
    }
