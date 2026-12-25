"""Features storage DI Provider — 自定义因子与外部信号 SQLite 存储装配."""

from pathlib import Path

from dishka import Provider, Scope, alias, provide
from ditto_platform.foundation import (
    SQLitePool,
    WorkstationDatabase,
)

from ditto_features.custom_factors import (
    CustomFactorStorePort,
    ExternalAlphaSignalStorePort,
)
from ditto_features.storage.sqlite.custom_factors import (
    SQLiteCustomFactorStore,
    SQLiteExternalAlphaSignalStore,
)

__all__ = [
    "FeaturesStorageProvider",
    "open_custom_factor_store",
    "open_external_alpha_signal_store",
]


class FeaturesStorageProvider(Provider):
    """自定义因子与外部信号 SQLite 存储 Provider."""

    scope = Scope.APP

    @provide
    def custom_factor_store(
        self,
        workstation_db: WorkstationDatabase,
    ) -> SQLiteCustomFactorStore:
        """Bind user-authored ``custom_factors`` store to ``workstation.sqlite``."""
        store = SQLiteCustomFactorStore(workstation_db.pool)
        if not workstation_db.schema_initialized:
            store.init_schema()
        return store

    @provide
    def external_alpha_signal_store(
        self,
        workstation_db: WorkstationDatabase,
    ) -> SQLiteExternalAlphaSignalStore:
        """Bind ``external_alpha_signals`` store to ``workstation.sqlite``."""
        store = SQLiteExternalAlphaSignalStore(workstation_db.pool)
        if not workstation_db.schema_initialized:
            store.init_schema()
        return store

    custom_factor_store_port = alias(
        source=SQLiteCustomFactorStore,
        provides=CustomFactorStorePort,
    )
    external_alpha_signal_store_port = alias(
        source=SQLiteExternalAlphaSignalStore,
        provides=ExternalAlphaSignalStorePort,
    )


def open_custom_factor_store(
    pool: SQLitePool | Path,
    *,
    read_only: bool = False,
) -> CustomFactorStorePort:
    """Construct a workstation-backed ``CustomFactorStorePort`` for SDK usage."""
    return SQLiteCustomFactorStore(pool, read_only=read_only)


def open_external_alpha_signal_store(
    pool: SQLitePool | Path,
    *,
    read_only: bool = False,
) -> ExternalAlphaSignalStorePort:
    """Construct a workstation-backed ``ExternalAlphaSignalStorePort`` for SDK usage."""
    return SQLiteExternalAlphaSignalStore(pool, read_only=read_only)
