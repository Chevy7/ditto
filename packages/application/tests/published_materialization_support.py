"""Real canonical publications shared by materialization integration tests."""

from datetime import UTC, datetime

import polars as pl
from ditto_data.services.canonical_data import (
    CanonicalDataService,
    CanonicalDataset,
    PublicationInputs,
)
from ditto_platform.foundation.json_types import JsonValue


def publish_market_inputs(
    service: CanonicalDataService,
    frames: dict[str, pl.DataFrame],
    *,
    asset_class: str = "stock",
    scope_key: str = "equities",
    membership: list[dict[str, JsonValue]] | None = None,
    roster: list[dict[str, JsonValue]] | None = None,
    ticker_ids: dict[str, int] | None = None,
    sources: list[dict[str, JsonValue]] | None = None,
    source_observations: tuple[str, ...] = ("test-source",),
    source_cutoff: datetime = datetime(2027, 1, 1, tzinfo=UTC),
) -> str:
    """Publish actual immutable bytes with explicit knowledge and scope."""
    enriched = {
        name: frame.with_columns(
            *(
                []
                if "knowledge_date" in frame.columns
                else [
                    (pl.col("trade_date") + pl.duration(days=1)).alias("knowledge_date")
                ]
            ),
            *(
                []
                if "source_snapshot_id" in frame.columns
                else [pl.lit(source_observations[0]).alias("source_snapshot_id")]
            ),
        )
        for name, frame in frames.items()
    }
    days = sorted(
        {day for frame in frames.values() for day in frame["trade_date"].to_list()}
    )
    ids = sorted(
        {
            iid
            for frame in frames.values()
            if "instrument_id" in frame.columns
            for iid in frame["instrument_id"].to_list()
        }
    )
    first, last = str(days[0]), str(days[-1])
    return service.publish(
        {
            name: CanonicalDataset(
                frame,
                "trade_date",
                ("trade_date",)
                if name == "calendar"
                else ("instrument_id", "trade_date"),
                time_semantics="calendar" if name == "calendar" else "publication",
            )
            for name, frame in enriched.items()
        },
        PublicationInputs(
            source_observations=source_observations,
            source_cutoff=source_cutoff,
            mapping_hash="1" * 64,
            rules_hash="2" * 64,
            code_hash="3" * 64,
            environment_hash="4" * 64,
            limitations=("historical reconstruction",),
            scope_key=scope_key,
            context={
                "asset_class": asset_class,
                "source": "test",
                "start": first,
                "end": last,
                "execution_start": first,
                "ticker_ids": dict[str, JsonValue](ticker_ids)
                if ticker_ids is not None
                else {str(iid): iid for iid in ids},
                "benchmark_ids": {},
                "members": [str(iid) for iid in ids],
                "sample_pool": {},
                "roster": list[JsonValue](roster)
                if roster is not None
                else [{"instrument_id": iid} for iid in ids],
                "membership_intervals": list[JsonValue](membership)
                if membership is not None
                else [
                    {
                        "instrument_id": iid,
                        "effective_from": first,
                        "effective_to": None,
                    }
                    for iid in ids
                ],
                "sources": list[JsonValue](sources) if sources is not None else [],
                "status_coverage": {},
                "cash_dividends": [],
                "share_conversions": [],
            },
        ),
    )


def materialize_factor(
    client,
    root,
    canonical: CanonicalDataService,
    version_id: str,
    *,
    factor_id: str,
    expression: str,
    start: str,
    end: str,
    adj: str = "none",
):
    """Exercise the real compiler, input provider, catalog and immutable writer."""
    from dataclasses import asdict

    from ditto_application.processes.materialization.orchestrator import (
        DerivedMaterializationOrchestrator,
        MaterializationRuntimePorts,
    )
    from ditto_application.processes.materialization.runtime_input_provider import (
        RuntimeDerivedInputProvider,
    )
    from ditto_features.compile_cache import SQLiteCompileCache
    from ditto_features.derived_types import (
        DerivedRole,
        DerivedSpec,
        MaterializationProfile,
    )
    from ditto_features.materialization.contracts import DerivedMaterializationRequest
    from ditto_features.materialization.models import (
        DerivedRunMode,
        DerivedRunTrigger,
    )
    from ditto_features.models.derived import DerivedSpecRecord, DerivedVersionRecord
    from ditto_features.services.derived.artifact_persistence_service import (
        ArtifactPersistenceService,
    )
    from ditto_features.services.derived.artifact_reader import DerivedArtifactReader
    from ditto_features.services.derived_catalog_service import DerivedCatalogService
    from ditto_features.storage.sqlite.derived import (
        SQLiteDerivedCatalogReader,
        SQLiteDerivedCatalogWriter,
    )
    from ditto_kernel.strategy import ExecutionPolicy

    catalog = DerivedCatalogService(
        catalog_reader=SQLiteDerivedCatalogReader(client),
        catalog_writer=SQLiteDerivedCatalogWriter(client),
    )
    spec = DerivedSpec(
        id=factor_id,
        version=1,
        role=DerivedRole.FACTOR,
        materialization_profile=MaterializationProfile.SERIES,
        expression=expression,
        execution_policy=ExecutionPolicy(adj_type=adj),
    )
    catalog.save_spec(
        DerivedSpecRecord(
            derived_id=factor_id,
            version=1,
            role="factor",
            materialization_profile="SERIES",
            spec_hash="f" * 64,
            spec_json=asdict(spec),
            created_at="2027-01-01T00:00:00Z",
        )
    )
    catalog.save_version(
        DerivedVersionRecord(
            derived_id=factor_id,
            version=1,
            status="published",
            engine_version="expr-v3",
            is_online=False,
            is_primary=True,
            created_at="2027-01-01T00:00:00Z",
            updated_at=None,
        )
    )
    reader = DerivedArtifactReader(
        catalog_service=catalog, artifact_root=root, check_input_version=canonical.bind
    )
    orchestrator = DerivedMaterializationOrchestrator(
        MaterializationRuntimePorts(
            catalog_service=catalog,
            compile_cache_service=SQLiteCompileCache(client),
            input_provider=RuntimeDerivedInputProvider(
                canonical=canonical, catalog_service=catalog, artifact_root=root
            ),
            artifact_writer=ArtifactPersistenceService(root),
            artifact_reader=reader,
        )
    )
    result = orchestrator.materialize(
        DerivedMaterializationRequest(
            derived_id=factor_id,
            version=1,
            mode=DerivedRunMode.FULL,
            trigger=DerivedRunTrigger.MANUAL,
            request_start=start,
            request_end=end,
            source_snapshot_id=f"canonical:{version_id}",
        )
    )
    return reader, result
