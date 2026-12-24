"""Stream 4 unit coverage for market_chart."""

from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path

import polars as pl
import pytest
from ditto_application.exceptions import AppQueryError
from ditto_application.queries import market_chart as mc_mod
from ditto_application.queries.market_chart import (
    MarketChartQueryFacade,
    MarketChartRequest,
)
from ditto_kernel.query_clock import QueryClock
from packages.application.tests.lake_v2_test_support import (
    build_lake_fixture,
    seed_instruments,
    seed_weekday_calendar,
    write_equity_bars,
    write_etf_bars,
)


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
        facade = MarketChartQueryFacade(fx.lake_market, market=None)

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
