"""TDD tests for local-213 T1.6 & T1.7 consumers (balance, -0.50, SW PIT flow)."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import polars as pl
import pytest
from ditto_application.factor_engine.macro_regime import build_macro_regime_series
from ditto_application.factor_engine.panel_builder import (
    FactorPanelBuilder,
    PanelBuildRequest,
)
from ditto_application.factor_engine.tradable_mask import TradableMaskConfig
from ditto_application.lake_market import LakeMarketReader
from ditto_application.queries._financial_history import read_financial_history
from ditto_application.queries.instrument_risk_profile import (
    InstrumentRiskProfileQueryService,
)
from ditto_application.queries.published_paper_inputs import PublishedPaperInputs
from ditto_application.queries.today_summary import TodaySummaryQueryService
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.lake.cache import LakeHotCache
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.reference.store import ReferenceStore
from ditto_kernel.query_clock import QueryClock
from ditto_kernel.reference import InstrumentMasterRow


def test_balance_sheet_earnings_drop_and_sw_pit_industry_flow(
    tmp_path: Path,
) -> None:
    ref_store = ReferenceStore(tmp_path / "state")
    cat_store = LakeCatalogStore(tmp_path / "state")
    ref_store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=1,
                ts_code="600519.SH",
                ticker="600519",
                name="贵州茅台",
                asset_class="stock",
                exchange="SSE",
                board="main",
                list_date=date(2001, 8, 27),
                delist_date=None,
                is_active=True,
            ),
            InstrumentMasterRow(
                instrument_id=2,
                ts_code="000858.SZ",
                ticker="000858",
                name="五粮液",
                asset_class="stock",
                exchange="SZSE",
                board="main",
                list_date=date(1998, 4, 27),
                delist_date=None,
                is_active=True,
            ),
        ]
    )
    days = []
    cur = date(2026, 1, 1)
    while cur <= date(2026, 6, 30):
        days.append((cur, cur.weekday() < 5))
        cur += timedelta(days=1)
    ref_store.upsert_trading_calendar("SSE", days)

    lake_root = tmp_path / "lake"
    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=cat_store)
    d = date(2026, 5, 11)
    writer.write_partition(
        "eq_bars_daily",
        pl.DataFrame(
            {
                "instrument_id": [1, 2],
                "trade_date": [d, d],
                "ticker": ["600519.SH", "000858.SZ"],
                "board": ["main", "main"],
                "open": [1500.0, 150.0],
                "high": [1520.0, 155.0],
                "low": [1490.0, 148.0],
                "close": [1510.0, 152.0],
                "pre_close": [1500.0, 150.0],
                "volume": [100_000.0, 200_000.0],
                "amount": [150_000_000.0, 50_000_000.0],
                "adj_factor": [1.0, 1.0],
                "up_limit": [1650.0, 165.0],
                "down_limit": [1350.0, 135.0],
                "limit_rule": ["main_10pct", "main_10pct"],
                "limit_source": ["exchange", "exchange"],
                "is_suspended": [False, False],
                "is_st": [False, False],
                "is_limit_up": [False, False],
                "is_limit_down": [False, False],
                "is_one_word_limit": [False, False],
                "adj_status": ["OK", "OK"],
                "source": ["tushare", "tushare"],
            }
        ),
        partition_key="2026",
    )
    writer.write_partition(
        "eq_moneyflow_daily",
        pl.DataFrame(
            {
                "instrument_id": [1, 2],
                "trade_date": [d, d],
                "ticker": ["600519.SH", "000858.SZ"],
                "source_caliber": ["tushare_standard", "tushare_standard"],
                "net_amount": [30_000_000.0, 10_000_000.0],
                "buy_elg_amount": [80_000_000.0, 25_000_000.0],
                "sell_elg_amount": [50_000_000.0, 15_000_000.0],
                "buy_lg_amount": [40_000_000.0, 15_000_000.0],
                "sell_lg_amount": [40_000_000.0, 15_000_000.0],
                "buy_md_amount": [20_000_000.0, 5_000_000.0],
                "sell_md_amount": [20_000_000.0, 5_000_000.0],
                "buy_sm_amount": [10_000_000.0, 5_000_000.0],
                "sell_sm_amount": [10_000_000.0, 5_000_000.0],
                "net_amount_rate": [0.20, 0.20],
            }
        ),
        partition_key="2026",
    )
    writer.write_partition(
        "ref_industry_membership_intervals",
        pl.DataFrame(
            {
                "instrument_id": [1, 2],
                "ticker": ["600519.SH", "000858.SZ"],
                "industry_code": ["801120.SI", "801120.SI"],
                "industry_name": ["食品饮料", "食品饮料"],
                "effective_from": [date(2020, 1, 1), date(2020, 1, 1)],
                "effective_to": [None, None],
            }
        ),
        partition_key="all",
    )
    writer.write_partition(
        "fin_earnings_events",
        pl.DataFrame(
            {
                "instrument_id": [1],
                "ticker": ["600519.SH"],
                "event_type": ["forecast"],
                "period_end_date": [date(2026, 3, 31)],
                "ann_date": [date(2026, 5, 8)],
                "net_profit_yoy_min": [
                    -0.60
                ],  # -60% in decimal -> must trigger severe drop!
                "net_profit_yoy_max": [-0.55],
                "net_profit_min": [1e9],
                "net_profit_max": [1.1e9],
                "total_revenue": [None],
                "net_profit_parent": [None],
                "summary": ["预减"],
            }
        ),
        partition_key="all",
    )
    writer.write_partition(
        "fin_statements_pit",
        pl.DataFrame(
            {
                "instrument_id": [1],
                "ticker": ["600519.SH"],
                "period_end_date": [date(2026, 3, 31)],
                "first_ann_date": [date(2026, 4, 28)],
                "ann_date": [date(2026, 4, 28)],
                "statement_type": ["balance"],
                "report_type": [1],
                "update_flag": [0],
                "total_revenue": [None],
                "operating_profit": [None],
                "net_profit_parent": [None],
                "basic_eps": [None],
                "total_assets": [2e11],
                "total_liabilities": [5e10],
                "parent_equity": [1.5e11],
                "operating_cash_flow": [None],
            }
        ),
        partition_key="2026",
    )

    reader = LakePartitionReader(lake_root=lake_root)
    query = LakeQueryService(
        cache=LakeHotCache(reader=reader, catalog_store=cat_store),
        reference_store=ref_store,
    )
    clock = QueryClock.post_close(d)

    # 1. Balance sheet read_financial_history returns non-empty for "balance_sheet"
    lake_market = LakeMarketReader(
        lake_query=query, reference_store=ref_store, catalog_store=cat_store
    )
    bs_df = read_financial_history(lake_market, "balance_sheet", 1, clock)
    assert bs_df is not None
    assert bs_df.height == 1

    # 2. Panel builder: earnings drop (-0.60) triggers exclusion and
    #    eq.industry_net_amount aggregates SW PIT sum(net_amount)/sum(amount)=0.20
    builder = FactorPanelBuilder(
        lake_query=query, reference_store=ref_store, catalog_store=cat_store
    )
    panel = builder.build_panel(
        PanelBuildRequest(
            clock=clock,
            start_date=d,
            end_date=d,
            dependencies=("eq.industry_net_amount",),
            mask_config=TradableMaskConfig(exclude_recent_earnings_loss_30d=True),
        )
    )
    by_id = {r["instrument_id"]: r for r in panel.to_dicts()}
    assert by_id[1]["has_recent_earnings_loss_30d"] is True
    assert by_id[2]["has_recent_earnings_loss_30d"] is False
    assert by_id[1]["eq.industry_net_amount"] == pytest.approx(
        40_000_000.0 / 200_000_000.0
    )
    assert by_id[2]["eq.industry_net_amount"] == pytest.approx(
        40_000_000.0 / 200_000_000.0
    )


def _seed_multiday_pit_lake(
    tmp_path: Path,
) -> tuple[ReferenceStore, LakeCatalogStore, LakeQueryService, LakePartitionWriter]:
    ref_store = ReferenceStore(tmp_path / "state")
    cat_store = LakeCatalogStore(tmp_path / "state")
    ref_store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=1,
                ts_code="600519.SH",
                ticker="600519",
                name="贵州茅台",
                asset_class="stock",
                exchange="SSE",
                board="main",
                list_date=date(2001, 8, 27),
                delist_date=None,
                is_active=True,
            ),
            InstrumentMasterRow(
                instrument_id=2,
                ts_code="000858.SZ",
                ticker="000858",
                name="五粮液",
                asset_class="stock",
                exchange="SZSE",
                board="main",
                list_date=date(1998, 4, 27),
                delist_date=None,
                is_active=True,
            ),
            InstrumentMasterRow(
                instrument_id=3,
                ts_code="510300.SH",
                ticker="510300",
                name="沪深300ETF",
                asset_class="etf",
                exchange="SSE",
                board="main",
                list_date=date(2012, 5, 28),
                delist_date=None,
                is_active=True,
                etf_category="broad_index",
                settlement_cycle=1,
                price_limit_rate=0.10,
                nav_lag_days=0,
            ),
        ]
    )
    days = []
    cur = date(2026, 3, 1)
    while cur <= date(2026, 6, 30):
        days.append((cur, cur.weekday() < 5))
        cur += timedelta(days=1)
    ref_store.upsert_trading_calendar("SSE", days)
    lake_root = tmp_path / "lake"
    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=cat_store)
    reader = LakePartitionReader(lake_root=lake_root)
    query = LakeQueryService(
        cache=LakeHotCache(reader=reader, catalog_store=cat_store),
        reference_store=ref_store,
    )
    return ref_store, cat_store, query, writer


@pytest.mark.pit
def test_multiday_panel_builder_pit_parity_etf_limits_and_industry_switch(
    tmp_path: Path,
) -> None:
    ref_store, cat_store, query, writer = _seed_multiday_pit_lake(tmp_path)
    d0 = date(2026, 5, 11)
    d1 = date(2026, 5, 12)
    d2 = date(2026, 5, 13)

    writer.write_partition(
        "eq_bars_daily",
        pl.DataFrame(
            {
                "instrument_id": [1, 1, 1, 2, 2, 2],
                "trade_date": [d0, d1, d2, d0, d1, d2],
                "ticker": ["600519.SH"] * 3 + ["000858.SZ"] * 3,
                "board": ["main"] * 6,
                "open": [100.0] * 6,
                "high": [102.0] * 6,
                "low": [99.0] * 6,
                "close": [101.0] * 6,
                "pre_close": [100.0] * 6,
                "volume": [100_000.0] * 6,
                "amount": [100_000_000.0] * 6,
                "adj_factor": [1.0] * 6,
                "up_limit": [110.0] * 6,
                "down_limit": [90.0] * 6,
                "limit_rule": ["main_10pct"] * 6,
                "limit_source": ["exchange"] * 6,
                "is_suspended": [False] * 6,
                "is_st": [False] * 6,
                "is_limit_up": [False] * 6,
                "is_limit_down": [False] * 6,
                "is_one_word_limit": [False] * 6,
                "adj_status": ["OK"] * 6,
                "source": ["tushare"] * 6,
            }
        ),
        partition_key="2026",
    )
    # Persisted ETF up_limit=4.450 differs from naive 10% rule (4.400) so we verify
    # panel_builder AND PublishedLakePaperInputReader prefer persisted exchange limits.
    # Also nav_available_date=d1 must stay masked on d1 even in multi-day build!
    writer.write_partition(
        "etf_bars_nav_daily",
        pl.DataFrame(
            {
                "instrument_id": [3, 3, 3],
                "trade_date": [d0, d1, d2],
                "ticker": ["510300.SH"] * 3,
                "etf_category": ["broad_index"] * 3,
                "open": [4.0, 4.0, 4.0],
                "high": [4.1, 4.1, 4.1],
                "low": [3.95, 3.95, 3.95],
                "close": [4.05, 4.08, 4.10],
                "pre_close": [4.0, 4.0, 4.0],
                "volume": [1e6, 1e6, 1e6],
                "amount": [4e6, 4.08e6, 4.1e6],
                "adj_factor": [1.0, 1.0, 1.0],
                "adj_status": ["OK", "OK", "OK"],
                "unit_nav": [4.04, 4.06, 4.09],
                "accum_nav": [4.04, 4.06, 4.09],
                "nav_as_of_date": [d0, d1, d2],
                "nav_available_date": [d0, d1, d2],
                "nav_premium_rate": [0.0025, 0.0049, 0.0024],
                "lagged_premium_rate": [None, None, None],
                "fund_shares": [5e8, 5e8, 5e8],
                "share_as_of_date": [d0, d1, d2],
                "share_change_1d": [0.0, 0.0, 0.0],
                "est_net_flow_cny": [0.0, 0.0, 0.0],
                "settlement_cycle": [1, 1, 1],
                "price_limit_rate": [0.10, 0.10, 0.10],
                "up_limit": [4.450, 4.450, 4.450],
                "down_limit": [3.550, 3.550, 3.550],
                "limit_rule": ["etf_10pct"] * 3,
                "limit_source": ["exchange"] * 3,
                "is_limit_up": [False, False, False],
                "is_limit_down": [False, False, False],
                "source": ["tushare"] * 3,
            }
        ),
        partition_key="2026",
    )
    # Events announced on d1: MUST NOT be visible on d1 (available PRE_OPEN(d2))!
    writer.write_partition(
        "fin_earnings_events",
        pl.DataFrame(
            {
                "instrument_id": [1],
                "ticker": ["600519.SH"],
                "event_type": ["forecast"],
                "period_end_date": [date(2026, 3, 31)],
                "ann_date": [d1],
                "net_profit_yoy_min": [-0.60],
                "net_profit_yoy_max": [-0.55],
                "net_profit_min": [1e9],
                "net_profit_max": [1.1e9],
                "total_revenue": [None],
                "net_profit_parent": [None],
                "summary": ["预减"],
            }
        ),
        partition_key="all",
    )
    writer.write_partition(
        "corp_share_unlock_events",
        pl.DataFrame(
            {
                "instrument_id": [1],
                "ticker": ["600519.SH"],
                "ann_date": [d1],
                "unlock_date": [date(2026, 5, 20)],
                "unlock_shares": [1e7],
                "unlock_share_ratio": [0.08],
                "holder_name": ["股东A"],
                "share_type": ["首发原股东限售股份"],
            }
        ),
        partition_key="all",
    )
    writer.write_partition(
        "corp_equity_pledge_weekly",
        pl.DataFrame(
            {
                "instrument_id": [1],
                "trade_date": [d1],
                "ticker": ["600519.SH"],
                "pledge_ratio": [0.15],
                "total_shares": [1000.0],
            }
        ),
        partition_key="2026",
    )
    writer.write_partition(
        "idx_valuation_daily",
        pl.DataFrame(
            {
                "index_code": ["000300.SH", "000300.SH"],
                "trade_date": [d0, d1],
                "total_market_cap": [5e13, 5e13],
                "float_market_cap": [4e13, 4e13],
                "pe": [10.0, 20.0],
                "pe_ttm": [10.0, 20.0],
                "pb": [1.4, 1.4],
                "turnover_rate": [0.01, 0.01],
            }
        ),
        partition_key="2026",
    )
    writer.write_partition(
        "macro_cn_indicators_pit",
        pl.DataFrame(
            {
                "indicator_code": ["cn_bond_10y"],
                "obs_date": [date(2026, 5, 8)],
                "period_end": [date(2026, 5, 8)],
                "available_date": [date(2026, 5, 8)],
                "value": [0.02],
                "frequency": ["daily"],
                "source": ["chinabond"],
            }
        ),
        partition_key="all",
    )
    # Stock 1 switches SW industry on d2 (IND_A on d0..d1, IND_B on d2)
    writer.write_partition(
        "ref_industry_membership_intervals",
        pl.DataFrame(
            {
                "instrument_id": [1, 1, 2],
                "ticker": ["600519.SH", "600519.SH", "000858.SZ"],
                "industry_code": ["801010.SI", "801120.SI", "801120.SI"],
                "industry_name": ["农林牧渔", "食品饮料", "食品饮料"],
                "effective_from": [date(2020, 1, 1), d2, date(2020, 1, 1)],
                "effective_to": [d1, None, None],
            }
        ),
        partition_key="all",
    )
    writer.write_partition(
        "eq_moneyflow_daily",
        pl.DataFrame(
            {
                "instrument_id": [1, 1, 1, 2, 2, 2],
                "trade_date": [d0, d1, d2, d0, d1, d2],
                "ticker": ["600519.SH"] * 3 + ["000858.SZ"] * 3,
                "source_caliber": ["tushare_standard"] * 6,
                "net_amount": [
                    10_000_000.0,
                    10_000_000.0,
                    10_000_000.0,
                    30_000_000.0,
                    30_000_000.0,
                    30_000_000.0,
                ],
                "buy_elg_amount": [0.0] * 6,
                "sell_elg_amount": [0.0] * 6,
                "buy_lg_amount": [0.0] * 6,
                "sell_lg_amount": [0.0] * 6,
                "buy_md_amount": [0.0] * 6,
                "sell_md_amount": [0.0] * 6,
                "buy_sm_amount": [0.0] * 6,
                "sell_sm_amount": [0.0] * 6,
                "net_amount_rate": [0.10, 0.10, 0.10, 0.30, 0.30, 0.30],
            }
        ),
        partition_key="2026",
    )

    builder = FactorPanelBuilder(
        lake_query=query, reference_store=ref_store, catalog_store=cat_store
    )
    mask_cfg = TradableMaskConfig(
        exclude_recent_earnings_loss_30d=True,
        exclude_recent_unlock_30d=True,
    )
    deps = (
        "eq.pledge_ratio",
        "macro.csi300_erp",
        "eq.industry_net_amount",
    )
    multi = builder.build_panel(
        PanelBuildRequest(
            clock=QueryClock.post_close(d2),
            start_date=d0,
            end_date=d2,
            dependencies=deps,
            mask_config=mask_cfg,
        )
    )
    single_d1 = builder.build_panel(
        PanelBuildRequest(
            clock=QueryClock.post_close(d1),
            start_date=d1,
            end_date=d1,
            dependencies=deps,
            mask_config=mask_cfg,
        )
    )
    etf_multi = builder.build_panel(
        PanelBuildRequest(
            clock=QueryClock.post_close(d2),
            start_date=d0,
            end_date=d2,
            asset_class="etf",
        )
    )
    etf_single_d1 = builder.build_panel(
        PanelBuildRequest(
            clock=QueryClock.post_close(d1),
            start_date=d1,
            end_date=d1,
            asset_class="etf",
        )
    )
    multi_by = {(r["instrument_id"], r["trade_date"]): r for r in multi.to_dicts()}
    single_by = {(r["instrument_id"], r["trade_date"]): r for r in single_d1.to_dicts()}
    etf_multi_by = {
        (r["instrument_id"], r["trade_date"]): r for r in etf_multi.to_dicts()
    }
    etf_single_by = {
        (r["instrument_id"], r["trade_date"]): r for r in etf_single_d1.to_dicts()
    }

    # Row d1 in multi-day build must match single-day POST_CLOSE(d1) build!
    assert multi_by[(1, d1)]["has_recent_earnings_loss_30d"] is False
    assert single_by[(1, d1)]["has_recent_earnings_loss_30d"] is False
    assert multi_by[(1, d2)]["has_recent_earnings_loss_30d"] is True

    assert multi_by[(1, d1)]["has_recent_unlock_30d"] is False
    assert single_by[(1, d1)]["has_recent_unlock_30d"] is False
    assert multi_by[(1, d2)]["has_recent_unlock_30d"] is True

    assert multi_by[(1, d1)]["eq.pledge_ratio"] is None
    assert single_by[(1, d1)]["eq.pledge_ratio"] is None
    assert multi_by[(1, d2)]["eq.pledge_ratio"] == pytest.approx(0.15)

    # CSI 300 ERP: on d1, only d0 PE=10.0 is visible (1/10 - 0.02 = 0.08);
    # on d2, d1 PE=20.0 becomes visible (1/20 - 0.02 = 0.03)!
    assert multi_by[(1, d1)]["macro.csi300_erp"] == pytest.approx(0.08)
    assert single_by[(1, d1)]["macro.csi300_erp"] == pytest.approx(0.08)
    assert multi_by[(1, d2)]["macro.csi300_erp"] == pytest.approx(0.03)

    # Domestic ETF etf.nav_premium_rate: nav_available_date == d1 masked on d1!
    assert etf_multi_by[(3, d1)]["etf.nav_premium_rate"] is None
    assert etf_single_by[(3, d1)]["etf.nav_premium_rate"] is None
    assert etf_multi_by[(3, d1)]["etf.unit_nav"] is None
    assert etf_single_by[(3, d1)]["etf.unit_nav"] is None

    # Persisted exchange ETF limit preferred over naive 10% rule (4.450 vs 4.400)
    assert etf_multi_by[(3, d1)]["up_limit"] == pytest.approx(4.450)
    lake_market = LakeMarketReader(
        lake_query=query, reference_store=ref_store, catalog_store=cat_store
    )
    paper_reader = PublishedPaperInputs(
        lake_market=lake_market,
        day=d1.isoformat(),
        clock=QueryClock.post_close(d1),
    )
    etf_market = paper_reader.market(3)
    assert etf_market is not None
    assert etf_market.limit_up == pytest.approx(4.450)
    assert etf_market.limit_down == pytest.approx(3.550)

    # Industry switch via query_industry_history:
    # On d0, stock 1 is alone in 801010.SI -> net_rate = 0.10.
    # On d2, stock 1 joined stock 2 in 801120.SI -> (10M + 30M) / 200M = 0.20!
    assert multi_by[(1, d0)]["eq.industry_net_amount"] == pytest.approx(0.10)
    assert multi_by[(1, d2)]["eq.industry_net_amount"] == pytest.approx(0.20)


@pytest.mark.pit
def test_macro_regime_h41_walcl_and_erp_do_not_leak_same_day_pit(
    tmp_path: Path,
) -> None:
    _ref_store, _cat_store, query, writer = _seed_multiday_pit_lake(tmp_path)
    # Seed >= 6 trading days so idx >= _LIQ_MIN_DELTA_OBS (5) on Wed 5/13 .. Fri 5/15
    grid_days = [
        date(2026, 5, 6),
        date(2026, 5, 7),
        date(2026, 5, 8),
        date(2026, 5, 11),
        date(2026, 5, 12),
        date(2026, 5, 13),
        date(2026, 5, 14),
        date(2026, 5, 15),
    ]
    writer.write_partition(
        "eq_bars_daily",
        pl.DataFrame(
            {
                "instrument_id": [1] * len(grid_days),
                "trade_date": grid_days,
                "ticker": ["600519.SH"] * len(grid_days),
                "board": ["main"] * len(grid_days),
                "open": [100.0] * len(grid_days),
                "high": [101.0] * len(grid_days),
                "low": [99.0] * len(grid_days),
                "close": [100.0] * len(grid_days),
                "pre_close": [100.0] * len(grid_days),
                "volume": [1000.0] * len(grid_days),
                "amount": [100_000.0] * len(grid_days),
                "adj_factor": [1.0] * len(grid_days),
                "up_limit": [110.0] * len(grid_days),
                "down_limit": [90.0] * len(grid_days),
                "limit_rule": ["main_10pct"] * len(grid_days),
                "limit_source": ["exchange"] * len(grid_days),
                "is_suspended": [False] * len(grid_days),
                "is_st": [False] * len(grid_days),
                "is_limit_up": [False] * len(grid_days),
                "is_limit_down": [False] * len(grid_days),
                "is_one_word_limit": [False] * len(grid_days),
                "adj_status": ["OK"] * len(grid_days),
                "source": ["tushare"] * len(grid_days),
            }
        ),
        partition_key="2026",
    )
    # ERP: on 5/11 PE=10 (ERP=0.08 -> erp_high); on 5/13 PE=50 (ERP=0.0 -> erp_low)
    writer.write_partition(
        "idx_valuation_daily",
        pl.DataFrame(
            {
                "index_code": ["000300.SH", "000300.SH"],
                "trade_date": [date(2026, 5, 11), date(2026, 5, 13)],
                "total_market_cap": [5e13, 5e13],
                "float_market_cap": [4e13, 4e13],
                "pe": [10.0, 50.0],
                "pe_ttm": [10.0, 50.0],
                "pb": [1.4, 1.4],
                "turnover_rate": [0.01, 0.01],
            }
        ),
        partition_key="2026",
    )
    writer.write_partition(
        "macro_cn_indicators_pit",
        pl.DataFrame(
            {
                "indicator_code": ["cn_bond_10y"],
                "obs_date": [date(2026, 5, 8)],
                "period_end": [date(2026, 5, 8)],
                "available_date": [date(2026, 5, 8)],
                "value": [0.02],
                "frequency": ["daily"],
                "source": ["chinabond"],
            }
        ),
        partition_key="all",
    )
    erp_res = build_macro_regime_series(
        query,
        clock=QueryClock.post_close(date(2026, 5, 15)),
        start_date=date(2026, 5, 12),
        end_date=date(2026, 5, 15),
        dimension="erp",
    )
    erp_by_day = {r["trade_date"]: r["regime"] for r in erp_res.frame.to_dicts()}
    # On 5/13, 5/13's PE=50 is NOT yet known -> stays erp_high; switches on 5/14!
    assert erp_by_day[date(2026, 5, 13)] == "erp_high"
    assert erp_by_day[date(2026, 5, 14)] == "erp_low"

    # Net liquidity regime: H.4.1 WALCL (need_pit=False) obs Wed 5/13, rel Thu 5/14.
    # Huge +1000B jump on Wed 5/13 must NOT leak onto Wed 5/13 or Thu 5/14!
    writer.write_partition(
        "macro_us_indicators_pit",
        pl.DataFrame(
            {
                "indicator_code": [
                    "US_FED_BALANCE_SHEET",
                    "US_FED_BALANCE_SHEET",
                    "US_FED_BALANCE_SHEET",
                    "US_TREASURY_TGA",
                    "US_ON_RRP",
                ],
                "series_id": ["WALCL", "WALCL", "WALCL", "WTREGEN", "RRPONTSYD"],
                "obs_date": [
                    date(2026, 4, 15),
                    date(2026, 5, 6),
                    date(2026, 5, 13),
                    date(2026, 4, 15),
                    date(2026, 4, 15),
                ],
                "realtime_start": [
                    date(2026, 4, 16),
                    date(2026, 5, 7),
                    date(2026, 5, 14),
                    date(2026, 4, 16),
                    date(2026, 4, 16),
                ],
                "realtime_end": [date(9999, 12, 31)] * 5,
                "value": [7_000_000.0, 7_000_000.0, 8_000_000.0, 500_000.0, 100.0],
                "unit": [
                    "millions_usd",
                    "millions_usd",
                    "millions_usd",
                    "millions_usd",
                    "billions_usd",
                ],
                "frequency": ["weekly", "weekly", "weekly", "weekly", "daily"],
                "is_pit_revised": [False, False, False, False, False],
            }
        ),
        partition_key="all",
    )
    liq_res = build_macro_regime_series(
        query,
        clock=QueryClock.post_close(date(2026, 5, 15)),
        start_date=date(2026, 5, 11),
        end_date=date(2026, 5, 15),
        dimension="net_liquidity",
    )
    liq_by_day = {r["trade_date"]: r["regime"] for r in liq_res.frame.to_dicts()}
    # Wed 5/13 & Thu 5/14 cannot see Thu 5/14 release -> flat (liquidity_neutral);
    # Fri 5/15 sees the +1000B jump -> liquidity_expanding!
    assert liq_by_day[date(2026, 5, 13)] == "liquidity_neutral"
    assert liq_by_day[date(2026, 5, 14)] == "liquidity_neutral"
    assert liq_by_day[date(2026, 5, 15)] == "liquidity_expanding"


def test_risk_profile_and_today_summary_holder_trade_window_parity(
    tmp_path: Path,
) -> None:
    ref_store, cat_store, query, writer = _seed_multiday_pit_lake(tmp_path)
    as_of = date(2026, 5, 15)
    writer.write_partition(
        "eq_bars_daily",
        pl.DataFrame(
            {
                "instrument_id": [1, 2],
                "trade_date": [as_of, as_of],
                "ticker": ["600519.SH", "000858.SZ"],
                "board": ["main", "main"],
                "open": [100.0, 100.0],
                "high": [101.0, 101.0],
                "low": [99.0, 99.0],
                "close": [100.0, 100.0],
                "pre_close": [100.0, 100.0],
                "volume": [1000.0, 1000.0],
                "amount": [100_000.0, 100_000.0],
                "adj_factor": [1.0, 1.0],
                "up_limit": [110.0, 110.0],
                "down_limit": [90.0, 90.0],
                "limit_rule": ["main_10pct", "main_10pct"],
                "limit_source": ["exchange", "exchange"],
                "is_suspended": [False, False],
                "is_st": [False, False],
                "is_limit_up": [False, False],
                "is_limit_down": [False, False],
                "is_one_word_limit": [False, False],
                "adj_status": ["OK", "OK"],
                "source": ["tushare", "tushare"],
            }
        ),
        partition_key="2026",
    )
    # Stock 1: reduction plan announced 45d ago (2026-03-31), active through 2026-06-30.
    # Stock 2: reduction plan announced 10d ago (2026-05-05), expired 2026-05-10.
    writer.write_partition(
        "corp_insider_trade_events",
        pl.DataFrame(
            {
                "instrument_id": [1, 2],
                "ticker": ["600519.SH", "000858.SZ"],
                "ann_date": [date(2026, 3, 31), date(2026, 5, 5)],
                "holder_name": ["大股东甲", "大股东乙"],
                "holder_type": ["C", "C"],
                "trade_direction": ["decrease", "decrease"],
                "change_shares": [500_000.0, 500_000.0],
                "change_ratio": [0.01, 0.01],
                "post_trade_shares": [None, None],
                "post_trade_holding_ratio": [None, None],
                "avg_price": [None, None],
                "total_shares": [1_000_000_000.0, 1_000_000_000.0],
                "begin_date": [date(2026, 4, 20), date(2026, 5, 6)],
                "close_date": [date(2026, 6, 30), date(2026, 5, 10)],
                "disclosure_stage": ["计划", "计划"],
            }
        ),
        partition_key="all",
    )
    clock = QueryClock.post_close(as_of)
    risk_svc = InstrumentRiskProfileQueryService(
        lake_query=query, reference_store=ref_store, catalog_store=cat_store
    )
    today_svc = TodaySummaryQueryService(
        lake_query=query, reference_store=ref_store, catalog_store=cat_store
    )

    p1 = risk_svc.get_risk_profile(1, clock=clock, window_days=30)
    p2 = risk_svc.get_risk_profile(2, clock=clock, window_days=30)
    summary = today_svc.get_summary(clock=clock, watchlist_ids=[1, 2])
    alert_ids = {
        a.instrument_id
        for a in summary.watchlist_alerts
        if "INSIDER_REDUCTION" in a.alert_flags
    }

    assert "INSIDER_REDUCTION" in p1.risk_flags
    assert len(p1.holder_trade_events) == 1
    assert 1 in alert_ids

    assert "INSIDER_REDUCTION" not in p2.risk_flags
    assert 2 not in alert_ids

    # Also verify FactorPanelBuilder._attach_holder_reduce_mask covers active plan,
    # expired plan, non-reduction ("IN"), and degraded-mode unlock guard.
    builder = FactorPanelBuilder(
        lake_query=query, reference_store=ref_store, catalog_store=cat_store
    )
    degraded: list[str] = []
    panel = builder.build_panel(
        PanelBuildRequest(
            clock=clock,
            start_date=as_of,
            end_date=as_of,
            mask_config=TradableMaskConfig(
                exclude_recent_holder_reduce_30d=True,
                exclude_recent_unlock_30d=True,
            ),
            degraded_datasets_out=degraded,
        )
    )
    by_id = {r["instrument_id"]: r for r in panel.to_dicts()}
    assert by_id[1]["has_recent_holder_reduce_30d"] is True
    assert by_id[2]["has_recent_holder_reduce_30d"] is False
    assert "corp_share_unlock_events" in degraded

    # Non-reduction ("increase") only -> has_recent_holder_reduce_30d is False.
    writer.write_partition(
        "corp_insider_trade_events",
        pl.DataFrame(
            {
                "instrument_id": [1],
                "ticker": ["600519.SH"],
                "ann_date": [date(2026, 5, 10)],
                "holder_name": ["增持股东"],
                "holder_type": ["C"],
                "trade_direction": ["increase"],
                "change_shares": [100_000.0],
                "change_ratio": [0.002],
                "post_trade_shares": [1_000_000.0],
                "post_trade_holding_ratio": [0.02],
                "avg_price": [100.0],
                "total_shares": [1_000_000_000.0],
                "begin_date": [date(2026, 5, 1)],
                "close_date": [date(2026, 5, 9)],
                "disclosure_stage": ["实施完成"],
            }
        ),
        partition_key="all",
        merge_existing=False,
    )
    panel_in = builder.build_panel(
        PanelBuildRequest(
            clock=clock,
            start_date=as_of,
            end_date=as_of,
            mask_config=TradableMaskConfig(exclude_recent_holder_reduce_30d=True),
        )
    )
    assert panel_in["has_recent_holder_reduce_30d"].to_list() == [False, False]

    # Expired reduction only -> hits empty -> has_recent_holder_reduce_30d is False.
    writer.write_partition(
        "corp_insider_trade_events",
        pl.DataFrame(
            {
                "instrument_id": [1],
                "ticker": ["600519.SH"],
                "ann_date": [date(2026, 5, 5)],
                "holder_name": ["过期计划"],
                "holder_type": ["C"],
                "trade_direction": ["decrease"],
                "change_shares": [100_000.0],
                "change_ratio": [0.002],
                "post_trade_shares": [None],
                "post_trade_holding_ratio": [None],
                "avg_price": [None],
                "total_shares": [1_000_000_000.0],
                "begin_date": [date(2026, 5, 6)],
                "close_date": [date(2026, 5, 10)],
                "disclosure_stage": ["计划"],
            }
        ),
        partition_key="all",
        merge_existing=False,
    )
    panel_exp = builder.build_panel(
        PanelBuildRequest(
            clock=clock,
            start_date=as_of,
            end_date=as_of,
            mask_config=TradableMaskConfig(exclude_recent_holder_reduce_30d=True),
        )
    )
    assert panel_exp["has_recent_holder_reduce_30d"].to_list() == [False, False]
