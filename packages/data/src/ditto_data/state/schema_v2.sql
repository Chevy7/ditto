-- Ditto Data Layer v2 Tier 2 Control Database Schema (data/state/ditto.sqlite)
-- Strictly 10 lightweight control tables (<50 MB WAL budget).
-- Market quotes, financial time-series, and large binary blobs are forbidden here.

PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS instrument_master (
    instrument_id INTEGER PRIMARY KEY,
    ts_code TEXT NOT NULL UNIQUE,
    ticker TEXT NOT NULL,
    name TEXT NOT NULL,
    asset_class TEXT NOT NULL CHECK (asset_class IN ('stock', 'etf', 'index', 'futures')),
    exchange TEXT NOT NULL,
    board TEXT,
    list_date TEXT,
    delist_date TEXT,
    is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
    etf_category TEXT,
    settlement_cycle INTEGER,
    limit_pct REAL,
    nav_lag_days INTEGER,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_instrument_master_asset_exchange
    ON instrument_master (asset_class, exchange, is_active);

CREATE INDEX IF NOT EXISTS idx_instrument_master_ticker
    ON instrument_master (ticker);

CREATE TABLE IF NOT EXISTS instrument_alias (
    alias_id INTEGER PRIMARY KEY AUTOINCREMENT,
    instrument_id INTEGER NOT NULL REFERENCES instrument_master(instrument_id),
    source TEXT NOT NULL,
    alias_code TEXT NOT NULL,
    effective_from TEXT NOT NULL,
    effective_to TEXT,
    UNIQUE (source, alias_code, effective_from)
);

CREATE INDEX IF NOT EXISTS idx_instrument_alias_lookup
    ON instrument_alias (alias_code, source, effective_from, effective_to);

CREATE TABLE IF NOT EXISTS trading_calendar (
    exchange TEXT NOT NULL,
    trade_date TEXT NOT NULL,
    is_open INTEGER NOT NULL CHECK (is_open IN (0, 1)),
    session_ordinal INTEGER,
    prev_open_date TEXT,
    next_open_date TEXT,
    PRIMARY KEY (exchange, trade_date)
);

CREATE INDEX IF NOT EXISTS idx_trading_calendar_open
    ON trading_calendar (exchange, is_open, trade_date);

CREATE TABLE IF NOT EXISTS lake_generations (
    lake_generation_id INTEGER PRIMARY KEY AUTOINCREMENT,
    dataset_key TEXT NOT NULL,
    partition_key TEXT NOT NULL,
    row_count INTEGER NOT NULL CHECK (row_count >= 0),
    checksum_sha256 TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'tushare',
    committed_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_lake_generations_dataset
    ON lake_generations (dataset_key, partition_key, lake_generation_id);

CREATE TABLE IF NOT EXISTS dataset_watermarks (
    dataset_key TEXT PRIMARY KEY,
    wave TEXT NOT NULL,
    latest_business_date TEXT,
    row_count INTEGER NOT NULL DEFAULT 0 CHECK (row_count >= 0),
    lake_generation_id INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL CHECK (
        status IN ('ready', 'degraded', 'empty_suspect', 'failed', 'optional_skip', 'pending')
    ),
    source TEXT NOT NULL DEFAULT 'tushare',
    degraded_reason TEXT,
    optional_skip INTEGER NOT NULL DEFAULT 0 CHECK (optional_skip IN (0, 1)),
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ingestion_runs (
    run_id TEXT PRIMARY KEY,
    wave TEXT NOT NULL,
    dataset_key TEXT NOT NULL,
    target_date TEXT,
    status TEXT NOT NULL CHECK (
        status IN ('running', 'success', 'empty_suspect', 'degraded', 'failed', 'skipped')
    ),
    source TEXT NOT NULL DEFAULT 'tushare',
    rows_fetched INTEGER NOT NULL DEFAULT 0 CHECK (rows_fetched >= 0),
    rows_written INTEGER NOT NULL DEFAULT 0 CHECK (rows_written >= 0),
    duration_ms REAL NOT NULL DEFAULT 0.0,
    error_message TEXT,
    started_at TEXT NOT NULL,
    finished_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_ingestion_runs_wave_started
    ON ingestion_runs (wave, started_at DESC);

CREATE INDEX IF NOT EXISTS idx_ingestion_runs_dataset_started
    ON ingestion_runs (dataset_key, started_at DESC);

CREATE TABLE IF NOT EXISTS dq_anomalies (
    anomaly_id INTEGER PRIMARY KEY AUTOINCREMENT,
    dataset_key TEXT NOT NULL,
    trade_date TEXT,
    instrument_id INTEGER,
    ts_code TEXT,
    severity TEXT NOT NULL CHECK (
        severity IN ('L1_REJECT_WRITE', 'L2_QUARANTINE_ROW', 'L3_DEGRADE_WITH_BADGE')
    ),
    rule_code TEXT NOT NULL,
    reason TEXT NOT NULL,
    disposition TEXT NOT NULL DEFAULT 'open' CHECK (
        disposition IN ('open', 'quarantined', 'resolved', 'ignored')
    ),
    detected_at TEXT NOT NULL,
    resolved_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_dq_anomalies_dataset_date
    ON dq_anomalies (dataset_key, trade_date, disposition);

CREATE TABLE IF NOT EXISTS historical_drift_log (
    drift_id INTEGER PRIMARY KEY AUTOINCREMENT,
    dataset_key TEXT NOT NULL,
    partition_key TEXT NOT NULL,
    business_date_min TEXT,
    business_date_max TEXT,
    rows_added INTEGER NOT NULL DEFAULT 0,
    rows_removed INTEGER NOT NULL DEFAULT 0,
    rows_modified INTEGER NOT NULL DEFAULT 0,
    sample_keys_json TEXT NOT NULL DEFAULT '[]',
    recorded_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_historical_drift_dataset
    ON historical_drift_log (dataset_key, recorded_at DESC);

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
