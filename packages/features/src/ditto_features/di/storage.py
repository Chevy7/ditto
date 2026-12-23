"""Features storage DI Provider — 衍生数据 SQLite 存储装配."""

from pathlib import Path

from dishka import Provider, Scope, alias, provide
from ditto_platform.foundation import (
    LegacyCompatDatabase,
    SQLiteClient,
    SQLitePool,
    WorkstationDatabase,
)

from ditto_features.custom_factors import (
    CustomFactorStorePort,
    ExternalAlphaSignalStorePort,
)
from ditto_features.evaluation.run_store_port import FactorEvaluationRunStorePort
from ditto_features.services.derived_catalog_service import DerivedCatalogService
from ditto_features.storage.sqlite.custom_factors import (
    SQLiteCustomFactorStore,
    SQLiteExternalAlphaSignalStore,
)
from ditto_features.storage.sqlite.derived import (
    SQLiteDerivedCatalogReader,
    SQLiteDerivedCatalogWriter,
)
from ditto_features.storage.sqlite.evaluation_run_store import (
    SQLiteFactorEvaluationRunStore,
)

__all__ = [
    "FeaturesStorageProvider",
    "open_custom_factor_store",
    "open_external_alpha_signal_store",
]


class FeaturesStorageProvider(Provider):
    """衍生数据 Provider — SQLite catalog 读写与域服务."""

    scope = Scope.APP

    @provide
    def derived_catalog_reader(
        self,
        legacy_db: LegacyCompatDatabase,
    ) -> SQLiteDerivedCatalogReader:
        """Legacy derived catalog reader isolated from ``workstation.sqlite``."""
        return SQLiteDerivedCatalogReader(SQLiteClient(legacy_db.pool))

    @provide
    def derived_catalog_writer(
        self,
        legacy_db: LegacyCompatDatabase,
    ) -> SQLiteDerivedCatalogWriter:
        """Legacy derived catalog writer isolated from ``workstation.sqlite``."""
        return SQLiteDerivedCatalogWriter(SQLiteClient(legacy_db.pool))

    @provide
    def derived_catalog_service(
        self,
        derived_catalog_reader: SQLiteDerivedCatalogReader,
        derived_catalog_writer: SQLiteDerivedCatalogWriter,
    ) -> DerivedCatalogService:
        """统一派生 catalog 记录服务."""
        return DerivedCatalogService(
            catalog_reader=derived_catalog_reader,
            catalog_writer=derived_catalog_writer,
        )

    @provide
    def factor_evaluation_run_store(
        self,
        legacy_db: LegacyCompatDatabase,
    ) -> SQLiteFactorEvaluationRunStore:
        """Legacy factor evaluation run store isolated from ``workstation.sqlite``."""
        store = SQLiteFactorEvaluationRunStore(SQLiteClient(legacy_db.pool))
        store.init_schema()
        return store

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
    factor_evaluation_run_store_port = alias(
        source=SQLiteFactorEvaluationRunStore,
        provides=FactorEvaluationRunStorePort,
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
