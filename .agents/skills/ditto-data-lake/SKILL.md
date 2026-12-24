---
name: ditto-data-lake
description: Use for Ditto Parquet/SQLite five-domain storage, 4-wave daily ingestion, APScheduler 3.11 sleep-wakeup catch-up, tiered DQ quarantine (L0/L1/L2), SQLite PRAGMA user_version migrations, workstation hot backup/restore, or 3-account single event-sourced ledger (Model/Paper/Manual) work. Enforces lake watermarks, ledger conservation, and storage safety guardrails.
---

# Ditto Data Lake, Five-Domain Storage & 3-Account Ledger

Ditto runs as a single-process (`--workers 1`), local-first workstation over five storage domains ([ADR 0024](../../../docs/adr/0024-five-domain-storage-layout-three-sqlite-and-metadata-retirement.md)):

- `lake/` (`${DITTO_DATA_ROOT}/lake/`): rebuildable Parquet fact, vintage, event, and interval tables governed by declarative `LAKE_DATASET_SPECS`.
- `reference/` (`reference.sqlite` `STRICT`): RPO=0 security master (`instrument_id: Int64`), profiles, aliases, and `trading_calendar`.
- `workstation/` (`workstation.sqlite` `STRICT` + `attachments/`): RPO=0 personal assets, strategies, plans, reviews, and the immutable `Manual`/`Paper` event-sourced ledger.
- `catalog/` (`lake_catalog.sqlite` `STRICT`): rebuildable watermarks, generations, ingestion runs, DQ quarantine, drift, and alert logs.
- `runtime/`: ephemeral process/wave/bootstrap locks and scheduler state (never backed up).

## Route by task (read only the reference your change touches)

- **Ingestion waves, dataset/source descriptors, upstream error mapping, catch-up, or DQ quarantine** -> read [references/ingestion-and-quality.md](references/ingestion-and-quality.md). When changing `available_date` derivation or `QueryClock` visibility, also apply [ditto-pit-safety](../ditto-pit-safety/SKILL.md).
- **SQLite `PRAGMA user_version` migrations, RPO domain ownership, `DataLakeDoctor`, or hot backup/restore** -> read [references/storage-and-recovery.md](references/storage-and-recovery.md).
- **`Model` / `Paper` / `Manual` 3-account boundaries, `ledger_event` replay, reversals, `1R`, or NAV conservation** -> read [references/ledger-invariants.md](references/ledger-invariants.md).

## Cross-domain non-negotiables

- **Process & lock safety**: Run wave ingestion and Track 2 backtests in the bounded `spawn` subprocess pool so `/readyz` and HTTP requests never block; guard writes with timeout-bounded `FileLockManager` (never bare blocking `flock`).
- **Polars & field-contract strictness**: Never call `pl.DataFrame(rows)` with default 100-row schema inference—pass `schema=get_lake_schema(...)` for lake tables (or `schema=` / `infer_schema_length=None` elsewhere; `strict=False` is allowed only on raw external JSON dict constructors, whereas `LakeFieldContract` type casting enforces `strict=True`).
- **RPO=0 instrument dual anchors**: Every instrument-bearing `workstation.sqlite` user table persists `(instrument_id INTEGER NOT NULL, ticker TEXT NOT NULL)` and `TEXT` Decimal prices (never binary float for ledger/order prices or raw vendor `ts_code` in public DTOs).

## Completion criteria

- Ingestion/wave edits verify trading-day gating, idempotent catch-up, non-blocking `/readyz`, and quarantine/alert behavior.
- Storage/migration/backup edits verify sequential `PRAGMA user_version` upgrades, `DataLakeDoctor` invariants, and active-lock restore refusal against real temporary SQLite files (not mocked connections).
- Ledger edits verify append-only reversal idempotency, non-negative cash, and position/NAV conservation equations.
- Run affected fast tests (`task check-changed`), plus `task pit` and `task arch-check` when temporal or cross-package seams move.
