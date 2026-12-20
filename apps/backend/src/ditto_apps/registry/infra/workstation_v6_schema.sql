-- Ditto local-218 Workstation RPO=0 SQLite Migration v6
-- 1. Drops 21 retired pre-ADR-0021 tables (+ standalone order_events if present).
-- 2. Renames 16 tables to canonical plural/versionless names.
-- 3. Rebuilds all 51 retained RPO=0 tables with SQLite STRICT enforcement,
--    CHECK (json_valid(...)), UTC ISO-8601 (...Z) timestamps, NULL instead of
--    DEFAULT '' sentinels, fixed-point Decimal TEXT prices, INTEGER
--    strategy_version, (instrument_id, ticker) dual anchors (backfilled from
--    sibling reference.sqlite), and indexed GENERATED STORED columns on
--    ledger_events and paper_sessions.

-- ============ 1. Drop Retired Pre-ADR-0021 Tables ============

DROP TABLE IF EXISTS compiled_expression_operator;
DROP TABLE IF EXISTS compiled_expression_cache;
DROP TABLE IF EXISTS derived_spec_operator;
DROP TABLE IF EXISTS derived_dependency;
DROP TABLE IF EXISTS derived_checkpoint;
DROP TABLE IF EXISTS derived_partition;
DROP TABLE IF EXISTS derived_run;
DROP TABLE IF EXISTS derived_version;
DROP TABLE IF EXISTS derived_state;
DROP TABLE IF EXISTS derived_spec;
DROP TABLE IF EXISTS data_lineage_inputs;
DROP TABLE IF EXISTS data_lineage_outputs;
DROP TABLE IF EXISTS data_lineage_events;
DROP TABLE IF EXISTS data_catalog_entries;
DROP TABLE IF EXISTS strategy_mutation_receipt;
DROP TABLE IF EXISTS strategy_active_pointer;
DROP TABLE IF EXISTS strategy_spec_state;
DROP TABLE IF EXISTS strategy_spec;
DROP TABLE IF EXISTS factor_evaluation_idempotency;
DROP TABLE IF EXISTS factor_evaluation_run;
DROP TABLE IF EXISTS broker_events;
DROP TABLE IF EXISTS order_events;

-- ============ 2. Rebuild Retained Tables as STRICT ============

-- ---- Execution & Ledger ----

CREATE TABLE execution_audit__v6 (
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

INSERT INTO execution_audit__v6 (
    id, run_id, trade_date, record_type, instrument_id, ticker,
    instrument_scope, correlation_id, order_id, fill_id, payload, created_at
)
SELECT
    CAST(id AS INTEGER),
    CAST(run_id AS TEXT),
    CAST(trade_date AS TEXT),
    CAST(record_type AS TEXT),
    CASE WHEN instrument_id IS NULL THEN NULL ELSE CAST(instrument_id AS INTEGER) END,
    CASE WHEN instrument_id IS NULL THEN NULL ELSE _v6_resolve_ticker(instrument_id, NULL) END,
    CAST(instrument_scope AS TEXT),
    NULLIF(CAST(correlation_id AS TEXT), ''),
    NULLIF(CAST(order_id AS TEXT), ''),
    NULLIF(CAST(fill_id AS TEXT), ''),
    _v6_ensure_json(payload, '{}'),
    _v6_to_utc_z_req(created_at)
FROM execution_audit;

CREATE TABLE backtest_audit_batch__v6 (
    run_id TEXT PRIMARY KEY,
    payload_sha256 TEXT NOT NULL
) STRICT;

INSERT INTO backtest_audit_batch__v6 (run_id, payload_sha256)
SELECT CAST(run_id AS TEXT), CAST(payload_sha256 AS TEXT)
FROM backtest_audit_batch;

CREATE TABLE reconciliation_repair_actions__v6 (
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

INSERT INTO reconciliation_repair_actions__v6 (
    action_id, report_id, account_id, trade_date, action_index,
    action_type, mismatch_type, status, order_id, fill_id,
    client_order_id, broker_order_id, priority, requires_manual_review,
    reason, reviewer, review_reason, reviewed_at, executor, claimed_at,
    execution_result, executed_at, created_at
)
SELECT
    CAST(action_id AS TEXT),
    CAST(report_id AS TEXT),
    CAST(account_id AS TEXT),
    CAST(trade_date AS TEXT),
    CAST(action_index AS INTEGER),
    CAST(action_type AS TEXT),
    CAST(mismatch_type AS TEXT),
    CAST(status AS TEXT),
    CAST(order_id AS TEXT),
    NULLIF(CAST(fill_id AS TEXT), ''),
    NULLIF(CAST(client_order_id AS TEXT), ''),
    NULLIF(CAST(broker_order_id AS TEXT), ''),
    CAST(priority AS TEXT),
    CAST(requires_manual_review AS INTEGER),
    CAST(reason AS TEXT),
    NULLIF(CAST(reviewer AS TEXT), ''),
    NULLIF(CAST(review_reason AS TEXT), ''),
    _v6_to_utc_z(reviewed_at),
    NULLIF(CAST(executor AS TEXT), ''),
    _v6_to_utc_z(claimed_at),
    NULLIF(CAST(execution_result AS TEXT), ''),
    _v6_to_utc_z(executed_at),
    _v6_to_utc_z_req(created_at)
FROM reconciliation_repair_actions;

CREATE TABLE ledger_accounts__v6 (
    account_id TEXT PRIMARY KEY,
    account_kind TEXT NOT NULL,
    account_name TEXT NOT NULL,
    opened_at TEXT NOT NULL,
    currency TEXT NOT NULL
) STRICT;

INSERT INTO ledger_accounts__v6 (
    account_id, account_kind, account_name, opened_at, currency
)
SELECT
    CAST(account_id AS TEXT),
    CAST(account_kind AS TEXT),
    CAST(account_name AS TEXT),
    _v6_to_utc_z_req(opened_at),
    CAST(currency AS TEXT)
FROM account_journal_accounts;

CREATE TABLE ledger_events__v6 (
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
    FOREIGN KEY (account_id) REFERENCES ledger_accounts(account_id),
    UNIQUE (account_id, idempotency_key)
) STRICT;

INSERT INTO ledger_events__v6 (
    event_seq, event_id, account_id, idempotency_key, event_hash, payload_json
)
SELECT
    CAST(event_seq AS INTEGER),
    CAST(event_id AS TEXT),
    CAST(account_id AS TEXT),
    CAST(idempotency_key AS TEXT),
    CAST(event_hash AS TEXT),
    CAST(payload_json AS TEXT)
FROM account_journal_events;

CREATE TABLE paper_sessions__v6 (
    session_id TEXT PRIMARY KEY,
    revision INTEGER NOT NULL,
    payload_json TEXT NOT NULL CHECK (json_valid(payload_json)),
    account_id TEXT GENERATED ALWAYS AS (json_extract(payload_json, '$.account_id')) STORED,
    strategy_id TEXT GENERATED ALWAYS AS (json_extract(payload_json, '$.strategy_id')) STORED,
    trade_date TEXT GENERATED ALWAYS AS (json_extract(payload_json, '$.trade_date')) STORED,
    status TEXT GENERATED ALWAYS AS (json_extract(payload_json, '$.status')) STORED
) STRICT;

INSERT INTO paper_sessions__v6 (session_id, revision, payload_json)
SELECT
    CAST(session_id AS TEXT),
    CAST(revision AS INTEGER),
    CAST(payload_json AS TEXT)
FROM paper_sessions;

CREATE TABLE paper_session_mutations__v6 (
    session_id TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    action TEXT NOT NULL,
    request_hash TEXT NOT NULL,
    payload_json TEXT NOT NULL CHECK (json_valid(payload_json)),
    PRIMARY KEY (session_id, idempotency_key),
    FOREIGN KEY (session_id) REFERENCES paper_sessions(session_id)
) STRICT;

INSERT INTO paper_session_mutations__v6 (
    session_id, idempotency_key, action, request_hash, payload_json
)
SELECT
    CAST(session_id AS TEXT),
    CAST(idempotency_key AS TEXT),
    CAST(action AS TEXT),
    CAST(request_hash AS TEXT),
    CAST(payload_json AS TEXT)
FROM paper_session_mutations;

CREATE TABLE paper_executions__v6 (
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

INSERT INTO paper_executions__v6 (
    execution_seq, execution_id, session_id, idempotency_key,
    request_hash, ledger_event_id, payload_json
)
SELECT
    CAST(execution_seq AS INTEGER),
    CAST(execution_id AS TEXT),
    CAST(session_id AS TEXT),
    CAST(idempotency_key AS TEXT),
    CAST(request_hash AS TEXT),
    NULLIF(CAST(ledger_event_id AS TEXT), ''),
    CAST(payload_json AS TEXT)
FROM paper_executions;

CREATE TABLE paper_reconciliations__v6 (
    reconciliation_seq INTEGER PRIMARY KEY AUTOINCREMENT,
    reconciliation_id TEXT NOT NULL UNIQUE,
    session_id TEXT NOT NULL,
    payload_json TEXT NOT NULL CHECK (json_valid(payload_json)),
    FOREIGN KEY (session_id) REFERENCES paper_sessions(session_id)
) STRICT;

INSERT INTO paper_reconciliations__v6 (
    reconciliation_seq, reconciliation_id, session_id, payload_json
)
SELECT
    CAST(reconciliation_seq AS INTEGER),
    CAST(reconciliation_id AS TEXT),
    CAST(session_id AS TEXT),
    CAST(payload_json AS TEXT)
FROM paper_reconciliations;

CREATE TABLE paper_auto_follow_bindings__v6 (
    account_id TEXT PRIMARY KEY,
    strategy_id TEXT NOT NULL,
    auto_follow INTEGER NOT NULL DEFAULT 0 CHECK (auto_follow IN (0, 1)),
    price_mode TEXT NOT NULL DEFAULT 'next_open'
        CHECK (price_mode IN ('next_open', 'next_vwap')),
    slippage_bps REAL NOT NULL DEFAULT 2.0,
    updated_at TEXT NOT NULL
) STRICT;

INSERT INTO paper_auto_follow_bindings__v6 (
    account_id, strategy_id, auto_follow, price_mode, slippage_bps, updated_at
)
SELECT
    CAST(account_id AS TEXT),
    CAST(strategy_id AS TEXT),
    CAST(auto_follow AS INTEGER),
    CAST(price_mode AS TEXT),
    CAST(slippage_bps AS REAL),
    _v6_to_utc_z_req(updated_at)
FROM paper_auto_follow_bindings;

CREATE TABLE signal_execution_plans__v6 (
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

INSERT INTO signal_execution_plans__v6 (
    plan_id, account_id, signal_date, basis_close_date, earliest_executable_date,
    instrument_id, ticker, side, planned_shares, plan_price, stop_price,
    target_price, risk_1r, plan_version, status, confirmed_pending_json,
    created_at, updated_at
)
SELECT
    CAST(plan_id AS TEXT),
    CAST(account_id AS TEXT),
    CAST(signal_date AS TEXT),
    CAST(basis_close_date AS TEXT),
    CAST(earliest_executable_date AS TEXT),
    CAST(instrument_id AS INTEGER),
    _v6_resolve_ticker(instrument_id, NULL),
    CAST(side AS TEXT),
    CAST(planned_shares AS INTEGER),
    CAST(plan_price AS TEXT),
    NULLIF(CAST(stop_price AS TEXT), ''),
    NULLIF(CAST(target_price AS TEXT), ''),
    NULLIF(CAST(risk_1r AS TEXT), ''),
    CAST(plan_version AS INTEGER),
    CAST(status AS TEXT),
    _v6_ensure_json(confirmed_pending_json, NULL),
    _v6_to_utc_z_req(created_at),
    _v6_to_utc_z_req(updated_at)
FROM signal_execution_plans;

CREATE TABLE signal_plan_fill_legs__v6 (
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

INSERT INTO signal_plan_fill_legs__v6 (
    leg_id, plan_id, leg_seq, manual_entry_id, shares, price,
    executed_at, status, reversal_entry_id, created_at
)
SELECT
    CAST(leg_id AS TEXT),
    CAST(plan_id AS TEXT),
    CAST(leg_seq AS INTEGER),
    CAST(manual_entry_id AS TEXT),
    CAST(shares AS INTEGER),
    CAST(price AS TEXT),
    _v6_to_utc_z_req(executed_at),
    CAST(status AS TEXT),
    NULLIF(CAST(reversal_entry_id AS TEXT), ''),
    _v6_to_utc_z_req(created_at)
FROM signal_plan_fill_legs;

CREATE TABLE order_draft_batches__v6 (
    batch_id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL,
    signal_date TEXT NOT NULL,
    items_json TEXT NOT NULL CHECK (json_valid(items_json)),
    cash_summary_json TEXT NOT NULL CHECK (json_valid(cash_summary_json)),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
) STRICT;

INSERT INTO order_draft_batches__v6 (
    batch_id, account_id, signal_date, items_json, cash_summary_json,
    created_at, updated_at
)
SELECT
    CAST(batch_id AS TEXT),
    CAST(account_id AS TEXT),
    CAST(signal_date AS TEXT),
    _v6_ensure_json(items_json, '[]'),
    _v6_ensure_json(cash_summary_json, '{}'),
    _v6_to_utc_z_req(created_at),
    _v6_to_utc_z_req(updated_at)
FROM order_draft_batches;

CREATE TABLE signal_vetoes__v6 (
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

INSERT INTO signal_vetoes__v6 (
    veto_id, signal_id, strategy_id, signal_date, instrument_id, ticker,
    direction, signal_weight, reference_price, veto_reason_code,
    veto_tags_json, note, account_id, created_at
)
SELECT
    CAST(veto_id AS TEXT),
    CAST(signal_id AS TEXT),
    CAST(strategy_id AS TEXT),
    CAST(signal_date AS TEXT),
    CAST(instrument_id AS INTEGER),
    _v6_resolve_ticker(instrument_id, ts_code),
    CAST(direction AS TEXT),
    CAST(signal_weight AS REAL),
    _v6_to_decimal_text(reference_price),
    CAST(veto_reason_code AS TEXT),
    _v6_ensure_json(veto_tags_json, '[]'),
    NULLIF(CAST(note AS TEXT), ''),
    NULLIF(CAST(account_id AS TEXT), ''),
    _v6_to_utc_z_req(created_at)
FROM signal_vetoes;

-- ---- User Market & Research Workspaces ----

CREATE TABLE watchlist_items__v6 (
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

INSERT INTO watchlist_items__v6 (
    instrument_id, ticker, sort_order, planned_entry, planned_stop,
    planned_target, thesis, invalidation_condition, created_at, updated_at
)
SELECT
    CAST(instrument_id AS INTEGER),
    _v6_resolve_ticker(instrument_id, NULL),
    CAST(sort_order AS INTEGER),
    _v6_to_decimal_text(planned_entry),
    _v6_to_decimal_text(planned_stop),
    _v6_to_decimal_text(planned_target),
    NULLIF(CAST(thesis AS TEXT), ''),
    NULLIF(CAST(invalidation_condition AS TEXT), ''),
    _v6_to_utc_z_req(created_at),
    _v6_to_utc_z_req(updated_at)
FROM watchlist_items;

CREATE TABLE instrument_observations__v6 (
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

INSERT INTO instrument_observations__v6 (
    observation_id, instrument_id, ticker, observation_ts,
    basis_close_date, earliest_executable_date, source_view,
    thesis, invalidation_condition
)
SELECT
    CAST(observation_id AS TEXT),
    CAST(instrument_id AS INTEGER),
    _v6_resolve_ticker(instrument_id, NULL),
    _v6_to_utc_z_req(observation_ts),
    CAST(basis_close_date AS TEXT),
    CAST(earliest_executable_date AS TEXT),
    CAST(source_view AS TEXT),
    NULLIF(CAST(thesis AS TEXT), ''),
    NULLIF(CAST(invalidation_condition AS TEXT), '')
FROM instrument_observations;

CREATE TABLE calendar_custom_events__v6 (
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

INSERT INTO calendar_custom_events__v6 (
    event_id, event_date, title, category, instrument_id, ticker,
    notes, created_at, updated_at
)
SELECT
    CAST(event_id AS TEXT),
    CAST(event_date AS TEXT),
    CAST(title AS TEXT),
    CAST(category AS TEXT),
    CASE WHEN instrument_id IS NULL THEN NULL ELSE CAST(instrument_id AS INTEGER) END,
    CASE WHEN instrument_id IS NULL THEN NULL ELSE _v6_resolve_ticker(instrument_id, NULL) END,
    NULLIF(CAST(notes AS TEXT), ''),
    _v6_to_utc_z_req(created_at),
    _v6_to_utc_z_req(updated_at)
FROM calendar_custom_events;

CREATE TABLE research_study_drafts__v6 (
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

INSERT INTO research_study_drafts__v6 (
    study_id, preset_key, formula, universe_scope, date_start, date_end,
    cost_bps, question_type, regime_highlight, validation_scope,
    ablated_months_json, observation_months_json, active_month,
    trial_max_weight, checked_at, origin_snapshot_json, updated_at
)
SELECT
    CAST(study_id AS TEXT),
    CAST(preset_key AS TEXT),
    CAST(formula AS TEXT),
    CAST(universe_scope AS TEXT),
    CAST(date_start AS TEXT),
    CAST(date_end AS TEXT),
    CAST(cost_bps AS REAL),
    CAST(question_type AS TEXT),
    NULLIF(CAST(regime_highlight AS TEXT), ''),
    CAST(validation_scope AS TEXT),
    _v6_ensure_json(ablated_months_json, '[]'),
    _v6_ensure_json(observation_months_json, '[]'),
    NULLIF(CAST(active_month AS TEXT), ''),
    CASE WHEN trial_max_weight IS NULL THEN NULL ELSE CAST(trial_max_weight AS REAL) END,
    _v6_to_utc_z(checked_at),
    _v6_ensure_json(origin_snapshot_json, '{}'),
    _v6_to_utc_z_req(updated_at)
FROM research_study_drafts;

CREATE TABLE falsified_hypotheses__v6 (
    hypothesis_id TEXT PRIMARY KEY,
    formula TEXT NOT NULL,
    universe_scope TEXT NOT NULL,
    evidence_summary TEXT NOT NULL,
    archived_date TEXT NOT NULL,
    created_at TEXT NOT NULL
) STRICT;

INSERT INTO falsified_hypotheses__v6 (
    hypothesis_id, formula, universe_scope, evidence_summary,
    archived_date, created_at
)
SELECT
    CAST(hypothesis_id AS TEXT),
    CAST(formula AS TEXT),
    CAST(universe_scope AS TEXT),
    CAST(evidence_summary AS TEXT),
    CAST(archived_date AS TEXT),
    _v6_to_utc_z_req(created_at)
FROM falsified_hypotheses;

CREATE TABLE saved_comparison_evidence__v6 (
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

INSERT INTO saved_comparison_evidence__v6 (
    evidence_id, baseline_run_id, variant_run_id, active_tab,
    cursor_date, zoom_start, zoom_end, snapshot_readings_json,
    user_judgment, created_at
)
SELECT
    CAST(evidence_id AS TEXT),
    CAST(baseline_run_id AS TEXT),
    CAST(variant_run_id AS TEXT),
    CAST(active_tab AS TEXT),
    NULLIF(CAST(cursor_date AS TEXT), ''),
    NULLIF(CAST(zoom_start AS TEXT), ''),
    NULLIF(CAST(zoom_end AS TEXT), ''),
    _v6_ensure_json(snapshot_readings_json, '{}'),
    NULLIF(CAST(user_judgment AS TEXT), ''),
    _v6_to_utc_z_req(created_at)
FROM saved_comparison_evidences;

CREATE TABLE private_research_notes__v6 (
    note_id TEXT PRIMARY KEY,
    snapshot_as_of_date TEXT NOT NULL,
    subject_type TEXT NOT NULL,
    subject_id TEXT NOT NULL,
    content TEXT NOT NULL,
    updated_at TEXT NOT NULL
) STRICT;

INSERT INTO private_research_notes__v6 (
    note_id, snapshot_as_of_date, subject_type, subject_id, content, updated_at
)
SELECT
    CAST(note_id AS TEXT),
    CAST(snapshot_as_of_date AS TEXT),
    CAST(subject_type AS TEXT),
    CAST(subject_id AS TEXT),
    CAST(content AS TEXT),
    _v6_to_utc_z_req(updated_at)
FROM private_research_notes;

CREATE TABLE blind_replay_sessions__v6 (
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

INSERT INTO blind_replay_sessions__v6 (
    session_id, account_id, trade_ref, instrument_id, ticker,
    entry_bar_index, replay_seen_watermark, step_drafts_json,
    locked_decision_json, judgment_caliber, revealed_outcome_json,
    bars_snapshot_json, attempt_number, created_at, updated_at
)
SELECT
    CAST(session_id AS TEXT),
    CAST(account_id AS TEXT),
    CAST(trade_ref AS TEXT),
    CAST(instrument_id AS INTEGER),
    _v6_resolve_ticker(instrument_id, NULL),
    CAST(entry_bar_index AS INTEGER),
    CAST(replay_seen_watermark AS INTEGER),
    _v6_ensure_json(step_drafts_json, '{}'),
    _v6_ensure_json(locked_decision_json, NULL),
    NULLIF(CAST(judgment_caliber AS TEXT), ''),
    _v6_ensure_json(revealed_outcome_json, NULL),
    _v6_ensure_json(bars_snapshot_json, '[]'),
    CAST(attempt_number AS INTEGER),
    _v6_to_utc_z_req(created_at),
    _v6_to_utc_z_req(updated_at)
FROM blind_replay_sessions;

-- ---- Strategy, Screener, Signals, Portfolios & Backtest Runs ----

CREATE TABLE strategy_specs__v6 (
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

INSERT INTO strategy_specs__v6 (
    strategy_id, version, state, spec_hash, auto_follow_paper,
    paper_price_mode, created_at, updated_at, payload_json
)
SELECT
    CAST(strategy_id AS TEXT),
    CAST(version AS INTEGER),
    CAST(state AS TEXT),
    CAST(spec_hash AS TEXT),
    CAST(auto_follow_paper AS INTEGER),
    CAST(paper_price_mode AS TEXT),
    _v6_to_utc_z_req(created_at),
    _v6_to_utc_z_req(updated_at),
    CAST(payload_json AS TEXT)
FROM strategy_specs_v3;

CREATE TABLE eod_signal_packages__v6 (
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

INSERT INTO eod_signal_packages__v6 (
    package_id, strategy_id, strategy_version, signal_date,
    intended_trade_date, spec_hash, created_at, payload_json
)
SELECT
    CAST(package_id AS TEXT),
    CAST(strategy_id AS TEXT),
    CAST(strategy_version AS INTEGER),
    CAST(signal_date AS TEXT),
    CAST(intended_trade_date AS TEXT),
    CAST(spec_hash AS TEXT),
    _v6_to_utc_z_req(created_at),
    CAST(payload_json AS TEXT)
FROM eod_signal_packages_v3;

CREATE TABLE strategy_portfolios__v6 (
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

INSERT INTO strategy_portfolios__v6 (
    portfolio_id, name, weighting_mode, rebalance_sync_mode, status,
    created_at, updated_at
)
SELECT
    CAST(portfolio_id AS TEXT),
    CAST(name AS TEXT),
    CAST(weighting_mode AS TEXT),
    CAST(rebalance_sync_mode AS TEXT),
    CAST(status AS TEXT),
    _v6_to_utc_z_req(created_at),
    _v6_to_utc_z_req(updated_at)
FROM strategy_portfolios;

CREATE TABLE strategy_portfolio_members__v6 (
    portfolio_id TEXT NOT NULL,
    strategy_id TEXT NOT NULL,
    fixed_weight REAL,
    enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    PRIMARY KEY (portfolio_id, strategy_id),
    FOREIGN KEY (portfolio_id)
        REFERENCES strategy_portfolios(portfolio_id) ON DELETE CASCADE
) STRICT;

INSERT INTO strategy_portfolio_members__v6 (
    portfolio_id, strategy_id, fixed_weight, enabled
)
SELECT
    CAST(portfolio_id AS TEXT),
    CAST(strategy_id AS TEXT),
    CASE WHEN fixed_weight IS NULL THEN NULL ELSE CAST(fixed_weight AS REAL) END,
    CAST(enabled AS INTEGER)
FROM strategy_portfolio_members;

CREATE TABLE screener_watched_filters__v6 (
    screener_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    spec_hash TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    updated_at TEXT NOT NULL,
    payload_json TEXT NOT NULL CHECK (json_valid(payload_json))
) STRICT;

INSERT INTO screener_watched_filters__v6 (
    screener_id, name, spec_hash, enabled, updated_at, payload_json
)
SELECT
    CAST(screener_id AS TEXT),
    CAST(name AS TEXT),
    CAST(spec_hash AS TEXT),
    CAST(enabled AS INTEGER),
    _v6_to_utc_z_req(updated_at),
    CAST(payload_json AS TEXT)
FROM screener_watched_filters;

CREATE TABLE screener_saved_runs__v6 (
    run_id TEXT PRIMARY KEY,
    screener_id TEXT NOT NULL,
    spec_hash TEXT NOT NULL,
    trade_date TEXT NOT NULL,
    as_of_phase TEXT NOT NULL CHECK (as_of_phase IN ('PRE_OPEN', 'POST_CLOSE')),
    created_at TEXT NOT NULL,
    payload_json TEXT NOT NULL CHECK (json_valid(payload_json)),
    UNIQUE (screener_id, spec_hash, trade_date, as_of_phase)
) STRICT;

INSERT INTO screener_saved_runs__v6 (
    run_id, screener_id, spec_hash, trade_date, as_of_phase,
    created_at, payload_json
)
SELECT
    CAST(run_id AS TEXT),
    CAST(screener_id AS TEXT),
    CAST(spec_hash AS TEXT),
    CAST(trade_date AS TEXT),
    CAST(as_of_phase AS TEXT),
    _v6_to_utc_z_req(created_at),
    CAST(payload_json AS TEXT)
FROM screener_saved_runs;

CREATE TABLE strategy_trial_counter__v6 (
    strategy_family TEXT PRIMARY KEY,
    trial_count INTEGER NOT NULL DEFAULT 0 CHECK (trial_count >= 0),
    sharpe_samples_json TEXT NOT NULL DEFAULT '[]'
        CHECK (json_valid(sharpe_samples_json)),
    best_sharpe REAL,
    updated_at TEXT NOT NULL
) STRICT;

INSERT INTO strategy_trial_counter__v6 (
    strategy_family, trial_count, sharpe_samples_json, best_sharpe, updated_at
)
SELECT
    CAST(strategy_family AS TEXT),
    CAST(trial_count AS INTEGER),
    _v6_ensure_json(sharpe_samples_json, '[]'),
    CASE WHEN best_sharpe IS NULL THEN NULL ELSE CAST(best_sharpe AS REAL) END,
    _v6_to_utc_z_req(updated_at)
FROM strategy_trial_counter;

CREATE TABLE backtest_runs__v6 (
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

INSERT INTO backtest_runs__v6 (
    run_id, strategy_id, strategy_version, mode, status,
    started_at, completed_at, error_message, parent_run_id,
    progress_pct, current_step, completed_days, total_days, config_json
)
SELECT
    CAST(run_id AS TEXT),
    CAST(strategy_id AS TEXT),
    _v6_parse_int_opt(strategy_version),
    CAST(mode AS TEXT),
    CAST(status AS TEXT),
    _v6_to_utc_z(started_at),
    _v6_to_utc_z(completed_at),
    NULLIF(CAST(error_message AS TEXT), ''),
    NULLIF(CAST(parent_run_id AS TEXT), ''),
    CAST(progress_pct AS REAL),
    NULLIF(CAST(current_step AS TEXT), ''),
    CAST(completed_days AS INTEGER),
    CAST(total_days AS INTEGER),
    _v6_ensure_json(config_json, NULL)
FROM strategy_run;

CREATE TABLE backtest_run_checkpoints__v6 (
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

INSERT INTO backtest_run_checkpoints__v6 (
    run_id, strategy_id, strategy_version, mode, completed_trade_date,
    resume_from, completed_days, total_days, nav, order_count, fill_count,
    account_state_json, account_state_hash, settlement_state_json,
    settlement_state_hash, runtime_state_json, runtime_state_hash, updated_at
)
SELECT
    CAST(run_id AS TEXT),
    CAST(strategy_id AS TEXT),
    _v6_parse_int_opt(strategy_version),
    CAST(mode AS TEXT),
    CAST(completed_trade_date AS TEXT),
    NULLIF(CAST(resume_from AS TEXT), ''),
    CAST(completed_days AS INTEGER),
    CAST(total_days AS INTEGER),
    CAST(nav AS REAL),
    CAST(order_count AS INTEGER),
    CAST(fill_count AS INTEGER),
    _v6_ensure_json(account_state_json, NULL),
    NULLIF(CAST(account_state_hash AS TEXT), ''),
    _v6_ensure_json(settlement_state_json, NULL),
    NULLIF(CAST(settlement_state_hash AS TEXT), ''),
    _v6_ensure_json(runtime_state_json, NULL),
    NULLIF(CAST(runtime_state_hash AS TEXT), ''),
    _v6_to_utc_z(updated_at)
FROM strategy_run_checkpoint;

CREATE TABLE backtest_artifacts__v6 (
    artifact_id TEXT PRIMARY KEY,
    strategy_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    artifact_type TEXT NOT NULL,
    file_path TEXT,
    metadata TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(metadata)),
    status TEXT NOT NULL DEFAULT 'active',
    created_at TEXT NOT NULL
) STRICT;

INSERT INTO backtest_artifacts__v6 (
    artifact_id, strategy_id, run_id, artifact_type,
    file_path, metadata, status, created_at
)
SELECT
    CAST(artifact_id AS TEXT),
    CAST(strategy_id AS TEXT),
    CAST(run_id AS TEXT),
    CAST(artifact_type AS TEXT),
    NULLIF(CAST(file_path AS TEXT), ''),
    _v6_ensure_json(metadata, '{}'),
    CAST(status AS TEXT),
    _v6_to_utc_z_req(created_at)
FROM strategy_artifact;

-- ---- User Factors & External Alpha ----

CREATE TABLE custom_factors__v6 (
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

INSERT INTO custom_factors__v6 (
    factor_id, name, expression, asset_class, category, description,
    tags_json, last_ic, last_icir, created_at, updated_at
)
SELECT
    CAST(factor_id AS TEXT),
    CAST(name AS TEXT),
    CAST(expression AS TEXT),
    CAST(asset_class AS TEXT),
    CAST(category AS TEXT),
    NULLIF(CAST(description AS TEXT), ''),
    _v6_ensure_json(tags_json, '[]'),
    CASE WHEN last_ic IS NULL THEN NULL ELSE CAST(last_ic AS REAL) END,
    CASE WHEN last_icir IS NULL THEN NULL ELSE CAST(last_icir AS REAL) END,
    _v6_to_utc_z_req(created_at),
    _v6_to_utc_z_req(updated_at)
FROM custom_factors;

CREATE TABLE external_alpha_signals__v6 (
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

INSERT INTO external_alpha_signals__v6 (
    signal_name, storage_path, file_format, asset_class, description,
    row_count, instrument_count, min_trade_date, max_trade_date,
    has_available_at, checksum_sha256, registered_at, updated_at
)
SELECT
    CAST(signal_name AS TEXT),
    CAST(storage_path AS TEXT),
    CAST(file_format AS TEXT),
    CAST(asset_class AS TEXT),
    NULLIF(CAST(description AS TEXT), ''),
    CAST(row_count AS INTEGER),
    CAST(instrument_count AS INTEGER),
    NULLIF(CAST(min_trade_date AS TEXT), ''),
    NULLIF(CAST(max_trade_date AS TEXT), ''),
    CAST(has_available_at AS INTEGER),
    NULLIF(CAST(checksum_sha256 AS TEXT), ''),
    _v6_to_utc_z_req(registered_at),
    _v6_to_utc_z_req(updated_at)
FROM external_alpha_signals;

-- ---- Universes ----

CREATE TABLE universes__v6 (
    universe_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    description TEXT,
    universe_type TEXT NOT NULL,
    source_ref TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT
) STRICT;

INSERT INTO universes__v6 (
    universe_id, name, description, universe_type, source_ref,
    created_at, updated_at
)
SELECT
    CAST(universe_id AS TEXT),
    CAST(name AS TEXT),
    NULLIF(CAST(description AS TEXT), ''),
    CAST(universe_type AS TEXT),
    NULLIF(CAST(source_ref AS TEXT), ''),
    _v6_to_utc_z_req(created_at),
    _v6_to_utc_z(updated_at)
FROM universe;

CREATE TABLE universe_constituents__v6 (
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
    FOREIGN KEY (universe_id) REFERENCES universes(universe_id)
) STRICT;

INSERT INTO universe_constituents__v6 (
    universe_id, instrument_id, ticker, effective_from, effective_to,
    weight, source, source_ticker, created_at
)
SELECT
    CAST(universe_id AS TEXT),
    CAST(instrument_id AS INTEGER),
    _v6_resolve_ticker(instrument_id, source_ticker),
    CAST(effective_from AS TEXT),
    NULLIF(CAST(effective_to AS TEXT), ''),
    CASE WHEN weight IS NULL THEN NULL ELSE CAST(weight AS REAL) END,
    NULLIF(CAST(source AS TEXT), ''),
    NULLIF(CAST(source_ticker AS TEXT), ''),
    _v6_to_utc_z_req(created_at)
FROM universe_constituent;

CREATE TABLE universe_membership_observations__v6 (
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
        REFERENCES universe_constituents(universe_id, instrument_id, effective_from)
        ON DELETE CASCADE,
    CHECK ((known_at IS NULL) = (known_at_source IS NULL)),
    CHECK ((effective_to_known_at IS NULL) = (effective_to_known_at_source IS NULL)),
    CHECK (known_at IS NOT NULL OR effective_to_known_at IS NOT NULL
        OR roster_asof IS NOT NULL)
) STRICT;

INSERT INTO universe_membership_observations__v6 (
    universe_id, instrument_id, effective_from, known_at, known_at_source,
    effective_to_known_at, effective_to_known_at_source, roster_asof,
    same_day_history
)
SELECT
    CAST(universe_id AS TEXT),
    CAST(instrument_id AS INTEGER),
    CAST(effective_from AS TEXT),
    NULLIF(CAST(known_at AS TEXT), ''),
    NULLIF(CAST(known_at_source AS TEXT), ''),
    NULLIF(CAST(effective_to_known_at AS TEXT), ''),
    NULLIF(CAST(effective_to_known_at_source AS TEXT), ''),
    NULLIF(CAST(roster_asof AS TEXT), ''),
    _v6_ensure_json(same_day_history, '[]')
FROM universe_membership_observation;

CREATE TABLE universe_constituent_prior_metadata__v6 (
    universe_id TEXT NOT NULL,
    instrument_id INTEGER NOT NULL,
    membership_from TEXT NOT NULL,
    effective_to TEXT NOT NULL,
    weight REAL,
    source TEXT,
    source_ticker TEXT,
    PRIMARY KEY (universe_id, instrument_id, membership_from, effective_to),
    FOREIGN KEY (universe_id, instrument_id, membership_from)
        REFERENCES universe_constituents(universe_id, instrument_id, effective_from)
        ON DELETE CASCADE,
    CHECK (effective_to > membership_from)
) STRICT;

INSERT INTO universe_constituent_prior_metadata__v6 (
    universe_id, instrument_id, membership_from, effective_to,
    weight, source, source_ticker
)
SELECT
    CAST(universe_id AS TEXT),
    CAST(instrument_id AS INTEGER),
    CAST(membership_from AS TEXT),
    CAST(effective_to AS TEXT),
    CASE WHEN weight IS NULL THEN NULL ELSE CAST(weight AS REAL) END,
    NULLIF(CAST(source AS TEXT), ''),
    NULLIF(CAST(source_ticker AS TEXT), '')
FROM universe_constituent_prior_metadata;

CREATE TABLE universe_rebalances__v6 (
    universe_id TEXT NOT NULL,
    rebalance_date TEXT NOT NULL,
    description TEXT,
    PRIMARY KEY (universe_id, rebalance_date),
    FOREIGN KEY (universe_id) REFERENCES universes(universe_id)
) STRICT;

INSERT INTO universe_rebalances__v6 (universe_id, rebalance_date, description)
SELECT
    CAST(universe_id AS TEXT),
    CAST(rebalance_date AS TEXT),
    NULLIF(CAST(description AS TEXT), '')
FROM universe_rebalance;

-- ---- Research Control-Plane & Personal Review ----

CREATE TABLE research_spine_spec__v6 (
    spine_id TEXT PRIMARY KEY,
    universe_id TEXT NOT NULL,
    calendar TEXT NOT NULL,
    grain TEXT NOT NULL,
    entity_key TEXT NOT NULL,
    description TEXT,
    created_at TEXT NOT NULL,
    version INTEGER NOT NULL DEFAULT 1
) STRICT;

INSERT INTO research_spine_spec__v6 (
    spine_id, universe_id, calendar, grain, entity_key,
    description, created_at, version
)
SELECT
    CAST(spine_id AS TEXT),
    CAST(universe_id AS TEXT),
    CAST(calendar AS TEXT),
    CAST(grain AS TEXT),
    CAST(entity_key AS TEXT),
    NULLIF(CAST(description AS TEXT), ''),
    _v6_to_utc_z_req(created_at),
    CAST(version AS INTEGER)
FROM research_spine_spec;

CREATE TABLE research_dataset_spec__v6 (
    dataset_id TEXT PRIMARY KEY,
    spine_id TEXT NOT NULL,
    derived_ids TEXT NOT NULL CHECK (json_valid(derived_ids)),
    join_policy TEXT NOT NULL,
    known_at_policy TEXT NOT NULL,
    late_arrival_policy TEXT NOT NULL,
    description TEXT,
    created_at TEXT NOT NULL,
    version INTEGER NOT NULL DEFAULT 1,
    FOREIGN KEY (spine_id) REFERENCES research_spine_spec(spine_id)
) STRICT;

INSERT INTO research_dataset_spec__v6 (
    dataset_id, spine_id, derived_ids, join_policy, known_at_policy,
    late_arrival_policy, description, created_at, version
)
SELECT
    CAST(dataset_id AS TEXT),
    CAST(spine_id AS TEXT),
    _v6_ensure_json(derived_ids, '[]'),
    CAST(join_policy AS TEXT),
    CAST(known_at_policy AS TEXT),
    CAST(late_arrival_policy AS TEXT),
    NULLIF(CAST(description AS TEXT), ''),
    _v6_to_utc_z_req(created_at),
    CAST(version AS INTEGER)
FROM research_dataset_spec;

CREATE TABLE research_spine_snapshot__v6 (
    spine_snapshot_id TEXT PRIMARY KEY,
    spine_id TEXT NOT NULL,
    snapshot_start TEXT NOT NULL,
    snapshot_end TEXT NOT NULL,
    row_count INTEGER NOT NULL,
    data_path TEXT NOT NULL,
    manifest_hash TEXT NOT NULL,
    created_at TEXT NOT NULL,
    version INTEGER NOT NULL DEFAULT 1,
    FOREIGN KEY (spine_id) REFERENCES research_spine_spec(spine_id)
) STRICT;

INSERT INTO research_spine_snapshot__v6 (
    spine_snapshot_id, spine_id, snapshot_start, snapshot_end,
    row_count, data_path, manifest_hash, created_at, version
)
SELECT
    CAST(spine_snapshot_id AS TEXT),
    CAST(spine_id AS TEXT),
    CAST(snapshot_start AS TEXT),
    CAST(snapshot_end AS TEXT),
    CAST(row_count AS INTEGER),
    CAST(data_path AS TEXT),
    CAST(manifest_hash AS TEXT),
    _v6_to_utc_z_req(created_at),
    CAST(version AS INTEGER)
FROM research_spine_snapshot;

CREATE TABLE research_dataset_snapshot__v6 (
    snapshot_id TEXT PRIMARY KEY,
    dataset_id TEXT NOT NULL,
    dataset_spec_version INTEGER NOT NULL,
    spine_snapshot_id TEXT NOT NULL,
    snapshot_start TEXT NOT NULL,
    snapshot_end TEXT NOT NULL,
    row_count INTEGER NOT NULL,
    data_path TEXT NOT NULL,
    manifest_hash TEXT NOT NULL,
    known_at_policy TEXT NOT NULL,
    effective_cutoff TEXT,
    spine_spec_version INTEGER NOT NULL DEFAULT 1,
    resolved_versions TEXT NOT NULL CHECK (json_valid(resolved_versions)),
    resolved_inputs TEXT NOT NULL CHECK (json_valid(resolved_inputs)),
    source_snapshot_ids TEXT NOT NULL CHECK (json_valid(source_snapshot_ids)),
    builder_version TEXT NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY (dataset_id) REFERENCES research_dataset_spec(dataset_id),
    FOREIGN KEY (spine_snapshot_id)
        REFERENCES research_spine_snapshot(spine_snapshot_id)
) STRICT;

INSERT INTO research_dataset_snapshot__v6 (
    snapshot_id, dataset_id, dataset_spec_version, spine_snapshot_id,
    snapshot_start, snapshot_end, row_count, data_path, manifest_hash,
    known_at_policy, effective_cutoff, spine_spec_version, resolved_versions,
    resolved_inputs, source_snapshot_ids, builder_version, created_at
)
SELECT
    CAST(snapshot_id AS TEXT),
    CAST(dataset_id AS TEXT),
    CAST(dataset_spec_version AS INTEGER),
    CAST(spine_snapshot_id AS TEXT),
    CAST(snapshot_start AS TEXT),
    CAST(snapshot_end AS TEXT),
    CAST(row_count AS INTEGER),
    CAST(data_path AS TEXT),
    CAST(manifest_hash AS TEXT),
    CAST(known_at_policy AS TEXT),
    NULLIF(CAST(effective_cutoff AS TEXT), ''),
    CAST(spine_spec_version AS INTEGER),
    _v6_ensure_json(resolved_versions, '{}'),
    _v6_ensure_json(resolved_inputs, '{}'),
    _v6_ensure_json(source_snapshot_ids, '[]'),
    CAST(builder_version AS TEXT),
    _v6_to_utc_z_req(created_at)
FROM research_dataset_snapshot;

CREATE TABLE next_day_plans__v6 (
    plan_id TEXT PRIMARY KEY,
    observation_date TEXT NOT NULL,
    created_at TEXT NOT NULL,
    payload_json TEXT NOT NULL CHECK (json_valid(payload_json))
) STRICT;

INSERT INTO next_day_plans__v6 (plan_id, observation_date, created_at, payload_json)
SELECT
    CAST(plan_id AS TEXT),
    CAST(observation_date AS TEXT),
    _v6_to_utc_z_req(created_at),
    CAST(payload_json AS TEXT)
FROM next_day_plan;

CREATE TABLE research_judgments__v6 (
    judgment_id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    payload_json TEXT NOT NULL CHECK (json_valid(payload_json))
) STRICT;

INSERT INTO research_judgments__v6 (judgment_id, created_at, payload_json)
SELECT
    CAST(judgment_id AS TEXT),
    _v6_to_utc_z_req(created_at),
    CAST(payload_json AS TEXT)
FROM research_judgment;

CREATE TABLE account_period_reviews__v6 (
    review_id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    payload_json TEXT NOT NULL CHECK (json_valid(payload_json))
) STRICT;

INSERT INTO account_period_reviews__v6 (review_id, created_at, payload_json)
SELECT
    CAST(review_id AS TEXT),
    _v6_to_utc_z_req(created_at),
    CAST(payload_json AS TEXT)
FROM account_period_review;

-- ---- R4 Risk, Alerts & Maintenance Markers ----

CREATE TABLE risk_events__v6 (
    event_id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL,
    sleeve_id TEXT NOT NULL,
    event_sequence INTEGER NOT NULL,
    event_type TEXT NOT NULL,
    payload_json TEXT NOT NULL CHECK (json_valid(payload_json)),
    occurred_at TEXT NOT NULL,
    UNIQUE (account_id, sleeve_id, event_sequence)
) STRICT;

INSERT INTO risk_events__v6 (
    event_id, account_id, sleeve_id, event_sequence,
    event_type, payload_json, occurred_at
)
SELECT
    CAST(event_id AS TEXT),
    CAST(account_id AS TEXT),
    CAST(sleeve_id AS TEXT),
    CAST(event_sequence AS INTEGER),
    CAST(event_type AS TEXT),
    CAST(payload_json AS TEXT),
    _v6_to_utc_z_req(occurred_at)
FROM risk_events;

CREATE TABLE risk_state_snapshots__v6 (
    snapshot_version INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id TEXT NOT NULL,
    sleeve_id TEXT NOT NULL,
    event_sequence INTEGER NOT NULL,
    snapshot_json TEXT NOT NULL CHECK (json_valid(snapshot_json)),
    UNIQUE (account_id, sleeve_id, event_sequence)
) STRICT;

INSERT INTO risk_state_snapshots__v6 (
    snapshot_version, account_id, sleeve_id, event_sequence, snapshot_json
)
SELECT
    CAST(snapshot_version AS INTEGER),
    CAST(account_id AS TEXT),
    CAST(sleeve_id AS TEXT),
    CAST(event_sequence AS INTEGER),
    CAST(snapshot_json AS TEXT)
FROM risk_state_snapshots;

CREATE TABLE daily_risk_reports__v6 (
    report_id TEXT PRIMARY KEY,
    strategy_id TEXT NOT NULL,
    account_id TEXT NOT NULL,
    sleeve_id TEXT NOT NULL,
    trade_date TEXT NOT NULL,
    projection_json TEXT NOT NULL CHECK (json_valid(projection_json)),
    created_at TEXT NOT NULL
) STRICT;

INSERT INTO daily_risk_reports__v6 (
    report_id, strategy_id, account_id, sleeve_id,
    trade_date, projection_json, created_at
)
SELECT
    CAST(report_id AS TEXT),
    CAST(strategy_id AS TEXT),
    CAST(account_id AS TEXT),
    CAST(sleeve_id AS TEXT),
    CAST(trade_date AS TEXT),
    CAST(projection_json AS TEXT),
    _v6_to_utc_z_req(created_at)
FROM daily_risk_reports;

CREATE TABLE alert_preferences__v6 (
    rule_key TEXT PRIMARY KEY,
    enabled INTEGER NOT NULL CHECK (enabled IN (0, 1)),
    macos_enabled INTEGER NOT NULL CHECK (macos_enabled IN (0, 1)),
    email_enabled INTEGER NOT NULL CHECK (email_enabled IN (0, 1)),
    cooldown_minutes INTEGER NOT NULL CHECK (cooldown_minutes >= 0),
    updated_at TEXT NOT NULL
) STRICT;

INSERT INTO alert_preferences__v6 (
    rule_key, enabled, macos_enabled, email_enabled,
    cooldown_minutes, updated_at
)
SELECT
    CAST(rule_key AS TEXT),
    CAST(enabled AS INTEGER),
    CAST(macos_enabled AS INTEGER),
    CAST(email_enabled AS INTEGER),
    CAST(cooldown_minutes AS INTEGER),
    _v6_to_utc_z_req(updated_at)
FROM alert_preferences;

CREATE TABLE workstation_maintenance_markers__v6 (
    marker_key TEXT PRIMARY KEY,
    completed_at TEXT NOT NULL
) STRICT;

INSERT INTO workstation_maintenance_markers__v6 (marker_key, completed_at)
SELECT CAST(marker_key AS TEXT), _v6_to_utc_z_req(completed_at)
FROM workstation_maintenance_markers;

-- ============ 3. Drop Old v5 Tables ============

DROP TABLE execution_audit;
DROP TABLE backtest_audit_batch;
DROP TABLE reconciliation_repair_actions;
DROP TABLE account_journal_events;
DROP TABLE account_journal_accounts;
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
DROP TABLE saved_comparison_evidences;
DROP TABLE private_research_notes;
DROP TABLE blind_replay_sessions;
DROP TABLE strategy_specs_v3;
DROP TABLE eod_signal_packages_v3;
DROP TABLE strategy_portfolio_members;
DROP TABLE strategy_portfolios;
DROP TABLE screener_watched_filters;
DROP TABLE screener_saved_runs;
DROP TABLE strategy_trial_counter;
DROP TABLE strategy_run;
DROP TABLE strategy_run_checkpoint;
DROP TABLE strategy_artifact;
DROP TABLE custom_factors;
DROP TABLE external_alpha_signals;
DROP TABLE universe_membership_observation;
DROP TABLE universe_constituent_prior_metadata;
DROP TABLE universe_constituent;
DROP TABLE universe_rebalance;
DROP TABLE universe;
DROP TABLE research_dataset_snapshot;
DROP TABLE research_spine_snapshot;
DROP TABLE research_dataset_spec;
DROP TABLE research_spine_spec;
DROP TABLE next_day_plan;
DROP TABLE research_judgment;
DROP TABLE account_period_review;
DROP TABLE risk_events;
DROP TABLE risk_state_snapshots;
DROP TABLE daily_risk_reports;
DROP TABLE alert_preferences;
DROP TABLE workstation_maintenance_markers;

-- ============ 4. Promote v6 Tables to Canonical Names ============

ALTER TABLE execution_audit__v6 RENAME TO execution_audit;
ALTER TABLE backtest_audit_batch__v6 RENAME TO backtest_audit_batch;
ALTER TABLE reconciliation_repair_actions__v6 RENAME TO reconciliation_repair_actions;
ALTER TABLE ledger_accounts__v6 RENAME TO ledger_accounts;
ALTER TABLE ledger_events__v6 RENAME TO ledger_events;
ALTER TABLE paper_sessions__v6 RENAME TO paper_sessions;
ALTER TABLE paper_session_mutations__v6 RENAME TO paper_session_mutations;
ALTER TABLE paper_executions__v6 RENAME TO paper_executions;
ALTER TABLE paper_reconciliations__v6 RENAME TO paper_reconciliations;
ALTER TABLE paper_auto_follow_bindings__v6 RENAME TO paper_auto_follow_bindings;
ALTER TABLE signal_execution_plans__v6 RENAME TO signal_execution_plans;
ALTER TABLE signal_plan_fill_legs__v6 RENAME TO signal_plan_fill_legs;
ALTER TABLE order_draft_batches__v6 RENAME TO order_draft_batches;
ALTER TABLE signal_vetoes__v6 RENAME TO signal_vetoes;
ALTER TABLE watchlist_items__v6 RENAME TO watchlist_items;
ALTER TABLE instrument_observations__v6 RENAME TO instrument_observations;
ALTER TABLE calendar_custom_events__v6 RENAME TO calendar_custom_events;
ALTER TABLE research_study_drafts__v6 RENAME TO research_study_drafts;
ALTER TABLE falsified_hypotheses__v6 RENAME TO falsified_hypotheses;
ALTER TABLE saved_comparison_evidence__v6 RENAME TO saved_comparison_evidence;
ALTER TABLE private_research_notes__v6 RENAME TO private_research_notes;
ALTER TABLE blind_replay_sessions__v6 RENAME TO blind_replay_sessions;
ALTER TABLE strategy_specs__v6 RENAME TO strategy_specs;
ALTER TABLE eod_signal_packages__v6 RENAME TO eod_signal_packages;
ALTER TABLE strategy_portfolios__v6 RENAME TO strategy_portfolios;
ALTER TABLE strategy_portfolio_members__v6 RENAME TO strategy_portfolio_members;
ALTER TABLE screener_watched_filters__v6 RENAME TO screener_watched_filters;
ALTER TABLE screener_saved_runs__v6 RENAME TO screener_saved_runs;
ALTER TABLE strategy_trial_counter__v6 RENAME TO strategy_trial_counter;
ALTER TABLE backtest_runs__v6 RENAME TO backtest_runs;
ALTER TABLE backtest_run_checkpoints__v6 RENAME TO backtest_run_checkpoints;
ALTER TABLE backtest_artifacts__v6 RENAME TO backtest_artifacts;
ALTER TABLE custom_factors__v6 RENAME TO custom_factors;
ALTER TABLE external_alpha_signals__v6 RENAME TO external_alpha_signals;
ALTER TABLE universes__v6 RENAME TO universes;
ALTER TABLE universe_constituents__v6 RENAME TO universe_constituents;
ALTER TABLE universe_membership_observations__v6 RENAME TO universe_membership_observations;
ALTER TABLE universe_constituent_prior_metadata__v6 RENAME TO universe_constituent_prior_metadata;
ALTER TABLE universe_rebalances__v6 RENAME TO universe_rebalances;
ALTER TABLE research_spine_spec__v6 RENAME TO research_spine_spec;
ALTER TABLE research_dataset_spec__v6 RENAME TO research_dataset_spec;
ALTER TABLE research_spine_snapshot__v6 RENAME TO research_spine_snapshot;
ALTER TABLE research_dataset_snapshot__v6 RENAME TO research_dataset_snapshot;
ALTER TABLE next_day_plans__v6 RENAME TO next_day_plans;
ALTER TABLE research_judgments__v6 RENAME TO research_judgments;
ALTER TABLE account_period_reviews__v6 RENAME TO account_period_reviews;
ALTER TABLE risk_events__v6 RENAME TO risk_events;
ALTER TABLE risk_state_snapshots__v6 RENAME TO risk_state_snapshots;
ALTER TABLE daily_risk_reports__v6 RENAME TO daily_risk_reports;
ALTER TABLE alert_preferences__v6 RENAME TO alert_preferences;
ALTER TABLE workstation_maintenance_markers__v6 RENAME TO workstation_maintenance_markers;

-- ============ 5. Recreate All Canonical & Generated-Column Indexes ============

CREATE INDEX idx_audit_run_date ON execution_audit(run_id, trade_date);
CREATE INDEX idx_audit_run_type ON execution_audit(run_id, record_type);
CREATE INDEX idx_audit_run_correlation ON execution_audit(run_id, correlation_id);
CREATE INDEX idx_audit_run_order ON execution_audit(run_id, order_id);
CREATE INDEX idx_audit_run_fill ON execution_audit(run_id, fill_id);

CREATE INDEX idx_reconciliation_repair_actions_report
    ON reconciliation_repair_actions(report_id, action_index);
CREATE INDEX idx_reconciliation_repair_actions_status
    ON reconciliation_repair_actions(status, trade_date);
CREATE INDEX idx_reconciliation_repair_actions_fill_mutation_claim
    ON reconciliation_repair_actions(action_type, status, account_id, trade_date, fill_id);

CREATE INDEX idx_ledger_events_account_seq
    ON ledger_events(account_id, event_seq);
CREATE INDEX idx_ledger_events_account_trade_date
    ON ledger_events(account_id, trade_date, event_seq);
CREATE INDEX idx_ledger_events_account_instrument
    ON ledger_events(account_id, instrument_id, trade_date);
CREATE INDEX idx_ledger_events_account_type
    ON ledger_events(account_id, event_type, trade_date);

CREATE INDEX idx_paper_sessions_account_date
    ON paper_sessions(account_id, trade_date, session_id);
CREATE INDEX idx_paper_sessions_strategy_status
    ON paper_sessions(strategy_id, status, trade_date);
CREATE INDEX idx_paper_executions_session_seq
    ON paper_executions(session_id, execution_seq);
CREATE INDEX idx_paper_auto_follow_strategy
    ON paper_auto_follow_bindings(strategy_id, auto_follow);

CREATE INDEX idx_signal_execution_plans_account_date
    ON signal_execution_plans(account_id, signal_date);
CREATE INDEX idx_signal_execution_plans_instrument_date
    ON signal_execution_plans(instrument_id, signal_date);
CREATE INDEX idx_signal_plan_fill_legs_plan_seq
    ON signal_plan_fill_legs(plan_id, leg_seq);
CREATE INDEX idx_order_draft_batches_account_date
    ON order_draft_batches(account_id, signal_date, updated_at DESC);
CREATE INDEX idx_signal_vetoes_date
    ON signal_vetoes(signal_date DESC, strategy_id);

CREATE INDEX idx_watchlist_items_sort
    ON watchlist_items(sort_order ASC, instrument_id ASC);
CREATE INDEX idx_instrument_observations_inst_ts
    ON instrument_observations(instrument_id, observation_ts DESC);
CREATE INDEX idx_calendar_custom_events_date
    ON calendar_custom_events(event_date ASC, event_id ASC);
CREATE INDEX idx_research_study_drafts_preset_updated
    ON research_study_drafts(preset_key, updated_at DESC);
CREATE INDEX idx_falsified_hypotheses_archived
    ON falsified_hypotheses(archived_date DESC, created_at DESC);
CREATE INDEX idx_saved_comparison_evidence_runs
    ON saved_comparison_evidence(baseline_run_id, variant_run_id, created_at DESC);
CREATE INDEX idx_private_research_notes_snapshot
    ON private_research_notes(snapshot_as_of_date DESC, subject_type, subject_id);
CREATE INDEX idx_blind_replay_sessions_account
    ON blind_replay_sessions(account_id, updated_at DESC);

CREATE INDEX idx_strategy_specs_state
    ON strategy_specs(state, updated_at DESC);
CREATE INDEX idx_eod_signal_packages_date
    ON eod_signal_packages(signal_date DESC, strategy_id);
CREATE INDEX idx_strategy_portfolio_members_strategy
    ON strategy_portfolio_members(strategy_id);
CREATE INDEX idx_screener_saved_runs_lookup
    ON screener_saved_runs(screener_id, spec_hash, trade_date DESC);

CREATE INDEX idx_backtest_runs_strategy_id ON backtest_runs(strategy_id);
CREATE INDEX idx_backtest_runs_status ON backtest_runs(status);
CREATE INDEX idx_backtest_runs_parent_run_id ON backtest_runs(parent_run_id);
CREATE INDEX idx_backtest_run_checkpoints_strategy_id
    ON backtest_run_checkpoints(strategy_id);
CREATE INDEX idx_backtest_run_checkpoints_completed_trade_date
    ON backtest_run_checkpoints(completed_trade_date);
CREATE INDEX idx_backtest_artifacts_strategy_id ON backtest_artifacts(strategy_id);
CREATE INDEX idx_backtest_artifacts_status ON backtest_artifacts(status);
CREATE INDEX idx_backtest_artifacts_run_kind
    ON backtest_artifacts(run_id, artifact_type, created_at DESC);

CREATE INDEX idx_custom_factors_updated_at ON custom_factors(updated_at DESC);

CREATE INDEX idx_universe_constituents_current
    ON universe_constituents(universe_id, instrument_id) WHERE effective_to IS NULL;
CREATE INDEX idx_universe_constituents_pit
    ON universe_constituents(universe_id, effective_from, effective_to);
CREATE INDEX idx_universe_rebalances_date
    ON universe_rebalances(universe_id, rebalance_date);

CREATE INDEX idx_research_spine_snapshot_lookup
    ON research_spine_snapshot(spine_id, created_at DESC);
CREATE INDEX idx_research_dataset_snapshot_lookup
    ON research_dataset_snapshot(dataset_id, created_at DESC);
CREATE INDEX idx_next_day_plans_recent
    ON next_day_plans(created_at DESC, plan_id DESC);
CREATE INDEX idx_next_day_plans_observation
    ON next_day_plans(observation_date DESC, created_at DESC, plan_id DESC);
CREATE INDEX idx_research_judgments_recent
    ON research_judgments(created_at DESC, judgment_id DESC);
CREATE INDEX idx_account_period_reviews_recent
    ON account_period_reviews(created_at DESC, review_id DESC);

CREATE INDEX idx_daily_risk_report_identity
    ON daily_risk_reports(strategy_id, trade_date, account_id, created_at, report_id);
