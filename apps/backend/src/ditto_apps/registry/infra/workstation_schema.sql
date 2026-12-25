-- Ditto RPO=0 Workstation Pure Baseline Schema (PRAGMA user_version = 9)
-- 52 ISO/IEC 11179-5 singular STRICT tables (8 WITHOUT ROWID) + 58 explicit indexes.
-- Fresh baseline (0 -> 9); active v8 -> v9 transactional upgrade; v1..v7 fail closed.

CREATE TABLE IF NOT EXISTS account_period_review (
    review_id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    payload_json TEXT NOT NULL CHECK (json_valid(payload_json))
) STRICT;

CREATE TABLE IF NOT EXISTS alert_preference (
    rule_key TEXT PRIMARY KEY,
    enabled INTEGER NOT NULL CHECK (enabled IN (0, 1)),
    macos_enabled INTEGER NOT NULL CHECK (macos_enabled IN (0, 1)),
    email_enabled INTEGER NOT NULL CHECK (email_enabled IN (0, 1)),
    cooldown_minutes INTEGER NOT NULL CHECK (cooldown_minutes >= 0),
    updated_at TEXT NOT NULL
) STRICT, WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS backtest_artifact (
    artifact_id TEXT PRIMARY KEY,
    strategy_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    artifact_type TEXT NOT NULL,
    file_path TEXT,
    metadata TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(metadata)),
    status TEXT NOT NULL DEFAULT 'active',
    created_at TEXT NOT NULL
) STRICT;

CREATE TABLE IF NOT EXISTS backtest_audit_batch (
    run_id TEXT PRIMARY KEY,
    payload_sha256 TEXT NOT NULL
) STRICT;

CREATE TABLE IF NOT EXISTS backtest_run (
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

CREATE TABLE IF NOT EXISTS backtest_run_checkpoint (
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

CREATE TABLE IF NOT EXISTS blind_replay_session (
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

CREATE TABLE IF NOT EXISTS custom_factor (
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

CREATE TABLE IF NOT EXISTS daily_risk_report (
    report_id TEXT PRIMARY KEY,
    strategy_id TEXT NOT NULL,
    account_id TEXT NOT NULL,
    sleeve_id TEXT NOT NULL,
    trade_date TEXT NOT NULL,
    projection_json TEXT NOT NULL CHECK (json_valid(projection_json)),
    created_at TEXT NOT NULL
) STRICT;

CREATE TABLE IF NOT EXISTS eod_signal_package (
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

CREATE TABLE IF NOT EXISTS external_alpha_signal (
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

CREATE TABLE IF NOT EXISTS falsified_hypothesis (
    hypothesis_id TEXT PRIMARY KEY,
    formula TEXT NOT NULL,
    universe_scope TEXT NOT NULL,
    evidence_summary TEXT NOT NULL,
    archived_date TEXT NOT NULL,
    created_at TEXT NOT NULL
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

CREATE TABLE IF NOT EXISTS ledger_account (
    account_id TEXT PRIMARY KEY,
    account_kind TEXT NOT NULL,
    account_name TEXT NOT NULL,
    opened_at TEXT NOT NULL,
    currency TEXT NOT NULL
) STRICT;

CREATE TABLE IF NOT EXISTS next_day_plan (
    plan_id TEXT PRIMARY KEY,
    observation_date TEXT NOT NULL,
    created_at TEXT NOT NULL,
    payload_json TEXT NOT NULL CHECK (json_valid(payload_json))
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

CREATE TABLE IF NOT EXISTS paper_auto_follow_binding (
    account_id TEXT PRIMARY KEY,
    strategy_id TEXT NOT NULL,
    auto_follow INTEGER NOT NULL DEFAULT 0 CHECK (auto_follow IN (0, 1)),
    price_mode TEXT NOT NULL DEFAULT 'next_open'
        CHECK (price_mode IN ('next_open', 'next_vwap')),
    slippage_bps REAL NOT NULL DEFAULT 2.0,
    updated_at TEXT NOT NULL
) STRICT, WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS paper_session (
    session_id TEXT PRIMARY KEY,
    revision INTEGER NOT NULL,
    payload_json TEXT NOT NULL CHECK (json_valid(payload_json)),
    account_id TEXT GENERATED ALWAYS AS (json_extract(payload_json, '$.account_id')) STORED,
    strategy_id TEXT GENERATED ALWAYS AS (json_extract(payload_json, '$.strategy_id')) STORED,
    trade_date TEXT GENERATED ALWAYS AS (json_extract(payload_json, '$.trade_date')) STORED,
    status TEXT GENERATED ALWAYS AS (json_extract(payload_json, '$.status')) STORED
) STRICT;

CREATE TABLE IF NOT EXISTS private_research_note (
    note_id TEXT PRIMARY KEY,
    snapshot_as_of_date TEXT NOT NULL,
    subject_type TEXT NOT NULL,
    subject_id TEXT NOT NULL,
    content TEXT NOT NULL,
    updated_at TEXT NOT NULL
) STRICT;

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

CREATE TABLE IF NOT EXISTS research_judgment (
    judgment_id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    payload_json TEXT NOT NULL CHECK (json_valid(payload_json))
) STRICT;

CREATE TABLE IF NOT EXISTS research_spine_spec (
    spine_id TEXT PRIMARY KEY,
    universe_id TEXT NOT NULL,
    calendar TEXT NOT NULL,
    grain TEXT NOT NULL,
    entity_key TEXT NOT NULL,
    description TEXT,
    created_at TEXT NOT NULL,
    version INTEGER NOT NULL DEFAULT 1
) STRICT;

CREATE TABLE IF NOT EXISTS research_study_draft (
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
            'all_target_regime', 'failed_only', 'inversion_pair', 'full'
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

CREATE TABLE IF NOT EXISTS risk_event (
    event_id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL,
    sleeve_id TEXT NOT NULL,
    event_sequence INTEGER NOT NULL,
    event_type TEXT NOT NULL,
    payload_json TEXT NOT NULL CHECK (json_valid(payload_json)),
    occurred_at TEXT NOT NULL,
    UNIQUE (account_id, sleeve_id, event_sequence)
) STRICT;

CREATE TABLE IF NOT EXISTS risk_state_snapshot (
    snapshot_version INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id TEXT NOT NULL,
    sleeve_id TEXT NOT NULL,
    event_sequence INTEGER NOT NULL,
    snapshot_json TEXT NOT NULL CHECK (json_valid(snapshot_json)),
    UNIQUE (account_id, sleeve_id, event_sequence)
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

CREATE TABLE IF NOT EXISTS screener_saved_run (
    run_id TEXT PRIMARY KEY,
    screener_id TEXT NOT NULL,
    spec_hash TEXT NOT NULL,
    trade_date TEXT NOT NULL,
    as_of_phase TEXT NOT NULL CHECK (as_of_phase IN ('PRE_OPEN', 'POST_CLOSE')),
    created_at TEXT NOT NULL,
    payload_json TEXT NOT NULL CHECK (json_valid(payload_json)),
    UNIQUE (screener_id, spec_hash, trade_date, as_of_phase)
) STRICT;

CREATE TABLE IF NOT EXISTS screener_watched_filter (
    screener_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    spec_hash TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    updated_at TEXT NOT NULL,
    payload_json TEXT NOT NULL CHECK (json_valid(payload_json))
) STRICT;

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

CREATE TABLE IF NOT EXISTS strategy_portfolio (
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

CREATE TABLE IF NOT EXISTS strategy_spec (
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

CREATE TABLE IF NOT EXISTS strategy_trial_counter (
    strategy_family TEXT PRIMARY KEY,
    trial_count INTEGER NOT NULL DEFAULT 0 CHECK (trial_count >= 0),
    sharpe_samples_json TEXT NOT NULL DEFAULT '[]'
        CHECK (json_valid(sharpe_samples_json)),
    best_sharpe REAL,
    updated_at TEXT NOT NULL
) STRICT;

CREATE TABLE IF NOT EXISTS strategy_trial_dedup (
    dedup_key TEXT PRIMARY KEY,
    strategy_family TEXT NOT NULL,
    trial_scope TEXT NOT NULL
        CHECK (trial_scope IN ('candidate', 'walk_forward_design')),
    recorded_trials INTEGER NOT NULL CHECK (recorded_trials >= 0),
    spec_fingerprint TEXT NOT NULL,
    first_recorded_at TEXT NOT NULL
) STRICT, WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS universe (
    universe_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    description TEXT,
    universe_type TEXT NOT NULL,
    source_ref TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT
) STRICT;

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

CREATE TABLE IF NOT EXISTS workstation_maintenance_marker (
    marker_key TEXT PRIMARY KEY,
    completed_at TEXT NOT NULL
) STRICT, WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS ledger_event (
    event_seq INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id TEXT NOT NULL UNIQUE,
    account_id TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    event_hash TEXT NOT NULL,
    payload_json TEXT NOT NULL CHECK (json_valid(payload_json)),
    trade_date TEXT GENERATED ALWAYS AS (json_extract(payload_json, '$.trade_date')) STORED,
    event_type TEXT GENERATED ALWAYS AS (json_extract(payload_json, '$.event_type')) STORED,
    instrument_id INTEGER GENERATED ALWAYS AS (json_extract(payload_json, '$.instrument_id')) STORED,
    ticker TEXT GENERATED ALWAYS AS (COALESCE(json_extract(payload_json, '$.ticker'), json_extract(payload_json, '$.ts_code'))) STORED,
    FOREIGN KEY (account_id) REFERENCES ledger_account(account_id),
    UNIQUE (account_id, idempotency_key)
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

CREATE TABLE IF NOT EXISTS paper_session_mutation (
    session_id TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    action TEXT NOT NULL,
    request_hash TEXT NOT NULL,
    payload_json TEXT NOT NULL CHECK (json_valid(payload_json)),
    PRIMARY KEY (session_id, idempotency_key),
    FOREIGN KEY (session_id) REFERENCES paper_session(session_id)
) STRICT;

CREATE TABLE IF NOT EXISTS research_dataset_spec (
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

CREATE TABLE IF NOT EXISTS research_spine_snapshot (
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

CREATE TABLE IF NOT EXISTS strategy_portfolio_member (
    portfolio_id TEXT NOT NULL,
    strategy_id TEXT NOT NULL,
    fixed_weight REAL,
    enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    PRIMARY KEY (portfolio_id, strategy_id),
    FOREIGN KEY (portfolio_id)
        REFERENCES strategy_portfolio(portfolio_id) ON DELETE CASCADE
) STRICT, WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS universe_constituent (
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

CREATE TABLE IF NOT EXISTS universe_rebalance (
    universe_id TEXT NOT NULL,
    rebalance_date TEXT NOT NULL,
    description TEXT,
    PRIMARY KEY (universe_id, rebalance_date),
    FOREIGN KEY (universe_id) REFERENCES universe(universe_id)
) STRICT, WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS research_dataset_snapshot (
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

CREATE TABLE IF NOT EXISTS universe_constituent_prior_metadata (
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

CREATE TABLE IF NOT EXISTS universe_membership_observation (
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

CREATE INDEX IF NOT EXISTS idx_account_period_review_recent
    ON account_period_review(created_at DESC, review_id DESC);

CREATE INDEX IF NOT EXISTS idx_backtest_artifact_run_kind
    ON backtest_artifact(run_id, artifact_type, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_backtest_artifact_status
    ON backtest_artifact(status);

CREATE INDEX IF NOT EXISTS idx_backtest_artifact_strategy_id
    ON backtest_artifact(strategy_id);

CREATE INDEX IF NOT EXISTS idx_backtest_run_inflight
    ON backtest_run(started_at ASC)
    WHERE status IN ('pending', 'running');

CREATE INDEX IF NOT EXISTS idx_backtest_run_parent_run_id
    ON backtest_run(parent_run_id);

CREATE INDEX IF NOT EXISTS idx_backtest_run_status
    ON backtest_run(status);

CREATE INDEX IF NOT EXISTS idx_backtest_run_strategy_id
    ON backtest_run(strategy_id);

CREATE INDEX IF NOT EXISTS idx_backtest_run_checkpoint_completed_trade_date
    ON backtest_run_checkpoint(completed_trade_date);

CREATE INDEX IF NOT EXISTS idx_backtest_run_checkpoint_strategy_id
    ON backtest_run_checkpoint(strategy_id);

CREATE INDEX IF NOT EXISTS idx_blind_replay_session_account
    ON blind_replay_session(account_id, updated_at DESC);

CREATE INDEX IF NOT EXISTS idx_calendar_custom_event_date
    ON calendar_custom_event(event_date ASC, event_id ASC);

CREATE INDEX IF NOT EXISTS idx_custom_factor_updated_at
    ON custom_factor(updated_at DESC);

CREATE INDEX IF NOT EXISTS idx_daily_risk_report_identity
    ON daily_risk_report(strategy_id, trade_date, account_id, created_at, report_id);

CREATE INDEX IF NOT EXISTS idx_eod_signal_package_date
    ON eod_signal_package(signal_date DESC, strategy_id);

CREATE INDEX IF NOT EXISTS idx_audit_run_correlation ON execution_audit(run_id, correlation_id);

CREATE INDEX IF NOT EXISTS idx_audit_run_date ON execution_audit(run_id, trade_date);

CREATE INDEX IF NOT EXISTS idx_audit_run_fill ON execution_audit(run_id, fill_id);

CREATE INDEX IF NOT EXISTS idx_audit_run_order ON execution_audit(run_id, order_id);

CREATE INDEX IF NOT EXISTS idx_audit_run_type ON execution_audit(run_id, record_type);

CREATE INDEX IF NOT EXISTS idx_falsified_hypothesis_archived
    ON falsified_hypothesis(archived_date DESC, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_instrument_observation_inst_ts
    ON instrument_observation(instrument_id, observation_ts DESC);

CREATE INDEX IF NOT EXISTS idx_next_day_plan_observation
    ON next_day_plan(observation_date DESC, created_at DESC, plan_id DESC);

CREATE INDEX IF NOT EXISTS idx_next_day_plan_recent
    ON next_day_plan(created_at DESC, plan_id DESC);

CREATE INDEX IF NOT EXISTS idx_order_draft_batch_account_date
    ON order_draft_batch(account_id, signal_date, updated_at DESC);

CREATE INDEX IF NOT EXISTS idx_paper_auto_follow_strategy
    ON paper_auto_follow_binding(strategy_id, auto_follow);

CREATE INDEX IF NOT EXISTS idx_paper_session_account_date
    ON paper_session(account_id, trade_date, session_id);

CREATE INDEX IF NOT EXISTS idx_paper_session_strategy_status
    ON paper_session(strategy_id, status, trade_date);

CREATE INDEX IF NOT EXISTS idx_private_research_note_snapshot
    ON private_research_note(snapshot_as_of_date DESC, subject_type, subject_id);

CREATE INDEX IF NOT EXISTS idx_reconciliation_repair_action_fill_mutation_claim
    ON reconciliation_repair_action(action_type, status, account_id, trade_date, fill_id);

CREATE INDEX IF NOT EXISTS idx_reconciliation_repair_action_report
    ON reconciliation_repair_action(report_id, action_index);

CREATE INDEX IF NOT EXISTS idx_reconciliation_repair_action_status
    ON reconciliation_repair_action(status, trade_date);

CREATE INDEX IF NOT EXISTS idx_reconciliation_repair_pending
    ON reconciliation_repair_action(account_id, trade_date)
    WHERE status = 'pending_review';

CREATE INDEX IF NOT EXISTS idx_research_judgment_recent
    ON research_judgment(created_at DESC, judgment_id DESC);

CREATE INDEX IF NOT EXISTS idx_research_study_draft_preset_updated
    ON research_study_draft(preset_key, updated_at DESC);

CREATE INDEX IF NOT EXISTS idx_saved_comparison_evidence_runs
    ON saved_comparison_evidence(baseline_run_id, variant_run_id, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_screener_saved_run_lookup
    ON screener_saved_run(screener_id, spec_hash, trade_date DESC);

CREATE INDEX IF NOT EXISTS idx_signal_execution_plan_account_date
    ON signal_execution_plan(account_id, signal_date);

CREATE INDEX IF NOT EXISTS idx_signal_execution_plan_instrument_date
    ON signal_execution_plan(instrument_id, signal_date);

CREATE INDEX IF NOT EXISTS idx_signal_veto_date
    ON signal_veto(signal_date DESC, strategy_id);

CREATE INDEX IF NOT EXISTS idx_strategy_spec_active
    ON strategy_spec(strategy_id, version DESC)
    WHERE state = 'active';

CREATE INDEX IF NOT EXISTS idx_strategy_spec_state
    ON strategy_spec(state, updated_at DESC);

CREATE INDEX IF NOT EXISTS idx_strategy_trial_dedup_family_scope
    ON strategy_trial_dedup (strategy_family, trial_scope);

CREATE INDEX IF NOT EXISTS idx_watchlist_item_sort
    ON watchlist_item(sort_order ASC, instrument_id ASC);

CREATE INDEX IF NOT EXISTS idx_ledger_event_account_instrument
    ON ledger_event(account_id, instrument_id, trade_date);

CREATE INDEX IF NOT EXISTS idx_ledger_event_account_seq
    ON ledger_event(account_id, event_seq);

CREATE INDEX IF NOT EXISTS idx_ledger_event_account_trade_date
    ON ledger_event(account_id, trade_date, event_seq);

CREATE INDEX IF NOT EXISTS idx_ledger_event_account_type
    ON ledger_event(account_id, event_type, trade_date);

CREATE INDEX IF NOT EXISTS idx_paper_execution_session_seq
    ON paper_execution(session_id, execution_seq);

CREATE INDEX IF NOT EXISTS idx_paper_reconciliation_session_seq
    ON paper_reconciliation(session_id, reconciliation_seq);

CREATE INDEX IF NOT EXISTS idx_research_dataset_spec_spine
    ON research_dataset_spec(spine_id);

CREATE INDEX IF NOT EXISTS idx_research_spine_snapshot_lookup
    ON research_spine_snapshot(spine_id, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_signal_plan_fill_leg_plan_seq
    ON signal_plan_fill_leg(plan_id, leg_seq);

CREATE INDEX IF NOT EXISTS idx_strategy_portfolio_member_strategy
    ON strategy_portfolio_member(strategy_id);

CREATE INDEX IF NOT EXISTS idx_universe_constituent_current
    ON universe_constituent(universe_id, instrument_id)
    WHERE effective_to IS NULL;

CREATE INDEX IF NOT EXISTS idx_universe_constituent_pit
    ON universe_constituent(universe_id, effective_from, effective_to);

CREATE INDEX IF NOT EXISTS idx_research_dataset_snapshot_lookup
    ON research_dataset_snapshot(dataset_id, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_research_dataset_snapshot_spine_snapshot
    ON research_dataset_snapshot(spine_snapshot_id);
