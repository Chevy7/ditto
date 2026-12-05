"""Tests for application-level DataCatalog query facade."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from functools import partial
from unittest.mock import Mock

import polars as pl
import pytest
from ditto_application.exceptions import AppQueryError
from ditto_application.queries.catalog import (
    CatalogQueryFacade,
    CatalogSourceHealthAttentionItem,
    CatalogSourceHealthSummaryReport,
)
from ditto_data.catalog import (
    DataAssetRef,
    DataCatalogEntry,
    DataSchemaFingerprint,
    InMemoryDataCatalog,
)
from ditto_data.catalog.source_health_evidence import (
    SourceHealthEvidenceReader,
    SourceHealthFacts,
)
from ditto_data.models.ingestion import IngestionLog, IngestionStatus
from packages.application.tests.unit.process.ingestion import (
    snapshot_evidence_support as _evidence_support,
)
from time_machine import TimeMachineFixture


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
    @pytest.mark.parametrize(
        ("today", "error", "expected_status", "expected_reason"),
        [
            (
                "2026-12-05",
                "EMPTY_DATA_UNEXPECTED",
                "not_applicable",
                "pending_publication",
            ),
            (
                "2026-12-09",
                "EMPTY_DATA_UNEXPECTED",
                "not_applicable",
                "pending_publication",
            ),
            ("2026-12-14", "EMPTY_DATA_UNEXPECTED", "missing", "suspected_supply_stop"),
            ("2026-12-05", "NETWORK_ERROR", "missing", "fetch_failed"),
        ],
    )
    def test_pledge_health_distinguishes_the_publication_week_from_failure(
        self,
        today: str,
        error: str,
        expected_status: str,
        expected_reason: str,
        time_machine: TimeMachineFixture,
    ) -> None:
        time_machine.move_to(
            datetime.fromisoformat(f"{today}T18:00:00+08:00"), tick=False
        )
        day = "2026-12-04"
        log = IngestionLog(
            "pledge_ratio", "tushare", day, IngestionStatus.FAIL, error_code=error
        )
        facade = CatalogQueryFacade(
            InMemoryDataCatalog(),
            source_health_reader=lambda keys, trade_dates: SourceHealthFacts(
                (), (), (), (log,)
            ),
        )
        report = facade.get_source_health_report(
            dataset_id="pledge_ratio", trade_date=day, available_sources=("tushare",)
        )
        assert report.selected_freshness_status == expected_status
        assert report.selected_source_health.coverage_reason == expected_reason
        assert report.selected_source_health.row_count is None
        assert report.selected_source_health.last_error_code == error

    @pytest.mark.parametrize(
        ("error_code", "permanent"),
        [
            ("SOURCE_PERMISSION_DENIED", True),
            ("RATE_LIMIT", False),
            ("EMPTY_DATA", False),
            ("UNCLASSIFIED_SUPPLIER_FAILURE", True),
            (None, True),
        ],
    )
    def test_classifies_recorded_source_error_for_operator(
        self, error_code: str | None, permanent: bool
    ) -> None:
        day = "2026-11-27"
        log = IngestionLog(
            "stock_daily", "tushare", day, IngestionStatus.FAIL, error_code=error_code
        )
        facade = CatalogQueryFacade(
            InMemoryDataCatalog(),
            source_health_reader=lambda keys, trade_dates: SourceHealthFacts(
                (), (), (), (log,)
            ),
        )
        report = facade.get_source_health_report(
            dataset_id="stock_daily", trade_date=day, available_sources=("tushare",)
        )
        assert report.selected_source_health.last_error_code == error_code
        assert report.selected_source_health.last_error_permanent is permanent

    def test_reports_source_freshness_and_selected_auto_source(self) -> None:
        with _evidence_support.evidence_stores() as stores:
            # tushare 请求过该日期但未完成 → stale;fred 无覆盖 → missing。
            stale_observed = datetime(2026, 6, 1, 12, tzinfo=UTC) - timedelta(hours=100)
            _evidence_support.commit_snapshot(
                stores,
                dataset="macro_indicators",
                request_start="2024-12-27",
                request_end="2024-12-27",
                checksum="a" * 32,
                row_count=1,
                schema_version="macro.macro_indicators.v1",
                namespace="macro",
                observed_at=stale_observed,
                complete=False,
            )
            facade = CatalogQueryFacade(
                InMemoryDataCatalog(),
                snapshot_reader=stores.snapshots,
                lifecycle_reader=stores.lifecycle,
            )

            report = facade.get_source_health_report(
                dataset_id="macro_indicators",
                trade_date="2024-12-27",
                available_sources=("tushare", "fred"),
            )

        assert report.dataset_id == "macro_indicators"
        assert report.namespace == "macro"
        assert report.trade_date == "2024-12-27"
        assert report.default_source == "tushare"
        assert report.selected_source == "fred"
        assert report.selected_freshness_status == "missing"
        assert report.attention_reasons == (
            "selected_source_missing",
            "default_source_failover",
        )
        assert [source.source for source in report.sources] == ["tushare", "fred"]
        tushare, fred = report.sources
        assert tushare.supported is True
        assert tushare.freshness_status == "stale"
        # stale 源没有完成快照,证据字段保持空,只有状态可报。
        assert tushare.storage_uri is None
        assert tushare.row_count is None
        assert tushare.freshness_at is None
        assert fred.supported is True
        assert fred.freshness_status == "missing"
        assert fred.storage_uri is None
        assert fred.schema_hash is None
        assert report.unsupported_sources == ()
        assert report.selected_source_health.source == "fred"
        assert report.selected_source_health.supported is True
        assert report.selected_source_health.freshness_status == "missing"
        assert report.source_selection_status == "ready"
        assert report.source_selection_blockers == ()

    def test_reports_unsupported_source_attention_when_selected_source_is_fresh(
        self,
    ) -> None:
        with _evidence_support.evidence_stores() as stores:
            _evidence_support.commit_snapshot(
                stores,
                dataset="stock_daily",
                request_start="2024-12-27",
                request_end="2024-12-27",
                checksum="b" * 32,
                row_count=2300,
                schema_version="market.stock_daily.v1",
                observed_at=datetime(2026, 6, 1, 11, tzinfo=UTC),
            )
            facade = CatalogQueryFacade(
                InMemoryDataCatalog(),
                snapshot_reader=stores.snapshots,
                lifecycle_reader=stores.lifecycle,
            )

            report = facade.get_source_health_report(
                dataset_id="stock_daily",
                trade_date="2024-12-27",
                available_sources=("tushare", "fred"),
            )

        assert report.selected_source == "tushare"
        assert report.selected_freshness_status == "fresh"
        assert report.unsupported_sources == ("fred",)
        assert report.attention_reasons == ("unsupported_sources_present",)

    def test_distinguishes_closure_from_missing_initial_reference(self) -> None:
        with _evidence_support.evidence_stores() as stores:
            calendar = Mock()
            calendar.list_calendar_range.return_value = pl.DataFrame(
                {"is_open": [False]}
            )
            facade = CatalogQueryFacade(
                InMemoryDataCatalog(),
                snapshot_reader=stores.snapshots,
                lifecycle_reader=stores.lifecycle,
                calendar=calendar,
            )
            closed = facade.get_source_health_report(
                dataset_id="stock_daily",
                trade_date="2026-11-28",
                available_sources=("tushare",),
            ).selected_source_health
            reference = facade.get_source_health_report(
                dataset_id="etf_reference",
                trade_date="2026-11-27",
                available_sources=("config",),
            ).selected_source_health

        assert closed is not None
        assert (closed.freshness_status, closed.coverage_reason) == (
            "not_applicable",
            "market_closed",
        )
        assert reference is not None
        assert (reference.freshness_status, reference.coverage_reason) == (
            "missing",
            "never_attempted",
        )

    def test_reports_single_source_dataset_without_cross_source_fallback(self) -> None:
        with _evidence_support.evidence_stores() as stores:
            facade = CatalogQueryFacade(
                InMemoryDataCatalog(),
                snapshot_reader=stores.snapshots,
                lifecycle_reader=stores.lifecycle,
            )

            report = facade.get_source_health_report(
                dataset_id="stock_daily",
                trade_date="2024-12-27",
                available_sources=("tushare", "fred"),
            )

        assert report.default_source == "tushare"
        assert report.selected_source == "tushare"
        assert [source.source for source in report.sources] == ["tushare"]
        assert report.sources[0].freshness_status == "missing"
        assert report.unsupported_sources == ("fred",)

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

    def test_rejects_empty_available_sources(self) -> None:
        facade = CatalogQueryFacade(InMemoryDataCatalog())

        with pytest.raises(AppQueryError, match="available_sources"):
            facade.get_source_health_report(
                dataset_id="stock_daily",
                trade_date="2024-12-27",
                available_sources=(),
            )


def _assert_source_health_summary_rollups(
    summary: CatalogSourceHealthSummaryReport,
) -> None:
    assert summary.dataset_ids == ("macro_indicators", "stock_daily")
    assert summary.trade_dates == ("2024-12-27",)
    assert summary.available_sources == ("tushare", "fred")
    assert summary.total_reports == 2
    assert summary.failover_count == 1
    assert summary.no_fallback_source_count == 1
    assert [(item.source, item.count) for item in summary.fallback_source_counts] == [
        ("fred", 1),
    ]
    assert [(item.status, item.count) for item in summary.status_counts] == [
        ("fresh", 1),
        ("stale", 0),
        ("missing", 1),
        ("not_applicable", 0),
    ]
    assert [(item.source, item.count) for item in summary.selected_source_counts] == [
        ("fred", 1),
        ("tushare", 1),
    ]
    assert [(item.reason, item.count) for item in summary.attention_reason_counts] == [
        ("default_source_failover", 1),
        ("selected_source_missing", 1),
        ("unsupported_sources_present", 1),
    ]
    assert [
        (item.severity, item.count) for item in summary.attention_severity_counts
    ] == [
        ("critical", 1),
        ("warning", 0),
        ("info", 1),
    ]


def _assert_macro_missing_attention(
    attention: CatalogSourceHealthAttentionItem,
) -> None:
    assert attention.dataset_id == "macro_indicators"
    assert attention.namespace == "macro"
    assert attention.trade_date == "2024-12-27"
    assert attention.default_source == "tushare"
    assert attention.selected_source == "fred"
    assert attention.selected_freshness_status == "missing"
    assert attention.selected_source_health.source == "fred"
    assert attention.selected_source_health.freshness_status == "missing"
    assert attention.selected_source_health.freshness_sla_hours == 72
    assert attention.selected_source_health.storage_uri is None
    assert attention.attention_reasons == (
        "selected_source_missing",
        "default_source_failover",
    )
    assert attention.attention_severity == "critical"
    assert attention.failover_from_default is True
    assert attention.fallback_sources == ("fred",)


def _assert_stock_unsupported_attention(
    attention: CatalogSourceHealthAttentionItem,
    storage_uri: str | None = None,
) -> None:
    assert attention.dataset_id == "stock_daily"
    assert attention.namespace == "market"
    assert attention.trade_date == "2024-12-27"
    assert attention.default_source == "tushare"
    assert attention.selected_source == "tushare"
    assert attention.selected_freshness_status == "fresh"
    assert attention.selected_source_health.source == "tushare"
    assert attention.selected_source_health.freshness_status == "fresh"
    assert attention.selected_source_health.storage_uri == storage_uri
    assert attention.selected_source_health.row_count == 2300
    assert attention.attention_reasons == ("unsupported_sources_present",)
    assert attention.attention_severity == "info"
    assert attention.unsupported_sources == ("fred",)


class TestCatalogQueryFacadeSourceHealthSummary:
    def test_summarizes_source_health_across_datasets_and_dates(self) -> None:
        with _evidence_support.evidence_stores() as stores:
            _evidence_support.commit_snapshot(
                stores,
                dataset="macro_indicators",
                request_start="2024-12-27",
                request_end="2024-12-27",
                checksum="c" * 32,
                row_count=1,
                schema_version="macro.macro_indicators.v1",
                namespace="macro",
                complete=False,
            )
            stock_snapshot = _evidence_support.commit_snapshot(
                stores,
                dataset="stock_daily",
                request_start="2024-12-27",
                request_end="2024-12-27",
                checksum="d" * 32,
                row_count=2300,
                schema_version="market.stock_daily.v1",
            )
            facade = CatalogQueryFacade(
                InMemoryDataCatalog(),
                snapshot_reader=stores.snapshots,
                lifecycle_reader=stores.lifecycle,
            )

            summary = facade.get_source_health_summary(
                dataset_ids=("macro_indicators", "stock_daily"),
                trade_dates=("2024-12-27",),
                available_sources=("tushare", "fred"),
            )

        _assert_source_health_summary_rollups(summary)
        assert len(summary.attention_required) == 2
        _assert_macro_missing_attention(summary.attention_required[0])
        _assert_stock_unsupported_attention(
            summary.attention_required[1], stock_snapshot.payload_uri
        )
        assert summary.reports[0].failover_from_default is True
        assert summary.reports[0].fallback_sources == ("fred",)
        assert summary.reports[1].failover_from_default is False
        assert summary.reports[1].fallback_sources == ()

    def test_scoped_summary_matches_single_reports_with_bounded_evidence_reads(
        self,
    ) -> None:
        from ditto_platform.foundation import SQLiteClient

        datasets = ("stock_daily", "macro_indicators", "etf_daily", "fund_share")
        dates = ("2024-12-27", "2024-12-30")
        sources = ("tushare", "fred")
        root = "partition:tushare:stock_daily:2024-12-27:2024-12-27"
        with _evidence_support.evidence_stores() as stores:
            for dataset, source, day, checksum, complete, chunk in (
                ("stock_daily", "tushare", dates[0], "a", False, root),
                ("stock_daily", "tushare", dates[0], "b", True, f"{root}:revision:1"),
                ("stock_daily", "tushare", dates[1], "c", False, f"{root}:revision:2"),
                ("macro_indicators", "fred", dates[0], "d", True, None),
                ("etf_daily", "tushare", dates[0], "e", True, None),
                ("fund_share", "tushare", dates[0], "f", True, None),
            ):
                _evidence_support.commit_snapshot(
                    stores,
                    dataset=dataset,
                    source=source,
                    request_start=day,
                    request_end=day,
                    checksum=checksum * 32,
                    row_count=40,
                    schema_version=f"{dataset}.v1",
                    complete=complete,
                    chunk_id=chunk,
                )

            def make_facade(
                health_reader: SourceHealthEvidenceReader | None = None,
            ) -> CatalogQueryFacade:
                return CatalogQueryFacade(
                    InMemoryDataCatalog(),
                    snapshot_reader=stores.snapshots,
                    lifecycle_reader=stores.lifecycle,
                    source_health_reader=health_reader,
                    fund_share_assess=lambda _receipt, _quotes, _source, day: (
                        False,
                        "ETF 行情分母待验" if day == dates[0] else None,
                    ),
                )

            reference_facade = make_facade()
            facade = make_facade(
                partial(stores.snapshots.read_source_health, lifecycle=stores.lifecycle)
            )
            reference = tuple(
                reference_facade.get_source_health_report(
                    dataset_id=dataset, trade_date=day, available_sources=sources
                )
                for dataset in datasets
                for day in dates
            )
            queries: list[str] = []
            connection = SQLiteClient(stores.pool).conn
            connection.set_trace_callback(queries.append)
            try:
                summary = facade.get_source_health_summary(
                    dataset_ids=datasets, trade_dates=dates, available_sources=sources
                )
            finally:
                connection.set_trace_callback(None)

            plans: list[str] = []
            for table in ("provider_snapshots", "ingestion_partition_events"):
                (query,) = (query for query in queries if table in query)
                plans.extend(
                    row[3] for row in connection.execute("EXPLAIN QUERY PLAN " + query)
                )
            assert any(
                "SEARCH provider_snapshots USING INDEX" in step
                and "dataset_id=? AND source=? AND <expr>>?" in step
                for step in plans
            ), plans
            assert any(
                "SEARCH candidate USING INDEX" in step
                and "dataset_id=? AND source=? AND request_end>?" in step
                for step in plans
            ), plans
            assert any(
                "SEARCH ingestion_partition_events USING INDEX" in step
                for step in plans
            ), plans

        assert summary.reports == reference
        assert [
            (report.selected_source, report.selected_freshness_status)
            for report in reference
        ] == [
            ("tushare", "fresh"),
            ("tushare", "stale"),
            ("fred", "fresh"),
            ("tushare", "missing"),
            ("tushare", "stale"),
            ("tushare", "missing"),
            ("tushare", "stale"),
            ("tushare", "missing"),
        ]
        assert reference[6].selected_source_health.coverage_gap == "ETF 行情分母待验"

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
