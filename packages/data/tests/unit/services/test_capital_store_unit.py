"""Unit tests for CapitalStore Lake v2 ordering and PIT visibility."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import polars as pl
import pytest
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.lake.cache import LakeHotCache
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.reference.store import ReferenceStore
from ditto_data.services.capital_store import CapitalStore
from ditto_kernel.query_clock import QueryClock


@pytest.mark.unit
@pytest.mark.pit
def test_capital_store_margin_and_pledge_sorted_newest_first(tmp_path: Path) -> None:
    """Margin trading and pledge ratio rows must be ordered newest trade_date first."""
    ref_store = ReferenceStore(tmp_path / "state")
    cat_store = LakeCatalogStore(tmp_path / "state")
    cal_days: list[tuple[date, bool]] = []
    cur = date(2026, 10, 1)
    while cur <= date(2026, 11, 15):
        cal_days.append((cur, cur.weekday() < 5))
        cur += timedelta(days=1)
    ref_store.upsert_trading_calendar("SSE", cal_days)

    lake_root = tmp_path / "lake"
    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=cat_store)
    reader = LakePartitionReader(lake_root=lake_root)
    query_svc = LakeQueryService(
        cache=LakeHotCache(reader=reader, catalog_store=cat_store),
        reference_store=ref_store,
    )

    margin_days = [
        d
        for d, is_open in cal_days
        if is_open and date(2026, 10, 19) <= d <= date(2026, 11, 3)
    ]
    pledge_days = [date(2026, 10, 9), date(2026, 10, 16), date(2026, 10, 23)]
    margin_frame = pl.DataFrame(
        {
            "instrument_id": [1] * len(margin_days),
            "trade_date": margin_days,
            "available_date": [d + timedelta(days=1) for d in margin_days],
            "margin_buy_balance": [1e8 + float(i) for i in range(len(margin_days))],
            "short_sell_balance": [None] * len(margin_days),
            "margin_buy_amount": [None] * len(margin_days),
            "short_sell_volume": [None] * len(margin_days),
        },
        schema_overrides={
            "margin_buy_balance": pl.Float64,
            "short_sell_balance": pl.Float64,
            "margin_buy_amount": pl.Float64,
            "short_sell_volume": pl.Float64,
        },
    )
    pledge_frame = pl.DataFrame(
        {
            "instrument_id": [1] * len(pledge_days),
            "trade_date": pledge_days,
            "available_date": [d + timedelta(days=1) for d in pledge_days],
            "pledge_ratio": [0.050, 0.065, 0.082],
            "total_shares": [1000.0] * len(pledge_days),
        },
        schema_overrides={
            "pledge_ratio": pl.Float64,
            "total_shares": pl.Float64,
        },
    )
    writer.write_partition("eq_margin_daily", margin_frame, partition_key="2026")
    writer.write_partition(
        "corp_equity_pledge_weekly", pledge_frame, partition_key="2026"
    )

    capital_store = CapitalStore(lake_query=query_svc, catalog_store=cat_store)
    clock = QueryClock.post_close(date(2026, 11, 6))

    margin_df = capital_store.get_margin_trading(
        clock=clock,
        instrument_ids=[1],
        start=date(2026, 10, 19),
        end=date(2026, 11, 6),
    )
    assert margin_df.height == len(margin_days)
    assert margin_df["trade_date"].to_list() == sorted(margin_days, reverse=True)
    # First 10 rows are the newest 10 sessions (matching instrument-chart slice(0, 10))
    assert margin_df.head(10)["trade_date"][0] == date(2026, 11, 3)
    assert date(2026, 10, 19) not in margin_df.head(10)["trade_date"].to_list()

    pledge_df = capital_store.get_pledge_ratio(
        clock=clock,
        instrument_ids=[1],
    )
    assert pledge_df["trade_date"].to_list() == [
        date(2026, 10, 23),
        date(2026, 10, 16),
        date(2026, 10, 9),
    ]
    assert pledge_df.head(1)["pledge_ratio"].item() == pytest.approx(0.082)
