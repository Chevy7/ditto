"""Execution storage DI Provider — 审计服务、单账本与 Paper 会话装配."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib.resources import files
from pathlib import Path
from typing import Final

from dishka import Provider, Scope, provide
from ditto_platform.foundation import (
    SQLiteClient,
    SQLiteMigration,
    SQLitePool,
    run_sqlite_migrations,
    split_sql_statements,
)
from ditto_portfolio.account_ledger import AccountEventJournalPort

from ditto_execution.audit import EXECUTION_AUDIT_DDL, ExecutionAuditService
from ditto_execution.contracts import (
    BrokerEventDataPort,
    MarketWorkspaceStorePort,
    ResearchWorkspaceStorePort,
    SignalExecutionPlanStorePort,
)
from ditto_execution.paper.session import PaperSessionStorePort
from ditto_execution.paper.sqlite_store import (
    PAPER_SESSION_DDL,
    SqlitePaperSessionStore,
)
from ditto_execution.storage.sqlite.account_journal import (
    ACCOUNT_JOURNAL_DDL,
    SqliteAccountEventJournal,
)
from ditto_execution.storage.sqlite.broker_events import (
    BROKER_EVENTS_DDL,
    SqliteBrokerEventStore,
)
from ditto_execution.storage.sqlite.market_workspace import (
    MARKET_WORKSPACE_DDL,
    SqliteMarketWorkspaceStore,
)
from ditto_execution.storage.sqlite.reconciliation import (
    REPAIR_WORKFLOW_DDL,
    SQLiteRepairWorkflowStore,
)
from ditto_execution.storage.sqlite.research_workspace import (
    RESEARCH_WORKSPACE_DDL,
    SqliteResearchWorkspaceStore,
)
from ditto_execution.storage.sqlite.signal_plans import (
    SIGNAL_EXECUTION_PLANS_DDL,
    SqliteSignalExecutionPlanStore,
)

__all__ = [
    "LEGACY_USER_BACKFILL_MARKER",
    "TRADING_SQLITE_MIGRATIONS",
    "WORKSTATION_SQLITE_MIGRATIONS",
    "ExecutionDatabase",
    "ExecutionSQLiteClient",
    "ExecutionStorageProvider",
    "backfill_user_authored_tables_into_trading",
    "initialize_execution_storage",
    "initialize_workstation_storage",
    "record_workstation_maintenance_marker",
]

LEGACY_USER_BACKFILL_MARKER: Final[str] = "legacy_user_backfill_v1"

_LEGACY_AUDIT_LINK_COLUMNS: tuple[tuple[str, str], ...] = (
    ("correlation_id", "TEXT NULL"),
    ("order_id", "TEXT NULL"),
    ("fill_id", "TEXT NULL"),
)

_TRADING_V1_DDL = (
    EXECUTION_AUDIT_DDL
    + BROKER_EVENTS_DDL
    + REPAIR_WORKFLOW_DDL
    + ACCOUNT_JOURNAL_DDL
    + PAPER_SESSION_DDL
)


def _apply_trading_v1_migration(conn: sqlite3.Connection) -> None:
    """Apply v1 trading ledger baseline, upgrading legacy execution_audit first."""
    existing_tables = {
        str(row[0])
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    }
    if "execution_audit" in existing_tables:
        existing_cols = {
            str(row[1]) for row in conn.execute("PRAGMA table_info(execution_audit)")
        }
        for col_name, col_type in _LEGACY_AUDIT_LINK_COLUMNS:
            if col_name not in existing_cols:
                conn.execute(
                    f"ALTER TABLE execution_audit ADD COLUMN {col_name} {col_type}"
                )
    for statement in split_sql_statements(_TRADING_V1_DDL):
        conn.execute(statement)


_TRADING_V4_USER_AUTHORED_CONFIG_DDL = """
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
    """Apply ADR 0024 v5 consolidation into ``workstation.sqlite`` (zero v1 tables)."""
    _backfill_legacy_v5_columns(conn, "strategy_run", _LEGACY_STRATEGY_RUN_COLUMNS)
    _backfill_legacy_v5_columns(
        conn, "strategy_run_checkpoint", _LEGACY_STRATEGY_RUN_CHECKPOINT_COLUMNS
    )
    schema_sql = (files("ditto_execution.di") / "workstation_v5_schema.sql").read_text(
        encoding="utf-8"
    )
    for statement in split_sql_statements(schema_sql):
        conn.execute(statement)


WORKSTATION_SQLITE_MIGRATIONS: tuple[SQLiteMigration, ...] = (
    SQLiteMigration(
        version=1,
        name="initial_trading_ledger_v1",
        apply=_apply_trading_v1_migration,
    ),
    SQLiteMigration(
        version=2,
        name="signal_execution_plans_and_draft_batches_v2",
        sql=SIGNAL_EXECUTION_PLANS_DDL,
    ),
    SQLiteMigration(
        version=3,
        name="user_authored_market_and_research_workspace_v3",
        sql=MARKET_WORKSPACE_DDL + RESEARCH_WORKSPACE_DDL,
    ),
    SQLiteMigration(
        version=4,
        name="user_authored_alerts_and_strategies_v4",
        sql=_TRADING_V4_USER_AUTHORED_CONFIG_DDL,
    ),
    SQLiteMigration(
        version=5,
        name="workstation_adr0024_consolidation_v5",
        apply=_apply_workstation_v5_migration,
    ),
)

TRADING_SQLITE_MIGRATIONS: tuple[SQLiteMigration, ...] = WORKSTATION_SQLITE_MIGRATIONS


@dataclass(frozen=True, slots=True)
class ExecutionDatabase:
    """Nominal execution database binding selected by the composition root."""

    pool: SQLitePool
    schema_initialized: bool = False


class ExecutionSQLiteClient(SQLiteClient):
    """Nominal client that prevents execution storage from replacing data DI."""


def initialize_workstation_storage(pool: SQLitePool) -> None:
    """Apply ordered PRAGMA user_version migrations (v1..v5) to workstation.sqlite."""
    run_sqlite_migrations(pool.get_connection(), WORKSTATION_SQLITE_MIGRATIONS)


def initialize_execution_storage(pool: SQLitePool) -> None:
    """Apply ordered PRAGMA user_version migrations to ``workstation.sqlite``."""
    initialize_workstation_storage(pool)


def _table_exists_ro(conn: sqlite3.Connection, table_name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (table_name,),
    ).fetchone()
    return row is not None


_BACKFILL_SQL: dict[str, tuple[str, str, tuple[str, ...]]] = {
    "alert_preferences": (
        "SELECT rule_key, enabled, macos_enabled, email_enabled, "
        "cooldown_minutes, updated_at FROM alert_preferences",
        "INSERT OR IGNORE INTO alert_preferences "
        "(rule_key, enabled, macos_enabled, email_enabled, "
        "cooldown_minutes, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
        (
            "rule_key",
            "enabled",
            "macos_enabled",
            "email_enabled",
            "cooldown_minutes",
            "updated_at",
        ),
    ),
    "strategy_specs_v3": (
        "SELECT strategy_id, version, state, spec_hash, auto_follow_paper, "
        "paper_price_mode, created_at, updated_at, payload_json "
        "FROM strategy_specs_v3",
        "INSERT OR IGNORE INTO strategy_specs_v3 "
        "(strategy_id, version, state, spec_hash, auto_follow_paper, "
        "paper_price_mode, created_at, updated_at, payload_json) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            "strategy_id",
            "version",
            "state",
            "spec_hash",
            "auto_follow_paper",
            "paper_price_mode",
            "created_at",
            "updated_at",
            "payload_json",
        ),
    ),
    "strategy_portfolios": (
        "SELECT portfolio_id, name, weighting_mode, rebalance_sync_mode, "
        "status, created_at, updated_at FROM strategy_portfolios",
        "INSERT OR IGNORE INTO strategy_portfolios "
        "(portfolio_id, name, weighting_mode, rebalance_sync_mode, "
        "status, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            "portfolio_id",
            "name",
            "weighting_mode",
            "rebalance_sync_mode",
            "status",
            "created_at",
            "updated_at",
        ),
    ),
    "strategy_portfolio_members": (
        "SELECT portfolio_id, strategy_id, fixed_weight, enabled "
        "FROM strategy_portfolio_members",
        "INSERT OR IGNORE INTO strategy_portfolio_members "
        "(portfolio_id, strategy_id, fixed_weight, enabled) "
        "VALUES (?, ?, ?, ?)",
        ("portfolio_id", "strategy_id", "fixed_weight", "enabled"),
    ),
    "screener_watched_filters": (
        "SELECT screener_id, name, spec_hash, enabled, updated_at, payload_json "
        "FROM screener_watched_filters",
        "INSERT OR IGNORE INTO screener_watched_filters "
        "(screener_id, name, spec_hash, enabled, updated_at, payload_json) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        ("screener_id", "name", "spec_hash", "enabled", "updated_at", "payload_json"),
    ),
    "strategy_trial_counter": (
        "SELECT strategy_family, trial_count, sharpe_samples_json, "
        "best_sharpe, updated_at FROM strategy_trial_counter",
        "INSERT OR IGNORE INTO strategy_trial_counter "
        "(strategy_family, trial_count, sharpe_samples_json, "
        "best_sharpe, updated_at) VALUES (?, ?, ?, ?, ?)",
        (
            "strategy_family",
            "trial_count",
            "sharpe_samples_json",
            "best_sharpe",
            "updated_at",
        ),
    ),
    "signal_vetoes": (
        "SELECT veto_id, signal_id, strategy_id, signal_date, instrument_id, "
        "ts_code, direction, signal_weight, reference_price, veto_reason_code, "
        "veto_tags_json, note, account_id, created_at FROM signal_vetoes",
        "INSERT OR IGNORE INTO signal_vetoes "
        "(veto_id, signal_id, strategy_id, signal_date, instrument_id, "
        "ts_code, direction, signal_weight, reference_price, veto_reason_code, "
        "veto_tags_json, note, account_id, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            "veto_id",
            "signal_id",
            "strategy_id",
            "signal_date",
            "instrument_id",
            "ts_code",
            "direction",
            "signal_weight",
            "reference_price",
            "veto_reason_code",
            "veto_tags_json",
            "note",
            "account_id",
            "created_at",
        ),
    ),
    "custom_factors": (
        "SELECT factor_id, name, expression, asset_class, category, description, "
        "tags_json, last_ic, last_icir, created_at, updated_at FROM custom_factors",
        "INSERT OR IGNORE INTO custom_factors "
        "(factor_id, name, expression, asset_class, category, description, "
        "tags_json, last_ic, last_icir, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            "factor_id",
            "name",
            "expression",
            "asset_class",
            "category",
            "description",
            "tags_json",
            "last_ic",
            "last_icir",
            "created_at",
            "updated_at",
        ),
    ),
    "external_alpha_signals": (
        "SELECT signal_name, storage_path, file_format, asset_class, description, "
        "row_count, instrument_count, min_trade_date, max_trade_date, "
        "has_available_at, checksum_sha256, registered_at, updated_at "
        "FROM external_alpha_signals",
        "INSERT OR IGNORE INTO external_alpha_signals "
        "(signal_name, storage_path, file_format, asset_class, description, "
        "row_count, instrument_count, min_trade_date, max_trade_date, "
        "has_available_at, checksum_sha256, registered_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            "signal_name",
            "storage_path",
            "file_format",
            "asset_class",
            "description",
            "row_count",
            "instrument_count",
            "min_trade_date",
            "max_trade_date",
            "has_available_at",
            "checksum_sha256",
            "registered_at",
            "updated_at",
        ),
    ),
}


def _copy_table_rows_ignore(
    source_conn: sqlite3.Connection,
    target_conn: sqlite3.Connection,
    table_name: str,
) -> int:
    if not _table_exists_ro(source_conn, table_name):
        return 0
    select_sql, insert_sql, columns = _BACKFILL_SQL[table_name]
    rows = source_conn.execute(select_sql).fetchall()
    if not rows:
        return 0
    before = target_conn.total_changes
    target_conn.executemany(
        insert_sql,
        [tuple(row[col] for col in columns) for row in rows],
    )
    return int(target_conn.total_changes - before)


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


def _copy_portfolio_members_ignore(
    source_conn: sqlite3.Connection,
    target_conn: sqlite3.Connection,
    *,
    skip_portfolio_ids: frozenset[str],
) -> int:
    if not _table_exists_ro(source_conn, "strategy_portfolio_members"):
        return 0
    select_sql, insert_sql, columns = _BACKFILL_SQL["strategy_portfolio_members"]
    rows = [
        tuple(row[col] for col in columns)
        for row in source_conn.execute(select_sql).fetchall()
        if str(row["portfolio_id"]) not in skip_portfolio_ids
    ]
    if not rows:
        return 0
    before = target_conn.total_changes
    target_conn.executemany(insert_sql, rows)
    return int(target_conn.total_changes - before)


def _open_legacy_backfill_ro(
    path: Path | None,
    *,
    target_path: Path | None,
) -> tuple[sqlite3.Connection | None, bool]:
    if path is None:
        return None, True
    resolved = path.expanduser().resolve(strict=False)
    if not resolved.exists() or (target_path is not None and resolved == target_path):
        return None, True
    try:
        src = sqlite3.connect(f"file:{resolved}?mode=ro", uri=True)
        src.row_factory = sqlite3.Row
        return src, True
    except sqlite3.Error:
        return None, False


def _backfill_ditto_user_tables(
    ditto_conn: sqlite3.Connection,
    target_conn: sqlite3.Connection,
    copied: dict[str, int],
) -> None:
    for tbl in (
        "alert_preferences",
        "strategy_trial_counter",
        "signal_vetoes",
        "custom_factors",
        "external_alpha_signals",
    ):
        copied[tbl] = _copy_table_rows_ignore(ditto_conn, target_conn, tbl)


def _backfill_metadata_user_tables(
    meta_conn: sqlite3.Connection,
    target_conn: sqlite3.Connection,
    copied: dict[str, int],
) -> None:
    existing_portfolio_ids = frozenset(
        str(row[0])
        for row in target_conn.execute("SELECT portfolio_id FROM strategy_portfolios")
    )
    for tbl in (
        "strategy_specs_v3",
        "strategy_portfolios",
        "screener_watched_filters",
    ):
        copied[tbl] = _copy_table_rows_ignore(meta_conn, target_conn, tbl)
    copied["strategy_portfolio_members"] = _copy_portfolio_members_ignore(
        meta_conn,
        target_conn,
        skip_portfolio_ids=existing_portfolio_ids,
    )


def backfill_user_authored_tables_into_trading(
    pool: SQLitePool,
    *,
    metadata_db_path: Path | None = None,
    ditto_db_path: Path | None = None,
) -> dict[str, int]:
    """
    One-time idempotent copy of legacy user-authored rows into ``workstation.sqlite``.

    Reads legacy ``metadata.sqlite`` and ``ditto.sqlite`` in read-only mode
    without modifying or creating them, skips ``strategy_portfolio_members`` for
    any portfolio already present in the target DB (preventing fixed-weight
    corruption), and atomically stamps ``workstation_maintenance_markers`` so
    subsequent boots are strict no-ops and deleted user rows are never resurrected.
    """
    copied: dict[str, int] = {
        "alert_preferences": 0,
        "strategy_trial_counter": 0,
        "signal_vetoes": 0,
        "custom_factors": 0,
        "external_alpha_signals": 0,
        "strategy_specs_v3": 0,
        "strategy_portfolios": 0,
        "strategy_portfolio_members": 0,
        "screener_watched_filters": 0,
    }
    target_path = (
        pool.db_path.expanduser().resolve(strict=False) if pool.db_path else None
    )
    target_conn = pool.get_connection()
    has_marker_table = _table_exists_ro(target_conn, "workstation_maintenance_markers")
    if (
        has_marker_table
        and target_conn.execute(
            "SELECT 1 FROM workstation_maintenance_markers WHERE marker_key = ?",
            (LEGACY_USER_BACKFILL_MARKER,),
        ).fetchone()
        is not None
    ):
        return copied

    ditto_conn, ditto_ok = _open_legacy_backfill_ro(
        ditto_db_path, target_path=target_path
    )
    meta_conn, meta_ok = _open_legacy_backfill_ro(
        metadata_db_path, target_path=target_path
    )
    try:
        with target_conn:
            if ditto_conn is not None:
                _backfill_ditto_user_tables(ditto_conn, target_conn, copied)
            if meta_conn is not None:
                _backfill_metadata_user_tables(meta_conn, target_conn, copied)
            if has_marker_table and ditto_ok and meta_ok:
                record_workstation_maintenance_marker(
                    target_conn, LEGACY_USER_BACKFILL_MARKER
                )
    finally:
        if ditto_conn is not None:
            ditto_conn.close()
        if meta_conn is not None:
            meta_conn.close()

    return copied


class ExecutionStorageProvider(Provider):
    """执行存储 Provider — 审计服务初始化 + 单账本/Paper/对账/券商事件存储."""

    scope = Scope.APP

    @provide
    def execution_database(self, sqlite_pool: SQLitePool) -> ExecutionDatabase:
        """Default shared binding retained for capability-level composition tests."""
        return ExecutionDatabase(sqlite_pool)

    @provide
    def execution_audit_service(
        self,
        database: ExecutionDatabase,
    ) -> ExecutionAuditService:
        """创建 ExecutionAuditService，仅在尚未通过迁移初始化时补建 schema."""
        service = ExecutionAuditService(database.pool)
        if not database.schema_initialized:
            service.init_schema()
        return service

    @provide
    def execution_sqlite_client(
        self,
        database: ExecutionDatabase,
    ) -> ExecutionSQLiteClient:
        """Execution 域 SQLiteClient（独立于 data 域实例）。"""
        return ExecutionSQLiteClient(database.pool)

    @provide
    def init_schema(
        self,
        database: ExecutionDatabase,
        sqlite_client: ExecutionSQLiteClient,
    ) -> None:
        """执行 execution 域 DDL（仅当未由 trading.sqlite 迁移初始化时运行）。"""
        if database.schema_initialized:
            return
        sqlite_client.executescript(BROKER_EVENTS_DDL + REPAIR_WORKFLOW_DDL)
        sqlite_client.commit()

    @provide
    def repair_workflow_store(
        self,
        sqlite_client: ExecutionSQLiteClient,
        _schema_initialized: None,
    ) -> SQLiteRepairWorkflowStore:
        """对账修复审批/执行状态存储."""
        return SQLiteRepairWorkflowStore(sqlite_client)

    @provide
    def account_event_journal(
        self,
        database: ExecutionDatabase,
        sqlite_client: ExecutionSQLiteClient,
        _schema_initialized: None,
    ) -> AccountEventJournalPort:
        """Bind the portfolio journal port to the thread-local SQLite client."""
        return SqliteAccountEventJournal(
            sqlite_client,
            ensure_schema=not database.schema_initialized,
        )

    @provide
    def paper_session_store(
        self,
        database: ExecutionDatabase,
        sqlite_client: ExecutionSQLiteClient,
        _schema_initialized: None,
    ) -> PaperSessionStorePort:
        """Bind formal paper sessions to the execution-owned SQLite store."""
        return SqlitePaperSessionStore(
            sqlite_client,
            ensure_schema=not database.schema_initialized,
        )

    @provide
    def broker_event_data_port(
        self,
        sqlite_client: ExecutionSQLiteClient,
        _schema_initialized: None,
    ) -> BrokerEventDataPort:
        """券商事件窄 Port."""
        return SqliteBrokerEventStore(sqlite_client)

    @provide
    def signal_execution_plan_store(
        self,
        database: ExecutionDatabase,
        sqlite_client: ExecutionSQLiteClient,
        _schema_initialized: None,
    ) -> SignalExecutionPlanStorePort:
        """Bind multi-fill plans & order draft batches to ``trading.sqlite``."""
        return SqliteSignalExecutionPlanStore(
            sqlite_client,
            ensure_schema=not database.schema_initialized,
        )

    @provide
    def market_workspace_store(
        self,
        database: ExecutionDatabase,
        sqlite_client: ExecutionSQLiteClient,
        _schema_initialized: None,
    ) -> MarketWorkspaceStorePort:
        """Bind watchlist, observations & custom calendar to ``trading.sqlite``."""
        return SqliteMarketWorkspaceStore(
            sqlite_client,
            ensure_schema=not database.schema_initialized,
        )

    @provide
    def research_workspace_store(
        self,
        database: ExecutionDatabase,
        sqlite_client: ExecutionSQLiteClient,
        _schema_initialized: None,
    ) -> ResearchWorkspaceStorePort:
        """Bind research drafts, notes & blind replay to ``trading.sqlite``."""
        return SqliteResearchWorkspaceStore(
            sqlite_client,
            ensure_schema=not database.schema_initialized,
        )
