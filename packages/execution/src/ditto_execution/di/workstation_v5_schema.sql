-- Ditto ADR 0024 Workstation RPO=0 SQLite Migration v5
-- 1. Repatriates the 4 user-authored tables from retired ditto.sqlite
--    (strategy_trial_counter, signal_vetoes, custom_factors, external_alpha_signals).
-- 2. Consolidates all active workstation/strategy/research/risk/universe runtime tables
--    so legacy data/metadata/metadata.sqlite (and its ~1.1M v1 zombie rows) is fully retired.

-- ============ Repatriated User-Authored Research & Veto Tables ============

CREATE TABLE IF NOT EXISTS strategy_trial_counter (
    strategy_family TEXT PRIMARY KEY,
    trial_count INTEGER NOT NULL DEFAULT 0 CHECK (trial_count >= 0),
    sharpe_samples_json TEXT NOT NULL DEFAULT '[]',
    best_sharpe REAL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS signal_vetoes (
    veto_id TEXT PRIMARY KEY,
    signal_id TEXT NOT NULL,
    strategy_id TEXT NOT NULL,
    signal_date TEXT NOT NULL,
    instrument_id INTEGER NOT NULL,
    ts_code TEXT NOT NULL DEFAULT '',
    direction TEXT NOT NULL CHECK (direction IN ('buy', 'sell')),
    signal_weight REAL NOT NULL CHECK (signal_weight >= 0.0),
    reference_price REAL NOT NULL CHECK (reference_price > 0.0),
    veto_reason_code TEXT NOT NULL,
    veto_tags_json TEXT NOT NULL DEFAULT '[]',
    note TEXT NOT NULL DEFAULT '',
    account_id TEXT,
    created_at TEXT NOT NULL,
    UNIQUE (signal_id, instrument_id)
);

CREATE INDEX IF NOT EXISTS idx_signal_vetoes_date
    ON signal_vetoes (signal_date DESC, strategy_id);

CREATE TABLE IF NOT EXISTS custom_factors (
    factor_id TEXT PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    expression TEXT NOT NULL,
    asset_class TEXT NOT NULL DEFAULT 'stock' CHECK (asset_class IN ('stock', 'etf')),
    category TEXT NOT NULL DEFAULT 'custom',
    description TEXT NOT NULL DEFAULT '',
    tags_json TEXT NOT NULL DEFAULT '[]',
    last_ic REAL,
    last_icir REAL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_custom_factors_updated_at
    ON custom_factors (updated_at DESC);

CREATE TABLE IF NOT EXISTS external_alpha_signals (
    signal_name TEXT PRIMARY KEY,
    storage_path TEXT NOT NULL,
    file_format TEXT NOT NULL CHECK (file_format IN ('parquet', 'csv')),
    asset_class TEXT NOT NULL DEFAULT 'stock' CHECK (asset_class IN ('stock', 'etf')),
    description TEXT NOT NULL DEFAULT '',
    row_count INTEGER NOT NULL DEFAULT 0 CHECK (row_count >= 0),
    instrument_count INTEGER NOT NULL DEFAULT 0 CHECK (instrument_count >= 0),
    min_trade_date TEXT,
    max_trade_date TEXT,
    has_available_at INTEGER NOT NULL DEFAULT 0 CHECK (has_available_at IN (0, 1)),
    checksum_sha256 TEXT NOT NULL DEFAULT '',
    registered_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

-- ============ Active V3 Signals & Screener Runs ============

CREATE TABLE IF NOT EXISTS screener_saved_runs (
    run_id TEXT PRIMARY KEY,
    screener_id TEXT NOT NULL,
    spec_hash TEXT NOT NULL,
    trade_date TEXT NOT NULL,
    as_of_phase TEXT NOT NULL CHECK (as_of_phase IN ('PRE_OPEN', 'POST_CLOSE')),
    created_at TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    UNIQUE (screener_id, spec_hash, trade_date, as_of_phase)
);

CREATE INDEX IF NOT EXISTS idx_screener_saved_runs_lookup
    ON screener_saved_runs (screener_id, spec_hash, trade_date DESC);

CREATE TABLE IF NOT EXISTS eod_signal_packages_v3 (
    package_id TEXT PRIMARY KEY,
    strategy_id TEXT NOT NULL,
    strategy_version INTEGER NOT NULL,
    signal_date TEXT NOT NULL,
    intended_trade_date TEXT NOT NULL,
    spec_hash TEXT NOT NULL,
    created_at TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    UNIQUE (strategy_id, strategy_version, signal_date)
);

CREATE INDEX IF NOT EXISTS idx_eod_signal_packages_v3_date
    ON eod_signal_packages_v3 (signal_date DESC, strategy_id);

-- ============ User-Defined Universes ============

CREATE TABLE IF NOT EXISTS universe (
    universe_id     TEXT PRIMARY KEY,
    name            TEXT NOT NULL,
    description     TEXT,
    universe_type   TEXT NOT NULL,
    source_ref      TEXT,
    created_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at      TIMESTAMP
);

CREATE TABLE IF NOT EXISTS universe_constituent (
    universe_id     TEXT NOT NULL,
    instrument_id   INTEGER NOT NULL,
    effective_from  DATE NOT NULL,
    effective_to    DATE,
    weight          REAL DEFAULT 1.0,
    source          TEXT,
    source_ticker   TEXT,
    created_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (universe_id, instrument_id, effective_from),
    FOREIGN KEY (universe_id) REFERENCES universe(universe_id)
);

CREATE TABLE IF NOT EXISTS universe_membership_observation (
    universe_id TEXT NOT NULL,
    instrument_id INTEGER NOT NULL,
    effective_from DATE NOT NULL,
    known_at TEXT,
    known_at_source TEXT,
    effective_to_known_at TEXT,
    effective_to_known_at_source TEXT,
    roster_asof DATE,
    same_day_history TEXT NOT NULL DEFAULT '[]',
    PRIMARY KEY (universe_id, instrument_id, effective_from),
    FOREIGN KEY (universe_id, instrument_id, effective_from)
        REFERENCES universe_constituent(universe_id, instrument_id, effective_from)
        ON DELETE CASCADE,
    CHECK ((known_at IS NULL) = (known_at_source IS NULL)),
    CHECK ((effective_to_known_at IS NULL) = (effective_to_known_at_source IS NULL)),
    CHECK (known_at IS NOT NULL OR effective_to_known_at IS NOT NULL
        OR roster_asof IS NOT NULL),
    CHECK (json_valid(same_day_history) AND json_type(same_day_history) = 'array')
);

CREATE TABLE IF NOT EXISTS universe_constituent_prior_metadata (
    universe_id TEXT NOT NULL,
    instrument_id INTEGER NOT NULL,
    membership_from DATE NOT NULL,
    effective_to DATE NOT NULL,
    weight REAL,
    source TEXT,
    source_ticker TEXT,
    PRIMARY KEY (universe_id, instrument_id, membership_from, effective_to),
    FOREIGN KEY (universe_id, instrument_id, membership_from)
        REFERENCES universe_constituent(universe_id, instrument_id, effective_from)
        ON DELETE CASCADE,
    CHECK (effective_to > membership_from)
);

CREATE INDEX IF NOT EXISTS idx_constituent_current
    ON universe_constituent(universe_id, instrument_id) WHERE effective_to IS NULL;

CREATE INDEX IF NOT EXISTS idx_constituent_pit
    ON universe_constituent(universe_id, effective_from, effective_to);

CREATE TABLE IF NOT EXISTS universe_rebalance (
    universe_id TEXT NOT NULL,
    rebalance_date DATE NOT NULL,
    description TEXT,
    PRIMARY KEY (universe_id, rebalance_date),
    FOREIGN KEY (universe_id) REFERENCES universe(universe_id)
);

CREATE INDEX IF NOT EXISTS idx_rebalance_date
    ON universe_rebalance(universe_id, rebalance_date);

-- ============ Strategy Control-Plane & Backtest Run Tables ============

CREATE TABLE IF NOT EXISTS strategy_spec (
    strategy_id       TEXT NOT NULL,
    version           INTEGER NOT NULL,
    name              TEXT NOT NULL,
    spec_json         TEXT NOT NULL,
    spec_hash         TEXT NOT NULL DEFAULT '',
    parent_version    INTEGER,
    tags              TEXT NOT NULL DEFAULT '',
    created_at        TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (strategy_id, version)
);

CREATE INDEX IF NOT EXISTS idx_spec_strategy_id ON strategy_spec(strategy_id);
CREATE INDEX IF NOT EXISTS idx_spec_hash ON strategy_spec(spec_hash);

CREATE TABLE IF NOT EXISTS strategy_spec_state (
    strategy_id TEXT NOT NULL,
    version     INTEGER NOT NULL,
    state       TEXT NOT NULL DEFAULT 'draft'
        CHECK (state IN ('draft', 'published', 'archived')),
    PRIMARY KEY (strategy_id, version)
);

CREATE TABLE IF NOT EXISTS strategy_active_pointer (
    strategy_id      TEXT PRIMARY KEY,
    active_version   INTEGER NOT NULL,
    pointer_revision INTEGER NOT NULL DEFAULT 1,
    updated_at       TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS strategy_mutation_receipt (
    event_id     TEXT PRIMARY KEY,
    strategy_id  TEXT NOT NULL,
    operation_id TEXT NOT NULL,
    request_hash TEXT NOT NULL,
    version      INTEGER NOT NULL,
    receipt_json TEXT NOT NULL,
    created_at   TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS strategy_artifact (
    artifact_id       TEXT PRIMARY KEY,
    strategy_id       TEXT NOT NULL,
    run_id            TEXT NOT NULL,
    artifact_type     TEXT NOT NULL,
    file_path         TEXT NOT NULL DEFAULT '',
    metadata          TEXT NOT NULL DEFAULT '{}',
    status            TEXT NOT NULL DEFAULT 'active',
    created_at        TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_artifact_strategy_id
    ON strategy_artifact(strategy_id);
CREATE INDEX IF NOT EXISTS idx_artifact_status
    ON strategy_artifact(status);
CREATE INDEX IF NOT EXISTS idx_artifact_run_kind
    ON strategy_artifact(run_id, artifact_type, created_at DESC);

CREATE TABLE IF NOT EXISTS strategy_run (
    run_id            TEXT PRIMARY KEY,
    strategy_id       TEXT NOT NULL,
    strategy_version  TEXT NOT NULL DEFAULT '',
    mode              TEXT NOT NULL DEFAULT 'backtest',
    status            TEXT NOT NULL DEFAULT 'pending',
    started_at        TEXT NOT NULL DEFAULT '',
    completed_at      TEXT NOT NULL DEFAULT '',
    error_message     TEXT NOT NULL DEFAULT '',
    parent_run_id     TEXT NOT NULL DEFAULT '',
    progress_pct      REAL NOT NULL DEFAULT 0.0,
    current_step      TEXT NOT NULL DEFAULT '',
    completed_days    INTEGER NOT NULL DEFAULT 0,
    total_days        INTEGER NOT NULL DEFAULT 0,
    config_json       TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_strategy_run_strategy_id
    ON strategy_run(strategy_id);
CREATE INDEX IF NOT EXISTS idx_strategy_run_status
    ON strategy_run(status);
CREATE INDEX IF NOT EXISTS idx_strategy_run_parent_run_id
    ON strategy_run(parent_run_id);

CREATE TABLE IF NOT EXISTS strategy_run_checkpoint (
    run_id                TEXT PRIMARY KEY,
    strategy_id           TEXT NOT NULL,
    strategy_version      TEXT NOT NULL DEFAULT '',
    mode                  TEXT NOT NULL DEFAULT 'backtest',
    completed_trade_date  TEXT NOT NULL,
    resume_from           TEXT,
    completed_days        INTEGER NOT NULL DEFAULT 0,
    total_days            INTEGER NOT NULL DEFAULT 0,
    nav                   REAL NOT NULL DEFAULT 0.0,
    order_count           INTEGER NOT NULL DEFAULT 0,
    fill_count            INTEGER NOT NULL DEFAULT 0,
    account_state_json    TEXT NOT NULL DEFAULT '',
    account_state_hash    TEXT NOT NULL DEFAULT '',
    settlement_state_json TEXT NOT NULL DEFAULT '',
    settlement_state_hash TEXT NOT NULL DEFAULT '',
    runtime_state_json    TEXT NOT NULL DEFAULT '',
    runtime_state_hash    TEXT NOT NULL DEFAULT '',
    updated_at            TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_strategy_run_checkpoint_strategy_id
    ON strategy_run_checkpoint(strategy_id);
CREATE INDEX IF NOT EXISTS idx_strategy_run_checkpoint_completed_trade_date
    ON strategy_run_checkpoint(completed_trade_date);

-- ============ Derived / Factor Evaluation Runtime Tables ============

CREATE TABLE IF NOT EXISTS derived_spec (
    derived_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    role TEXT NOT NULL,
    materialization_profile TEXT NOT NULL,
    spec_hash TEXT NOT NULL,
    spec_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (derived_id, version)
);

CREATE TABLE IF NOT EXISTS derived_version (
    derived_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    status TEXT NOT NULL,
    engine_version TEXT NOT NULL,
    is_online INTEGER NOT NULL,
    is_primary INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT,
    PRIMARY KEY (derived_id, version)
);

CREATE TABLE IF NOT EXISTS derived_run (
    run_id TEXT PRIMARY KEY,
    derived_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    mode TEXT NOT NULL,
    trigger TEXT NOT NULL,
    request_start TEXT NOT NULL,
    request_end TEXT NOT NULL,
    compute_start TEXT NOT NULL,
    compute_end TEXT NOT NULL,
    source_snapshot_id TEXT,
    status TEXT NOT NULL,
    rows_written INTEGER NOT NULL,
    partitions_written TEXT NOT NULL,
    error_message TEXT,
    created_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_derived_run_lookup
    ON derived_run(derived_id, version, created_at DESC);

CREATE TABLE IF NOT EXISTS derived_partition (
    run_id TEXT NOT NULL,
    derived_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    partition_key TEXT NOT NULL,
    partition_path TEXT NOT NULL,
    row_count INTEGER NOT NULL,
    checksum TEXT,
    written_at TEXT NOT NULL,
    PRIMARY KEY (run_id, partition_key)
);

CREATE TABLE IF NOT EXISTS derived_checkpoint (
    derived_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    partition_key TEXT NOT NULL,
    status TEXT NOT NULL,
    rows_written INTEGER NOT NULL,
    checksum TEXT,
    error_message TEXT,
    started_at TEXT NOT NULL,
    completed_at TEXT,
    PRIMARY KEY (derived_id, version, partition_key)
);

CREATE TABLE IF NOT EXISTS derived_dependency (
    derived_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    dependency_kind TEXT NOT NULL,
    dependency_ref TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (derived_id, version, dependency_kind, dependency_ref)
);

CREATE INDEX IF NOT EXISTS idx_derived_dependency_ref
    ON derived_dependency(dependency_ref);

CREATE TABLE IF NOT EXISTS derived_state (
    derived_id TEXT PRIMARY KEY,
    active_version INTEGER,
    coverage_start TEXT,
    coverage_end TEXT,
    watermark TEXT,
    latest_run_id TEXT,
    latest_run_status TEXT,
    total_rows INTEGER NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS compiled_expression_cache (
    cache_key TEXT PRIMARY KEY,
    derived_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    compiler_fingerprint TEXT NOT NULL,
    compile_input_hash TEXT NOT NULL,
    analysis_json TEXT NOT NULL,
    compile_identity_json TEXT NOT NULL,
    expression_repr TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS compiled_expression_operator (
    cache_key TEXT NOT NULL,
    operator_name TEXT NOT NULL,
    operator_version TEXT NOT NULL,
    PRIMARY KEY (cache_key, operator_name)
);

CREATE TABLE IF NOT EXISTS derived_spec_operator (
    derived_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    operator_name TEXT NOT NULL,
    operator_version TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (derived_id, version, operator_name)
);

CREATE TABLE IF NOT EXISTS factor_evaluation_run (
    run_id       TEXT PRIMARY KEY,
    factor_id    TEXT NOT NULL,
    created_at   TEXT NOT NULL,
    payload_hash TEXT NOT NULL,
    payload_json TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_factor_evaluation_run_factor
    ON factor_evaluation_run(factor_id, created_at DESC, run_id DESC);

CREATE TABLE IF NOT EXISTS factor_evaluation_idempotency (
    operation_id TEXT NOT NULL,
    key_hash     TEXT NOT NULL,
    request_hash TEXT NOT NULL,
    run_id       TEXT NOT NULL,
    PRIMARY KEY (operation_id, key_hash)
);

-- ============ Research Control-Plane & Personal Review Tables ============

CREATE TABLE IF NOT EXISTS research_spine_spec (
    spine_id TEXT PRIMARY KEY,
    universe_id TEXT NOT NULL,
    calendar TEXT NOT NULL,
    grain TEXT NOT NULL,
    entity_key TEXT NOT NULL,
    description TEXT,
    created_at TEXT NOT NULL,
    version INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS research_dataset_spec (
    dataset_id TEXT PRIMARY KEY,
    spine_id TEXT NOT NULL,
    derived_ids TEXT NOT NULL,
    join_policy TEXT NOT NULL,
    known_at_policy TEXT NOT NULL,
    late_arrival_policy TEXT NOT NULL,
    description TEXT,
    created_at TEXT NOT NULL,
    version INTEGER NOT NULL DEFAULT 1,
    FOREIGN KEY (spine_id) REFERENCES research_spine_spec(spine_id)
);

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
);

CREATE INDEX IF NOT EXISTS idx_research_spine_snapshot_lookup
    ON research_spine_snapshot(spine_id, created_at DESC);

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
    resolved_versions TEXT NOT NULL,
    resolved_inputs TEXT NOT NULL,
    source_snapshot_ids TEXT NOT NULL,
    builder_version TEXT NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY (dataset_id) REFERENCES research_dataset_spec(dataset_id),
    FOREIGN KEY (spine_snapshot_id)
        REFERENCES research_spine_snapshot(spine_snapshot_id)
);

CREATE INDEX IF NOT EXISTS idx_research_dataset_snapshot_lookup
    ON research_dataset_snapshot(dataset_id, created_at DESC);

CREATE TABLE IF NOT EXISTS next_day_plan (
    plan_id           TEXT PRIMARY KEY,
    observation_date  TEXT NOT NULL,
    created_at        TEXT NOT NULL,
    payload_json      TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_next_day_plan_recent
    ON next_day_plan(created_at DESC, plan_id DESC);

CREATE INDEX IF NOT EXISTS idx_next_day_plan_observation
    ON next_day_plan(observation_date DESC, created_at DESC, plan_id DESC);

CREATE TABLE IF NOT EXISTS research_judgment (
    judgment_id    TEXT PRIMARY KEY,
    created_at     TEXT NOT NULL,
    payload_json   TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_research_judgment_recent
    ON research_judgment(created_at DESC, judgment_id DESC);

CREATE TABLE IF NOT EXISTS account_period_review (
    review_id    TEXT PRIMARY KEY,
    created_at   TEXT NOT NULL,
    payload_json TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_account_period_review_recent
    ON account_period_review(created_at DESC, review_id DESC);

-- ============ R4 Risk Persistence & Data Catalog/Lineage ============

CREATE TABLE IF NOT EXISTS risk_events (
    event_id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL,
    sleeve_id TEXT NOT NULL,
    event_sequence INTEGER NOT NULL,
    event_type TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    occurred_at TEXT NOT NULL,
    UNIQUE(account_id, sleeve_id, event_sequence)
);

CREATE TABLE IF NOT EXISTS risk_state_snapshots (
    snapshot_version INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id TEXT NOT NULL,
    sleeve_id TEXT NOT NULL,
    event_sequence INTEGER NOT NULL,
    snapshot_json TEXT NOT NULL,
    UNIQUE(account_id, sleeve_id, event_sequence)
);

CREATE TABLE IF NOT EXISTS daily_risk_reports (
    report_id TEXT PRIMARY KEY,
    strategy_id TEXT NOT NULL,
    account_id TEXT NOT NULL,
    sleeve_id TEXT NOT NULL,
    trade_date TEXT NOT NULL,
    projection_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_daily_risk_report_identity
    ON daily_risk_reports(strategy_id, trade_date, account_id, created_at, report_id);

CREATE TABLE IF NOT EXISTS data_catalog_entries (
    asset_namespace TEXT NOT NULL,
    asset_dataset_id TEXT NOT NULL,
    asset_partition_keys TEXT NOT NULL,
    storage_uri TEXT NOT NULL,
    schema_hash TEXT NOT NULL,
    schema_version TEXT,
    schema_columns TEXT,
    schema_row_count INTEGER,
    schema_created_at TEXT,
    source TEXT NOT NULL,
    freshness_at TEXT NOT NULL,
    source_snapshot_id TEXT,
    PRIMARY KEY (
        asset_namespace,
        asset_dataset_id,
        asset_partition_keys
    )
);

CREATE INDEX IF NOT EXISTS idx_data_catalog_entries_namespace
    ON data_catalog_entries(asset_namespace);

CREATE TABLE IF NOT EXISTS data_lineage_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    operation TEXT NOT NULL,
    timestamp TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS data_lineage_inputs (
    event_id INTEGER NOT NULL,
    position INTEGER NOT NULL,
    asset_namespace TEXT NOT NULL,
    asset_dataset_id TEXT NOT NULL,
    asset_partition_keys TEXT NOT NULL,
    role TEXT NOT NULL,
    PRIMARY KEY (event_id, position),
    FOREIGN KEY (event_id)
        REFERENCES data_lineage_events(id)
        ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_data_lineage_inputs_asset
    ON data_lineage_inputs(
        asset_namespace,
        asset_dataset_id,
        asset_partition_keys
    );

CREATE TABLE IF NOT EXISTS data_lineage_outputs (
    event_id INTEGER NOT NULL,
    position INTEGER NOT NULL,
    asset_namespace TEXT NOT NULL,
    asset_dataset_id TEXT NOT NULL,
    asset_partition_keys TEXT NOT NULL,
    role TEXT NOT NULL,
    PRIMARY KEY (event_id, position),
    FOREIGN KEY (event_id)
        REFERENCES data_lineage_events(id)
        ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_data_lineage_outputs_asset
    ON data_lineage_outputs(
        asset_namespace,
        asset_dataset_id,
        asset_partition_keys
    );

-- ============ One-Time Workstation Maintenance Markers ============

CREATE TABLE IF NOT EXISTS workstation_maintenance_markers (
    marker_key TEXT PRIMARY KEY,
    completed_at TEXT NOT NULL
);
