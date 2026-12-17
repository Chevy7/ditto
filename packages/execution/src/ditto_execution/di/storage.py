"""Execution storage DI Provider — 审计服务、单账本与 Paper 会话装配."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path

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
    "TRADING_SQLITE_MIGRATIONS",
    "ExecutionDatabase",
    "ExecutionSQLiteClient",
    "ExecutionStorageProvider",
    "backfill_user_authored_tables_into_trading",
    "initialize_execution_storage",
]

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

TRADING_SQLITE_MIGRATIONS: tuple[SQLiteMigration, ...] = (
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
)


@dataclass(frozen=True, slots=True)
class ExecutionDatabase:
    """Nominal execution database binding selected by the composition root."""

    pool: SQLitePool
    schema_initialized: bool = False


class ExecutionSQLiteClient(SQLiteClient):
    """Nominal client that prevents execution storage from replacing data DI."""


def initialize_execution_storage(pool: SQLitePool) -> None:
    """Apply ordered PRAGMA user_version migrations to ``trading.sqlite``."""
    run_sqlite_migrations(pool.get_connection(), TRADING_SQLITE_MIGRATIONS)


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


def backfill_user_authored_tables_into_trading(
    pool: SQLitePool,
    *,
    metadata_db_path: Path | None = None,
    ditto_db_path: Path | None = None,
) -> dict[str, int]:
    """
    Idempotently copy legacy user-authored rows into ``trading.sqlite`` v4.

    Reads legacy ``metadata.sqlite`` and ``ditto.sqlite`` in read-only mode
    without modifying or creating them, and uses ``INSERT OR IGNORE`` so
    subsequent boots are zero-cost no-ops while existing personal configs
    survive the RPO=0 consolidation into ``trading.sqlite``.
    """
    copied: dict[str, int] = {
        "alert_preferences": 0,
        "strategy_specs_v3": 0,
        "strategy_portfolios": 0,
        "strategy_portfolio_members": 0,
        "screener_watched_filters": 0,
    }
    target_path = (
        pool.db_path.expanduser().resolve(strict=False) if pool.db_path else None
    )
    target_conn = pool.get_connection()

    def _open_ro(path: Path | None) -> sqlite3.Connection | None:
        if path is None:
            return None
        resolved = path.expanduser().resolve(strict=False)
        if not resolved.exists() or (
            target_path is not None and resolved == target_path
        ):
            return None
        try:
            src = sqlite3.connect(f"file:{resolved}?mode=ro", uri=True)
            src.row_factory = sqlite3.Row
            return src
        except sqlite3.Error:
            return None

    ditto_conn = _open_ro(ditto_db_path)
    if ditto_conn is not None:
        try:
            with target_conn:
                copied["alert_preferences"] = _copy_table_rows_ignore(
                    ditto_conn, target_conn, "alert_preferences"
                )
        finally:
            ditto_conn.close()

    meta_conn = _open_ro(metadata_db_path)
    if meta_conn is not None:
        try:
            with target_conn:
                for tbl in (
                    "strategy_specs_v3",
                    "strategy_portfolios",
                    "strategy_portfolio_members",
                    "screener_watched_filters",
                ):
                    copied[tbl] = _copy_table_rows_ignore(meta_conn, target_conn, tbl)
        finally:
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
