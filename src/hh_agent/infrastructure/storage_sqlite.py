"""SQLiteStateRepository: хранилище состояний с WAL-режимом и безопасным закрытием на Windows."""

from __future__ import annotations

import csv
import hashlib
import hmac
import json
import re
import secrets
import sqlite3
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import asdict, replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from hh_agent.application.pii import PIIRedactor
from hh_agent.domain.errors import AuditChainTamperedError, DraftChangedError
from hh_agent.domain.models import (
    ApplicationRecord,
    ApplicationState,
    BanditArmStats,
    FitBucket,
    ManualQueueItem,
    StateEvent,
    Vacancy,
    parse_iso_dt,
    utc_now,
)
from hh_agent.safety.jcs_merkle import (
    _encode_jcs_string,
    build_journal_merkle,
    inclusion_proof,
    leaf_hash,
    merkle_root,
)
from hh_agent.safety.mandate_outbox import OutboxEvent, OutboxStatus
from hh_agent.safety.prompt_guard import csv_safe_row

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS vacancies (
    vacancy_id TEXT PRIMARY KEY,
    employer_id TEXT NOT NULL,
    employer_name TEXT NOT NULL,
    title TEXT NOT NULL,
    area TEXT NOT NULL,
    work_format TEXT NOT NULL,
    salary_from INTEGER,
    salary_to INTEGER,
    salary_currency TEXT NOT NULL DEFAULT 'RUR',
    salary_gross INTEGER NOT NULL DEFAULT 0,
    has_test INTEGER NOT NULL DEFAULT 0,
    response_url TEXT,
    archived INTEGER NOT NULL DEFAULT 0,
    published_at TEXT NOT NULL,
    raw_json TEXT NOT NULL,
    ingested_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_vacancies_ingested ON vacancies(ingested_at);
CREATE INDEX IF NOT EXISTS idx_vacancies_employer_ingested ON vacancies(employer_id, ingested_at);

CREATE TABLE IF NOT EXISTS vacancy_versions (
    vacancy_id TEXT NOT NULL REFERENCES vacancies(vacancy_id) ON DELETE CASCADE,
    version INTEGER NOT NULL,
    observed_at TEXT NOT NULL,
    field_hashes TEXT NOT NULL,
    changed_fields TEXT NOT NULL,
    PRIMARY KEY (vacancy_id, version)
);

CREATE TABLE IF NOT EXISTS interview_meetings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    uid TEXT NOT NULL UNIQUE,
    vacancy_id TEXT NOT NULL REFERENCES vacancies(vacancy_id) ON DELETE CASCADE,
    revision INTEGER NOT NULL DEFAULT 1,
    start TEXT NOT NULL,
    details TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_meetings_start ON interview_meetings(start);
CREATE INDEX IF NOT EXISTS idx_meetings_vacancy ON interview_meetings(vacancy_id);

CREATE TABLE IF NOT EXISTS applications (
    vacancy_id TEXT PRIMARY KEY REFERENCES vacancies(vacancy_id) ON DELETE CASCADE,
    employer_id TEXT NOT NULL,
    state TEXT NOT NULL,
    resume_id TEXT,
    tier1_score REAL,
    judge_score REAL,
    fit_bucket TEXT,
    cutoff_failed INTEGER NOT NULL DEFAULT 0,
    cover_letter TEXT,
    lint_passed INTEGER NOT NULL DEFAULT 0,
    pause_reason TEXT,
    review_artifact_path TEXT,
    report_json TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    submitted_at TEXT,
    counts_toward_limit INTEGER NOT NULL DEFAULT 0,
    letter_style TEXT NOT NULL DEFAULT 'direct_tech_bullets',
    bandit_pull_counted INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_applications_state ON applications(state);
CREATE INDEX IF NOT EXISTS idx_applications_employer ON applications(employer_id);
CREATE INDEX IF NOT EXISTS idx_applications_submitted_at ON applications(submitted_at);

CREATE TABLE IF NOT EXISTS state_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    vacancy_id TEXT NOT NULL REFERENCES applications(vacancy_id) ON DELETE CASCADE,
    from_state TEXT,
    to_state TEXT NOT NULL,
    reason TEXT NOT NULL,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    prev_hash TEXT NOT NULL DEFAULT '',
    event_hash TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_events_vacancy_id ON state_events(vacancy_id, id DESC);
CREATE INDEX IF NOT EXISTS idx_events_vac_id_to_state ON state_events(vacancy_id, id DESC, to_state);

CREATE TABLE IF NOT EXISTS employer_cooldowns (
    employer_id TEXT PRIMARY KEY,
    last_vacancy_id TEXT NOT NULL,
    cooldown_until TEXT NOT NULL,
    reason TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS chat_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    vacancy_id TEXT NOT NULL REFERENCES applications(vacancy_id) ON DELETE CASCADE,
    direction TEXT NOT NULL,
    text TEXT NOT NULL,
    cited_fact_ids_json TEXT NOT NULL DEFAULT '[]',
    escalated INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_chat_messages_vacancy ON chat_messages(vacancy_id);

CREATE TABLE IF NOT EXISTS eval_runs (
    run_id TEXT PRIMARY KEY,
    config_name TEXT NOT NULL,
    q_at_k REAL NOT NULL,
    precision_at_k REAL NOT NULL,
    recall_at_k REAL NOT NULL,
    token_savings_ratio REAL NOT NULL,
    details_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS seen (
    vacancy_id TEXT PRIMARY KEY,
    reason TEXT NOT NULL,
    expires_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_seen_expires_at ON seen(expires_at);

CREATE TABLE IF NOT EXISTS manual_queue (
    vacancy_id TEXT PRIMARY KEY,
    reason TEXT NOT NULL,
    preview TEXT NOT NULL DEFAULT '',
    action_url TEXT,
    created_at TEXT NOT NULL,
    viewed INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS kv (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS llm_cache (
    cache_key TEXT PRIMARY KEY,
    model TEXT NOT NULL,
    response_json TEXT NOT NULL,
    expires_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_llm_cache_expires_at ON llm_cache(expires_at);

CREATE TABLE IF NOT EXISTS bandit_arms (
    arm_id TEXT PRIMARY KEY,
    resume_id TEXT NOT NULL,
    letter_style TEXT NOT NULL,
    alpha REAL NOT NULL DEFAULT 1.0,
    beta REAL NOT NULL DEFAULT 1.0,
    pulls INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS outbox_events (
    idempotency_key TEXT PRIMARY KEY,
    event_type TEXT NOT NULL,
    vacancy_id TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'PENDING',
    attempts INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    created_at TEXT NOT NULL,
    dispatched_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_outbox_status_created ON outbox_events(status, created_at);

CREATE TABLE IF NOT EXISTS clarifications (
    clarification_id TEXT PRIMARY KEY,
    question_pattern TEXT NOT NULL,
    answer_text TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'candidate',
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_clarifications_active_created ON clarifications(active, created_at DESC);

CREATE TABLE IF NOT EXISTS consumed_nonces (
    nonce TEXT PRIMARY KEY,
    consumed_at TEXT NOT NULL
);
"""


class SQLiteStateRepository:
    """Репозиторий на SQLite WAL с явным close() для надёжного освобождения файлов на Windows."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        self._conn.row_factory = sqlite3.Row
        self._in_tx = False
        self._pii_redactor = PIIRedactor()
        self._conn.execute("PRAGMA synchronous=NORMAL;")
        self._conn.execute("PRAGMA temp_store=MEMORY;")
        self._conn.execute("PRAGMA busy_timeout=15000;")
        self._conn.execute("PRAGMA foreign_keys=ON;")
        self._conn.execute("PRAGMA secure_delete=ON;")
        self._conn.execute("PRAGMA journal_size_limit=33554432;")
        self._conn.execute("PRAGMA cache_size=-16000;")
        ver_row = self._conn.execute("PRAGMA user_version").fetchone()
        user_version = int(ver_row[0]) if ver_row else 0
        if user_version < 3:
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.executescript(SCHEMA_SQL)
            self._migrate_schema()
            self._conn.commit()

    def _maybe_commit(self) -> None:
        if not self._in_tx:
            self._conn.commit()

    @contextmanager
    def transaction(self) -> Iterator[None]:
        """Атомарная транзакция BEGIN IMMEDIATE с безопасным откатом и поддержкой вложенности."""
        if self._in_tx:
            yield
            return
        if self._conn.in_transaction:
            self._conn.commit()
        self._conn.execute("BEGIN IMMEDIATE")
        self._in_tx = True
        try:
            yield
            self._conn.commit()
        except BaseException:
            self._conn.rollback()
            raise
        finally:
            self._in_tx = False

    def _redact_metadata(self, value: Any) -> Any:
        if isinstance(value, str):
            return self._pii_redactor.redact(value).text
        if isinstance(value, dict):
            return {str(k): self._redact_metadata(v) for k, v in value.items()}
        if isinstance(value, list):
            return [self._redact_metadata(v) for v in value]
        return value

    def _migrate_schema(self) -> None:
        app_cols = {
            row["name"]
            for row in self._conn.execute("PRAGMA table_info(applications)").fetchall()
        }
        if "counts_toward_limit" not in app_cols:
            self._conn.execute(
                "ALTER TABLE applications ADD COLUMN counts_toward_limit INTEGER NOT NULL DEFAULT 0"
            )
        ev_cols = {
            row["name"]
            for row in self._conn.execute("PRAGMA table_info(state_events)").fetchall()
        }
        if "prev_hash" not in ev_cols:
            self._conn.execute(
                "ALTER TABLE state_events ADD COLUMN prev_hash TEXT NOT NULL DEFAULT ''"
            )
        if "event_hash" not in ev_cols:
            self._conn.execute(
                "ALTER TABLE state_events ADD COLUMN event_hash TEXT NOT NULL DEFAULT ''"
            )
        ver_row = self._conn.execute("PRAGMA user_version").fetchone()
        user_version = int(ver_row[0]) if ver_row else 0
        if user_version < 2:
            if "letter_style" not in app_cols:
                self._conn.execute(
                    "ALTER TABLE applications ADD COLUMN letter_style TEXT NOT NULL DEFAULT 'direct_tech_bullets'"
                )
            if "bandit_pull_counted" not in app_cols:
                self._conn.execute(
                    "ALTER TABLE applications ADD COLUMN bandit_pull_counted INTEGER NOT NULL DEFAULT 0"
                )
            self._conn.execute("PRAGMA user_version = 2")
        if user_version < 3:
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_apps_limit_time "
                "ON applications(counts_toward_limit, submitted_at, updated_at) "
                "WHERE counts_toward_limit = 1"
            )
            self._conn.execute("PRAGMA user_version = 3")

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None  # type: ignore[assignment]

    def __enter__(self) -> SQLiteStateRepository:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def upsert_vacancy(self, vacancy: Vacancy) -> None:
        raw_json = json.dumps(
            {
                "vacancy_id": vacancy.vacancy_id,
                "employer_id": vacancy.employer_id,
                "employer_name": vacancy.employer_name,
                "title": vacancy.title,
                "area": vacancy.area,
                "work_format": vacancy.work_format,
                "professional_role": vacancy.professional_role,
                "key_skills": list(vacancy.key_skills),
                "description": vacancy.description,
                "published_at": vacancy.published_at.isoformat(),
                "has_test": vacancy.has_test,
                "response_url": vacancy.response_url,
                "response_letter_required": vacancy.response_letter_required,
                "archived": vacancy.archived,
                "reviewed_requirement": vacancy.reviewed_requirement,
            },
            ensure_ascii=False,
        )
        self._conn.execute(
            """
            INSERT INTO vacancies (
                vacancy_id, employer_id, employer_name, title, area, work_format,
                salary_from, salary_to, salary_currency, salary_gross,
                has_test, response_url, archived, published_at, raw_json, ingested_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(vacancy_id) DO UPDATE SET
                employer_id=excluded.employer_id,
                employer_name=excluded.employer_name,
                title=excluded.title,
                area=excluded.area,
                work_format=excluded.work_format,
                salary_from=excluded.salary_from,
                salary_to=excluded.salary_to,
                salary_currency=excluded.salary_currency,
                salary_gross=excluded.salary_gross,
                has_test=excluded.has_test,
                response_url=excluded.response_url,
                archived=excluded.archived,
                published_at=excluded.published_at,
                raw_json=excluded.raw_json
            """,
            (
                vacancy.vacancy_id,
                vacancy.employer_id,
                vacancy.employer_name,
                vacancy.title,
                vacancy.area,
                vacancy.work_format,
                vacancy.salary.from_amount if vacancy.salary else None,
                vacancy.salary.to_amount if vacancy.salary else None,
                vacancy.salary.currency if vacancy.salary else "RUR",
                1 if (vacancy.salary and vacancy.salary.gross) else 0,
                1 if vacancy.has_test else 0,
                vacancy.response_url,
                1 if vacancy.archived else 0,
                vacancy.published_at.isoformat(),
                raw_json,
                utc_now().isoformat(),
            ),
        )
        self._maybe_commit()

    @staticmethod
    def _field_hashes(vacancy: Vacancy) -> dict[str, str]:
        # published_at часто назначается парсером при повторной вставке того же текста.
        return {
            key: hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
            for key, value in asdict(vacancy).items()
            if key not in {"vacancy_id", "published_at", "reviewed_requirement"}
        }

    def observe_vacancy(self, vacancy: Vacancy, now: datetime, previous: Vacancy | None = None) -> None:
        """Фиксирует значимые изменения без копий текста, в том числе возврат к старым условиям."""
        vid = vacancy.vacancy_id
        with self.transaction():
            row = self._conn.execute(
                "SELECT version, field_hashes FROM vacancy_versions WHERE vacancy_id=? ORDER BY version DESC LIMIT 1",
                (vid,),
            ).fetchone()
            version = int(row["version"]) if row else 0
            last = json.loads(row["field_hashes"]) if row else {}
            if not version and previous is not None:
                # Первая встреча с карточкой из базы до появления истории.
                last = self._field_hashes(previous)
                self._conn.execute(
                    "INSERT INTO vacancy_versions SELECT vacancy_id, 1, ingested_at, ?, '[]' "
                    "FROM vacancies WHERE vacancy_id=?", (json.dumps(last), vid),
                )
                version = 1
            current = self._field_hashes(vacancy)
            if last == current:
                return
            fields = sorted(k for k in current if current[k] != last.get(k)) if version else []
            self._conn.execute(
                "INSERT INTO vacancy_versions (vacancy_id, version, observed_at, field_hashes, changed_fields) "
                "VALUES (?, ?, ?, ?, ?)",
                (vid, version + 1, now.isoformat(), json.dumps(current), json.dumps(fields)),
            )

    def vacancy_history(self, vacancy_id: str) -> dict[str, Any]:
        """Два независимых ряда. Повторная оценка возможна и без изменения условий."""
        versions = self._conn.execute(
            "SELECT version, observed_at, changed_fields FROM vacancy_versions "
            "WHERE vacancy_id=? ORDER BY version DESC LIMIT 20", (vacancy_id,),
        )
        events = self._conn.execute(
            "SELECT created_at, metadata_json FROM state_events WHERE vacancy_id=? "
            "AND metadata_json LIKE '%\"assessment\"%' ORDER BY id DESC LIMIT 20", (vacancy_id,),
        )
        assessments = []
        for event in events:
            data = json.loads(event["metadata_json"]).get("assessment")
            if isinstance(data, dict):
                assessments.append({"at": event["created_at"], **{
                    k: data.get(k) for k in ("score", "bucket", "confirmed", "total", "uncertain")
                }})
        return {
            "versions": [{"version": row["version"], "at": row["observed_at"],
                          "fields": json.loads(row["changed_fields"])} for row in versions],
            "assessments": assessments,
        }

    def open_vacancy_states(self, ids: Sequence[str]) -> dict[str, ApplicationState | None]:
        """Состояния открытых карточек, включая ещё не оценённые строки фида."""
        states: dict[str, ApplicationState | None] = {}
        for start in range(0, len(ids), 500):
            batch = ids[start:start + 500]
            placeholders = ",".join("?" for _ in batch)
            rows = self._conn.execute(
                "SELECT v.vacancy_id, a.state FROM vacancies v LEFT JOIN applications a USING (vacancy_id) "
                f"WHERE v.archived=0 AND v.vacancy_id IN ({placeholders})", batch,
            )
            for vid, state in rows:
                states[vid] = ApplicationState(state) if state is not None else None
        return states

    def get_vacancy(self, vacancy_id: str) -> Vacancy | None:
        row = self._conn.execute(
            """
            SELECT vacancy_id, salary_from, salary_to, salary_currency, salary_gross, raw_json
            FROM vacancies
            WHERE vacancy_id = ?
            """,
            (vacancy_id,),
        ).fetchone()
        return self._decode_vacancy(row) if row is not None else None

    @staticmethod
    def _decode_vacancy(row: sqlite3.Row) -> Vacancy | None:
        from .loaders import vacancy_from_dict

        if not row["raw_json"]:
            return None
        try:
            payload = json.loads(str(row["raw_json"]))
        except json.JSONDecodeError:
            return None
        if not isinstance(payload, dict) or payload.get("purged"):
            return None
        if "salary" not in payload and (row["salary_from"] is not None or row["salary_to"] is not None):
            payload["salary"] = {
                "from_amount": row["salary_from"],
                "to_amount": row["salary_to"],
                "currency": row["salary_currency"] or "RUR",
                "gross": bool(row["salary_gross"]),
            }
        return replace(vacancy_from_dict(payload), reviewed_requirement=payload.get("reviewed_requirement") or "")

    def list_meetings(self) -> list[dict[str, Any]]:
        rows = self._conn.execute("""
            SELECT m.*, v.title, v.employer_name FROM interview_meetings AS m
            JOIN vacancies AS v USING(vacancy_id) ORDER BY m.start, m.id
        """)
        return [{**json.loads(row["details"]), **{k: row[k] for k in
                 ("id", "uid", "revision", "vacancy_id", "start", "title", "employer_name")}} for row in rows]

    def save_meeting(self, vacancy_id: str, values: dict[str, Any] | None,
                     meeting_id: int = 0, revision: int = 0) -> None:
        with self.transaction():
            if values is None:
                result = self._conn.execute(
                    "DELETE FROM interview_meetings WHERE id=? AND revision=? AND vacancy_id=?",
                    (meeting_id, revision, vacancy_id),
                )
            else:
                if not meeting_id and self.get_vacancy(vacancy_id) is None:
                    raise ValueError("Вакансия не найдена.")
                details = json.dumps({k: v for k, v in values.items() if k != "start"}, ensure_ascii=False)
                if not meeting_id:
                    self._conn.execute(
                        "INSERT INTO interview_meetings (uid, vacancy_id, start, details) VALUES (?, ?, ?, ?)",
                        (secrets.token_hex(12), vacancy_id, values["start"], details),
                    )
                    return
                result = self._conn.execute(
                    "UPDATE interview_meetings SET start=?, details=?, revision=revision+1 "
                    "WHERE id=? AND revision=? AND vacancy_id=?",
                    (values["start"], details, meeting_id, revision, vacancy_id),
                )
            if not result.rowcount:
                raise DraftChangedError("Встречу уже изменили или удалили. Обновите список.")

    def get_vacancies_by_ids(self, vacancy_ids: Sequence[str]) -> dict[str, Vacancy]:
        unique = list(dict.fromkeys(str(v) for v in vacancy_ids if v))
        if not unique:
            return {}
        result: dict[str, Vacancy] = {}
        for start in range(0, len(unique), 500):
            batch = unique[start : start + 500]
            marks = ",".join("?" for _ in batch)
            rows = self._conn.execute(
                f"SELECT vacancy_id, salary_from, salary_to, salary_currency, salary_gross, raw_json "
                f"FROM vacancies WHERE vacancy_id IN ({marks})",
                batch,
            ).fetchall()
            for row in rows:
                vac = self._decode_vacancy(row)
                if vac is not None:
                    result[vac.vacancy_id] = vac
        return result

    def list_vacancy_summaries(self, limit: int = 100) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT vacancy_id, title, employer_name, area, work_format "
            "FROM vacancies WHERE raw_json IS NOT NULL AND raw_json != '{\"purged\":true}' "
            "ORDER BY ingested_at DESC, rowid DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [
            {
                "vacancy_id": str(row["vacancy_id"]),
                "title": str(row["title"]),
                "employer_name": str(row["employer_name"]),
                "area": str(row["area"]),
                "work_format": str(row["work_format"]),
            }
            for row in rows
        ]

    def list_vacancies(self, limit: int = 100, *, employer_id: str | None = None) -> list[Vacancy]:
        query = ("SELECT salary_from, salary_to, salary_currency, salary_gross, raw_json "
                 "FROM vacancies WHERE raw_json IS NOT NULL")
        params: list[str | int] = []
        if employer_id is not None:
            query += " AND employer_id = ?"
            params.append(employer_id)
        rows = self._conn.execute(query + " ORDER BY ingested_at DESC, rowid DESC LIMIT ?", [*params, limit])
        return [v for row in rows if (v := self._decode_vacancy(row)) is not None]

    def recent_stages(self, vacancy_id: str) -> tuple[ApplicationState, ...]:
        rows = self._conn.execute(
            "SELECT to_state FROM state_events WHERE vacancy_id = ? ORDER BY id DESC LIMIT 20", (vacancy_id,),
        ).fetchall()
        return tuple(ApplicationState(row["to_state"]) for row in reversed(rows))

    def _row_to_application(self, row: sqlite3.Row) -> ApplicationRecord:
        return ApplicationRecord(
            vacancy_id=row["vacancy_id"],
            employer_id=row["employer_id"],
            state=ApplicationState(row["state"]),
            resume_id=row["resume_id"],
            tier1_score=row["tier1_score"],
            judge_score=row["judge_score"],
            fit_bucket=FitBucket(row["fit_bucket"]) if row["fit_bucket"] else None,
            cutoff_failed=bool(row["cutoff_failed"]),
            cover_letter=row["cover_letter"],
            lint_passed=bool(row["lint_passed"]),
            pause_reason=row["pause_reason"],
            review_artifact_path=row["review_artifact_path"],
            report_json=row["report_json"],
            created_at=parse_iso_dt(row["created_at"]) or utc_now(),
            updated_at=parse_iso_dt(row["updated_at"]) or utc_now(),
            submitted_at=parse_iso_dt(row["submitted_at"]),
            counts_toward_limit=bool(row["counts_toward_limit"]),
            letter_style=str(row["letter_style"]) if row["letter_style"] else "direct_tech_bullets",
            bandit_pull_counted=bool(row["bandit_pull_counted"]),
        )

    def get_application(self, vacancy_id: str) -> ApplicationRecord | None:
        row = self._conn.execute(
            "SELECT * FROM applications WHERE vacancy_id = ?",
            (vacancy_id,),
        ).fetchone()
        return self._row_to_application(row) if row else None

    def save_application(self, record: ApplicationRecord) -> None:
        self._conn.execute(
            """
            INSERT INTO applications (
                vacancy_id, employer_id, state, resume_id, tier1_score, judge_score,
                fit_bucket, cutoff_failed, cover_letter, lint_passed, pause_reason,
                review_artifact_path, report_json, created_at, updated_at, submitted_at,
                counts_toward_limit, letter_style, bandit_pull_counted
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(vacancy_id) DO UPDATE SET
                state=excluded.state,
                resume_id=excluded.resume_id,
                tier1_score=excluded.tier1_score,
                judge_score=excluded.judge_score,
                fit_bucket=excluded.fit_bucket,
                cutoff_failed=excluded.cutoff_failed,
                cover_letter=excluded.cover_letter,
                lint_passed=excluded.lint_passed,
                pause_reason=excluded.pause_reason,
                review_artifact_path=excluded.review_artifact_path,
                report_json=excluded.report_json,
                updated_at=excluded.updated_at,
                submitted_at=excluded.submitted_at,
                counts_toward_limit=excluded.counts_toward_limit,
                letter_style=excluded.letter_style,
                bandit_pull_counted=excluded.bandit_pull_counted
            """,
            (
                record.vacancy_id,
                record.employer_id,
                record.state.value,
                record.resume_id,
                record.tier1_score,
                record.judge_score,
                record.fit_bucket.value if record.fit_bucket else None,
                1 if record.cutoff_failed else 0,
                record.cover_letter,
                1 if record.lint_passed else 0,
                record.pause_reason,
                record.review_artifact_path,
                record.report_json,
                record.created_at.isoformat(),
                record.updated_at.isoformat(),
                record.submitted_at.isoformat() if record.submitted_at else None,
                1 if record.counts_toward_limit else 0,
                record.letter_style or "direct_tech_bullets",
                1 if record.bandit_pull_counted else 0,
            ),
        )
        self._maybe_commit()

    @staticmethod
    def _compute_event_hash(
        prev_hash: str,
        vacancy_id: str,
        from_state: str | None,
        to_state: str,
        reason: str,
        metadata_json: str,
        created_at: str,
    ) -> str:
        canonical = json.dumps(
            {
                "vacancy_id": vacancy_id,
                "from_state": from_state,
                "to_state": to_state,
                "reason": reason,
                "metadata_json": metadata_json,
                "created_at": created_at,
            },
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
        )
        return hashlib.sha256(f"{prev_hash}|{canonical}".encode()).hexdigest()

    def append_event(self, event: StateEvent) -> None:
        last_row = self._conn.execute(
            "SELECT event_hash FROM state_events ORDER BY id DESC LIMIT 1"
        ).fetchone()
        prev_hash = str(last_row["event_hash"]) if (last_row and last_row["event_hash"]) else "GENESIS"
        from_val = event.from_state.value if event.from_state else None
        # Zero-PII инвариант (152-ФЗ ст. 21): сырые ПДн не попадают в неизменяемый Merkle-лог
        safe_reason = self._pii_redactor.redact(event.reason).text
        safe_meta = self._redact_metadata(event.metadata)
        meta_json = json.dumps(safe_meta, ensure_ascii=False, sort_keys=True)
        created_iso = event.created_at.isoformat()
        ev_hash = self._compute_event_hash(
            prev_hash,
            event.vacancy_id,
            from_val,
            event.to_state.value,
            safe_reason,
            meta_json,
            created_iso,
        )
        self._conn.execute(
            """
            INSERT INTO state_events (
                vacancy_id, from_state, to_state, reason, metadata_json, created_at, prev_hash, event_hash
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                event.vacancy_id,
                from_val,
                event.to_state.value,
                safe_reason,
                meta_json,
                created_iso,
                prev_hash,
                ev_hash,
            ),
        )
        self._maybe_commit()

    def commit_transition_atomic(
        self,
        record: ApplicationRecord,
        event: StateEvent,
        *,
        seen: tuple[str, str, float, datetime] | None = None,
        cooldown: tuple[str, str, datetime, str] | None = None,
        outbox: tuple[str, str, str, dict[str, Any], datetime] | None = None,
        manual_queue: tuple[str, str, str, str | None, datetime] | None = None,
    ) -> None:
        """Фиксирует состояние, событие аудита и сопутствующие побочные эффекты в одной ACID-транзакции."""
        with self.transaction():
            self.save_application(record)
            self.append_event(event)
            if seen is not None:
                vid, reason, ttl_sec, ref_now = seen
                self.mark_seen(vid, reason, ttl_sec, now=ref_now)
            if cooldown is not None:
                emp_id, vid, until_dt, reason = cooldown
                self.set_employer_cooldown(emp_id, vid, until_dt, reason)
            if outbox is not None:
                idem_key, ev_type, vid, payload, ref_now = outbox
                self.outbox_enqueue(idem_key, ev_type, vid, payload, now=ref_now)
            if event.from_state is ApplicationState.PAUSED_HUMAN_ACTION:
                self.remove_manual_queue(record.vacancy_id)
            if manual_queue is not None:
                vid, reason, preview, action_url, ref_now = manual_queue
                self.add_manual_queue(vid, reason, preview=preview, action_url=action_url, now=ref_now)

    def verify_state_event_consistency(self) -> tuple[bool, list[str]]:
        """Проверяет отсутствие split-brain: applications.state == последнему state_events.to_state."""
        # Один снимок базы. У новой записи до первого перехода нет события для сравнения.
        rows = self._conn.execute("""
            SELECT vacancy_id, state, last_state
            FROM (
                SELECT a.vacancy_id, a.state, (
                    SELECT e.to_state FROM state_events AS e
                    WHERE e.vacancy_id = a.vacancy_id ORDER BY e.id DESC LIMIT 1
                ) AS last_state
                FROM applications AS a
            )
            WHERE last_state IS NOT NULL AND last_state <> state
            ORDER BY vacancy_id
        """)
        mismatches = [
            f"{row['vacancy_id']}: applications.state={row['state']} != last_event.to_state={row['last_state']}"
            for row in rows
        ]
        return not mismatches, mismatches

    def _get_or_create_retention_key(self) -> bytes:
        existing = self.kv_get("retention_hmac_key")
        if existing:
            return bytes.fromhex(existing)
        raw = secrets.token_bytes(32)
        self.kv_set("retention_hmac_key", raw.hex())
        return raw

    def compute_retention_commitment(self, value: str) -> str:
        """HMAC-SHA256 на ключе удержания из kv: сжигание ключа обесценивает токен без ломки Merkle."""
        key = self._get_or_create_retention_key()
        return hmac.new(key, value.encode("utf-8", "surrogatepass"), hashlib.sha256).hexdigest()

    def crypto_shred_retention_key(self) -> bool:
        """Crypto-shredding: удаляет ключ retention_hmac_key из kv (152-ФЗ ст. 21)."""
        cur = self._conn.execute("DELETE FROM kv WHERE key = 'retention_hmac_key'")
        self._maybe_commit()
        return cur.rowcount > 0

    def verify_audit_chain(self) -> tuple[bool, int, str | None]:
        """Пересчитывает SHA-256 хэш-цепочку state_events (паттерн Provero)."""
        rows = self._conn.execute("SELECT * FROM state_events ORDER BY id ASC")
        expected_prev = "GENESIS"
        count = 0
        for row in rows:
            count += 1
            actual_prev = str(row["prev_hash"])
            actual_hash = str(row["event_hash"])
            if not actual_hash:
                return False, int(row["id"]), "MISSING_EVENT_HASH"
            if actual_prev != expected_prev:
                return False, int(row["id"]), f"PREV_HASH_MISMATCH (got={actual_prev[:12]}, exp={expected_prev[:12]})"
            recomputed = self._compute_event_hash(
                actual_prev,
                str(row["vacancy_id"]),
                row["from_state"],
                str(row["to_state"]),
                str(row["reason"]),
                str(row["metadata_json"]),
                str(row["created_at"]),
            )
            if recomputed != actual_hash:
                return False, int(row["id"]), "EVENT_HASH_MISMATCH"
            expected_prev = actual_hash
        return True, count, None

    def assert_audit_chain_intact(self) -> int:
        ok, count_or_id, reason = self.verify_audit_chain()
        if not ok:
            raise AuditChainTamperedError(
                f"Нарушена целостность журнала state_events на id={count_or_id}: {reason}"
            )
        return count_or_id

    def purge_expired_data(
        self,
        retention_days: int = 14,
        now: datetime | None = None,
        *,
        purge_report_json: bool = True,
        review_dir: str | Path | None = None,
        shred_retention_key: bool = False,
    ) -> dict[str, int]:
        """152-ФЗ ст. 5 ч. 7, ст. 21: полная очистка данных без ломки audit-цепи."""
        ref = now or utc_now()
        if retention_days < 0:
            raise ValueError("retention_days must be non-negative")
        cutoff = ref - timedelta(days=retention_days)
        if self._in_tx and (review_dir is not None or shred_retention_key):
            raise RuntimeError("File deletion and key shredding require a top-level purge")
        with self.transaction():
            vac_rows = self._conn.execute("SELECT vacancy_id, ingested_at, raw_json FROM vacancies").fetchall()
            purged_vac = 0
            for row in vac_rows:
                ing = parse_iso_dt(row["ingested_at"])
                if ing is not None and ing <= cutoff and row["raw_json"] != '{"purged":true}':
                    self._conn.execute(
                        "UPDATE vacancies SET raw_json = '{\"purged\":true}' WHERE vacancy_id = ?",
                        (row["vacancy_id"],),
                    )
                    self._conn.execute("DELETE FROM vacancy_versions WHERE vacancy_id=?", (row["vacancy_id"],))
                    purged_vac += 1

            app_rows = self._conn.execute(
                "SELECT vacancy_id, updated_at, cover_letter, report_json FROM applications"
            ).fetchall()
            purged_letters = 0
            purged_reports = 0
            for row in app_rows:
                upd = parse_iso_dt(row["updated_at"])
                if upd is not None and upd <= cutoff:
                    if row["cover_letter"] is not None:
                        self._conn.execute(
                            "UPDATE applications SET cover_letter = NULL WHERE vacancy_id = ?",
                            (row["vacancy_id"],),
                        )
                        purged_letters += 1
                    if purge_report_json and row["report_json"] is not None:
                        self._conn.execute(
                            "UPDATE applications SET report_json = NULL WHERE vacancy_id = ?",
                            (row["vacancy_id"],),
                        )
                        purged_reports += 1

            ref_ts = ref.timestamp()
            cur_cache = self._conn.execute("DELETE FROM llm_cache WHERE expires_at <= ?", (ref_ts,))
            cur_seen = self._conn.execute("DELETE FROM seen WHERE expires_at <= ?", (ref_ts,))

            # Compare aware datetimes without julianday's rounding at sub-millisecond boundaries.
            def expire(query: str, change: str) -> int:
                rows = self._conn.execute(query).fetchall()
                ids = [(r[0],) for r in rows if (created := parse_iso_dt(r[1])) is not None and created <= cutoff]
                return self._conn.executemany(change, ids).rowcount

            expire("SELECT id, start FROM interview_meetings", "DELETE FROM interview_meetings WHERE id=?")

            messages = expire("SELECT id, created_at FROM chat_messages", "DELETE FROM chat_messages WHERE id=?")
            previews = expire(
                "SELECT vacancy_id, created_at FROM manual_queue WHERE preview != ''",
                "UPDATE manual_queue SET preview='' WHERE vacancy_id=?",
            )
            revoked = self._conn.execute("DELETE FROM clarifications WHERE active=0").rowcount
            answers = revoked + expire(
                "SELECT clarification_id, created_at FROM clarifications",
                "DELETE FROM clarifications WHERE clarification_id=?",
            )

        # External effects cannot participate in SQLite rollback.
        purged_files = 0
        if review_dir is not None:
            rdir = Path(review_dir)
            if rdir.is_dir():
                cutoff_ts = cutoff.timestamp()
                for item in rdir.iterdir():
                    if item.is_file() and item.suffix in {".md", ".json"} and item.stat().st_mtime <= cutoff_ts:
                        item.unlink(missing_ok=True)
                        purged_files += 1

        shredded = 1 if (shred_retention_key and self.crypto_shred_retention_key()) else 0
        return {
            "purged_chat_messages": messages,
            "purged_manual_previews": previews,
            "purged_clarifications": answers,
            "purged_vacancies": purged_vac,
            "purged_cover_letters": purged_letters,
            "purged_reports": purged_reports,
            "purged_llm_cache": int(cur_cache.rowcount or 0),
            "purged_seen": int(cur_seen.rowcount or 0),
            "purged_review_files": purged_files,
            "retention_key_shredded": shredded,
        }

    def export_funnel_csv(self, output_path: str | Path) -> int:
        """Безопасный CSV-экспорт воронки с защитой от OWASP CSV Formula Injection."""
        target = Path(output_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        rows = self._conn.execute(
            """
            SELECT a.vacancy_id, v.employer_name, v.title, a.state, a.resume_id,
                   a.tier1_score, a.judge_score, a.fit_bucket, a.pause_reason, a.updated_at
            FROM applications a
            LEFT JOIN vacancies v ON v.vacancy_id = a.vacancy_id
            ORDER BY a.vacancy_id ASC
            """
        ).fetchall()
        headers = [
            "vacancy_id", "employer_name", "title", "state", "resume_id",
            "tier1_score", "judge_score", "fit_bucket", "pause_reason", "updated_at",
        ]
        with target.open("w", encoding="utf-8", newline="") as fh:
            writer = csv.writer(fh)
            writer.writerow(headers)
            for row in rows:
                writer.writerow(csv_safe_row([row[h] for h in headers]))
        return len(rows)

    def list_events(self, vacancy_id: str | None = None) -> list[dict[str, Any]]:
        if vacancy_id:
            rows = self._conn.execute(
                "SELECT * FROM state_events WHERE vacancy_id = ? ORDER BY id ASC",
                (vacancy_id,),
            ).fetchall()
        else:
            rows = self._conn.execute("SELECT * FROM state_events ORDER BY id ASC").fetchall()
        return [dict(r) for r in rows]

    def is_employer_on_cooldown(self, employer_id: str, now: datetime) -> bool:
        row = self._conn.execute(
            "SELECT cooldown_until FROM employer_cooldowns WHERE employer_id = ?",
            (employer_id,),
        ).fetchone()
        if row is None:
            return False
        until = parse_iso_dt(row["cooldown_until"])
        return until is not None and until > now

    def set_employer_cooldown(
        self,
        employer_id: str,
        vacancy_id: str,
        cooldown_until: datetime,
        reason: str,
    ) -> None:
        self._conn.execute(
            """
            INSERT INTO employer_cooldowns (employer_id, last_vacancy_id, cooldown_until, reason, updated_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(employer_id) DO UPDATE SET
                last_vacancy_id=excluded.last_vacancy_id,
                cooldown_until=excluded.cooldown_until,
                reason=excluded.reason,
                updated_at=excluded.updated_at
            """,
            (employer_id, vacancy_id, cooldown_until.isoformat(), reason, utc_now().isoformat()),
        )
        self._maybe_commit()

    def counted_timestamps_since(self, since: datetime) -> list[float]:
        prefilter = (since - timedelta(days=1)).isoformat()
        rows = self._conn.execute(
            "SELECT submitted_at, updated_at FROM applications "
            "WHERE counts_toward_limit = 1 AND COALESCE(NULLIF(submitted_at, ''), updated_at) >= ?",
            (prefilter,),
        ).fetchall()
        stamps: list[float] = []
        for row in rows:
            dt = parse_iso_dt(row["submitted_at"] or row["updated_at"])
            if dt is not None and dt >= since:
                stamps.append(dt.timestamp())
        stamps.sort()
        return stamps

    def count_submitted_since(self, since: datetime) -> int:
        return len(self.counted_timestamps_since(since))

    def list_applications(self) -> list[ApplicationRecord]:
        rows = self._conn.execute(
            "SELECT * FROM applications ORDER BY vacancy_id ASC"
        ).fetchall()
        return [self._row_to_application(r) for r in rows]

    def list_application_summaries(self) -> list[ApplicationRecord]:
        """Возвращает карточки откликов без тяжёлых BLOB-полей `cover_letter` и `report_json`."""
        rows = self._conn.execute(
            "SELECT vacancy_id, employer_id, state, resume_id, tier1_score, judge_score, "
            "fit_bucket, cutoff_failed, NULL AS cover_letter, lint_passed, pause_reason, "
            "review_artifact_path, NULL AS report_json, created_at, updated_at, submitted_at, "
            "counts_toward_limit, letter_style, bandit_pull_counted "
            "FROM applications ORDER BY vacancy_id ASC"
        ).fetchall()
        return [self._row_to_application(r) for r in rows]

    def list_applications_by_states(self, states: Sequence[ApplicationState]) -> list[ApplicationRecord]:
        values = [s.value for s in states]
        if not values:
            return []
        marks = ",".join("?" for _ in values)
        rows = self._conn.execute(
            f"SELECT * FROM applications WHERE state IN ({marks}) ORDER BY vacancy_id ASC",
            values,
        ).fetchall()
        return [self._row_to_application(r) for r in rows]

    def get_funnel_stats(self, now: datetime | None = None) -> dict[str, Any]:
        ref = now or utc_now()
        rows = self._conn.execute(
            "SELECT state, COUNT(*) AS cnt FROM applications GROUP BY state"
        ).fetchall()
        by_state = {row["state"]: int(row["cnt"]) for row in rows}
        total = sum(by_state.values())
        cooldowns = int(
            self._conn.execute("SELECT COUNT(*) FROM employer_cooldowns").fetchone()[0]
        )
        events = int(self._conn.execute("SELECT COUNT(*) FROM state_events").fetchone()[0])
        manual_size = int(self._conn.execute("SELECT COUNT(*) FROM manual_queue").fetchone()[0])
        counted_24h = self.count_submitted_since(ref - timedelta(hours=24))
        return {
            "total_vacancies": total,
            "by_state": by_state,
            "active_cooldowns": cooldowns,
            "total_state_events": events,
            "manual_queue_size": manual_size,
            "counted_last_24h": counted_24h,
        }

    def mark_seen(self, vacancy_id: str, reason: str, ttl_sec: float, now: datetime | None = None) -> None:
        ref = now or utc_now()
        self._conn.execute(
            "INSERT OR REPLACE INTO seen(vacancy_id, reason, expires_at) VALUES (?, ?, ?)",
            (vacancy_id, reason, ref.timestamp() + ttl_sec),
        )
        self._maybe_commit()

    def is_seen(self, vacancy_id: str, now: datetime | None = None) -> bool:
        ref = now or utc_now()
        row = self._conn.execute(
            "SELECT expires_at FROM seen WHERE vacancy_id = ?", (vacancy_id,)
        ).fetchone()
        if row is None:
            return False
        if float(row["expires_at"]) <= ref.timestamp():
            self._conn.execute("DELETE FROM seen WHERE vacancy_id = ?", (vacancy_id,))
            self._maybe_commit()
            return False
        return True

    def add_manual_queue(
        self,
        vacancy_id: str,
        reason: str,
        preview: str = "",
        action_url: str | None = None,
        now: datetime | None = None,
    ) -> None:
        ref = now or utc_now()
        self._conn.execute(
            """
            INSERT OR REPLACE INTO manual_queue(vacancy_id, reason, preview, action_url, created_at, viewed)
            VALUES (?, ?, ?, ?, ?, 0)
            """,
            (vacancy_id, reason, preview, action_url, ref.isoformat()),
        )
        self._maybe_commit()

    def list_manual_queue(self) -> list[ManualQueueItem]:
        rows = self._conn.execute(
            "SELECT * FROM manual_queue ORDER BY viewed ASC, created_at ASC"
        ).fetchall()
        return [
            ManualQueueItem(
                vacancy_id=row["vacancy_id"],
                reason=row["reason"],
                preview=row["preview"],
                action_url=row["action_url"],
                viewed=bool(row["viewed"]),
                created_at=parse_iso_dt(row["created_at"]) or utc_now(),
            )
            for row in rows
        ]

    def mark_manual_viewed(self, vacancy_id: str) -> None:
        self._conn.execute("UPDATE manual_queue SET viewed = 1 WHERE vacancy_id = ?", (vacancy_id,))
        self._maybe_commit()

    def remove_manual_queue(self, vacancy_id: str) -> bool:
        cur = self._conn.execute("DELETE FROM manual_queue WHERE vacancy_id = ?", (vacancy_id,))
        self._maybe_commit()
        return cur.rowcount > 0

    def kv_get(self, key: str) -> str | None:
        row = self._conn.execute("SELECT value FROM kv WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else None

    def kv_set(self, key: str, value: str) -> None:
        self._conn.execute("INSERT OR REPLACE INTO kv(key, value) VALUES (?, ?)", (key, value))
        self._maybe_commit()

    def llm_cache_get(self, cache_key: str, now: datetime | None = None) -> str | None:
        ref = now or utc_now()
        row = self._conn.execute(
            "SELECT response_json, expires_at FROM llm_cache WHERE cache_key = ?",
            (cache_key,),
        ).fetchone()
        if row is None:
            return None
        if float(row["expires_at"]) <= ref.timestamp():
            self._conn.execute("DELETE FROM llm_cache WHERE cache_key = ?", (cache_key,))
            self._maybe_commit()
            return None
        return str(row["response_json"])

    def llm_cache_set(
        self,
        cache_key: str,
        model: str,
        response_json: str,
        ttl_sec: float = 7 * 86400.0,
        now: datetime | None = None,
    ) -> None:
        ref = now or utc_now()
        self._conn.execute(
            "INSERT OR REPLACE INTO llm_cache(cache_key, model, response_json, expires_at) VALUES (?, ?, ?, ?)",
            (cache_key, model, response_json, ref.timestamp() + ttl_sec),
        )
        self._maybe_commit()

    def bandit_get_arms(self) -> list[BanditArmStats]:
        rows = self._conn.execute("SELECT * FROM bandit_arms ORDER BY arm_id ASC").fetchall()
        return [
            BanditArmStats(
                arm_id=str(row["arm_id"]),
                resume_id=str(row["resume_id"]),
                letter_style=str(row["letter_style"]),
                alpha=float(row["alpha"]),
                beta=float(row["beta"]),
                posterior_mean=round(float(row["alpha"]) / max(1e-6, float(row["alpha"]) + float(row["beta"])), 4),
                pulls=int(row["pulls"]),
            )
            for row in rows
        ]

    def bandit_upsert_arm(self, arm: BanditArmStats) -> None:
        self._conn.execute(
            """
            INSERT OR REPLACE INTO bandit_arms (arm_id, resume_id, letter_style, alpha, beta, pulls, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (arm.arm_id, arm.resume_id, arm.letter_style, arm.alpha, arm.beta, arm.pulls, utc_now().isoformat()),
        )
        self._maybe_commit()

    def save_chat_message(
        self,
        vacancy_id: str,
        direction: str,
        text: str,
        cited_fact_ids: list[str],
        escalated: bool,
    ) -> None:
        self._conn.execute(
            """
            INSERT INTO chat_messages (vacancy_id, direction, text, cited_fact_ids_json, escalated, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                vacancy_id,
                direction,
                text,
                json.dumps(cited_fact_ids, ensure_ascii=False),
                1 if escalated else 0,
                utc_now().isoformat(),
            ),
        )
        self._maybe_commit()

    def save_eval_run(
        self,
        run_id: str,
        config_name: str,
        q_at_k: float,
        precision_at_k: float,
        recall_at_k: float,
        token_savings_ratio: float,
        details: dict[str, Any],
    ) -> None:
        self._conn.execute(
            """
            INSERT OR REPLACE INTO eval_runs (
                run_id, config_name, q_at_k, precision_at_k, recall_at_k,
                token_savings_ratio, details_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                run_id,
                config_name,
                q_at_k,
                precision_at_k,
                recall_at_k,
                token_savings_ratio,
                json.dumps(details, ensure_ascii=False),
                utc_now().isoformat(),
            ),
        )
        self._maybe_commit()

    def _merkle_records(self) -> list[dict[str, Any]]:
        rows = self._conn.execute("SELECT * FROM state_events ORDER BY id ASC").fetchall()
        return [
            {
                "id": int(row["id"]),
                "vacancy_id": str(row["vacancy_id"]),
                "from_state": row["from_state"],
                "to_state": str(row["to_state"]),
                "reason": str(row["reason"]),
                "metadata_json": str(row["metadata_json"]),
                "created_at": str(row["created_at"]),
                "prev_hash": str(row["prev_hash"]),
                "event_hash": str(row["event_hash"]),
            }
            for row in rows
        ]

    def list_merkle_events(self) -> list[dict[str, Any]]:
        """Публичный доступ к записям `state_events` для сверки и экспорта журнала контроля."""
        return self._merkle_records()

    def get_audit_merkle_root(self) -> tuple[str, int]:
        records = self._merkle_records()
        root_hex, _ = build_journal_merkle(records)
        return root_hex, len(records)

    def verify_audit_and_merkle(self) -> tuple[bool, int, str | None, str, int]:
        """За один проход по `state_events` проверяет хэш-цепочку и вычисляет корень дерева Меркла."""
        expected_prev = "GENESIS"
        count = 0
        chain_ok = True
        first_bad_id = 0
        first_reason: str | None = None
        leaves: list[bytes] = []
        enc = _encode_jcs_string
        prev_factory = self._conn.row_factory
        self._conn.row_factory = None
        try:
            rows = self._conn.execute(
                "SELECT id, vacancy_id, from_state, to_state, reason, metadata_json, created_at, prev_hash, event_hash "
                "FROM state_events ORDER BY id ASC"
            )
            for (
                raw_id,
                raw_vac,
                from_state,
                raw_to,
                raw_reason,
                raw_meta,
                raw_created,
                raw_prev,
                raw_hash,
            ) in rows:
                count += 1
                row_id = int(raw_id)
                j_vac = enc(str(raw_vac))
                j_from = "null" if from_state is None else enc(str(from_state))
                j_to = enc(str(raw_to))
                j_reason = enc(str(raw_reason))
                j_meta = enc(str(raw_meta))
                j_created = enc(str(raw_created))
                actual_prev = str(raw_prev)
                actual_hash = str(raw_hash)
                j_prev = enc(actual_prev)
                j_hash = enc(actual_hash)
                leaf_jcs = (
                    f'{{"created_at":{j_created},"event_hash":{j_hash},"from_state":{j_from},'
                    f'"id":{row_id},"metadata_json":{j_meta},"prev_hash":{j_prev},'
                    f'"reason":{j_reason},"to_state":{j_to},"vacancy_id":{j_vac}}}'
                )
                leaves.append(leaf_hash(leaf_jcs.encode("utf-8")))
                if chain_ok:
                    if not actual_hash:
                        chain_ok = False
                        first_bad_id = row_id
                        first_reason = "MISSING_EVENT_HASH"
                    elif actual_prev != expected_prev:
                        chain_ok = False
                        first_bad_id = row_id
                        first_reason = (
                            f"PREV_HASH_MISMATCH (got={actual_prev[:12]}, exp={expected_prev[:12]})"
                        )
                    else:
                        canonical = (
                            f'{{"created_at":{j_created},"from_state":{j_from},'
                            f'"metadata_json":{j_meta},"reason":{j_reason},'
                            f'"to_state":{j_to},"vacancy_id":{j_vac}}}'
                        )
                        recomputed = hashlib.sha256(f"{actual_prev}|{canonical}".encode()).hexdigest()
                        if recomputed != actual_hash:
                            chain_ok = False
                            first_bad_id = row_id
                            first_reason = "EVENT_HASH_MISMATCH"
                    expected_prev = actual_hash
        finally:
            self._conn.row_factory = prev_factory
        return (
            chain_ok,
            count if chain_ok else first_bad_id,
            first_reason,
            merkle_root(leaves).hex(),
            len(leaves),
        )

    def get_event_inclusion_proof(self, event_id: int) -> dict[str, Any]:
        records = self._merkle_records()
        idx = next((i for i, rec in enumerate(records) if rec["id"] == event_id), None)
        if idx is None:
            raise KeyError(f"Событие state_events id={event_id} не найдено")
        root_hex, leaves = build_journal_merkle(records)
        proof = inclusion_proof(idx, leaves)
        return {
            "event_id": event_id,
            "leaf_index": idx,
            "tree_size": len(leaves),
            "root_sha256": root_hex,
            "leaf_sha256": leaves[idx].hex(),
            "proof": [node.hex() for node in proof],
        }

    def consume_nonce(self, nonce: str, now: datetime | None = None) -> bool:
        ref = now or utc_now()
        cur = self._conn.execute(
            "INSERT OR IGNORE INTO consumed_nonces(nonce, consumed_at) VALUES (?, ?)",
            (nonce, ref.isoformat()),
        )
        self._maybe_commit()
        return cur.rowcount == 1

    def outbox_enqueue(
        self,
        idempotency_key: str,
        event_type: str,
        vacancy_id: str,
        payload: dict[str, Any],
        now: datetime | None = None,
    ) -> bool:
        ref = now or utc_now()
        cur = self._conn.execute(
            """
            INSERT OR IGNORE INTO outbox_events(
                idempotency_key, event_type, vacancy_id, payload_json, status, attempts, created_at
            ) VALUES (?, ?, ?, ?, 'PENDING', 0, ?)
            """,
            (
                idempotency_key,
                event_type,
                vacancy_id,
                json.dumps(payload, ensure_ascii=False, sort_keys=True),
                ref.isoformat(),
            ),
        )
        self._maybe_commit()
        return cur.rowcount == 1

    @staticmethod
    def _row_to_outbox(row: sqlite3.Row) -> OutboxEvent:
        return OutboxEvent(
            idempotency_key=str(row["idempotency_key"]),
            event_type=str(row["event_type"]),
            vacancy_id=str(row["vacancy_id"]),
            payload_json=str(row["payload_json"]),
            status=OutboxStatus(str(row["status"])),
            attempts=int(row["attempts"]),
            last_error=str(row["last_error"]) if row["last_error"] is not None else None,
            created_at=parse_iso_dt(row["created_at"]) or utc_now(),
            dispatched_at=parse_iso_dt(row["dispatched_at"]),
        )

    def outbox_claim_pending(self, limit: int = 20) -> list[OutboxEvent]:
        rows = self._conn.execute(
            "SELECT * FROM outbox_events WHERE status = 'PENDING' ORDER BY created_at ASC LIMIT ?",
            (max(1, limit),),
        ).fetchall()
        return [self._row_to_outbox(r) for r in rows]

    def outbox_mark_dispatched(self, idempotency_key: str, now: datetime | None = None) -> None:
        ref = now or utc_now()
        self._conn.execute(
            "UPDATE outbox_events SET status = 'DISPATCHED', attempts = attempts + 1, dispatched_at = ? WHERE idempotency_key = ?",
            (ref.isoformat(), idempotency_key),
        )
        self._maybe_commit()

    def outbox_mark_failed(self, idempotency_key: str, error: str, max_attempts: int = 3) -> OutboxStatus:
        row = self._conn.execute(
            "SELECT attempts FROM outbox_events WHERE idempotency_key = ?",
            (idempotency_key,),
        ).fetchone()
        if row is None:
            raise KeyError(f"Outbox-событие {idempotency_key} не найдено")
        next_attempts = int(row["attempts"]) + 1
        next_status = OutboxStatus.DEAD_LETTER if next_attempts >= max_attempts else OutboxStatus.PENDING
        self._conn.execute(
            "UPDATE outbox_events SET status = ?, attempts = ?, last_error = ? WHERE idempotency_key = ?",
            (next_status.value, next_attempts, error[:500], idempotency_key),
        )
        self._maybe_commit()
        return next_status

    def outbox_list(self) -> list[OutboxEvent]:
        rows = self._conn.execute("SELECT * FROM outbox_events ORDER BY created_at ASC").fetchall()
        return [self._row_to_outbox(r) for r in rows]

    @staticmethod
    def _clarify_tokens(text: str) -> set[str]:
        stop = {"вы", "ли", "с", "в", "на", "и", "или", "по", "для", "как", "что", "у", "вас", "опыт", "работы", "есть", "работаете"}
        raw = re.findall(r"[a-zа-яё0-9+#._-]{2,}", text.lower())
        return {tok for tok in raw if tok not in stop}

    def add_clarification(
        self,
        question_pattern: str,
        answer_text: str,
        *,
        clarification_id: str | None = None,
        source: str = "candidate",
        now: datetime | None = None,
    ) -> str:
        ref = now or utc_now()
        cid = clarification_id or f"CLR-{secrets.token_hex(4).upper()}"
        self._conn.execute(
            """
            INSERT OR REPLACE INTO clarifications(
                clarification_id, question_pattern, answer_text, source, active, created_at
            ) VALUES (?, ?, ?, ?, 1, ?)
            """,
            (cid, question_pattern.strip(), answer_text.strip(), source, ref.isoformat()),
        )
        self._maybe_commit()
        return cid

    def find_clarification(self, question_text: str) -> tuple[str, str] | None:
        q_tokens = self._clarify_tokens(question_text)
        if not q_tokens:
            return None
        rows = self._conn.execute(
            "SELECT clarification_id, question_pattern, answer_text FROM clarifications WHERE active = 1 ORDER BY created_at DESC"
        ).fetchall()
        best: tuple[float, int, str, str] | None = None
        for row in rows:
            p_tokens = self._clarify_tokens(str(row["question_pattern"]))
            if not p_tokens:
                continue
            inter = len(q_tokens & p_tokens)
            union = len(q_tokens | p_tokens)
            jacc = inter / max(1, union)
            if inter >= 2 or jacc >= 0.45 or (len(p_tokens) == 1 and inter == 1 and jacc >= 0.33):
                cand = (jacc, inter, str(row["clarification_id"]), str(row["answer_text"]))
                if best is None or (cand[0], cand[1]) > (best[0], best[1]):
                    best = cand
        return (best[2], best[3]) if best is not None else None

    def list_clarifications(self) -> list[dict[str, Any]]:
        rows = self._conn.execute("SELECT * FROM clarifications ORDER BY created_at DESC").fetchall()
        return [dict(r) for r in rows]

    def revoke_clarification(self, clarification_id: str) -> bool:
        cur = self._conn.execute(
            "UPDATE clarifications SET active = 0 WHERE clarification_id = ?",
            (clarification_id,),
        )
        self._maybe_commit()
        return cur.rowcount > 0
