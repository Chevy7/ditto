"""Data-layer DI provider for Tier 1 Parquet Lake + Tier 2 SQLite Control Store."""

from __future__ import annotations

from pathlib import Path

from dishka import Provider, Scope, provide

from ditto_data.ingestion.guards import FuyaoEmergencyFallbackGuard
from ditto_data.lake.cache import LakeHotCache
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.sources.bond.cn_bond_yield import CnBondYieldProvider
from ditto_data.state.backup import SQLiteBackupService
from ditto_data.state.control_store import StateControlStore

__all__ = ["LakeV2DataProvider"]


class LakeV2DataProvider(Provider):
    """Register Tier 1 Parquet Golden Lake and Tier 2 SQLite Control Store services."""

    scope = Scope.APP

    @provide
    def state_control_store(self, data_root: Path) -> StateControlStore:
        """Provide the WAL-mode Tier 2 SQLite control store under ``data/state/``."""
        return StateControlStore(data_root / "state")

    @provide
    def sqlite_backup_service(
        self,
        store: StateControlStore,
        data_root: Path,
    ) -> SQLiteBackupService:
        """Provide online hot-backup service for ``ditto.sqlite``."""
        return SQLiteBackupService(
            db_path=store.db_path,
            backup_dir=data_root / "state" / "backups",
        )

    @provide
    def lake_partition_reader(self, data_root: Path) -> LakePartitionReader:
        """Provide read-only Parquet partition reader."""
        return LakePartitionReader(lake_root=data_root / "lake")

    @provide
    def lake_hot_cache(
        self,
        reader: LakePartitionReader,
        store: StateControlStore,
    ) -> LakeHotCache:
        """Provide incremental per-year Parquet hot cache."""
        return LakeHotCache(reader=reader, control_store=store)

    @provide
    def lake_partition_writer(
        self,
        data_root: Path,
        store: StateControlStore,
    ) -> LakePartitionWriter:
        """Provide single-writer atomic Parquet partition writer."""
        return LakePartitionWriter(
            lake_root=data_root / "lake",
            control_store=store,
        )

    @provide
    def lake_query_service(
        self,
        cache: LakeHotCache,
        store: StateControlStore,
    ) -> LakeQueryService:
        """Provide QueryClock-enforced Tier 1 Parquet query service."""
        return LakeQueryService(
            cache=cache,
            control_store=store,
        )

    @provide
    def fallback_guard(self, data_root: Path) -> FuyaoEmergencyFallbackGuard:
        """Provide persisted manual toggle for ``fuyao_fallback`` source."""
        return FuyaoEmergencyFallbackGuard(state_root=data_root / "state")

    @provide
    def cn_bond_yield_provider(self) -> CnBondYieldProvider:
        """Provide China sovereign bond yield curve client."""
        return CnBondYieldProvider(provider_mode="auto")
