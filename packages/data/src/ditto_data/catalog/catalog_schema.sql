-- Ditto Rebuildable Data Lake Catalog Pure Baseline Schema (PRAGMA user_version = 2)
-- 6 singular STRICT tables (1 WITHOUT ROWID) + 8 explicit indexes:
--   lake_generation, dataset_watermark, ingestion_run,
--   dq_anomaly, historical_drift_log, alert_dispatch_log.

CREATE TABLE IF NOT EXISTS alert_dispatch_log (
    dispatch_id INTEGER PRIMARY KEY AUTOINCREMENT,
    rule_key TEXT NOT NULL,
    subject_key TEXT NOT NULL,
    trade_date TEXT NOT NULL,
    channel TEXT NOT NULL,
    severity TEXT NOT NULL,
    status TEXT NOT NULL,
    title TEXT NOT NULL,
    body TEXT NOT NULL,
    dispatched_at TEXT NOT NULL
) STRICT;

CREATE TABLE IF NOT EXISTS dataset_watermark (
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
) STRICT, WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS dq_anomaly (
    anomaly_id INTEGER PRIMARY KEY AUTOINCREMENT,
    dataset_key TEXT NOT NULL,
    trade_date TEXT,
    instrument_id INTEGER,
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
) STRICT;

CREATE TABLE IF NOT EXISTS historical_drift_log (
    drift_id INTEGER PRIMARY KEY AUTOINCREMENT,
    dataset_key TEXT NOT NULL,
    partition_key TEXT NOT NULL,
    business_date_min TEXT,
    business_date_max TEXT,
    rows_added INTEGER NOT NULL DEFAULT 0,
    rows_removed INTEGER NOT NULL DEFAULT 0,
    rows_modified INTEGER NOT NULL DEFAULT 0,
    sample_keys_json TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(sample_keys_json)),
    recorded_at TEXT NOT NULL
) STRICT;

CREATE TABLE IF NOT EXISTS ingestion_run (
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
) STRICT;

CREATE TABLE IF NOT EXISTS lake_generation (
    lake_generation_id INTEGER PRIMARY KEY AUTOINCREMENT,
    dataset_key TEXT NOT NULL,
    partition_key TEXT NOT NULL,
    row_count INTEGER NOT NULL CHECK (row_count >= 0),
    checksum_sha256 TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'tushare',
    committed_at TEXT NOT NULL
) STRICT;

CREATE INDEX IF NOT EXISTS idx_alert_dispatch_log_dedup
    ON alert_dispatch_log (rule_key, subject_key, trade_date, channel);

CREATE INDEX IF NOT EXISTS idx_alert_dispatch_log_dispatched_at
    ON alert_dispatch_log (dispatched_at DESC);

CREATE INDEX IF NOT EXISTS idx_dq_anomaly_dataset_date
    ON dq_anomaly (dataset_key, trade_date, disposition);

CREATE INDEX IF NOT EXISTS idx_dq_anomaly_open
    ON dq_anomaly (severity, detected_at DESC)
    WHERE disposition = 'open';

CREATE INDEX IF NOT EXISTS idx_historical_drift_dataset
    ON historical_drift_log (dataset_key, recorded_at DESC);

CREATE INDEX IF NOT EXISTS idx_ingestion_run_dataset_started
    ON ingestion_run (dataset_key, started_at DESC);

CREATE INDEX IF NOT EXISTS idx_ingestion_run_wave_started
    ON ingestion_run (wave, started_at DESC);

CREATE INDEX IF NOT EXISTS idx_lake_generation_latest
    ON lake_generation (dataset_key, partition_key, lake_generation_id DESC);
