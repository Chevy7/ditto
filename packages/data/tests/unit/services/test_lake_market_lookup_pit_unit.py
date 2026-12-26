"""PIT phase-propagation & future-sentinel tests for lake_market_lookup."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import polars as pl
import pytest
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.lake.cache import LakeHotCache
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.reference.store import ReferenceStore
from ditto_data.services.lake_market_lookup import (
    load_adjusted_close_series,
    load_adv_20_cny_map,
    load_close_prices_on,
    load_cne6_lite_market_panel,
    load_industry_history_intervals,
    load_industry_map,
    load_market_cap_cny_map,
    load_raw_close_series,
)
from ditto_kernel.identity import InstrumentId
from ditto_kernel.query_clock import QueryClock
from ditto_kernel.reference import InstrumentMasterRow


def _seed_pit_lake(tmp_path: Path) -> tuple[LakeQueryService, date, date, date]:
    d1 = date(2026, 6, 8)
    d2 = date(2026, 6, 9)
    d3 = date(2026, 6, 10)  # future sentinel relative to d2

    ref = ReferenceStore(tmp_path / "state")
    ref.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=101,
                vendor_code="600519.SH",
                ticker="600519",
                name="贵州茅台",
                asset_class="stock",
                exchange="SSE",
                board="main",
                list_date=date(2001, 8, 27),
            ),
            InstrumentMasterRow(
                instrument_id=300001,
                vendor_code="000300.SH",
                ticker="000300",
                name="沪深300",
                asset_class="index",
                exchange="SSE",
            ),
        ]
    )
    days = []
    cur = date(2026, 6, 1)
    while cur <= date(2026, 6, 20):
        days.append((cur, cur.weekday() < 5))
        cur += timedelta(days=1)
    ref.upsert_trading_calendar("SSE", days)

    cat = LakeCatalogStore(tmp_path / "state")
    writer = LakePartitionWriter(lake_root=tmp_path / "lake", catalog_store=cat)

    writer.write_partition(
        "eq_bar_daily",
        pl.DataFrame(
            {
                "instrument_id": [101, 101, 101],
                "trade_date": [d1, d2, d3],
                "open": [100.0, 110.0, 999.0],
                "high": [102.0, 112.0, 999.0],
                "low": [99.0, 109.0, 999.0],
                "close": [100.0, 110.0, 999.0],
                "pre_close": [98.0, 100.0, 110.0],
                "volume": [1000.0, 2000.0, 9000.0],
                "amount": [100_000.0, 300_000.0, 9_999_999.0],
                "adj_factor": [1.0, 1.0, 1.0],
                "up_limit": [107.8, 110.0, 121.0],
                "down_limit": [88.2, 90.0, 99.0],
                "limit_rule": ["main_10pct", "main_10pct", "main_10pct"],
                "is_suspended": [False, False, False],
                "adj_status": ["OK", "OK", "OK"],
            }
        ),
        partition_key="2026",
    )
    writer.write_partition(
        "eq_valuation_daily",
        pl.DataFrame(
            {
                "instrument_id": [101, 101, 101],
                "trade_date": [d1, d2, d3],
                "pe": [20.0, 22.0, 999.0],
                "pe_ttm": [20.0, 22.0, 999.0],
                "pb": [5.0, 5.5, 99.0],
                "ps": [8.0, 8.8, 99.0],
                "ps_ttm": [8.0, 8.8, 99.0],
                "dividend_yield": [0.02, 0.02, 0.02],
                "dividend_yield_ttm": [0.02, 0.02, 0.02],
                "total_market_cap": [1e11, 2e11, 9e11],
                "float_market_cap": [1e11, 2e11, 9e11],
                "total_shares": [1e9, 1e9, 1e9],
                "float_shares": [1e9, 1e9, 1e9],
                "free_float_shares": [1e9, 1e9, 1e9],
                "free_float_turnover_rate": [0.01, 0.02, 0.99],
                "volume_ratio": [1.0, 1.2, 5.0],
            }
        ),
        partition_key="2026",
    )
    writer.write_partition(
        "idx_bar_daily",
        pl.DataFrame(
            {
                "instrument_id": [300001, 300001, 300001],
                "trade_date": [d1, d2, d3],
                "open": [4000.0, 4100.0, 9999.0],
                "high": [4050.0, 4150.0, 9999.0],
                "low": [3980.0, 4080.0, 9999.0],
                "close": [4000.0, 4100.0, 9999.0],
                "pre_close": [3990.0, 4000.0, 4100.0],
                "volume": [1e6, 1e6, 1e6],
                "amount": [1e9, 1e9, 1e9],
                "change_rate": [0.0025, 0.025, 1.4388],
            }
        ),
        partition_key="2026",
    )
    writer.write_partition(
        "ref_industry_intervals",
        pl.DataFrame(
            {
                "taxonomy": ["sw_pit", "sw_pit", "sw_pit"],
                "instrument_id": [101, 101, 101],
                "l1_code": ["801120", "801150", "801999"],
                "l2_code": ["801121", "801151", "801991"],
                "l3_code": ["801122", "801152", "801992"],
                "raw_effective_from": [d1, d2, d3],
                "effective_from": [d1, d2, d3],
                "effective_to": [d2, d3, date(9999, 12, 31)],
                "available_date": [d1, d2, d3],
            }
        ),
        partition_key="all",
    )

    reader = LakePartitionReader(tmp_path / "lake")
    cache = LakeHotCache(reader=reader, catalog_store=cat)
    return LakeQueryService(cache=cache, reference_store=ref), d1, d2, d3


@pytest.mark.unit
@pytest.mark.pit
def test_lake_market_lookup_preserves_pre_open_vs_post_close_monotonicity(
    tmp_path: Path,
) -> None:
    """
    Verify visible(PRE_OPEN(d2)) <= visible(POST_CLOSE(d2)) <= visible(PRE_OPEN(d3))
    and strict exclusion of d3 future sentinels across all upgraded lookup helpers.
    """
    lake, d1, d2, d3 = _seed_pit_lake(tmp_path)
    pre_d2 = QueryClock.pre_open(d2)
    post_d2 = QueryClock.post_close(d2)
    pre_d3 = QueryClock.pre_open(d3)

    # 1. Close prices: PRE_OPEN(d2) sees d1=100; POST_CLOSE(d2)/PRE_OPEN(d3) see d2=110
    assert load_close_prices_on(lake, pre_d2)[InstrumentId(101)] == Decimal("100.0000")
    assert load_close_prices_on(lake, post_d2)[InstrumentId(101)] == Decimal("110.0000")
    assert load_close_prices_on(lake, pre_d3)[InstrumentId(101)] == Decimal("110.0000")

    # 2. Valuation / market cap: PRE_OPEN(d2) excludes d2; POST_CLOSE(d2) excludes d3
    assert load_market_cap_cny_map(lake, pre_d2)[101] == pytest.approx(1e11)
    assert load_market_cap_cny_map(lake, post_d2)[101] == pytest.approx(2e11)
    assert load_market_cap_cny_map(lake, pre_d3)[101] == pytest.approx(2e11)

    # 3. ADV 20d: PRE_OPEN(d2) averages [100k]; POST_CLOSE(d2) averages [100k, 300k]
    first = load_adv_20_cny_map(lake, pre_d2, instrument_ids=[101], sessions=[d1])[101]
    second = load_adv_20_cny_map(
        lake, post_d2, instrument_ids=[101], sessions=[d1, d2]
    )[101]
    assert first.amount_cny == pytest.approx(100_000.0)
    assert first.sample_days == 1
    assert second.amount_cny == pytest.approx(200_000.0)
    assert second.sample_days == 2
    assert load_adv_20_cny_map(lake, post_d2, sessions=[]) == {}
    assert load_adv_20_cny_map(lake, pre_d3, sessions=[d2])[
        101
    ].amount_cny == pytest.approx(300_000.0)

    # 4. Raw & adjusted close series respect PRE_OPEN vs POST_CLOSE
    raw_pre = load_raw_close_series(
        lake, instrument_ids=[101], start_date=d1, clock=pre_d2
    )
    raw_post = load_raw_close_series(
        lake, instrument_ids=[101], start_date=d1, clock=post_d2
    )
    assert [d for d, _ in raw_pre[101]] == [d1]
    assert [d for d, _ in raw_post[101]] == [d1, d2]

    adj_pre = load_adjusted_close_series(
        lake, instrument_ids=[101], start_date=d1, clock=pre_d2
    )
    adj_post = load_adjusted_close_series(
        lake, instrument_ids=[101], start_date=d1, clock=post_d2
    )
    assert [d for d, _ in adj_pre[101]] == [d1]
    assert [d for d, _ in adj_post[101]] == [d1, d2]

    # 5. Industry snapshot & history exclude future sentinel d3
    assert load_industry_map(lake, post_d2)[101] == "801150"
    intervals_d2 = load_industry_history_intervals(lake, clock=post_d2)[101]
    assert all(eff_from <= d2 for eff_from, _, _ in intervals_d2)
    assert all(label != "801999" for _, _, label in intervals_d2)

    # 6. CNE6-Lite market panel respects PRE_OPEN(d2) vs POST_CLOSE(d2)
    panel_pre, bench_pre = load_cne6_lite_market_panel(
        lake, start_date=d1, clock=pre_d2
    )
    panel_post, bench_post = load_cne6_lite_market_panel(
        lake, start_date=d1, clock=post_d2
    )
    assert panel_pre["trade_date"].to_list() == [d1]
    assert panel_post["trade_date"].to_list() == [d1, d2]
    assert bench_pre["trade_date"].to_list() == [d1]
    assert bench_post["trade_date"].to_list() == [d1, d2]
