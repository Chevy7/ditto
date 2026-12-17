"""Composition binding for the dedicated RPO=0 trading recovery unit."""

from __future__ import annotations

from collections.abc import Iterator

from dishka import Provider, Scope, provide
from ditto_data.config.data_store import DataStoreSettings
from ditto_execution.di import (
    ExecutionDatabase,
    backfill_user_authored_tables_into_trading,
    initialize_execution_storage,
)
from ditto_platform.foundation import SQLitePool
from ditto_strategy.spec_v3.portfolio_store import SQLiteStrategyPortfolioStore
from ditto_strategy.spec_v3.store import (
    SQLiteScreenerV2Store,
    SQLiteStrategySpecV3Store,
)

__all__ = ["TradingStorageProvider"]


class TradingStorageProvider(Provider):
    """Bind RPO=0 user-authored stores to ``trading/trading.sqlite``."""

    scope = Scope.APP

    @provide
    def execution_database(
        self,
        settings: DataStoreSettings,
    ) -> Iterator[ExecutionDatabase]:
        """Own the dedicated trading pool for one application lifetime."""
        database = settings.resolved_trading_sqlite_path
        database.parent.mkdir(parents=True, exist_ok=True)
        pool = SQLitePool(str(database))
        try:
            initialize_execution_storage(pool)
            backfill_user_authored_tables_into_trading(
                pool,
                metadata_db_path=settings.resolved_sqlite_path,
                ditto_db_path=settings.data_root / "state" / "ditto.sqlite",
            )
            yield ExecutionDatabase(pool, schema_initialized=True)
        finally:
            pool.close_all()

    @provide
    def strategy_spec_v3_store(
        self,
        execution_db: ExecutionDatabase,
    ) -> SQLiteStrategySpecV3Store:
        """Bind user-authored StrategySpecV3 definitions to ``trading.sqlite``."""
        store = SQLiteStrategySpecV3Store(execution_db.pool)
        store.init_schema()
        return store

    @provide
    def strategy_portfolio_store(
        self,
        execution_db: ExecutionDatabase,
    ) -> SQLiteStrategyPortfolioStore:
        """Bind user-authored StrategyPortfolio configs to ``trading.sqlite``."""
        store = SQLiteStrategyPortfolioStore(execution_db.pool)
        store.init_schema()
        return store

    @provide
    def screener_v2_store(
        self,
        sqlite_pool: SQLitePool,
        execution_db: ExecutionDatabase,
    ) -> SQLiteScreenerV2Store:
        """Store watched filters in ``trading.sqlite`` and saved runs in metadata."""
        store = SQLiteScreenerV2Store(sqlite_pool, filters_pool=execution_db.pool)
        store.init_schema()
        return store
