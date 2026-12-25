"""Centralized canonical v7 STRICT DDL fragments for execution workstation tables."""

from __future__ import annotations

import sqlite3
from typing import Final

__all__ = [
    "EXECUTION_AUDIT_DDL",
    "EXECUTION_DDL",
    "LEDGER_DDL",
    "MARKET_WORKSPACE_DDL",
    "PAPER_SESSION_DDL",
    "REPAIR_WORKFLOW_DDL",
    "SIGNAL_EXECUTION_PLANS_DDL",
    "SIGNAL_VETOES_DDL",
    "ensure_ledger_event_ticker_generated_column",
]

EXECUTION_AUDIT_DDL: Final[str] = """
CREATE TABLE IF NOT EXISTS execution_audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    trade_date TEXT NOT NULL,
    record_type TEXT NOT NULL,
    instrument_id INTEGER,
    ticker TEXT,
    instrument_scope TEXT NOT NULL DEFAULT 'instrument',
    correlation_id TEXT,
    order_id TEXT,
    fill_id TEXT,
    payload TEXT NOT NULL CHECK (json_valid(payload)),
    created_at TEXT NOT NULL
) STRICT;

CREATE TABLE IF NOT EXISTS backtest_audit_batch (
    run_id TEXT PRIMARY KEY,
    payload_sha256 TEXT NOT NULL
) STRICT;

CREATE INDEX IF NOT EXISTS idx_audit_run_date ON execution_audit(run_id, trade_date);
CREATE INDEX IF NOT EXISTS idx_audit_run_type ON execution_audit(run_id, record_type);
CREATE INDEX IF NOT EXISTS idx_audit_run_correlation
    ON execution_audit(run_id, correlation_id);
CREATE INDEX IF NOT EXISTS idx_audit_run_order ON execution_audit(run_id, order_id);
CREATE INDEX IF NOT EXISTS idx_audit_run_fill ON execution_audit(run_id, fill_id);
"""

REPAIR_WORKFLOW_DDL: Final[str] = """
CREATE TABLE IF NOT EXISTS reconciliation_repair_action (
    action_id TEXT PRIMARY KEY,
    report_id TEXT NOT NULL,
    account_id TEXT NOT NULL,
    trade_date TEXT NOT NULL,
    action_index INTEGER NOT NULL,
    action_type TEXT NOT NULL,
    mismatch_type TEXT NOT NULL,
    status TEXT NOT NULL,
    order_id TEXT NOT NULL,
    fill_id TEXT,
    client_order_id TEXT,
    broker_order_id TEXT,
    priority TEXT NOT NULL CHECK (priority IN ('low', 'medium', 'high')),
    requires_manual_review INTEGER NOT NULL CHECK (requires_manual_review IN (0, 1)),
    reason TEXT NOT NULL,
    reviewer TEXT,
    review_reason TEXT,
    reviewed_at TEXT,
    executor TEXT,
    claimed_at TEXT,
    execution_result TEXT,
    executed_at TEXT,
    created_at TEXT NOT NULL,
    UNIQUE (report_id, action_index)
) STRICT;

CREATE INDEX IF NOT EXISTS idx_reconciliation_repair_action_report
    ON reconciliation_repair_action(report_id, action_index);
CREATE INDEX IF NOT EXISTS idx_reconciliation_repair_action_status
    ON reconciliation_repair_action(status, trade_date);
CREATE INDEX IF NOT EXISTS idx_reconciliation_repair_action_fill_mutation_claim
    ON reconciliation_repair_action(
        action_type, status, account_id, trade_date, fill_id
    );
CREATE INDEX IF NOT EXISTS idx_reconciliation_repair_pending
    ON reconciliation_repair_action(account_id, trade_date)
    WHERE status = 'pending_review';
"""

LEDGER_DDL: Final[str] = """
CREATE TABLE IF NOT EXISTS ledger_account (
    account_id TEXT PRIMARY KEY,
    account_kind TEXT NOT NULL,
    account_name TEXT NOT NULL,
    opened_at TEXT NOT NULL,
    currency TEXT NOT NULL
) STRICT;

CREATE TABLE IF NOT EXISTS ledger_event (
    event_seq INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id TEXT NOT NULL UNIQUE,
    account_id TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    event_hash TEXT NOT NULL,
    payload_json TEXT NOT NULL CHECK (json_valid(payload_json)),
    trade_date TEXT GENERATED ALWAYS AS (
        json_extract(payload_json, '$.trade_date')
    ) STORED,
    event_type TEXT GENERATED ALWAYS AS (
        json_extract(payload_json, '$.event_type')
    ) STORED,
    instrument_id INTEGER GENERATED ALWAYS AS (
        json_extract(payload_json, '$.instrument_id')
    ) STORED,
    ticker TEXT GENERATED ALWAYS AS (
        COALESCE(
            json_extract(payload_json, '$.ticker'),
            json_extract(payload_json, '$.ts_code')
        )
    ) STORED,
    FOREIGN KEY (account_id) REFERENCES ledger_account(account_id),
    UNIQUE (account_id, idempotency_key)
) STRICT;

CREATE INDEX IF NOT EXISTS idx_ledger_event_account_seq
    ON ledger_event(account_id, event_seq);
CREATE INDEX IF NOT EXISTS idx_ledger_event_account_trade_date
    ON ledger_event(account_id, trade_date, event_seq);
CREATE INDEX IF NOT EXISTS idx_ledger_event_account_instrument
    ON ledger_event(account_id, instrument_id, trade_date);
CREATE INDEX IF NOT EXISTS idx_ledger_event_account_type
    ON ledger_event(account_id, event_type, trade_date);
"""

PAPER_SESSION_DDL: Final[str] = """
CREATE TABLE IF NOT EXISTS paper_session (
    session_id TEXT PRIMARY KEY,
    revision INTEGER NOT NULL,
    payload_json TEXT NOT NULL CHECK (json_valid(payload_json)),
    account_id TEXT GENERATED ALWAYS AS (
        json_extract(payload_json, '$.account_id')
    ) STORED,
    strategy_id TEXT GENERATED ALWAYS AS (
        json_extract(payload_json, '$.strategy_id')
    ) STORED,
    trade_date TEXT GENERATED ALWAYS AS (
        json_extract(payload_json, '$.trade_date')
    ) STORED,
    status TEXT GENERATED ALWAYS AS (
        json_extract(payload_json, '$.status')
    ) STORED
) STRICT;

CREATE TABLE IF NOT EXISTS paper_session_mutation (
    session_id TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    action TEXT NOT NULL,
    request_hash TEXT NOT NULL,
    payload_json TEXT NOT NULL CHECK (json_valid(payload_json)),
    PRIMARY KEY (session_id, idempotency_key),
    FOREIGN KEY (session_id) REFERENCES paper_session(session_id)
) STRICT;

CREATE TABLE IF NOT EXISTS paper_execution (
    execution_seq INTEGER PRIMARY KEY AUTOINCREMENT,
    execution_id TEXT NOT NULL UNIQUE,
    session_id TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    request_hash TEXT NOT NULL,
    ledger_event_id TEXT,
    payload_json TEXT NOT NULL CHECK (json_valid(payload_json)),
    UNIQUE (session_id, idempotency_key),
    FOREIGN KEY (session_id) REFERENCES paper_session(session_id)
) STRICT;

CREATE TABLE IF NOT EXISTS paper_reconciliation (
    reconciliation_seq INTEGER PRIMARY KEY AUTOINCREMENT,
    reconciliation_id TEXT NOT NULL UNIQUE,
    session_id TEXT NOT NULL,
    payload_json TEXT NOT NULL CHECK (json_valid(payload_json)),
    FOREIGN KEY (session_id) REFERENCES paper_session(session_id)
) STRICT;

CREATE TABLE IF NOT EXISTS paper_auto_follow_binding (
    account_id TEXT PRIMARY KEY,
    strategy_id TEXT NOT NULL,
    auto_follow INTEGER NOT NULL DEFAULT 0 CHECK (auto_follow IN (0, 1)),
    price_mode TEXT NOT NULL DEFAULT 'next_open'
        CHECK (price_mode IN ('next_open', 'next_vwap')),
    slippage_bps REAL NOT NULL DEFAULT 2.0,
    updated_at TEXT NOT NULL
) STRICT, WITHOUT ROWID;

CREATE INDEX IF NOT EXISTS idx_paper_session_account_date
    ON paper_session(account_id, trade_date, session_id);
CREATE INDEX IF NOT EXISTS idx_paper_session_strategy_status
    ON paper_session(strategy_id, status, trade_date);
CREATE INDEX IF NOT EXISTS idx_paper_execution_session_seq
    ON paper_execution(session_id, execution_seq);
CREATE INDEX IF NOT EXISTS idx_paper_reconciliation_session_seq
    ON paper_reconciliation(session_id, reconciliation_seq);
CREATE INDEX IF NOT EXISTS idx_paper_auto_follow_strategy
    ON paper_auto_follow_binding(strategy_id, auto_follow);
"""

SIGNAL_EXECUTION_PLANS_DDL: Final[str] = """
CREATE TABLE IF NOT EXISTS signal_execution_plan (
    plan_id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL,
    signal_date TEXT NOT NULL,
    basis_close_date TEXT NOT NULL,
    earliest_executable_date TEXT NOT NULL,
    instrument_id INTEGER NOT NULL CHECK (instrument_id > 0),
    ticker TEXT NOT NULL,
    side TEXT NOT NULL CHECK (side IN ('buy', 'sell')),
    planned_shares INTEGER NOT NULL CHECK (planned_shares > 0),
    plan_price TEXT NOT NULL,
    stop_price TEXT,
    target_price TEXT,
    risk_1r TEXT,
    plan_version INTEGER NOT NULL DEFAULT 1 CHECK (plan_version >= 1),
    status TEXT NOT NULL CHECK (
        status IN ('pending', 'partially_booked', 'fully_booked', 'vetoed', 'blocked')
    ),
    confirmed_pending_json TEXT
        CHECK (confirmed_pending_json IS NULL OR json_valid(confirmed_pending_json)),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
) STRICT;

CREATE TABLE IF NOT EXISTS signal_plan_fill_leg (
    leg_id TEXT PRIMARY KEY,
    plan_id TEXT NOT NULL,
    leg_seq INTEGER NOT NULL CHECK (leg_seq >= 1),
    manual_entry_id TEXT NOT NULL,
    shares INTEGER NOT NULL CHECK (shares > 0),
    price TEXT NOT NULL,
    executed_at TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('active', 'reversed')),
    reversal_entry_id TEXT,
    created_at TEXT NOT NULL,
    FOREIGN KEY (plan_id) REFERENCES signal_execution_plan(plan_id),
    UNIQUE (plan_id, leg_seq)
) STRICT;

CREATE TABLE IF NOT EXISTS order_draft_batch (
    batch_id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL,
    signal_date TEXT NOT NULL,
    items_json TEXT NOT NULL CHECK (json_valid(items_json)),
    cash_summary_json TEXT NOT NULL CHECK (json_valid(cash_summary_json)),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
) STRICT;

CREATE INDEX IF NOT EXISTS idx_signal_execution_plan_account_date
    ON signal_execution_plan(account_id, signal_date);
CREATE INDEX IF NOT EXISTS idx_signal_execution_plan_instrument_date
    ON signal_execution_plan(instrument_id, signal_date);
CREATE INDEX IF NOT EXISTS idx_signal_plan_fill_leg_plan_seq
    ON signal_plan_fill_leg(plan_id, leg_seq);
CREATE INDEX IF NOT EXISTS idx_order_draft_batch_account_date
    ON order_draft_batch(account_id, signal_date, updated_at DESC);
"""

MARKET_WORKSPACE_DDL: Final[str] = """
CREATE TABLE IF NOT EXISTS watchlist_item (
    instrument_id INTEGER PRIMARY KEY CHECK (instrument_id > 0),
    ticker TEXT NOT NULL,
    sort_order INTEGER NOT NULL DEFAULT 0,
    planned_entry TEXT,
    planned_stop TEXT,
    planned_target TEXT,
    thesis TEXT,
    invalidation_condition TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
) STRICT;

CREATE TABLE IF NOT EXISTS instrument_observation (
    observation_id TEXT PRIMARY KEY,
    instrument_id INTEGER NOT NULL CHECK (instrument_id > 0),
    ticker TEXT NOT NULL,
    observation_ts TEXT NOT NULL,
    basis_close_date TEXT NOT NULL,
    earliest_executable_date TEXT NOT NULL,
    source_view TEXT NOT NULL,
    thesis TEXT,
    invalidation_condition TEXT
) STRICT;

CREATE TABLE IF NOT EXISTS calendar_custom_event (
    event_id TEXT PRIMARY KEY,
    event_date TEXT NOT NULL,
    title TEXT NOT NULL,
    category TEXT NOT NULL,
    instrument_id INTEGER CHECK (instrument_id IS NULL OR instrument_id > 0),
    ticker TEXT,
    notes TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
) STRICT;

CREATE INDEX IF NOT EXISTS idx_watchlist_item_sort
    ON watchlist_item(sort_order ASC, instrument_id ASC);
CREATE INDEX IF NOT EXISTS idx_instrument_observation_inst_ts
    ON instrument_observation(instrument_id, observation_ts DESC);
CREATE INDEX IF NOT EXISTS idx_calendar_custom_event_date
    ON calendar_custom_event(event_date ASC, event_id ASC);
"""

SIGNAL_VETOES_DDL: Final[str] = """
CREATE TABLE IF NOT EXISTS signal_veto (
    veto_id TEXT PRIMARY KEY,
    signal_id TEXT NOT NULL,
    strategy_id TEXT NOT NULL,
    signal_date TEXT NOT NULL,
    instrument_id INTEGER NOT NULL CHECK (instrument_id > 0),
    ticker TEXT NOT NULL,
    direction TEXT NOT NULL CHECK (direction IN ('buy', 'sell')),
    signal_weight REAL NOT NULL CHECK (signal_weight >= 0.0),
    reference_price TEXT NOT NULL CHECK (CAST(reference_price AS REAL) > 0.0),
    veto_reason_code TEXT NOT NULL,
    veto_tags_json TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(veto_tags_json)),
    note TEXT,
    account_id TEXT,
    created_at TEXT NOT NULL,
    UNIQUE (signal_id, instrument_id)
) STRICT;

CREATE INDEX IF NOT EXISTS idx_signal_veto_date
    ON signal_veto(signal_date DESC, strategy_id);
"""

EXECUTION_DDL: Final[str] = (
    EXECUTION_AUDIT_DDL
    + REPAIR_WORKFLOW_DDL
    + LEDGER_DDL
    + PAPER_SESSION_DDL
    + SIGNAL_EXECUTION_PLANS_DDL
    + MARKET_WORKSPACE_DDL
    + SIGNAL_VETOES_DDL
)

_LEDGER_EVENT_REBUILD_DDL: Final[str] = """
CREATE TABLE _ledger_event_z4_rebuild (
    event_seq INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id TEXT NOT NULL UNIQUE,
    account_id TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    event_hash TEXT NOT NULL,
    payload_json TEXT NOT NULL CHECK (json_valid(payload_json)),
    trade_date TEXT GENERATED ALWAYS AS (
        json_extract(payload_json, '$.trade_date')
    ) STORED,
    event_type TEXT GENERATED ALWAYS AS (
        json_extract(payload_json, '$.event_type')
    ) STORED,
    instrument_id INTEGER GENERATED ALWAYS AS (
        json_extract(payload_json, '$.instrument_id')
    ) STORED,
    ticker TEXT GENERATED ALWAYS AS (
        COALESCE(
            json_extract(payload_json, '$.ticker'),
            json_extract(payload_json, '$.ts_code')
        )
    ) STORED,
    FOREIGN KEY (account_id) REFERENCES ledger_account(account_id),
    UNIQUE (account_id, idempotency_key)
) STRICT;
"""


def ensure_ledger_event_ticker_generated_column(conn: sqlite3.Connection) -> bool:
    """Upgrade pre-Z4 v8 ``ledger_event`` generated ``ticker`` column in place."""
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'ledger_event'"
    ).fetchone()
    if row is None or "$.ticker" in str(row[0]):
        return False
    prev_seq_row = conn.execute(
        "SELECT seq FROM sqlite_sequence WHERE name = 'ledger_event'"
    ).fetchone()
    conn.execute("PRAGMA foreign_keys = OFF")
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.executescript(_LEDGER_EVENT_REBUILD_DDL)
            conn.execute(
                """
                INSERT INTO _ledger_event_z4_rebuild (
                    event_seq, event_id, account_id, idempotency_key,
                    event_hash, payload_json
                )
                SELECT
                    event_seq, event_id, account_id, idempotency_key,
                    event_hash, payload_json
                FROM ledger_event
                ORDER BY event_seq ASC
                """
            )
            conn.execute("DROP TABLE ledger_event")
            conn.execute("ALTER TABLE _ledger_event_z4_rebuild RENAME TO ledger_event")
            if prev_seq_row is not None and prev_seq_row[0] is not None:
                conn.execute(
                    """
                    UPDATE sqlite_sequence
                    SET seq = MAX(seq, ?)
                    WHERE name = 'ledger_event'
                    """,
                    (int(prev_seq_row[0]),),
                )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_ledger_event_account_seq "
                "ON ledger_event(account_id, event_seq)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_ledger_event_account_trade_date "
                "ON ledger_event(account_id, trade_date, event_seq)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_ledger_event_account_instrument "
                "ON ledger_event(account_id, instrument_id, trade_date)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_ledger_event_account_type "
                "ON ledger_event(account_id, event_type, trade_date)"
            )
            fk_issues = conn.execute(
                "PRAGMA foreign_key_check(ledger_event)"
            ).fetchall()
            if fk_issues:
                msg = f"ledger_event foreign_key_check failed: {fk_issues}"
                raise sqlite3.IntegrityError(msg)
            conn.commit()
        except Exception:
            if conn.in_transaction:
                conn.rollback()
            raise
    finally:
        conn.execute("PRAGMA foreign_keys = ON")
    return True
