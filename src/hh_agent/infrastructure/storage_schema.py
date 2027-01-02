"""SQL DDL schema for SQLiteStateRepository (WAL storage)."""

from __future__ import annotations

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
