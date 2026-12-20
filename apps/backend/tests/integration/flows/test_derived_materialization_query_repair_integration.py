"""Integration tests for the derived materialize -> query -> rerun chain (Lake v2)."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import asdict
from datetime import date
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import polars as pl
import pytest
from dishka import Provider, Scope, make_container, provide
from ditto_application.exceptions import AppQueryError
from ditto_application.processes.materialization.orchestrator import (
    DerivedMaterializationOrchestrator,
)
from ditto_application.processes.research_dataset import ResearchDatasetBuildProcess
from ditto_application.queries.research import ResearchDatasetQuery
from ditto_apps.registry.contexts.bundle import MaterializationBundle
from ditto_apps.registry.infra.config import ConfigProvider
from ditto_data.catalog.lake_catalog_store import (
    IngestionRunInput,
    LakeCatalogStore,
)
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.reference.store import ReferenceStore
from ditto_data.services.lake_market import LakeMarketReader
from ditto_data.sources.exchange_transformers import ExchangeTransformers
from ditto_data.sources.source import DataSources
from ditto_features.derived_types import (
    DerivedRole,
    DerivedSpec,
    MaterializationProfile,
)
from ditto_features.materialization.models import DerivedVersionStatus
from ditto_features.models.derived import DerivedSpecRecord, DerivedVersionRecord
from ditto_features.services import (
    DerivedCatalogService,
    DerivedQueryService,
    DerivedSeriesQuery,
)
from packages.application.tests.lake_v2_test_support import (
    seed_instruments,
    seed_weekday_calendar,
    write_equity_bars,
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


@contextmanager
def _materialization_bundle_context():
    container = _make_test_container()
    try:
        yield MaterializationBundle(
            materialization_service=container.get(DerivedMaterializationOrchestrator),
            research_dataset_build=container.get(ResearchDatasetBuildProcess),
            research_dataset_query=container.get(ResearchDatasetQuery),
        )
    finally:
        container.close()


def _run_daily_materialization(
    *,
    trade_date: str,
    mode: str = "incremental",
    derived_ids: list[str] | None = None,
    data_version_id: str | None = None,
) -> dict[str, Any]:
    with _materialization_bundle_context() as bundle:
        results = bundle.materialization_service.materialize_daily(
            trade_date=trade_date,
            mode=mode,
            derived_ids=derived_ids,
            data_version_id=data_version_id,
        )
    return {
        "trade_date": trade_date,
        "results": [asdict(item) for item in results],
        "summary": {
            "trade_date": trade_date,
            "materialized_count": len(results),
        },
    }


def _publish_lake_market(container, *, close_values: list[float]) -> str:
    store = container.get(ReferenceStore)
    writer = container.get(LakePartitionWriter)
    lake_market = container.get(LakeMarketReader)
    seed_weekday_calendar(store, date(2026, 3, 1), date(2026, 3, 31))
    seed_instruments(store, [1], asset_class="stock", ts_codes={1: "000001.SZ"})
    trade_dates = [date(2026, 3, 10), date(2026, 3, 11)]
    bars = pl.DataFrame(
        {
            "instrument_id": [1, 1],
            "trade_date": trade_dates,
            "open": close_values,
            "high": close_values,
            "low": close_values,
            "close": close_values,
            "pre_close": close_values,
            "volume": [100.0, 110.0],
            "amount": [1_000.0, 1_100.0],
        }
    )
    write_equity_bars(writer, bars)
    return lake_market.version_id("eq_bars_daily")


def _seed_series_spec(
    catalog_service: DerivedCatalogService,
    *,
    derived_id: str,
    version: int,
    expression: str,
) -> None:
    spec = DerivedSpec(
        id=derived_id,
        version=version,
        role=DerivedRole.FACTOR,
        materialization_profile=MaterializationProfile.SERIES,
        expression=expression,
        universe_id="equities",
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


@pytest.mark.integration
class TestDerivedMaterializationQueryRepairIntegration:
    """Integration tests for the straight-line derived artifact chain."""

    def test_materialize_query_and_repair_flow_share_one_artifact_chain(
        self,
        monkeypatch,
        mocker,
        tmp_path: Path,
    ) -> None:
        """Materialize -> query -> rerun with new input identity updates the slice."""
        sqlite_path = tmp_path / "metadata" / "metadata.sqlite"
        monkeypatch.setenv("ENVIRONMENT", "testing")
        monkeypatch.setenv("DITTO_STATE_ROOT", tmp_path.as_posix())
        monkeypatch.setenv("SQLITE_PATH", sqlite_path.as_posix())

        seed_container = _make_test_container()
        try:
            catalog_service = seed_container.get(DerivedCatalogService)
            original = _publish_lake_market(seed_container, close_values=[10.0, 11.0])
            _seed_series_spec(
                catalog_service,
                derived_id="factor.alpha_repair",
                version=3,
                expression="market.close * 2",
            )
        finally:
            seed_container.close()

        materialize_result = _run_daily_materialization(
            trade_date="2026-03-11",
            mode="full",
            derived_ids=["factor.alpha_repair"],
            data_version_id=original,
        )

        before_container = _make_test_container()
        try:
            query_service = before_container.get(DerivedQueryService)
            before_frame = query_service.find_series(
                DerivedSeriesQuery(
                    derived_ids=("factor.alpha_repair",),
                    instrument_ids=(1,),
                    start="2026-03-11",
                    end="2026-03-11",
                )
            )
            # Upstream revision writes a new Lake v2 generation with corrected bars.
            corrected = _publish_lake_market(
                before_container, close_values=[10.0, 21.0]
            )
        finally:
            before_container.close()

        rerun_result = _run_daily_materialization(
            trade_date="2026-03-11",
            mode="full",
            derived_ids=["factor.alpha_repair"],
            data_version_id=corrected,
        )

        verify_container = _make_test_container()
        try:
            catalog_service = verify_container.get(DerivedCatalogService)
            query_service = verify_container.get(DerivedQueryService)
            after_frame = query_service.find_series(
                DerivedSeriesQuery(
                    derived_ids=("factor.alpha_repair",),
                    instrument_ids=(1,),
                    start="2026-03-11",
                    end="2026-03-11",
                )
            )
            latest_run = catalog_service.get_latest_run("factor.alpha_repair", 3)
            (close_output,) = verify_container.get(
                DerivedMaterializationOrchestrator
            ).materialize_close_session(
                trade_date="2026-03-11", data_version_id=corrected, scope_key="equities"
            )
            store = verify_container.get(LakeCatalogStore)
            wm = store.get_watermark("eq_bars_daily")
            assert wm is not None
            store.record_ingestion_run(
                IngestionRunInput(
                    wave=wm.wave,
                    dataset_key="eq_bars_daily",
                    status="failed",
                    source=wm.source,
                    error_message="input withdrawn",
                    update_watermark_status="failed",
                )
            )
            with pytest.raises(
                (AppQueryError, ValueError), match=r"失败|failed|revoked"
            ):
                query_service.find_series(
                    DerivedSeriesQuery(
                        derived_ids=("factor.alpha_repair",),
                        instrument_ids=(1,),
                        start="2026-03-11",
                        end="2026-03-11",
                    )
                )
        finally:
            verify_container.close()

        assert materialize_result["summary"]["materialized_count"] == 1
        assert before_frame["value"].to_list() == [22.0]
        assert before_frame["data_version_id"].to_list() == [original]
        assert rerun_result["summary"]["materialized_count"] == 1
        assert after_frame["value"].to_list() == [42.0]
        assert latest_run is not None
        assert (
            close_output.run_id,
            close_output.candidate_count,
            close_output.valid_value_count,
        ) == (latest_run.run_id, 1, 1)
