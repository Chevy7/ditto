"""Data-layer DI provider for Tier 1 Lake, ReferenceStore, and LakeCatalogStore."""

from __future__ import annotations

from dishka import Provider, Scope, alias, provide
from ditto_kernel.reference import ReferenceReaderPort
from ditto_platform.foundation import SQLiteClient

from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.config.data_store import DataStoreSettings
from ditto_data.ingestion.guards import FuyaoEmergencyFallbackGuard
from ditto_data.lake.cache import LakeHotCache
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.reference.store import ReferenceStore
from ditto_data.services.capital_store import CapitalStore
from ditto_data.services.fundamental_store import FundamentalStore
from ditto_data.services.macro_service import MacroService
from ditto_data.services.market_service import MarketService
from ditto_data.services.metadata_service import CalendarSessionQuery, MetadataService
from ditto_data.sources.bond.cn_bond_yield import CnBondYieldProvider
from ditto_data.sources.protocols import CnBondYieldProviderPort

__all__ = ["LakeDataProvider"]


class LakeDataProvider(Provider):
    """Register Tier 1 Lake, ReferenceStore, LakeCatalogStore & domain facades."""

    scope = Scope.APP

    @provide
    def reference_store(self, settings: DataStoreSettings) -> ReferenceStore:
        """Provide RPO=0 ``reference/reference.sqlite`` store under ``state_root``."""
        return ReferenceStore(settings.resolved_state_root)

    reference_reader_port = alias(
        source=ReferenceStore,
        provides=ReferenceReaderPort,
    )

    @provide
    def lake_catalog_store(self, settings: DataStoreSettings) -> LakeCatalogStore:
        """Provide rebuildable ``catalog/lake_catalog.sqlite`` under ``state_root``."""
        return LakeCatalogStore(settings.resolved_state_root)

    @provide
    def lake_partition_reader(self, settings: DataStoreSettings) -> LakePartitionReader:
        """Provide read-only Parquet reader bound to ``data_root / 'lake'``."""
        return LakePartitionReader(lake_root=settings.resolved_lake_root)

    @provide
    def lake_hot_cache(
        self,
        reader: LakePartitionReader,
        catalog_store: LakeCatalogStore,
    ) -> LakeHotCache:
        """Provide incremental per-year Parquet hot cache."""
        return LakeHotCache(reader=reader, catalog_store=catalog_store)

    @provide
    def lake_partition_writer(
        self,
        settings: DataStoreSettings,
        catalog_store: LakeCatalogStore,
    ) -> LakePartitionWriter:
        """Provide single-writer atomic Parquet partition writer."""
        return LakePartitionWriter(
            lake_root=settings.resolved_lake_root,
            catalog_store=catalog_store,
        )

    @provide
    def lake_query_service(
        self,
        cache: LakeHotCache,
        reference_store: ReferenceReaderPort,
    ) -> LakeQueryService:
        """Provide QueryClock-enforced Tier 1 Parquet query service."""
        return LakeQueryService(
            cache=cache,
            reference_store=reference_store,
        )

    @provide
    def fallback_guard(
        self, settings: DataStoreSettings
    ) -> FuyaoEmergencyFallbackGuard:
        """Provide persisted manual toggle for ``fuyao_fallback`` under ``runtime/``."""
        return FuyaoEmergencyFallbackGuard(state_root=settings.resolved_runtime_dir)

    @provide
    def cn_bond_yield_provider(self) -> CnBondYieldProvider:
        return CnBondYieldProvider(provider_mode="auto")

    cn_bond_yield_provider_port = alias(
        source=CnBondYieldProvider,
        provides=CnBondYieldProviderPort,
    )

    @provide
    def calendar_session_query(
        self, reference_store: ReferenceReaderPort
    ) -> CalendarSessionQuery:
        """Provide trading calendar session helper over ``ReferenceReaderPort``."""
        return CalendarSessionQuery(reference_store)

    @provide
    def metadata_service(
        self,
        reference_store: ReferenceStore,
        catalog_store: LakeCatalogStore,
        lake_query: LakeQueryService,
        sqlite_client: SQLiteClient,
    ) -> MetadataService:
        """Provide unified Lake + ReferenceStore + Universe metadata facade."""
        return MetadataService(
            reference_store=reference_store,
            catalog_store=catalog_store,
            lake_query=lake_query,
            sqlite_client=sqlite_client,
        )

    @provide
    def market_service(
        self,
        lake_query: LakeQueryService,
        catalog_store: LakeCatalogStore,
    ) -> MarketService:
        """Provide unified Lake market query facade."""
        return MarketService(lake_query=lake_query, catalog_store=catalog_store)

    @provide
    def capital_store(
        self,
        lake_query: LakeQueryService,
        catalog_store: LakeCatalogStore,
    ) -> CapitalStore:
        """Provide unified Lake capital & smart-money query facade."""
        return CapitalStore(lake_query=lake_query, catalog_store=catalog_store)

    @provide
    def fundamental_store(
        self,
        lake_query: LakeQueryService,
        catalog_store: LakeCatalogStore,
    ) -> FundamentalStore:
        """Provide unified Lake fundamental & financial TTM query facade."""
        return FundamentalStore(lake_query=lake_query, catalog_store=catalog_store)

    @provide
    def macro_service(
        self,
        lake_query: LakeQueryService,
        catalog_store: LakeCatalogStore,
    ) -> MacroService:
        """Provide unified Lake CN/US macro query facade."""
        return MacroService(lake_query=lake_query, catalog_store=catalog_store)
