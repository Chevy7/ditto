"""Tests for ingestion status query facade (LakeCatalogStore watermarks & runs)."""

from __future__ import annotations

from datetime import UTC, date, datetime
from unittest.mock import MagicMock

import ditto_application.queries.ingestion_status as ingestion_status_module
from ditto_application.queries.ingestion_status import (
    DatasetStatus,
    IngestionStatusQueryFacade,
)
from ditto_data.catalog.lake_catalog_store import DatasetWatermarkRow


def _lake_market(
    watermark: DatasetWatermarkRow | None = None,
) -> MagicMock:
    market = MagicMock()
    market.catalog_store.get_watermark.return_value = watermark
    market.catalog_store.list_ingestion_runs.return_value = []
    return market


class TestIngestionStatusLakeCatalog:
    def test_status_projects_ready_lake_watermark_and_sla(
        self,
    ) -> None:
        wm = DatasetWatermarkRow(
            dataset_key="eq_bar_daily",
            wave="daily",
            latest_business_date=date(2026, 6, 1),
            row_count=23,
            lake_generation_id=4,
            status="ready",
            source="tushare",
            degraded_reason=None,
            optional_skip=False,
            updated_at="2026-06-01T10:01:00Z",
        )
        facade = IngestionStatusQueryFacade(lake_market=_lake_market(wm))

        status = facade.get_status(["stock_daily"])[0]

        assert status.catalog_freshness_at == datetime(2026, 6, 1, 10, 1, tzinfo=UTC)
        assert status.catalog_storage_uri == "lake-v2://eq_bar_daily"
        assert status.catalog_schema_hash == "gen-4"
        assert status.catalog_row_count == 23
        assert status.catalog_freshness_sla_hours == 36
        assert status.catalog_freshness_status == "fresh"
        assert status.dataset_maturity == "initial-focus"
        assert status.dataset_maturity_warning is None

    def test_initial_focus_status_has_no_maturity_warning(
        self,
    ) -> None:
        facade = IngestionStatusQueryFacade(lake_market=_lake_market())

        status = facade.get_status(["etf_daily"])[0]

        assert status.dataset_maturity == "initial-focus"
        assert status.dataset_maturity_warning is None

    def test_status_marks_degraded_lake_watermark_stale(
        self,
    ) -> None:
        wm = DatasetWatermarkRow(
            dataset_key="eq_bar_daily",
            wave="daily",
            latest_business_date=date(2026, 5, 30),
            row_count=11,
            lake_generation_id=2,
            status="degraded",
            source="tushare",
            degraded_reason="source_lag",
            optional_skip=False,
            updated_at="2026-05-30T10:01:00Z",
        )
        facade = IngestionStatusQueryFacade(lake_market=_lake_market(wm))

        status = facade.get_status(["stock_daily"])[0]

        assert status.catalog_freshness_status == "stale"
        assert status.catalog_freshness_sla_hours == 36

    def test_status_catalog_fields_are_none_when_dataset_has_no_watermark(
        self,
    ) -> None:
        lake_market = _lake_market()
        facade = IngestionStatusQueryFacade(lake_market=lake_market)

        status = facade.get_status(["stock_daily"])[0]

        assert status.catalog_freshness_at is None
        assert status.catalog_storage_uri is None
        assert status.catalog_schema_hash is None
        assert status.catalog_row_count is None
        assert status.catalog_freshness_sla_hours == 36
        assert status.catalog_freshness_status == "missing"
        lake_market.catalog_store.get_watermark.assert_called_once_with("eq_bar_daily")
        lake_market.catalog_store.list_ingestion_runs.assert_called_once_with(
            dataset_key="eq_bar_daily",
            limit=1,
        )

    def test_status_marks_newly_supported_dataset_missing_until_ingested(self) -> None:
        facade = IngestionStatusQueryFacade(lake_market=_lake_market())

        status = facade.get_status(["index_weight"])[0]

        assert status.catalog_freshness_status == "missing"
        assert status.catalog_freshness_sla_hours == 36
        assert status.dataset_maturity == "initial-focus"


class TestIngestionStatusMaturitySummary:
    def test_groups_dataset_freshness_and_failure_counts_by_maturity(self) -> None:
        statuses = [
            DatasetStatus(
                dataset="stock_daily",
                latest_date="2026-06-01",
                latest_status="success",
                dataset_maturity="experimental",
                dataset_maturity_warning="experimental data requires research opt-in",
                record_count=1,
                last_attempt=None,
                catalog_freshness_status="fresh",
            ),
            DatasetStatus(
                dataset="etf_daily",
                latest_date="2026-06-01",
                latest_status="failed",
                dataset_maturity="initial-focus",
                record_count=0,
                last_attempt=None,
                catalog_freshness_status="missing",
            ),
            DatasetStatus(
                dataset="macro_indicators",
                latest_date="2026-06-01",
                latest_status="success",
                dataset_maturity="experimental",
                record_count=1,
                last_attempt=None,
                catalog_freshness_status="stale",
            ),
            DatasetStatus(
                dataset="unknown_future",
                latest_date=None,
                latest_status=None,
                dataset_maturity=None,
                record_count=0,
                last_attempt=None,
                catalog_freshness_status="not_applicable",
            ),
        ]

        summary = ingestion_status_module.summarize_status_by_maturity(statuses)

        assert [(item.maturity, item.dataset_count) for item in summary] == [
            ("initial-focus", 1),
            ("experimental", 2),
            ("unknown", 1),
        ]
        initial_focus = summary[0]
        assert initial_focus.fresh_count == 0
        assert initial_focus.missing_count == 1
        assert initial_focus.failed_count == 1
        experimental = summary[1]
        assert experimental.fresh_count == 1
        assert experimental.stale_count == 1
        assert experimental.warning_count == 1
        unknown = summary[2]
        assert unknown.not_applicable_count == 1


def test_default_dataset_metadata_remains_available_through_module() -> None:
    assert (
        ingestion_status_module.default_dataset_metadata()["stock_daily"].maturity
        == "initial-focus"
    )
