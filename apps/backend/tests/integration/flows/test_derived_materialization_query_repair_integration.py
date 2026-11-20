"""Integration tests for the derived materialize -> query -> rerun chain."""

from contextlib import contextmanager
from dataclasses import asdict
from datetime import date
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import polars as pl
import pytest
from dishka import Provider, Scope, make_container, provide
from ditto_application.commands.research_dataset_export import ResearchDatasetExport
from ditto_application.processes.materialization.orchestrator import (
    DerivedMaterializationOrchestrator,
)
from ditto_application.processes.research_dataset import ResearchDatasetBuildProcess
from ditto_application.queries.research import ResearchDatasetQuery
from ditto_apps.jobs.flows.materialization import daily_materialization_flow
from ditto_apps.registry import ConfigProvider
from ditto_apps.registry.contexts.bundle import MaterializationBundle
from ditto_data.services.canonical_data import CanonicalDataService
from ditto_data.services.metadata_service import MetadataService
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
from packages.application.tests.published_materialization_support import (
    publish_market_inputs,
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
            research_dataset_export=container.get(ResearchDatasetExport),
        )
    finally:
        container.close()


def _invoke_flow(flow_entrypoint: Any, **kwargs: Any) -> dict[str, Any]:
    runner: Any = getattr(flow_entrypoint, "fn", flow_entrypoint)
    return runner(**kwargs)


def _write_market_truth_layers(data_root: Path, *, close_values: list[float]) -> None:
    market_root = data_root / "market" / "stock"
    (market_root / "bars").mkdir(parents=True, exist_ok=True)
    (market_root / "adj").mkdir(parents=True, exist_ok=True)
    (market_root / "status").mkdir(parents=True, exist_ok=True)
    trade_dates = [date(2026, 3, 10), date(2026, 3, 11)]
    pl.DataFrame(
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
    ).write_parquet(market_root / "bars" / "2026.parquet")
    pl.DataFrame(
        {
            "instrument_id": [1, 1],
            "trade_date": trade_dates,
            "adj_factor": [1.0, 1.0],
        }
    ).write_parquet(market_root / "adj" / "2026.parquet")
    pl.DataFrame(
        {
            "instrument_id": [1, 1],
            "trade_date": trade_dates,
            "is_suspended": [False, False],
            "suspend_timing": [None, None],
            "is_st": [False, False],
            "st_type": [None, None],
            "list_status": ["L", "L"],
            "source": ["test", "test"],
            "source_ticker": ["000001.SZ", "000001.SZ"],
        }
    ).write_parquet(market_root / "status" / "2026.parquet")


def _publish_market(container, data_root: Path) -> str:
    return publish_market_inputs(
        container.get(CanonicalDataService),
        {
            "stock_daily": pl.read_parquet(
                data_root / "market/stock/bars/2026.parquet"
            ),
        },
    )


def _seed_trading_calendar(container) -> None:
    """物化输入身份解析依赖交易日历（#444 后快照身份须可解析）."""
    metadata_service = container.get(MetadataService)
    metadata_service.calendar.save_calendar(
        [
            {"trade_date": "2026-03-10", "is_open": True},
            {"trade_date": "2026-03-11", "is_open": True},
        ]
    )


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
        _write_market_truth_layers(tmp_path, close_values=[10.0, 11.0])

        seed_container = _make_test_container()
        try:
            catalog_service = seed_container.get(DerivedCatalogService)
            _seed_trading_calendar(seed_container)
            original = _publish_market(seed_container, tmp_path)
            _seed_series_spec(
                catalog_service,
                derived_id="factor.alpha_repair",
                version=3,
                expression="market.close * 2",
            )
        finally:
            seed_container.close()

        mocker.patch(
            "ditto_apps.jobs.flows.materialization.create_materialization_bundle",
            side_effect=_materialization_bundle_context,
        )

        materialize_result = _invoke_flow(
            daily_materialization_flow,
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
            # 上游修正：新 snapshot 身份（002）承载新的输入事实。
            _write_market_truth_layers(tmp_path, close_values=[10.0, 21.0])
            corrected = _publish_market(before_container, tmp_path)
        finally:
            before_container.close()

        # #444 直线：无级联/修复队列——输入更新即以新身份重跑物化。
        rerun_result = _invoke_flow(
            daily_materialization_flow,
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
            verify_container.get(CanonicalDataService).revoke(
                corrected, "input withdrawn"
            )
            with pytest.raises(ValueError, match="revoked"):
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
        assert before_frame["data_limitations"].to_list() == [
            ["historical reconstruction"]
        ]
        assert rerun_result["summary"]["materialized_count"] == 1
        assert after_frame["value"].to_list() == [42.0]
        assert latest_run is not None
        assert (
            close_output.run_id,
            close_output.candidate_count,
            close_output.valid_value_count,
        ) == (latest_run.run_id, 1, 1)
        assert (latest_run.trigger, latest_run.status) == ("scheduled", "SUCCESS")
