# Data Lake v2, Migrations, Backup & Ledger Reference

## Three active SQLite databases

| Database | Default path under `DITTO_STATE_ROOT` | Role & recovery class |
| --- | --- | --- |
| `ditto.sqlite` | `state/ditto.sqlite` | Data Lake v2 control plane (`trading_calendar`, `dataset_watermarks`, `ingestion_runs`, `dq_anomalies`, `lake_generations`, `signal_vetoes`, `strategy_trial_counter`, `instrument_master`, user-authored `custom_factors` / `external_alpha_signals`); **not** in the default daily `--profile core` hot backup — opt in with `DITTO_BACKUP_ENABLED_DBS=trading,ditto` when those must survive a disk loss |
| `metadata.sqlite` | `metadata/metadata.sqlite` | Backtest runs, factor evaluations, risk persistence, screener runs; not in the default daily `--profile core` hot backup (opt-in) |
| `trading.sqlite` | `trading/trading.sqlite` | Immutable `Manual` + `Paper` event-sourced ledger (`account_events`, `paper_sessions`, audit, user strategies/portfolios/watchlists); **irreplaceable — mandatory fail-closed in daily `--profile core` hot backup** |

See [CONTEXT.md](../../../../CONTEXT.md) for domain definitions of `QueryClock`, Data Lake v2, `1R`, and 3-account facts, and [ADR 0022](../../../../docs/adr/0022-engineering-sealoff-single-package-pnpm-and-embedded-scheduler.md) for the single-process runtime architecture.

## Four daily ingestion waves (`Asia/Shanghai`)

1. **Wave 4 (`08:45` pre-open)**: Global/US macro & overnight indices, pre-open corporate risk/suspension screens.
2. **Wave 1 (`17:30` post-close)**: A-share/ETF daily OHLCV, `adj_factor`, limits/status, `daily_basic`, CN/SW indices.
3. **Wave 2 (`20:15` evening flows)**: Moneyflow, margin/pledge, ETF shares/NAV, strategy signal refresh & `Paper` `auto_follow`.
4. **Wave 3 (`22:15` reconciliation & backup)**: Financial disclosures/TTM, macro reconciliation, historical drift checks, and automated `backup-workstation --profile core`.

Catch-up checks `trading_calendar` + `dataset_watermarks` / `ingestion_runs` on startup and periodic wakeup ticks (60s interval, clock-jump detection) so macOS sleep never drops or double-triggers a wave.

## Tiered workstation backup & restore (`ditto ops`)

- **Daily automated core profile**: `ditto ops backup-workstation --profile core` (defaults to `trading` alone, mandatory and fail-closed; add `ditto` / `metadata` through `--dbs` or `DITTO_BACKUP_ENABLED_DBS`, and a selected database is then required).
- **On-demand full export**: `ditto ops backup-workstation --profile full --dest <external-path> [--include-artifacts]` covers all 3 SQLite DBs + `state/attachments/` (+ optional `strategy-artifacts/`).
- **Four mandatory storage guardrails**:
  1. Logical content SHA-256 skip-if-unchanged (zero incremental files on weekends/holidays/idle days).
  2. GFS rotation: 7 daily + 4 weekly archives (max 11 retained).
  3. Hard directory budget: default `500 MiB` cap, evicting oldest while keeping at least 2 valid archives.
  4. Free-space pre-flight circuit breaker: fail-closed with alert notification if free volume space `< 2 GiB` or `< 2x estimated archive size`.
- **Restore safety**: `ditto ops restore-workstation` validates archive integrity + SHA-256 and acquires exclusive SQLite lock checks across target DBs before restoring; active reader/writer locks fail closed with full multi-DB rollback.

## Event-sourced ledger invariants

- Never mutate or delete committed `account_events`; apply corrections/reversals as new append-only events referencing the target event ID.
- Cash balance remains non-negative across valid replay streams; external deposits/withdrawals are strictly performance-neutral.
- `1R` multiples (`mae_r`, `mfe_r`, `realized_r`) compute strictly over trades with `risk_1r > 0` — never blend un-sized trades into the denominator.
- Runbooks: [backup-restore.md](../../../../docs/runbooks/backup-restore.md) and [r1-daily-operations.md](../../../../docs/runbooks/r1-daily-operations.md).
