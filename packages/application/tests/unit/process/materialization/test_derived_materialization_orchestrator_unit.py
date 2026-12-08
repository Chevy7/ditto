"""Tests for the Phase 3 derived materialization service."""

from __future__ import annotations

from dataclasses import asdict, replace
from datetime import UTC, date, datetime
from hashlib import sha256
from pathlib import Path
from unittest.mock import MagicMock

import ditto_application.processes.materialization.orchestrator as orchestrator_module
import orjson
import polars as pl
import pytest
from ditto_application.exceptions import AppProcessError, AppQueryError
from ditto_application.processes.materialization.orchestrator import (
    DerivedMaterializationOrchestrator,
    RuntimeDerivedInputProvider,
)
from ditto_application.processes.materialization.types import (
    DerivedInput,
    InMemoryDerivedInputProvider,
    InputContext,
)
from ditto_application.settings import ResearchExecutionSettings
from ditto_data.catalog.contracts import DataAssetRef
from ditto_data.lineage.sqlite_store import SQLiteDataLineage
from ditto_data.services.canonical_data import CanonicalDataService
from ditto_features.compile_cache import SQLiteCompileCache
from ditto_features.derived_types import (
    DerivedRole,
    DerivedSpec,
    MaterializationProfile,
)
from ditto_features.errors import DerivedIntegrityError, DerivedVersionError
from ditto_features.expression import (
    Analysis,
    CompiledDerivedExpression,
    CompileIdentity,
)
from ditto_features.materialization import (
    DerivedExecutionPlan,
    DerivedMaterializationRequest,
    DerivedMaterializationResult,
)
from ditto_features.materialization.models import (
    DerivedRunMode,
    DerivedRunStatus,
    DerivedRunTrigger,
    DerivedVersionStatus,
)
from ditto_features.materialization.provenance import (
    SourceSnapshotProvenance,
)
from ditto_features.materialization.publication import CompatibilityManifest
from ditto_features.models.derived import (
    DerivedCheckpointRecord,
    DerivedCheckpointStatus,
    DerivedSpecRecord,
    DerivedVersionRecord,
)
from ditto_features.services import (
    ArtifactPersistenceService,
    DerivedArtifactReader,
    DerivedCatalogService,
)
from ditto_features.storage.sqlite.derived import (
    SQLiteDerivedCatalogReader,
    SQLiteDerivedCatalogWriter,
)
from ditto_kernel.strategy import ExecutionPolicy
from packages.application.tests.published_materialization_support import (
    materialize_factor,
    publish_market_inputs,
)


def _spec(profile: MaterializationProfile) -> DerivedSpec:
    role = (
        DerivedRole.FACTOR
        if profile != MaterializationProfile.DERIVE
        else DerivedRole.FEATURE
    )
    return DerivedSpec(
        id=f"{profile.name.lower()}.alpha_simple",
        version=3,
        role=role,
        materialization_profile=profile,
        expression="ts_delta(close, 1)",
    )


def _input_frame() -> pl.DataFrame:
    return pl.DataFrame(
        {
            "instrument_id": [1, 1, 2, 2],
            "trade_date": [
                date(2026, 3, 10),
                date(2026, 3, 11),
                date(2026, 3, 10),
                date(2026, 3, 11),
            ],
            "close": [10.0, 11.0, 20.0, 18.0],
        }
    )


def _compiled_expression(spec: DerivedSpec) -> CompiledDerivedExpression:
    return CompiledDerivedExpression(
        derived_id=spec.id,
        version=spec.version,
        steps=(pl.col("close"),),
        analysis=Analysis(
            dependencies=("market.close",),
            operator_names=("identity",),
            lookback=0,
            requires_full_day=False,
            scope="cross_section",
        ),
        compile_identity=CompileIdentity(
            compile_input_hash="hash-input",
            operator_fingerprint="ops",
            compiler_fingerprint="compiler",
            cache_key="cache-key",
            engine_codegen_version="expr-v1",
            analysis_version="analysis-v1",
            polars_version=pl.__version__,
            expr_serialization_format="repr",
        ),
    )


def _write_market_truth_layers(data_root: Path) -> None:
    market_root = data_root / "market" / "stock"
    (market_root / "bars").mkdir(parents=True, exist_ok=True)
    (market_root / "adj").mkdir(parents=True, exist_ok=True)
    (market_root / "status").mkdir(parents=True, exist_ok=True)
    pl.DataFrame(
        {
            "instrument_id": [1, 1],
            "trade_date": [date(2026, 3, 10), date(2026, 3, 11)],
            "close": [10.0, 11.0],
            "volume": [100.0, 110.0],
        }
    ).write_parquet(market_root / "bars" / "2026.parquet")
    pl.DataFrame(
        {
            "instrument_id": [1, 1],
            "trade_date": [date(2026, 3, 10), date(2026, 3, 11)],
            "adj_factor": [1.0, 1.1],
        }
    ).write_parquet(market_root / "adj" / "2026.parquet")
    pl.DataFrame(
        {
            "instrument_id": [1, 1],
            "trade_date": [date(2026, 3, 10), date(2026, 3, 11)],
            "is_suspended": [False, True],
            "suspend_timing": [None, None],
            "is_st": [False, False],
            "st_type": [None, None],
            "list_status": ["L", "L"],
            "source": ["test", "test"],
            "source_ticker": ["000001.SZ", "000001.SZ"],
        }
    ).write_parquet(market_root / "status" / "2026.parquet")


def _catalog_service(sqlite_client, artifact_root: Path) -> DerivedCatalogService:
    del artifact_root
    return DerivedCatalogService(
        catalog_reader=SQLiteDerivedCatalogReader(sqlite_client),
        catalog_writer=SQLiteDerivedCatalogWriter(sqlite_client),
    )


def _seed_spec(
    catalog_service: DerivedCatalogService,
    spec: DerivedSpec,
    *,
    status: str = DerivedVersionStatus.PUBLISHED,
    is_online: bool = True,
    is_primary: bool = True,
    minimum_close_coverage: float | None = None,
) -> None:
    payload = asdict(spec)
    if minimum_close_coverage is not None:
        payload["minimum_close_coverage"] = minimum_close_coverage
    catalog_service.save_spec(
        DerivedSpecRecord(
            derived_id=spec.id,
            version=spec.version,
            role=spec.role.value,
            materialization_profile=spec.materialization_profile.value,
            spec_hash=f"hash:{spec.id}:v{spec.version}",
            spec_json=payload,
            created_at="2026-03-13T10:00:00+08:00",
        )
    )
    catalog_service.save_version(
        DerivedVersionRecord(
            derived_id=spec.id,
            version=spec.version,
            status=status,
            engine_version="expr-v1",
            is_online=is_online,
            is_primary=is_primary,
            created_at="2026-03-13T10:00:00+08:00",
            updated_at=None,
        )
    )


def _read_publication_payload(
    catalog_service: DerivedCatalogService,
    data_root: Path,
    *,
    derived_id: str,
    version: int,
    run_id: str,
) -> dict:
    """读取一次 run 的 artifact metadata publication 块（产物身份唯一载体）."""
    partition = catalog_service.list_partitions(derived_id, version, run_id)[0]
    metadata_path = (
        data_root / partition.partition_path
    ).parent / "artifact_metadata.json"
    payload = orjson.loads(metadata_path.read_bytes())
    return payload["publication"]


class _BoundInputProvider(InMemoryDerivedInputProvider):
    """A single seam returns the frame and its actual provenance together."""

    def __init__(self, snapshot_ids: tuple[str, ...]) -> None:
        super().__init__({"factor.alpha_snapshot_set": _input_frame()})
        self._snapshot_ids = snapshot_ids

    def load_input(self, context: InputContext) -> DerivedInput:
        provenance = SourceSnapshotProvenance.from_ids(self._snapshot_ids)
        return replace(
            super().load_input(context),
            source_snapshot_id=provenance.source_snapshot_id,
            source_snapshot_ids=provenance.source_snapshot_ids,
        )


def test_make_run_record_accepts_context_object() -> None:
    """Run record assembly should expose a single context-shaped API."""
    spec = _spec(MaterializationProfile.SERIES)
    request = DerivedMaterializationRequest(
        derived_id=spec.id,
        version=spec.version,
        mode=DerivedRunMode.INCREMENTAL,
        request_start="2026-03-10",
        request_end="2026-03-11",
        trigger=DerivedRunTrigger.SCHEDULED,
        source_snapshot_id="snapshot-main",
    )
    plan = DerivedExecutionPlan(
        derived_id=spec.id,
        version=spec.version,
        profile=spec.materialization_profile,
        mode=request.mode,
        request_start=request.request_start,
        request_end=request.request_end,
        compute_start="2026-03-09",
        compute_end="2026-03-11",
        partitions=("2026",),
        lookback=1,
        requires_full_day=False,
    )
    ctx = orchestrator_module.MaterializationRunRecordContext(
        run_id="drv-test",
        spec=spec,
        request=request,
        plan=plan,
        status=DerivedRunStatus.SUCCESS,
        rows_written=12,
        partitions_written=("2026",),
        created_at="2026-03-13T10:00:00+08:00",
        started_at="2026-03-13T10:00:00+08:00",
        finished_at="2026-03-13T10:01:00+08:00",
    )

    record = orchestrator_module._make_run_record(ctx)

    assert record.run_id == "drv-test"
    assert record.derived_id == spec.id
    assert record.mode == DerivedRunMode.INCREMENTAL.value
    assert record.trigger == DerivedRunTrigger.SCHEDULED.value
    assert record.compute_start == "2026-03-09"
    assert record.source_snapshot_id == "snapshot-main"
    assert record.status == DerivedRunStatus.SUCCESS.value
    assert record.rows_written == 12
    assert record.partitions_written == ("2026",)


def test_persist_materialized_data_accepts_context_object() -> None:
    """Materialized data persistence should expose one context-shaped API."""
    spec = _spec(MaterializationProfile.DERIVE)
    spec_record = DerivedSpecRecord(
        derived_id=spec.id,
        version=spec.version,
        role=spec.role.value,
        materialization_profile=spec.materialization_profile.value,
        spec_hash="hash",
        spec_json=asdict(spec),
        created_at="2026-03-13T10:00:00+08:00",
    )
    request = DerivedMaterializationRequest(
        derived_id=spec.id,
        version=spec.version,
        mode=DerivedRunMode.INCREMENTAL,
        request_start="2026-03-10",
        request_end="2026-03-11",
        trigger=DerivedRunTrigger.MANUAL,
        source_snapshot_id="snapshot-main",
    )
    plan = DerivedExecutionPlan(
        derived_id=spec.id,
        version=spec.version,
        profile=spec.materialization_profile,
        mode=request.mode,
        request_start=request.request_start,
        request_end=request.request_end,
        compute_start="2026-03-10",
        compute_end="2026-03-11",
        partitions=(),
        lookback=0,
        requires_full_day=False,
    )
    artifact_writer = MagicMock()
    service = DerivedMaterializationOrchestrator(
        orchestrator_module.MaterializationRuntimePorts(
            catalog_service=MagicMock(),
            compile_cache_service=MagicMock(),
            artifact_writer=artifact_writer,
            input_provider=MagicMock(),
        )
    )
    ctx = orchestrator_module.MaterializedDataPersistenceContext(
        spec=spec,
        spec_record=spec_record,
        request=request,
        plan=plan,
        compiled=_compiled_expression(spec),
        run=orchestrator_module._RunIdentity(
            "drv-test",
            "2026-03-13T10:00:00+08:00",
        ),
        materialized_frame=_input_frame(),
        source_snapshot_ids=("snapshot-main",),
    )

    result = service._persist_materialized_data(ctx)

    artifact_writer.write_ephemeral_result.assert_called_once()
    assert result.run_id == "drv-test"
    assert result.status == DerivedRunStatus.SUCCESS
    assert result.rows_written == 4


def test_orchestrator_accepts_runtime_ports_context() -> None:
    """Orchestrator construction should expose one runtime ports object."""
    catalog_service = MagicMock()
    compile_cache_service = MagicMock()
    artifact_writer = MagicMock()
    input_provider = MagicMock()
    ports = orchestrator_module.MaterializationRuntimePorts(
        catalog_service=catalog_service,
        compile_cache_service=compile_cache_service,
        artifact_writer=artifact_writer,
        input_provider=input_provider,
    )

    service = DerivedMaterializationOrchestrator(ports)

    assert service._catalog_service is catalog_service
    assert service._compile_cache_service is compile_cache_service
    assert service._artifact_writer is artifact_writer
    assert service._input_provider is input_provider


class TestDerivedMaterializationOrchestrator:
    """Tests for unified derived materialization."""

    def test_series_materialization_writes_artifact_and_runtime_metadata(
        self,
        sqlite_client,
        tmp_path: Path,
    ) -> None:
        """Durable profiles should write artifacts, checkpoint, and state."""
        spec = _spec(MaterializationProfile.SERIES)
        catalog_service = _catalog_service(sqlite_client, tmp_path)
        _seed_spec(catalog_service, spec)
        service = DerivedMaterializationOrchestrator(
            orchestrator_module.MaterializationRuntimePorts(
                catalog_service=catalog_service,
                compile_cache_service=SQLiteCompileCache(sqlite_client),
                input_provider=InMemoryDerivedInputProvider({spec.id: _input_frame()}),
                artifact_writer=ArtifactPersistenceService(tmp_path),
            )
        )

        result = service.materialize(
            DerivedMaterializationRequest(
                derived_id=spec.id,
                version=3,
                mode=DerivedRunMode.FULL,
                request_start="2026-03-10",
                request_end="2026-03-11",
                trigger=DerivedRunTrigger.MANUAL,
                source_snapshot_id="market:20260311-001",
            )
        )

        assert result.rows_written == 4
        assert result.partitions_written == ("2026",)
        state = catalog_service.get_state(spec.id)
        assert state is not None
        assert state.latest_run_status == "SUCCESS"
        partitions = catalog_service.list_partitions(spec.id, 3, result.run_id)
        assert len(partitions) == 1
        artifact_path = tmp_path / partitions[0].partition_path
        assert artifact_path.exists()
        metadata_path = artifact_path.parent / "artifact_metadata.json"
        assert metadata_path.exists()
        payload = orjson.loads(metadata_path.read_bytes())
        assert payload["compile_identity"]["cache_key"]

    def test_derive_materialization_is_ephemeral_only(
        self,
        sqlite_client,
        tmp_path: Path,
    ) -> None:
        """DERIVE profile should keep runtime records without durable artifact/state."""
        spec = _spec(MaterializationProfile.DERIVE)
        catalog_service = _catalog_service(sqlite_client, tmp_path)
        _seed_spec(catalog_service, spec)
        service = DerivedMaterializationOrchestrator(
            orchestrator_module.MaterializationRuntimePorts(
                catalog_service=catalog_service,
                compile_cache_service=SQLiteCompileCache(sqlite_client),
                input_provider=InMemoryDerivedInputProvider({spec.id: _input_frame()}),
                artifact_writer=ArtifactPersistenceService(tmp_path),
            )
        )

        result = service.materialize(
            DerivedMaterializationRequest(
                derived_id=spec.id,
                version=3,
                mode=DerivedRunMode.FULL,
                request_start="2026-03-10",
                request_end="2026-03-11",
                trigger=DerivedRunTrigger.MANUAL,
                source_snapshot_id=None,
            )
        )

        assert result.partitions_written == ()
        assert catalog_service.get_state(spec.id) is None
        checkpoints = catalog_service.list_checkpoints(spec.id, 3)
        assert checkpoints == ()
        ephemeral_root = (
            tmp_path
            / "derived"
            / "artifacts"
            / "derive"
            / spec.id
            / "v3"
            / "_ephemeral"
        )
        assert ephemeral_root.exists()

    def test_checkpoint_rows_are_persisted(self, sqlite_client, tmp_path: Path) -> None:
        """Checkpoint rows should be visible after a durable run."""
        spec = _spec(MaterializationProfile.OFFLINE)
        catalog_service = _catalog_service(sqlite_client, tmp_path)
        _seed_spec(catalog_service, spec)
        service = DerivedMaterializationOrchestrator(
            orchestrator_module.MaterializationRuntimePorts(
                catalog_service=catalog_service,
                compile_cache_service=SQLiteCompileCache(sqlite_client),
                input_provider=InMemoryDerivedInputProvider({spec.id: _input_frame()}),
                artifact_writer=ArtifactPersistenceService(tmp_path),
            )
        )

        result = service.materialize(
            DerivedMaterializationRequest(
                derived_id=spec.id,
                version=3,
                mode=DerivedRunMode.FULL,
                request_start="2026-03-10",
                request_end="2026-03-11",
                trigger=DerivedRunTrigger.SCHEDULED,
                source_snapshot_id="market:20260311-001",
            )
        )

        checkpoints = catalog_service.list_checkpoints(spec.id, 3)
        assert checkpoints == (
            DerivedCheckpointRecord(
                derived_id=spec.id,
                version=3,
                partition_key="2026",
                status=DerivedCheckpointStatus.COMPLETE.value,
                rows_written=4,
                checksum=checkpoints[0].checksum,
                error_message=None,
                started_at=checkpoints[0].started_at,
                completed_at=checkpoints[0].completed_at,
            ),
        )
        assert result.profile == MaterializationProfile.OFFLINE

    def test_runtime_input_provider_reads_market_truth_and_persists_refs(
        self,
        sqlite_client,
        tmp_path: Path,
    ) -> None:
        """Runtime input provider should read truth-layer parquet and persist refs."""
        spec = DerivedSpec(
            id="factor.market_truth_gate",
            version=3,
            role=DerivedRole.FACTOR,
            materialization_profile=MaterializationProfile.SERIES,
            expression=(
                "if_else("
                "market.is_suspended, "
                "market.close, "
                "market.close * market.adj_factor"
                ")"
            ),
        )
        _write_market_truth_layers(tmp_path)
        catalog_service = _catalog_service(sqlite_client, tmp_path)
        _seed_spec(catalog_service, spec)
        mock_market = MagicMock()
        mock_market.get_stock_bars.return_value = pl.DataFrame(
            {
                "instrument_id": [1, 1],
                "trade_date": [date(2026, 3, 10), date(2026, 3, 11)],
                "close": [10.0, 11.0],
                "open": [9.5, 10.5],
                "high": [10.5, 11.5],
                "low": [9.0, 10.0],
                "pre_close": [9.0, 10.0],
                "volume": [100.0, 110.0],
                "amount": [1000.0, 1100.0],
            }
        )
        mock_market.get_adj_factors.return_value = pl.DataFrame(
            {
                "instrument_id": [1, 1],
                "trade_date": [date(2026, 3, 10), date(2026, 3, 11)],
                "adj_factor": [1.0, 1.1],
            }
        )
        mock_market.get_stock_status.return_value = pl.DataFrame(
            {
                "instrument_id": [1, 1],
                "trade_date": [date(2026, 3, 10), date(2026, 3, 11)],
                "is_suspended": [False, True],
                "suspend_timing": [None, None],
                "is_st": [False, False],
                "st_type": [None, None],
                "list_status": ["L", "L"],
            }
        )
        canonical = CanonicalDataService(tmp_path / "canonical")
        frames = {
            "stock_daily": mock_market.get_stock_bars.return_value,
            "adj_factor": mock_market.get_adj_factors.return_value,
        }
        frames["stock_status"] = mock_market.get_stock_status.return_value
        data_version_id = publish_market_inputs(canonical, frames)
        service = DerivedMaterializationOrchestrator(
            orchestrator_module.MaterializationRuntimePorts(
                catalog_service=catalog_service,
                compile_cache_service=SQLiteCompileCache(sqlite_client),
                input_provider=RuntimeDerivedInputProvider(
                    catalog_service=catalog_service,
                    canonical=canonical,
                    artifact_root=tmp_path,
                ),
                artifact_writer=ArtifactPersistenceService(tmp_path),
            )
        )

        result = service.materialize(
            DerivedMaterializationRequest(
                derived_id=spec.id,
                version=3,
                mode=DerivedRunMode.FULL,
                request_start="2026-03-10",
                request_end="2026-03-11",
                trigger=DerivedRunTrigger.MANUAL,
                source_snapshot_id=f"canonical:{data_version_id}",
            )
        )

        stock_daily_edges = catalog_service.list_dependencies_by_ref(
            "market.stock_daily"
        )
        adj_factor_edges = catalog_service.list_dependencies_by_ref("market.adj_factor")
        stock_status_edges = catalog_service.list_dependencies_by_ref(
            "market.stock_status"
        )

        assert {(edge.derived_id, edge.version) for edge in stock_daily_edges} == {
            (spec.id, spec.version)
        }
        assert {(edge.derived_id, edge.version) for edge in adj_factor_edges} == {
            (spec.id, spec.version)
        }
        assert {(edge.derived_id, edge.version) for edge in stock_status_edges} == {
            (spec.id, spec.version)
        }

        partition = catalog_service.list_partitions(
            spec.id,
            spec.version,
            result.run_id,
        )[0]
        artifact = pl.read_parquet(tmp_path / partition.partition_path)
        assert "availability_time" in artifact.columns
        assert (
            artifact.select(
                pl.col("availability_time")
                .dt.convert_time_zone("Asia/Shanghai")
                .dt.date()
                > pl.col("trade_date")
            )
            .to_series()
            .all()
        )

    def test_materialization_records_persistent_data_lineage(
        self,
        sqlite_client,
        tmp_path: Path,
    ) -> None:
        """Durable materialization should write lineage for inputs and output."""
        spec = DerivedSpec(
            id="factor.market_lineage",
            version=3,
            role=DerivedRole.FACTOR,
            materialization_profile=MaterializationProfile.SERIES,
            expression="market.close * market.adj_factor",
        )
        _write_market_truth_layers(tmp_path)
        catalog_service = _catalog_service(sqlite_client, tmp_path)
        _seed_spec(catalog_service, spec)
        lineage = SQLiteDataLineage(sqlite_client)
        mock_market = MagicMock()
        mock_market.get_stock_bars.return_value = pl.DataFrame(
            {
                "instrument_id": [1, 1],
                "trade_date": [date(2026, 3, 10), date(2026, 3, 11)],
                "close": [10.0, 11.0],
                "open": [9.5, 10.5],
                "high": [10.5, 11.5],
                "low": [9.0, 10.0],
                "pre_close": [9.0, 10.0],
                "volume": [100.0, 110.0],
                "amount": [1000.0, 1100.0],
            }
        )
        mock_market.get_adj_factors.return_value = pl.DataFrame(
            {
                "instrument_id": [1, 1],
                "trade_date": [date(2026, 3, 10), date(2026, 3, 11)],
                "adj_factor": [1.0, 1.1],
            }
        )
        canonical = CanonicalDataService(tmp_path / "canonical")
        frames = {
            "stock_daily": mock_market.get_stock_bars.return_value,
            "adj_factor": mock_market.get_adj_factors.return_value,
        }
        data_version_id = publish_market_inputs(canonical, frames)
        service = DerivedMaterializationOrchestrator(
            orchestrator_module.MaterializationRuntimePorts(
                catalog_service=catalog_service,
                compile_cache_service=SQLiteCompileCache(sqlite_client),
                input_provider=RuntimeDerivedInputProvider(
                    catalog_service=catalog_service,
                    canonical=canonical,
                    artifact_root=tmp_path,
                ),
                artifact_writer=ArtifactPersistenceService(tmp_path),
                lineage_recorder=lineage,
            )
        )

        result = service.materialize(
            DerivedMaterializationRequest(
                derived_id=spec.id,
                version=spec.version,
                mode=DerivedRunMode.FULL,
                request_start="2026-03-10",
                request_end="2026-03-11",
                trigger=DerivedRunTrigger.MANUAL,
                source_snapshot_id=f"canonical:{data_version_id}",
            )
        )

        stock_daily_asset = DataAssetRef(
            dataset_id="stock_daily",
            namespace="market",
        )
        output_asset = DataAssetRef(
            dataset_id=spec.id,
            namespace="derived",
            partition_keys=(f"version={spec.version}",),
        )
        stock_daily_events = lineage.list_events_for_asset(stock_daily_asset)
        output_events = lineage.list_events_for_asset(output_asset)

        assert len(stock_daily_events) == 1
        assert stock_daily_events == output_events
        event = stock_daily_events[0]
        assert event.run_id == result.run_id
        assert event.operation == "materialize"
        assert {ref.asset for ref in event.inputs} == {
            stock_daily_asset,
            DataAssetRef(dataset_id="adj_factor", namespace="market"),
        }
        assert event.outputs[0].asset == output_asset

    def test_runtime_input_provider_preserves_upstream_availability_time(
        self,
        sqlite_client,
        tmp_path: Path,
    ) -> None:
        """Derived upstream inputs should keep upstream availability time."""
        upstream = DerivedSpec(
            id="factor.alpha_upstream",
            version=4,
            role=DerivedRole.FACTOR,
            materialization_profile=MaterializationProfile.SERIES,
            expression="market.close",
        )
        downstream = DerivedSpec(
            id="factor.alpha_downstream",
            version=5,
            role=DerivedRole.FACTOR,
            materialization_profile=MaterializationProfile.SERIES,
            expression="@factor.alpha_upstream + 1",
        )
        catalog_service = _catalog_service(sqlite_client, tmp_path)
        _seed_spec(catalog_service, upstream)
        _seed_spec(catalog_service, downstream)
        canonical = CanonicalDataService(tmp_path / "canonical")
        data_version_id = publish_market_inputs(
            canonical, {"stock_daily": _input_frame()}
        )
        service = DerivedMaterializationOrchestrator(
            orchestrator_module.MaterializationRuntimePorts(
                catalog_service=catalog_service,
                compile_cache_service=SQLiteCompileCache(sqlite_client),
                input_provider=RuntimeDerivedInputProvider(
                    catalog_service=catalog_service,
                    canonical=canonical,
                    artifact_root=tmp_path,
                ),
                artifact_writer=ArtifactPersistenceService(tmp_path),
            )
        )

        service.materialize(
            DerivedMaterializationRequest(
                derived_id=upstream.id,
                version=upstream.version,
                mode=DerivedRunMode.FULL,
                request_start="2026-03-10",
                request_end="2026-03-11",
                trigger=DerivedRunTrigger.MANUAL,
                source_snapshot_id=f"canonical:{data_version_id}",
            )
        )
        result = service.materialize(
            DerivedMaterializationRequest(
                derived_id=downstream.id,
                version=downstream.version,
                mode=DerivedRunMode.FULL,
                request_start="2026-03-10",
                request_end="2026-03-11",
                trigger=DerivedRunTrigger.MANUAL,
                source_snapshot_id=f"canonical:{data_version_id}",
            )
        )

        upstream_edges = catalog_service.list_dependencies_by_ref(upstream.id)
        assert {(edge.derived_id, edge.version) for edge in upstream_edges} == {
            (downstream.id, downstream.version)
        }

        partition = catalog_service.list_partitions(
            downstream.id,
            downstream.version,
            result.run_id,
        )[0]
        artifact = pl.read_parquet(tmp_path / partition.partition_path)
        assert artifact.filter(pl.col("instrument_id") == 1)[
            "availability_time"
        ].dt.convert_time_zone("Asia/Shanghai").dt.date().to_list() == [
            date(2026, 3, 11),
            date(2026, 3, 12),
        ]

    def test_materialization_persists_manifest(
        self,
        sqlite_client,
        tmp_path: Path,
    ) -> None:
        """Durable materialization should embed the manifest in one atomic write."""
        candidate = DerivedSpec(
            id="factor.alpha_publish",
            version=3,
            role=DerivedRole.FACTOR,
            materialization_profile=MaterializationProfile.SERIES,
            expression="ts_delta(close, 1)",
        )
        catalog_service = _catalog_service(sqlite_client, tmp_path)
        _seed_spec(
            catalog_service,
            candidate,
            status=DerivedVersionStatus.PUBLISHED,
            is_online=False,
            is_primary=False,
        )
        service = DerivedMaterializationOrchestrator(
            orchestrator_module.MaterializationRuntimePorts(
                catalog_service=catalog_service,
                compile_cache_service=SQLiteCompileCache(sqlite_client),
                input_provider=InMemoryDerivedInputProvider(
                    {candidate.id: _input_frame()}
                ),
                artifact_writer=ArtifactPersistenceService(tmp_path),
            )
        )

        result = service.materialize(
            DerivedMaterializationRequest(
                derived_id=candidate.id,
                version=candidate.version,
                mode=DerivedRunMode.FULL,
                request_start="2026-03-10",
                request_end="2026-03-11",
                trigger=DerivedRunTrigger.MANUAL,
                source_snapshot_id="market:20260311-001",
            )
        )

        manifest_payload = _read_publication_payload(
            catalog_service,
            tmp_path,
            derived_id=candidate.id,
            version=candidate.version,
            run_id=result.run_id,
        )["compatibility_manifest"]
        manifest = CompatibilityManifest(**manifest_payload)
        assert manifest.is_complete() is True
        assert manifest.pit_policy == "knowledge_date_fail_closed"
        assert manifest.pit_time_column == "knowledge_date"
        assert manifest.unsafe_time_policy == ""
        assert manifest.source_snapshot_id == "market:20260311-001"
        # #418 身份维度：cutoff 与证券池声明随 manifest 冻结。
        assert manifest.knowledge_cutoff == "2026-03-11"
        assert manifest.universe == "full_market"

    def test_materialization_auto_propagates_resolved_source_snapshot_set(
        self,
        sqlite_client,
        tmp_path: Path,
    ) -> None:
        """Resolved source snapshots should flow into run, manifest, and metadata."""
        candidate = DerivedSpec(
            id="factor.alpha_snapshot_set",
            version=3,
            role=DerivedRole.FACTOR,
            materialization_profile=MaterializationProfile.SERIES,
            expression="ts_delta(close, 1)",
        )
        catalog_service = _catalog_service(sqlite_client, tmp_path)
        _seed_spec(
            catalog_service,
            candidate,
            status=DerivedVersionStatus.PUBLISHED,
            is_online=False,
            is_primary=False,
        )
        source_snapshot_ids = (
            "snapshot:tushare:stock_daily:2026-03-10:a",
            "snapshot:tushare:stock_daily:2026-03-11:b",
        )
        service = DerivedMaterializationOrchestrator(
            orchestrator_module.MaterializationRuntimePorts(
                catalog_service=catalog_service,
                compile_cache_service=SQLiteCompileCache(sqlite_client),
                input_provider=_BoundInputProvider(source_snapshot_ids),
                artifact_writer=ArtifactPersistenceService(tmp_path),
            )
        )

        result = service.materialize(
            DerivedMaterializationRequest(
                derived_id=candidate.id,
                version=candidate.version,
                mode=DerivedRunMode.FULL,
                request_start="2026-03-10",
                request_end="2026-03-11",
                trigger=DerivedRunTrigger.MANUAL,
                source_snapshot_id=None,
            )
        )

        run = catalog_service.get_run(candidate.id, candidate.version, result.run_id)
        assert run is not None
        assert run.source_snapshot_id is not None
        assert run.source_snapshot_id.startswith("snapshot-set:sha256:")

        publication = _read_publication_payload(
            catalog_service,
            tmp_path,
            derived_id=candidate.id,
            version=candidate.version,
            run_id=result.run_id,
        )
        manifest = CompatibilityManifest(**publication["compatibility_manifest"])
        assert manifest.source_snapshot_id == run.source_snapshot_id
        assert manifest.source_snapshot_ids == source_snapshot_ids

        partition = catalog_service.list_partitions(
            candidate.id,
            candidate.version,
            result.run_id,
        )[0]
        metadata_path = (
            tmp_path / partition.partition_path
        ).parent / "artifact_metadata.json"
        payload = orjson.loads(metadata_path.read_bytes())
        assert payload["input_snapshots"] == list(source_snapshot_ids)
        assert payload["publication"]["compatibility_manifest"][
            "source_snapshot_ids"
        ] == list(source_snapshot_ids)

    def test_durable_materialization_persists_minimal_dq_summary(
        self,
        sqlite_client,
        tmp_path: Path,
    ) -> None:
        """Durable materialization should persist a passing minimal DQ summary."""
        spec = _spec(MaterializationProfile.SERIES)
        catalog_service = _catalog_service(sqlite_client, tmp_path)
        _seed_spec(catalog_service, spec)
        service = DerivedMaterializationOrchestrator(
            orchestrator_module.MaterializationRuntimePorts(
                catalog_service=catalog_service,
                compile_cache_service=SQLiteCompileCache(sqlite_client),
                input_provider=InMemoryDerivedInputProvider({spec.id: _input_frame()}),
                artifact_writer=ArtifactPersistenceService(tmp_path),
            )
        )

        result = service.materialize(
            DerivedMaterializationRequest(
                derived_id=spec.id,
                version=spec.version,
                mode=DerivedRunMode.FULL,
                request_start="2026-03-10",
                request_end="2026-03-11",
                trigger=DerivedRunTrigger.MANUAL,
                source_snapshot_id="market:20260311-001",
            )
        )

        summary = _read_publication_payload(
            catalog_service,
            tmp_path,
            derived_id=spec.id,
            version=spec.version,
            run_id=result.run_id,
        )["minimal_dq_summary"]

        assert summary["run_id"] == result.run_id
        assert summary["passed"] is True
        assert summary["error_count"] == 0
        assert summary["row_count"] == 4
        assert summary["null_value_count"] == 2
        assert summary["nan_value_count"] == 0
        assert summary["computable_value_count"] == 2
        assert summary["failed_checks"] == []

    def test_failing_minimal_dq_rejects_publish(
        self,
        sqlite_client,
        tmp_path: Path,
    ) -> None:
        """必要 DQ 失败时拒绝发布：run 失败且不产生产物. (#444 直线发布判定)"""
        spec = DerivedSpec(
            id="series.alpha_invalid",
            version=3,
            role=DerivedRole.FACTOR,
            materialization_profile=MaterializationProfile.SERIES,
            expression="close",
        )
        invalid_frame = pl.DataFrame(
            {
                "instrument_id": [1, 1, 2, 2],
                "trade_date": [
                    date(2026, 3, 10),
                    date(2026, 3, 11),
                    date(2026, 3, 10),
                    date(2026, 3, 11),
                ],
                "close": [10.0, float("nan"), 20.0, 18.0],
            }
        )
        catalog_service = _catalog_service(sqlite_client, tmp_path)
        _seed_spec(catalog_service, spec, status=DerivedVersionStatus.DRAFT)
        service = DerivedMaterializationOrchestrator(
            orchestrator_module.MaterializationRuntimePorts(
                catalog_service=catalog_service,
                compile_cache_service=SQLiteCompileCache(sqlite_client),
                input_provider=InMemoryDerivedInputProvider({spec.id: invalid_frame}),
                artifact_writer=ArtifactPersistenceService(tmp_path),
            )
        )

        with pytest.raises(AppProcessError, match="minimal DQ failed"):
            service.materialize(
                DerivedMaterializationRequest(
                    derived_id=spec.id,
                    version=spec.version,
                    mode=DerivedRunMode.FULL,
                    request_start="2026-03-10",
                    request_end="2026-03-11",
                    trigger=DerivedRunTrigger.MANUAL,
                    source_snapshot_id="market:20260311-001",
                )
            )

        latest_run = catalog_service.get_latest_run(spec.id, spec.version)
        assert latest_run is not None
        assert latest_run.status == DerivedRunStatus.FAILED.value
        assert "value_has_no_nan" in (latest_run.error_message or "")
        assert (
            catalog_service.list_partitions(spec.id, spec.version, latest_run.run_id)
            == []
        )
        version_record = catalog_service.get_version(spec.id, spec.version)
        assert version_record is not None
        assert version_record.status == DerivedVersionStatus.DRAFT.value
        assert not (tmp_path / "derived" / "artifacts" / "series" / spec.id).exists()

    # ------------------------------------------------------------------
    # #418 三阶段完成语义与读侧诚实门禁
    # ------------------------------------------------------------------

    def test_crash_after_payload_commit_stays_recoverable_and_unreadable(
        self,
        sqlite_client,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """落盘后簿记前崩溃：分区停留 PAYLOAD_COMMITTED 可恢复态，读取 fail closed."""
        spec = DerivedSpec(
            id="series.alpha_crash",
            version=3,
            role=DerivedRole.FACTOR,
            materialization_profile=MaterializationProfile.SERIES,
            expression="ts_delta(close, 1)",
        )
        catalog_service = _catalog_service(sqlite_client, tmp_path)
        _seed_spec(catalog_service, spec, status=DerivedVersionStatus.DRAFT)

        def _explode(*args: object, **kwargs: object) -> None:
            raise OSError("simulated metadata write crash")

        monkeypatch.setattr(
            ArtifactPersistenceService, "write_artifact_metadata", _explode
        )
        service = DerivedMaterializationOrchestrator(
            orchestrator_module.MaterializationRuntimePorts(
                catalog_service=catalog_service,
                compile_cache_service=SQLiteCompileCache(sqlite_client),
                input_provider=InMemoryDerivedInputProvider({spec.id: _input_frame()}),
                artifact_writer=ArtifactPersistenceService(tmp_path),
            )
        )

        with pytest.raises(OSError, match="simulated metadata write crash"):
            service.materialize(
                DerivedMaterializationRequest(
                    derived_id=spec.id,
                    version=spec.version,
                    mode=DerivedRunMode.FULL,
                    request_start="2026-03-10",
                    request_end="2026-03-11",
                    trigger=DerivedRunTrigger.MANUAL,
                    source_snapshot_id="market:20260311-001",
                )
            )

        checkpoints = catalog_service.list_checkpoints(spec.id, spec.version)
        assert [record.status for record in checkpoints] == [
            DerivedCheckpointStatus.PAYLOAD_COMMITTED.value
        ]
        assert checkpoints[0].checksum is not None
        latest_run = catalog_service.get_latest_run(spec.id, spec.version)
        assert latest_run is not None
        assert latest_run.status == DerivedRunStatus.FAILED.value
        version_record = catalog_service.get_version(spec.id, spec.version)
        assert version_record is not None
        assert version_record.status == DerivedVersionStatus.DRAFT.value
        # 未完成发布：读取 fail closed，且分区文件保留为可恢复证据。
        files = list(
            (tmp_path / "derived" / "artifacts" / "series" / spec.id / "v3").glob(
                "*.parquet"
            )
        )
        assert len(files) == 1
        reader = DerivedArtifactReader(
            catalog_service=catalog_service,
            artifact_root=tmp_path,
        )
        with pytest.raises(DerivedVersionError, match="not published"):
            reader.read_frame(
                derived_id=spec.id,
                version=spec.version,
                start="2026-03-10",
                end="2026-03-11",
            )

    def test_crashed_rewrite_same_window_retry_recovers(
        self,
        sqlite_client,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """#418 恢复语义：在途重算崩溃后，同窗口重试必须能恢复并重新 COMPLETE."""
        spec = DerivedSpec(
            id="series.alpha_recover",
            version=3,
            role=DerivedRole.FACTOR,
            materialization_profile=MaterializationProfile.SERIES,
            expression="ts_delta(close, 1)",
        )
        catalog_service = _catalog_service(sqlite_client, tmp_path)
        _seed_spec(catalog_service, spec, status=DerivedVersionStatus.DRAFT)
        service = DerivedMaterializationOrchestrator(
            orchestrator_module.MaterializationRuntimePorts(
                catalog_service=catalog_service,
                compile_cache_service=SQLiteCompileCache(sqlite_client),
                input_provider=InMemoryDerivedInputProvider({spec.id: _input_frame()}),
                artifact_writer=ArtifactPersistenceService(tmp_path),
                artifact_reader=DerivedArtifactReader(
                    catalog_service=catalog_service,
                    artifact_root=tmp_path,
                ),
            )
        )
        request = DerivedMaterializationRequest(
            derived_id=spec.id,
            version=spec.version,
            mode=DerivedRunMode.FULL,
            request_start="2026-03-10",
            request_end="2026-03-11",
            trigger=DerivedRunTrigger.MANUAL,
            source_snapshot_id="market:20260311-001",
        )
        first = service.materialize(request)
        assert first.status == DerivedRunStatus.SUCCESS

        def _explode(*args: object, **kwargs: object) -> None:
            raise OSError("simulated metadata write crash")

        monkeypatch.setattr(
            ArtifactPersistenceService, "write_artifact_metadata", _explode
        )
        with pytest.raises(OSError, match="simulated metadata write crash"):
            service.materialize(request)
        checkpoints = catalog_service.list_checkpoints(spec.id, spec.version)
        assert [record.status for record in checkpoints] == [
            DerivedCheckpointStatus.PAYLOAD_COMMITTED.value
        ]

        # 同窗口恢复重试：基线处于在途态，deterministic 校验跳过比对而非死锁。
        monkeypatch.undo()
        recovered = service.materialize(request)

        assert recovered.status == DerivedRunStatus.SUCCESS
        checkpoints = catalog_service.list_checkpoints(spec.id, spec.version)
        assert [record.status for record in checkpoints] == [
            DerivedCheckpointStatus.COMPLETE.value
        ]
        artifact_reader = service._artifact_reader
        assert artifact_reader is not None
        frame = artifact_reader.read_frame(
            derived_id=spec.id,
            version=spec.version,
            start="2026-03-10",
            end="2026-03-11",
        )
        assert frame.height == 4

    def test_replanned_partition_of_published_version_refused(
        self,
        sqlite_client,
        tmp_path: Path,
    ) -> None:
        """在途重算把分区退回 PLANNED 后：已发布版本读取同样 fail closed."""
        spec = DerivedSpec(
            id="series.alpha_replan",
            version=3,
            role=DerivedRole.FACTOR,
            materialization_profile=MaterializationProfile.SERIES,
            expression="ts_delta(close, 1)",
        )
        catalog_service = _catalog_service(sqlite_client, tmp_path)
        _seed_spec(catalog_service, spec, status=DerivedVersionStatus.DRAFT)
        service = DerivedMaterializationOrchestrator(
            orchestrator_module.MaterializationRuntimePorts(
                catalog_service=catalog_service,
                compile_cache_service=SQLiteCompileCache(sqlite_client),
                input_provider=InMemoryDerivedInputProvider({spec.id: _input_frame()}),
                artifact_writer=ArtifactPersistenceService(tmp_path),
                artifact_reader=DerivedArtifactReader(
                    catalog_service=catalog_service,
                    artifact_root=tmp_path,
                ),
            )
        )
        service.materialize(
            DerivedMaterializationRequest(
                derived_id=spec.id,
                version=spec.version,
                mode=DerivedRunMode.FULL,
                request_start="2026-03-10",
                request_end="2026-03-11",
                trigger=DerivedRunTrigger.MANUAL,
                source_snapshot_id="market:20260311-001",
            )
        )

        complete = catalog_service.list_checkpoints(spec.id, spec.version)[0]
        catalog_service.save_checkpoints(
            (
                replace(
                    complete,
                    status=DerivedCheckpointStatus.PLANNED.value,
                    completed_at=None,
                ),
            )
        )
        reader = DerivedArtifactReader(
            catalog_service=catalog_service,
            artifact_root=tmp_path,
        )
        with pytest.raises(DerivedIntegrityError, match="not COMPLETE"):
            reader.read_frame(
                derived_id=spec.id,
                version=spec.version,
                start="2026-03-10",
                end="2026-03-11",
            )

    def test_published_artifact_checksum_drift_refused(
        self,
        sqlite_client,
        tmp_path: Path,
    ) -> None:
        """身份漂移：已发布分区内容与目录 checksum 不一致时拒绝读取."""
        spec = DerivedSpec(
            id="series.alpha_drift",
            version=3,
            role=DerivedRole.FACTOR,
            materialization_profile=MaterializationProfile.SERIES,
            expression="ts_delta(close, 1)",
        )
        catalog_service = _catalog_service(sqlite_client, tmp_path)
        _seed_spec(catalog_service, spec, status=DerivedVersionStatus.DRAFT)
        service = DerivedMaterializationOrchestrator(
            orchestrator_module.MaterializationRuntimePorts(
                catalog_service=catalog_service,
                compile_cache_service=SQLiteCompileCache(sqlite_client),
                input_provider=InMemoryDerivedInputProvider({spec.id: _input_frame()}),
                artifact_writer=ArtifactPersistenceService(tmp_path),
            )
        )
        result = service.materialize(
            DerivedMaterializationRequest(
                derived_id=spec.id,
                version=spec.version,
                mode=DerivedRunMode.FULL,
                request_start="2026-03-10",
                request_end="2026-03-11",
                trigger=DerivedRunTrigger.MANUAL,
                source_snapshot_id="market:20260311-001",
            )
        )
        partition = catalog_service.list_partitions(
            spec.id,
            spec.version,
            result.run_id,
        )[0]
        published_path = (tmp_path / partition.partition_path).parents[
            2
        ] / "2026.parquet"
        tampered = pl.read_parquet(published_path).with_columns(pl.col("value") + 1.0)
        tampered.write_parquet(published_path)

        reader = DerivedArtifactReader(
            catalog_service=catalog_service,
            artifact_root=tmp_path,
        )
        with pytest.raises(DerivedIntegrityError, match="checksum drift"):
            reader.read_frame(
                derived_id=spec.id,
                version=spec.version,
                start="2026-03-10",
                end="2026-03-11",
            )

    # ------------------------------------------------------------------
    # #444 直线发布：首版无基准可发布 / 新身份允许值变化 / 同身份异内容拒绝
    # ------------------------------------------------------------------

    def test_identical_retry_with_lookback_warmup_succeeds(
        self,
        sqlite_client,
        tmp_path: Path,
    ) -> None:
        """lookback 预热行在窗口外：同身份同窗口重试不得误拒（#444 评审修复）."""
        spec = DerivedSpec(
            id="factor.alpha_lookback",
            version=1,
            role=DerivedRole.FACTOR,
            materialization_profile=MaterializationProfile.SERIES,
            expression="ts_delta(close, 1)",
        )
        catalog_service = _catalog_service(sqlite_client, tmp_path)
        _seed_spec(catalog_service, spec, status=DerivedVersionStatus.DRAFT)
        warmup_frame = pl.DataFrame(
            {
                "instrument_id": [1, 1, 1],
                "trade_date": [
                    date(2026, 3, 9),
                    date(2026, 3, 10),
                    date(2026, 3, 11),
                ],
                "close": [9.0, 10.0, 11.0],
            }
        )
        service = DerivedMaterializationOrchestrator(
            orchestrator_module.MaterializationRuntimePorts(
                catalog_service=catalog_service,
                compile_cache_service=SQLiteCompileCache(sqlite_client),
                input_provider=InMemoryDerivedInputProvider({spec.id: warmup_frame}),
                artifact_writer=ArtifactPersistenceService(tmp_path),
                artifact_reader=DerivedArtifactReader(
                    catalog_service=catalog_service,
                    artifact_root=tmp_path,
                ),
            )
        )
        request = DerivedMaterializationRequest(
            derived_id=spec.id,
            version=spec.version,
            mode=DerivedRunMode.INCREMENTAL,
            request_start="2026-03-10",
            request_end="2026-03-11",
            trigger=DerivedRunTrigger.MANUAL,
            source_snapshot_id="market:20260310-A",
        )

        first = service.materialize(request)
        second = service.materialize(request)

        assert first.status == DerivedRunStatus.SUCCESS
        assert second.status == DerivedRunStatus.SUCCESS

    def _materialize(
        self,
        service: DerivedMaterializationOrchestrator,
        spec: DerivedSpec,
        *,
        source_snapshot_id: str,
        frame: pl.DataFrame,
    ) -> DerivedMaterializationResult:
        return service.materialize(
            DerivedMaterializationRequest(
                derived_id=spec.id,
                version=spec.version,
                mode=DerivedRunMode.FULL,
                request_start="2026-03-10",
                request_end="2026-03-11",
                trigger=DerivedRunTrigger.MANUAL,
                source_snapshot_id=source_snapshot_id,
            )
        )

    def test_first_durable_run_publishes_without_baseline(
        self,
        sqlite_client,
        tmp_path: Path,
    ) -> None:
        """① 首版无基准可发布，完成后原子推进 derived status."""
        spec = DerivedSpec(
            id="factor.alpha_first",
            version=1,
            role=DerivedRole.FACTOR,
            materialization_profile=MaterializationProfile.SERIES,
            expression="ts_delta(close, 1)",
        )
        catalog_service = _catalog_service(sqlite_client, tmp_path)
        _seed_spec(catalog_service, spec, status=DerivedVersionStatus.DRAFT)
        service = DerivedMaterializationOrchestrator(
            orchestrator_module.MaterializationRuntimePorts(
                catalog_service=catalog_service,
                compile_cache_service=SQLiteCompileCache(sqlite_client),
                input_provider=InMemoryDerivedInputProvider({spec.id: _input_frame()}),
                artifact_writer=ArtifactPersistenceService(tmp_path),
                artifact_reader=DerivedArtifactReader(
                    catalog_service=catalog_service,
                    artifact_root=tmp_path,
                ),
            )
        )

        result = self._materialize(
            service,
            spec,
            source_snapshot_id="market:20260310-A",
            frame=_input_frame(),
        )

        assert result.status == DerivedRunStatus.SUCCESS
        version_record = catalog_service.get_version(spec.id, spec.version)
        assert version_record is not None
        assert version_record.status == DerivedVersionStatus.PUBLISHED.value
        assert version_record.is_primary is True
        assert version_record.is_online is True

    def test_new_input_identity_allows_value_change(
        self,
        sqlite_client,
        tmp_path: Path,
    ) -> None:
        """② 新输入身份（新 snapshot）允许值变化且照常发布."""
        spec = DerivedSpec(
            id="factor.alpha_identity",
            version=1,
            role=DerivedRole.FACTOR,
            materialization_profile=MaterializationProfile.SERIES,
            expression="ts_delta(close, 1)",
        )
        catalog_service = _catalog_service(sqlite_client, tmp_path)
        _seed_spec(catalog_service, spec, status=DerivedVersionStatus.DRAFT)
        service = DerivedMaterializationOrchestrator(
            orchestrator_module.MaterializationRuntimePorts(
                catalog_service=catalog_service,
                compile_cache_service=SQLiteCompileCache(sqlite_client),
                input_provider=InMemoryDerivedInputProvider({spec.id: _input_frame()}),
                artifact_writer=ArtifactPersistenceService(tmp_path),
                artifact_reader=DerivedArtifactReader(
                    catalog_service=catalog_service,
                    artifact_root=tmp_path,
                ),
            )
        )

        first = self._materialize(
            service,
            spec,
            source_snapshot_id="market:20260310-A",
            frame=_input_frame(),
        )
        first_hash = _read_publication_payload(
            catalog_service,
            tmp_path,
            derived_id=spec.id,
            version=spec.version,
            run_id=first.run_id,
        )["manifest_hash"]

        updated_frame = _input_frame().with_columns(
            pl.col("close") * 2.0,
        )
        service._input_provider = InMemoryDerivedInputProvider({spec.id: updated_frame})
        second = self._materialize(
            service,
            spec,
            source_snapshot_id="market:20260311-B",
            frame=updated_frame,
        )
        second_hash = _read_publication_payload(
            catalog_service,
            tmp_path,
            derived_id=spec.id,
            version=spec.version,
            run_id=second.run_id,
        )["manifest_hash"]

        assert second.status == DerivedRunStatus.SUCCESS
        assert second_hash != first_hash

    def test_new_formula_identity_allows_value_change(
        self,
        sqlite_client,
        tmp_path: Path,
    ) -> None:
        """②变体：新公式（新编译身份）用新版本发布，允许值变化."""
        base_spec = DerivedSpec(
            id="factor.alpha_formula",
            version=1,
            role=DerivedRole.FACTOR,
            materialization_profile=MaterializationProfile.SERIES,
            expression="ts_delta(close, 1)",
        )
        catalog_service = _catalog_service(sqlite_client, tmp_path)
        _seed_spec(catalog_service, base_spec, status=DerivedVersionStatus.DRAFT)
        service = DerivedMaterializationOrchestrator(
            orchestrator_module.MaterializationRuntimePorts(
                catalog_service=catalog_service,
                compile_cache_service=SQLiteCompileCache(sqlite_client),
                input_provider=InMemoryDerivedInputProvider(
                    {base_spec.id: _input_frame()}
                ),
                artifact_writer=ArtifactPersistenceService(tmp_path),
                artifact_reader=DerivedArtifactReader(
                    catalog_service=catalog_service,
                    artifact_root=tmp_path,
                ),
            )
        )

        first = self._materialize(
            service,
            base_spec,
            source_snapshot_id="market:20260310-A",
            frame=_input_frame(),
        )
        assert first.status == DerivedRunStatus.SUCCESS

        v2_spec = DerivedSpec(
            id="factor.alpha_formula",
            version=2,
            role=DerivedRole.FACTOR,
            materialization_profile=MaterializationProfile.SERIES,
            expression="ts_delta(close, 1) * 3",
        )
        _seed_spec(catalog_service, v2_spec, status=DerivedVersionStatus.DRAFT)
        service._input_provider = InMemoryDerivedInputProvider(
            {v2_spec.id: _input_frame()}
        )
        second = DerivedMaterializationOrchestrator.materialize(
            service,
            DerivedMaterializationRequest(
                derived_id=v2_spec.id,
                version=v2_spec.version,
                mode=DerivedRunMode.FULL,
                request_start="2026-03-10",
                request_end="2026-03-11",
                trigger=DerivedRunTrigger.MANUAL,
                source_snapshot_id="market:20260310-A",
            ),
        )

        assert second.status == DerivedRunStatus.SUCCESS
        v1 = catalog_service.get_version(v2_spec.id, 1)
        v2 = catalog_service.get_version(v2_spec.id, 2)
        assert v1 is not None
        assert v2 is not None
        assert v1.is_primary is False
        assert v2.is_primary is True

    def test_incremental_recompute_matches_full_window_baseline(
        self,
        sqlite_client,
        tmp_path: Path,
    ) -> None:
        """⑤ 含 lookback 的区间重算与全窗口基准一致."""
        spec = DerivedSpec(
            id="factor.alpha_baseline",
            version=1,
            role=DerivedRole.FACTOR,
            materialization_profile=MaterializationProfile.SERIES,
            expression="ts_delta(close, 1)",
        )
        catalog_service = _catalog_service(sqlite_client, tmp_path)
        _seed_spec(catalog_service, spec, status=DerivedVersionStatus.DRAFT)
        # 三天输入：03-10/11 为基准窗口，03-09 是 lookback 预热行。
        full_frame = pl.DataFrame(
            {
                "instrument_id": [1, 1, 1],
                "trade_date": [
                    date(2026, 3, 9),
                    date(2026, 3, 10),
                    date(2026, 3, 11),
                ],
                "close": [9.0, 10.0, 11.0],
            }
        )
        service = DerivedMaterializationOrchestrator(
            orchestrator_module.MaterializationRuntimePorts(
                catalog_service=catalog_service,
                compile_cache_service=SQLiteCompileCache(sqlite_client),
                input_provider=InMemoryDerivedInputProvider({spec.id: full_frame}),
                artifact_writer=ArtifactPersistenceService(tmp_path),
                artifact_reader=DerivedArtifactReader(
                    catalog_service=catalog_service,
                    artifact_root=tmp_path,
                ),
            )
        )

        full = service.materialize(
            DerivedMaterializationRequest(
                derived_id=spec.id,
                version=spec.version,
                mode=DerivedRunMode.FULL,
                request_start="2026-03-09",
                request_end="2026-03-11",
                trigger=DerivedRunTrigger.MANUAL,
                source_snapshot_id="market:full-A",
            )
        )
        reader = service._artifact_reader
        assert reader is not None
        full_slice = reader.read_frame(
            derived_id=spec.id,
            version=spec.version,
            start="2026-03-10",
            end="2026-03-11",
        )
        incremental = service.materialize(
            DerivedMaterializationRequest(
                derived_id=spec.id,
                version=spec.version,
                mode=DerivedRunMode.INCREMENTAL,
                request_start="2026-03-10",
                request_end="2026-03-11",
                trigger=DerivedRunTrigger.MANUAL,
                source_snapshot_id="market:full-A",
            )
        )

        incremental_slice = reader.read_frame(
            derived_id=spec.id,
            version=spec.version,
            start="2026-03-10",
            end="2026-03-11",
        )
        assert full.status == DerivedRunStatus.SUCCESS
        assert incremental.status == DerivedRunStatus.SUCCESS
        assert full_slice.equals(incremental_slice)
        assert full_slice["value"].to_list() == incremental_slice["value"].to_list()

    def test_same_identity_retry_with_different_content_rejected(
        self,
        sqlite_client,
        tmp_path: Path,
    ) -> None:
        """③ 相同输入身份的重试内容必须一致：拒绝且不动已发布产物."""
        spec = DerivedSpec(
            id="factor.alpha_retry",
            version=1,
            role=DerivedRole.FACTOR,
            materialization_profile=MaterializationProfile.SERIES,
            expression="ts_delta(close, 1)",
        )
        catalog_service = _catalog_service(sqlite_client, tmp_path)
        _seed_spec(catalog_service, spec, status=DerivedVersionStatus.DRAFT)
        service = DerivedMaterializationOrchestrator(
            orchestrator_module.MaterializationRuntimePorts(
                catalog_service=catalog_service,
                compile_cache_service=SQLiteCompileCache(sqlite_client),
                input_provider=InMemoryDerivedInputProvider({spec.id: _input_frame()}),
                artifact_writer=ArtifactPersistenceService(tmp_path),
                artifact_reader=DerivedArtifactReader(
                    catalog_service=catalog_service,
                    artifact_root=tmp_path,
                ),
            )
        )

        first = self._materialize(
            service,
            spec,
            source_snapshot_id="market:20260310-A",
            frame=_input_frame(),
        )
        partition = catalog_service.list_partitions(
            spec.id,
            spec.version,
            first.run_id,
        )[0]
        published_path = tmp_path / partition.partition_path
        checksum_before = sha256(published_path.read_bytes()).hexdigest()

        # 同一 snapshot 身份、同一编译身份，但输入帧被污染 → 非确定性重试。
        polluted_frame = _input_frame().with_columns(
            pl.col("close") + 5.0,
        )
        service._input_provider = InMemoryDerivedInputProvider(
            {spec.id: polluted_frame}
        )
        with pytest.raises(AppProcessError, match="deterministic retry mismatch"):
            self._materialize(
                service,
                spec,
                source_snapshot_id="market:20260310-A",
                frame=polluted_frame,
            )

        assert sha256(published_path.read_bytes()).hexdigest() == checksum_before
        latest_run = catalog_service.get_latest_run(spec.id, spec.version)
        assert latest_run is not None
        assert latest_run.status == DerivedRunStatus.FAILED.value
        version_record = catalog_service.get_version(spec.id, spec.version)
        assert version_record is not None
        assert version_record.status == DerivedVersionStatus.PUBLISHED.value


@pytest.mark.parametrize("expression", ["close", "ts_delta(close, 1)"])
@pytest.mark.parametrize(
    "days",
    [
        ("2026-03-09", "2026-03-10", "2026-03-11", "2026-03-12"),
        ("2025-12-29", "2025-12-30", "2025-12-31", "2026-01-01"),
    ],
)
def test_incremental_preserves_history_and_checks_every_input_identity(
    sqlite_client,
    tmp_path: Path,
    expression: str,
    days: tuple[str, str, str, str],
) -> None:
    spec = DerivedSpec(
        id="factor.retained_history",
        version=1,
        role=DerivedRole.FACTOR,
        materialization_profile=MaterializationProfile.SERIES,
        expression=expression,
    )
    catalog = _catalog_service(sqlite_client, tmp_path)
    _seed_spec(catalog, spec, status=DerivedVersionStatus.DRAFT)
    reader = DerivedArtifactReader(catalog_service=catalog, artifact_root=tmp_path)

    def run(
        snapshot: str,
        start: str,
        end: str,
        values: list[float],
        mode=DerivedRunMode.INCREMENTAL,
    ):
        frame = pl.DataFrame(
            {
                "instrument_id": [1] * 4,
                "trade_date": [date.fromisoformat(day) for day in days],
                "close": values,
            }
        )
        service = DerivedMaterializationOrchestrator(
            orchestrator_module.MaterializationRuntimePorts(
                catalog_service=catalog,
                compile_cache_service=SQLiteCompileCache(sqlite_client),
                input_provider=InMemoryDerivedInputProvider({spec.id: frame}),
                artifact_writer=ArtifactPersistenceService(tmp_path),
                artifact_reader=reader,
            )
        )
        return service.materialize(
            DerivedMaterializationRequest(
                derived_id=spec.id,
                version=1,
                mode=mode,
                request_start=start,
                request_end=end,
                trigger=DerivedRunTrigger.MANUAL,
                source_snapshot_id=snapshot,
            )
        )

    run("A", days[1], days[2], [9.0, 10.0, 11.0, 12.0], DerivedRunMode.FULL)
    before = reader.read_frame(derived_id=spec.id, version=1, end=days[2])
    assert before.height == 2
    canonical = (
        tmp_path
        / "derived"
        / "artifacts"
        / "series"
        / spec.id
        / "v1"
        / f"{days[2][:4]}.parquet"
    )
    if days[2][:4] == days[3][:4]:
        pl.read_parquet(canonical).with_columns(
            pl.lit(999.0).alias("value")
        ).write_parquet(canonical)
    first_b = run("B", days[3], days[3], [9.0, 10.0, 11.0, 12.0])
    frozen_b = reader.read_run_frame(spec.id, 1, first_b.run_id)
    assert reader.read_frame(derived_id=spec.id, version=1, end=days[2]).equals(before)
    assert reader.read_frame(derived_id=spec.id, version=1).height == 3
    run("C", days[3], days[3], [9.0, 10.0, 11.0, 120.0])
    current = reader.read_frame(derived_id=spec.id, version=1)
    assert reader.read_run_frame(spec.id, 1, first_b.run_id).equals(frozen_b)
    with pytest.raises(AppProcessError, match="deterministic retry mismatch"):
        run("B", days[3], days[3], [9.0, 10.0, 11.0, 999.0])
    assert reader.read_frame(derived_id=spec.id, version=1).equals(current)
    assert (
        run("B", days[3], days[3], [9.0, 10.0, 11.0, 12.0]).status
        == DerivedRunStatus.SUCCESS
    )
    metadata_path = (
        tmp_path
        / "derived"
        / "artifacts"
        / "series"
        / spec.id
        / "v1"
        / "_runs"
        / first_b.run_id
        / "artifact_metadata.json"
    )
    metadata_path.unlink()
    frozen = reader.read_frame(derived_id=spec.id, version=1)
    with pytest.raises(AppProcessError, match="identity metadata is missing"):
        run("B", days[3], days[3], [9.0, 10.0, 11.0, 777.0])
    assert reader.read_frame(derived_id=spec.id, version=1).equals(frozen)


def _canonical_materializer(
    sqlite_client,
    tmp_path,
    expression,
    *,
    membership=None,
    frame=None,
    adjustment=None,
    minimum_close_coverage=None,
    source_cutoff=datetime(2027, 1, 1, tzinfo=UTC),
):
    """Real publication, compiler, SQLite catalog and immutable artifact writer."""
    spec = DerivedSpec(
        id="factor.canonical",
        version=1,
        role=DerivedRole.FACTOR,
        materialization_profile=MaterializationProfile.SERIES,
        expression=expression,
        universe_id="equities",
        execution_policy=ExecutionPolicy(
            adj_type="qfq" if adjustment is not None else "none"
        ),
    )
    catalog = _catalog_service(sqlite_client, tmp_path)
    _seed_spec(catalog, spec, minimum_close_coverage=minimum_close_coverage)
    canonical = CanonicalDataService(tmp_path / "canonical")
    if frame is None:
        frame = pl.DataFrame(
            {
                "instrument_id": [1] * 4,
                "trade_date": [date(2026, 1, d) for d in (2, 5, 6, 7)],
                "close": [10.0, 12.0, 15.0, 20.0],
            }
        )
    days = pl.date_range(date(2026, 1, 2), date(2026, 1, 7), eager=True)
    datasets = {
        "stock_daily": frame,
        "calendar": pl.DataFrame({"trade_date": days}).with_columns(
            (pl.col("trade_date").dt.weekday() <= 5).cast(pl.Int64).alias("is_open")
        ),
    }
    if adjustment is not None:
        datasets["stock_daily"] = frame.with_columns(
            pl.col("close").alias(column) for column in ("open", "high", "low")
        )
        datasets["adj_factor"] = frame.select(
            "instrument_id", "trade_date"
        ).with_columns(pl.Series("adj_factor", adjustment))
    identity = publish_market_inputs(
        canonical, datasets, membership=membership, source_cutoff=source_cutoff
    )
    reader = DerivedArtifactReader(
        catalog_service=catalog,
        artifact_root=tmp_path,
        check_input_version=canonical.bind,
    )
    writer = ArtifactPersistenceService(tmp_path)
    service = DerivedMaterializationOrchestrator(
        orchestrator_module.MaterializationRuntimePorts(
            catalog_service=catalog,
            compile_cache_service=SQLiteCompileCache(sqlite_client),
            input_provider=RuntimeDerivedInputProvider(
                canonical=canonical, catalog_service=catalog, artifact_root=tmp_path
            ),
            implementation=ResearchExecutionSettings(
                code_version="a" * 40, environment_lock_hash="b" * 64
            ),
            artifact_writer=writer,
            artifact_reader=reader,
        )
    )
    request = DerivedMaterializationRequest(
        derived_id=spec.id,
        version=1,
        mode=DerivedRunMode.FULL,
        request_start="2026-01-02",
        request_end="2026-01-07",
        trigger=DerivedRunTrigger.MANUAL,
        source_snapshot_id=f"canonical:{identity}",
    )
    return service, reader, canonical, catalog, writer, request, frame


@pytest.mark.parametrize(
    "expression", ["ts_mean(market.close, 2)", "ts_ema(market.close, 2)"]
)
def test_published_prefix_incremental_matches_full_across_holiday(
    sqlite_client, tmp_path, expression
):
    service, reader, _canonical, _catalog, _writer, request, _frame = (
        _canonical_materializer(sqlite_client, tmp_path, expression)
    )
    incremental = service.materialize(
        replace(request, mode=DerivedRunMode.INCREMENTAL, request_start="2026-01-06")
    )
    sliced = reader.read_run_frame(request.derived_id, 1, incremental.run_id)
    full = service.materialize(request)
    baseline = reader.read_run_frame(request.derived_id, 1, full.run_id).filter(
        pl.col("trade_date") >= date(2026, 1, 6)
    )
    assert sliced.equals(baseline)
    assert sliced["value"].null_count() == 0
    manifest = reader.read_run_manifest(request.derived_id, 1, full.run_id)
    assert manifest is not None
    assert request.source_snapshot_id is not None
    assert manifest["data_version_id"] == request.source_snapshot_id.removeprefix(
        "canonical:"
    )
    assert manifest["data_limitations"] == ["historical reconstruction"]


def test_canonical_revision_recomputes_retained_history_instead_of_relabelling(
    sqlite_client, tmp_path
):
    service, reader, canonical, _catalog, _writer, request, frame = (
        _canonical_materializer(sqlite_client, tmp_path, "market.close")
    )
    original = service.materialize(request)
    changed = frame.with_columns(
        pl.when(pl.col("trade_date") == date(2026, 1, 2))
        .then(999.0)
        .otherwise(pl.col("close"))
        .alias("close")
    )
    identity = publish_market_inputs(canonical, {"stock_daily": changed})
    corrected = service.materialize(
        replace(
            request,
            mode=DerivedRunMode.INCREMENTAL,
            request_start="2026-01-07",
            source_snapshot_id=f"canonical:{identity}",
        )
    )
    assert reader.read_run_frame(request.derived_id, 1, corrected.run_id)[
        "value"
    ].to_list() == [999.0, 12.0, 15.0, 20.0]
    assert reader.read_run_frame(request.derived_id, 1, original.run_id)[
        "value"
    ].to_list() == [10.0, 12.0, 15.0, 20.0]


@pytest.mark.pit
def test_rolling_revision_keeps_future_knowledge_on_every_dependent_value(
    sqlite_client, tmp_path
):
    frame = pl.DataFrame(
        {
            "instrument_id": [1] * 4,
            "trade_date": [date(2026, 1, d) for d in (2, 5, 6, 7)],
            "close": [999.0, 12.0, 15.0, 20.0],
            "knowledge_date": [
                date(2026, 1, 8),
                date(2026, 1, 6),
                date(2026, 1, 7),
                date(2026, 1, 8),
            ],
        }
    )
    service, reader, _canonical, _catalog, _writer, request, _frame = (
        _canonical_materializer(
            sqlite_client, tmp_path, "ts_mean(market.close, 2)", frame=frame
        )
    )
    result = service.materialize(request)
    artifact = reader.read_run_frame(request.derived_id, 1, result.run_id)
    assert artifact.filter(
        pl.col("availability_time") <= datetime(2026, 1, 7, tzinfo=UTC)
    ).is_empty()
    assert (
        artifact.filter(pl.col("trade_date") == date(2026, 1, 6))["value"].item()
        == 505.5
    )
    recovered = artifact.filter(pl.col("trade_date") == date(2026, 1, 7))
    assert recovered["value"].item() == 13.5
    assert recovered["availability_time"].item() == datetime(2026, 1, 7, 16, tzinfo=UTC)

    assert reader.read_frame(
        derived_id=request.derived_id, version=1, as_of="2026-01-07"
    ).is_empty()
    assert not reader.read_frame(
        derived_id=request.derived_id, version=1, as_of="2026-01-08"
    ).is_empty()


@pytest.mark.pit
@pytest.mark.parametrize(
    ("observed", "ranks"),
    [
        # The entry is effective from its day's close whenever it was observed
        # (ADR 0020).
        ("2026-01-05", [0.5, 1.0]),
        ("2026-01-06T07:00:01Z", [0.5, 1.0]),
    ],
)
def test_cross_section_masks_dated_members_without_truncating_their_price_history(
    sqlite_client, tmp_path, observed, ranks
):
    days = [date(2026, 1, d) for d in (2, 5, 6, 7)]
    frame = pl.DataFrame(
        {
            "instrument_id": [1] * 4 + [2] * 4,
            "trade_date": days * 2,
            "close": [10.0, 12.0, 15.0, 20.0, 100.0, 120.0, 150.0, 200.0],
        }
    )
    membership = [
        {"instrument_id": 1, "effective_from": "2026-01-02", "effective_to": None},
        {
            "instrument_id": 2,
            "effective_from": "2026-01-06",
            "effective_to": None,
            "known_at": observed,
        },
    ]
    service, reader, _canonical, _catalog, _writer, request, _frame = (
        _canonical_materializer(
            sqlite_client,
            tmp_path,
            "cs_rank(ts_mean(market.close, 2))",
            frame=frame,
            membership=membership,
        )
    )
    result = service.materialize(request)
    artifact = reader.read_run_frame(request.derived_id, 1, result.run_id)
    assert artifact.filter(
        (pl.col("instrument_id") == 2) & (pl.col("trade_date") < date(2026, 1, 6))
    ).is_empty()
    assert (
        artifact.filter(pl.col("trade_date") == date(2026, 1, 6))
        .sort("instrument_id")["value"]
        .to_list()
        == ranks
    )


def test_revocation_during_write_never_certifies_success(
    sqlite_client, tmp_path, monkeypatch
):
    service, _reader, canonical, catalog, writer, request, _frame = (
        _canonical_materializer(sqlite_client, tmp_path, "market.close")
    )
    write = writer.write_artifact_metadata

    def revoke_after_write(params):
        result = write(params)
        assert request.source_snapshot_id is not None
        canonical.revoke(
            request.source_snapshot_id.removeprefix("canonical:"), "source withdrawn"
        )
        return result

    monkeypatch.setattr(writer, "write_artifact_metadata", revoke_after_write)
    with pytest.raises(ValueError, match="revoked"):
        service.materialize(request)
    assert catalog.get_state(request.derived_id) is None
    assert catalog.list_successful_runs(request.derived_id, 1) == ()


def test_upstream_reads_owned_verified_bytes_and_checks_manifest(
    sqlite_client, tmp_path, monkeypatch
):
    service, reader, _canonical, catalog, _writer, request, _frame = (
        _canonical_materializer(sqlite_client, tmp_path, "market.close")
    )
    result = service.materialize(request)
    partition = catalog.list_partitions(request.derived_id, 1, result.run_id)[0]
    path = tmp_path / partition.partition_path
    original_read = Path.read_bytes
    replaced = False

    def replace_after_read(selected):
        nonlocal replaced
        payload = original_read(selected)
        if selected == path and not replaced:
            replaced = True
            pl.read_parquet(payload).with_columns(
                pl.lit(999.0).alias("value")
            ).write_parquet(path)
        return payload

    monkeypatch.setattr(Path, "read_bytes", replace_after_read)
    owned = reader.read_run_frame(request.derived_id, 1, result.run_id)
    assert owned["value"].to_list() == [10.0, 12.0, 15.0, 20.0]
    with pytest.raises(DerivedIntegrityError, match="checksum drift"):
        reader.read_run_frame(request.derived_id, 1, result.run_id)
    metadata = path.parent / "artifact_metadata.json"
    payload = orjson.loads(metadata.read_bytes())
    payload["publication"]["compatibility_manifest"]["data_version_id"] = "f" * 64
    metadata.write_bytes(orjson.dumps(payload))
    with pytest.raises(ValueError, match="manifest integrity"):
        reader.read_run_manifest(request.derived_id, 1, result.run_id)


def test_qualified_factor_lazy_collection_rechecks_revocation(sqlite_client, tmp_path):
    from ditto_features.services.derived.query_service import DerivedQueryService

    service, _reader, canonical, catalog, _writer, request, _frame = (
        _canonical_materializer(sqlite_client, tmp_path, "market.close")
    )
    service.materialize(request)
    reader = DerivedArtifactReader(
        catalog_service=catalog,
        artifact_root=tmp_path,
        check_input_version=canonical.bind,
    )
    query = DerivedQueryService(catalog_service=catalog, artifact_reader=reader)
    deferred = query.query_as_lazy(derived_ids=(request.derived_id,))
    assert request.source_snapshot_id is not None
    canonical.revoke(
        request.source_snapshot_id.removeprefix("canonical:"),
        "withdrawn after planning",
    )
    with pytest.raises(ValueError, match="revoked"):
        deferred.collect()


def test_composite_factor_read_rechecks_earlier_input_after_last_io(
    sqlite_client, tmp_path
):
    from ditto_features.services.derived.queries import DerivedSeriesQuery
    from ditto_features.services.derived.query_service import DerivedQueryService

    service, _reader, canonical, catalog, _writer, request, frame = (
        _canonical_materializer(sqlite_client, tmp_path, "market.close")
    )
    service.materialize(request)
    assert request.source_snapshot_id is not None
    original = request.source_snapshot_id.removeprefix("canonical:")
    other = DerivedSpec(
        id="factor.other",
        version=1,
        role=DerivedRole.FACTOR,
        materialization_profile=MaterializationProfile.SERIES,
        expression="market.close",
        universe_id="equities",
    )
    _seed_spec(catalog, other)
    corrected = publish_market_inputs(
        canonical,
        {"stock_daily": frame.with_columns((pl.col("close") + 1).alias("close"))},
    )
    service.materialize(
        replace(
            request, derived_id=other.id, source_snapshot_id=f"canonical:{corrected}"
        )
    )
    revoked = False

    def check(identity):
        nonlocal revoked
        if identity == corrected and not revoked:
            revoked = True
            canonical.revoke(original, "withdrawn during composite read")
        return canonical.bind(identity)

    reader = DerivedArtifactReader(
        catalog_service=catalog, artifact_root=tmp_path, check_input_version=check
    )
    query = DerivedQueryService(catalog_service=catalog, artifact_reader=reader)
    with pytest.raises(ValueError, match="revoked"):
        query.find_series(
            DerivedSeriesQuery(derived_ids=(request.derived_id, other.id))
        )


def test_shorter_publication_cannot_erase_retained_coverage(sqlite_client, tmp_path):
    service, reader, canonical, catalog, _writer, request, frame = (
        _canonical_materializer(sqlite_client, tmp_path, "market.close")
    )
    original = service.materialize(request)
    before = catalog.get_state(request.derived_id)
    shorter = publish_market_inputs(canonical, {"stock_daily": frame.tail(2)})
    with pytest.raises(AppProcessError, match="coverage"):
        service.materialize(
            replace(
                request,
                request_start="2026-01-07",
                mode=DerivedRunMode.INCREMENTAL,
                source_snapshot_id=f"canonical:{shorter}",
            )
        )
    assert catalog.get_state(request.derived_id) == before
    assert reader.read_frame(derived_id=request.derived_id, version=1)[
        "value"
    ].to_list() == [10.0, 12.0, 15.0, 20.0]
    assert reader.read_run_frame(request.derived_id, 1, original.run_id).height == 4


def test_partial_upstream_year_cannot_certify_recursive_prefix(sqlite_client, tmp_path):
    service, reader, _canonical, catalog, _writer, request, _frame = (
        _canonical_materializer(sqlite_client, tmp_path, "market.close")
    )
    partial = service.materialize(replace(request, request_start="2026-01-06"))
    assert partial.coverage_start == "2026-01-06"
    spec = DerivedSpec(
        id="factor.downstream",
        version=1,
        role=DerivedRole.FACTOR,
        materialization_profile=MaterializationProfile.SERIES,
        expression="ts_ema(@factor.canonical, 2)",
        universe_id="equities",
    )
    _seed_spec(catalog, spec)
    downstream = replace(request, derived_id=spec.id, request_start="2026-01-07")
    with pytest.raises(AppProcessError, match="prefix"):
        service.materialize(downstream)
    service.materialize(request)
    full = service.materialize(downstream)
    assert reader.read_run_frame(spec.id, 1, full.run_id)[
        "value"
    ].item() == pytest.approx(13.923076923)


def test_revocation_during_completion_rolls_back_success_state(
    sqlite_client, tmp_path, monkeypatch
):
    service, _reader, canonical, catalog, _writer, request, _frame = (
        _canonical_materializer(sqlite_client, tmp_path, "market.close")
    )
    execute = catalog._catalog_writer.execute_state

    def revoke_after_state(record):
        execute(record)
        assert request.source_snapshot_id is not None
        canonical.revoke(
            request.source_snapshot_id.removeprefix("canonical:"),
            "withdrawn during completion",
        )

    monkeypatch.setattr(catalog._catalog_writer, "execute_state", revoke_after_state)
    with pytest.raises(ValueError, match="revoked"):
        service.materialize(request)
    assert catalog.get_state(request.derived_id) is None
    assert catalog.list_successful_runs(request.derived_id, 1) == ()
    assert all(
        row.status != DerivedCheckpointStatus.COMPLETE
        for row in catalog.list_checkpoints(request.derived_id, 1)
    )


@pytest.mark.parametrize(
    ("expression", "first_day"),
    [
        ("group_rank(market.close, market.volume)", [1.0]),
        ("group_rank(ts_mean(market.close, 2), market.volume)", [None]),
    ],
)
def test_group_rank_uses_each_dates_frozen_members(
    sqlite_client, tmp_path, expression, first_day
):
    days = [date(2026, 1, d) for d in (2, 5, 6, 7)]
    frame = pl.DataFrame(
        {
            "instrument_id": [1] * 4 + [2] * 4,
            "trade_date": days * 2,
            "close": [10.0, 12.0, 15.0, 20.0, 100.0, 120.0, 150.0, 200.0],
            "volume": [1.0] * 8,
        }
    )
    membership = [
        {"instrument_id": 1, "effective_from": "2026-01-02", "effective_to": None},
        {
            "instrument_id": 2,
            "effective_from": "2026-01-06",
            "effective_to": None,
            "known_at": "2026-01-05",
        },
    ]
    service, reader, _canonical, _catalog, _writer, request, _frame = (
        _canonical_materializer(
            sqlite_client,
            tmp_path,
            expression,
            frame=frame,
            membership=membership,
        )
    )
    result = service.materialize(request)
    output = reader.read_run_frame(request.derived_id, 1, result.run_id)
    assert (
        output.filter(pl.col("trade_date") == date(2026, 1, 2))["value"].to_list()
        == first_day
    )
    assert output.filter(pl.col("trade_date") == date(2026, 1, 6)).sort(
        "instrument_id"
    )["value"].to_list() == [0.5, 1.0]


def test_failed_completion_preserves_last_successful_publication(
    sqlite_client, tmp_path, monkeypatch
):
    service, _reader, canonical, catalog, _writer, request, frame = (
        _canonical_materializer(sqlite_client, tmp_path, "market.close")
    )
    first = service.materialize(request)
    before = catalog.get_state(request.derived_id)
    corrected = publish_market_inputs(
        canonical,
        {"stock_daily": frame.with_columns((pl.col("close") + 100).alias("close"))},
    )
    execute = catalog._catalog_writer.execute_state

    def revoke_after_state(record):
        execute(record)
        canonical.revoke(corrected, "withdrawn during replacement completion")

    monkeypatch.setattr(catalog._catalog_writer, "execute_state", revoke_after_state)
    with pytest.raises(ValueError, match="revoked"):
        service.materialize(
            replace(request, source_snapshot_id=f"canonical:{corrected}")
        )
    assert catalog.get_state(request.derived_id) == before
    assert [
        run.run_id for run in catalog.list_successful_runs(request.derived_id, 1)
    ] == [first.run_id]
    reader = DerivedArtifactReader(
        catalog_service=catalog,
        artifact_root=tmp_path,
        check_input_version=canonical.bind,
    )
    published = reader.read_publication(request.derived_id, 1)
    assert published.run_id == first.run_id
    assert published.frame["value"].to_list() == [10.0, 12.0, 15.0, 20.0]


@pytest.mark.parametrize("repair_run_label", [False, True])
def test_valid_manifest_from_another_run_cannot_hide_revoked_source(
    sqlite_client, tmp_path, repair_run_label
):
    service, _reader, canonical, catalog, _writer, request, frame = (
        _canonical_materializer(sqlite_client, tmp_path, "market.close")
    )
    first = service.materialize(request)
    corrected = publish_market_inputs(
        canonical,
        {"stock_daily": frame.with_columns((pl.col("close") + 100).alias("close"))},
    )
    second = service.materialize(
        replace(request, source_snapshot_id=f"canonical:{corrected}")
    )
    first_path = (
        tmp_path
        / catalog.list_partitions(request.derived_id, 1, first.run_id)[0].partition_path
    )
    second_path = (
        tmp_path
        / catalog.list_partitions(request.derived_id, 1, second.run_id)[
            0
        ].partition_path
    )
    payload = orjson.loads((first_path.parent / "artifact_metadata.json").read_bytes())
    if repair_run_label:
        payload["run_id"] = second.run_id
    (second_path.parent / "artifact_metadata.json").write_bytes(orjson.dumps(payload))
    canonical.revoke(corrected, "actual input withdrawn")
    reader = DerivedArtifactReader(
        catalog_service=catalog,
        artifact_root=tmp_path,
        check_input_version=canonical.bind,
    )
    with pytest.raises(ValueError, match="identity"):
        reader.read_publication(request.derived_id, 1)


@pytest.mark.parametrize(
    "operator",
    [
        "cs_rank",
        "group_rank",
        "cs_zscore",
        "group_zscore",
        "cs_scale",
        "cs_demean",
        "cs_winsorize",
    ],
)
def test_nested_cross_section_uses_complete_history_before_grouping(
    sqlite_client, tmp_path, operator
):
    days = [date(2026, 1, d) for d in (2, 5, 6, 7)]
    frame = pl.DataFrame(
        {
            "instrument_id": [1] * 4 + [2] * 4 + [3] * 4,
            "trade_date": days * 3,
            "close": [
                10.0,
                12.0,
                15.0,
                20.0,
                100.0,
                120.0,
                150.0,
                200.0,
                50.0,
                60.0,
                75.0,
                100.0,
            ],
            "volume": [1.0] * 12,
        }
    )
    membership = [
        {
            "instrument_id": iid,
            "effective_from": "2026-01-06" if iid == 2 else "2026-01-02",
            "effective_to": None,
            "known_at": "2026-01-05" if iid == 2 else None,
        }
        for iid in (1, 2, 3)
    ]
    group_arg = ", market.volume" if operator.startswith("group_") else ""
    service, reader, _canonical, _catalog, _writer, request, _frame = (
        _canonical_materializer(
            sqlite_client,
            tmp_path,
            f"{operator}(ts_mean(market.close, 2){group_arg})",
            frame=frame,
            membership=membership,
        )
    )
    result = service.materialize(request)
    output = reader.read_run_frame(request.derived_id, 1, result.run_id).sort(
        ["instrument_id", "trade_date"]
    )
    expected = frame.with_columns(
        pl.col("close").shift(1).rolling_mean(2).over("instrument_id").alias("history")
    ).filter(
        (pl.col("instrument_id") != 2) | (pl.col("trade_date") >= date(2026, 1, 6))
    )
    value = pl.col("history")
    mean, std = value.mean().over("trade_date"), value.std().over("trade_date")
    reference = {
        "cs_rank": value.rank(method="average").over("trade_date")
        / value.count().over("trade_date"),
        "group_rank": value.rank(method="average").over(["trade_date", "volume"])
        / value.count().over(["trade_date", "volume"]),
        "cs_zscore": (value - mean) / std,
        "group_zscore": (value - value.mean().over(["trade_date", "volume"]))
        / value.std().over(["trade_date", "volume"]),
        "cs_scale": value / value.abs().sum().over("trade_date"),
        "cs_demean": value - mean,
        "cs_winsorize": value.clip(mean - 3 * std, mean + 3 * std),
    }[operator]
    expected = expected.with_columns(reference.alias("value")).sort(
        ["instrument_id", "trade_date"]
    )
    assert output["value"].to_list() == pytest.approx(expected["value"].to_list())


@pytest.mark.parametrize("tamper", ["canonical_id", "source_collection"])
def test_aggregate_source_proves_its_canonical_identity(
    sqlite_client, tmp_path, tamper
):
    service, _reader, canonical, catalog, _writer, request, frame = (
        _canonical_materializer(sqlite_client, tmp_path, "market.close")
    )
    assert request.source_snapshot_id is not None
    original = request.source_snapshot_id.removeprefix("canonical:")
    corrected = publish_market_inputs(
        canonical,
        {"stock_daily": frame.with_columns((pl.col("close") + 100).alias("close"))},
    )
    service.materialize(replace(request, source_snapshot_id=f"canonical:{corrected}"))
    spec = DerivedSpec(
        id="factor.child",
        version=1,
        role=DerivedRole.FACTOR,
        materialization_profile=MaterializationProfile.SERIES,
        expression="@factor.canonical + 1",
        universe_id="equities",
    )
    _seed_spec(catalog, spec)
    result = service.materialize(
        replace(
            request, derived_id=spec.id, source_snapshot_id=f"canonical:{corrected}"
        )
    )
    path = (
        tmp_path / catalog.list_partitions(spec.id, 1, result.run_id)[0].partition_path
    )
    metadata_path = path.with_name("artifact_metadata.json")
    payload = orjson.loads(metadata_path.read_bytes())
    manifest = payload["publication"]["compatibility_manifest"]
    manifest["data_version_id"] = original
    if tamper == "source_collection":
        sources = sorted(
            original if item == corrected else item.replace(corrected, original)
            for item in manifest["source_snapshot_ids"]
        )
        manifest["source_snapshot_ids"] = sources
        payload["input_snapshots"] = sources
    digest = sha256(
        orjson.dumps(
            {key: value for key, value in manifest.items() if key != "manifest_hash"},
            option=orjson.OPT_SORT_KEYS,
        )
    ).hexdigest()
    manifest["manifest_hash"] = digest
    payload["publication"]["manifest_hash"] = digest
    metadata_path.write_bytes(orjson.dumps(payload))
    canonical.revoke(corrected, "actual upstream source withdrawn")
    reader = DerivedArtifactReader(
        catalog_service=catalog,
        artifact_root=tmp_path,
        check_input_version=canonical.bind,
    )
    with pytest.raises(ValueError, match="identity"):
        reader.read_publication(spec.id, 1)


@pytest.mark.parametrize(
    ("expression", "extended_days"),
    [
        ("market.close", [7]),
        ("cs_rank(market.close)", [7]),
        ("ts_mean(market.close, 2)", [2, 5, 6, 7]),
        ("ts_ema(market.close, 2)", [2, 5, 6, 7]),
    ],
)
def test_qualified_incremental_evaluation_reuses_only_proven_days(
    sqlite_client, tmp_path, monkeypatch, expression, extended_days
):
    service, reader, _, _, _, request, _ = _canonical_materializer(
        sqlite_client, tmp_path, expression
    )
    service.materialize(replace(request, request_end="2026-01-06"))
    evaluated = []
    original = CompiledDerivedExpression.evaluate_with_availability

    def observe(program, frame, *, availability_column):
        evaluated.append(frame["trade_date"].dt.day().to_list())
        return original(program, frame, availability_column=availability_column)

    monkeypatch.setattr(
        CompiledDerivedExpression, "evaluate_with_availability", observe
    )
    incremental = replace(request, mode=DerivedRunMode.INCREMENTAL)
    changed = service.materialize(incremental)
    assert evaluated == [extended_days]
    evaluated.clear()
    repeated = service.materialize(incremental)
    assert not evaluated
    full = service.materialize(request)
    assert evaluated == [[2, 5, 6, 7]]
    baseline = reader.read_run_frame(request.derived_id, 1, full.run_id)
    for run in (changed, repeated):
        assert reader.read_run_frame(request.derived_id, 1, run.run_id).equals(baseline)


def test_extending_qfq_window_reprices_retained_factor_values(sqlite_client, tmp_path):
    service, reader, _, _, _, request, _ = _canonical_materializer(
        sqlite_client, tmp_path, "market.close", adjustment=[1.0, 1.0, 1.0, 2.0]
    )
    earlier = service.materialize(replace(request, request_end="2026-01-06"))
    next_run = service.materialize(replace(request, mode=DerivedRunMode.INCREMENTAL))
    baseline = service.materialize(request)
    original = reader.read_run_frame(request.derived_id, 1, earlier.run_id)
    current = reader.read_run_frame(request.derived_id, 1, next_run.run_id)
    assert original["value"][0] == 10.0
    assert current["value"][0] == 5.0
    assert current.equals(reader.read_run_frame(request.derived_id, 1, baseline.run_id))


@pytest.mark.parametrize(
    ("days", "values", "candidates", "valid", "newer_artifact"),
    [
        ([10], [1.0], 0, 0, None),
        ([10, 11], [1.0, None], 1, 0, None),
        ([11, 11], [float("inf"), float("nan")], 2, 0, None),
        ([11, 11], [None, 1.0], 2, 1, None),
        ([11, 11], [None, 1.0], 2, 1, "empty"),
        ([11, 11], [None, 1.0], 2, 1, "broken_manifest"),
    ],
)
def test_close_counts_exact_day_and_reuses_fixed_success(
    tmp_path, sqlite_client, days, values, candidates, valid, newer_artifact
):
    spec = replace(_spec(MaterializationProfile.SERIES), universe_id="csi_a_share")
    catalog = _catalog_service(sqlite_client, tmp_path)
    _seed_spec(catalog, spec)
    records = MagicMock(wraps=catalog)
    run = MagicMock()
    run.run_id = "retained-run"
    run.source_snapshot_id = "canonical:" + "a" * 64
    run.request_start = "2026-03-10"
    run.request_end = "2026-03-11"
    records.list_successful_runs.return_value = (run,)
    reader = MagicMock(spec=DerivedArtifactReader)
    reader.read_run_manifest.return_value = {"data_version_id": "a" * 64}
    reader.read_run_frame.return_value = pl.DataFrame(
        {
            "trade_date": [date(2026, 3, day) for day in days],
            "instrument_id": range(1, len(days) + 1),
            "value": values,
        }
    )
    if newer_artifact:
        newest = MagicMock(
            run_id="newer-run",
            request_start=run.request_start,
            request_end=run.request_end,
        )
        records.list_successful_runs.return_value = (run, newest)
        valid_frame = reader.read_run_frame.return_value
        empty_target = valid_frame.with_columns(pl.lit(None).alias("value"))
        reader.read_run_frame.side_effect = lambda _id, _version, run_id: (
            empty_target if run_id == "newer-run" else valid_frame
        )
        if newer_artifact == "broken_manifest":
            reader.read_run_manifest.side_effect = [
                ValueError("manifest integrity mismatch"),
                reader.read_run_manifest.return_value,
                ValueError("manifest integrity mismatch"),
                reader.read_run_manifest.return_value,
            ]
    materializer = DerivedMaterializationOrchestrator(
        orchestrator_module.MaterializationRuntimePorts(
            catalog_service=records,
            compile_cache_service=MagicMock(),
            artifact_writer=MagicMock(),
            input_provider=MagicMock(),
            artifact_reader=reader,
        )
    )
    arguments = {
        "trade_date": "2026-03-11",
        "data_version_id": "a" * 64,
        "scope_key": "csi_a_share",
    }
    (output,) = materializer.materialize_close_session(**arguments)
    assert (output.candidate_count, output.valid_value_count) == (candidates, valid)
    assert output.run_id == "retained-run"
    assert materializer.materialize_close_session(**arguments) == (output,)
    records.save_run.assert_not_called()


def test_close_materializes_and_reopens_the_exact_publication(sqlite_client, tmp_path):
    service, reader, _, _, _, request, _ = _canonical_materializer(
        sqlite_client, tmp_path, "market.close"
    )
    assert request.source_snapshot_id is not None
    version_id = request.source_snapshot_id.removeprefix("canonical:")
    (output,) = service.materialize_close_session(
        trade_date="2026-01-07", data_version_id=version_id, scope_key="equities"
    )
    assert (output.candidate_count, output.valid_value_count) == (1, 1)
    assert output.run_id is not None
    published = reader.read_publication(output.derived_id, output.version)
    assert published.run_id == output.run_id
    assert published.manifest["data_version_id"] == version_id
    assert published.frame["value"].to_list() == [20.0]


@pytest.mark.parametrize("establish_prior", [False, True])
def test_close_counts_candidates_when_target_day_fails_quality(
    sqlite_client, tmp_path, establish_prior
):
    frame = pl.DataFrame(
        {
            "instrument_id": [1, 1],
            "trade_date": [date(2026, 1, 6), date(2026, 1, 7)],
            "close": [10.0, float("nan") if establish_prior else None],
        }
    )
    service, _, _, catalog, _, request, _ = _canonical_materializer(
        sqlite_client, tmp_path, "market.close", frame=frame
    )
    if establish_prior:
        service.materialize(
            replace(request, request_start="2026-01-06", request_end="2026-01-06")
        )
    assert request.source_snapshot_id is not None
    (output,) = service.materialize_close_session(
        trade_date="2026-01-07",
        data_version_id=request.source_snapshot_id.removeprefix("canonical:"),
        scope_key="equities",
    )
    assert (output.candidate_count, output.valid_value_count) == (1, 0)
    assert output.run_id is None
    successful = catalog.list_successful_runs(output.derived_id, output.version)
    assert len(successful) == int(establish_prior)


@pytest.mark.pit
def test_cross_section_uses_only_member_availability(sqlite_client, tmp_path):
    day = date(2026, 1, 5)
    frame = pl.DataFrame(
        {
            "instrument_id": [1, 2, 3],
            "trade_date": [day] * 3,
            "close": [10.0, 20.0, 99.0],
        }
    )
    membership = [
        {"instrument_id": 1, "effective_from": "2026-01-02"},
        {"instrument_id": 2, "effective_from": "2026-01-02"},
        {"instrument_id": 3, "effective_from": "2026-01-09", "known_at": "2026-01-02"},
    ]
    for observed in (day, date(2026, 1, 8)):
        inputs = frame.with_columns(
            pl.when(pl.col("instrument_id") == 3)
            .then(pl.lit(observed))
            .otherwise(pl.lit(day))
            .alias("knowledge_date")
        )
        service, reader, _, _, _, request, _ = _canonical_materializer(
            sqlite_client,
            tmp_path,
            "cs_rank(market.close)",
            membership=membership,
            frame=inputs,
        )
        run = service.materialize(request)
        actual = reader.read_run_frame(request.derived_id, 1, run.run_id)
        assert actual["instrument_id"].to_list() == [1, 2]
        assert actual["value"].to_list() == [0.5, 1.0]
        assert actual["availability_time"].dt.strftime("%F %T").to_list() == [
            "2026-01-05 07:00:00",
            "2026-01-05 07:00:00",
        ]


@pytest.mark.pit
def test_automatic_close_blocks_one_finite_value_in_the_fixed_pool(
    sqlite_client, tmp_path
):
    frame = pl.DataFrame(
        {
            "instrument_id": range(1, 5501),
            "trade_date": [date(2026, 1, 7)] * 5500,
            "close": [10.0] + [None] * 5499,
        }
    )
    service, reader, _, _, _, request, _ = _canonical_materializer(
        sqlite_client,
        tmp_path,
        "market.close",
        frame=frame,
        minimum_close_coverage=0.8,
    )
    assert request.source_snapshot_id is not None
    (output,) = service.materialize_close_session(
        trade_date="2026-01-07",
        scope_key="equities",
        data_version_id=request.source_snapshot_id.removeprefix("canonical:"),
    )
    assert output.run_id is not None
    assert (output.eligible_count, output.valid_value_count) == (5500, 1)
    assert output.coverage_reason == "CLOSE_COVERAGE_BELOW_MINIMUM"
    assert not output.qualified
    on_demand = reader.read_run_frame(request.derived_id, 1, output.run_id)
    assert on_demand.filter(pl.col("value").is_finite())["instrument_id"].to_list() == [
        1
    ]


@pytest.mark.pit
@pytest.mark.parametrize(
    ("expression", "january_6"),
    [
        ("cs_rank(ts_mean(market.close, 2))", "2026-01-06 07:00:00"),
        ("ts_mean(cs_rank(market.close), 2)", None),
        ("ts_ema(cs_rank(market.close), 1)", "2026-01-06 07:00:00"),
    ],
)
def test_rolling_only_waits_for_earlier_sections_it_actually_uses(
    sqlite_client, tmp_path, expression, january_6
):
    days = [date(2026, 1, day) for day in (2, 5, 6, 7)]
    frames = pl.DataFrame(
        {
            "instrument_id": [1] * 4 + [2] * 4 + [3] * 4,
            "trade_date": days * 3,
            "knowledge_date": days * 2 + [date(2026, 1, 9), *days[1:]],
            "close": [10.0] * 4 + [20.0] * 4 + [99.0] * 4,
        }
    )
    membership = [
        {"instrument_id": 1, "effective_from": "2026-01-02"},
        {"instrument_id": 2, "effective_from": "2026-01-02"},
        {
            "instrument_id": 3,
            "effective_from": "2026-01-02",
            "effective_to": "2026-01-06",
            "known_at": "2026-01-01",
            "effective_to_known_at": "2026-01-05",
        },
    ]
    service, reader, _, _, _, request, _ = _canonical_materializer(
        sqlite_client,
        tmp_path,
        expression,
        membership=membership,
        frame=frames,
    )
    if expression == "ts_mean(cs_rank(market.close), 2)":
        # Both complete windows depend on a section that misses its cohort cutoff.
        with pytest.raises(AppProcessError, match="value_has_computable_rows"):
            service.materialize(request)
        return
    run = service.materialize(request)
    result = reader.read_run_frame(request.derived_id, 1, run.run_id)
    for day, ready_at in zip(days[2:], (january_6, "2026-01-07 07:00:00"), strict=True):
        actual = result.filter(pl.col("trade_date") == day)
        assert actual["instrument_id"].to_list() == [1, 2]
        assert (
            actual["availability_time"].dt.strftime("%F %T").to_list() == [ready_at] * 2
        )


@pytest.mark.pit
@pytest.mark.parametrize(
    ("expression", "late_day", "result_day", "expected"),
    [
        ("cs_rank(ts_mean(market.close, 2))", 6, 6, [1 / 3, 2 / 3, 1.0]),
        ("group_rank(market.close, ts_delay(market.close, 1))", 5, 6, [1.0] * 3),
        ("ts_delay(market.close, 2)", 6, 7, [100.0, 200.0, 300.0]),
    ],
)
def test_materialized_clock_waits_for_rows_and_group_assignments(
    sqlite_client, tmp_path, expression, late_day, result_day, expected
):
    days = [date(2026, 1, d) for d in (2, 5, 6, 7)]
    frame = pl.DataFrame(
        {
            "instrument_id": [1] * 4 + [2] * 4 + [3] * 4,
            "trade_date": days * 3,
            "close": [100.0] * 4 + [200.0] * 4 + [300.0] * 4,
        }
    ).with_columns(
        pl.when(
            (pl.col("instrument_id") == 3) & (pl.col("trade_date").dt.day() == late_day)
        )
        .then(pl.lit(date(2026, 1, 9)))
        .otherwise(pl.col("trade_date"))
        .alias("knowledge_date")
    )
    service, reader, _, _, _, request, _ = _canonical_materializer(
        sqlite_client, tmp_path, expression, frame=frame
    )
    run = service.materialize(request)
    actual = reader.read_run_frame(request.derived_id, 1, run.run_id).filter(
        pl.col("trade_date") == date(2026, 1, result_day)
    )
    assert actual["value"].to_list() == expected
    clock = actual["availability_time"].to_list()
    delayed = datetime(2026, 1, 8, 16, tzinfo=UTC)
    expected_clocks = [delayed] * 3
    if expression.startswith("ts_delay"):
        expected_clocks[:2] = [datetime(2026, 1, 7, 7, tzinfo=UTC)] * 2
    assert clock == expected_clocks


@pytest.mark.pit
@pytest.mark.parametrize("exit_at_next_close", [False, True])
def test_saved_cross_section_qualification_survives_derived_wrappers(
    sqlite_client, tmp_path, exit_at_next_close
):
    from ditto_application.queries.evaluation import (
        EvaluationOptions,
        FactorEvaluationFacade,
    )

    days = [date(2026, 1, day) for day in (2, 5, 6, 7)]
    prices = pl.DataFrame(
        {
            "instrument_id": [1] * 4 + [2] * 4 + [3] * 4,
            "trade_date": days * 3,
            "knowledge_date": days * 3,
            "close": [10.0] * 4 + [20.0, 20.0, 22.0, 26.4] + [99.0] * 4,
        }
    )
    third = {"instrument_id": 3, "effective_from": "2026-01-02"}
    if exit_at_next_close:
        third.update(
            effective_to="2026-01-05",
            known_at="2026-01-01",
            effective_to_known_at="2026-01-04",
        )
    service, reader, canonical, catalog, _, request, _ = _canonical_materializer(
        sqlite_client,
        tmp_path,
        "cs_rank(market.close)",
        frame=prices,
        minimum_close_coverage=1.0,
        membership=[
            {"instrument_id": 1, "effective_from": "2026-01-02"},
            {"instrument_id": 2, "effective_from": "2026-01-02"},
            third,
        ],
    )
    root = service.materialize(request)
    historical = reader.read_run_frame(request.derived_id, 1, root.run_id)
    assert historical.filter(pl.col("trade_date") == days[0])["value"].to_list() == [
        1 / 3,
        2 / 3,
        1.0,
    ]
    assert request.source_snapshot_id is not None
    (close_output,) = service.materialize_close_session(
        trade_date="2026-01-02",
        data_version_id=request.source_snapshot_id.removeprefix("canonical:"),
        scope_key="equities",
    )
    assert close_output.eligible_count == 3
    assert close_output.valid_value_count == (0 if exit_at_next_close else 3)
    assert close_output.qualified is not exit_at_next_close
    facade = FactorEvaluationFacade(artifact_reader=reader, canonical=canonical)
    options = EvaluationOptions(
        start="2026-01-05", end="2026-01-05", holding_period=1, n_quantiles=2
    )
    for factor_id, expression in (
        (request.derived_id, ""),
        ("factor.identity", "@factor.canonical + 0"),
        ("factor.nested", "@factor.identity + 0"),
        ("factor.rolled", "ts_delay(@factor.canonical, 1)"),
        ("factor.inline", "ts_delay(cs_rank(market.close), 1)"),
    ):
        if expression:
            _seed_spec(
                catalog,
                DerivedSpec(
                    id=factor_id,
                    version=1,
                    role=DerivedRole.FACTOR,
                    materialization_profile=MaterializationProfile.SERIES,
                    expression=expression,
                    universe_id="equities",
                ),
            )

        rolling = factor_id in ("factor.rolled", "factor.inline")
        decision = "2026-01-06" if rolling else "2026-01-05"
        target = replace(options, start=decision, end=decision)
        if expression:
            service.materialize(replace(request, derived_id=factor_id))
        if exit_at_next_close:
            with pytest.raises(AppQueryError, match="membership"):
                facade.evaluate_series(
                    factor_id, 1, options=target, saved_diagnostics=True
                )
        else:
            series = facade.evaluate_series(
                factor_id, 1, options=target, saved_diagnostics=True
            )
            assert series.sample is not None
            assert series.sample.labeled_count == series.sample.eligible_count == 3
            assert series.gross_forward_returns is not None
            assert series.gross_forward_returns.label_end_dates == (
                days[3 if rolling else 2],
            )

    if exit_at_next_close:
        assert historical.filter(pl.col("trade_date") == days[1])[
            "value"
        ].to_list() == [0.5, 1.0]
        repaired = facade.evaluate_series(
            request.derived_id,
            1,
            options=replace(options, start="2026-01-06", end="2026-01-06"),
            saved_diagnostics=True,
        )
        assert repaired.sample is not None
        assert repaired.sample.labeled_count == repaired.sample.eligible_count == 2


@pytest.mark.pit
@pytest.mark.parametrize(
    "old_version", ["time-v2-decision-membership", "time-v4-decision-membership"]
)
def test_close_rebuilds_legacy_section_before_applying_coverage(
    sqlite_client, tmp_path, monkeypatch, old_version
):
    from ditto_application.processes.materialization import manifest_builder
    from ditto_application.queries.evaluation import FactorEvaluationFacade

    days = [date(2026, 1, day) for day in (2, 5, 6, 7)]
    prices = pl.DataFrame(
        {
            "instrument_id": [1] * 4 + [2] * 4,
            "trade_date": days * 2,
            "knowledge_date": days * 2,
            "close": [10.0] * 4 + [20.0] * 4,
        }
    )
    service, reader, canonical, _, _, request, _ = _canonical_materializer(
        sqlite_client,
        tmp_path,
        "cs_rank(market.close)",
        frame=prices,
        minimum_close_coverage=1.0,
    )
    with monkeypatch.context() as old_runtime:
        old_runtime.setattr(
            manifest_builder,
            "DECISION_MEMBERSHIP_VERSION",
            old_version,
        )
        old = service.materialize(request)
    facade = FactorEvaluationFacade(artifact_reader=reader, canonical=canonical)
    with pytest.raises(AppQueryError, match="rebuilt membership"):
        facade.evaluate_series(request.derived_id, 1)
    with pytest.raises(ValueError, match="rebuilt membership"):
        reader.read_frame(derived_id=request.derived_id, version=1, as_of="2026-01-07")
    assert request.source_snapshot_id is not None
    args = {
        "trade_date": "2026-01-07",
        "data_version_id": request.source_snapshot_id.removeprefix("canonical:"),
        "scope_key": "equities",
    }
    (current,) = service.materialize_close_session(**args)
    assert current.qualified
    assert current.run_id is not None
    assert current.run_id != old.run_id
    assert current.eligible_count == current.valid_value_count == 2
    retained = reader.read_run_frame(request.derived_id, 1, old.run_id)
    assert retained.filter(pl.col("trade_date") == days[-1])["value"].to_list() == [
        0.5,
        1.0,
    ]
    assert service.materialize_close_session(**args) == (current,)


@pytest.mark.pit
def test_latest_cross_section_does_not_backfill_missing_members(
    sqlite_client, tmp_path
):
    from ditto_features.services.derived.query_service import (
        DerivedLatestQuery,
        DerivedQueryService,
        DerivedSourceScope,
    )

    days = [date(2026, 1, day) for day in (2, 5, 6, 7)]
    prices = pl.DataFrame(
        {
            "instrument_id": [1] * 4 + [2] * 4,
            "trade_date": days * 2,
            "knowledge_date": days * 2,
            "close": [10.0] * 4 + [20.0] * 4,
        }
    ).filter((pl.col("instrument_id") != 2) | (pl.col("trade_date") != days[1]))
    service, reader, _, catalog, _, request, _ = _canonical_materializer(
        sqlite_client,
        tmp_path,
        "cs_rank(market.close)",
        frame=prices,
    )
    service.materialize(request)
    query = DerivedQueryService(catalog_service=catalog, artifact_reader=reader)
    latest = query.find_latest(
        DerivedLatestQuery(
            derived_ids=(request.derived_id,),
            instrument_ids=(1, 2),
            as_of="2026-01-06T15:00:00+08:00",
            source_scope=DerivedSourceScope.OFFLINE,
        )
    )
    assert latest.select("instrument_id", "trade_date").rows() == [(1, days[1])]


@pytest.mark.pit
def test_close_qualifies_a_whole_section_whenever_each_row_was_fetched(
    sqlite_client, tmp_path
):
    """Receipt time is not visibility (ADR 0020): a row fetched at the cutoff counts."""
    days = [date(2026, 1, day) for day in (2, 5)]
    cutoff = datetime(2026, 1, 5, 16, tzinfo=UTC)
    prices = pl.DataFrame(
        {
            "instrument_id": [1, 1, 2, 2],
            "trade_date": days * 2,
            "knowledge_date": days * 2,
            "close": [10.0, 12.0, 20.0, 22.0],
            "published_at": [None, None, cutoff.isoformat(), None],
        }
    )
    service, reader, _, _, _, request, _ = _canonical_materializer(
        sqlite_client,
        tmp_path,
        "cs_rank(market.close) + ts_delay(market.close, 1)",
        frame=prices,
        minimum_close_coverage=0.5,
        source_cutoff=cutoff,
    )
    service.materialize(replace(request, request_end="2026-01-05"))
    assert request.source_snapshot_id is not None
    (close,) = service.materialize_close_session(
        trade_date="2026-01-05",
        data_version_id=request.source_snapshot_id.removeprefix("canonical:"),
        scope_key="equities",
    )
    assert close.eligible_count == 2
    assert close.valid_value_count == 2
    assert close.qualified
    assert (
        reader.read_frame(
            derived_id=request.derived_id,
            version=1,
            start="2026-01-05",
            end="2026-01-05",
            as_of=cutoff.isoformat(),
        ).height
        == 2
    )


@pytest.mark.pit
@pytest.mark.parametrize("missing_origin", [False, True])
def test_rolling_factor_rejects_entire_section_after_new_member_enters(
    sqlite_client, tmp_path, missing_origin
):
    from ditto_application.processes.research_dataset_helpers import _pit_join
    from ditto_application.queries.evaluation import (
        EvaluationOptions,
        FactorEvaluationFacade,
    )
    from ditto_features.services.derived.query_service import (
        DerivedLatestQuery,
        DerivedQueryService,
        DerivedSourceScope,
    )

    days = [date(2026, 1, day) for day in (2, 5, 6, 7)]
    prices = pl.DataFrame(
        {
            "instrument_id": [1] * 4 + [2] * 4 + [3] * 4,
            "trade_date": days * 3,
            "knowledge_date": days * 3,
            "close": [10.0] * 4 + [20.0] * 4 + [999.0] * 4,
        }
    )
    canonical = CanonicalDataService(tmp_path / "canonical")
    calendar = pl.DataFrame(
        {"trade_date": pl.date_range(days[0], days[-1], eager=True)}
    ).with_columns((pl.col("trade_date").dt.weekday() <= 5).alias("is_open"))
    inputs = {"stock_daily": prices, "calendar": calendar}
    upstream_expression = "cs_rank(market.close)"
    if missing_origin:
        inputs["adj_factor"] = (
            prices.filter(pl.col("trade_date") != days[0])
            .select("instrument_id", "trade_date", "knowledge_date")
            .with_columns(pl.col("instrument_id").cast(pl.Float64).alias("adj_factor"))
        )
        upstream_expression = "cs_rank(market.adj_factor)"
    identity = publish_market_inputs(
        canonical,
        inputs,
        membership=[
            {"instrument_id": 1, "effective_from": str(days[0])},
            {"instrument_id": 2, "effective_from": str(days[0])},
            {
                "instrument_id": 3,
                "effective_from": str(days[1]),
                "known_at": "2026-01-04",
            },
        ],
    )
    materialize_factor(
        sqlite_client,
        tmp_path,
        canonical,
        identity,
        factor_id="factor.canonical",
        expression=upstream_expression,
        start=str(days[0]),
        end=str(days[-1]),
    )
    factor_id = "factor.rolled_fill"
    reader, run = materialize_factor(
        sqlite_client,
        tmp_path,
        canonical,
        identity,
        factor_id=factor_id,
        expression="ts_delay(coalesce(@factor.canonical, market.close), 1)",
        start=str(days[0]),
        end=str(days[-1]),
    )
    catalog = _catalog_service(sqlite_client, tmp_path)
    first_section = reader.read_run_frame(factor_id, 1, run.run_id).filter(
        pl.col("trade_date") == days[0]
    )
    assert first_section["instrument_id"].to_list() == [1, 2]
    query = DerivedQueryService(catalog_service=catalog, artifact_reader=reader)
    latest_request = DerivedLatestQuery(
        derived_ids=(factor_id,),
        instrument_ids=(3,),
        as_of="2026-01-06T15:00:00+08:00",
        source_scope=DerivedSourceScope.OFFLINE,
    )
    assert query.find_latest(latest_request).is_empty()

    samples = pl.DataFrame(
        {
            "instrument_id": [3, 3],
            "sample_row_id": [0, 1],
            "trade_date": days[2:4],
            "known_at": [datetime(2026, 1, day, 7, tzinfo=UTC) for day in (6, 7)],
        }
    )
    samples = samples.with_columns(
        pl.col("known_at").dt.convert_time_zone("Asia/Shanghai")
    )
    published = reader.read_publication(factor_id, 1)
    research = _pit_join(
        left_frame=samples, source_frame=published.frame, derived_id=factor_id
    )
    assert research[factor_id].to_list() == [None, 1.0]
    assert query.find_latest(
        replace(latest_request, as_of="2026-01-07T15:00:00+08:00")
    )["value"].to_list() == [1.0]

    facade = FactorEvaluationFacade(artifact_reader=reader, canonical=canonical)
    with pytest.raises(AppQueryError, match="membership") as exc:
        facade.evaluate_series(
            factor_id,
            1,
            options=EvaluationOptions(
                start="2026-01-06", end="2026-01-06", holding_period=1, n_quantiles=2
            ),
            saved_diagnostics=True,
        )
    assert exc.value.details["reason"] == "MEMBERSHIP_EVIDENCE_MISSING"


@pytest.mark.pit
def test_derived_only_window_cannot_skip_a_missing_origin_session(
    sqlite_client, tmp_path
):
    days = [date(2026, 1, day) for day in (2, 5, 6, 7)]
    calendar = pl.DataFrame(
        {"trade_date": pl.date_range(days[0], days[-1], eager=True)}
    ).with_columns((pl.col("trade_date").dt.weekday() <= 5).alias("is_open"))
    adjustment = pl.DataFrame(
        {
            "instrument_id": [1, 2, 1, 2, 3, 1, 2, 3],
            "trade_date": [days[0]] * 2 + [days[2]] * 3 + [days[3]] * 3,
            "adj_factor": [1.0, 2.0, 1.0, 2.0, 3.0, 1.0, 2.0, 3.0],
        }
    ).with_columns(pl.col("trade_date").alias("knowledge_date"))
    canonical = CanonicalDataService(tmp_path / "canonical")
    identity = publish_market_inputs(
        canonical,
        {"calendar": calendar, "adj_factor": adjustment},
        membership=[
            {"instrument_id": 1, "effective_from": str(days[0])},
            {"instrument_id": 2, "effective_from": str(days[0])},
            {
                "instrument_id": 3,
                "effective_from": str(days[2]),
                "known_at": "2026-01-05",
            },
        ],
    )
    materialize_factor(
        sqlite_client,
        tmp_path,
        canonical,
        identity,
        factor_id="factor.fractured",
        expression="cs_rank(market.adj_factor)",
        start=str(days[0]),
        end=str(days[-1]),
    )
    reader, _ = materialize_factor(
        sqlite_client,
        tmp_path,
        canonical,
        identity,
        factor_id="factor.delayed",
        expression="ts_delay(@factor.fractured, 1)",
        start=str(days[0]),
        end=str(days[-1]),
    )
    assert reader.read_frame(
        derived_id="factor.delayed",
        version=1,
        start=str(days[2]),
        end=str(days[2]),
        as_of="2026-01-07T15:00:00+08:00",
    ).is_empty()
