"""Unit & PIT tests for WatchlistQuotesQueryService (local-129)."""

from __future__ import annotations

from datetime import date
from typing import Any, cast

import polars as pl
import pytest
from ditto_application.queries.market import MarketQueryFacade
from ditto_application.queries.metadata import MetadataQueryFacade
from ditto_application.queries.watchlist_quotes import WatchlistQuotesQueryService
from ditto_kernel.query_clock import QueryClock


class _StubMarketFacade:
    def __init__(self, bars: pl.DataFrame) -> None:
        self._bars = bars
        self.requested_ids: list[list[int]] = []

    def find_bars(
        self,
        *,
        instrument_ids: list[int] | None = None,
        start: str | None = None,
        end: str | None = None,
        adj: str = "none",
        market_wide: bool = False,
        asset_class: str | None = None,
        allow_experimental_data: bool = False,
        limit: int | None = None,
        released: bool = False,
    ) -> pl.DataFrame:
        self.requested_ids.append(list(instrument_ids or []))
        df = self._bars
        if instrument_ids:
            df = df.filter(pl.col("instrument_id").is_in(instrument_ids))
        if start:
            df = df.filter(pl.col("trade_date") >= date.fromisoformat(start))
        if end:
            df = df.filter(pl.col("trade_date") <= date.fromisoformat(end))
        return df


class _StubMetadataFacade:
    def __init__(self, instruments: dict[int, dict[str, Any]]) -> None:
        self._instruments = instruments

    def get_instrument(self, instrument_id: int) -> dict[str, Any] | None:
        return self._instruments.get(instrument_id)


@pytest.mark.unit
@pytest.mark.pit
def test_watchlist_quotes_mixed_date_and_common_date_modes_no_zero_fill() -> None:
    """local-129 3-instrument scenario: Wed Stock, Tue ETF, Mon-only ETF."""
    wed = date(2026, 6, 10)
    tue = date(2026, 6, 9)
    mon = date(2026, 6, 8)
    fri = date(2026, 6, 5)

    bars = pl.DataFrame(
        {
            "instrument_id": [1, 1, 1, 2_000_001, 2_000_001, 2_000_002, 2_000_002],
            "trade_date": [mon, tue, wed, mon, tue, fri, mon],
            "close": [10.0, 10.5, 11.0, 4.0, 4.2, 1.0, 1.05],
        }
    )
    instruments = {
        1: {
            "instrument_id": 1,
            "ticker": "000001",
            "name": "平安银行",
            "asset_class": "stock",
            "exchange": "SZSE",
        },
        2_000_001: {
            "instrument_id": 2_000_001,
            "ticker": "510300",
            "name": "沪深300ETF",
            "asset_class": "etf",
            "exchange": "SSE",
        },
        2_000_002: {
            "instrument_id": 2_000_002,
            "ticker": "513100",
            "name": "纳指ETF",
            "asset_class": "etf",
            "exchange": "SSE",
        },
    }

    market_stub = _StubMarketFacade(bars)
    svc = WatchlistQuotesQueryService(
        market_facade=cast(MarketQueryFacade, market_stub),
        metadata_facade=cast(MetadataQueryFacade, _StubMetadataFacade(instruments)),
    )

    # 1) Latest-per-instrument mode: independent stock vs etf dates + waiting_update
    latest = svc.get_quotes(
        instrument_ids=[1, 2_000_001, 2_000_002],
        mode="latest",
    )
    assert latest.asset_class_latest_dates["stock"] == wed
    assert latest.asset_class_latest_dates["etf"] == tue
    assert latest.common_trade_date == tue

    by_id = {item.instrument_id: item for item in latest.items}
    assert by_id[1].quote_date == wed
    assert by_id[1].close == pytest.approx(11.0)
    assert by_id[1].waiting_update is False
    # ETF1 (Tue) lags behind market latest (Wed stock) -> waiting_update=True
    assert by_id[2_000_001].quote_date == tue
    assert by_id[2_000_001].close == pytest.approx(4.2)
    assert by_id[2_000_001].waiting_update is True
    # Mon-only ETF lags behind both ETF latest (Tue) and market latest (Wed)
    assert by_id[2_000_002].quote_date == mon
    assert by_id[2_000_002].close == pytest.approx(1.05)
    assert by_id[2_000_002].waiting_update is True

    # 2) Common-date mode (Tue): Stock Tue 10.5, ETF1 Tue 4.2,
    #    ETF2 has NO bar on Tue -> explicit missing_reason (never 0 or Mon fallback).
    common = svc.get_quotes(
        instrument_ids=[1, 2_000_001, 2_000_002],
        mode="common_date",
    )
    assert common.common_trade_date == tue
    common_by_id = {item.instrument_id: item for item in common.items}
    assert common_by_id[1].quote_date == tue
    assert common_by_id[1].close == pytest.approx(10.5)
    assert common_by_id[2_000_001].quote_date == tue
    assert common_by_id[2_000_001].close == pytest.approx(4.2)
    assert common_by_id[2_000_002].quote_date is None
    assert common_by_id[2_000_002].close is None
    assert common_by_id[2_000_002].change is None
    assert common_by_id[2_000_002].missing_reason == "NO_QUOTE_ON_DATE"

    # 3) QueryClock PRE_OPEN(Wed) masks Wed's close strictly (< Wed -> Tue)
    pre_open_wed = svc.get_quotes(
        instrument_ids=[1, 2_000_001],
        mode="latest",
        clock=QueryClock(as_of_date=wed, phase="PRE_OPEN"),
    )
    pre_by_id = {item.instrument_id: item for item in pre_open_wed.items}
    assert pre_by_id[1].quote_date == tue
    assert pre_by_id[1].close == pytest.approx(10.5)
    assert pre_by_id[2_000_001].waiting_update is False


@pytest.mark.unit
def test_watchlist_quotes_skips_unknown_instruments_without_calling_find_bars() -> None:
    """Unknown instrument IDs must not be bucketed as 'stock' or passed to find_bars."""
    wed = date(2026, 6, 10)
    bars = pl.DataFrame(
        {
            "instrument_id": [1],
            "trade_date": [wed],
            "close": [11.0],
        }
    )
    instruments = {
        1: {
            "instrument_id": 1,
            "ticker": "000001",
            "name": "平安银行",
            "asset_class": "stock",
            "exchange": "SZSE",
        },
    }
    market_stub = _StubMarketFacade(bars)
    svc = WatchlistQuotesQueryService(
        market_facade=cast(MarketQueryFacade, market_stub),
        metadata_facade=cast(MetadataQueryFacade, _StubMetadataFacade(instruments)),
    )

    view = svc.get_quotes(instrument_ids=[1, 9_999_999], mode="latest")
    # 9_999_999 MUST NOT have been passed to find_bars!
    assert all(9_999_999 not in batch for batch in market_stub.requested_ids)
    by_id = {item.instrument_id: item for item in view.items}
    assert by_id[9_999_999].asset_class == "unknown"
    assert by_id[9_999_999].close is None
    assert by_id[9_999_999].missing_reason == "NO_HISTORY"
    assert "unknown" not in view.asset_class_latest_dates

    # Empty instrument list & explicit target_date & known instrument with no bars
    empty_view = svc.get_quotes(instrument_ids=[], mode="latest")
    assert empty_view.items == ()
    assert empty_view.common_trade_date is None

    explicit_common = svc.get_quotes(
        instrument_ids=[1], mode="common_date", target_date=date(2026, 6, 9)
    )
    assert explicit_common.common_trade_date == date(2026, 6, 9)
    assert explicit_common.items[0].missing_reason == "NO_QUOTE_ON_DATE"

    no_bars_svc = WatchlistQuotesQueryService(
        market_facade=cast(MarketQueryFacade, _StubMarketFacade(bars.head(0))),
        metadata_facade=cast(MetadataQueryFacade, _StubMetadataFacade(instruments)),
    )
    no_bars_view = no_bars_svc.get_quotes(instrument_ids=[1], mode="latest")
    assert no_bars_view.items[0].missing_reason == "NO_HISTORY"
