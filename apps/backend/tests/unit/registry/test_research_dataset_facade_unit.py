"""Tests for research dataset snapshot building."""

from __future__ import annotations

from dataclasses import asdict
from datetime import date, datetime
from pathlib import Path
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import polars as pl
from apps.backend.tests.fixtures.research_factor_publication import publish_factor_run
from dishka import Container, Provider, Scope, make_container, provide
from ditto_analysis.research.catalog_service import ResearchCatalogService
from ditto_analysis.research.domain import (
    ResearchDatasetSpecRecord,
    ResearchSpineSpecRecord,
)
from ditto_application.processes.research_dataset import ResearchDatasetBuildProcess
from ditto_application.queries.historical_universe import HistoricalUniverseSources
from ditto_application.queries.research import ResearchDatasetQuery
from ditto_apps.registry.infra.config import ConfigProvider
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.sources.exchange_transformers import ExchangeTransformers
from ditto_data.sources.source import DataSources
from ditto_data.state.control_store import InstrumentMasterRow, StateControlStore
from ditto_features.derived_types import (
    DerivedRole,
    DerivedSpec,
    MaterializationProfile,
)
from ditto_features.materialization.models import DerivedVersionStatus
from ditto_features.models.derived import (
    DerivedSpecRecord,
    DerivedVersionRecord,
)
from ditto_features.services import DerivedCatalogService
from ditto_features.services.derived.artifact_reader import DerivedArtifactReader


def _lake_sources() -> HistoricalUniverseSources:
    return HistoricalUniverseSources(
        universe_id="universe.cn.all",
        asset_kind="stock",
    )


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


def _make_container(*, monkeypatch, tmp_path: Path):
    from ditto_apps.registry.container import _get_base_providers

    monkeypatch.setenv("ENVIRONMENT", "testing")
    monkeypatch.setenv("DITTO_STATE_ROOT", tmp_path.as_posix())
    monkeypatch.setenv(
        "SQLITE_PATH",
        (tmp_path / "metadata" / "metadata.sqlite").as_posix(),
    )
    return make_container(ConfigProvider(), _sources_provider(), *_get_base_providers())


def _seed_calendar(control_store: StateControlStore, dates: list[date]) -> None:
    control_store.upsert_trading_calendar("SSE", [(d, True) for d in dates])


def _seed_universe(
    control_store: StateControlStore,
    writer: LakePartitionWriter,
    dates: list[date],
) -> None:
    from datetime import timedelta

    control_store.upsert_instruments(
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
                delist_date=None,
                is_active=True,
            )
        ]
    )
    bar_dates = [dates[0] - timedelta(days=1), *dates]
    bars = pl.DataFrame(
        {
            "instrument_id": [1] * len(bar_dates),
            "ts_code": ["000001.SZ"] * len(bar_dates),
            "trade_date": bar_dates,
            "open": [10.0] * len(bar_dates),
            "high": [10.5] * len(bar_dates),
            "low": [9.8] * len(bar_dates),
            "close": [10.2] * len(bar_dates),
            "pre_close": [10.0] * len(bar_dates),
            "volume": [100_000.0] * len(bar_dates),
            "amount": [1_020_000.0] * len(bar_dates),
            "adj_factor": [1.0] * len(bar_dates),
            "up_limit": [11.0] * len(bar_dates),
            "down_limit": [9.0] * len(bar_dates),
            "limit_rule": ["main_10pct"] * len(bar_dates),
            "board": ["main"] * len(bar_dates),
            "is_suspended": [False] * len(bar_dates),
            "is_st": [False] * len(bar_dates),
            "is_limit_up": [False] * len(bar_dates),
            "is_limit_down": [False] * len(bar_dates),
            "is_one_word_limit": [False] * len(bar_dates),
            "adj_status": ["normal"] * len(bar_dates),
            "source": ["test"] * len(bar_dates),
        }
    )
    writer.write_partition("equity_daily", bars, partition_key=str(dates[0].year))


def _seed_derived_spec(
    catalog_service: DerivedCatalogService,
    *,
    derived_id: str,
    version: int,
    is_online: bool,
    is_primary: bool,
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
            # #418 读侧门禁：非 primary 的旧版本仍是 published（publish_version
            # 降级 primary 时不改状态）；materialized 中间态不可读。
            status=DerivedVersionStatus.PUBLISHED,
            engine_version="expr-v1",
            is_online=is_online,
            is_primary=is_primary,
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
    input_snapshots: tuple[str, ...] = (),
    container: Container,
) -> str:
    version_root = data_root / f"derived/artifacts/series/{derived_id}/v{version}"
    version_root.mkdir(parents=True, exist_ok=True)
    pl.DataFrame(rows).write_parquet(version_root / "2026.parquet")
    return publish_factor_run(
        container,
        data_root,
        derived_id=derived_id,
        version=version,
        sources=input_snapshots or ("test-source",),
    )


class TestResearchDatasetBuildProcess:
    """Tests for ResearchDatasetBuildProcess."""

    def test_build_creates_snapshot_with_left_preserving_pit_join(
        self,
        monkeypatch,
        tmp_path: Path,
    ) -> None:
        """Research build should freeze primary versions and preserve left rows."""
        container = _make_container(monkeypatch=monkeypatch, tmp_path=tmp_path)

        try:
            control_store = container.get(StateControlStore)
            writer = container.get(LakePartitionWriter)
            dates = [date(2026, 3, 10), date(2026, 3, 11)]
            _seed_calendar(control_store, dates)
            _seed_universe(control_store, writer, dates)

            derived_catalog = container.get(DerivedCatalogService)
            research_catalog = container.get(ResearchCatalogService)
            facade = container.get(ResearchDatasetBuildProcess)

            _seed_derived_spec(
                derived_catalog,
                derived_id="factor.alpha",
                version=2,
                is_online=True,
                is_primary=True,
            )
            _seed_derived_spec(
                derived_catalog,
                derived_id="factor.beta",
                version=1,
                is_online=True,
                is_primary=True,
            )
            _write_artifact(
                tmp_path,
                derived_id="factor.alpha",
                version=2,
                rows=[
                    {
                        "instrument_id": 1,
                        "trade_date": date(2026, 3, 10),
                        "value": 10.0,
                        "availability_time": date(2026, 3, 11),
                    },
                    {
                        "instrument_id": 1,
                        "trade_date": date(2026, 3, 11),
                        "value": 20.0,
                        "availability_time": date(2026, 3, 11),
                    },
                ],
                container=container,
            )
            _write_artifact(
                tmp_path,
                derived_id="factor.beta",
                version=1,
                rows=[
                    {
                        "instrument_id": 1,
                        "trade_date": date(2026, 3, 10),
                        "value": 100.0,
                    },
                    {
                        "instrument_id": 1,
                        "trade_date": date(2026, 3, 11),
                        "value": 200.0,
                    },
                ],
                container=container,
            )
            _seed_universe(control_store, writer, dates)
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
                    dataset_id="research.alpha_beta",
                    spine_id="spine.cn_stock.default",
                    derived_ids=("factor.alpha", "factor.beta"),
                    join_policy="left_preserving_pit",
                    known_at_policy="sample_time",
                    late_arrival_policy="require_rebuild",
                    description=None,
                    created_at="2026-03-14T12:00:00+08:00",
                )
            )

            sources = _lake_sources()
            snapshot = facade.build(
                universe_sources=sources,
                dataset_id="research.alpha_beta",
                start="2026-03-10",
                end="2026-03-11",
            )

            snapshot_record = research_catalog.get_dataset_snapshot(
                snapshot.snapshot_id
            )
            assert snapshot_record is not None
            assert snapshot.dataset_spec_version == 1
            assert snapshot.builder_version == "canonical-research-v4"
            assert snapshot_record.resolved_versions == {
                "factor.alpha": 2,
                "factor.beta": 1,
            }
            assert snapshot_record.dataset_spec_version == 1
            reader = container.get(DerivedArtifactReader)
            for item in snapshot_record.resolved_inputs[:-1]:
                run = reader.read_publication(
                    str(item["derived_id"]), int(str(item["version"]))
                )
                assert item["run_id"] == run.run_id
                assert item["manifest_hash"] == run.manifest["manifest_hash"]
                assert item["data_version_id"] == run.manifest["data_version_id"]
                assert item["source_snapshot_ids"] == [run.manifest["data_version_id"]]
            assert snapshot_record.manifest_hash

            frame = pl.read_parquet(tmp_path / snapshot.data_path)
            shanghai = ZoneInfo("Asia/Shanghai")
            assert frame.to_dicts() == [
                {
                    "instrument_id": 1,
                    "trade_date": date(2026, 3, 10),
                    "investable": True,
                    "universe_exclusion_reasons": "",
                    "known_at": datetime(2026, 3, 10, tzinfo=shanghai),
                    # Both alpha rows declare Mar 11 availability: invisible to
                    # every sample in this build at date precision.
                    "factor.alpha": None,
                    # No declared availability: trade_date applies conservatively,
                    # so the Mar 10 row is first visible to the Mar 11 sample.
                    "factor.beta": None,
                },
                {
                    "instrument_id": 1,
                    "trade_date": date(2026, 3, 11),
                    "investable": True,
                    "universe_exclusion_reasons": "",
                    "known_at": datetime(2026, 3, 11, tzinfo=shanghai),
                    "factor.alpha": None,
                    "factor.beta": 100.0,
                },
            ]
        finally:
            container.close()

    def test_build_respects_explicit_version_overrides(
        self,
        monkeypatch,
        tmp_path: Path,
    ) -> None:
        """Build requests should be able to freeze non-primary explicit versions."""
        container = _make_container(monkeypatch=monkeypatch, tmp_path=tmp_path)

        try:
            control_store = container.get(StateControlStore)
            writer = container.get(LakePartitionWriter)
            dates = [date(2026, 3, 11)]
            _seed_calendar(control_store, dates)
            _seed_universe(control_store, writer, dates)

            derived_catalog = container.get(DerivedCatalogService)
            research_catalog = container.get(ResearchCatalogService)
            facade = container.get(ResearchDatasetBuildProcess)

            _seed_derived_spec(
                derived_catalog,
                derived_id="factor.alpha",
                version=2,
                is_online=True,
                is_primary=True,
            )
            _seed_derived_spec(
                derived_catalog,
                derived_id="factor.alpha",
                version=3,
                is_online=False,
                is_primary=False,
            )
            _write_artifact(
                tmp_path,
                derived_id="factor.alpha",
                version=2,
                rows=[
                    {
                        "instrument_id": 1,
                        "trade_date": date(2026, 3, 11),
                        "value": 20.0,
                    },
                ],
                container=container,
            )
            _write_artifact(
                tmp_path,
                derived_id="factor.alpha",
                version=3,
                rows=[
                    {
                        "instrument_id": 1,
                        "trade_date": date(2026, 3, 11),
                        "value": 30.0,
                    },
                ],
                container=container,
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
                    dataset_id="research.alpha_override",
                    spine_id="spine.cn_stock.default",
                    derived_ids=("factor.alpha",),
                    join_policy="left_preserving_pit",
                    known_at_policy="sample_time",
                    late_arrival_policy="require_rebuild",
                    description=None,
                    created_at="2026-03-14T12:00:00+08:00",
                )
            )

            sources = _lake_sources()
            snapshot = facade.build(
                universe_sources=sources,
                dataset_id="research.alpha_override",
                start="2026-03-11",
                end="2026-03-11",
                version_overrides={"factor.alpha": 3},
                # The Mar 11 row is date-only evidence: it becomes visible at the
                # end of its day, so the cutoff must observe from Mar 12 midnight.
                explicit_cutoff="2026-03-12",
            )

            record = research_catalog.get_dataset_snapshot(snapshot.snapshot_id)
            assert record is not None
            assert record.known_at_policy == "explicit_cutoff"
            assert record.effective_cutoff == "2026-03-12"
            assert record.resolved_versions == {"factor.alpha": 3}
            assert snapshot.effective_cutoff == "2026-03-12"

            frame = pl.read_parquet(tmp_path / snapshot.data_path)
            assert frame["factor.alpha"].to_list() == [30.0]
            assert frame["known_at"].to_list() == [
                datetime(2026, 3, 12, tzinfo=ZoneInfo("Asia/Shanghai"))
            ]
        finally:
            container.close()

    def test_build_persists_effective_cutoff_and_source_snapshot_ids(
        self,
        monkeypatch,
        tmp_path: Path,
    ) -> None:
        """Builds should freeze effective cutoff and aggregated source snapshots."""
        container = _make_container(monkeypatch=monkeypatch, tmp_path=tmp_path)

        try:
            control_store = container.get(StateControlStore)
            writer = container.get(LakePartitionWriter)
            dates = [date(2026, 3, 11)]
            _seed_calendar(control_store, dates)
            _seed_universe(control_store, writer, dates)

            derived_catalog = container.get(DerivedCatalogService)
            research_catalog = container.get(ResearchCatalogService)
            facade = container.get(ResearchDatasetBuildProcess)

            _seed_derived_spec(
                derived_catalog,
                derived_id="factor.alpha",
                version=2,
                is_online=True,
                is_primary=True,
            )
            _seed_derived_spec(
                derived_catalog,
                derived_id="factor.beta",
                version=1,
                is_online=True,
                is_primary=True,
            )
            alpha_ver = _write_artifact(
                tmp_path,
                derived_id="factor.alpha",
                version=2,
                rows=[
                    {
                        "instrument_id": 1,
                        "trade_date": date(2026, 3, 11),
                        "value": 20.0,
                    },
                ],
                input_snapshots=("market:20260311-001",),
                container=container,
            )
            beta_ver = _write_artifact(
                tmp_path,
                derived_id="factor.beta",
                version=1,
                rows=[
                    {
                        "instrument_id": 1,
                        "trade_date": date(2026, 3, 11),
                        "value": 200.0,
                    },
                ],
                input_snapshots=("market:20260310-001", "market:20260311-001"),
                container=container,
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
                    dataset_id="research.alpha_beta_cutoff",
                    spine_id="spine.cn_stock.default",
                    derived_ids=("factor.alpha", "factor.beta"),
                    join_policy="left_preserving_pit",
                    known_at_policy="sample_time",
                    late_arrival_policy="require_rebuild",
                    description=None,
                    created_at="2026-03-14T12:00:00+08:00",
                )
            )

            sources = _lake_sources()
            snapshot = facade.build(
                universe_sources=sources,
                dataset_id="research.alpha_beta_cutoff",
                start="2026-03-11",
                end="2026-03-11",
                explicit_cutoff="2026-03-11",
            )

            record = research_catalog.get_dataset_snapshot(snapshot.snapshot_id)
            assert record is not None
            assert record.effective_cutoff == "2026-03-11"
            assert set(record.source_snapshot_ids) == set(sources.snapshot_ids) | {
                alpha_ver,
                beta_ver,
            }
            assert set(snapshot.source_snapshot_ids) == set(sources.snapshot_ids) | {
                alpha_ver,
                beta_ver,
            }
        finally:
            container.close()

    def test_build_writes_and_loads_build_report(
        self,
        monkeypatch,
        tmp_path: Path,
    ) -> None:
        """Build should persist a reusable build report next to the snapshot."""
        container = _make_container(monkeypatch=monkeypatch, tmp_path=tmp_path)

        try:
            control_store = container.get(StateControlStore)
            writer = container.get(LakePartitionWriter)
            dates = [date(2026, 3, 10), date(2026, 3, 11)]
            _seed_calendar(control_store, dates)
            _seed_universe(control_store, writer, dates)

            derived_catalog = container.get(DerivedCatalogService)
            research_catalog = container.get(ResearchCatalogService)
            facade = container.get(ResearchDatasetBuildProcess)

            _seed_derived_spec(
                derived_catalog,
                derived_id="factor.alpha",
                version=2,
                is_online=True,
                is_primary=True,
            )
            report_ver = _write_artifact(
                tmp_path,
                derived_id="factor.alpha",
                version=2,
                rows=[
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
                input_snapshots=("market:20260311-001",),
                container=container,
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
                    dataset_id="research.alpha_report",
                    spine_id="spine.cn_stock.default",
                    derived_ids=("factor.alpha",),
                    join_policy="left_preserving_pit",
                    known_at_policy="sample_time",
                    late_arrival_policy="require_rebuild",
                    description=None,
                    created_at="2026-03-14T12:00:00+08:00",
                )
            )

            sources = _lake_sources()
            snapshot = facade.build(
                universe_sources=sources,
                dataset_id="research.alpha_report",
                start="2026-03-10",
                end="2026-03-11",
            )

            report = container.get(ResearchDatasetQuery).load_build_report(snapshot)

            assert report == {
                "row_count": 2,
                "spine_row_count": 2,
                "null_counts": {"factor.alpha": 1},
                "resolved_inputs": list(snapshot.resolved_inputs),
                "resolved_versions": {"factor.alpha": 2},
                "known_at_policy": "sample_time",
                "effective_cutoff": None,
                "source_snapshot_ids": sorted([report_ver, *sources.snapshot_ids]),
                "builder_version": "canonical-research-v4",
            }
            report_path = tmp_path / snapshot.data_path
            assert report_path.parent.joinpath("build_report.json").exists() is True
        finally:
            container.close()
