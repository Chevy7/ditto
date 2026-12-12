"""Integration tests for research dataset build flow."""

import sqlite3
from contextlib import closing, contextmanager
from dataclasses import asdict, replace
from datetime import date
from hashlib import sha256
from pathlib import Path
from typing import Any, Literal
from unittest.mock import MagicMock

import orjson
import polars as pl
import pytest
from apps.backend.tests.fixtures.research_factor_publication import publish_factor_run
from dishka import Provider, Scope, make_container, provide
from ditto_analysis.errors import ExperimentConflictError, ResearchDatasetError
from ditto_analysis.research.artifact_service import ResearchArtifactService
from ditto_analysis.research.catalog_service import ResearchCatalogService
from ditto_analysis.research.domain import (
    ResearchDatasetSpecRecord,
    ResearchSpineSpecRecord,
)
from ditto_application.commands.research_dataset_export import ResearchDatasetExport
from ditto_application.exceptions import AppProcessError, AppQueryError
from ditto_application.lake_market import LakeMarketReader
from ditto_application.processes.research_dataset import ResearchDatasetBuildProcess
from ditto_application.queries.historical_universe import HistoricalUniverseSources
from ditto_application.queries.research import ResearchDatasetQuery
from ditto_application.research_dataset_inputs import parse_lake_version_id
from ditto_apps.jobs.flows.research import research_dataset_build_flow
from ditto_apps.registry.contexts.bundle import MaterializationBundle
from ditto_apps.registry.infra.config import ConfigProvider
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.services.metadata_service import MetadataService
from ditto_data.sources.exchange_transformers import ExchangeTransformers
from ditto_data.sources.source import DataSources
from ditto_data.state.control_store import (
    IngestionRunInput,
    InstrumentMasterRow,
    StateControlStore,
)
from ditto_features.derived_types import (
    DerivedRole,
    DerivedSpec,
    MaterializationProfile,
)
from ditto_features.errors import DerivedNotFoundError
from ditto_features.materialization.models import DerivedVersionStatus
from ditto_features.models.derived import (
    DerivedCheckpointRecord,
    DerivedCheckpointStatus,
    DerivedSpecRecord,
    DerivedVersionRecord,
)
from ditto_features.services import DerivedCatalogService
from ditto_features.services.derived.artifact_reader import DerivedArtifactReader
from ditto_platform.foundation import SQLiteClient
from packages.application.tests.lake_v2_test_support import (
    write_equity_bars,
    write_etf_bars,
)

pytestmark = pytest.mark.serial


def _sources_provider() -> Provider:
    class SourcesProvider(Provider):
        scope = Scope.APP

        @provide
        def data_sources(self) -> DataSources:
            return DataSources(tushare=MagicMock(), fred=None)

        @provide
        def exchange_transformers(self) -> ExchangeTransformers:
            return ExchangeTransformers(
                tushare=MagicMock(),
            )

    return SourcesProvider()


def _make_test_container():
    from ditto_apps.registry.container import _get_base_providers

    return make_container(
        ConfigProvider(),
        _sources_provider(),
        *_get_base_providers(),
    )


def _seed_lake_history(
    container,
    *,
    asset_kind: Literal["stock", "etf"] = "stock",
    instrument_ids: tuple[int, ...] = (1,),
    delist_dates: dict[int, date | None] | None = None,
    suspended_by_day: dict[tuple[int, date], bool] | None = None,
    source: str | None = None,
) -> HistoricalUniverseSources:
    """Seed Tier 2 instruments and Tier 1 bars for a Lake v2 historical universe."""
    store = container.get(StateControlStore)
    writer = container.get(LakePartitionWriter)
    lake_market = container.get(LakeMarketReader)
    is_etf = asset_kind == "etf"
    dataset_key = "etf_daily" if is_etf else "equity_daily"

    rows = [
        InstrumentMasterRow(
            instrument_id=iid,
            ts_code=f"{iid:06d}.{'SH' if is_etf else 'SZ'}",
            ticker=f"{iid:06d}",
            name=f"Instrument {iid}",
            asset_class=asset_kind,
            exchange="SSE" if is_etf else "SZSE",
            board=None if is_etf else "main",
            list_date=date(2020, 1, 1),
            delist_date=(delist_dates or {}).get(iid),
            is_active=(delist_dates or {}).get(iid) is None,
        )
        for iid in instrument_ids
    ]
    store.upsert_instruments(rows)

    bar_days = (date(2026, 3, 9), date(2026, 3, 10), date(2026, 3, 11))
    bar_rows: list[dict[str, object]] = []
    for iid in instrument_ids:
        for day in bar_days:
            item: dict[str, object] = {
                "instrument_id": iid,
                "ts_code": f"{iid:06d}.{'SH' if is_etf else 'SZ'}",
                "trade_date": day,
                "close": 10.0,
            }
            if not is_etf:
                item["is_suspended"] = bool(
                    (suspended_by_day or {}).get((iid, day), False)
                )
            bar_rows.append(item)

    if is_etf:
        write_etf_bars(writer, pl.DataFrame(bar_rows))
    else:
        write_equity_bars(writer, pl.DataFrame(bar_rows))

    if source is not None:
        wm = store.get_watermark(dataset_key)
        assert wm is not None
        store.record_ingestion_run(
            IngestionRunInput(
                wave=wm.wave,
                dataset_key=dataset_key,
                status="success",
                source=source,
                update_watermark_status="ready",
            )
        )

    version_id = lake_market.version_id(dataset_key)
    return HistoricalUniverseSources(
        universe_id="universe.cn.all",
        asset_kind="etf" if is_etf else "stock",
        master_snapshot_ids=(version_id,),
        status_snapshot_ids=(version_id,),
    )


def _fail_lake_dataset(container, data_version_id: str) -> None:
    """Mark the Lake v2 dataset watermark behind ``data_version_id`` as failed."""
    parsed = parse_lake_version_id(data_version_id.removeprefix("canonical:"))
    assert parsed is not None, f"not a Lake v2 version id: {data_version_id!r}"
    dataset_key, _gen = parsed
    store = container.get(StateControlStore)
    wm = store.get_watermark(dataset_key)
    assert wm is not None
    store.record_ingestion_run(
        IngestionRunInput(
            wave=wm.wave,
            dataset_key=dataset_key,
            status="failed",
            source=wm.source,
            error_message="simulated lake dataset withdrawal",
            update_watermark_status="failed",
        )
    )


def _invoke_research_build_flow(**kwargs: Any) -> dict[str, Any]:
    flow_entrypoint: Any = getattr(
        research_dataset_build_flow,
        "fn",
        research_dataset_build_flow,
    )
    if "universe_sources" not in kwargs:
        with closing(_make_test_container()) as container:
            lake_market = container.get(LakeMarketReader)
            version_id = lake_market.version_id("equity_daily")
            kwargs["universe_sources"] = HistoricalUniverseSources(
                universe_id="universe.cn.all",
                asset_kind="stock",
                master_snapshot_ids=(version_id,),
                status_snapshot_ids=(version_id,),
            )
    return flow_entrypoint(**kwargs)


def _seed_calendar(container, dates: list[date]) -> None:
    store = container.get(StateControlStore)
    store.upsert_trading_calendar("SSE", [(day, True) for day in dates])


def _seed_universe(container) -> None:
    store = container.get(StateControlStore)
    store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=1,
                ts_code="000001.SZ",
                ticker="000001",
                name="Ping An Bank",
                asset_class="stock",
                exchange="SZSE",
                board="main",
                list_date=date(2020, 1, 1),
                is_active=True,
            )
        ]
    )
    metadata = container.get(MetadataService)
    metadata.universe.create_universe(
        "universe.cn.all", "CN All", universe_type="custom"
    )
    metadata.universe.add_constituents(
        "universe.cn.all",
        [
            {
                "instrument_id": 1,
                "effective_from": "2026-01-01",
                "effective_to": None,
                "weight": 1.0,
                "source": "test",
                "source_ticker": "000001.SZ",
            }
        ],
    )


def _seed_derived_spec(
    catalog_service: DerivedCatalogService,
    *,
    derived_id: str,
    version: int,
) -> None:
    spec = DerivedSpec(
        id=derived_id,
        version=version,
        role=DerivedRole.FACTOR,
        materialization_profile=MaterializationProfile.SERIES,
        expression="market.close",
    )
    catalog_service.save_spec(
        DerivedSpecRecord(
            derived_id=derived_id,
            version=version,
            role=spec.role.value,
            materialization_profile=spec.materialization_profile.value,
            spec_hash=f"hash:{derived_id}:v{version}",
            spec_json=asdict(spec),
            created_at="2026-03-14T12:00:00+08:00",
        )
    )
    catalog_service.save_version(
        DerivedVersionRecord(
            derived_id=derived_id,
            version=version,
            status=DerivedVersionStatus.PUBLISHED,
            engine_version="expr-v1",
            is_online=True,
            is_primary=True,
            created_at="2026-03-14T12:00:00+08:00",
            updated_at=None,
        )
    )


def _write_artifact(
    data_root: Path,
    *,
    derived_id: str,
    version: int,
    rows: list[dict[str, object]],
) -> None:
    version_root = (
        data_root / "derived" / "artifacts" / "series" / derived_id / f"v{version}"
    )
    version_root.mkdir(parents=True, exist_ok=True)
    partition = version_root / "2026.parquet"
    pl.DataFrame(rows).write_parquet(partition)
    # #418 读侧诚实门禁：夹具产物必须携带 COMPLETE checkpoint＋内容 checksum。
    with closing(_make_test_container()) as container:
        container.get(DerivedCatalogService).save_checkpoints(
            (
                DerivedCheckpointRecord(
                    derived_id=derived_id,
                    version=version,
                    partition_key="2026",
                    status=DerivedCheckpointStatus.COMPLETE.value,
                    rows_written=len(rows),
                    checksum=sha256(partition.read_bytes()).hexdigest(),
                    error_message=None,
                    started_at="2026-03-14T12:00:00+08:00",
                    completed_at="2026-03-14T12:00:00+08:00",
                ),
            )
        )
    _publish_factor_run(data_root, derived_id=derived_id, version=version)


def _publish_factor_run(
    data_root: Path,
    *,
    derived_id: str,
    version: int,
    sources: tuple[str, ...] = ("market:20260311-001",),
) -> str:
    """Publish owned factor bytes and their complete canonical input identity."""
    with closing(_make_test_container()) as container:
        return publish_factor_run(
            container,
            data_root,
            derived_id=derived_id,
            version=version,
            sources=sources,
        )


def _refresh_artifact_checkpoint(
    data_root: Path,
    *,
    derived_id: str,
    version: int,
) -> None:
    """Publish a new exact run after the test supplies corrected factor rows."""
    _publish_factor_run(data_root, derived_id=derived_id, version=version)


@contextmanager
def _materialization_bundle_context():
    from ditto_application.processes.materialization.orchestrator import (
        DerivedMaterializationOrchestrator,
    )

    container = _make_test_container()
    try:
        yield MaterializationBundle(
            materialization_service=container.get(DerivedMaterializationOrchestrator),
            research_dataset_build=container.get(ResearchDatasetBuildProcess),
            research_dataset_query=container.get(ResearchDatasetQuery),
            research_dataset_export=container.get(ResearchDatasetExport),
        )
    finally:
        container.close()


def _persisted_state(root: Path) -> dict[str, str | None]:
    # SQLite -shm and empty 0-byte -wal files are transient reader sidecars,
    # not durable writes.
    # Retain non-empty -wal, databases, and all artifacts bytewise.
    return {
        str(p.relative_to(root)): sha256(p.read_bytes()).hexdigest()
        if p.is_file()
        else None
        for p in root.rglob("*")
        if not (
            p.is_file()
            and (
                p.name.endswith("-shm")
                or (p.name.endswith("-wal") and p.stat().st_size == 0)
            )
        )
    }


@contextmanager
def _build_failure(monkeypatch, failure_stage: str):
    publish = ResearchArtifactService.publish_immutable_artifact

    def fail_publish(self, relative_path, payload):
        filename = {
            "data": "data.parquet",
            "report": "build_report.json",
            "manifest": "metadata.json",
        }.get(failure_stage)
        if "/datasets/" in relative_path and relative_path.endswith(str(filename)):
            raise OSError("injected publication failure")
        return publish(self, relative_path, payload)

    execute = SQLiteClient.execute
    commit = SQLiteClient.commit
    pending_dataset = False

    def execute_with_fault(self, sql, parameters=None):
        nonlocal pending_dataset
        if "INSERT OR REPLACE INTO research_dataset_snapshot" in sql:
            pending_dataset = True
            if failure_stage == "catalog_execute":
                raise sqlite3.OperationalError("injected database lock")
        return execute(self, sql, parameters)

    def commit_with_fault(self):
        if pending_dataset:
            raise sqlite3.OperationalError("injected database commit failure")
        return commit(self)

    with monkeypatch.context() as fault:
        if failure_stage.startswith("catalog"):
            fault.setattr(SQLiteClient, "execute", execute_with_fault)
            if failure_stage == "catalog_commit":
                fault.setattr(SQLiteClient, "commit", commit_with_fault)
        else:
            fault.setattr(
                ResearchArtifactService, "publish_immutable_artifact", fail_publish
            )
        yield


@pytest.fixture
def research_state(monkeypatch, mocker, tmp_path: Path) -> Path:
    """Seed a real research catalog and isolated derived input files."""
    monkeypatch.setenv("ENVIRONMENT", "testing")
    monkeypatch.setenv("DITTO_STATE_ROOT", tmp_path.as_posix())

    seed_container = _make_test_container()
    try:
        _seed_calendar(
            seed_container,
            [date(2026, 3, 9), date(2026, 3, 10), date(2026, 3, 11)],
        )
        _seed_universe(seed_container)

        derived_catalog = seed_container.get(DerivedCatalogService)
        research_catalog = seed_container.get(ResearchCatalogService)
        _seed_derived_spec(
            derived_catalog,
            derived_id="factor.alpha",
            version=2,
        )
        _write_artifact(
            tmp_path,
            derived_id="factor.alpha",
            version=2,
            rows=[
                # Date-only availability is conservative: each row is visible to
                # samples from the next midnight, never its own trade date.
                {
                    "instrument_id": 1,
                    "trade_date": date(2026, 3, 10),
                    "value": 10.0,
                    "availability_time": date(2026, 3, 10),
                },
                {
                    "instrument_id": 1,
                    "trade_date": date(2026, 3, 11),
                    "value": 20.0,
                    "availability_time": date(2026, 3, 11),
                },
            ],
        )
        research_catalog.save_spine_spec(
            ResearchSpineSpecRecord(
                spine_id="spine.cn_stock.default",
                universe_id="universe.cn.all",
                calendar="cn_stock",
                grain="1d",
                entity_key="instrument_id",
                description=None,
                created_at="2026-03-14T12:00:00+08:00",
            )
        )
        research_catalog.save_dataset_spec(
            ResearchDatasetSpecRecord(
                dataset_id="research.alpha_flow",
                spine_id="spine.cn_stock.default",
                derived_ids=("factor.alpha",),
                join_policy="left_preserving_pit",
                known_at_policy="sample_time",
                late_arrival_policy="require_rebuild",
                description=None,
                created_at="2026-03-14T12:00:00+08:00",
            )
        )
    finally:
        seed_container.close()

    mocker.patch(
        "ditto_apps.jobs.flows.research.create_materialization_bundle",
        side_effect=_materialization_bundle_context,
    )

    return tmp_path


@pytest.mark.integration
class TestResearchDatasetBuildFlowIntegration:
    """Exercise build and read through the actual job and DI graph."""

    def test_flow_builds_snapshot_and_reads_without_writes(
        self, research_state: Path
    ) -> None:
        tmp_path = research_state
        result = _invoke_research_build_flow(
            dataset_id="research.alpha_flow",
            start="2026-03-10",
            end="2026-03-11",
        )

        assert result["summary"]["dataset_id"] == "research.alpha_flow"
        assert result["summary"]["row_count"] == 2
        assert result["summary"]["spine_row_count"] == 2
        assert result["summary"]["null_counts"] == {"factor.alpha": 1}
        snapshot_path = tmp_path / result["results"][0]["data_path"]
        report_path = snapshot_path.parent / "build_report.json"
        assert report_path.exists() is True
        report = orjson.loads(report_path.read_bytes())
        assert report["row_count"] == 2
        assert report["null_counts"] == {"factor.alpha": 1}
        assert report["resolved_versions"] == {"factor.alpha": 2}

        replay = _invoke_research_build_flow(
            dataset_id="research.alpha_flow",
            start="2026-03-10",
            end="2026-03-11",
        )
        assert replay == result

        # Queries use the saved identity, and do not modify files or directories.
        reader_container = _make_test_container()
        try:
            query = reader_container.get(ResearchDatasetQuery)
            snapshot = query.get_snapshot(result["summary"]["snapshot_id"])
            before = _persisted_state(tmp_path)
            assert query.get_snapshot(snapshot.snapshot_id) == snapshot
            assert query.load_build_report(snapshot) == report
            assert query.load_build_report(snapshot) == report
            assert _persisted_state(tmp_path) == before
        finally:
            reader_container.close()

    @pytest.mark.parametrize(
        "failure_stage",
        ["data", "report", "manifest", "catalog_execute", "catalog_commit"],
    )
    def test_failed_build_recovers_without_republishing(
        self,
        research_state: Path,
        monkeypatch,
        failure_stage: str,
    ) -> None:
        tmp_path = research_state
        result = _invoke_research_build_flow(
            dataset_id="research.alpha_flow", start="2026-03-10", end="2026-03-11"
        )
        snapshot_path = tmp_path / result["results"][0]["data_path"]
        report = orjson.loads((snapshot_path.parent / "build_report.json").read_bytes())
        container = _make_test_container()
        try:
            snapshot = container.get(ResearchDatasetQuery).get_snapshot(
                result["summary"]["snapshot_id"]
            )
        finally:
            container.close()
        # A different cutoff creates a new identity, but a failed build is invisible.
        with _build_failure(monkeypatch, failure_stage):
            with pytest.raises(
                (AppProcessError, ResearchDatasetError), match="injected"
            ) as failure:
                _invoke_research_build_flow(
                    dataset_id="research.alpha_flow",
                    start="2026-03-10",
                    end="2026-03-11",
                    explicit_cutoff="2026-03-11",
                )
        assert failure.value.details["stage"] == (
            "dataset_catalog_commit"
            if failure_stage.startswith("catalog")
            else "dataset_publication"
        )
        assert failure.value.details["recoverable"] is True
        reader_container = _make_test_container()
        try:
            catalog = reader_container.get(ResearchCatalogService)
            query = reader_container.get(ResearchDatasetQuery)
            latest = catalog.get_latest_dataset_snapshot("research.alpha_flow")
            assert latest is not None
            assert latest.snapshot_id == snapshot.snapshot_id
            assert query.load_build_report(snapshot) == report
            for directory in snapshot_path.parent.parent.iterdir():
                if directory.name != snapshot.snapshot_id:
                    with pytest.raises(DerivedNotFoundError):
                        query.get_snapshot(directory.name)
        finally:
            reader_container.close()
        frozen = {
            str(p): p.read_bytes()
            for p in snapshot_path.parent.rglob("*")
            if p.is_file()
        }
        partial = {
            str(p): p.read_bytes()
            for p in snapshot_path.parent.parent.rglob("*")
            if p.is_file()
        }
        recovered = _invoke_research_build_flow(
            dataset_id="research.alpha_flow",
            start="2026-03-10",
            end="2026-03-11",
            explicit_cutoff="2026-03-11",
        )
        assert recovered["summary"]["snapshot_id"] != snapshot.snapshot_id
        assert recovered["summary"]["null_counts"] == {"factor.alpha": 0}
        assert all(
            Path(name).read_bytes() == content for name, content in partial.items()
        )
        assert all(
            Path(name).read_bytes() == content for name, content in frozen.items()
        )
        assert (
            _invoke_research_build_flow(
                dataset_id="research.alpha_flow",
                start="2026-03-10",
                end="2026-03-11",
                explicit_cutoff="2026-03-11",
            )
            == recovered
        )
        assert len(list(snapshot_path.parent.parent.iterdir())) == 2

    def test_unverified_old_snapshot_report_is_rejected(
        self, research_state: Path
    ) -> None:
        result = _invoke_research_build_flow(
            dataset_id="research.alpha_flow", start="2026-03-10", end="2026-03-11"
        )
        container = _make_test_container()
        try:
            catalog = container.get(ResearchCatalogService)
            artifacts = container.get(ResearchArtifactService)
            query = container.get(ResearchDatasetQuery)
            saved = catalog.get_dataset_snapshot(result["summary"]["snapshot_id"])
            assert saved is not None
            old = replace(
                saved,
                snapshot_id="rds-legacy",
                manifest_hash="old-manifest",
                data_path="derived/research/datasets/research.alpha_flow/snapshots/rds-legacy/data.parquet",
            )
            artifacts.write_parquet(
                old.data_path, artifacts.read_parquet(saved.data_path)
            )
            artifacts.write_json(
                old.data_path.replace("data.parquet", "build_report.json"),
                {"row_count": 2},
            )
            catalog.save_dataset_snapshot(old)
            before = _persisted_state(research_state)
            loaded = query.get_snapshot("rds-legacy")
            assert loaded.manifest_hash == "old-manifest"
            assert loaded.data_path == old.data_path
            with pytest.raises(FileNotFoundError, match=r"metadata\.json"):
                query.load_build_report(loaded)
            assert _persisted_state(research_state) == before
        finally:
            container.close()

    def test_conflicting_published_bytes_are_not_overwritten(
        self, research_state: Path
    ) -> None:
        result = _invoke_research_build_flow(
            dataset_id="research.alpha_flow", start="2026-03-10", end="2026-03-11"
        )
        path = research_state / result["results"][0]["data_path"]
        path.write_bytes(b"conflicting-content")
        with pytest.raises(ExperimentConflictError) as failure:
            _invoke_research_build_flow(
                dataset_id="research.alpha_flow", start="2026-03-10", end="2026-03-11"
            )
        assert failure.value.details["stage"] == "dataset_publication"
        assert failure.value.details["reason_code"] == "immutable_artifact_conflict"
        assert path.read_bytes() == b"conflicting-content"

    @pytest.mark.pit
    def test_future_input_is_excluded_until_declared_cutoff(
        self, research_state: Path
    ) -> None:
        baseline = _invoke_research_build_flow(
            dataset_id="research.alpha_flow",
            start="2026-03-10",
            end="2026-03-11",
            explicit_cutoff="2026-03-11",
        )
        just_before = "2026-03-12T15:29:59.999999+08:00"
        without_sentinel = _invoke_research_build_flow(
            dataset_id="research.alpha_flow",
            start="2026-03-10",
            end="2026-03-11",
            explicit_cutoff=just_before,
        )
        source_path = (
            research_state / "derived/artifacts/series/factor.alpha/v2/2026.parquet"
        )
        # Date-only and intraday availability share the Utf8 representation while
        # keeping their distinct visibility semantics.
        source = pl.read_parquet(source_path).with_columns(
            pl.col("availability_time").cast(pl.Utf8)
        )
        pl.concat(
            [
                source,
                pl.DataFrame(
                    {
                        "instrument_id": [1],
                        "trade_date": [date(2026, 3, 11)],
                        "value": [1e9],
                        # Intraday precision: knowable at Mar 12 15:30 CST exactly.
                        "availability_time": ["2026-03-12T15:30:00+08:00"],
                    }
                ),
            ]
        ).write_parquet(source_path)
        _refresh_artifact_checkpoint(
            research_state, derived_id="factor.alpha", version=2
        )
        excluded = _invoke_research_build_flow(
            dataset_id="research.alpha_flow",
            start="2026-03-10",
            end="2026-03-11",
            explicit_cutoff="2026-03-11",
        )
        # Same visible values, but a new pinned input run has a distinct identity.
        assert pl.read_parquet(
            research_state / excluded["results"][0]["data_path"]
        ).equals(pl.read_parquet(research_state / baseline["results"][0]["data_path"]))
        assert excluded["summary"]["snapshot_id"] != baseline["summary"]["snapshot_id"]
        # One microsecond before the declared instant the sentinel is still future.
        with_sentinel_before = _invoke_research_build_flow(
            dataset_id="research.alpha_flow",
            start="2026-03-10",
            end="2026-03-11",
            explicit_cutoff=just_before,
        )
        assert (
            pl.read_parquet(
                research_state / with_sentinel_before["results"][0]["data_path"]
            ).to_dicts()
            == pl.read_parquet(
                research_state / without_sentinel["results"][0]["data_path"]
            ).to_dicts()
        )
        # Exactly visible: the just-instant cutoff consumes the sentinel.
        included = _invoke_research_build_flow(
            dataset_id="research.alpha_flow",
            start="2026-03-10",
            end="2026-03-11",
            explicit_cutoff="2026-03-12T15:30:00+08:00",
        )
        frame = pl.read_parquet(research_state / included["results"][0]["data_path"])
        assert frame["factor.alpha"].to_list() == [1e9, 1e9]
        assert any(
            sid.startswith("lake-v2:equity_daily:gen-")
            for sid in included["results"][0]["source_snapshot_ids"]
        )
        # The same instant expressed in UTC produces the same values.
        utc_equivalent = _invoke_research_build_flow(
            dataset_id="research.alpha_flow",
            start="2026-03-10",
            end="2026-03-11",
            explicit_cutoff="2026-03-12T07:30:00+00:00",
        )
        utc_frame = pl.read_parquet(
            research_state / utc_equivalent["results"][0]["data_path"]
        )
        assert utc_frame.equals(frame)

    @pytest.mark.pit
    def test_same_day_intraday_input_does_not_leak_into_midnight_sample(
        self, research_state: Path
    ) -> None:
        """A factor knowable only at 15:30 must not enter that day's 00:00 sample."""
        baseline = _invoke_research_build_flow(
            dataset_id="research.alpha_flow", start="2026-03-10", end="2026-03-11"
        )
        source_path = (
            research_state / "derived/artifacts/series/factor.alpha/v2/2026.parquet"
        )
        source = pl.read_parquet(source_path).with_columns(
            pl.col("availability_time").cast(pl.Utf8)
        )
        pl.concat(
            [
                source,
                pl.DataFrame(
                    {
                        "instrument_id": [1],
                        "trade_date": [date(2026, 3, 10)],
                        "value": [1e9],
                        "availability_time": ["2026-03-10T15:30:00+08:00"],
                    }
                ),
            ]
        ).write_parquet(source_path)
        _refresh_artifact_checkpoint(
            research_state, derived_id="factor.alpha", version=2
        )
        with_future = _invoke_research_build_flow(
            dataset_id="research.alpha_flow", start="2026-03-10", end="2026-03-11"
        )
        baseline_frame = pl.read_parquet(
            research_state / baseline["results"][0]["data_path"]
        )
        future_frame = pl.read_parquet(
            research_state / with_future["results"][0]["data_path"]
        )
        baseline_day = baseline_frame.filter(pl.col("trade_date") == date(2026, 3, 10))
        future_day = future_frame.filter(pl.col("trade_date") == date(2026, 3, 10))
        assert future_day.to_dicts() == baseline_day.to_dicts()
        assert future_day["factor.alpha"].to_list() == [None]
        # By the next midnight both rows are visible, and the date-only row wins:
        # its conservative end-of-day instant is later than the 15:30 sentinel.
        assert future_frame.filter(pl.col("trade_date") == date(2026, 3, 11))[
            "factor.alpha"
        ].to_list() == [10.0]

    @pytest.mark.parametrize("cutoff", [None, "not-a-date"])
    def test_invalid_cutoff_writes_nothing(
        self, research_state: Path, cutoff: str | None
    ) -> None:
        container = _make_test_container()
        try:
            catalog = container.get(ResearchCatalogService)
            spec = catalog.get_dataset_spec("research.alpha_flow")
            assert spec is not None
            catalog.save_dataset_spec(replace(spec, known_at_policy="explicit_cutoff"))
            process = container.get(ResearchDatasetBuildProcess)
            before = _persisted_state(research_state)
            with pytest.raises((ValueError, AppProcessError)):
                process.build(
                    dataset_id="research.alpha_flow",
                    start="2026-03-10",
                    end="2026-03-11",
                    explicit_cutoff=cutoff,
                )
            assert _persisted_state(research_state) == before
        finally:
            container.close()


@pytest.fixture
def export_snapshot(research_state: Path, request: pytest.FixtureRequest):
    """Build a real PIT snapshot backed by Lake v2 declared or undeclared source."""
    provider_source = (
        "undeclared"
        if getattr(request, "param", None) == "undeclared_source"
        else "tushare"
    )
    _publish_factor_run(
        research_state,
        derived_id="factor.alpha",
        version=2,
    )
    with closing(_make_test_container()) as container:
        sources = _seed_lake_history(
            container,
            asset_kind="stock",
            instrument_ids=(1,),
            source=provider_source,
        )
    result = _invoke_research_build_flow(
        dataset_id="research.alpha_flow",
        start="2026-03-10",
        end="2026-03-11",
        universe_sources=sources,
    )
    with closing(_make_test_container()) as container:
        snapshot = container.get(ResearchDatasetQuery).get_snapshot(
            result["summary"]["snapshot_id"]
        )
    return snapshot


@pytest.mark.integration
@pytest.mark.pit
@pytest.mark.parametrize("fmt", ["csv", "sqlite"])
def test_saved_snapshot_export_through_cli(
    export_snapshot, research_state: Path, monkeypatch, fmt: str
) -> None:
    from ditto_apps.cli.commands import research
    from typer.testing import CliRunner

    monkeypatch.setattr(
        research, "create_materialization_bundle", _materialization_bundle_context
    )
    target = f"exports/snapshot.{fmt}"
    result = CliRunner().invoke(
        research.app,
        [
            "export-dataset",
            "--snapshot-id",
            export_snapshot.snapshot_id,
            "--path",
            target,
            "--format",
            fmt,
        ],
    )
    assert result.exit_code == 0, result.output or str(result.exception)
    path = research_state / target
    receipt = orjson.loads(path.with_name(path.name + ".manifest.json").read_bytes())
    assert receipt["sha256"] == sha256(path.read_bytes()).hexdigest()
    assert receipt["source"]["snapshot_id"] == export_snapshot.snapshot_id
    assert receipt["source"]["source_snapshot_ids"] == list(
        export_snapshot.source_snapshot_ids
    )
    # The static usage declaration travels with every exported byte.
    assert receipt["source"]["usage"] == "personal_local_research_only"
    assert receipt["source"]["source_usage"] == dict.fromkeys(
        export_snapshot.source_snapshot_ids, "personal_local_research_only"
    )
    assert receipt["row_count"] == 2
    if fmt == "csv":
        values = pl.read_csv(path)["factor.alpha"].to_list()
    else:
        with sqlite3.connect(path) as connection:
            values = [
                row[0]
                for row in connection.execute(
                    'SELECT "factor.alpha" FROM "research.alpha_flow"'
                ).fetchall()
            ]
    assert values == [None, 10.0]
    first = path.read_bytes()
    # The next export still uses the saved bytes even if newer derived inputs appear.
    pl.DataFrame({"future": [999999]}).write_parquet(
        research_state / "derived/artifacts/series/factor.alpha/v2/2026.parquet"
    )
    replay = CliRunner().invoke(
        research.app,
        [
            "export-dataset",
            "--snapshot-id",
            export_snapshot.snapshot_id,
            "--path",
            target,
            "--format",
            fmt,
        ],
    )
    assert replay.exit_code == 0, replay.output or str(replay.exception)
    assert path.read_bytes() == first


@pytest.mark.integration
@pytest.mark.parametrize("export_snapshot", ["undeclared_source"], indirect=True)
def test_export_undeclared_source_writes_nothing(
    export_snapshot, research_state: Path
) -> None:
    from ditto_application.exceptions import AppQueryError

    with closing(_make_test_container()) as container:
        command = container.get(ResearchDatasetExport)
        with pytest.raises(AppQueryError, match="来源使用约束未声明") as failure:
            command.export(export_snapshot, "csv", Path("exports/denied.csv"))
        assert failure.value.details["source"] == "undeclared"
    assert not (research_state / "exports").exists()


@pytest.mark.integration
@pytest.mark.parametrize("damage", ["data", "manifest", "caller"])
def test_export_refuses_corrupt_or_forged_snapshot(
    export_snapshot, research_state: Path, damage: str
) -> None:
    from ditto_analysis.errors import ExperimentIntegrityError

    if damage == "data":
        (research_state / export_snapshot.data_path).write_bytes(b"corrupt")
    elif damage == "manifest":
        path = (research_state / export_snapshot.data_path).with_name("metadata.json")
        metadata = orjson.loads(path.read_bytes())
        metadata["source_snapshot_ids"] = []
        path.write_bytes(orjson.dumps(metadata))
    else:
        export_snapshot = replace(export_snapshot, source_snapshot_ids=())
    with closing(_make_test_container()) as container:
        with pytest.raises(ExperimentIntegrityError):
            container.get(ResearchDatasetExport).export(
                export_snapshot, "csv", Path("exports/denied.csv")
            )
    assert not (research_state / "exports").exists()


@pytest.mark.integration
@pytest.mark.parametrize("fmt", ["csv", "sqlite"])
@pytest.mark.parametrize("failure_stage", ["data", "manifest"])
def test_export_publish_failure_recovers(
    export_snapshot, research_state: Path, monkeypatch, fmt: str, failure_stage: str
) -> None:
    import os

    original = os.link
    path = research_state / "exports" / f"failed.{fmt}"
    old_path = research_state / "exports" / "old.csv"
    with closing(_make_test_container()) as container:
        command = container.get(ResearchDatasetExport)
        command.export(export_snapshot, "csv", old_path)
        old = old_path.read_bytes()

        failure_path = (
            path
            if failure_stage == "data"
            else path.with_name(path.name + ".manifest.json")
        )

        def fail_data(source, destination, **kwargs):
            if Path(destination) == failure_path:
                raise OSError("simulated disk failure")
            return original(source, destination, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(os, "link", fail_data)
            with pytest.raises(OSError, match="simulated disk failure"):
                command.export(export_snapshot, fmt, path)
        assert path.exists() == (failure_stage == "manifest")
        assert not path.with_name(path.name + ".manifest.json").exists()
        assert old_path.read_bytes() == old
        assert not list(path.parent.glob(".*.tmp"))
        receipt = command.export(export_snapshot, fmt, path)
        assert receipt["row_count"] == 2
        assert sha256(path.read_bytes()).hexdigest() == receipt["sha256"]
        before = path.read_bytes()
        assert command.export(export_snapshot, fmt, path) == receipt
        assert path.read_bytes() == before


@pytest.mark.integration
@pytest.mark.parametrize("fmt", ["csv", "sqlite"])
def test_export_target_conflict_preserves_old_file(
    export_snapshot, research_state: Path, fmt: str
) -> None:
    path = research_state / "existing.file"
    path.write_bytes(b"existing user content")
    with closing(_make_test_container()) as container:
        with pytest.raises(ExperimentConflictError):
            container.get(ResearchDatasetExport).export(export_snapshot, fmt, path)
    assert path.read_bytes() == b"existing user content"
    assert not path.with_name(path.name + ".manifest.json").exists()


@pytest.mark.integration
@pytest.mark.parametrize(
    "target", ["../escape.csv", "exports/../outside/../../escape.csv"]
)
def test_export_refuses_escaping_path(
    export_snapshot, research_state: Path, target: str
) -> None:
    from ditto_application.exceptions import AppQueryError

    with closing(_make_test_container()) as container:
        with pytest.raises(AppQueryError, match="工件目录"):
            container.get(ResearchDatasetExport).export(
                export_snapshot, "csv", Path(target)
            )
    assert not (research_state / "exports").exists()


@pytest.mark.integration
def test_export_unsupported_format_writes_nothing(
    export_snapshot, research_state: Path
) -> None:
    from ditto_application.exceptions import AppQueryError

    with closing(_make_test_container()) as container:
        with pytest.raises(AppQueryError, match="不支持的导出格式"):
            container.get(ResearchDatasetExport).export(
                export_snapshot, "xlsx", Path("exports/out.xlsx")
            )
    assert not (research_state / "exports").exists()


@pytest.mark.integration
def test_export_sqlite_transaction_failure_preserves_target(
    export_snapshot, research_state: Path, monkeypatch
) -> None:
    from ditto_analysis.storage.sqlite.research import export as export_module

    original = sqlite3.connect
    temporary_paths = []

    class FailingConnection(sqlite3.Connection):
        def executemany(self, sql, parameters):
            rows = iter(parameters)
            self.execute(sql, next(rows))
            raise sqlite3.OperationalError("simulated transaction failure")

    def failing_connect(path, *args, **kwargs):
        if Path(path).name != "dataset.sqlite":
            return original(path, *args, **kwargs)
        temporary_paths.append(Path(path))
        return original(path, factory=FailingConnection)

    target = research_state / "old.sqlite"
    target.write_bytes(b"old user database")
    with closing(_make_test_container()) as container:
        with monkeypatch.context() as patch:
            patch.setattr(export_module.sqlite3, "connect", failing_connect)
            with pytest.raises(
                sqlite3.OperationalError, match="simulated transaction failure"
            ):
                container.get(ResearchDatasetExport).export(
                    export_snapshot, "sqlite", target
                )
    assert target.read_bytes() == b"old user database"
    assert temporary_paths
    assert all(not path.exists() for path in temporary_paths)
    assert not target.with_name(target.name + ".manifest.json").exists()


def _publish_unregistered_beta_run(research_state: Path) -> str:
    """Publish factor.beta v2 bound to an undeclared Lake v2 source (etf_daily)."""
    from datetime import UTC, datetime

    from ditto_application.processes.materialization.manifest_builder import (
        build_manifest_record,
    )
    from ditto_application.processes.materialization.types import DerivedInput
    from ditto_features.expression.compiler import ExpressionCompiler
    from ditto_features.models.derived import (
        DerivedPartitionRecord,
        DerivedRunRecord,
    )

    with closing(_make_test_container()) as container:
        writer = container.get(LakePartitionWriter)
        store = container.get(StateControlStore)
        lake_market = container.get(LakeMarketReader)
        write_etf_bars(
            writer,
            pl.DataFrame(
                {
                    "instrument_id": [2000001],
                    "trade_date": [date(2026, 3, 10)],
                    "close": [1.0],
                }
            ),
        )
        etf_wm = store.get_watermark("etf_daily")
        assert etf_wm is not None
        store.record_ingestion_run(
            IngestionRunInput(
                wave=etf_wm.wave,
                dataset_key="etf_daily",
                status="success",
                source="unregistered",
                update_watermark_status="ready",
            )
        )
        unreg_ver = lake_market.version_id("etf_daily")
        beta_root = research_state / "derived/artifacts/series/factor.beta/v2"
        beta_frame = pl.read_parquet(beta_root / "2026.parquet")
        beta_spec = DerivedSpec(
            id="factor.beta",
            version=2,
            role=DerivedRole.FACTOR,
            materialization_profile=MaterializationProfile.SERIES,
            expression="market.close",
        )
        beta_manifest = build_manifest_record(
            spec=beta_spec,
            compile_identity=ExpressionCompiler().compile(beta_spec).compile_identity,
            inputs=DerivedInput(
                frame=beta_frame,
                source_snapshot_id=unreg_ver,
                source_snapshot_ids=(unreg_ver,),
                data_version_id=unreg_ver,
                data_limitations=(),
            ),
            knowledge_cutoff="2027-01-01T00:00:00+00:00",
        )
        payload = (beta_root / "2026.parquet").read_bytes()
        run_id = (
            "run-" + sha256(payload + beta_manifest.manifest_hash.encode()).hexdigest()
        )
        run_root = beta_root / "_runs" / run_id
        run_root.mkdir(parents=True, exist_ok=True)
        (run_root / "2026.parquet").write_bytes(payload)
        (run_root / "artifact_metadata.json").write_bytes(
            orjson.dumps(
                {
                    "run_id": run_id,
                    "derived_id": "factor.beta",
                    "version": 2,
                    "coverage": {"start": "2026-03-11", "end": "2026-03-11"},
                    "input_snapshots": [unreg_ver],
                    "publication": {
                        "manifest_hash": beta_manifest.manifest_hash,
                        "compatibility_manifest": beta_manifest.payload,
                    },
                }
            )
        )
        derived_catalog = container.get(DerivedCatalogService)
        now_iso = datetime.now(UTC).isoformat()
        derived_catalog.save_run(
            DerivedRunRecord(
                run_id=run_id,
                derived_id="factor.beta",
                version=2,
                mode="REPAIR",
                trigger="MANUAL",
                request_start="2026-03-11",
                request_end="2026-03-11",
                compute_start="2026-03-11",
                compute_end="2026-03-11",
                source_snapshot_id=unreg_ver,
                status="SUCCESS",
                rows_written=beta_frame.height,
                partitions_written=("2026",),
                error_message=None,
                created_at=now_iso,
                started_at=now_iso,
                finished_at=now_iso,
            )
        )
        derived_catalog.save_partitions(
            (
                DerivedPartitionRecord(
                    run_id=run_id,
                    derived_id="factor.beta",
                    version=2,
                    partition_key="2026",
                    partition_path=(run_root / "2026.parquet")
                    .relative_to(research_state)
                    .as_posix(),
                    row_count=beta_frame.height,
                    checksum=sha256(payload).hexdigest(),
                    written_at=now_iso,
                ),
            )
        )
    return unreg_ver


@pytest.mark.integration
def test_export_requires_frozen_source_evidence_for_every_input(
    export_snapshot, research_state: Path
) -> None:
    from ditto_application.exceptions import AppQueryError

    with closing(_make_test_container()) as container:
        _seed_derived_spec(
            container.get(DerivedCatalogService), derived_id="factor.beta", version=2
        )
        catalog = container.get(ResearchCatalogService)
        spec = catalog.get_dataset_spec("research.alpha_flow")
        assert spec is not None
        catalog.save_dataset_spec(
            replace(spec, derived_ids=("factor.alpha", "factor.beta"))
        )
    _write_artifact(
        research_state,
        derived_id="factor.beta",
        version=2,
        rows=[
            {
                "instrument_id": 1,
                "trade_date": date(2026, 3, 11),
                "value": 30.0,
                # Visible to the Mar 11 sample only from the end of Mar 10.
                "availability_time": date(2026, 3, 10),
            }
        ],
    )
    # Publish factor.beta bound to an undeclared Lake v2 source (etf_daily) so
    # export refuses it even after a later rebuild switches beta to tushare.
    unreg_ver = _publish_unregistered_beta_run(research_state)
    result = _invoke_research_build_flow(
        dataset_id="research.alpha_flow", start="2026-03-10", end="2026-03-11"
    )
    with closing(_make_test_container()) as container:
        snapshot = container.get(ResearchDatasetQuery).get_snapshot(
            result["summary"]["snapshot_id"]
        )
        assert unreg_ver in snapshot.source_snapshot_ids
        command = container.get(ResearchDatasetExport)
        with pytest.raises(AppQueryError, match="来源"):
            command.export(snapshot, "csv", Path("exports/incomplete.csv"))
        assert not (research_state / "exports").exists()
        # Updating upstream factor.beta to declared tushare cannot
        # retroactively authorize old snapshot.
        _publish_factor_run(
            research_state,
            derived_id="factor.beta",
            version=2,
        )
        with pytest.raises(AppQueryError, match="来源"):
            command.export(snapshot, "csv", Path("exports/incomplete.csv"))
    rebuilt = _invoke_research_build_flow(
        dataset_id="research.alpha_flow", start="2026-03-10", end="2026-03-11"
    )
    with closing(_make_test_container()) as container:
        complete = container.get(ResearchDatasetQuery).get_snapshot(
            rebuilt["summary"]["snapshot_id"]
        )
        receipt = container.get(ResearchDatasetExport).export(
            complete, "csv", Path("exports/complete.csv")
        )
        assert receipt["row_count"] == 2
        assert complete.snapshot_id != snapshot.snapshot_id
    assert pl.read_csv(research_state / "exports/complete.csv")[
        "factor.beta"
    ].to_list() == [None, 30.0]


@pytest.mark.integration
@pytest.mark.parametrize("old_sources", [[], ["unlicensed-old-source"]])
def test_export_ignores_unreferenced_old_run_metadata(
    export_snapshot, research_state: Path, old_sources
) -> None:
    import os

    old = research_state / "derived/artifacts/series/factor.alpha/v2/_runs/older"
    old.mkdir()
    metadata = old / "artifact_metadata.json"
    metadata.write_bytes(orjson.dumps({"input_snapshots": old_sources}))
    os.utime(metadata, ns=(0, 1))
    result = _invoke_research_build_flow(
        dataset_id="research.alpha_flow", start="2026-03-10", end="2026-03-11"
    )
    with closing(_make_test_container()) as container:
        snapshot = container.get(ResearchDatasetQuery).get_snapshot(
            result["summary"]["snapshot_id"]
        )
        assert snapshot.source_snapshot_ids == export_snapshot.source_snapshot_ids
        assert snapshot.snapshot_id == export_snapshot.snapshot_id
        receipt = container.get(ResearchDatasetExport).export(
            snapshot, "csv", Path("exports/incremental.csv")
        )
        assert receipt["row_count"] == 2


@pytest.mark.integration
@pytest.mark.pit
@pytest.mark.parametrize("asset_kind", ["stock", "etf"])
def test_historical_spine_retains_delisted_rows_and_replays_exact_sources(
    research_state, asset_kind
):
    with closing(_make_test_container()) as container:
        sources = _seed_lake_history(
            container,
            asset_kind=asset_kind,
            instrument_ids=(1, 2),
            delist_dates={1: None, 2: date(2026, 3, 11)},
        )
    result = _invoke_research_build_flow(
        dataset_id="research.alpha_flow",
        start="2026-03-10",
        end="2026-03-11",
        universe_sources=sources,
    )
    frame = pl.read_parquet(research_state / result["results"][0]["data_path"])
    assert frame.select("instrument_id", "trade_date", "investable").rows() == [
        (1, date(2026, 3, 10), True),
        (1, date(2026, 3, 11), True),
        (2, date(2026, 3, 10), True),
        (2, date(2026, 3, 11), False),
    ]
    assert frame["universe_exclusion_reasons"].to_list() == ["", "", "", "DELISTED"]
    replay = _invoke_research_build_flow(
        dataset_id="research.alpha_flow",
        start="2026-03-10",
        end="2026-03-11",
        universe_sources=sources,
    )
    assert replay == result
    assert set(sources.snapshot_ids).issubset(
        result["results"][0]["source_snapshot_ids"]
    )


@pytest.mark.integration
@pytest.mark.pit
def test_sample_time_spine_resolves_day_visible_snapshots(research_state):
    """Each trade date uses only bars visible at its own PRE_OPEN QueryClock."""
    with closing(_make_test_container()) as container:
        # 2026-03-09: not suspended (visible at PRE_OPEN(2026-03-10))
        # 2026-03-10: suspended (invisible at PRE_OPEN(2026-03-10),
        # visible at PRE_OPEN(2026-03-11))
        sources = _seed_lake_history(
            container,
            asset_kind="stock",
            instrument_ids=(1,),
            suspended_by_day={
                (1, date(2026, 3, 9)): False,
                (1, date(2026, 3, 10)): True,
                (1, date(2026, 3, 11)): True,
            },
        )
    result = _invoke_research_build_flow(
        dataset_id="research.alpha_flow",
        start="2026-03-10",
        end="2026-03-11",
        universe_sources=sources,
    )
    frame = pl.read_parquet(research_state / result["results"][0]["data_path"])
    assert frame.select("instrument_id", "trade_date", "investable").rows() == [
        (1, date(2026, 3, 10), True),
        (1, date(2026, 3, 11), False),
    ]
    assert frame["universe_exclusion_reasons"].to_list() == ["", "SUSPENDED"]
    replay = _invoke_research_build_flow(
        dataset_id="research.alpha_flow",
        start="2026-03-10",
        end="2026-03-11",
        universe_sources=sources,
    )
    assert replay == result
    with closing(_make_test_container()) as container:
        query = container.get(ResearchDatasetQuery)
        snapshot_id = result["summary"]["snapshot_id"]
        snapshot = query.get_snapshot(snapshot_id)
        universe = next(
            item
            for item in snapshot.resolved_inputs
            if item.get("input_kind") == "universe"
        )
        _fail_lake_dataset(container, str(universe["data_version_id"]))
        with pytest.raises(AppQueryError, match="失败状态"):
            query.get_snapshot(snapshot_id)


def test_saved_research_input_keeps_fixed_run_and_rejects_revocation(research_state):
    result = _invoke_research_build_flow(
        dataset_id="research.alpha_flow", start="2026-03-10", end="2026-03-11"
    )
    with closing(_make_test_container()) as container:
        query = container.get(ResearchDatasetQuery)
        snapshot = query.get_snapshot(result["summary"]["snapshot_id"])
        item = snapshot.resolved_inputs[0]
        assert item["run_id"]
        assert item["data_limitations"] == []
        assert item["data_version_id"]
        _fail_lake_dataset(container, str(item["data_version_id"]))
        with pytest.raises(AppQueryError, match="失败状态"):
            query.get_snapshot(snapshot.snapshot_id)
        with pytest.raises(AppQueryError, match="失败状态"):
            container.get(ResearchDatasetExport).export(
                snapshot, "csv", Path("exports/withdrawn.csv")
            )
    assert not (research_state / "exports").exists()


@pytest.mark.parametrize(
    "stage", ["dataset_publication", "dataset_catalog_commit", "export_serialization"]
)
def test_research_revocation_before_completion_is_rejected(
    export_snapshot, research_state, monkeypatch, stage
):
    with closing(_make_test_container()) as container:
        identity = str(export_snapshot.resolved_inputs[0]["data_version_id"])
        artifacts = container.get(ResearchArtifactService)
        if stage == "export_serialization":
            serialize = artifacts._sqlite_export
            assert serialize is not None

            def revoke_during_serialization(frame, table):
                payload = serialize(frame, table)
                _fail_lake_dataset(container, identity)
                return payload

            monkeypatch.setattr(
                artifacts, "_sqlite_export", revoke_during_serialization
            )
            with pytest.raises(AppQueryError, match="失败状态"):
                container.get(ResearchDatasetExport).export(
                    export_snapshot, "sqlite", Path("exports/revoked.sqlite")
                )
            assert not (research_state / "exports").exists()
        else:
            catalog = container.get(ResearchCatalogService)
            if stage == "dataset_publication":
                publish = artifacts.publish_research_snapshot

                def revoke_after_files(**kwargs):
                    result = publish(**kwargs)
                    if kwargs["prefix"] == "rds":
                        _fail_lake_dataset(container, identity)
                    return result

                monkeypatch.setattr(
                    artifacts, "publish_research_snapshot", revoke_after_files
                )
            else:
                execute = catalog._catalog_writer.execute_dataset_snapshot

                def revoke_after_insert(record):
                    execute(record)
                    _fail_lake_dataset(container, identity)

                monkeypatch.setattr(
                    catalog._catalog_writer,
                    "execute_dataset_snapshot",
                    revoke_after_insert,
                )
            before = catalog.get_latest_dataset_snapshot(export_snapshot.dataset_id)
            lake_ver = container.get(LakeMarketReader).version_id("equity_daily")
            with pytest.raises(AppQueryError, match="失败状态"):
                container.get(ResearchDatasetBuildProcess).build(
                    dataset_id=export_snapshot.dataset_id,
                    start="2026-03-10",
                    end="2026-03-11",
                    explicit_cutoff="2026-03-11",
                    universe_sources=HistoricalUniverseSources(
                        universe_id="universe.cn.all",
                        asset_kind="stock",
                        master_snapshot_ids=(lake_ver,),
                        status_snapshot_ids=(lake_ver,),
                    ),
                )
            assert (
                catalog.get_latest_dataset_snapshot(export_snapshot.dataset_id)
                == before
            )


def test_research_report_tampering_is_rejected(export_snapshot, research_state):
    from ditto_analysis.errors import ExperimentIntegrityError

    path = research_state / export_snapshot.data_path
    report_path = path.with_name("build_report.json")
    report = orjson.loads(report_path.read_bytes())
    report["resolved_inputs"][0]["data_limitations"] = ["tampered"]
    report_path.write_bytes(orjson.dumps(report))
    with closing(_make_test_container()) as container:
        with pytest.raises(ExperimentIntegrityError, match="report"):
            container.get(ResearchDatasetQuery).load_build_report(export_snapshot)


def test_research_uses_published_calendar_after_live_calendar_changes(research_state):
    first = _invoke_research_build_flow(
        dataset_id="research.alpha_flow", start="2026-03-10", end="2026-03-11"
    )
    with closing(_make_test_container()) as container:
        store = container.get(StateControlStore)
        store.upsert_trading_calendar("SSE", [(date(2026, 3, 11), False)])
        # Previously saved 2-day snapshot remains immutable and verifiable
        # even after calendar edit.
        saved = container.get(ResearchDatasetQuery).get_snapshot(
            first["summary"]["snapshot_id"]
        )
        assert saved.row_count == 2
    second = _invoke_research_build_flow(
        dataset_id="research.alpha_flow", start="2026-03-10", end="2026-03-11"
    )
    assert second["summary"]["row_count"] == 1
    assert second["summary"]["snapshot_id"] != first["summary"]["snapshot_id"]


def test_research_build_does_not_mix_a_new_factor_run_during_spine_read(
    research_state, monkeypatch
):
    with closing(_make_test_container()) as container:
        reader = container.get(DerivedArtifactReader)
        original = reader.read_publication("factor.alpha", 2)
        artifacts = container.get(ResearchArtifactService)
        read = artifacts.read_parquet
        changed = False

        def publish_after_spine_read(path):
            nonlocal changed
            frame = read(path)
            if not changed:
                changed = True
                staging = (
                    research_state
                    / "derived/artifacts/series/factor.alpha/v2/2026.parquet"
                )
                pl.read_parquet(staging).with_columns(
                    (pl.col("value") + 100).alias("value")
                ).write_parquet(staging)
                _publish_factor_run(
                    research_state, derived_id="factor.alpha", version=2
                )
            return frame

        monkeypatch.setattr(artifacts, "read_parquet", publish_after_spine_read)
        lake_ver = container.get(LakeMarketReader).version_id("equity_daily")
        snapshot = container.get(ResearchDatasetBuildProcess).build(
            dataset_id="research.alpha_flow",
            start="2026-03-10",
            end="2026-03-11",
            universe_sources=HistoricalUniverseSources(
                universe_id="universe.cn.all",
                asset_kind="stock",
                master_snapshot_ids=(lake_ver,),
                status_snapshot_ids=(lake_ver,),
            ),
        )
        assert snapshot.resolved_inputs[0]["run_id"] == original.run_id
        assert (
            snapshot.resolved_inputs[0]["data_version_id"]
            == original.manifest["data_version_id"]
        )
        assert artifacts.read_verified_snapshot(snapshot)["factor.alpha"].to_list() == [
            None,
            10.0,
        ]
        assert reader.read_publication("factor.alpha", 2).run_id != original.run_id


def test_research_rejects_incomplete_published_calendar(research_state):
    with closing(_make_test_container()) as container:
        store = container.get(StateControlStore)
        store.upsert_trading_calendar(
            "SSE", [(date(2026, 3, 10), False), (date(2026, 3, 11), False)]
        )
    with pytest.raises(AppProcessError, match="HISTORY_CALENDAR_EMPTY"):
        _invoke_research_build_flow(
            dataset_id="research.alpha_flow", start="2026-03-10", end="2026-03-11"
        )


def test_export_revoked_after_data_write_has_no_completion_marker(
    export_snapshot, research_state, monkeypatch
):
    with closing(_make_test_container()) as container:
        artifacts = container.get(ResearchArtifactService)
        publish = artifacts.publish_immutable_artifact

        def revoke_after_data(path, payload):
            result = publish(path, payload)
            if path == "exports/interrupted.csv":
                _fail_lake_dataset(
                    container,
                    str(export_snapshot.resolved_inputs[0]["data_version_id"]),
                )
            return result

        monkeypatch.setattr(artifacts, "publish_immutable_artifact", revoke_after_data)
        with pytest.raises(AppQueryError, match="失败状态"):
            container.get(ResearchDatasetExport).export(
                export_snapshot, "csv", Path("exports/interrupted.csv")
            )
    assert not (research_state / "exports/interrupted.csv.manifest.json").exists()
