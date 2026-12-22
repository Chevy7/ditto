---
name: ditto-data-lake-v2
description: Use for Ditto Data Lake v2 Parquet/SQLite storage, 4-wave daily ingestion, APScheduler 3.11 sleep-wakeup catch-up, tiered DQ quarantine (L0/L1/L2), SQLite PRAGMA user_version migrations, workstation hot backup/restore, or 3-account single event-sourced ledger (Model/Paper/Manual) work. Enforces lake watermarks, ledger conservation, and storage safety guardrails.
---

# Ditto Data Lake v2 & 3-Account Ledger Invariants

Ditto operates as a single-process (`--workers 1`), local-first workstation built on five-domain storage: one rebuildable Parquet Data Lake + three clean lightweight SQLite databases (`workstation.sqlite`, `reference.sqlite`, `lake_catalog.sqlite`; legacy `metadata.sqlite` and `data/state/` are retired per ADR 0024).

Read [references/lake-and-ledger-invariants.md](references/lake-and-ledger-invariants.md) before changing ingestion waves, DQ quarantine rules, SQLite migrations, backup policies, or account ledger mutations. For temporal visibility and future-sentinel testing, also apply [ditto-pit-safety](../ditto-pit-safety/SKILL.md).

## Data Lake v2 & embedded scheduler rules

- **Five-domain layout**: Immutable Parquet lake (`${DITTO_DATA_ROOT}/lake/`, decoupled from `DITTO_STATE_ROOT` when `--data-root` / `DITTO_DATA_ROOT` is set), rebuildable lake catalog (`catalog/lake_catalog.sqlite` v2 `STRICT` via `LakeCatalogStore`: `lake_generation`, `dataset_watermark` `WITHOUT ROWID`, `ingestion_run`, `dq_anomaly`, `historical_drift_log`, `alert_dispatch_log` + `catalog/bootstrap_v2_checkpoint.json`), RPO=0 security master (`reference/reference.sqlite` v3 `STRICT` via `ReferenceStore` / `ReferenceReaderPort`: 7 singular tables `instrument` [10 `asset_class`es], `etf_profile`, `cb_profile`, `futures_product`, `taxonomy_sector`, `instrument_alias`, `trading_calendar`), RPO=0 personal workstation (`workstation/workstation.sqlite` v7 `STRICT` via `WorkstationStorageProvider` + `workstation/attachments/`), and ephemeral runtime (`runtime/`: `.server.lock`, `wave_*.lock`, `.bootstrap.lock`, `scheduler_state.json`, `fallback_source_state.json`).
- **4 daily waves, DAG, C0–C3 tiers & multi-day catch-up**: Embedded APScheduler 3.11 (`Asia/Shanghai`, zero extra scheduler DB) schedules 4 daily waves (`08:45`, `17:30`, `20:15`, `22:15`), skips non-trading days via `trading_calendar`, defers waves politely while `runtime/.bootstrap.lock` is active, and supports 30–90d multi-day sleep-wakeup catch-up. Within each wave, `DataLakeWaveScheduler` executes explicit hard/soft DAG dependencies in `C0→C3` priority order, short-circuiting downstream tables when a hard upstream fails, and gates EOD signals per strategy via AST (`extract_strategy_ast_datasets` + `evaluate_per_strategy_signal_gate`, zero collateral blocking, idempotent Wave 3 recovery, C3 push silence).
- **Resilient transport, tamper breaker & hole healing**: `TushareClient` enforces AIMD concurrency (`<=8`), 3-state circuit breaker (`CLOSED/OPEN/HALF_OPEN`), and `C0–C3` tiered backoff; `LakePartitionWriter` enforces companion join coverage (`99%/98%`), cross-year `adj_factor` continuity, and `L1_HISTORICAL_TAMPER_SUSPECT` mass-rewrite protection (`--allow-historical-rewrite` to override); `DataLakeDoctor.calendar_hole_audit()` + `ditto data heal-holes` detect and heal missing trading-day holes.
- **Process & lock isolation**: Execute wave ingestion and Track 2 backtests in the bounded `spawn` subprocess pool so `/readyz` and API requests never block; protect writes with timeout-bounded `FileLockManager` (never bare blocking `flock`).
- **Tiered DQ quarantine**: Isolate anomalous rows (including `SUSPECT_JUMP` adjustment jumps) in `dq_anomaly` and exclude them by default (`include_quarantined=False`); never silently drop or poison PIT reads.

## 3-Account event-sourced ledger & storage safety

- **Strict 3-account separation**: Keep `Model` (read-only Active strategy target), `Paper` (strategy-bound deterministic fills / `auto_follow`), and `Manual` (real-account immutable event ledger) isolated with independent identity and valuation provenance (`QueryClock` + `lake_generation_id`).
- **Single event-sourced ledger (`workstation.sqlite`)**: All `Manual` and `Paper` cash/position states derive exclusively from replaying immutable ledger events (deposits, withdrawals, trades, fees, taxes, dividends, splits, corrections, reversals) carrying immutable `ts_code` alongside `instrument_id`. Preserve cash non-negativity, position conservation, and performance-neutral external cash flows.
- **Sequential SQLite migrations**: Enroll schema changes for `workstation.sqlite`, `reference.sqlite`, and `lake_catalog.sqlite` as numbered transactional `PRAGMA user_version` migrations (`run_sqlite_migrations`); verify version inside `BEGIN IMMEDIATE` and fail closed on error.
- **Tiered backup & safe restore**: Daily Wave 3 (`22:15`) automated hot backup defaults to `--profile core` (`workstation` + `reference`, both mandatory and fail-closed; `lake_catalog` is opt-in via `DITTO_BACKUP_ENABLED_DBS` or `--dbs`, required once selected) with SQLite Online Backup API, `PRAGMA integrity_check`, stdlib `gzip`, and four guardrails (SHA-256 skip-if-unchanged, 7d+4w GFS rotation, 500 MiB dir cap keeping >=2 archives, <2 GiB free-space fail-closed circuit breaker). `restore-workstation` verifies checksums, reports `untouched_dbs`, and fails closed if any active runtime/writer lock exists.

## Completion criteria

- Ingestion/wave changes verify trading-day filtering, ordered idempotent catch-up, subprocess non-blocking `/readyz`, and failure alert dispatch.
- Ledger/storage changes verify conservation/reversal invariants, migration rollback/upgrade, and active-lock restore refusal using real temporary SQLite files (not mocked DBs).
- Run `task test -- --fast`, `task pit`, and `task arch-check` across affected capability packages.
