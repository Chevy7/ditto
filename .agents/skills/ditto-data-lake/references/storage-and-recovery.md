# Five-Domain Storage, SQLite Migrations & Hot Backup/Restore

## Three pure `STRICT` SQLite databases ([ADR 0024](../../../../docs/adr/0024-five-domain-storage-layout-three-sqlite-and-metadata-retirement.md))

| Database | Path under `DITTO_STATE_ROOT` | Owner & recovery class |
| --- | --- | --- |
| `workstation` | `workstation/workstation.sqlite` | `WorkstationStorageProvider` (`apps/backend/src/ditto_apps/registry/infra/workstation_storage.py`): RPO=0 user assets, strategies, backtest runs, execution plans/audit, judgments/reviews, and `Manual`/`Paper` event-sourced ledger. **Mandatory fail-closed in daily `--profile core` backup.** |
| `reference` | `reference/reference.sqlite` | `ReferenceStore` / `ReferenceReaderPort` (`packages/data/src/ditto_data/reference/store.py`): RPO=0 `instrument` master, profiles (`etf_profile`, `cb_profile`, `futures_product`, `taxonomy_sector`), `instrument_alias`, and `trading_calendar`. **Mandatory fail-closed in daily `--profile core` backup** so `instrument_id`s never drift across lake rebuilds. |
| `lake_catalog` | `catalog/lake_catalog.sqlite` | `LakeCatalogStore` (`packages/data/src/ditto_data/catalog/`): rebuildable `lake_generation`, `dataset_watermark`, `ingestion_run`, `dq_anomaly`, `historical_drift_log`, and `alert_dispatch_log`. Excluded from default `--profile core` (opt-in via `--dbs` or `DITTO_BACKUP_ENABLED_DBS`; included in `--profile full`). |

Read target versions from [workstation migrations](../../../../apps/backend/src/ditto_apps/registry/infra/workstation_storage.py), [reference storage](../../../../packages/data/src/ditto_data/reference/store.py) and [catalog storage](../../../../packages/data/src/ditto_data/catalog/lake_catalog_store.py). Verify the resulting `PRAGMA user_version` and schema on a temporary database. The installed database may be at an earlier version. All relational tables enforce ISO/IEC 11179-5 singular `snake_case` names, `STRICT` mode (`STRICT WITHOUT ROWID` for compact key/lookup tables), `PRAGMA foreign_keys = ON` with 100% FK leading indexes, UTC ISO-8601 `TEXT` timestamps, `NULL` for missing values (never `DEFAULT ''` date/time sentinels), and `*_json` columns guarded by `CHECK (json_valid(<col>))`.

## Single-step baseline & sequential SQLite migration discipline

- All three databases ship a single unversioned `STRICT` singular baseline schema (`workstation_schema.sql` v9, `reference_schema.sql` v3, `catalog_schema.sql` v2). Fresh empty DBs (`PRAGMA user_version = 0`) apply the baseline in one `BEGIN IMMEDIATE` transaction; active live DBs at the current version no-op; `workstation` retains the single-step `v8 -> v9` online-backup upgrade path during the 25-trading-day shadow window, and retired historical versions (`1..7` / `1..2` / `1`) fail closed with `UnsupportedHistoricalSchemaVersionError`.
- Enroll every future schema change as the next numbered transactional `PRAGMA user_version` migration (`run_sqlite_migrations`), checked inside `BEGIN IMMEDIATE` and failing closed on error.
- Keep package-local `:memory:` test `_schema.py` definitions 100% isomorphic with the authoritative baseline DDL (enforced by automated schema parity tests).
- Never store rebuildable caches or retired tables inside `workstation.sqlite`.

## `DataLakeDoctor` & hole healing

- `DataLakeDoctor` audits watermarks, Parquet Arrow field-lineage metadata, composite PK uniqueness (no `Float64` PK columns; nullable natural-key anti-joins use `nulls_equal=True`), Non-Null SLAs, SQLite `PRAGMA integrity_check` & size budgets, `intervals_invariants` (zero overlap + non-null `9999-12-31` sentinel), `reference_instrument_fk`, and `calendar_hole_audit()`.
- Report affected dates and datasets before any repair. `ditto data heal-holes` can write real data and requires explicit authorization.

## Tiered backup, safe restore & offline cutover (`ditto ops`)

- **Daily core backup**: `ditto ops backup-workstation --profile core` backs up `workstation` + `reference` via SQLite Online Backup API + `PRAGMA integrity_check` + stdlib `gzip`.
- **Full export**: `ditto ops backup-workstation --profile full --dest <external-path> [--include-artifacts]` includes all 3 SQLite DBs + `workstation/attachments/` (+ optional strategy artifacts).
- **Backup safeguards**. Check the [active backup policy](../../../../packages/platform/src/ditto_platform/foundation/storage/workstation_backup.py) for skip-if-unchanged, retention, size caps and free-space checks. Verify the actual archive receipt and recoverability using isolated data. Do not run live backup, restore or cutover as a validation shortcut.
- **Restore safety**: `ditto ops restore-workstation` verifies archive checksums + integrity, checks exclusive runtime/writer locks across all target DBs before swapping (failing closed with full multi-DB rollback on any active lock), and reports `untouched_dbs` in its receipt. Operational runbooks: [backup-restore.md](../../../../docs/runbooks/backup-restore.md) and [daily-operations.md](../../../../docs/runbooks/daily-operations.md).
