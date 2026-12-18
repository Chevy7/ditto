"""Composition binding for the consolidated ADR 0024 RPO=0 workstation database."""

from __future__ import annotations

from collections.abc import Iterator

from dishka import Provider, Scope, provide
from ditto_data.config.data_store import DataStoreSettings
from ditto_execution.di import (
    ExecutionDatabase,
    backfill_user_authored_tables_into_trading,
    initialize_workstation_storage,
)
from ditto_platform.foundation import SQLitePool
from ditto_strategy.spec_v3.portfolio_store import SQLiteStrategyPortfolioStore
from ditto_strategy.spec_v3.store import (
    SQLiteScreenerV2Store,
    SQLiteStrategySpecV3Store,
)

__all__ = ["TradingStorageProvider"]


class TradingStorageProvider(Provider):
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
            backfill_user_authored_tables_into_trading(
                pool,
                metadata_db_path=settings.data_root / "metadata" / "metadata.sqlite",
                ditto_db_path=settings.data_root / "state" / "ditto.sqlite",
            )
            yield pool
        finally:
            pool.close_all()

    @provide
    def execution_database(
        self,
        sqlite_pool: SQLitePool,
    ) -> ExecutionDatabase:
        """Bind ExecutionDatabase to the initialized ``workstation.sqlite`` pool."""
        return ExecutionDatabase(sqlite_pool, schema_initialized=True)

    @provide
    def strategy_spec_v3_store(
        self,
        execution_db: ExecutionDatabase,
    ) -> SQLiteStrategySpecV3Store:
        """Bind user-authored StrategySpecV3 definitions to ``workstation.sqlite``."""
        store = SQLiteStrategySpecV3Store(execution_db.pool)
        store.init_schema()
        return store

    @provide
    def strategy_portfolio_store(
        self,
        execution_db: ExecutionDatabase,
    ) -> SQLiteStrategyPortfolioStore:
        """Bind user-authored StrategyPortfolio configs to ``workstation.sqlite``."""
        store = SQLiteStrategyPortfolioStore(execution_db.pool)
        store.init_schema()
        return store

    @provide
    def screener_v2_store(
        self,
        execution_db: ExecutionDatabase,
    ) -> SQLiteScreenerV2Store:
        """Store both watched filters and saved runs in ``workstation.sqlite``."""
        store = SQLiteScreenerV2Store(execution_db.pool, filters_pool=execution_db.pool)
        store.init_schema()
        return store
