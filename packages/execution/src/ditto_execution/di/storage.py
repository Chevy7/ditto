"""Execution storage DI Provider — 审计服务、单账本、信号否决与 Paper 会话装配."""

from __future__ import annotations

from dishka import Provider, Scope, alias, provide
from ditto_platform.foundation import (
    LegacyCompatDatabase,
    SQLiteClient,
    WorkstationDatabase,
)
from ditto_portfolio.account_ledger import AccountEventJournalPort

from ditto_execution.audit import ExecutionAuditService
from ditto_execution.contracts import (
    BrokerEventDataPort,
    MarketWorkspaceStorePort,
    SignalExecutionPlanStorePort,
)
from ditto_execution.paper.session import PaperSessionStorePort
from ditto_execution.paper.sqlite_store import SqlitePaperSessionStore
from ditto_execution.signal_vetoes import SignalVetoStorePort
from ditto_execution.storage.sqlite.account_journal import SqliteAccountEventJournal
from ditto_execution.storage.sqlite.broker_events import (
    BROKER_EVENTS_DDL,
    SqliteBrokerEventStore,
)
from ditto_execution.storage.sqlite.market_workspace import SqliteMarketWorkspaceStore
from ditto_execution.storage.sqlite.reconciliation import SQLiteRepairWorkflowStore
from ditto_execution.storage.sqlite.schema import (
    REPAIR_WORKFLOW_DDL,
    SIGNAL_VETOES_DDL,
)
from ditto_execution.storage.sqlite.signal_plans import SqliteSignalExecutionPlanStore
from ditto_execution.storage.sqlite.signal_vetoes import SQLiteSignalVetoStore

__all__ = [
    "ExecutionSQLiteClient",
    "ExecutionStorageProvider",
]


class ExecutionSQLiteClient(SQLiteClient):
    """Nominal client that prevents execution storage from replacing data DI."""


class ExecutionStorageProvider(Provider):
    """执行存储 Provider — 审计服务初始化 + 单账本/Paper/对账/信号否决存储."""

    scope = Scope.APP

    @provide
    def execution_audit_service(
        self,
        database: WorkstationDatabase,
    ) -> ExecutionAuditService:
        """创建 ExecutionAuditService，仅在尚未通过迁移初始化时补建 schema."""
        service = ExecutionAuditService(database.pool)
        if not database.schema_initialized:
            service.init_schema()
        return service

    @provide
    def execution_sqlite_client(
        self,
        database: WorkstationDatabase,
    ) -> ExecutionSQLiteClient:
        """Execution 域 SQLiteClient（独立于 data 域实例）。"""
        return ExecutionSQLiteClient(database.pool)

    @provide
    def init_schema(
        self,
        database: WorkstationDatabase,
        sqlite_client: ExecutionSQLiteClient,
    ) -> None:
        """执行 execution 域 DDL（仅当未由 workstation.sqlite 迁移初始化时运行）。"""
        if database.schema_initialized:
            return
        sqlite_client.executescript(REPAIR_WORKFLOW_DDL + SIGNAL_VETOES_DDL)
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
        database: WorkstationDatabase,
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
        database: WorkstationDatabase,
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
        legacy_db: LegacyCompatDatabase,
    ) -> BrokerEventDataPort:
        """Legacy broker event store isolated from ``workstation.sqlite``."""
        client = SQLiteClient(legacy_db.pool)
        if not legacy_db.schema_initialized:
            client.executescript(BROKER_EVENTS_DDL)
            client.commit()
        return SqliteBrokerEventStore(client)

    @provide
    def signal_execution_plan_store(
        self,
        database: WorkstationDatabase,
        sqlite_client: ExecutionSQLiteClient,
        _schema_initialized: None,
    ) -> SignalExecutionPlanStorePort:
        """Bind multi-fill plans & order draft batches to ``workstation.sqlite``."""
        return SqliteSignalExecutionPlanStore(
            sqlite_client,
            ensure_schema=not database.schema_initialized,
        )

    @provide
    def market_workspace_store(
        self,
        database: WorkstationDatabase,
        sqlite_client: ExecutionSQLiteClient,
        _schema_initialized: None,
    ) -> MarketWorkspaceStorePort:
        """Bind watchlist, observations & custom calendar to ``workstation.sqlite``."""
        return SqliteMarketWorkspaceStore(
            sqlite_client,
            ensure_schema=not database.schema_initialized,
        )

    @provide
    def signal_veto_store(
        self,
        database: WorkstationDatabase,
        _schema_initialized: None,
    ) -> SQLiteSignalVetoStore:
        """Bind user ``signal_vetoes`` store to ``workstation.sqlite``."""
        store = SQLiteSignalVetoStore(database.pool)
        if not database.schema_initialized:
            store.init_schema()
        return store

    signal_veto_store_port = alias(
        source=SQLiteSignalVetoStore,
        provides=SignalVetoStorePort,
    )
