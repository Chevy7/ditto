"""Composition binding & sequential migrations for ADR 0024 ``workstation.sqlite``."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from datetime import UTC, datetime
from importlib.resources import files

from dishka import Provider, Scope, provide
from ditto_data.config.data_store import DataStoreSettings
from ditto_execution.di import (
    EXECUTION_V2_DDL,
    EXECUTION_V3_DDL,
    apply_execution_v1_migration,
)
from ditto_platform.foundation import (
    SQLiteMigration,
    SQLitePool,
    WorkstationDatabase,
    run_sqlite_migrations,
    split_sql_statements,
)

__all__ = [
    "WORKSTATION_SQLITE_MIGRATIONS",
    "WorkstationStorageProvider",
    "initialize_workstation_storage",
    "record_workstation_maintenance_marker",
]

_WORKSTATION_V4_USER_AUTHORED_CONFIG_DDL = """
CREATE TABLE IF NOT EXISTS alert_preferences (
    rule_key TEXT PRIMARY KEY,
    enabled INTEGER NOT NULL CHECK (enabled IN (0, 1)),
    macos_enabled INTEGER NOT NULL CHECK (macos_enabled IN (0, 1)),
    email_enabled INTEGER NOT NULL CHECK (email_enabled IN (0, 1)),
    cooldown_minutes INTEGER NOT NULL CHECK (cooldown_minutes >= 0),
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS strategy_specs_v3 (
    strategy_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('draft', 'active', 'archived')),
    spec_hash TEXT NOT NULL,
    auto_follow_paper INTEGER NOT NULL DEFAULT 0 CHECK (auto_follow_paper IN (0, 1)),
    paper_price_mode TEXT NOT NULL DEFAULT 'next_open',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    PRIMARY KEY (strategy_id, version)
);

CREATE INDEX IF NOT EXISTS idx_strategy_specs_v3_state
    ON strategy_specs_v3 (state, updated_at DESC);

CREATE TABLE IF NOT EXISTS strategy_portfolios (
    portfolio_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    weighting_mode TEXT NOT NULL
        CHECK (weighting_mode IN ('fixed', 'inverse_vol', 'risk_parity')),
    rebalance_sync_mode TEXT NOT NULL DEFAULT 'unified'
        CHECK (rebalance_sync_mode IN ('unified', 'independent')),
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'paused', 'archived')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS strategy_portfolio_members (
    portfolio_id TEXT NOT NULL,
    strategy_id TEXT NOT NULL,
    fixed_weight REAL,
    enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    PRIMARY KEY (portfolio_id, strategy_id),
    FOREIGN KEY (portfolio_id)
        REFERENCES strategy_portfolios(portfolio_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_strategy_portfolio_members_strategy
    ON strategy_portfolio_members (strategy_id);

CREATE TABLE IF NOT EXISTS screener_watched_filters (
    screener_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    spec_hash TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    updated_at TEXT NOT NULL,
    payload_json TEXT NOT NULL
);
"""

_LEGACY_STRATEGY_RUN_COLUMNS: tuple[tuple[str, str], ...] = (
    ("parent_run_id", "TEXT NOT NULL DEFAULT ''"),
    ("progress_pct", "REAL NOT NULL DEFAULT 0.0"),
    ("current_step", "TEXT NOT NULL DEFAULT ''"),
    ("completed_days", "INTEGER NOT NULL DEFAULT 0"),
    ("total_days", "INTEGER NOT NULL DEFAULT 0"),
    ("config_json", "TEXT NOT NULL DEFAULT ''"),
)

_LEGACY_STRATEGY_RUN_CHECKPOINT_COLUMNS: tuple[tuple[str, str], ...] = (
    ("account_state_json", "TEXT NOT NULL DEFAULT ''"),
    ("account_state_hash", "TEXT NOT NULL DEFAULT ''"),
    ("settlement_state_json", "TEXT NOT NULL DEFAULT ''"),
    ("settlement_state_hash", "TEXT NOT NULL DEFAULT ''"),
    ("runtime_state_json", "TEXT NOT NULL DEFAULT ''"),
    ("runtime_state_hash", "TEXT NOT NULL DEFAULT ''"),
)


def _backfill_legacy_v5_columns(
    conn: sqlite3.Connection,
    table: str,
    columns: tuple[tuple[str, str], ...],
) -> None:
    existing = {str(row[1]) for row in conn.execute(f"PRAGMA table_info({table})")}
    if not existing:
        return
    for col_name, col_def in columns:
        if col_name not in existing:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {col_name} {col_def}")


def _apply_workstation_v5_migration(conn: sqlite3.Connection) -> None:
    """Apply ADR 0024 v5 consolidation into ``workstation.sqlite``."""
    _backfill_legacy_v5_columns(conn, "strategy_run", _LEGACY_STRATEGY_RUN_COLUMNS)
    _backfill_legacy_v5_columns(
        conn, "strategy_run_checkpoint", _LEGACY_STRATEGY_RUN_CHECKPOINT_COLUMNS
    )
    schema_sql = (
        files("ditto_apps.registry.infra") / "workstation_v5_schema.sql"
    ).read_text(encoding="utf-8")
    for statement in split_sql_statements(schema_sql):
        conn.execute(statement)


WORKSTATION_SQLITE_MIGRATIONS: tuple[SQLiteMigration, ...] = (
    SQLiteMigration(
        version=1,
        name="initial_trading_ledger_v1",
        apply=apply_execution_v1_migration,
    ),
    SQLiteMigration(
        version=2,
        name="signal_execution_plans_and_draft_batches_v2",
        sql=EXECUTION_V2_DDL,
    ),
    SQLiteMigration(
        version=3,
        name="user_authored_market_and_research_workspace_v3",
        sql=EXECUTION_V3_DDL,
    ),
    SQLiteMigration(
        version=4,
        name="user_authored_alerts_and_strategies_v4",
        sql=_WORKSTATION_V4_USER_AUTHORED_CONFIG_DDL,
    ),
    SQLiteMigration(
        version=5,
        name="workstation_adr0024_consolidation_v5",
        apply=_apply_workstation_v5_migration,
    ),
)


def initialize_workstation_storage(pool: SQLitePool) -> None:
    """Apply ordered PRAGMA user_version migrations to ``workstation.sqlite``."""
    run_sqlite_migrations(pool.get_connection(), WORKSTATION_SQLITE_MIGRATIONS)


def record_workstation_maintenance_marker(
    conn: sqlite3.Connection,
    marker_key: str,
) -> None:
    """Persist a one-time maintenance completion marker in ``workstation.sqlite``."""
    conn.execute(
        """
        INSERT OR IGNORE INTO workstation_maintenance_markers (
            marker_key, completed_at
        ) VALUES (?, ?)
        """,
        (marker_key, datetime.now(UTC).isoformat()),
    )


class WorkstationStorageProvider(Provider):
    """Bind the single RPO=0 ``workstation/workstation.sqlite`` pool across the app."""

    scope = Scope.APP

    def __init__(self, *, read_only: bool = False) -> None:
        super().__init__()
        self._read_only = read_only

    @provide
    def sqlite_pool(
        self,
        settings: DataStoreSettings,
    ) -> Iterator[SQLitePool]:
        """Own the sole workstation SQLite pool (retiring ``metadata.sqlite``)."""
        database = settings.resolved_workstation_sqlite_path
        if self._read_only:
            pool = SQLitePool(str(database), read_only=True)
            try:
                pool.get_connection()
                yield pool
            finally:
                pool.close_all()
            return
        database.parent.mkdir(parents=True, exist_ok=True)
        pool = SQLitePool(str(database))
        try:
            initialize_workstation_storage(pool)
            yield pool
        finally:
            pool.close_all()

    @provide
    def workstation_database(
        self,
        sqlite_pool: SQLitePool,
    ) -> WorkstationDatabase:
        """Bind ``WorkstationDatabase`` to initialized ``workstation.sqlite`` pool."""
        return WorkstationDatabase(sqlite_pool, schema_initialized=True)
