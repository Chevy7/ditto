"""Historical v1..v3 DDL snapshots preserved solely for sequential v1->v6 migration."""

from __future__ import annotations

from typing import Final

from ditto_execution.storage.sqlite.broker_events import BROKER_EVENTS_DDL

__all__ = [
    "LEGACY_EXECUTION_V1_DDL",
    "LEGACY_EXECUTION_V2_DDL",
    "LEGACY_EXECUTION_V3_DDL",
]

LEGACY_EXECUTION_V1_DDL: Final[str] = (
    """
CREATE TABLE IF NOT EXISTS execution_audit (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id      TEXT    NOT NULL,
    trade_date  TEXT    NOT NULL,
    record_type TEXT    NOT NULL,
    instrument_id INTEGER NULL,
    instrument_scope TEXT NOT NULL DEFAULT 'instrument',
    correlation_id TEXT NULL,
    order_id TEXT NULL,
    fill_id TEXT NULL,
    payload     TEXT    NOT NULL,
    created_at  TEXT    NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS backtest_audit_batch (
    run_id TEXT PRIMARY KEY,
    payload_sha256 TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_audit_run_date ON execution_audit(run_id, trade_date);
CREATE INDEX IF NOT EXISTS idx_audit_run_type ON execution_audit(run_id, record_type);
CREATE INDEX IF NOT EXISTS idx_audit_run_correlation
    ON execution_audit(run_id, correlation_id);
CREATE INDEX IF NOT EXISTS idx_audit_run_order ON execution_audit(run_id, order_id);
CREATE INDEX IF NOT EXISTS idx_audit_run_fill ON execution_audit(run_id, fill_id);
"""
    + BROKER_EVENTS_DDL
    + """
CREATE TABLE IF NOT EXISTS reconciliation_repair_actions (
    action_id              TEXT PRIMARY KEY,
    report_id              TEXT    NOT NULL,
    account_id             TEXT    NOT NULL,
    trade_date             TEXT    NOT NULL,
    action_index           INTEGER NOT NULL,
    action_type            TEXT    NOT NULL,
    mismatch_type          TEXT    NOT NULL,
    status                 TEXT    NOT NULL,
    order_id               TEXT    NOT NULL,
    fill_id                TEXT,
    client_order_id        TEXT,
    broker_order_id        TEXT,
    priority               TEXT    NOT NULL,
    requires_manual_review INTEGER NOT NULL,
    reason                 TEXT    NOT NULL,
    reviewer               TEXT,
    review_reason          TEXT,
    reviewed_at            TEXT,
    executor               TEXT,
    claimed_at             TEXT,
    execution_result       TEXT,
    executed_at            TEXT,
    created_at             TEXT    NOT NULL,
    UNIQUE(report_id, action_index)
);

CREATE TABLE IF NOT EXISTS account_journal_accounts (
    account_id TEXT PRIMARY KEY,
    account_kind TEXT NOT NULL,
    account_name TEXT NOT NULL,
    opened_at TEXT NOT NULL,
    currency TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS account_journal_events (
    event_seq INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id TEXT NOT NULL UNIQUE,
    account_id TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    event_hash TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    FOREIGN KEY (account_id) REFERENCES account_journal_accounts(account_id),
    UNIQUE (account_id, idempotency_key)
);

CREATE INDEX IF NOT EXISTS ix_account_journal_events_account_seq
    ON account_journal_events(account_id, event_seq);

CREATE TABLE IF NOT EXISTS paper_sessions (
    session_id TEXT PRIMARY KEY,
    revision INTEGER NOT NULL,
    payload_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS paper_session_mutations (
    session_id TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    action TEXT NOT NULL,
    request_hash TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    PRIMARY KEY (session_id, idempotency_key),
    FOREIGN KEY (session_id) REFERENCES paper_sessions(session_id)
);

CREATE TABLE IF NOT EXISTS paper_executions (
    execution_seq INTEGER PRIMARY KEY AUTOINCREMENT,
    execution_id TEXT NOT NULL UNIQUE,
    session_id TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    request_hash TEXT NOT NULL,
    ledger_event_id TEXT,
    payload_json TEXT NOT NULL,
    UNIQUE (session_id, idempotency_key),
    FOREIGN KEY (session_id) REFERENCES paper_sessions(session_id)
);

CREATE TABLE IF NOT EXISTS paper_reconciliations (
    reconciliation_seq INTEGER PRIMARY KEY AUTOINCREMENT,
    reconciliation_id TEXT NOT NULL UNIQUE,
    session_id TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    FOREIGN KEY (session_id) REFERENCES paper_sessions(session_id)
);

CREATE TABLE IF NOT EXISTS paper_auto_follow_bindings (
    account_id TEXT PRIMARY KEY,
    strategy_id TEXT NOT NULL,
    auto_follow INTEGER NOT NULL DEFAULT 0 CHECK (auto_follow IN (0, 1)),
    price_mode TEXT NOT NULL DEFAULT 'next_open'
        CHECK (price_mode IN ('next_open', 'next_vwap')),
    slippage_bps REAL NOT NULL DEFAULT 2.0,
    updated_at TEXT NOT NULL
);
"""
)

LEGACY_EXECUTION_V2_DDL: Final[str] = """
CREATE TABLE IF NOT EXISTS signal_execution_plans (
    plan_id                  TEXT    PRIMARY KEY,
    account_id               TEXT    NOT NULL,
    signal_date              TEXT    NOT NULL,
    basis_close_date         TEXT    NOT NULL,
    earliest_executable_date TEXT    NOT NULL,
    instrument_id            INTEGER NOT NULL CHECK (instrument_id > 0),
    side                     TEXT    NOT NULL CHECK (side IN ('buy', 'sell')),
    planned_shares           INTEGER NOT NULL CHECK (planned_shares > 0),
    plan_price               TEXT    NOT NULL,
    stop_price               TEXT    NULL,
    target_price             TEXT    NULL,
    risk_1r                  TEXT    NULL,
    plan_version             INTEGER NOT NULL DEFAULT 1 CHECK (plan_version >= 1),
    status                   TEXT    NOT NULL CHECK (
        status IN ('pending', 'partially_booked', 'fully_booked', 'vetoed', 'blocked')
    ),
    confirmed_pending_json   TEXT    NULL,
    created_at               TEXT    NOT NULL,
    updated_at               TEXT    NOT NULL
);

CREATE TABLE IF NOT EXISTS signal_plan_fill_legs (
    leg_id            TEXT    PRIMARY KEY,
    plan_id           TEXT    NOT NULL,
    leg_seq           INTEGER NOT NULL CHECK (leg_seq >= 1),
    manual_entry_id   TEXT    NOT NULL,
    shares            INTEGER NOT NULL CHECK (shares > 0),
    price             TEXT    NOT NULL,
    executed_at       TEXT    NOT NULL,
    status            TEXT    NOT NULL CHECK (status IN ('active', 'reversed')),
    reversal_entry_id TEXT    NULL,
    created_at        TEXT    NOT NULL,
    FOREIGN KEY (plan_id) REFERENCES signal_execution_plans(plan_id),
    UNIQUE (plan_id, leg_seq)
);

CREATE TABLE IF NOT EXISTS order_draft_batches (
    batch_id          TEXT PRIMARY KEY,
    account_id        TEXT NOT NULL,
    signal_date       TEXT NOT NULL,
    items_json        TEXT NOT NULL,
    cash_summary_json TEXT NOT NULL,
    created_at        TEXT NOT NULL,
    updated_at        TEXT NOT NULL
);
"""

LEGACY_EXECUTION_V3_DDL: Final[str] = """
CREATE TABLE IF NOT EXISTS watchlist_items (
    instrument_id          INTEGER PRIMARY KEY CHECK (instrument_id > 0),
    sort_order             INTEGER NOT NULL DEFAULT 0,
    planned_entry          REAL    NULL,
    planned_stop           REAL    NULL,
    planned_target         REAL    NULL,
    thesis                 TEXT    NOT NULL DEFAULT '',
    invalidation_condition TEXT    NOT NULL DEFAULT '',
    created_at             TEXT    NOT NULL,
    updated_at             TEXT    NOT NULL
);

CREATE TABLE IF NOT EXISTS instrument_observations (
    observation_id           TEXT    PRIMARY KEY,
    instrument_id            INTEGER NOT NULL CHECK (instrument_id > 0),
    observation_ts           TEXT    NOT NULL,
    basis_close_date         TEXT    NOT NULL,
    earliest_executable_date TEXT    NOT NULL,
    source_view              TEXT    NOT NULL,
    thesis                   TEXT    NOT NULL DEFAULT '',
    invalidation_condition   TEXT    NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS calendar_custom_events (
    event_id      TEXT    PRIMARY KEY,
    event_date    TEXT    NOT NULL,
    title         TEXT    NOT NULL,
    category      TEXT    NOT NULL,
    instrument_id INTEGER NULL CHECK (instrument_id IS NULL OR instrument_id > 0),
    notes         TEXT    NOT NULL DEFAULT '',
    created_at    TEXT    NOT NULL,
    updated_at    TEXT    NOT NULL
);

CREATE TABLE IF NOT EXISTS research_study_drafts (
    study_id                TEXT PRIMARY KEY,
    preset_key              TEXT NOT NULL,
    formula                 TEXT NOT NULL,
    universe_scope          TEXT NOT NULL,
    date_start              TEXT NOT NULL,
    date_end                TEXT NOT NULL,
    cost_bps                REAL NOT NULL,
    question_type           TEXT NOT NULL CHECK (
        question_type IN (
            'crash_breadth', 'holding_inversion', 'concentration', 'custom'
        )
    ),
    regime_highlight        TEXT NULL,
    validation_scope        TEXT NOT NULL CHECK (
        validation_scope IN (
            'all_crash_3of3', 'failed_only_2of3', 'inversion_pair', 'full'
        )
    ),
    ablated_months_json     TEXT NOT NULL DEFAULT '[]',
    observation_months_json TEXT NOT NULL DEFAULT '[]',
    active_month            TEXT NULL,
    trial_max_weight        REAL NULL,
    checked_at              TEXT NULL,
    origin_snapshot_json    TEXT NOT NULL DEFAULT '{}',
    updated_at              TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS falsified_hypotheses (
    hypothesis_id    TEXT PRIMARY KEY,
    formula          TEXT NOT NULL,
    universe_scope   TEXT NOT NULL,
    evidence_summary TEXT NOT NULL,
    archived_date    TEXT NOT NULL,
    created_at       TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS saved_comparison_evidences (
    evidence_id            TEXT PRIMARY KEY,
    baseline_run_id        TEXT NOT NULL,
    variant_run_id         TEXT NOT NULL,
    active_tab             TEXT NOT NULL,
    cursor_date            TEXT NULL,
    zoom_start             TEXT NULL,
    zoom_end               TEXT NULL,
    snapshot_readings_json TEXT NOT NULL DEFAULT '{}',
    user_judgment          TEXT NOT NULL DEFAULT '',
    created_at             TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS private_research_notes (
    note_id              TEXT PRIMARY KEY,
    snapshot_as_of_date  TEXT NOT NULL,
    subject_type         TEXT NOT NULL,
    subject_id           TEXT NOT NULL,
    content              TEXT NOT NULL,
    updated_at           TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS blind_replay_sessions (
    session_id            TEXT    PRIMARY KEY,
    account_id            TEXT    NOT NULL,
    trade_ref             TEXT    NOT NULL,
    instrument_id         INTEGER NOT NULL CHECK (instrument_id > 0),
    entry_bar_index       INTEGER NOT NULL CHECK (entry_bar_index >= 0),
    replay_seen_watermark INTEGER NOT NULL CHECK (replay_seen_watermark >= 0),
    step_drafts_json      TEXT    NOT NULL DEFAULT '{}',
    locked_decision_json  TEXT    NULL,
    judgment_caliber      TEXT    NULL CHECK (
        judgment_caliber IS NULL
        OR judgment_caliber IN ('first_observation', 'rewind_review', 'retry_practice')
    ),
    revealed_outcome_json TEXT    NULL,
    bars_snapshot_json    TEXT    NOT NULL DEFAULT '[]',
    attempt_number        INTEGER NOT NULL DEFAULT 1 CHECK (attempt_number >= 1),
    created_at            TEXT    NOT NULL,
    updated_at            TEXT    NOT NULL
);
"""
