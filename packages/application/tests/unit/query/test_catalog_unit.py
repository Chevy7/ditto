"""Tests for application-level DataCatalog query facade (Lake v2)."""

from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from ditto_application.exceptions import AppQueryError
from ditto_application.queries.catalog import CatalogQueryFacade
from ditto_data.catalog import (
    DataAssetRef,
    DataCatalogEntry,
    DataSchemaFingerprint,
    InMemoryDataCatalog,
)
from ditto_data.catalog.lake_catalog_store import (
    LakeCatalogStore,
    LakeCommitRecord,
)
from ditto_data.lake.cache import LakeHotCache
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.reference.store import ReferenceStore
from ditto_data.services.lake_market import LakeMarketReader


def _entry(
    dataset_id: str,
    namespace: str,
    partition_keys: tuple[str, ...],
    *,
    storage_uri: str,
    freshness_at: datetime,
) -> DataCatalogEntry:
    return DataCatalogEntry(
        asset=DataAssetRef(
            dataset_id=dataset_id,
            namespace=namespace,
            partition_keys=partition_keys,
        ),
        storage_uri=storage_uri,
        schema=DataSchemaFingerprint(
            schema_hash=f"schema:{dataset_id}:v1",
            row_count=17,
            created_at=datetime(2026, 6, 1, 9, 30, tzinfo=UTC),
        ),
        source="tushare",
        freshness_at=freshness_at,
    )


def _lake_market(
    tmp_path: Path,
) -> tuple[LakeMarketReader, ReferenceStore, LakeCatalogStore]:
    ref_store = ReferenceStore(tmp_path / "state")
    cat_store = LakeCatalogStore(tmp_path / "state")
    lake_root = tmp_path / "lake"
    lake_root.mkdir(parents=True, exist_ok=True)
    cache = LakeHotCache(reader=LakePartitionReader(lake_root), catalog_store=cat_store)
    query = LakeQueryService(cache=cache, reference_store=ref_store)
    return (
        LakeMarketReader(
            lake_query=query, reference_store=ref_store, catalog_store=cat_store
        ),
        ref_store,
        cat_store,
    )


class TestCatalogQueryFacadeListAssets:
    def test_lists_catalog_assets_with_schema_storage_and_freshness(self) -> None:
        catalog = InMemoryDataCatalog()
        target = _entry(
            "stock_daily",
            "market",
            ("trade_date=2026-06-01",),
            storage_uri="stock_daily/2026",
            freshness_at=datetime(2026, 6, 1, 9, 31, tzinfo=UTC),
        )
        catalog.upsert_asset(target)
        catalog.upsert_asset(
            _entry(
                "etf_daily",
                "market",
                ("trade_date=2026-06-01",),
                storage_uri="etf_daily/2026",
                freshness_at=datetime(2026, 6, 1, 9, 32, tzinfo=UTC),
            )
        )
        facade = CatalogQueryFacade(catalog)

        result = facade.list_assets(namespace="market", dataset_id="stock_daily")

        assert len(result) == 1
        item = result[0]
        assert item.asset.dataset_id == "stock_daily"
        assert item.asset.namespace == "market"
        assert item.asset.partition_keys == ("trade_date=2026-06-01",)
        assert item.storage_uri == "stock_daily/2026"
        assert item.schema.schema_hash == "schema:stock_daily:v1"
        assert item.schema.row_count == 17
        assert item.source == "tushare"
        assert item.freshness_at == datetime(2026, 6, 1, 9, 31, tzinfo=UTC)

    def test_orders_assets_by_identity_for_stable_api_results(self) -> None:
        catalog = InMemoryDataCatalog()
        catalog.upsert_asset(
            _entry(
                "stock_daily",
                "market",
                ("trade_date=2026-06-02",),
                storage_uri="stock_daily/2026/02",
                freshness_at=datetime(2026, 6, 2, tzinfo=UTC),
            )
        )
        catalog.upsert_asset(
            _entry(
                "stock_daily",
                "market",
                ("trade_date=2026-06-01",),
                storage_uri="stock_daily/2026/01",
                freshness_at=datetime(2026, 6, 1, tzinfo=UTC),
            )
        )
        facade = CatalogQueryFacade(catalog)

        result = facade.list_assets(namespace="market")

        assert [item.asset.partition_keys for item in result] == [
            ("trade_date=2026-06-01",),
            ("trade_date=2026-06-02",),
        ]


class TestCatalogQueryFacadeGetAsset:
    def test_gets_exact_catalog_asset(self) -> None:
        catalog = InMemoryDataCatalog()
        entry = _entry(
            "stock_daily",
            "market",
            ("trade_date=2026-06-01",),
            storage_uri="stock_daily/2026",
            freshness_at=datetime(2026, 6, 1, 9, 31, tzinfo=UTC),
        )
        catalog.upsert_asset(entry)
        facade = CatalogQueryFacade(catalog)

        result = facade.get_asset(
            namespace="market",
            dataset_id="stock_daily",
            partition_keys=("trade_date=2026-06-01",),
        )

        assert result is not None
        assert result.storage_uri == "stock_daily/2026"
        assert result.schema.created_at == datetime(2026, 6, 1, 9, 30, tzinfo=UTC)

    def test_returns_none_for_missing_asset(self) -> None:
        facade = CatalogQueryFacade(InMemoryDataCatalog())

        result = facade.get_asset(
            namespace="market",
            dataset_id="stock_daily",
            partition_keys=("trade_date=2026-06-01",),
        )

        assert result is None


class TestCatalogQueryFacadeSourceHealth:
    def test_reports_fresh_watermark_and_unsupported_source_attention(
        self, tmp_path: Path
    ) -> None:
        lake_market, ref_store, cat_store = _lake_market(tmp_path)
        ref_store.upsert_trading_calendar("SSE", [(date(2026, 11, 27), True)])
        cat_store.commit_lake_write(
            LakeCommitRecord(
                dataset_key="eq_bars_daily",
                partition_key="2026",
                wave="wave1",
                latest_business_date=date(2026, 11, 27),
                row_count=5100,
                checksum_sha256="a" * 64,
            )
        )
        facade = CatalogQueryFacade(InMemoryDataCatalog(), lake_market=lake_market)

        assert facade.latest_source_health_date() == "2026-11-27"
        report = facade.get_source_health_report(
            dataset_id="stock_daily",
            trade_date="2026-11-27",
            available_sources=("tushare", "fred"),
        )
        assert report.selected_source == "tushare"
        assert report.selected_freshness_status == "fresh"
        assert report.selected_source_health.row_count == 5100
        assert report.selected_source_health.storage_uri == "lake-v2://eq_bars_daily"
        assert report.unsupported_sources == ("fred",)
        assert report.attention_reasons == ("unsupported_sources_present",)

    def test_distinguishes_market_closed_from_missing_and_degraded(
        self, tmp_path: Path
    ) -> None:
        lake_market, ref_store, cat_store = _lake_market(tmp_path)
        ref_store.upsert_trading_calendar(
            "SSE",
            [
                (date(2026, 11, 27), True),
                (date(2026, 11, 28), False),
            ],
        )
        cat_store.commit_lake_write(
            LakeCommitRecord(
                dataset_key="corp_equity_pledge_weekly",
                partition_key="2026",
                wave="weekly",
                latest_business_date=date(2026, 11, 26),
                row_count=120,
                checksum_sha256="b" * 64,
                status="degraded",
                degraded_reason="partial_market",
            )
        )
        facade = CatalogQueryFacade(InMemoryDataCatalog(), lake_market=lake_market)

        closed = facade.get_source_health_report(
            dataset_id="stock_daily",
            trade_date="2026-11-28",
            available_sources=("tushare",),
        ).selected_source_health
        assert (closed.freshness_status, closed.coverage_reason) == (
            "not_applicable",
            "market_closed",
        )

        missing = facade.get_source_health_report(
            dataset_id="stock_daily",
            trade_date="2026-11-27",
            available_sources=("tushare",),
        ).selected_source_health
        assert (missing.freshness_status, missing.coverage_reason) == (
            "missing",
            "never_attempted",
        )

        degraded = facade.get_source_health_report(
            dataset_id="pledge_ratio",
            trade_date="2026-11-27",
            available_sources=("tushare",),
        ).selected_source_health
        assert (degraded.freshness_status, degraded.coverage_reason) == (
            "stale",
            "partial_market",
        )
        assert degraded.last_error_code == "partial_market"

    def test_optional_skip_and_failed_watermark_statuses(self, tmp_path: Path) -> None:
        lake_market, ref_store, cat_store = _lake_market(tmp_path)
        ref_store.upsert_trading_calendar("SSE", [(date(2026, 11, 27), True)])
        cat_store.commit_lake_write(
            LakeCommitRecord(
                dataset_key="eq_chip_dist_daily",
                partition_key="2026",
                wave="wave2",
                latest_business_date=None,
                row_count=0,
                checksum_sha256="c" * 64,
                status="optional_skip",
                optional_skip=True,
            )
        )
        cat_store.commit_lake_write(
            LakeCommitRecord(
                dataset_key="etf_bars_nav_daily",
                partition_key="2026",
                wave="wave1",
                latest_business_date=date(2026, 11, 26),
                row_count=0,
                checksum_sha256="d" * 64,
                status="failed",
                degraded_reason="RATE_LIMIT",
            )
        )
        facade = CatalogQueryFacade(InMemoryDataCatalog(), lake_market=lake_market)

        skipped = facade.get_source_health_report(
            dataset_id="cyq_perf",
            trade_date="2026-11-27",
            available_sources=("tushare",),
        ).selected_source_health
        assert (skipped.freshness_status, skipped.coverage_reason) == (
            "not_applicable",
            "cycle_not_applicable",
        )

        failed = facade.get_source_health_report(
            dataset_id="etf_daily",
            trade_date="2026-11-27",
            available_sources=("tushare",),
        ).selected_source_health
        assert (failed.freshness_status, failed.coverage_reason) == (
            "missing",
            "fetch_failed",
        )
        assert failed.last_error_code == "RATE_LIMIT"
        assert failed.last_error_permanent is False

    def test_marks_selected_source_blocked_when_no_supported_source_is_available(
        self,
    ) -> None:
        facade = CatalogQueryFacade(InMemoryDataCatalog())

        report = facade.get_source_health_report(
            dataset_id="stock_daily",
            trade_date="2024-12-27",
            available_sources=("fred",),
        )

        assert report.selected_source == "fred"
        assert report.sources == ()
        assert report.selected_source_health.source == "fred"
        assert report.selected_source_health.supported is False
        assert report.selected_source_health.freshness_status == "missing"
        assert report.source_selection_status == "blocked"
        assert report.source_selection_blockers == ("selected_source_unsupported",)

    def test_latest_source_health_date_fails_closed_without_lake_state(self) -> None:
        facade = CatalogQueryFacade(InMemoryDataCatalog())
        with pytest.raises(AppQueryError, match="Lake v2"):
            facade.latest_source_health_date()

    def test_rejects_empty_available_sources(self) -> None:
        facade = CatalogQueryFacade(InMemoryDataCatalog())

        with pytest.raises(AppQueryError, match="available_sources"):
            facade.get_source_health_report(
                dataset_id="stock_daily",
                trade_date="2024-12-27",
                available_sources=(),
            )


class TestCatalogQueryFacadeSourceHealthSummary:
    def test_summarizes_source_health_across_datasets_and_dates(
        self, tmp_path: Path
    ) -> None:
        lake_market, ref_store, cat_store = _lake_market(tmp_path)
        ref_store.upsert_trading_calendar("SSE", [(date(2024, 12, 27), True)])
        cat_store.commit_lake_write(
            LakeCommitRecord(
                dataset_key="eq_bars_daily",
                partition_key="2024",
                wave="wave1",
                latest_business_date=date(2024, 12, 27),
                row_count=2300,
                checksum_sha256="e" * 64,
            )
        )
        facade = CatalogQueryFacade(InMemoryDataCatalog(), lake_market=lake_market)

        summary = facade.get_source_health_summary(
            dataset_ids=("macro_indicators", "stock_daily"),
            trade_dates=("2024-12-27",),
            available_sources=("tushare", "fred"),
        )

        assert summary.dataset_ids == ("macro_indicators", "stock_daily")
        assert summary.trade_dates == ("2024-12-27",)
        assert summary.total_reports == 2
        assert [(item.status, item.count) for item in summary.status_counts] == [
            ("fresh", 1),
            ("stale", 0),
            ("missing", 1),
            ("not_applicable", 0),
        ]
        assert len(summary.attention_required) == 2

    def test_summary_surfaces_blocked_source_selection_context(self) -> None:
        facade = CatalogQueryFacade(InMemoryDataCatalog())

        summary = facade.get_source_health_summary(
            dataset_ids=("stock_daily",),
            trade_dates=("2024-12-27",),
            available_sources=("fred",),
        )

        assert [
            (item.status, item.count) for item in summary.source_selection_status_counts
        ] == [
            ("ready", 0),
            ("blocked", 1),
        ]
        assert len(summary.attention_required) == 1
        attention = summary.attention_required[0]
        assert attention.source_selection_status == "blocked"
        assert attention.source_selection_blockers == ("selected_source_unsupported",)

    def test_rejects_empty_summary_inputs(self) -> None:
        facade = CatalogQueryFacade(InMemoryDataCatalog())

        with pytest.raises(AppQueryError, match="dataset_ids"):
            facade.get_source_health_summary(
                dataset_ids=(),
                trade_dates=("2024-12-27",),
                available_sources=("tushare",),
            )

        with pytest.raises(AppQueryError, match="trade_dates"):
            facade.get_source_health_summary(
                dataset_ids=("stock_daily",),
                trade_dates=(),
                available_sources=("tushare",),
            )
