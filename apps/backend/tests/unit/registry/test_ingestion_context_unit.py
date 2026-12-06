"""Tests for ingestion registry context wiring."""

from __future__ import annotations

from contextlib import contextmanager
from unittest.mock import MagicMock

from ditto_application.fund_share_coverage import FundShareCoverage
from ditto_application.processes.ingestion.bootstrap_planner import BootstrapPlanner
from ditto_apps.registry.contexts import ingestion as ingestion_context
from ditto_data.catalog import (
    DataCatalogReader,
    DataCatalogWriter,
    InMemoryDataCatalog,
)
from ditto_data.catalog.provider_payload import (
    ProviderPayloadReader,
    ProviderPayloadWriter,
)
from ditto_data.catalog.source_snapshot import ProviderSnapshotReader
from ditto_data.ingestion.partition_state import PartitionLifecycleReader
from ditto_data.sources.registry import SourceRegistry
from ditto_platform.foundation import FileLockManager


class _FakeContainer:
    def __init__(self, services: dict[type[object], object]) -> None:
        self._services = services
        self.closed = False

    def get(self, key: type[object]) -> object:
        return self._services[key]

    def close(self) -> None:
        self.closed = True


def _assert_reattestation_wiring(
    dependencies: dict[str, object],
    *,
    coordinator: object,
    snapshots: object,
    lifecycle: object,
    ingestion_logs: object,
) -> None:
    assert dependencies["ingestion"] is coordinator
    assert dependencies["snapshots"] is snapshots
    assert dependencies["lifecycle"] is lifecycle
    verifier = dependencies["verifier"]
    assert isinstance(verifier, ingestion_context.PersistedIngestionEvidenceVerifier)
    assert verifier.snapshots is snapshots
    assert verifier.lifecycle is lifecycle
    assert verifier.ingestion_logs is ingestion_logs


def test_create_ingestion_bundle_wires_runtime_ports(mocker, tmp_path) -> None:
    """Composition root should wire catalog/snapshot/lifecycle ports into evidence."""
    catalog = InMemoryDataCatalog()
    snapshots = MagicMock(spec=ProviderSnapshotReader)
    lifecycle = MagicMock(spec=PartitionLifecycleReader)
    coverage = MagicMock(spec=FundShareCoverage)
    file_locks = FileLockManager(tmp_path / "locks")
    source_registry = SourceRegistry()
    prepare_context = MagicMock(spec=ingestion_context.PrepareContextObservations)
    prepare_index = MagicMock(spec=ingestion_context.PrepareIndexWeights)
    prepare_indicators = MagicMock(spec=ingestion_context.PrepareFinancialIndicators)
    prepare_pledge = MagicMock(spec=ingestion_context.PreparePledgeHistory)
    prepare_etf_listings, prepare_etf_nav = (
        MagicMock(spec=ingestion_context.PrepareETFListings),
        MagicMock(spec=ingestion_context.PrepareEtfNav),
    )
    services = {
        ingestion_context.ProviderSnapshotQuery: MagicMock(),
        ingestion_context.DataStoreSettings: MagicMock(data_root=tmp_path),
        ingestion_context.MetadataService: MagicMock(),
        ingestion_context.MarketService: MagicMock(),
        ingestion_context.MarketWriteService: MagicMock(),
        ingestion_context.FundamentalStore: MagicMock(),
        ingestion_context.CapitalStore: MagicMock(),
        ingestion_context.MacroService: MagicMock(),
        ingestion_context.SourceAccessor: MagicMock(),
        ingestion_context.IngestionLogStore: MagicMock(),
        ingestion_context.IngestionCursorStore: MagicMock(),
        ingestion_context.ExchangeTransformers: MagicMock(),
        ingestion_context.CheckDataQualityHandler: MagicMock(),
        ingestion_context.EtfReferenceConfigSource: MagicMock(),
        SourceRegistry: source_registry,
        DataCatalogReader: catalog,
        DataCatalogWriter: catalog,
        ProviderPayloadReader: MagicMock(spec=ProviderPayloadReader),
        ProviderPayloadWriter: MagicMock(spec=ProviderPayloadWriter),
        ProviderSnapshotReader: snapshots,
        PartitionLifecycleReader: lifecycle,
        FundShareCoverage: coverage,
        FileLockManager: file_locks,
        ingestion_context.SourceHealthEvidenceReader: MagicMock(),
        BootstrapPlanner: MagicMock(),
        ingestion_context.IngestionEvidenceCommitter: MagicMock(),
        ingestion_context.PrepareContextObservations: prepare_context,
        ingestion_context.PrepareIndexWeights: prepare_index,
        ingestion_context.PrepareFinancialIndicators: prepare_indicators,
        ingestion_context.PreparePledgeHistory: prepare_pledge,
        ingestion_context.PrepareETFListings: prepare_etf_listings,
        ingestion_context.PrepareEtfNav: prepare_etf_nav,
    }
    container = _FakeContainer(services)
    coordinator = MagicMock()
    captured_services: dict[str, object] = {}
    captured_kwargs: dict[str, object] = {}

    @contextmanager
    def fake_create_coordinator(*args: object, **kwargs: object):
        captured_services["services"] = args[0]
        captured_kwargs.update(kwargs)
        yield coordinator

    mocker.patch.object(
        ingestion_context,
        "make_app_container",
        return_value=container,
    )
    mocker.patch.object(
        ingestion_context,
        "create_coordinator",
        side_effect=fake_create_coordinator,
    )
    manager = mocker.patch.object(
        ingestion_context, "BackfillManager", return_value=MagicMock()
    )
    mocker.patch.object(
        ingestion_context,
        "MetadataQueryFacade",
        return_value=MagicMock(),
    )
    retry_manager_cls = mocker.patch.object(
        ingestion_context,
        "RetryManager",
        return_value=MagicMock(),
    )
    reattestation = MagicMock()
    reattestation_cls = mocker.patch.object(
        ingestion_context,
        "SparsePITReattestationProcess",
        create=True,
        return_value=reattestation,
    )

    with ingestion_context.create_ingestion_bundle(source="tushare") as bundle:
        assert bundle.coordinator is coordinator
        assert bundle.sparse_pit_reattestation is reattestation

    coordinator_services = captured_services["services"]
    assert isinstance(coordinator_services, ingestion_context.CoordinatorServices)
    assert coordinator_services.source_registry is source_registry
    runtime = captured_kwargs["runtime"]
    assert isinstance(runtime, ingestion_context.CoordinatorRuntimeContext)
    assert runtime.catalog_reader is catalog
    assert runtime.catalog_writer is catalog
    # #394:证据 saga 恒开启,完成事实端口随协调器下发。
    assert (
        runtime.evidence_committer
        is services[ingestion_context.IngestionEvidenceCommitter]
    )
    assert runtime.provider_payload_reader is services[ProviderPayloadReader]
    assert runtime.provider_payload_writer is services[ProviderPayloadWriter]
    assert runtime.snapshot_reader is snapshots
    assert runtime.lifecycle_reader is lifecycle
    assert runtime.fund_share_coverage is coverage
    assert runtime.file_locks is file_locks
    assert manager.call_args.kwargs["publish_observations"] == {
        ingestion_context.ETF_BASIC_DATASET: prepare_etf_listings.run,
        ingestion_context.ETF_NAV_DATASET: prepare_etf_nav.run,
        ingestion_context.INDEX_WEIGHT_DATASET: prepare_index.run,
        ingestion_context.FINANCIAL_INDICATOR_DATASET: prepare_indicators.run,
        ingestion_context.PLEDGE_RATIO_DATASET: prepare_pledge.run,
        **dict.fromkeys(
            ingestion_context.CONTEXT_OBSERVATION_KEYS, prepare_context.run
        ),
    }
    assert (
        runtime.source_health_reader
        is services[ingestion_context.SourceHealthEvidenceReader]
    )
    assert "data_catalog_reader" not in retry_manager_cls.call_args.kwargs
    _assert_reattestation_wiring(
        reattestation_cls.call_args.kwargs,
        coordinator=coordinator,
        snapshots=snapshots,
        lifecycle=lifecycle,
        ingestion_logs=services[ingestion_context.IngestionLogStore],
    )
    assert container.closed
