"""Unit & PIT tests for WatchlistQuotesQueryService (Lake v2 + QueryClock)."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
from typing import Any, cast

import polars as pl
import pytest
from ditto_application.queries.metadata import MetadataQueryFacade
from ditto_application.queries.watchlist_quotes import WatchlistQuotesQueryService
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.lake.cache import LakeHotCache
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.reference.store import ReferenceStore
from ditto_data.services.lake_market import LakeMarketReader
from ditto_kernel.query_clock import QueryClock
from ditto_kernel.reference import InstrumentMasterRow


def _build_lake_reader(
    tmp_path: Path,
) -> tuple[ReferenceStore, LakePartitionWriter, LakeMarketReader]:
    store = ReferenceStore(tmp_path / "state")
    cat_store = LakeCatalogStore(tmp_path / "state")
    days: list[tuple[date, bool]] = []
    curr = date(2026, 6, 1)
    while curr <= date(2026, 11, 20):
        days.append((curr, curr.weekday() < 5))
        curr += timedelta(days=1)
    store.upsert_trading_calendar("SSE", days)
    lake_root = tmp_path / "data" / "lake"
    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=cat_store)
    reader = LakePartitionReader(lake_root=lake_root)
    cache = LakeHotCache(reader=reader, catalog_store=cat_store)
    query_svc = LakeQueryService(cache=cache, reference_store=store)
    return (
        store,
        writer,
        LakeMarketReader(
            lake_query=query_svc, reference_store=store, catalog_store=cat_store
        ),
    )


def _eq_row(iid: int, ts_code: str, td: date, close: float) -> dict[str, object]:
    return {
        "instrument_id": iid,
        "trade_date": td,
        "ticker": ts_code,
        "board": "main",
        "open": close,
        "high": close,
        "low": close,
        "close": close,
        "pre_close": close,
        "volume": 100_000.0,
        "amount": 1_000_000.0,
        "adj_factor": 1.0,
        "up_limit": close * 1.1,
        "down_limit": close * 0.9,
        "limit_rule": "10pct",
        "is_suspended": False,
        "is_st": False,
        "is_limit_up": False,
        "is_limit_down": False,
        "is_one_word_limit": False,
        "adj_status": "OK",
        "source": "tushare",
    }


def _etf_row(iid: int, ts_code: str, td: date, close: float) -> dict[str, object]:
    return {
        "instrument_id": iid,
        "trade_date": td,
        "ticker": ts_code,
        "etf_category": "broad_equity",
        "open": close,
        "high": close,
        "low": close,
        "close": close,
        "pre_close": close,
        "volume": 100_000.0,
        "amount": 1_000_000.0,
        "adj_factor": 1.0,
        "adj_status": "OK",
        "unit_nav": close,
        "accum_nav": close,
        "nav_as_of_date": td,
        "nav_available_date": td,
        "nav_premium_rate": 0.0,
        "lagged_premium_rate": 0.0,
        "fund_shares": 1e8,
        "share_as_of_date": td,
        "share_change_1d": 0.0,
        "est_net_flow_cny": 0.0,
        "settlement_cycle": 1,
        "price_limit_rate": 0.10,
        "source": "tushare",
    }


class _StubMetadataFacade:
    def __init__(self, instruments: dict[int, dict[str, Any]]) -> None:
        self._instruments = instruments

    def get_instrument(self, instrument_id: int) -> dict[str, Any] | None:
        return self._instruments.get(instrument_id)


@pytest.mark.unit
@pytest.mark.pit
def test_watchlist_quotes_mixed_date_and_common_date_modes_no_zero_fill(
    tmp_path: Path,
) -> None:
    """local-129 3-instrument scenario: Wed Stock, Tue ETF, Mon-only ETF."""
    wed = date(2026, 6, 10)
    tue = date(2026, 6, 9)
    mon = date(2026, 6, 8)
    fri = date(2026, 6, 5)

    store, writer, lake_market = _build_lake_reader(tmp_path)
    store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=1,
                ts_code="000001.SZ",
                ticker="000001",
                name="平安银行",
                asset_class="stock",
                exchange="SZSE",
            ),
            InstrumentMasterRow(
                instrument_id=2_000_001,
                ts_code="510300.SH",
                ticker="510300",
                name="沪深300ETF",
                asset_class="etf",
                exchange="SSE",
            ),
            InstrumentMasterRow(
                instrument_id=2_000_002,
                ts_code="513100.SH",
                ticker="513100",
                name="纳指ETF",
                asset_class="etf",
                exchange="SSE",
            ),
        ]
    )
    writer.write_partition(
        "eq_bars_daily",
        pl.DataFrame(
            [
                _eq_row(1, "000001.SZ", mon, 10.0),
                _eq_row(1, "000001.SZ", tue, 10.5),
                _eq_row(1, "000001.SZ", wed, 11.0),
            ]
        ),
        partition_key="2026",
    )
    writer.write_partition(
        "etf_bars_nav_daily",
        pl.DataFrame(
            [
                _etf_row(2_000_001, "510300.SH", mon, 4.0),
                _etf_row(2_000_001, "510300.SH", tue, 4.2),
                _etf_row(2_000_002, "513100.SH", fri, 1.0),
                _etf_row(2_000_002, "513100.SH", mon, 1.05),
            ]
        ),
        partition_key="2026",
    )

    svc = WatchlistQuotesQueryService(lake_market=lake_market)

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
def test_watchlist_quotes_skips_unknown_instruments_and_handles_empty_lake(
    tmp_path: Path,
) -> None:
    """Unknown instrument IDs fail closed without fabricating stock history."""
    wed = date(2026, 6, 10)
    store, writer, lake_market = _build_lake_reader(tmp_path / "populated")
    store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=1,
                ts_code="000001.SZ",
                ticker="000001",
                name="平安银行",
                asset_class="stock",
                exchange="SZSE",
            )
        ]
    )
    writer.write_partition(
        "eq_bars_daily",
        pl.DataFrame([_eq_row(1, "000001.SZ", wed, 11.0)]),
        partition_key="2026",
    )

    svc = WatchlistQuotesQueryService(
        lake_market=lake_market,
        metadata_facade=cast(MetadataQueryFacade, _StubMetadataFacade({})),
    )

    view = svc.get_quotes(instrument_ids=[1, 9_999_999], mode="latest")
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

    empty_store, _empty_writer, empty_lake = _build_lake_reader(tmp_path / "empty")
    empty_store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=1,
                ts_code="000001.SZ",
                ticker="000001",
                name="平安银行",
                asset_class="stock",
                exchange="SZSE",
            )
        ]
    )
    no_bars_svc = WatchlistQuotesQueryService(lake_market=empty_lake)
    no_bars_view = no_bars_svc.get_quotes(instrument_ids=[1], mode="latest")
    assert no_bars_view.items[0].missing_reason == "NO_HISTORY"


@pytest.mark.unit
@pytest.mark.pit
def test_watchlist_quotes_lake_v2_pit_future_sentinel_and_missing_etf_isolation(
    tmp_path: Path,
) -> None:
    """Lake v2 path handles non-legacy IDs, future sentinels, and missing ETF table."""
    mon = date(2026, 11, 9)
    tue = date(2026, 11, 10)
    wed_future = date(2026, 11, 11)

    store, writer, lake_market = _build_lake_reader(tmp_path)
    store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=4_000_001,
                ts_code="600779.SH",
                ticker="600779",
                name="样本股",
                asset_class="stock",
                exchange="SSE",
            ),
            InstrumentMasterRow(
                instrument_id=4_100_001,
                ts_code="510888.SH",
                ticker="510888",
                name="样本ETF",
                asset_class="etf",
                exchange="SSE",
            ),
        ]
    )
    writer.write_partition(
        "eq_bars_daily",
        pl.DataFrame(
            [
                _eq_row(4_000_001, "600779.SH", mon, 100.0),
                _eq_row(4_000_001, "600779.SH", tue, 105.0),
                _eq_row(4_000_001, "600779.SH", wed_future, 999_999.0),
            ]
        ),
        partition_key="2026",
    )

    svc = WatchlistQuotesQueryService(lake_market=lake_market)

    # 1) Missing etf_bars_nav_daily table does not abort stock batch
    # (fails closed per asset class).
    stock_only = svc.get_quotes(
        instrument_ids=[4_000_001, 4_100_001],
        mode="latest",
        clock=QueryClock.post_close(tue),
    )
    so_map = {item.instrument_id: item for item in stock_only.items}
    assert so_map[4_000_001].quote_date == tue
    assert so_map[4_000_001].close == pytest.approx(105.0)
    assert so_map[4_000_001].change_pct == pytest.approx(0.05)
    assert so_map[4_100_001].close is None
    assert so_map[4_100_001].missing_reason == "NO_HISTORY"

    # 2) Write ETF partition + verify POST_CLOSE(Tue) excludes Wed sentinel (999_999.0)
    writer.write_partition(
        "etf_bars_nav_daily",
        pl.DataFrame(
            [
                _etf_row(4_100_001, "510888.SH", mon, 4.0),
                _etf_row(4_100_001, "510888.SH", tue, 4.2),
            ]
        ),
        partition_key="2026",
    )
    tue_post = svc.get_quotes(
        instrument_ids=[4_000_001, 4_100_001],
        mode="latest",
        clock=QueryClock.post_close(tue),
    )
    tue_map = {item.instrument_id: item for item in tue_post.items}
    assert tue_map[4_000_001].close == pytest.approx(105.0)
    assert tue_map[4_100_001].close == pytest.approx(4.2)

    # 3) PRE_OPEN(Tue) sees Mon only (excludes Tue and Wed)
    tue_pre = svc.get_quotes(
        instrument_ids=[4_000_001],
        mode="latest",
        clock=QueryClock.pre_open(tue),
    )
    assert tue_pre.items[0].quote_date == mon
    assert tue_pre.items[0].close == pytest.approx(100.0)

    # 4) Default display mode (clock=None) resolves from committed watermark (Wed)
    live_view = svc.get_quotes(instrument_ids=[4_000_001], mode="latest")
    assert live_view.items[0].quote_date == wed_future
    assert live_view.items[0].close == pytest.approx(999_999.0)
