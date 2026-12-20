"""PIT & storage isolation proof: Tier-2.5/3 intraday ops NEVER mutate Tier-1 lake."""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import polars as pl
import pytest
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.config.intraday_cache import IntradayCacheSettings
from ditto_data.intraday_cache import (
    EphemeralLiveStore,
    IntradayBarCacheStore,
    IntradayTickCacheStore,
)
from ditto_data.intraday_cache.protocols import (
    BARS_5M_SCHEMA,
    TICKS_SCHEMA,
    IntradayBarFetchResult,
    IntradayTickFetchResult,
    LiveAuctionData,
    LiveBatchQuote,
    LiveFullQuote,
    LiveMarketStat,
    LiveVolumeComparison,
)
from ditto_data.lake.cache import LakeHotCache
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.reference.store import ReferenceStore
from ditto_kernel.query_clock import QueryClock

CST = ZoneInfo("Asia/Shanghai")


def _lake_file_hashes(lake_root: Path) -> dict[str, str]:
    hashes: dict[str, str] = {}
    for path in sorted(lake_root.rglob("*")):
        if path.is_file():
            rel = path.relative_to(lake_root).as_posix()
            hashes[rel] = hashlib.sha256(path.read_bytes()).hexdigest()
    return hashes


def _build_5m_day(day: date, price: float) -> pl.DataFrame:
    rows: list[dict[str, object]] = []
    cursor = datetime(day.year, day.month, day.day, 9, 30, tzinfo=CST)
    for idx in range(24):
        cursor += timedelta(minutes=5)
        rows.append(
            {
                "bar_end": cursor,
                "trade_date": day,
                "open": price,
                "high": price + 0.1,
                "low": price - 0.1,
                "close": price + 0.05,
                "volume": 10_000.0 + idx * 100.0,
                "amount": (price + 0.05) * (10_000.0 + idx * 100.0),
            }
        )
    return pl.DataFrame(rows, schema=BARS_5M_SCHEMA)


@pytest.mark.pit
def test_intraday_cache_and_live_ops_zero_mutation_to_tier1_lake_and_pit_cutoff(
    tmp_path: Path,
) -> None:
    """Intraday reads/writes leave lake SHA-256 & lake_generation_id untouched."""
    state_root = tmp_path / "state"
    lake_root = tmp_path / "data" / "lake"
    cache_root = tmp_path / "cache" / "intraday"

    reference = ReferenceStore(state_root)
    catalog = LakeCatalogStore(state_root)
    d1, d2 = date(2026, 12, 10), date(2026, 12, 11)
    reference.upsert_trading_calendar("SSE", [(d1, True), (d2, True)])
    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=catalog)
    daily_df = pl.DataFrame(
        {
            "instrument_id": [510300, 510300],
            "trade_date": [d1, d2],
            "ticker": ["510300.SH", "510300.SH"],
            "board": ["main", "main"],
            "open": [4.0, 4.05],
            "high": [4.1, 4.12],
            "low": [3.95, 4.0],
            "close": [4.05, 4.08],
            "pre_close": [3.98, 4.05],
            "volume": [1_000_000.0, 1_100_000.0],
            "amount": [4_050_000.0, 4_488_000.0],
            "adj_factor": [1.0, 2.0],
            "up_limit": [4.4, 4.46],
            "down_limit": [3.6, 3.65],
            "limit_rule": ["NORMAL", "NORMAL"],
            "is_suspended": [False, False],
            "is_st": [False, False],
            "is_limit_up": [False, False],
            "is_limit_down": [False, False],
            "is_one_word_limit": [False, False],
            "adj_status": ["OK", "OK"],
            "source": ["tushare", "tushare"],
        }
    )
    writer.write_partition("eq_bars_daily", daily_df, partition_key="2026")
    gen_before = catalog.latest_generation_id("eq_bars_daily")
    part_gens_before = catalog.partition_generations("eq_bars_daily")
    hashes_before = _lake_file_hashes(lake_root)
    assert hashes_before
    assert gen_before > 0

    reader = LakePartitionReader(lake_root=lake_root)
    lake_query = LakeQueryService(
        cache=LakeHotCache(reader=reader, catalog_store=catalog),
        reference_store=reference,
    )

    class _ReadOnlyAdjBridge:
        def read_adj_factors(
            self, instrument_id: int, *, start_date: date, end_date: date
        ) -> dict[date, float]:
            frame = lake_query.query(
                "eq_bars_daily",
                clock=QueryClock.post_close(end_date),
                instrument_ids=[instrument_id],
                start_date=start_date,
                end_date=end_date,
            )
            return {
                row["trade_date"]: float(row["adj_factor"])
                for row in frame.select("trade_date", "adj_factor").iter_rows(
                    named=True
                )
            }

    now_cst = datetime(2026, 12, 11, 15, 10, tzinfo=CST)
    all_5m = pl.concat([_build_5m_day(d1, 8.0), _build_5m_day(d2, 4.08)])

    class _StubSource:
        def fetch_5m_bars(
            self, symbol: str, *, count: int = 800, now_cst: datetime | None = None
        ) -> IntradayBarFetchResult:
            return IntradayBarFetchResult(
                closed_bars=all_5m,
                in_progress_bar=None,
                source="eltdx",
                fetched_at=now_cst or datetime(2026, 12, 11, 15, 10, tzinfo=CST),
            )

        def fetch_history_ticks(
            self,
            symbol: str,
            trade_date: date,
            *,
            asset_class: str = "stock",
            ref_price: float | None = None,
        ) -> IntradayTickFetchResult:
            return IntradayTickFetchResult(
                ticks=pl.DataFrame(
                    [
                        {
                            "trade_date": trade_date,
                            "time_label": "09:31",
                            "time_minutes": 571,
                            "price": 4.08,
                            "volume": 10_000.0,
                            "amount": 40_800.0,
                            "side": "buy",
                            "order_count": 4,
                        }
                    ],
                    schema=TICKS_SCHEMA,
                ),
                scale_normalized=1.0,
                source="eltdx",
                fetched_at=now_cst,
            )

        def fetch_today_ticks(
            self,
            symbol: str,
            *,
            asset_class: str = "stock",
            ref_price: float | None = None,
        ) -> IntradayTickFetchResult:
            return self.fetch_history_ticks(symbol, d2)

        def fetch_batch_quotes(
            self, symbols: Sequence[str]
        ) -> dict[str, LiveBatchQuote]:
            return {
                s: LiveBatchQuote(
                    s, 4.08, 4.05, 4.05, 4.1, 4.04, 0.74, 1e6, 4.08e6, 4e5, 6e5, now_cst
                )
                for s in symbols
            }

        def fetch_full_quotes(self, symbols: Sequence[str]) -> dict[str, LiveFullQuote]:
            return {}

        def fetch_auction_data(
            self,
            symbol: str,
            *,
            trade_date: date | None = None,
            asset_class: str = "stock",
            ref_price: float | None = None,
        ) -> LiveAuctionData:
            return LiveAuctionData(
                symbol, d2, 4.05, 4.06, 10_000.0, 40_600.0, 0.25, (), 1.0, True, now_cst
            )

        def fetch_market_stat(self) -> LiveMarketStat:
            return LiveMarketStat(1, 1, 0, 0, 2, 1.0, 1.0, 1.0, 0, 0, now_cst)

        def fetch_volume_comparison(self, symbol: str) -> LiveVolumeComparison:
            return LiveVolumeComparison(symbol, (), now_cst)

        def fetch_suspended_codes(self) -> frozenset[str]:
            return frozenset()

        def fetch_st_codes(self) -> frozenset[str]:
            return frozenset()

    settings = IntradayCacheSettings(cache_dir=cache_root)
    stub = _StubSource()
    bar_store = IntradayBarCacheStore(
        settings=settings,
        primary_source=stub,
        adj_factor_reader=_ReadOnlyAdjBridge(),
        cst_clock=lambda: now_cst,
    )
    tick_store = IntradayTickCacheStore(
        settings=settings,
        source=stub,
        cst_clock=lambda: now_cst,
    )
    live_store = EphemeralLiveStore(
        settings=settings,
        source=stub,
        cst_clock=lambda: now_cst,
    )

    qfq_resp = bar_store.get_bars(
        instrument_id=510300,
        symbol="510300.SH",
        period="15m",
        adjustment="qfq",
        as_of_date=d2,
        refresh=True,
    )
    assert qfq_resp.bars.height == 16  # 8 morning bars/day * 2 days
    # Day 1 open (8.0) scaled by 1.0 / 2.0 = 4.0 under QFQ anchored at d2
    assert qfq_resp.bars["open"][0] == pytest.approx(4.0)

    # Future-sentinel check: historical as_of_date=d1 MUST exclude ALL d2 bars!
    hist_d1 = bar_store.get_bars(
        instrument_id=510300,
        symbol="510300.SH",
        period="5m",
        adjustment="none",
        as_of_date=d1,
        refresh=False,
    )
    assert hist_d1.bars["trade_date"].unique().to_list() == [d1]

    tick_store.get_ticks(510300, "510300.SH", d1)
    live_store.get_batch_quotes(["510300.SH"])
    live_store.get_market_stat()

    # Assert ZERO mutation to Tier-1 Lake SHA-256 and lake_generation_id!
    assert _lake_file_hashes(lake_root) == hashes_before
    assert catalog.latest_generation_id("eq_bars_daily") == gen_before
    assert catalog.partition_generations("eq_bars_daily") == part_gens_before
