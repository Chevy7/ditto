"""Unit tests for 34-table orthogonal lake consumers in ditto_application."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any, cast

import polars as pl
import pytest
from ditto_application.processes.strategy.portfolio_service import (
    StrategyPortfolioService,
)
from ditto_application.queries.instrument_risk_profile import (
    InstrumentRiskProfileQueryService,
)
from ditto_application.queries.macro import MacroQueryFacade
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.lake.cache import LakeHotCache
from ditto_data.lake.intervals import OPEN_ENDED_SENTINEL
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.reference.store import ReferenceStore
from ditto_data.services.lake_market import LakeMarketReader
from ditto_kernel.query_clock import QueryClock
from ditto_kernel.reference import (
    ETFProfileRow,
    FuturesProductRow,
    InstrumentMasterRow,
)


@pytest.mark.unit
def test_macro_facade_reads_rate_tables_and_resolves_watermark_clock(
    tmp_path: Path,
) -> None:
    """MacroQueryFacade joins rate_cn/us_yield_daily via ReferenceStore."""
    state_root = tmp_path / "state"
    lake_root = tmp_path / "lake"
    ref_store = ReferenceStore(state_root)
    cat_store = LakeCatalogStore(state_root)
    ref_store.upsert_trading_calendar(
        "SSE",
        [(date(2026, 5, d), date(2026, 5, d).weekday() < 5) for d in range(1, 20)],
    )
    ref_store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=9001,
                vendor_code="CN10Y",
                ticker="CN10Y",
                name="China 10Y Sovereign Yield",
                asset_class="rate",
                exchange="CHINABOND",
            ),
            InstrumentMasterRow(
                instrument_id=9002,
                vendor_code="US10Y",
                ticker="US10Y",
                name="US 10Y Treasury Yield",
                asset_class="rate",
                exchange="FRED",
            ),
        ]
    )
    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=cat_store)
    writer.write_partition(
        "rate_cn_yield_daily",
        pl.DataFrame(
            {
                "instrument_id": [9001],
                "trade_date": [date(2026, 5, 11)],
                "yield_rate": [0.0215],
            }
        ),
        partition_key="all",
    )
    writer.write_partition(
        "rate_us_yield_daily",
        pl.DataFrame(
            {
                "instrument_id": [9002],
                "trade_date": [date(2026, 5, 11)],
                "available_date": [date(2026, 5, 12)],
                "yield_rate": [0.0430],
            }
        ),
        partition_key="all",
    )
    query = LakeQueryService(
        cache=LakeHotCache(
            reader=LakePartitionReader(lake_root), catalog_store=cat_store
        ),
        reference_store=ref_store,
    )
    lake_market = LakeMarketReader(
        lake_query=query, reference_store=ref_store, catalog_store=cat_store
    )
    facade = MacroQueryFacade(
        macro_service=cast(Any, object()), lake_market=lake_market
    )

    # Resolve clock from explicit end date AND from watermark fallback
    assert facade._resolve_macro_clock(end=date(2026, 5, 12), clock=None) == (
        QueryClock.post_close(date(2026, 5, 12))
    )
    wm_clock = facade._resolve_macro_clock(end=None, clock=None)
    assert wm_clock is not None

    frames = facade._read_lake_macro_frames(
        resolved_clock=QueryClock.post_close(date(2026, 5, 12)),
        start=date(2026, 5, 1),
        end=date(2026, 5, 12),
    )
    combined = pl.concat(frames, how="vertical").sort("code")
    assert combined["code"].to_list() == ["CN10Y", "US10Y"]
    assert combined["value"].to_list() == pytest.approx([0.0215, 0.0430])

    # None lake_market returns None clock and empty list
    empty_facade = MacroQueryFacade(macro_service=cast(Any, object()), lake_market=None)
    assert empty_facade._resolve_macro_clock(end=None, clock=None) is None
    assert (
        empty_facade._read_lake_macro_frames(
            resolved_clock=QueryClock.post_close(date(2026, 5, 12)),
            start=None,
            end=None,
        )
        == []
    )


@pytest.mark.unit
def test_risk_profile_reads_st_intervals_etf_nav_and_futures_product_lookup(
    tmp_path: Path,
) -> None:
    """Risk profile reads status intervals & ETF NAV; portfolio resolves futures."""
    state_root = tmp_path / "state"
    lake_root = tmp_path / "lake"
    ref_store = ReferenceStore(state_root)
    cat_store = LakeCatalogStore(state_root)
    ref_store.upsert_trading_calendar(
        "SSE",
        [(date(2026, 5, d), date(2026, 5, d).weekday() < 5) for d in range(1, 20)],
    )
    ref_store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=1,
                vendor_code="000001.SZ",
                ticker="000001",
                name="*ST平安",
                asset_class="stock",
                exchange="SZSE",
            ),
            InstrumentMasterRow(
                instrument_id=2,
                vendor_code="510300.SH",
                ticker="510300",
                name="沪深300ETF",
                asset_class="etf",
                exchange="SSE",
            ),
            InstrumentMasterRow(
                instrument_id=30,
                vendor_code="IF",
                ticker="IF",
                name="IF Futures",
                asset_class="futures",
                exchange="CFFEX",
            ),
            InstrumentMasterRow(
                instrument_id=31,
                vendor_code="IC.CFX",
                ticker="IC",
                name="IC Futures",
                asset_class="futures",
                exchange="CFFEX",
            ),
        ]
    )
    ref_store.upsert_etf_profiles(
        [
            ETFProfileRow(
                instrument_id=2,
                etf_category="broad_index",
                settlement_days=1,
                price_limit_rate=0.10,
                nav_lag_days=0,
            )
        ]
    )
    ref_store.upsert_futures_products(
        [
            FuturesProductRow(
                product_code="IF",
                instrument_id=30,
                spot_instrument_id=None,
                exchange="CFFEX",
                contract_multiplier=300.0,
                default_margin_ratio=0.12,
            )
        ]
    )
    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=cat_store)
    d1 = date(2026, 5, 11)
    d2 = date(2026, 5, 12)
    writer.write_partition(
        "eq_bar_daily",
        pl.DataFrame(
            {
                "instrument_id": [1],
                "trade_date": [d2],
                "open": [10.0],
                "high": [10.2],
                "low": [9.9],
                "close": [10.1],
                "pre_close": [10.0],
                "volume": [1000.0],
                "amount": [10100.0],
                "adj_factor": [1.0],
                "up_limit": [10.5],
                "down_limit": [9.5],
                "limit_rule": ["st_5pct"],
                "limit_source": ["exchange"],
                "is_suspended": [False],
                "suspend_timing": [None],
                "adj_status": ["OK"],
            },
            schema_overrides={"suspend_timing": pl.String},
        ),
        partition_key="2026",
    )
    writer.write_partition(
        "ref_security_status_intervals",
        pl.DataFrame(
            {
                "instrument_id": [1],
                "historical_name": ["*ST平安"],
                "is_st": [True],
                "status_reason": ["ST"],
                "raw_effective_from": [d1],
                "effective_from": [d1],
                "effective_to": [OPEN_ENDED_SENTINEL],
                "available_date": [d1],
            }
        ),
        partition_key="all",
    )
    writer.write_partition(
        "etf_bar_daily",
        pl.DataFrame(
            {
                "instrument_id": [2],
                "trade_date": [d2],
                "open": [4.0],
                "high": [4.2],
                "low": [3.95],
                "close": [4.20],
                "pre_close": [4.0],
                "volume": [5000.0],
                "amount": [21000.0],
                "adj_factor": [1.0],
                "up_limit": [4.4],
                "down_limit": [3.6],
                "limit_rule": ["etf_10pct"],
                "limit_source": ["exchange"],
                "adj_status": ["OK"],
            }
        ),
        partition_key="2026",
    )
    writer.write_partition(
        "etf_nav_daily",
        pl.DataFrame(
            {
                "instrument_id": [2],
                "trade_date": [d1],
                "available_date": [d2],
                "unit_nav": [4.00],
                "accum_nav": [4.50],
                "fund_shares": [1e8],
                "share_available_date": [d2],
            }
        ),
        partition_key="2026",
    )

    query = LakeQueryService(
        cache=LakeHotCache(
            reader=LakePartitionReader(lake_root), catalog_store=cat_store
        ),
        reference_store=ref_store,
    )
    risk_svc = InstrumentRiskProfileQueryService(
        lake_query=query, reference_store=ref_store, catalog_store=cat_store
    )
    clock = QueryClock.post_close(d2)
    assert (
        risk_svc._lookup_is_st(instrument_id=1, target_date=None, clock=clock) is False
    )
    assert (
        risk_svc._lookup_is_st(
            instrument_id=1, target_date=date(2020, 1, 1), clock=clock
        )
        is False
    )
    stock_prof = risk_svc.get_risk_profile(1, clock=clock)
    assert stock_prof.is_st is True

    etf_prof = risk_svc.get_risk_profile(2, clock=clock)
    assert etf_prof.nav_premium_rate == pytest.approx(0.05)

    # StrategyPortfolioService._resolve_futures_product_lookup (product + fallback)
    svc = StrategyPortfolioService.__new__(StrategyPortfolioService)
    svc._reference_store = ref_store
    assert svc._resolve_futures_product_lookup(pl.DataFrame({"x": [1]})) == ({}, {})
    assert svc._resolve_futures_product_lookup(
        pl.DataFrame({"instrument_id": pl.Series([], dtype=pl.Int64)})
    ) == ({}, {})
    prod_map, ticker_map = svc._resolve_futures_product_lookup(
        pl.DataFrame({"instrument_id": [30, 31]})
    )
    assert prod_map == {30: "IF", 31: "IC"}
    assert ticker_map[30] == "IF"
    _ = cast(Any, svc)
