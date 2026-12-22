# Data Lake v2, Migrations, Backup & Ledger Reference

## Three pure SQLite databases (ADR 0024)

| Database | Default path under `DITTO_STATE_ROOT` | Role & recovery class |
| --- | --- | --- |
| `workstation` | `workstation/workstation.sqlite` | `v7` `STRICT` (51 singular RPO=0 tables; 7 compact `WITHOUT ROWID`, 100% FK leading indexes, 3 hot-path partial indexes): immutable `Manual` + `Paper` event-sourced ledger (`ledger_account`, `ledger_event` with generated indexed columns), `paper_session` (indexed), execution audit/plans, user strategies (`strategy_spec`)/portfolios/watchlists/notes with `(instrument_id, ticker)` dual anchors and Decimal `TEXT` prices, `eod_signal_package`, `screener_saved_run`, `backtest_run`/`backtest_artifact`, `alert_preference`, `custom_factor`, `external_alpha_signal`, `signal_veto`, `strategy_trial_counter`, reviews/plans/judgments/workspace/risk; **RPO=0 — mandatory fail-closed in daily `--profile core` hot backup** |
| `reference` | `reference/reference.sqlite` | `v3` `STRICT` (`ReferenceStore` / `ReferenceReaderPort`): 7 singular tables (`instrument` with 10 `asset_class`es, `etf_profile`, `cb_profile`, `futures_product`, `taxonomy_sector`, `instrument_alias` with FK leading index, `trading_calendar`; 5 compact tables `WITHOUT ROWID`); **RPO=0 — mandatory fail-closed in daily `--profile core` hot backup** so ledger `instrument_id`s never drift across lake rebuilds |
| `lake_catalog` | `catalog/lake_catalog.sqlite` | `v2` `STRICT` rebuildable lake catalog & ops metadata (`LakeCatalogStore`: 6 singular tables `lake_generation`, `dataset_watermark` `WITHOUT ROWID`, `ingestion_run`, `dq_anomaly` [no `ts_code`, open partial index], `historical_drift_log` [`json_valid`], `alert_dispatch_log`); **not** in default daily `--profile core` hot backup (opt-in via `DITTO_BACKUP_ENABLED_DBS` or `--dbs`, included in `--profile full`) |

Companion directories under `DITTO_STATE_ROOT` (and `DITTO_DATA_ROOT` when decoupled): `workstation/attachments/` (user trade slips, backed up in `--profile full`), `catalog/bootstrap_v2_checkpoint.json` (resumable backfill checkpoint), `${DITTO_DATA_ROOT}/lake/` (Tier 1 Parquet partitions, defaults to `${DITTO_STATE_ROOT}/lake/`), and `runtime/` (ephemeral `.server.lock`, `wave_*.lock`, `scheduler_state.json`, `fallback_source_state.json` — never backed up).

See [CONTEXT.md](../../../../CONTEXT.md) for domain definitions of `QueryClock`, Data Lake v2, `1R`, and 3-account facts, [ADR 0024](../../../../docs/adr/0024-five-domain-storage-layout-three-sqlite-and-metadata-retirement.md) for the storage architecture, and [packages/data/docs/data-manual.md](../../../../packages/data/docs/data-manual.md) for the authoritative Tushare 15,000-credit endpoint rules, `<domain>_<entity>_<grain>` table schemas, Non-Null SLAs, PIT slot matrix, and `2010` (`+ 2008–2009` financial warmup) backfill range.

## Ingestion waves & schedules (`Asia/Shanghai`, 34-table orthogonal Lake v2)

1. **Wave 4 (`08:45` pre-open)**: T-1 `eq_margin_daily` & `ref_margin_eligibility_intervals`, `etf_nav_daily` shares & lagged NAV (column-level non-null `coalesce`), overnight `idx_global_bar_daily`, `fx_bar_daily`, `commodity_spot_bar_daily`, `rate_us_yield_daily`, `macro_us_indicator_vintages`, and failed-daily retry.
2. **Wave 1 (`17:30` post-close)**: `corp_dividend_events` & `etf_dividend_events` (first, before bar adj checks), `ref_security_status_intervals`, `eq_bar_daily` & `etf_bar_daily` (write-once, zero rewrite), `eq_valuation_daily`, `idx_bar_daily` (CN + SW L1–L3), `idx_valuation_daily`, `fut_index_basis_daily`, and non-blocking `rate_cn_yield_daily`.
3. **Wave 2 (`20:15` evening decision wave)**: `eq_moneyflow_daily`, `eq_chip_distribution_daily`, `eq_limit_hit_daily`, `eq_dragon_tiger_seat_daily`, `idx_sector_moneyflow_daily`, `fin_statement_vintages`/`fin_metric_vintages`, `fin_earnings_events`, `corp_repurchase_events`, `corp_share_unlock_events`, `corp_insider_trade_events`, selective failed-daily retry, and `20:20` EOD strategy signal refresh + `Paper` `auto_follow`.
4. **Wave 3 (`22:15` night reconciliation & backup)**: Late `etf_nav_daily`, `macro_cn_indicator_vintages`, and `rate_cn_yield_daily` reconciliation, historical drift checks, EOD signal recovery, and automated `backup-workstation --profile core`.
5. **Weekly (`Sat 07:00`) & Monthly (`First Sat 04:00`)**: Weekly `corp_holder_count_events`, `corp_equity_pledge_weekly`, post-US-Friday-close global/rate/FX/commodity/FRED sync, and `eltdx` `xdxr` / sample reconciliation; monthly `idx_constituent_weight_monthly`, `ref_industry_intervals` (`sw_2014`/`sw_2021`/`sw_pit`), 8-period financial restatement rescan, and rolling `trading_calendar` refresh.
6. **DataLakeDoctor (8 checks)**: Watermarks, Parquet footer lineage, PK uniqueness, Non-Null SLA, SQLite integrity & size budget, `intervals_invariants` (zero overlap per `(*required_partition_columns, *entity_columns)` + non-null `9999-12-31` sentinel), and `reference_instrument_fk` (all lake `instrument_id`/`index_instrument_id` exist in `reference.instrument`).

`WaveCatchupProbe` checks `trading_calendar` + `dataset_watermark` / `ingestion_run` across all 4 daily waves plus `weekly` and `monthly` on startup and periodic wakeup ticks (60s interval, clock-jump detection) so macOS sleep never drops or double-triggers a schedule.

## Tiered workstation backup & restore (`ditto ops`)

- **Daily automated core profile**: `ditto ops backup-workstation --profile core` (defaults to `workstation` + `reference`, both mandatory and fail-closed; add `lake_catalog` through `--dbs` or `DITTO_BACKUP_ENABLED_DBS`, and a selected database is then required).
- **On-demand full export**: `ditto ops backup-workstation --profile full --dest <external-path> [--include-artifacts]` covers all 3 SQLite DBs + `workstation/attachments/` (+ optional `strategy-artifacts/`).
- **Four mandatory storage guardrails**:
  1. Logical content SHA-256 skip-if-unchanged (zero incremental files on weekends/holidays/idle days).
  2. GFS rotation: 7 daily + 4 weekly archives (max 11 retained).
  3. Hard directory budget: default `500 MiB` cap, evicting oldest while keeping at least 2 valid archives.
  4. Free-space pre-flight circuit breaker: fail-closed with alert notification if free volume space `< 2 GiB` or `< 2x estimated archive size`.
- **Restore safety**: `ditto ops restore-workstation` validates archive integrity + SHA-256, acquires exclusive runtime/SQLite lock checks across target DBs before restoring (failing closed with full multi-DB rollback on any active lock), and reports `untouched_dbs` in the receipt.
- **Offline architecture migration**: `ditto ops migrate-data-architecture [--state-root ...] [--lake-root ...] [--dry-run | --yes]` performs a zero-network, lock- and space-guarded (`>= max(2 GiB, 1.25x lake)`), idempotent (`NOOP_ALREADY_MIGRATED`), journaled 8-stage atomic cutover from legacy 27-table Parquet + `reference v2` / `lake_catalog v1` / `workstation v6` to canonical 34-table Parquet + `reference v3` / `lake_catalog v2` / `workstation v7` (64 singular `STRICT` tables), with inline 8-check `DataLakeDoctor` + PK/watermark audit and automatic byte-for-byte rollback (preserving uncheckpointed SQLite WAL sidecars and volume-local swap boundaries).

## Event-sourced ledger invariants

- Never mutate or delete committed `ledger_event` rows; apply corrections/reversals as new append-only events referencing the target event ID. New instrument-bearing events embed immutable `ticker` (`ts_code`) alongside `instrument_id`.
- Cash balance remains non-negative across valid replay streams; external deposits/withdrawals are strictly performance-neutral.
- `1R` multiples (`mae_r`, `mfe_r`, `realized_r`) compute strictly over trades with `risk_1r > 0` — never blend un-sized trades into the denominator.
- Runbooks: [backup-restore.md](../../../../docs/runbooks/backup-restore.md) and [daily-operations.md](../../../../docs/runbooks/daily-operations.md).
