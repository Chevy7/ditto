"""Stream 4 unit coverage for market_chart, catalog, paper inputs, and ETF listings."""

from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path
from unittest.mock import MagicMock

import polars as pl
import pytest
from ditto_application.exceptions import AppProcessError, AppQueryError
from ditto_application.queries import market_chart as mc_mod
from ditto_application.queries.catalog import CatalogQueryFacade
from ditto_application.queries.market_chart import (
    MarketChartQueryFacade,
    MarketChartRequest,
)
from ditto_application.queries.published_etf_listings import read_etf_listings
from ditto_application.queries.published_paper_inputs import (
    PublishedPaperInputs,
    _number,
)
from ditto_data.catalog import InMemoryDataCatalog
from ditto_data.catalog.lake_catalog_store import (
    DatasetWatermarkRow,
    IngestionRunInput,
    LakeCommitRecord,
)
from ditto_kernel.query_clock import QueryClock
from ditto_kernel.reference import InstrumentMasterRow
from packages.application.tests.lake_v2_test_support import (
    build_lake_fixture,
    fail_lake_dataset,
    seed_instruments,
    seed_weekday_calendar,
    write_equity_bars,
    write_etf_bars,
)

# ---------------------------------------------------------------------------
# Part 1: market_chart.py
# ---------------------------------------------------------------------------


class TestMarketChartQueryFacadeCoverage:
    """Validation, PRE_OPEN visibility, missing weeks, null OHLC, and gating."""

    def test_request_validation_errors(self, tmp_path: Path) -> None:
        fx = build_lake_fixture(tmp_path, name="mc_val")
        facade = MarketChartQueryFacade(fx.lake_market)

        with pytest.raises(AppQueryError, match="unsupported chart period"):
            facade.get_chart(
                MarketChartRequest(
                    instrument_id=1,
                    asset_class="stock",
                    start_date=date(2026, 1, 5),
                    end_date=date(2026, 1, 9),
                    period="quarterly",
                    adjustment="none",
                    allow_experimental_data=False,
                    now=datetime(2026, 1, 10, 12, 0, tzinfo=UTC),
                )
            )

        with pytest.raises(AppQueryError, match="unsupported chart adjustment"):
            facade.get_chart(
                MarketChartRequest(
                    instrument_id=1,
                    asset_class="stock",
                    start_date=date(2026, 1, 5),
                    end_date=date(2026, 1, 9),
                    period="daily",
                    adjustment="raw",
                    allow_experimental_data=False,
                    now=datetime(2026, 1, 10, 12, 0, tzinfo=UTC),
                )
            )

        with pytest.raises(AppQueryError, match="invalid chart date range"):
            facade.get_chart(
                MarketChartRequest(
                    instrument_id=1,
                    asset_class="stock",
                    start_date=date(2026, 1, 10),
                    end_date=date(2026, 1, 5),
                    period="daily",
                    adjustment="none",
                    allow_experimental_data=False,
                    now=datetime(2026, 1, 10, 12, 0, tzinfo=UTC),
                )
            )

        with pytest.raises(AppQueryError, match="invalid chart date range"):
            facade.get_chart(
                MarketChartRequest(
                    instrument_id=1,
                    asset_class="stock",
                    start_date=date(2010, 1, 1),
                    end_date=date(2026, 1, 1),
                    period="daily",
                    adjustment="none",
                    allow_experimental_data=False,
                    now=datetime(2026, 1, 10, 12, 0, tzinfo=UTC),
                )
            )

        with pytest.raises(AppQueryError, match="must include UTC offset"):
            facade.get_chart(
                MarketChartRequest(
                    instrument_id=1,
                    asset_class="stock",
                    start_date=date(2026, 1, 5),
                    end_date=date(2026, 1, 9),
                    period="daily",
                    adjustment="none",
                    allow_experimental_data=False,
                    now=datetime(2026, 1, 10, 12, 0),
                )
            )

    def test_empty_clamped_range_pre_open_weekly_no_visible_price_and_null_ohlc(
        self, tmp_path: Path
    ) -> None:
        fx = build_lake_fixture(tmp_path, name="mc_edge")
        seed_weekday_calendar(fx.reference_store, date(2026, 1, 1), date(2026, 1, 20))
        seed_instruments(fx.reference_store, [1, 2])
        # Instrument 1 has a bar on 2026-01-05 with NULL open (skipped by
        # _extract_daily_rows), and a suspended bar on 2026-01-06.
        bars = pl.DataFrame(
            {
                "instrument_id": [1, 1],
                "trade_date": [date(2026, 1, 5), date(2026, 1, 6)],
                "open": [None, 10.0],
                "high": [10.5, 10.0],
                "low": [9.5, 10.0],
                "close": [10.0, 10.0],
                "is_suspended": [False, True],
            },
            schema={
                "instrument_id": pl.Int64,
                "trade_date": pl.Date,
                "open": pl.Float64,
                "high": pl.Float64,
                "low": pl.Float64,
                "close": pl.Float64,
                "is_suspended": pl.Boolean,
            },
        )
        write_equity_bars(fx.writer, bars)
        facade = MarketChartQueryFacade(fx.lake_market)

        # 1. listed_on > end_date clamps start_date > end_date -> empty chart (line 368)
        clamped = facade.get_chart(
            MarketChartRequest(
                instrument_id=1,
                asset_class="stock",
                start_date=date(2026, 1, 5),
                end_date=date(2026, 1, 9),
                period="daily",
                adjustment="none",
                allow_experimental_data=False,
                now=datetime(2026, 1, 10, 12, 0, tzinfo=UTC),
                listed_on=date(2026, 2, 1),
            )
        )
        assert clamped.bars == ()
        assert clamped.stale_reason is None

        # 2. Weekly chart under PRE_OPEN clock with no valid bars (NULL open skipped,
        #    suspended day tracked) -> hits _is_visible_session PRE_OPEN (152),
        #    _extract_daily_rows null skip (330), _latest_week_evidence (277-297),
        #    and _stale_chart_reason -> "no_visible_price" (162).
        weekly_empty = facade.get_chart(
            MarketChartRequest(
                instrument_id=1,
                asset_class="stock",
                start_date=date(2026, 1, 5),
                end_date=date(2026, 1, 9),
                period="weekly",
                adjustment="none",
                allow_experimental_data=False,
                now=datetime(2026, 1, 8, 1, 0, tzinfo=UTC),
                clock=QueryClock.pre_open(date(2026, 1, 8)),
            )
        )
        assert weekly_empty.bars == ()
        assert weekly_empty.stale_reason == "no_visible_price"
        assert weekly_empty.latest_week is not None
        assert "2026-01-06" in weekly_empty.latest_week.no_trade_sessions
        assert weekly_empty.latest_week.status == "incomplete"

    def test_fallback_assert_allowed_and_lake_query_error_wrapping(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        fx = build_lake_fixture(tmp_path, name="mc_gate")
        seed_weekday_calendar(fx.reference_store, date(2026, 1, 1), date(2026, 1, 15))
        seed_instruments(fx.reference_store, [10], asset_class="etf")
        write_etf_bars(
            fx.writer,
            pl.DataFrame(
                {
                    "instrument_id": [10],
                    "trade_date": [date(2026, 1, 5)],
                    "close": [4.5],
                }
            ),
        )
        # market=None exercises _assert_allowed catalog-maturity fallback (543-555)
        facade = MarketChartQueryFacade(fx.lake_market, market=None)

        # ETF with adjustment="qfq" checks etf_daily + fund_adj -> allowed
        etf_view = facade.get_chart(
            MarketChartRequest(
                instrument_id=10,
                asset_class="etf",
                start_date=date(2026, 1, 5),
                end_date=date(2026, 1, 5),
                period="daily",
                adjustment="qfq",
                allow_experimental_data=False,
                now=datetime(2026, 1, 6, 12, 0, tzinfo=UTC),
            )
        )
        assert len(etf_view.bars) == 1

        # Blocked dataset raises AppQueryError (554->555)
        monkeypatch.setattr(
            mc_mod,
            "blocked_catalog_datasets",
            lambda _datasets, *, allow_experimental_data: ("etf_daily=experimental",),
        )
        with pytest.raises(
            AppQueryError, match="requires experimental dataset maturity"
        ):
            facade.get_chart(
                MarketChartRequest(
                    instrument_id=10,
                    asset_class="etf",
                    start_date=date(2026, 1, 5),
                    end_date=date(2026, 1, 5),
                    period="daily",
                    adjustment="none",
                    allow_experimental_data=False,
                    now=datetime(2026, 1, 6, 12, 0, tzinfo=UTC),
                )
            )

        # Restore allowlist and inject OSError in lake_market.bars -> 414-415
        monkeypatch.setattr(
            mc_mod,
            "blocked_catalog_datasets",
            lambda _datasets, *, allow_experimental_data: (),
        )

        def _boom(**_kwargs: object) -> pl.DataFrame:
            raise OSError("disk read error")

        monkeypatch.setattr(fx.lake_market, "bars", _boom)
        with pytest.raises(AppQueryError, match="lake chart query failed"):
            facade.get_chart(
                MarketChartRequest(
                    instrument_id=10,
                    asset_class="etf",
                    start_date=date(2026, 1, 5),
                    end_date=date(2026, 1, 5),
                    period="daily",
                    adjustment="none",
                    allow_experimental_data=False,
                    now=datetime(2026, 1, 6, 12, 0, tzinfo=UTC),
                )
            )


# ---------------------------------------------------------------------------
# Part 2: catalog.py
# ---------------------------------------------------------------------------


class TestCatalogQueryFacadeCoverage:
    """Calendar fallback, summary guard, bad trade_date, watermark, and namespaces."""

    def test_latest_source_health_date_calendar_fallback_and_empty_error(
        self, tmp_path: Path
    ) -> None:
        fx = build_lake_fixture(tmp_path, name="cat_cal")
        facade = CatalogQueryFacade(InMemoryDataCatalog(), lake_market=fx.lake_market)

        # Neither watermark nor calendar -> AppQueryError (187->189)
        with pytest.raises(AppQueryError, match="populated Lake v2 watermark"):
            facade.latest_source_health_date()

        # Calendar seeded without watermark -> falls back to max calendar date (186-188)
        seed_weekday_calendar(fx.reference_store, date(2026, 1, 1), date(2026, 1, 15))
        assert facade.latest_source_health_date() == "2026-01-15"

    def test_summary_rejects_empty_sources_and_report_handles_bad_date_and_namespaces(
        self, tmp_path: Path
    ) -> None:
        fx = build_lake_fixture(tmp_path, name="cat_rep")
        seed_weekday_calendar(fx.reference_store, date(2026, 1, 1), date(2026, 1, 15))
        facade = CatalogQueryFacade(InMemoryDataCatalog(), lake_market=fx.lake_market)

        # Empty available_sources in summary -> AppQueryError (225->226)
        with pytest.raises(AppQueryError, match="available_sources must not be empty"):
            facade.get_source_health_summary(
                dataset_ids=("stock_daily",),
                trade_dates=("2026-01-05",),
                available_sources=(),
            )

        # Invalid trade_date fails closed even when watermark is absent or closed.
        for bad_date in ("not-a-date", "2026-01-05garbage", "2026-01-03garbage"):
            with pytest.raises(AppQueryError, match="Invalid ISO trade_date"):
                facade.get_source_health_report(
                    dataset_id="eq_bars_daily",
                    trade_date=bad_date,
                    available_sources=("tushare",),
                )
            with pytest.raises(AppQueryError, match="Invalid ISO trade_date"):
                facade.get_source_health_summary(
                    dataset_ids=("nonexistent_ds",),
                    trade_dates=(bad_date,),
                    available_sources=("tushare",),
                )

        # Also test LAKE_DATASET_SPECS ("lake_v2") and unregistered ("market").
        lake_report = facade.get_source_health_report(
            dataset_id="eq_bars_daily",
            trade_date="2026-01-05",
            available_sources=("tushare",),
        )
        assert lake_report.namespace == "lake_v2"
        assert lake_report.selected_freshness_status == "missing"

        custom_report = facade.get_source_health_report(
            dataset_id="unregistered_custom_ds",
            trade_date="2026-01-05",
            available_sources=("tushare",),
        )
        assert custom_report.namespace == "market"

    def test_source_health_watermark_pending_null_date_and_invalid_timestamp(
        self, tmp_path: Path
    ) -> None:
        fx = build_lake_fixture(tmp_path, name="cat_wm")
        seed_weekday_calendar(fx.reference_store, date(2026, 1, 1), date(2026, 1, 15))

        # 1. Watermark latest_business_date (2026-01-05) < target_day (2026-01-08) ->
        #    stale / pending_publication (375-377)
        fx.catalog_store.commit_lake_write(
            LakeCommitRecord(
                dataset_key="eq_bars_daily",
                partition_key="2026",
                wave="daily",
                latest_business_date=date(2026, 1, 5),
                row_count=20,
                checksum_sha256="b" * 64,
                source="tushare",
            )
        )
        # 2. Watermark with latest_business_date=None and status="ready" ->
        #    missing / never_attempted (379-380)
        fx.catalog_store.record_ingestion_run(
            IngestionRunInput(
                wave="daily",
                dataset_key="etf_bars_nav_daily",
                status="success",
                update_watermark_status="ready",
            )
        )
        facade = CatalogQueryFacade(InMemoryDataCatalog(), lake_market=fx.lake_market)

        stale_rep = facade.get_source_health_report(
            dataset_id="stock_daily",
            trade_date="2026-01-08",
            available_sources=("tushare",),
        )
        assert stale_rep.selected_freshness_status == "stale"
        assert stale_rep.selected_source_health.coverage_reason == "pending_publication"

        null_date_rep = facade.get_source_health_report(
            dataset_id="etf_daily",
            trade_date="2026-01-08",
            available_sources=("tushare",),
        )
        assert null_date_rep.selected_freshness_status == "missing"
        assert null_date_rep.selected_source_health.coverage_reason == "never_attempted"

        # 3. Unparseable watermark.updated_at -> freshness_at=None (387-388)
        mock_market = MagicMock()
        mock_market.reference_store.is_trading_day.return_value = True
        mock_market.catalog_store.get_watermark.return_value = DatasetWatermarkRow(
            dataset_key="eq_bars_daily",
            wave="daily",
            latest_business_date=date(2026, 1, 8),
            row_count=5,
            lake_generation_id=1,
            status="ready",
            source="tushare",
            degraded_reason=None,
            optional_skip=False,
            updated_at="invalid-timestamp",
        )
        bad_ts_rep = CatalogQueryFacade(
            InMemoryDataCatalog(), lake_market=mock_market
        ).get_source_health_report(
            dataset_id="stock_daily",
            trade_date="2026-01-08",
            available_sources=("tushare",),
        )
        assert bad_ts_rep.selected_freshness_status == "fresh"
        assert bad_ts_rep.selected_source_health.freshness_at is None

        # 4. Invalid trade_date when watermark exists -> AppQueryError (not 500)
        with pytest.raises(AppQueryError, match="Invalid ISO trade_date"):
            CatalogQueryFacade(
                InMemoryDataCatalog(), lake_market=mock_market
            ).get_source_health_report(
                dataset_id="stock_daily",
                trade_date="not-a-date",
                available_sources=("tushare",),
            )


# ---------------------------------------------------------------------------
# Part 3: published_paper_inputs.py
# ---------------------------------------------------------------------------


class TestPublishedPaperInputsCoverage:
    """Clock/cutoff init, assert_usable, prices, settlement, rules, and limits."""

    def _seed_paper_lake(self, tmp_path: Path, name: str):
        fx = build_lake_fixture(tmp_path, name=name)
        seed_weekday_calendar(fx.reference_store, date(2026, 1, 1), date(2026, 2, 10))
        fx.reference_store.upsert_instruments(
            [
                InstrumentMasterRow(
                    instrument_id=10,
                    ts_code="510300.SH",
                    ticker="510300",
                    name="CSI 300 ETF",
                    asset_class="etf",
                    exchange="SSE",
                    list_date=date(2015, 1, 1),
                    price_limit_rate=0.20,
                    settlement_cycle=1,
                ),
                InstrumentMasterRow(
                    instrument_id=11,
                    ts_code="159915.SZ",
                    ticker="159915",
                    name="ChiNext ETF",
                    asset_class="etf",
                    exchange="SZSE",
                    list_date=date(2015, 1, 1),
                    price_limit_rate=None,
                    settlement_cycle=1,
                ),
                InstrumentMasterRow(
                    instrument_id=12,
                    ts_code="588000.BJ",
                    ticker="588000",
                    name="Unsupported Exch ETF",
                    asset_class="etf",
                    exchange="BSE",
                    list_date=date(2015, 1, 1),
                ),
                InstrumentMasterRow(
                    instrument_id=13,
                    ts_code="510500.SH",
                    ticker="510500",
                    name="Delisted ETF",
                    asset_class="etf",
                    exchange="SSE",
                    list_date=date(2015, 1, 1),
                    delist_date=date(2026, 1, 5),
                ),
            ]
        )
        bars = pl.DataFrame(
            {
                "instrument_id": [10, 11],
                "trade_date": [date(2026, 1, 5), date(2026, 1, 5)],
                "close": [4.0, 2.0],
                "pre_close": [4.0, 2.0],
                "price_limit_rate": [None, 0.0],
            },
            schema={
                "instrument_id": pl.Int64,
                "trade_date": pl.Date,
                "close": pl.Float64,
                "pre_close": pl.Float64,
                "price_limit_rate": pl.Float64,
            },
        )
        write_etf_bars(fx.writer, bars)
        return fx

    def test_init_clock_cutoff_and_missing_etf_roster_guards(
        self, tmp_path: Path
    ) -> None:
        fx = self._seed_paper_lake(tmp_path, "paper_init")
        clock = QueryClock.post_close(date(2026, 1, 5))

        # Explicit clock without cutoff + .clock property (56->57-58, 112)
        inputs = PublishedPaperInputs(
            fx.lake_market,
            day="2026-01-05",
            clock=clock,
        )
        assert inputs.clock == clock

        # Naive cutoff -> AppProcessError (68->69)
        with pytest.raises(AppProcessError, match="timezone-aware"):
            PublishedPaperInputs(
                fx.lake_market,
                day="2026-01-05",
                cutoff=datetime(2026, 1, 5, 16, 0),
            )

        # Neither clock nor cutoff -> AppProcessError (67->73)
        with pytest.raises(AppProcessError, match="explicit QueryClock or cutoff"):
            PublishedPaperInputs(fx.lake_market, day="2026-01-05")

        # Empty control store (no ETFs) -> AppProcessError (86->87)
        fx_empty = build_lake_fixture(tmp_path, name="paper_empty")
        with pytest.raises(AppProcessError, match="lacks ETF instrument identities"):
            PublishedPaperInputs(
                fx_empty.lake_market,
                day="2026-01-05",
                clock=clock,
            )

    def test_assert_usable_all_version_and_watermark_branches(
        self, tmp_path: Path
    ) -> None:
        fx = self._seed_paper_lake(tmp_path, "paper_usable")
        clock = QueryClock.post_close(date(2026, 1, 5))

        # 0. Valid default lake-v2 version id passes assert_usable (143->exit)
        PublishedPaperInputs(
            fx.lake_market,
            day="2026-01-05",
            clock=clock,
        ).assert_usable()

        # 1. Non-lake-v2 version id passes without generation check (119->return)
        custom = PublishedPaperInputs(
            fx.lake_market,
            data_version_id="custom-snapshot-v1",
            day="2026-01-05",
            clock=clock,
        )
        custom.assert_usable()

        # 2. Malformed lake-v2 format (wrong parts & non-int gen) (121->122, 128-129)
        for bad_ver in ("lake-v2:only-two", "lake-v2:etf_bars_nav_daily:gen-abc"):
            bad_inputs = PublishedPaperInputs(
                fx.lake_market,
                data_version_id=bad_ver,
                day="2026-01-05",
                clock=clock,
            )
            with pytest.raises(AppProcessError, match="Malformed Lake v2"):
                bad_inputs.assert_usable()

        # 3. Pinned dataset has no watermark (133->134-138)
        no_wm = PublishedPaperInputs(
            fx.lake_market,
            data_version_id="lake-v2:idx_bars_daily:gen-1",
            day="2026-01-05",
            clock=clock,
        )
        with pytest.raises(AppProcessError, match="has no watermark"):
            no_wm.assert_usable()

        # 4. Pinned dataset (eq_bars_daily) failed while etf_bars_nav_daily is ready
        fx.catalog_store.record_ingestion_run(
            IngestionRunInput(
                wave="daily",
                dataset_key="eq_bars_daily",
                status="failed",
                update_watermark_status="failed",
            )
        )
        pinned_failed = PublishedPaperInputs(
            fx.lake_market,
            data_version_id="lake-v2:eq_bars_daily:gen-0",
            day="2026-01-05",
            clock=clock,
        )
        with pytest.raises(AppProcessError, match="is failed or revoked"):
            pinned_failed.assert_usable()

        # 5. Generation drift on etf_bars_nav_daily (143->144-148)
        drifted = PublishedPaperInputs(
            fx.lake_market,
            data_version_id="lake-v2:etf_bars_nav_daily:gen-999",
            day="2026-01-05",
            clock=clock,
        )
        with pytest.raises(AppProcessError, match="generation drifted"):
            drifted.assert_usable()

        # 6. etf_bars_nav_daily itself failed (117->118)
        fail_lake_dataset(fx, "etf_bars_nav_daily")
        with pytest.raises(
            AppProcessError, match="etf_bars_nav_daily is failed or revoked"
        ):
            custom.assert_usable()

    def test_prices_settlement_rules_market_limit_fallbacks_and_number_errors(
        self, tmp_path: Path
    ) -> None:
        fx = self._seed_paper_lake(tmp_path, "paper_rules")
        clock = QueryClock.post_close(date(2026, 1, 5))
        inputs = PublishedPaperInputs(fx.lake_market, day="2026-01-05", clock=clock)

        # 1. Settlement errors: negative cycle (171) & out-of-calendar cycle (177)
        with pytest.raises(AppProcessError, match="must be non-negative"):
            inputs.settlement_date(-1)
        with pytest.raises(AppProcessError, match="lacks the settlement calendar"):
            inputs.settlement_date(50)

        # 2. Rules errors: absent/delisted (194) and unsupported exchange BSE (198)
        with pytest.raises(AppProcessError, match="absent or inactive"):
            inputs.rules(99_999)
        with pytest.raises(AppProcessError, match="absent or inactive"):
            inputs.rules(13)
        with pytest.raises(AppProcessError, match="Unsupported ETF exchange"):
            inputs.rules(12)

        # 3. Market limit_pct fallbacks:
        #    id=10: row limit_pct=None -> master.limit_pct=0.20 (268->272->273)
        snap_10 = inputs.market(10)
        assert snap_10.limit_up == pytest.approx(4.8)
        assert snap_10.limit_down == pytest.approx(3.2)

        #    id=11: row limit_pct=0.0 (not 0<val<1) and master.limit_pct=None ->
        #    default 0.10 (270->272->274)
        snap_11 = inputs.market(11)
        assert snap_11.limit_up == pytest.approx(2.2)
        assert snap_11.limit_down == pytest.approx(1.8)

        # 4. Invalid valuation price close <= 0 (155->156)
        fx_zero = build_lake_fixture(tmp_path, name="paper_zero")
        seed_weekday_calendar(
            fx_zero.reference_store, date(2026, 1, 1), date(2026, 1, 20)
        )
        seed_instruments(fx_zero.reference_store, [10], asset_class="etf")
        write_etf_bars(
            fx_zero.writer,
            pl.DataFrame(
                {
                    "instrument_id": [10],
                    "trade_date": [date(2026, 1, 5)],
                    "close": [0.0],
                }
            ),
        )
        zero_inputs = PublishedPaperInputs(
            fx_zero.lake_market, day="2026-01-05", clock=clock
        )
        with pytest.raises(AppProcessError, match="valuation price is invalid"):
            zero_inputs.prices()

        # 5. _number validation errors: None/bool (279), non-float string (282-283),
        #    negative/NaN (285)
        with pytest.raises(AppProcessError, match="missing or invalid"):
            _number(None, "open")
        with pytest.raises(AppProcessError, match="missing or invalid"):
            _number(True, "open")
        with pytest.raises(AppProcessError, match="missing or invalid"):
            _number("not-a-float", "open")
        with pytest.raises(AppProcessError, match="is invalid"):
            _number(-1.0, "open")
        with pytest.raises(AppProcessError, match="is invalid"):
            _number(float("nan"), "open")


# ---------------------------------------------------------------------------
# Part 4: published_etf_listings.py
# ---------------------------------------------------------------------------


class TestPublishedEtfListingsCoverage:
    """PIT filtering and empty-schema behavior for read_etf_listings."""

    def test_returns_empty_schema_when_no_etf_visible_at_clock(
        self, tmp_path: Path
    ) -> None:
        fx = build_lake_fixture(tmp_path, name="etf_list_empty")
        # Only a future-listed ETF and a stock exist
        fx.reference_store.upsert_instruments(
            [
                InstrumentMasterRow(
                    instrument_id=1,
                    ts_code="510300.SH",
                    ticker="510300",
                    name="Future ETF",
                    asset_class="etf",
                    exchange="SSE",
                    list_date=date(2026, 6, 1),
                ),
                InstrumentMasterRow(
                    instrument_id=2,
                    ts_code="000001.SZ",
                    ticker="000001",
                    name="Stock",
                    asset_class="stock",
                    exchange="SZSE",
                    list_date=date(2015, 1, 1),
                ),
            ]
        )

        result = read_etf_listings(
            fx.lake_market,
            clock=QueryClock.post_close(date(2026, 1, 5)),
        )

        assert result.is_empty()
        assert result.columns == [
            "instrument_id",
            "ts_code",
            "ticker",
            "name",
            "asset_class",
            "exchange",
            "list_date",
            "delist_date",
            "is_active",
            "etf_category",
            "settlement_cycle",
            "limit_pct",
            "nav_lag_days",
            "data_version_id",
        ]

    def test_filters_visible_active_etfs_sorted_by_instrument_id(
        self, tmp_path: Path
    ) -> None:
        fx = build_lake_fixture(tmp_path, name="etf_list_pit")
        as_of = date(2026, 1, 5)
        fx.reference_store.upsert_instruments(
            [
                InstrumentMasterRow(
                    instrument_id=20,
                    ts_code="510500.SH",
                    ticker="510500",
                    name="Listed On AsOf",
                    asset_class="etf",
                    exchange="SSE",
                    list_date=as_of,
                    delist_date=date(2026, 6, 1),
                    etf_category="broad_index",
                    settlement_cycle=1,
                    price_limit_rate=0.10,
                    nav_lag_days=1,
                ),
                InstrumentMasterRow(
                    instrument_id=10,
                    ts_code="510300.SH",
                    ticker="510300",
                    name="Active ETF",
                    asset_class="etf",
                    exchange="SSE",
                    list_date=date(2015, 1, 1),
                    delist_date=None,
                    etf_category="broad_index",
                    settlement_cycle=1,
                    price_limit_rate=0.10,
                    nav_lag_days=1,
                ),
                InstrumentMasterRow(
                    instrument_id=30,
                    ts_code="510050.SH",
                    ticker="510050",
                    name="Delisted On AsOf",
                    asset_class="etf",
                    exchange="SSE",
                    list_date=date(2010, 1, 1),
                    delist_date=as_of,
                ),
                InstrumentMasterRow(
                    instrument_id=40,
                    ts_code="510880.SH",
                    ticker="510880",
                    name="Future IPO ETF",
                    asset_class="etf",
                    exchange="SSE",
                    list_date=date(2026, 2, 1),
                ),
            ]
        )

        result = read_etf_listings(
            fx.lake_market,
            clock=QueryClock.post_close(as_of),
        )

        assert result["instrument_id"].to_list() == [10, 20]
        assert result["is_active"].to_list() == [True, True]
        assert result["data_version_id"].unique().to_list() == [
            fx.lake_market.version_id("etf_bars_nav_daily")
        ]
