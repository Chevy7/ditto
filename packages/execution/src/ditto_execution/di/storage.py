"""Execution storage DI Provider — 审计服务、单账本与 Paper 会话装配."""

from __future__ import annotations

from dataclasses import dataclass

from dishka import Provider, Scope, provide
from ditto_platform.foundation import (
    SQLiteClient,
    SQLiteMigration,
    SQLitePool,
    run_sqlite_migrations,
)
from ditto_portfolio.account_ledger import AccountEventJournalPort

from ditto_execution.audit import EXECUTION_AUDIT_DDL, ExecutionAuditService
from ditto_execution.contracts import BrokerEventDataPort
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
from ditto_execution.storage.sqlite.reconciliation import (
    REPAIR_WORKFLOW_DDL,
    SQLiteRepairWorkflowStore,
)

__all__ = [
    "TRADING_SQLITE_MIGRATIONS",
    "ExecutionDatabase",
    "ExecutionSQLiteClient",
    "ExecutionStorageProvider",
    "initialize_execution_storage",
]

TRADING_SQLITE_MIGRATIONS: tuple[SQLiteMigration, ...] = (
    SQLiteMigration(
        version=1,
        name="initial_trading_ledger_v1",
        sql=(
            EXECUTION_AUDIT_DDL
            + BROKER_EVENTS_DDL
            + REPAIR_WORKFLOW_DDL
            + ACCOUNT_JOURNAL_DDL
            + PAPER_SESSION_DDL
        ),
    ),
)


@dataclass(frozen=True, slots=True)
class ExecutionDatabase:
    """Nominal execution database binding selected by the composition root."""

    pool: SQLitePool


class ExecutionSQLiteClient(SQLiteClient):
    """Nominal client that prevents execution storage from replacing data DI."""


def initialize_execution_storage(pool: SQLitePool) -> None:
    """Apply ordered PRAGMA user_version migrations to ``trading.sqlite``."""
    run_sqlite_migrations(pool.get_connection(), TRADING_SQLITE_MIGRATIONS)
    ExecutionAuditService(pool).init_schema()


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
        """创建 ExecutionAuditService 并初始化 schema."""
        service = ExecutionAuditService(database.pool)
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
    def init_schema(self, sqlite_client: ExecutionSQLiteClient) -> None:
        """执行 execution 域 DDL（应用级单次初始化）。"""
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
        sqlite_client: ExecutionSQLiteClient,
        _schema_initialized: None,
    ) -> AccountEventJournalPort:
        """Bind the portfolio journal port to the thread-local SQLite client."""
        return SqliteAccountEventJournal(sqlite_client)

    @provide
    def paper_session_store(
        self,
        sqlite_client: ExecutionSQLiteClient,
        _schema_initialized: None,
    ) -> PaperSessionStorePort:
        """Bind formal paper sessions to the execution-owned SQLite store."""
        return SqlitePaperSessionStore(sqlite_client)

    @provide
    def broker_event_data_port(
        self,
        sqlite_client: ExecutionSQLiteClient,
        _schema_initialized: None,
    ) -> BrokerEventDataPort:
        """券商事件窄 Port."""
        return SqliteBrokerEventStore(sqlite_client)
