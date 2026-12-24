# Five-Domain Storage, SQLite Migrations & Hot Backup/Restore

## Three pure `STRICT` SQLite databases ([ADR 0024](../../../../docs/adr/0024-five-domain-storage-layout-three-sqlite-and-metadata-retirement.md))

| Database | Path under `DITTO_STATE_ROOT` | Owner & recovery class |
| --- | --- | --- |
| `workstation` | `workstation/workstation.sqlite` | `WorkstationStorageProvider` (`apps/backend/src/ditto_apps/registry/infra/workstation_storage.py`): RPO=0 user assets, strategies, backtest runs, execution plans/audit, judgments/reviews, and `Manual`/`Paper` event-sourced ledger. **Mandatory fail-closed in daily `--profile core` backup.** |
| `reference` | `reference/reference.sqlite` | `ReferenceStore` / `ReferenceReaderPort` (`packages/data/src/ditto_data/reference/store.py`): RPO=0 `instrument` master (10 `asset_class`es), profiles (`etf_profile`, `cb_profile`, `futures_product`, `taxonomy_sector`), `instrument_alias`, and `trading_calendar`. **Mandatory fail-closed in daily `--profile core` backup** so `instrument_id`s never drift across lake rebuilds. |
| `lake_catalog` | `catalog/lake_catalog.sqlite` | `LakeCatalogStore` (`packages/data/src/ditto_data/catalog/`): rebuildable `lake_generation`, `dataset_watermark`, `ingestion_run`, `dq_anomaly`, `historical_drift_log`, and `alert_dispatch_log`. Excluded from default `--profile core` (opt-in via `--dbs` or `DITTO_BACKUP_ENABLED_DBS`; included in `--profile full`). |

Read the current `PRAGMA user_version` and exact table count directly from each store's migration sequence (`workstation_storage.py`, `reference/store.py`, `catalog/`) rather than copying numbers from prose. All relational tables enforce ISO/IEC 11179-5 singular `snake_case` names, `STRICT` mode (`STRICT WITHOUT ROWID` for compact key/lookup tables), `PRAGMA foreign_keys = ON` with 100% FK leading indexes, UTC ISO-8601 `TEXT` timestamps, `NULL` for missing values (never `DEFAULT ''` date/time sentinels), and `*_json` columns guarded by `CHECK (json_valid(<col>))`.

## Sequential SQLite migration discipline

- Enroll every schema change as the next numbered transactional `PRAGMA user_version` migration (`run_sqlite_migrations`), checked inside `BEGIN IMMEDIATE` and failing closed on error.
- Keep package-local `:memory:` test `_schema.py` definitions 100% isomorphic with the authoritative migration DDL (enforced by automated schema parity tests).
- Never store rebuildable caches or retired tables inside `workstation.sqlite`.

## `DataLakeDoctor` & hole healing

- `DataLakeDoctor` audits watermarks, Parquet Arrow field-lineage metadata, composite PK uniqueness (no `Float64` PK columns; nullable natural-key anti-joins use `nulls_equal=True`), Non-Null SLAs, SQLite `PRAGMA integrity_check` & size budgets, `intervals_invariants` (zero overlap + non-null `9999-12-31` sentinel), `reference_instrument_fk`, and sub-second `calendar_hole_audit()`.
- Heal detected trading-day gaps via `ditto data heal-holes`.

## Tiered backup, safe restore & offline cutover (`ditto ops`)

- **Daily core backup**: `ditto ops backup-workstation --profile core` backs up `workstation` + `reference` via SQLite Online Backup API + `PRAGMA integrity_check` + stdlib `gzip`.
- **Full export**: `ditto ops backup-workstation --profile full --dest <external-path> [--include-artifacts]` includes all 3 SQLite DBs + `workstation/attachments/` (+ optional strategy artifacts).
- **Four mandatory backup guardrails**:
  1. Logical SHA-256 skip-if-unchanged (zero redundant archives on idle weekends/holidays).
  2. GFS rotation: 7 daily + 4 weekly archives (max 11 retained).
  3. Hard directory cap: `500 MiB` default, evicting oldest while retaining `>= 2` valid archives.
  4. Free-space circuit breaker: fail closed with alert if free space `< 2 GiB` or `< 2x` estimated archive size.
- **Restore safety**: `ditto ops restore-workstation` verifies archive checksums + integrity, checks exclusive runtime/writer locks across all target DBs before swapping (failing closed with full multi-DB rollback on any active lock), and reports `untouched_dbs` in its receipt.
- *(Historical offline cutover)*: `ditto ops migrate-data-architecture` handles the idempotent (`NOOP_ALREADY_MIGRATED`), journaled one-time cutover from pre-G5 27-table Parquet / `reference v2` / `lake_catalog v1` / `workstation v6` layouts with WAL-preserving rollback. Operational runbooks: [backup-restore.md](../../../../docs/runbooks/backup-restore.md) and [daily-operations.md](../../../../docs/runbooks/daily-operations.md).
