-- Ditto Phase G5C / local-221 Workstation RPO=0 SQLite Migration v7
-- Upgrades workstation.sqlite from v6 (42 plural + 9 singular STRICT tables)
-- to v7 (51 ISO/IEC 11179-5 singular STRICT tables):
--   1. Renames all 42 plural tables to canonical singular snake_case names
--      while preserving 100% of rows, AUTOINCREMENT sequences, CHECK constraints,
--      GENERATED STORED columns, and FOREIGN KEY relationships.
--   2. Converts 7 compact composite/short-key tables to STRICT, WITHOUT ROWID:
--      paper_auto_follow_binding, strategy_portfolio_member,
--      universe_constituent, universe_constituent_prior_metadata,
--      universe_rebalance, alert_preference, workstation_maintenance_marker.
--   3. Removes redundant index idx_universe_rebalances_date (identical to PK).
--   4. Adds 3 missing FK leading child indexes:
--      - idx_paper_reconciliation_session_seq
--      - idx_research_dataset_spec_spine
--      - idx_research_dataset_snapshot_spine_snapshot
--   5. Adds 3 hot-path Partial Indexes:
--      - idx_strategy_spec_active (WHERE state = 'active')
--      - idx_backtest_run_inflight (WHERE status IN ('pending', 'running'))
--      - idx_reconciliation_repair_pending (WHERE status = 'pending')

-- ============ 1. Create 42 Singular Tables & Rebuild Prior Metadata ============

-- ---- Execution & Ledger ----

CREATE TABLE reconciliation_repair_action (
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

INSERT INTO reconciliation_repair_action (
    action_id, report_id, account_id, trade_date, action_index,
    action_type, mismatch_type, status, order_id, fill_id,
    client_order_id, broker_order_id, priority, requires_manual_review,
    reason, reviewer, review_reason, reviewed_at, executor, claimed_at,
    execution_result, executed_at, created_at
)
SELECT
    action_id, report_id, account_id, trade_date, action_index,
    action_type, mismatch_type, status, order_id, fill_id,
    client_order_id, broker_order_id, priority, requires_manual_review,
    reason, reviewer, review_reason, reviewed_at, executor, claimed_at,
    execution_result, executed_at, created_at
FROM reconciliation_repair_actions;

CREATE TABLE ledger_account (
    account_id TEXT PRIMARY KEY,
    account_kind TEXT NOT NULL,
    account_name TEXT NOT NULL,
    opened_at TEXT NOT NULL,
    currency TEXT NOT NULL
) STRICT;

INSERT INTO ledger_account (
    account_id, account_kind, account_name, opened_at, currency
)
SELECT
    account_id, account_kind, account_name, opened_at, currency
FROM ledger_accounts;

CREATE TABLE ledger_event (
    event_seq INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id TEXT NOT NULL UNIQUE,
    account_id TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    event_hash TEXT NOT NULL,
    payload_json TEXT NOT NULL CHECK (json_valid(payload_json)),
    trade_date TEXT GENERATED ALWAYS AS (json_extract(payload_json, '$.trade_date')) STORED,
    event_type TEXT GENERATED ALWAYS AS (json_extract(payload_json, '$.event_type')) STORED,
    instrument_id INTEGER GENERATED ALWAYS AS (json_extract(payload_json, '$.instrument_id')) STORED,
    ticker TEXT GENERATED ALWAYS AS (json_extract(payload_json, '$.ts_code')) STORED,
    FOREIGN KEY (account_id) REFERENCES ledger_account(account_id),
    UNIQUE (account_id, idempotency_key)
) STRICT;

INSERT INTO ledger_event (
    event_seq, event_id, account_id, idempotency_key, event_hash, payload_json
)
SELECT
    event_seq, event_id, account_id, idempotency_key, event_hash, payload_json
FROM ledger_events;

CREATE TABLE paper_session (
    session_id TEXT PRIMARY KEY,
    revision INTEGER NOT NULL,
    payload_json TEXT NOT NULL CHECK (json_valid(payload_json)),
    account_id TEXT GENERATED ALWAYS AS (json_extract(payload_json, '$.account_id')) STORED,
    strategy_id TEXT GENERATED ALWAYS AS (json_extract(payload_json, '$.strategy_id')) STORED,
    trade_date TEXT GENERATED ALWAYS AS (json_extract(payload_json, '$.trade_date')) STORED,
    status TEXT GENERATED ALWAYS AS (json_extract(payload_json, '$.status')) STORED
) STRICT;

INSERT INTO paper_session (session_id, revision, payload_json)
SELECT session_id, revision, payload_json
FROM paper_sessions;

CREATE TABLE paper_session_mutation (
    session_id TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    action TEXT NOT NULL,
    request_hash TEXT NOT NULL,
    payload_json TEXT NOT NULL CHECK (json_valid(payload_json)),
    PRIMARY KEY (session_id, idempotency_key),
    FOREIGN KEY (session_id) REFERENCES paper_session(session_id)
) STRICT;

INSERT INTO paper_session_mutation (
    session_id, idempotency_key, action, request_hash, payload_json
)
SELECT
    session_id, idempotency_key, action, request_hash, payload_json
FROM paper_session_mutations;

CREATE TABLE paper_execution (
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

INSERT INTO paper_execution (
    execution_seq, execution_id, session_id, idempotency_key,
    request_hash, ledger_event_id, payload_json
)
SELECT
    execution_seq, execution_id, session_id, idempotency_key,
    request_hash, ledger_event_id, payload_json
FROM paper_executions;

CREATE TABLE paper_reconciliation (
    reconciliation_seq INTEGER PRIMARY KEY AUTOINCREMENT,
    reconciliation_id TEXT NOT NULL UNIQUE,
    session_id TEXT NOT NULL,
    payload_json TEXT NOT NULL CHECK (json_valid(payload_json)),
    FOREIGN KEY (session_id) REFERENCES paper_session(session_id)
) STRICT;

INSERT INTO paper_reconciliation (
    reconciliation_seq, reconciliation_id, session_id, payload_json
)
SELECT
    reconciliation_seq, reconciliation_id, session_id, payload_json
FROM paper_reconciliations;

CREATE TABLE paper_auto_follow_binding (
    account_id TEXT PRIMARY KEY,
    strategy_id TEXT NOT NULL,
    auto_follow INTEGER NOT NULL DEFAULT 0 CHECK (auto_follow IN (0, 1)),
    price_mode TEXT NOT NULL DEFAULT 'next_open'
        CHECK (price_mode IN ('next_open', 'next_vwap')),
    slippage_bps REAL NOT NULL DEFAULT 2.0,
    updated_at TEXT NOT NULL
) STRICT, WITHOUT ROWID;

INSERT INTO paper_auto_follow_binding (
    account_id, strategy_id, auto_follow, price_mode, slippage_bps, updated_at
)
SELECT
    account_id, strategy_id, auto_follow, price_mode, slippage_bps, updated_at
FROM paper_auto_follow_bindings;

CREATE TABLE signal_execution_plan (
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

INSERT INTO signal_execution_plan (
    plan_id, account_id, signal_date, basis_close_date, earliest_executable_date,
    instrument_id, ticker, side, planned_shares, plan_price, stop_price,
    target_price, risk_1r, plan_version, status, confirmed_pending_json,
    created_at, updated_at
)
SELECT
    plan_id, account_id, signal_date, basis_close_date, earliest_executable_date,
    instrument_id, ticker, side, planned_shares, plan_price, stop_price,
    target_price, risk_1r, plan_version, status, confirmed_pending_json,
    created_at, updated_at
FROM signal_execution_plans;

CREATE TABLE signal_plan_fill_leg (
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

INSERT INTO signal_plan_fill_leg (
    leg_id, plan_id, leg_seq, manual_entry_id, shares, price,
    executed_at, status, reversal_entry_id, created_at
)
SELECT
    leg_id, plan_id, leg_seq, manual_entry_id, shares, price,
    executed_at, status, reversal_entry_id, created_at
FROM signal_plan_fill_legs;

CREATE TABLE order_draft_batch (
    batch_id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL,
    signal_date TEXT NOT NULL,
    items_json TEXT NOT NULL CHECK (json_valid(items_json)),
    cash_summary_json TEXT NOT NULL CHECK (json_valid(cash_summary_json)),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
) STRICT;

INSERT INTO order_draft_batch (
    batch_id, account_id, signal_date, items_json, cash_summary_json,
    created_at, updated_at
)
SELECT
    batch_id, account_id, signal_date, items_json, cash_summary_json,
    created_at, updated_at
FROM order_draft_batches;

CREATE TABLE signal_veto (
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

INSERT INTO signal_veto (
    veto_id, signal_id, strategy_id, signal_date, instrument_id, ticker,
    direction, signal_weight, reference_price, veto_reason_code,
    veto_tags_json, note, account_id, created_at
)
SELECT
    veto_id, signal_id, strategy_id, signal_date, instrument_id, ticker,
    direction, signal_weight, reference_price, veto_reason_code,
    veto_tags_json, note, account_id, created_at
FROM signal_vetoes;

-- ---- User Market & Research Workspaces ----

CREATE TABLE watchlist_item (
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

INSERT INTO watchlist_item (
    instrument_id, ticker, sort_order, planned_entry, planned_stop,
    planned_target, thesis, invalidation_condition, created_at, updated_at
)
SELECT
    instrument_id, ticker, sort_order, planned_entry, planned_stop,
    planned_target, thesis, invalidation_condition, created_at, updated_at
FROM watchlist_items;

CREATE TABLE instrument_observation (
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

INSERT INTO instrument_observation (
    observation_id, instrument_id, ticker, observation_ts,
    basis_close_date, earliest_executable_date, source_view,
    thesis, invalidation_condition
)
SELECT
    observation_id, instrument_id, ticker, observation_ts,
    basis_close_date, earliest_executable_date, source_view,
    thesis, invalidation_condition
FROM instrument_observations;

CREATE TABLE calendar_custom_event (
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

INSERT INTO calendar_custom_event (
    event_id, event_date, title, category, instrument_id, ticker,
    notes, created_at, updated_at
)
SELECT
    event_id, event_date, title, category, instrument_id, ticker,
    notes, created_at, updated_at
FROM calendar_custom_events;

CREATE TABLE research_study_draft (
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

INSERT INTO research_study_draft (
    study_id, preset_key, formula, universe_scope, date_start, date_end,
    cost_bps, question_type, regime_highlight, validation_scope,
    ablated_months_json, observation_months_json, active_month,
    trial_max_weight, checked_at, origin_snapshot_json, updated_at
)
SELECT
    study_id, preset_key, formula, universe_scope, date_start, date_end,
    cost_bps, question_type, regime_highlight, validation_scope,
    ablated_months_json, observation_months_json, active_month,
    trial_max_weight, checked_at, origin_snapshot_json, updated_at
FROM research_study_drafts;

CREATE TABLE falsified_hypothesis (
    hypothesis_id TEXT PRIMARY KEY,
    formula TEXT NOT NULL,
    universe_scope TEXT NOT NULL,
    evidence_summary TEXT NOT NULL,
    archived_date TEXT NOT NULL,
    created_at TEXT NOT NULL
) STRICT;

INSERT INTO falsified_hypothesis (
    hypothesis_id, formula, universe_scope, evidence_summary,
    archived_date, created_at
)
SELECT
    hypothesis_id, formula, universe_scope, evidence_summary,
    archived_date, created_at
FROM falsified_hypotheses;

CREATE TABLE private_research_note (
    note_id TEXT PRIMARY KEY,
    snapshot_as_of_date TEXT NOT NULL,
    subject_type TEXT NOT NULL,
    subject_id TEXT NOT NULL,
    content TEXT NOT NULL,
    updated_at TEXT NOT NULL
) STRICT;

INSERT INTO private_research_note (
    note_id, snapshot_as_of_date, subject_type, subject_id, content, updated_at
)
SELECT
    note_id, snapshot_as_of_date, subject_type, subject_id, content, updated_at
FROM private_research_notes;

CREATE TABLE blind_replay_session (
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
    bars_snapshot_json TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(bars_snapshot_json)),
    attempt_number INTEGER NOT NULL DEFAULT 1 CHECK (attempt_number >= 1),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
) STRICT;

INSERT INTO blind_replay_session (
    session_id, account_id, trade_ref, instrument_id, ticker,
    entry_bar_index, replay_seen_watermark, step_drafts_json,
    locked_decision_json, judgment_caliber, revealed_outcome_json,
    bars_snapshot_json, attempt_number, created_at, updated_at
)
SELECT
    session_id, account_id, trade_ref, instrument_id, ticker,
    entry_bar_index, replay_seen_watermark, step_drafts_json,
    locked_decision_json, judgment_caliber, revealed_outcome_json,
    bars_snapshot_json, attempt_number, created_at, updated_at
FROM blind_replay_sessions;

-- ---- Strategy, Screener, Signals, Portfolios & Backtest Runs ----

CREATE TABLE strategy_spec (
    strategy_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('draft', 'active', 'archived')),
    spec_hash TEXT NOT NULL,
    auto_follow_paper INTEGER NOT NULL DEFAULT 0 CHECK (auto_follow_paper IN (0, 1)),
    paper_price_mode TEXT NOT NULL DEFAULT 'next_open',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    payload_json TEXT NOT NULL CHECK (json_valid(payload_json)),
    PRIMARY KEY (strategy_id, version)
) STRICT;

INSERT INTO strategy_spec (
    strategy_id, version, state, spec_hash, auto_follow_paper,
    paper_price_mode, created_at, updated_at, payload_json
)
SELECT
    strategy_id, version, state, spec_hash, auto_follow_paper,
    paper_price_mode, created_at, updated_at, payload_json
FROM strategy_specs;

CREATE TABLE eod_signal_package (
    package_id TEXT PRIMARY KEY,
    strategy_id TEXT NOT NULL,
    strategy_version INTEGER NOT NULL,
    signal_date TEXT NOT NULL,
    intended_trade_date TEXT NOT NULL,
    spec_hash TEXT NOT NULL,
    created_at TEXT NOT NULL,
    payload_json TEXT NOT NULL CHECK (json_valid(payload_json)),
    UNIQUE (strategy_id, strategy_version, signal_date)
) STRICT;

INSERT INTO eod_signal_package (
    package_id, strategy_id, strategy_version, signal_date,
    intended_trade_date, spec_hash, created_at, payload_json
)
SELECT
    package_id, strategy_id, strategy_version, signal_date,
    intended_trade_date, spec_hash, created_at, payload_json
FROM eod_signal_packages;

CREATE TABLE strategy_portfolio (
    portfolio_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    weighting_mode TEXT NOT NULL
        CHECK (weighting_mode IN ('fixed', 'inverse_vol', 'risk_parity')),
    rebalance_sync_mode TEXT NOT NULL DEFAULT 'unified'
        CHECK (rebalance_sync_mode IN ('unified', 'independent')),
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'paused', 'archived')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
) STRICT;

INSERT INTO strategy_portfolio (
    portfolio_id, name, weighting_mode, rebalance_sync_mode, status,
    created_at, updated_at
)
SELECT
    portfolio_id, name, weighting_mode, rebalance_sync_mode, status,
    created_at, updated_at
FROM strategy_portfolios;

CREATE TABLE strategy_portfolio_member (
    portfolio_id TEXT NOT NULL,
    strategy_id TEXT NOT NULL,
    fixed_weight REAL,
    enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    PRIMARY KEY (portfolio_id, strategy_id),
    FOREIGN KEY (portfolio_id)
        REFERENCES strategy_portfolio(portfolio_id) ON DELETE CASCADE
) STRICT, WITHOUT ROWID;

INSERT INTO strategy_portfolio_member (
    portfolio_id, strategy_id, fixed_weight, enabled
)
SELECT
    portfolio_id, strategy_id, fixed_weight, enabled
FROM strategy_portfolio_members;

CREATE TABLE screener_watched_filter (
    screener_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    spec_hash TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    updated_at TEXT NOT NULL,
    payload_json TEXT NOT NULL CHECK (json_valid(payload_json))
) STRICT;

INSERT INTO screener_watched_filter (
    screener_id, name, spec_hash, enabled, updated_at, payload_json
)
SELECT
    screener_id, name, spec_hash, enabled, updated_at, payload_json
FROM screener_watched_filters;

CREATE TABLE screener_saved_run (
    run_id TEXT PRIMARY KEY,
    screener_id TEXT NOT NULL,
    spec_hash TEXT NOT NULL,
    trade_date TEXT NOT NULL,
    as_of_phase TEXT NOT NULL CHECK (as_of_phase IN ('PRE_OPEN', 'POST_CLOSE')),
    created_at TEXT NOT NULL,
    payload_json TEXT NOT NULL CHECK (json_valid(payload_json)),
    UNIQUE (screener_id, spec_hash, trade_date, as_of_phase)
) STRICT;

INSERT INTO screener_saved_run (
    run_id, screener_id, spec_hash, trade_date, as_of_phase,
    created_at, payload_json
)
SELECT
    run_id, screener_id, spec_hash, trade_date, as_of_phase,
    created_at, payload_json
FROM screener_saved_runs;

CREATE TABLE backtest_run (
    run_id TEXT PRIMARY KEY,
    strategy_id TEXT NOT NULL,
    strategy_version INTEGER,
    mode TEXT NOT NULL DEFAULT 'backtest',
    status TEXT NOT NULL DEFAULT 'pending',
    started_at TEXT,
    completed_at TEXT,
    error_message TEXT,
    parent_run_id TEXT,
    progress_pct REAL NOT NULL DEFAULT 0.0,
    current_step TEXT,
    completed_days INTEGER NOT NULL DEFAULT 0,
    total_days INTEGER NOT NULL DEFAULT 0,
    config_json TEXT CHECK (config_json IS NULL OR json_valid(config_json))
) STRICT;

INSERT INTO backtest_run (
    run_id, strategy_id, strategy_version, mode, status,
    started_at, completed_at, error_message, parent_run_id,
    progress_pct, current_step, completed_days, total_days, config_json
)
SELECT
    run_id, strategy_id, strategy_version, mode, status,
    started_at, completed_at, error_message, parent_run_id,
    progress_pct, current_step, completed_days, total_days, config_json
FROM backtest_runs;

CREATE TABLE backtest_run_checkpoint (
    run_id TEXT PRIMARY KEY,
    strategy_id TEXT NOT NULL,
    strategy_version INTEGER,
    mode TEXT NOT NULL DEFAULT 'backtest',
    completed_trade_date TEXT NOT NULL,
    resume_from TEXT,
    completed_days INTEGER NOT NULL DEFAULT 0,
    total_days INTEGER NOT NULL DEFAULT 0,
    nav REAL NOT NULL DEFAULT 0.0,
    order_count INTEGER NOT NULL DEFAULT 0,
    fill_count INTEGER NOT NULL DEFAULT 0,
    account_state_json TEXT
        CHECK (account_state_json IS NULL OR json_valid(account_state_json)),
    account_state_hash TEXT,
    settlement_state_json TEXT
        CHECK (settlement_state_json IS NULL OR json_valid(settlement_state_json)),
    settlement_state_hash TEXT,
    runtime_state_json TEXT
        CHECK (runtime_state_json IS NULL OR json_valid(runtime_state_json)),
    runtime_state_hash TEXT,
    updated_at TEXT
) STRICT;

INSERT INTO backtest_run_checkpoint (
    run_id, strategy_id, strategy_version, mode, completed_trade_date,
    resume_from, completed_days, total_days, nav, order_count, fill_count,
    account_state_json, account_state_hash, settlement_state_json,
    settlement_state_hash, runtime_state_json, runtime_state_hash, updated_at
)
SELECT
    run_id, strategy_id, strategy_version, mode, completed_trade_date,
    resume_from, completed_days, total_days, nav, order_count, fill_count,
    account_state_json, account_state_hash, settlement_state_json,
    settlement_state_hash, runtime_state_json, runtime_state_hash, updated_at
FROM backtest_run_checkpoints;

CREATE TABLE backtest_artifact (
    artifact_id TEXT PRIMARY KEY,
    strategy_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    artifact_type TEXT NOT NULL,
    file_path TEXT,
    metadata TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(metadata)),
    status TEXT NOT NULL DEFAULT 'active',
    created_at TEXT NOT NULL
) STRICT;

INSERT INTO backtest_artifact (
    artifact_id, strategy_id, run_id, artifact_type,
    file_path, metadata, status, created_at
)
SELECT
    artifact_id, strategy_id, run_id, artifact_type,
    file_path, metadata, status, created_at
FROM backtest_artifacts;

-- ---- User Factors & External Alpha ----

CREATE TABLE custom_factor (
    factor_id TEXT PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    expression TEXT NOT NULL,
    asset_class TEXT NOT NULL DEFAULT 'stock' CHECK (asset_class IN ('stock', 'etf')),
    category TEXT NOT NULL DEFAULT 'custom',
    description TEXT,
    tags_json TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(tags_json)),
    last_ic REAL,
    last_icir REAL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
) STRICT;

INSERT INTO custom_factor (
    factor_id, name, expression, asset_class, category, description,
    tags_json, last_ic, last_icir, created_at, updated_at
)
SELECT
    factor_id, name, expression, asset_class, category, description,
    tags_json, last_ic, last_icir, created_at, updated_at
FROM custom_factors;

CREATE TABLE external_alpha_signal (
    signal_name TEXT PRIMARY KEY,
    storage_path TEXT NOT NULL,
    file_format TEXT NOT NULL CHECK (file_format IN ('parquet', 'csv')),
    asset_class TEXT NOT NULL DEFAULT 'stock' CHECK (asset_class IN ('stock', 'etf')),
    description TEXT,
    row_count INTEGER NOT NULL DEFAULT 0 CHECK (row_count >= 0),
    instrument_count INTEGER NOT NULL DEFAULT 0 CHECK (instrument_count >= 0),
    min_trade_date TEXT,
    max_trade_date TEXT,
    has_available_at INTEGER NOT NULL DEFAULT 0 CHECK (has_available_at IN (0, 1)),
    checksum_sha256 TEXT,
    registered_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
) STRICT;

INSERT INTO external_alpha_signal (
    signal_name, storage_path, file_format, asset_class, description,
    row_count, instrument_count, min_trade_date, max_trade_date,
    has_available_at, checksum_sha256, registered_at, updated_at
)
SELECT
    signal_name, storage_path, file_format, asset_class, description,
    row_count, instrument_count, min_trade_date, max_trade_date,
    has_available_at, checksum_sha256, registered_at, updated_at
FROM external_alpha_signals;

-- ---- Universes ----

CREATE TABLE universe (
    universe_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    description TEXT,
    universe_type TEXT NOT NULL,
    source_ref TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT
) STRICT;

INSERT INTO universe (
    universe_id, name, description, universe_type, source_ref,
    created_at, updated_at
)
SELECT
    universe_id, name, description, universe_type, source_ref,
    created_at, updated_at
FROM universes;

CREATE TABLE universe_constituent (
    universe_id TEXT NOT NULL,
    instrument_id INTEGER NOT NULL,
    ticker TEXT,
    effective_from TEXT NOT NULL,
    effective_to TEXT,
    weight REAL DEFAULT 1.0,
    source TEXT,
    source_ticker TEXT,
    created_at TEXT NOT NULL,
    PRIMARY KEY (universe_id, instrument_id, effective_from),
    FOREIGN KEY (universe_id) REFERENCES universe(universe_id)
) STRICT, WITHOUT ROWID;

INSERT INTO universe_constituent (
    universe_id, instrument_id, ticker, effective_from, effective_to,
    weight, source, source_ticker, created_at
)
SELECT
    universe_id, instrument_id, ticker, effective_from, effective_to,
    weight, source, source_ticker, created_at
FROM universe_constituents;

CREATE TABLE universe_membership_observation (
    universe_id TEXT NOT NULL,
    instrument_id INTEGER NOT NULL,
    effective_from TEXT NOT NULL,
    known_at TEXT,
    known_at_source TEXT,
    effective_to_known_at TEXT,
    effective_to_known_at_source TEXT,
    roster_asof TEXT,
    same_day_history TEXT NOT NULL DEFAULT '[]'
        CHECK (json_valid(same_day_history) AND json_type(same_day_history) = 'array'),
    PRIMARY KEY (universe_id, instrument_id, effective_from),
    FOREIGN KEY (universe_id, instrument_id, effective_from)
        REFERENCES universe_constituent(universe_id, instrument_id, effective_from)
        ON DELETE CASCADE,
    CHECK ((known_at IS NULL) = (known_at_source IS NULL)),
    CHECK ((effective_to_known_at IS NULL) = (effective_to_known_at_source IS NULL)),
    CHECK (known_at IS NOT NULL OR effective_to_known_at IS NOT NULL
        OR roster_asof IS NOT NULL)
) STRICT;

INSERT INTO universe_membership_observation (
    universe_id, instrument_id, effective_from, known_at, known_at_source,
    effective_to_known_at, effective_to_known_at_source, roster_asof,
    same_day_history
)
SELECT
    universe_id, instrument_id, effective_from, known_at, known_at_source,
    effective_to_known_at, effective_to_known_at_source, roster_asof,
    same_day_history
FROM universe_membership_observations;

CREATE TABLE universe_constituent_prior_metadata__v7 (
    universe_id TEXT NOT NULL,
    instrument_id INTEGER NOT NULL,
    membership_from TEXT NOT NULL,
    effective_to TEXT NOT NULL,
    weight REAL,
    source TEXT,
    source_ticker TEXT,
    PRIMARY KEY (universe_id, instrument_id, membership_from, effective_to),
    FOREIGN KEY (universe_id, instrument_id, membership_from)
        REFERENCES universe_constituent(universe_id, instrument_id, effective_from)
        ON DELETE CASCADE,
    CHECK (effective_to > membership_from)
) STRICT, WITHOUT ROWID;

INSERT INTO universe_constituent_prior_metadata__v7 (
    universe_id, instrument_id, membership_from, effective_to,
    weight, source, source_ticker
)
SELECT
    universe_id, instrument_id, membership_from, effective_to,
    weight, source, source_ticker
FROM universe_constituent_prior_metadata;

CREATE TABLE universe_rebalance (
    universe_id TEXT NOT NULL,
    rebalance_date TEXT NOT NULL,
    description TEXT,
    PRIMARY KEY (universe_id, rebalance_date),
    FOREIGN KEY (universe_id) REFERENCES universe(universe_id)
) STRICT, WITHOUT ROWID;

INSERT INTO universe_rebalance (universe_id, rebalance_date, description)
SELECT universe_id, rebalance_date, description
FROM universe_rebalances;

-- ---- Personal Review ----

CREATE TABLE next_day_plan (
    plan_id TEXT PRIMARY KEY,
    observation_date TEXT NOT NULL,
    created_at TEXT NOT NULL,
    payload_json TEXT NOT NULL CHECK (json_valid(payload_json))
) STRICT;

INSERT INTO next_day_plan (plan_id, observation_date, created_at, payload_json)
SELECT plan_id, observation_date, created_at, payload_json
FROM next_day_plans;

CREATE TABLE research_judgment (
    judgment_id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    payload_json TEXT NOT NULL CHECK (json_valid(payload_json))
) STRICT;

INSERT INTO research_judgment (judgment_id, created_at, payload_json)
SELECT judgment_id, created_at, payload_json
FROM research_judgments;

CREATE TABLE account_period_review (
    review_id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    payload_json TEXT NOT NULL CHECK (json_valid(payload_json))
) STRICT;

INSERT INTO account_period_review (review_id, created_at, payload_json)
SELECT review_id, created_at, payload_json
FROM account_period_reviews;

-- ---- R4 Risk, Alerts & Maintenance Markers ----

CREATE TABLE risk_event (
    event_id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL,
    sleeve_id TEXT NOT NULL,
    event_sequence INTEGER NOT NULL,
    event_type TEXT NOT NULL,
    payload_json TEXT NOT NULL CHECK (json_valid(payload_json)),
    occurred_at TEXT NOT NULL,
    UNIQUE (account_id, sleeve_id, event_sequence)
) STRICT;

INSERT INTO risk_event (
    event_id, account_id, sleeve_id, event_sequence,
    event_type, payload_json, occurred_at
)
SELECT
    event_id, account_id, sleeve_id, event_sequence,
    event_type, payload_json, occurred_at
FROM risk_events;

CREATE TABLE risk_state_snapshot (
    snapshot_version INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id TEXT NOT NULL,
    sleeve_id TEXT NOT NULL,
    event_sequence INTEGER NOT NULL,
    snapshot_json TEXT NOT NULL CHECK (json_valid(snapshot_json)),
    UNIQUE (account_id, sleeve_id, event_sequence)
) STRICT;

INSERT INTO risk_state_snapshot (
    snapshot_version, account_id, sleeve_id, event_sequence, snapshot_json
)
SELECT
    snapshot_version, account_id, sleeve_id, event_sequence, snapshot_json
FROM risk_state_snapshots;

CREATE TABLE daily_risk_report (
    report_id TEXT PRIMARY KEY,
    strategy_id TEXT NOT NULL,
    account_id TEXT NOT NULL,
    sleeve_id TEXT NOT NULL,
    trade_date TEXT NOT NULL,
    projection_json TEXT NOT NULL CHECK (json_valid(projection_json)),
    created_at TEXT NOT NULL
) STRICT;

INSERT INTO daily_risk_report (
    report_id, strategy_id, account_id, sleeve_id,
    trade_date, projection_json, created_at
)
SELECT
    report_id, strategy_id, account_id, sleeve_id,
    trade_date, projection_json, created_at
FROM daily_risk_reports;

CREATE TABLE alert_preference (
    rule_key TEXT PRIMARY KEY,
    enabled INTEGER NOT NULL CHECK (enabled IN (0, 1)),
    macos_enabled INTEGER NOT NULL CHECK (macos_enabled IN (0, 1)),
    email_enabled INTEGER NOT NULL CHECK (email_enabled IN (0, 1)),
    cooldown_minutes INTEGER NOT NULL CHECK (cooldown_minutes >= 0),
    updated_at TEXT NOT NULL
) STRICT, WITHOUT ROWID;

INSERT INTO alert_preference (
    rule_key, enabled, macos_enabled, email_enabled,
    cooldown_minutes, updated_at
)
SELECT
    rule_key, enabled, macos_enabled, email_enabled,
    cooldown_minutes, updated_at
FROM alert_preferences;

CREATE TABLE workstation_maintenance_marker (
    marker_key TEXT PRIMARY KEY,
    completed_at TEXT NOT NULL
) STRICT, WITHOUT ROWID;

INSERT INTO workstation_maintenance_marker (marker_key, completed_at)
SELECT marker_key, completed_at
FROM workstation_maintenance_markers;

-- ============ 2. Drop Old v6 Plural & Rebuilt Tables ============

DROP TABLE reconciliation_repair_actions;
DROP TABLE ledger_events;
DROP TABLE ledger_accounts;
DROP TABLE paper_reconciliations;
DROP TABLE paper_executions;
DROP TABLE paper_session_mutations;
DROP TABLE paper_sessions;
DROP TABLE paper_auto_follow_bindings;
DROP TABLE signal_plan_fill_legs;
DROP TABLE signal_execution_plans;
DROP TABLE order_draft_batches;
DROP TABLE signal_vetoes;
DROP TABLE watchlist_items;
DROP TABLE instrument_observations;
DROP TABLE calendar_custom_events;
DROP TABLE research_study_drafts;
DROP TABLE falsified_hypotheses;
DROP TABLE private_research_notes;
DROP TABLE blind_replay_sessions;
DROP TABLE strategy_specs;
DROP TABLE eod_signal_packages;
DROP TABLE strategy_portfolio_members;
DROP TABLE strategy_portfolios;
DROP TABLE screener_watched_filters;
DROP TABLE screener_saved_runs;
DROP TABLE backtest_runs;
DROP TABLE backtest_run_checkpoints;
DROP TABLE backtest_artifacts;
DROP TABLE custom_factors;
DROP TABLE external_alpha_signals;
DROP TABLE universe_membership_observations;
DROP TABLE universe_constituent_prior_metadata;
DROP TABLE universe_constituents;
DROP TABLE universe_rebalances;
DROP TABLE universes;
DROP TABLE next_day_plans;
DROP TABLE research_judgments;
DROP TABLE account_period_reviews;
DROP TABLE risk_events;
DROP TABLE risk_state_snapshots;
DROP TABLE daily_risk_reports;
DROP TABLE alert_preferences;
DROP TABLE workstation_maintenance_markers;

-- ============ 3. Promote Rebuilt Prior Metadata Table ============

ALTER TABLE universe_constituent_prior_metadata__v7
    RENAME TO universe_constituent_prior_metadata;

-- ============ 4. Create Canonical Singular, FK & Partial Indexes ============

CREATE INDEX idx_reconciliation_repair_action_report
    ON reconciliation_repair_action(report_id, action_index);
CREATE INDEX idx_reconciliation_repair_action_status
    ON reconciliation_repair_action(status, trade_date);
CREATE INDEX idx_reconciliation_repair_action_fill_mutation_claim
    ON reconciliation_repair_action(action_type, status, account_id, trade_date, fill_id);
-- Aligned with RepairActionStatus.PENDING_REVIEW ('pending_review';
-- local-221 draft wrote 'pending', which is not a valid RepairActionStatus).
CREATE INDEX idx_reconciliation_repair_pending
    ON reconciliation_repair_action(account_id, trade_date)
    WHERE status = 'pending_review';

CREATE INDEX idx_ledger_event_account_seq
    ON ledger_event(account_id, event_seq);
CREATE INDEX idx_ledger_event_account_trade_date
    ON ledger_event(account_id, trade_date, event_seq);
CREATE INDEX idx_ledger_event_account_instrument
    ON ledger_event(account_id, instrument_id, trade_date);
CREATE INDEX idx_ledger_event_account_type
    ON ledger_event(account_id, event_type, trade_date);

CREATE INDEX idx_paper_session_account_date
    ON paper_session(account_id, trade_date, session_id);
CREATE INDEX idx_paper_session_strategy_status
    ON paper_session(strategy_id, status, trade_date);
CREATE INDEX idx_paper_execution_session_seq
    ON paper_execution(session_id, execution_seq);
CREATE INDEX idx_paper_reconciliation_session_seq
    ON paper_reconciliation(session_id, reconciliation_seq);
CREATE INDEX idx_paper_auto_follow_strategy
    ON paper_auto_follow_binding(strategy_id, auto_follow);

CREATE INDEX idx_signal_execution_plan_account_date
    ON signal_execution_plan(account_id, signal_date);
CREATE INDEX idx_signal_execution_plan_instrument_date
    ON signal_execution_plan(instrument_id, signal_date);
CREATE INDEX idx_signal_plan_fill_leg_plan_seq
    ON signal_plan_fill_leg(plan_id, leg_seq);
CREATE INDEX idx_order_draft_batch_account_date
    ON order_draft_batch(account_id, signal_date, updated_at DESC);
CREATE INDEX idx_signal_veto_date
    ON signal_veto(signal_date DESC, strategy_id);

CREATE INDEX idx_watchlist_item_sort
    ON watchlist_item(sort_order ASC, instrument_id ASC);
CREATE INDEX idx_instrument_observation_inst_ts
    ON instrument_observation(instrument_id, observation_ts DESC);
CREATE INDEX idx_calendar_custom_event_date
    ON calendar_custom_event(event_date ASC, event_id ASC);
CREATE INDEX idx_research_study_draft_preset_updated
    ON research_study_draft(preset_key, updated_at DESC);
CREATE INDEX idx_falsified_hypothesis_archived
    ON falsified_hypothesis(archived_date DESC, created_at DESC);
CREATE INDEX idx_private_research_note_snapshot
    ON private_research_note(snapshot_as_of_date DESC, subject_type, subject_id);
CREATE INDEX idx_blind_replay_session_account
    ON blind_replay_session(account_id, updated_at DESC);

CREATE INDEX idx_strategy_spec_state
    ON strategy_spec(state, updated_at DESC);
CREATE INDEX idx_strategy_spec_active
    ON strategy_spec(strategy_id, version DESC)
    WHERE state = 'active';
CREATE INDEX idx_eod_signal_package_date
    ON eod_signal_package(signal_date DESC, strategy_id);
CREATE INDEX idx_strategy_portfolio_member_strategy
    ON strategy_portfolio_member(strategy_id);
CREATE INDEX idx_screener_saved_run_lookup
    ON screener_saved_run(screener_id, spec_hash, trade_date DESC);

CREATE INDEX idx_backtest_run_strategy_id
    ON backtest_run(strategy_id);
CREATE INDEX idx_backtest_run_status
    ON backtest_run(status);
CREATE INDEX idx_backtest_run_parent_run_id
    ON backtest_run(parent_run_id);
-- Aligned with backtest_run schema/lifecycle (started_at + 'pending'/'running';
-- backtest_run has no created_at column and never persists 'queued').
CREATE INDEX idx_backtest_run_inflight
    ON backtest_run(started_at ASC)
    WHERE status IN ('pending', 'running');
CREATE INDEX idx_backtest_run_checkpoint_strategy_id
    ON backtest_run_checkpoint(strategy_id);
CREATE INDEX idx_backtest_run_checkpoint_completed_trade_date
    ON backtest_run_checkpoint(completed_trade_date);
CREATE INDEX idx_backtest_artifact_strategy_id
    ON backtest_artifact(strategy_id);
CREATE INDEX idx_backtest_artifact_status
    ON backtest_artifact(status);
CREATE INDEX idx_backtest_artifact_run_kind
    ON backtest_artifact(run_id, artifact_type, created_at DESC);

CREATE INDEX idx_custom_factor_updated_at
    ON custom_factor(updated_at DESC);

CREATE INDEX idx_universe_constituent_current
    ON universe_constituent(universe_id, instrument_id)
    WHERE effective_to IS NULL;
CREATE INDEX idx_universe_constituent_pit
    ON universe_constituent(universe_id, effective_from, effective_to);

CREATE INDEX idx_research_dataset_spec_spine
    ON research_dataset_spec(spine_id);
CREATE INDEX idx_research_dataset_snapshot_spine_snapshot
    ON research_dataset_snapshot(spine_snapshot_id);

CREATE INDEX idx_next_day_plan_recent
    ON next_day_plan(created_at DESC, plan_id DESC);
CREATE INDEX idx_next_day_plan_observation
    ON next_day_plan(observation_date DESC, created_at DESC, plan_id DESC);
CREATE INDEX idx_research_judgment_recent
    ON research_judgment(created_at DESC, judgment_id DESC);
CREATE INDEX idx_account_period_review_recent
    ON account_period_review(created_at DESC, review_id DESC);

CREATE INDEX idx_daily_risk_report_identity
    ON daily_risk_report(strategy_id, trade_date, account_id, created_at, report_id);
