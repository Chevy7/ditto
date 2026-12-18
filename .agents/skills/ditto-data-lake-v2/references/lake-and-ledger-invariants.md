# Data Lake v2, Migrations, Backup & Ledger Reference

## Three pure SQLite databases (ADR 0024)

| Database | Default path under `DITTO_STATE_ROOT` | Role & recovery class |
| --- | --- | --- |
| `workstation` | `workstation/workstation.sqlite` | Immutable `Manual` + `Paper` event-sourced ledger (`account_journal_*`), `paper_sessions`, execution audit/plans, user strategies/portfolios/watchlists/notes, `eod_signals_v3`, `screener_saved_runs`, `strategy_run`/`artifact`, `alert_preferences`, `custom_factors`, `external_alpha_signals`, `signal_vetoes`, `strategy_trial_counter`, reviews/plans/judgments/risk; **RPO=0 — mandatory fail-closed in daily `--profile core` hot backup** |
| `reference` | `reference/reference.sqlite` | Security master & calendar (`instrument_master`, `instrument_alias`, `trading_calendar`); **RPO=0 — mandatory fail-closed in daily `--profile core` hot backup** so ledger `instrument_id`s never drift across lake rebuilds |
| `lake_catalog` | `catalog/lake_catalog.sqlite` | Rebuildable lake catalog & ops metadata (`lake_generations`, `dataset_watermarks`, `ingestion_runs`, `dq_anomalies`, `historical_drift_log`, `alert_dispatch_log`); **not** in default daily `--profile core` hot backup (opt-in via `DITTO_BACKUP_ENABLED_DBS` or `--dbs`, included in `--profile full`) |

Companion directories under `DITTO_STATE_ROOT`: `workstation/attachments/` (user trade slips, backed up in `--profile full`), `catalog/bootstrap_v2_checkpoint.json` (resumable backfill checkpoint), `lake/` (Tier 1 Parquet partitions), and `runtime/` (ephemeral `.server.lock`, `wave_*.lock`, `scheduler_state.json`, `fallback_source_state.json` — never backed up).

See [CONTEXT.md](../../../../CONTEXT.md) for domain definitions of `QueryClock`, Data Lake v2, `1R`, and 3-account facts, and [ADR 0024](../../../../docs/adr/0024-five-domain-storage-layout-three-sqlite-and-metadata-retirement.md) for the storage architecture.

## Four daily ingestion waves (`Asia/Shanghai`)

1. **Wave 4 (`08:45` pre-open)**: Global/US macro & overnight indices, pre-open corporate risk/suspension screens.
2. **Wave 1 (`17:30` post-close)**: A-share/ETF daily OHLCV, `adj_factor`, limits/status, `daily_basic`, CN/SW indices.
3. **Wave 2 (`20:15` evening flows)**: Moneyflow, margin/pledge, ETF shares/NAV, strategy signal refresh & `Paper` `auto_follow`.
4. **Wave 3 (`22:15` reconciliation & backup)**: Financial disclosures/TTM, macro reconciliation, historical drift checks, and automated `backup-workstation --profile core`.

Catch-up checks `trading_calendar` + `dataset_watermarks` / `ingestion_runs` on startup and periodic wakeup ticks (60s interval, clock-jump detection) so macOS sleep never drops or double-triggers a wave.

## Tiered workstation backup & restore (`ditto ops`)

- **Daily automated core profile**: `ditto ops backup-workstation --profile core` (defaults to `workstation` + `reference`, both mandatory and fail-closed; add `lake_catalog` through `--dbs` or `DITTO_BACKUP_ENABLED_DBS`, and a selected database is then required).
- **On-demand full export**: `ditto ops backup-workstation --profile full --dest <external-path> [--include-artifacts]` covers all 3 SQLite DBs + `workstation/attachments/` (+ optional `strategy-artifacts/`).
- **Four mandatory storage guardrails**:
  1. Logical content SHA-256 skip-if-unchanged (zero incremental files on weekends/holidays/idle days).
  2. GFS rotation: 7 daily + 4 weekly archives (max 11 retained).
  3. Hard directory budget: default `500 MiB` cap, evicting oldest while keeping at least 2 valid archives.
  4. Free-space pre-flight circuit breaker: fail-closed with alert notification if free volume space `< 2 GiB` or `< 2x estimated archive size`.
- **Restore safety**: `ditto ops restore-workstation` validates archive integrity + SHA-256, acquires exclusive runtime/SQLite lock checks across target DBs before restoring (failing closed with full multi-DB rollback on any active lock), and reports `untouched_dbs` in the receipt.

## Event-sourced ledger invariants

- Never mutate or delete committed `account_journal_events`; apply corrections/reversals as new append-only events referencing the target event ID. New instrument-bearing events embed immutable `ts_code` alongside `instrument_id`.
- Cash balance remains non-negative across valid replay streams; external deposits/withdrawals are strictly performance-neutral.
- `1R` multiples (`mae_r`, `mfe_r`, `realized_r`) compute strictly over trades with `risk_1r > 0` — never blend un-sized trades into the denominator.
- Runbooks: [backup-restore.md](../../../../docs/runbooks/backup-restore.md) and [r1-daily-operations.md](../../../../docs/runbooks/r1-daily-operations.md).
