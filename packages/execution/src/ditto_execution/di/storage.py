"""Execution storage DI Provider — 审计服务、单账本与 Paper 会话装配."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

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
