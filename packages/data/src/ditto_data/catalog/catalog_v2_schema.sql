-- Ditto Phase G5A / local-221 v2 Rebuildable Data Lake Catalog Migration
-- Upgrades lake_catalog.sqlite from v1 (4 plural + 2 singular non-STRICT tables)
-- to v2 (6 singular STRICT tables):
--   1. lake_generation (STRICT + descending latest index + orphan 'all' cleanup)
--   2. dataset_watermark (STRICT, WITHOUT ROWID)
--   3. ingestion_run (STRICT)
--   4. dq_anomaly (STRICT, drops vendor ts_code, adds open partial index)
--   5. historical_drift_log (STRICT + CHECK (json_valid(sample_keys_json)))
--   6. alert_dispatch_log (STRICT)

CREATE TABLE lake_generation (
    lake_generation_id INTEGER PRIMARY KEY AUTOINCREMENT,
    dataset_key TEXT NOT NULL,
    partition_key TEXT NOT NULL,
    row_count INTEGER NOT NULL CHECK (row_count >= 0),
    checksum_sha256 TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'tushare',
    committed_at TEXT NOT NULL
) STRICT;

INSERT INTO lake_generation (
    lake_generation_id,
    dataset_key,
    partition_key,
    row_count,
    checksum_sha256,
    source,
    committed_at
)
SELECT
    CAST(lake_generation_id AS INTEGER),
    CAST(dataset_key AS TEXT),
    CAST(partition_key AS TEXT),
    CAST(row_count AS INTEGER),
    CAST(checksum_sha256 AS TEXT),
    CAST(source AS TEXT),
    CAST(committed_at AS TEXT)
FROM lake_generations
WHERE NOT (
    partition_key = 'all'
    AND EXISTS (
        SELECT 1
        FROM lake_generations AS g2
        WHERE g2.dataset_key = lake_generations.dataset_key
          AND g2.partition_key GLOB '[0-9][0-9][0-9][0-9]'
    )
);

CREATE TABLE dataset_watermark (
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

INSERT INTO dataset_watermark (
    dataset_key,
    wave,
    latest_business_date,
    row_count,
    lake_generation_id,
    status,
    source,
    degraded_reason,
    optional_skip,
    updated_at
)
SELECT
    CAST(dataset_key AS TEXT),
    CAST(wave AS TEXT),
    NULLIF(CAST(latest_business_date AS TEXT), ''),
    CAST(row_count AS INTEGER),
    CAST(lake_generation_id AS INTEGER),
    CAST(status AS TEXT),
    CAST(source AS TEXT),
    NULLIF(CAST(degraded_reason AS TEXT), ''),
    CAST(optional_skip AS INTEGER),
    CAST(updated_at AS TEXT)
FROM dataset_watermarks;

CREATE TABLE ingestion_run (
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

INSERT INTO ingestion_run (
    run_id,
    wave,
    dataset_key,
    target_date,
    status,
    source,
    rows_fetched,
    rows_written,
    duration_ms,
    error_message,
    started_at,
    finished_at
)
SELECT
    CAST(run_id AS TEXT),
    CAST(wave AS TEXT),
    CAST(dataset_key AS TEXT),
    NULLIF(CAST(target_date AS TEXT), ''),
    CAST(status AS TEXT),
    CAST(source AS TEXT),
    CAST(rows_fetched AS INTEGER),
    CAST(rows_written AS INTEGER),
    CAST(duration_ms AS REAL),
    NULLIF(CAST(error_message AS TEXT), ''),
    CAST(started_at AS TEXT),
    NULLIF(CAST(finished_at AS TEXT), '')
FROM ingestion_runs;

CREATE TABLE dq_anomaly (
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

INSERT INTO dq_anomaly (
    anomaly_id,
    dataset_key,
    trade_date,
    instrument_id,
    severity,
    rule_code,
    reason,
    disposition,
    detected_at,
    resolved_at
)
SELECT
    CAST(anomaly_id AS INTEGER),
    CAST(dataset_key AS TEXT),
    NULLIF(CAST(trade_date AS TEXT), ''),
    CASE WHEN instrument_id IS NULL THEN NULL ELSE CAST(instrument_id AS INTEGER) END,
    CAST(severity AS TEXT),
    CAST(rule_code AS TEXT),
    CAST(reason AS TEXT),
    CAST(disposition AS TEXT),
    CAST(detected_at AS TEXT),
    NULLIF(CAST(resolved_at AS TEXT), '')
FROM dq_anomalies;

CREATE TABLE historical_drift_log__v2 (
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

INSERT INTO historical_drift_log__v2 (
    drift_id,
    dataset_key,
    partition_key,
    business_date_min,
    business_date_max,
    rows_added,
    rows_removed,
    rows_modified,
    sample_keys_json,
    recorded_at
)
SELECT
    CAST(drift_id AS INTEGER),
    CAST(dataset_key AS TEXT),
    CAST(partition_key AS TEXT),
    NULLIF(CAST(business_date_min AS TEXT), ''),
    NULLIF(CAST(business_date_max AS TEXT), ''),
    CAST(rows_added AS INTEGER),
    CAST(rows_removed AS INTEGER),
    CAST(rows_modified AS INTEGER),
    CASE
        WHEN sample_keys_json IS NOT NULL AND json_valid(CAST(sample_keys_json AS TEXT))
        THEN CAST(sample_keys_json AS TEXT)
        ELSE '[]'
    END,
    CAST(recorded_at AS TEXT)
FROM historical_drift_log;

CREATE TABLE alert_dispatch_log__v2 (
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

INSERT INTO alert_dispatch_log__v2 (
    dispatch_id,
    rule_key,
    subject_key,
    trade_date,
    channel,
    severity,
    status,
    title,
    body,
    dispatched_at
)
SELECT
    CAST(dispatch_id AS INTEGER),
    CAST(rule_key AS TEXT),
    CAST(subject_key AS TEXT),
    CAST(trade_date AS TEXT),
    CAST(channel AS TEXT),
    CAST(severity AS TEXT),
    CAST(status AS TEXT),
    CAST(title AS TEXT),
    CAST(body AS TEXT),
    CAST(dispatched_at AS TEXT)
FROM alert_dispatch_log;

DROP TABLE lake_generations;
DROP TABLE dataset_watermarks;
DROP TABLE ingestion_runs;
DROP TABLE dq_anomalies;
DROP TABLE historical_drift_log;
DROP TABLE alert_dispatch_log;

ALTER TABLE historical_drift_log__v2 RENAME TO historical_drift_log;
ALTER TABLE alert_dispatch_log__v2 RENAME TO alert_dispatch_log;

CREATE INDEX idx_lake_generation_latest
    ON lake_generation (dataset_key, partition_key, lake_generation_id DESC);

CREATE INDEX idx_ingestion_run_wave_started
    ON ingestion_run (wave, started_at DESC);

CREATE INDEX idx_ingestion_run_dataset_started
    ON ingestion_run (dataset_key, started_at DESC);

CREATE INDEX idx_dq_anomaly_dataset_date
    ON dq_anomaly (dataset_key, trade_date, disposition);

CREATE INDEX idx_dq_anomaly_open
    ON dq_anomaly (severity, detected_at DESC)
    WHERE disposition = 'open';

CREATE INDEX idx_dq_anomaly_instrument
    ON dq_anomaly (instrument_id, disposition, detected_at DESC)
    WHERE instrument_id IS NOT NULL;

CREATE INDEX idx_historical_drift_dataset
    ON historical_drift_log (dataset_key, recorded_at DESC);

CREATE INDEX idx_alert_dispatch_log_dedup
    ON alert_dispatch_log (rule_key, subject_key, trade_date, channel);

CREATE INDEX idx_alert_dispatch_log_dispatched_at
    ON alert_dispatch_log (dispatched_at DESC);
