"""Centralized canonical v6 STRICT DDL fragments for execution workstation tables."""

from __future__ import annotations

from typing import Final

__all__ = [
    "EXECUTION_AUDIT_DDL",
    "EXECUTION_V6_DDL",
    "LEDGER_DDL",
    "MARKET_WORKSPACE_DDL",
    "PAPER_SESSION_DDL",
    "REPAIR_WORKFLOW_DDL",
    "RESEARCH_WORKSPACE_DDL",
    "SIGNAL_EXECUTION_PLANS_DDL",
    "SIGNAL_VETOES_DDL",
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
CREATE TABLE IF NOT EXISTS reconciliation_repair_actions (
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

CREATE INDEX IF NOT EXISTS idx_reconciliation_repair_actions_report
    ON reconciliation_repair_actions(report_id, action_index);
CREATE INDEX IF NOT EXISTS idx_reconciliation_repair_actions_status
    ON reconciliation_repair_actions(status, trade_date);
CREATE INDEX IF NOT EXISTS idx_reconciliation_repair_actions_fill_mutation_claim
    ON reconciliation_repair_actions(
        action_type, status, account_id, trade_date, fill_id
    );
"""

LEDGER_DDL: Final[str] = """
CREATE TABLE IF NOT EXISTS ledger_accounts (
    account_id TEXT PRIMARY KEY,
    account_kind TEXT NOT NULL,
    account_name TEXT NOT NULL,
    opened_at TEXT NOT NULL,
    currency TEXT NOT NULL
) STRICT;

CREATE TABLE IF NOT EXISTS ledger_events (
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
        json_extract(payload_json, '$.ts_code')
    ) STORED,
    FOREIGN KEY (account_id) REFERENCES ledger_accounts(account_id),
    UNIQUE (account_id, idempotency_key)
) STRICT;

CREATE INDEX IF NOT EXISTS idx_ledger_events_account_seq
    ON ledger_events(account_id, event_seq);
CREATE INDEX IF NOT EXISTS idx_ledger_events_account_trade_date
    ON ledger_events(account_id, trade_date, event_seq);
CREATE INDEX IF NOT EXISTS idx_ledger_events_account_instrument
    ON ledger_events(account_id, instrument_id, trade_date);
CREATE INDEX IF NOT EXISTS idx_ledger_events_account_type
    ON ledger_events(account_id, event_type, trade_date);
"""

PAPER_SESSION_DDL: Final[str] = """
CREATE TABLE IF NOT EXISTS paper_sessions (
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

CREATE TABLE IF NOT EXISTS paper_session_mutations (
    session_id TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    action TEXT NOT NULL,
    request_hash TEXT NOT NULL,
    payload_json TEXT NOT NULL CHECK (json_valid(payload_json)),
    PRIMARY KEY (session_id, idempotency_key),
    FOREIGN KEY (session_id) REFERENCES paper_sessions(session_id)
) STRICT;

CREATE TABLE IF NOT EXISTS paper_executions (
    execution_seq INTEGER PRIMARY KEY AUTOINCREMENT,
    execution_id TEXT NOT NULL UNIQUE,
    session_id TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    request_hash TEXT NOT NULL,
    ledger_event_id TEXT,
    payload_json TEXT NOT NULL CHECK (json_valid(payload_json)),
    UNIQUE (session_id, idempotency_key),
    FOREIGN KEY (session_id) REFERENCES paper_sessions(session_id)
) STRICT;

CREATE TABLE IF NOT EXISTS paper_reconciliations (
    reconciliation_seq INTEGER PRIMARY KEY AUTOINCREMENT,
    reconciliation_id TEXT NOT NULL UNIQUE,
    session_id TEXT NOT NULL,
    payload_json TEXT NOT NULL CHECK (json_valid(payload_json)),
    FOREIGN KEY (session_id) REFERENCES paper_sessions(session_id)
) STRICT;

CREATE TABLE IF NOT EXISTS paper_auto_follow_bindings (
    account_id TEXT PRIMARY KEY,
    strategy_id TEXT NOT NULL,
    auto_follow INTEGER NOT NULL DEFAULT 0 CHECK (auto_follow IN (0, 1)),
    price_mode TEXT NOT NULL DEFAULT 'next_open'
        CHECK (price_mode IN ('next_open', 'next_vwap')),
    slippage_bps REAL NOT NULL DEFAULT 2.0,
    updated_at TEXT NOT NULL
) STRICT;

CREATE INDEX IF NOT EXISTS idx_paper_sessions_account_date
    ON paper_sessions(account_id, trade_date, session_id);
CREATE INDEX IF NOT EXISTS idx_paper_sessions_strategy_status
    ON paper_sessions(strategy_id, status, trade_date);
CREATE INDEX IF NOT EXISTS idx_paper_executions_session_seq
    ON paper_executions(session_id, execution_seq);
CREATE INDEX IF NOT EXISTS idx_paper_auto_follow_strategy
    ON paper_auto_follow_bindings(strategy_id, auto_follow);
"""

SIGNAL_EXECUTION_PLANS_DDL: Final[str] = """
CREATE TABLE IF NOT EXISTS signal_execution_plans (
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

CREATE TABLE IF NOT EXISTS signal_plan_fill_legs (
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
    FOREIGN KEY (plan_id) REFERENCES signal_execution_plans(plan_id),
    UNIQUE (plan_id, leg_seq)
) STRICT;

CREATE TABLE IF NOT EXISTS order_draft_batches (
    batch_id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL,
    signal_date TEXT NOT NULL,
    items_json TEXT NOT NULL CHECK (json_valid(items_json)),
    cash_summary_json TEXT NOT NULL CHECK (json_valid(cash_summary_json)),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
) STRICT;

CREATE INDEX IF NOT EXISTS idx_signal_execution_plans_account_date
    ON signal_execution_plans(account_id, signal_date);
CREATE INDEX IF NOT EXISTS idx_signal_execution_plans_instrument_date
    ON signal_execution_plans(instrument_id, signal_date);
CREATE INDEX IF NOT EXISTS idx_signal_plan_fill_legs_plan_seq
    ON signal_plan_fill_legs(plan_id, leg_seq);
CREATE INDEX IF NOT EXISTS idx_order_draft_batches_account_date
    ON order_draft_batches(account_id, signal_date, updated_at DESC);
"""

MARKET_WORKSPACE_DDL: Final[str] = """
CREATE TABLE IF NOT EXISTS watchlist_items (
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

CREATE TABLE IF NOT EXISTS instrument_observations (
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

CREATE TABLE IF NOT EXISTS calendar_custom_events (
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

CREATE INDEX IF NOT EXISTS idx_watchlist_items_sort
    ON watchlist_items(sort_order ASC, instrument_id ASC);
CREATE INDEX IF NOT EXISTS idx_instrument_observations_inst_ts
    ON instrument_observations(instrument_id, observation_ts DESC);
CREATE INDEX IF NOT EXISTS idx_calendar_custom_events_date
    ON calendar_custom_events(event_date ASC, event_id ASC);
"""

RESEARCH_WORKSPACE_DDL: Final[str] = """
CREATE TABLE IF NOT EXISTS research_study_drafts (
    study_id TEXT PRIMARY KEY,
    preset_key TEXT NOT NULL,
    formula TEXT NOT NULL,
    universe_scope TEXT NOT NULL,
    date_start TEXT NOT NULL,
    date_end TEXT NOT NULL,
    cost_bps REAL NOT NULL,
    question_type TEXT NOT NULL CHECK (
        question_type IN (
            'crash_breadth', 'holding_inversion', 'concentration', 'custom'
        )
    ),
    regime_highlight TEXT,
    validation_scope TEXT NOT NULL CHECK (
        validation_scope IN (
            'all_crash_3of3', 'failed_only_2of3', 'inversion_pair', 'full'
        )
    ),
    ablated_months_json TEXT NOT NULL DEFAULT '[]'
        CHECK (json_valid(ablated_months_json)),
    observation_months_json TEXT NOT NULL DEFAULT '[]'
        CHECK (json_valid(observation_months_json)),
    active_month TEXT,
    trial_max_weight REAL,
    checked_at TEXT,
    origin_snapshot_json TEXT NOT NULL DEFAULT '{}'
        CHECK (json_valid(origin_snapshot_json)),
    updated_at TEXT NOT NULL
) STRICT;

CREATE TABLE IF NOT EXISTS falsified_hypotheses (
    hypothesis_id TEXT PRIMARY KEY,
    formula TEXT NOT NULL,
    universe_scope TEXT NOT NULL,
    evidence_summary TEXT NOT NULL,
    archived_date TEXT NOT NULL,
    created_at TEXT NOT NULL
) STRICT;

CREATE TABLE IF NOT EXISTS saved_comparison_evidence (
    evidence_id TEXT PRIMARY KEY,
    baseline_run_id TEXT NOT NULL,
    variant_run_id TEXT NOT NULL,
    active_tab TEXT NOT NULL,
    cursor_date TEXT,
    zoom_start TEXT,
    zoom_end TEXT,
    snapshot_readings_json TEXT NOT NULL DEFAULT '{}'
        CHECK (json_valid(snapshot_readings_json)),
    user_judgment TEXT,
    created_at TEXT NOT NULL
) STRICT;

CREATE TABLE IF NOT EXISTS private_research_notes (
    note_id TEXT PRIMARY KEY,
    snapshot_as_of_date TEXT NOT NULL,
    subject_type TEXT NOT NULL,
    subject_id TEXT NOT NULL,
    content TEXT NOT NULL,
    updated_at TEXT NOT NULL
) STRICT;

CREATE TABLE IF NOT EXISTS blind_replay_sessions (
    session_id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL,
    trade_ref TEXT NOT NULL,
    instrument_id INTEGER NOT NULL CHECK (instrument_id > 0),
    ticker TEXT NOT NULL,
    entry_bar_index INTEGER NOT NULL CHECK (entry_bar_index >= 0),
    replay_seen_watermark INTEGER NOT NULL CHECK (replay_seen_watermark >= 0),
    step_drafts_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(step_drafts_json)),
    locked_decision_json TEXT
        CHECK (locked_decision_json IS NULL OR json_valid(locked_decision_json)),
    judgment_caliber TEXT CHECK (
        judgment_caliber IS NULL
        OR judgment_caliber IN ('first_observation', 'rewind_review', 'retry_practice')
    ),
    revealed_outcome_json TEXT
        CHECK (revealed_outcome_json IS NULL OR json_valid(revealed_outcome_json)),
    bars_snapshot_json TEXT NOT NULL DEFAULT '[]'
        CHECK (json_valid(bars_snapshot_json)),
    attempt_number INTEGER NOT NULL DEFAULT 1 CHECK (attempt_number >= 1),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
) STRICT;

CREATE INDEX IF NOT EXISTS idx_research_study_drafts_preset_updated
    ON research_study_drafts(preset_key, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_falsified_hypotheses_archived
    ON falsified_hypotheses(archived_date DESC, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_saved_comparison_evidence_runs
    ON saved_comparison_evidence(baseline_run_id, variant_run_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_private_research_notes_snapshot
    ON private_research_notes(snapshot_as_of_date DESC, subject_type, subject_id);
CREATE INDEX IF NOT EXISTS idx_blind_replay_sessions_account
    ON blind_replay_sessions(account_id, updated_at DESC);
"""

SIGNAL_VETOES_DDL: Final[str] = """
CREATE TABLE IF NOT EXISTS signal_vetoes (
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

CREATE INDEX IF NOT EXISTS idx_signal_vetoes_date
    ON signal_vetoes(signal_date DESC, strategy_id);
"""

EXECUTION_V6_DDL: Final[str] = (
    EXECUTION_AUDIT_DDL
    + REPAIR_WORKFLOW_DDL
    + LEDGER_DDL
    + PAPER_SESSION_DDL
    + SIGNAL_EXECUTION_PLANS_DDL
    + MARKET_WORKSPACE_DDL
    + RESEARCH_WORKSPACE_DDL
    + SIGNAL_VETOES_DDL
)
