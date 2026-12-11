"""Unit & PIT tests for WatchlistQuotesQueryService (local-129)."""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any, cast

import polars as pl
import pytest
from ditto_application.canonical_market import CanonicalMarket
from ditto_application.exceptions import AppQueryError
from ditto_application.published_history import ETF_CHART_SCOPE
from ditto_application.queries.market import MarketQueryFacade
from ditto_application.queries.metadata import MetadataQueryFacade
from ditto_application.queries.watchlist_quotes import WatchlistQuotesQueryService
from ditto_data.services.canonical_data import CanonicalDataService, CanonicalRead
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


class _FakeCanonicalMarket:
    """In-memory canonical market stand-in for PIT & cutoff tests."""

    def __init__(self, frame: pl.DataFrame, *, released: bool) -> None:
        self._frame = frame
        self.released = released

    def prices(self, query: CanonicalRead) -> pl.DataFrame:
        df = self._frame
        if query.instrument_ids:
            df = df.filter(pl.col("instrument_id").is_in(list(query.instrument_ids)))
        if query.end is not None:
            df = df.filter(pl.col("trade_date") <= query.end)
        return df


class _StubCanonicalService:
    """Minimal CanonicalDataService stand-in exposing scope publication status."""

    def __init__(
        self,
        *,
        current_scopes: set[str] | None = None,
        baseline_scopes: set[str] | None = None,
    ) -> None:
        self.current_scopes = set(current_scopes or set())
        self.baseline_scopes = set(baseline_scopes or set())

    def workstation_baseline(self) -> Any:
        if not self.baseline_scopes:
            return None

        class _Baseline:
            def __init__(self, scopes: set[str]) -> None:
                self.version_ids = dict.fromkeys(scopes, "a" * 64)

        return _Baseline(self.baseline_scopes)

    def current_version_id(self, scope_key: str) -> str | None:
        return "a" * 64 if scope_key in self.current_scopes else None


@pytest.mark.unit
@pytest.mark.pit
def test_watchlist_quotes_canonical_pit_future_sentinel_and_fail_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Canonical stock/ETF path handles non-legacy IDs, PIT cutoffs, and fail-closed."""
    tue = date(2026, 11, 9)
    wed = date(2026, 11, 10)
    thu_future = date(2026, 11, 11)
    # Non-legacy IDs (e.g. 4_000_001 / 4_100_001) plus a future sentinel row.
    stock_frame = pl.DataFrame(
        {
            "instrument_id": [4_000_001, 4_000_001, 4_000_001],
            "trade_date": [tue, wed, thu_future],
            "close": [100.0, 105.0, 999999.0],
        }
    )
    etf_frame = pl.DataFrame(
        {
            "instrument_id": [4_100_001, 4_100_001],
            "trade_date": [tue, wed],
            "close": [4.0, 4.2],
        }
    )
    instruments = {
        4_000_001: {
            "instrument_id": 4_000_001,
            "ticker": "600779",
            "name": "样本股",
            "asset_class": "stock",
        },
        4_100_001: {
            "instrument_id": 4_100_001,
            "ticker": "510888",
            "name": "样本ETF",
            "asset_class": "etf",
        },
    }
    bound_calls: list[tuple[str, datetime, bool]] = []
    release_built_at = datetime(2026, 11, 10, 15, 30, tzinfo=UTC)

    def _fake_bind(
        cls: type[CanonicalMarket],
        service: CanonicalDataService,
        cutoff: datetime,
        *,
        asset_class: str = "stock",
        anchor: object = None,
        released: bool = False,
    ) -> _FakeCanonicalMarket:
        _ = (cls, service, anchor)
        bound_calls.append((asset_class, cutoff, released))
        if cutoff < release_built_at:
            raise ValueError(
                "market publication is not visible at the requested cutoff"
            )
        frame = etf_frame if asset_class == "etf" else stock_frame
        return _FakeCanonicalMarket(frame, released=released)

    monkeypatch.setattr(CanonicalMarket, "bind", classmethod(_fake_bind))
    legacy_sentinel = pl.DataFrame(
        {
            "instrument_id": [4_000_001],
            "trade_date": [tue],
            "close": [777777.0],
        }
    )
    market_stub = _StubMarketFacade(legacy_sentinel)
    canonical_stub = _StubCanonicalService(
        current_scopes={ETF_CHART_SCOPE},
        baseline_scopes={"csi_a_share"},
    )
    svc = WatchlistQuotesQueryService(
        market_facade=cast(MarketQueryFacade, market_stub),
        metadata_facade=cast(MetadataQueryFacade, _StubMetadataFacade(instruments)),
        canonical=cast(CanonicalDataService, canonical_stub),
    )

    # 1) Historical POST_CLOSE(Wed): exclude Thu sentinel (999999.0), include Wed.
    wed_post = svc.get_quotes(
        instrument_ids=[4_000_001, 4_100_001],
        mode="latest",
        clock=QueryClock(as_of_date=wed, phase="POST_CLOSE"),
    )
    wed_by_id = {item.instrument_id: item for item in wed_post.items}
    assert wed_by_id[4_000_001].quote_date == wed
    assert wed_by_id[4_000_001].close == pytest.approx(105.0)
    assert wed_by_id[4_000_001].change_pct == pytest.approx(0.05)
    assert wed_by_id[4_100_001].quote_date == wed
    assert wed_by_id[4_100_001].close == pytest.approx(4.2)
    assert market_stub.requested_ids == []

    # 2) Cutoff predating canonical release fails closed (no legacy 777777.0 leak).
    early_pre = svc.get_quotes(
        instrument_ids=[4_000_001],
        mode="latest",
        clock=QueryClock(as_of_date=wed, phase="PRE_OPEN"),
    )
    assert early_pre.items[0].close is None
    assert early_pre.items[0].missing_reason == "NO_HISTORY"
    assert market_stub.requested_ids == []

    # 3) Live display mode (clock=None) binds with released=True.
    bound_calls.clear()
    live_view = svc.get_quotes(instrument_ids=[4_000_001], mode="latest")
    assert bound_calls[0][2] is True
    assert live_view.items[0].close == pytest.approx(999999.0)

    # 4) Without a canonical publication, fall back only to legacy range-valid IDs.
    canonical_stub.baseline_scopes.clear()
    canonical_stub.current_scopes.clear()
    fallback_view = svc.get_quotes(instrument_ids=[4_000_001], mode="latest")
    assert fallback_view.items[0].missing_reason == "NO_HISTORY"
    assert market_stub.requested_ids == []


@pytest.mark.unit
def test_watchlist_quotes_missing_etf_canonical_does_not_abort_stock_batch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Missing etf_market_chart fails closed without calling find_bars."""
    tue = date(2026, 11, 9)
    wed = date(2026, 11, 10)
    stock_frame = pl.DataFrame(
        {
            "instrument_id": [1_000_001, 1_000_001],
            "trade_date": [tue, wed],
            "close": [10.0, 10.5],
        }
    )
    instruments = {
        1_000_001: {
            "instrument_id": 1_000_001,
            "ticker": "000001",
            "name": "平安银行",
            "asset_class": "stock",
        },
        2_000_001: {
            "instrument_id": 2_000_001,
            "ticker": "510300",
            "name": "沪深300ETF",
            "asset_class": "etf",
        },
    }

    class _StrictEtfMarketFacade(_StubMarketFacade):
        def find_bars(self, **kwargs: Any) -> pl.DataFrame:
            if kwargs.get("asset_class") == "etf":
                msg = "no completed canonical data; prepare data first"
                raise AppQueryError(msg)
            return super().find_bars(**kwargs)

    def _stock_only_bind(
        cls: type[CanonicalMarket],
        service: CanonicalDataService,
        cutoff: datetime,
        *,
        asset_class: str = "stock",
        anchor: object = None,
        released: bool = False,
    ) -> _FakeCanonicalMarket:
        _ = (cls, service, cutoff, anchor)
        assert asset_class == "stock"
        return _FakeCanonicalMarket(stock_frame, released=released)

    monkeypatch.setattr(CanonicalMarket, "bind", classmethod(_stock_only_bind))
    canonical_stub = _StubCanonicalService(baseline_scopes={"csi_a_share"})
    svc = WatchlistQuotesQueryService(
        market_facade=cast(MarketQueryFacade, _StrictEtfMarketFacade(stock_frame)),
        metadata_facade=cast(MetadataQueryFacade, _StubMetadataFacade(instruments)),
        canonical=cast(CanonicalDataService, canonical_stub),
    )

    view = svc.get_quotes(instrument_ids=[1_000_001, 2_000_001], mode="latest")
    by_id = {item.instrument_id: item for item in view.items}
    assert by_id[1_000_001].close == pytest.approx(10.5)
    assert by_id[1_000_001].quote_date == wed
    assert by_id[2_000_001].close is None
    assert by_id[2_000_001].missing_reason == "NO_HISTORY"
