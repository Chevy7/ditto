"""TDD tests for local-213 T1.6 & T1.7 consumers (balance, -0.50, SW PIT flow)."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import polars as pl
import pytest
from ditto_application.factor_engine.panel_builder import (
    FactorPanelBuilder,
    PanelBuildRequest,
)
from ditto_application.factor_engine.tradable_mask import TradableMaskConfig
from ditto_application.lake_market import LakeMarketReader
from ditto_application.queries._financial_history import read_financial_history
from ditto_data.lake.cache import LakeHotCache
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.state.control_store import InstrumentMasterRow, StateControlStore
from ditto_kernel.query_clock import QueryClock


def test_balance_sheet_earnings_drop_and_sw_pit_industry_flow(
    tmp_path: Path,
) -> None:
    store = StateControlStore(tmp_path / "control.sqlite")
    store.upsert_instruments(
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
    store.upsert_trading_calendar("SSE", days)

    lake_root = tmp_path / "lake"
    writer = LakePartitionWriter(lake_root=lake_root, control_store=store)
    d = date(2026, 5, 11)
    writer.write_partition(
        "equity_daily",
        pl.DataFrame(
            {
                "instrument_id": [1, 2],
                "trade_date": [d, d],
                "ts_code": ["600519.SH", "000858.SZ"],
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
        "equity_moneyflow",
        pl.DataFrame(
            {
                "instrument_id": [1, 2],
                "trade_date": [d, d],
                "ts_code": ["600519.SH", "000858.SZ"],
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
        "ref_industry_member",
        pl.DataFrame(
            {
                "instrument_id": [1, 2],
                "ts_code": ["600519.SH", "000858.SZ"],
                "industry_code": ["801120.SI", "801120.SI"],
                "industry_name": ["食品饮料", "食品饮料"],
                "effective_from": [date(2020, 1, 1), date(2020, 1, 1)],
                "effective_to": [None, None],
            }
        ),
        partition_key="all",
    )
    writer.write_partition(
        "equity_earnings_events",
        pl.DataFrame(
            {
                "instrument_id": [1],
                "ts_code": ["600519.SH"],
                "event_type": ["forecast"],
                "end_date": [date(2026, 3, 31)],
                "ann_date": [date(2026, 5, 8)],
                "p_change_min": [-0.60],  # -60% in decimal -> must trigger severe drop!
                "p_change_max": [-0.55],
                "net_profit_min": [1e9],
                "net_profit_max": [1.1e9],
                "revenue": [None],
                "n_income": [None],
                "summary": ["预减"],
            }
        ),
        partition_key="all",
    )
    writer.write_partition(
        "equity_financial_raw",
        pl.DataFrame(
            {
                "instrument_id": [1],
                "ts_code": ["600519.SH"],
                "end_date": [date(2026, 3, 31)],
                "f_ann_date": [date(2026, 4, 28)],
                "ann_date": [date(2026, 4, 28)],
                "statement_type": ["balance"],
                "report_type": [1],
                "update_flag": [0],
                "total_revenue": [None],
                "operate_profit": [None],
                "n_income": [None],
                "basic_eps": [None],
                "total_assets": [2e11],
                "total_liab": [5e10],
                "total_hldr_eqy_exc_min_int": [1.5e11],
                "n_cashflow_act": [None],
            }
        ),
        partition_key="2026",
    )

    reader = LakePartitionReader(lake_root=lake_root)
    query = LakeQueryService(
        cache=LakeHotCache(reader=reader, control_store=store),
        control_store=store,
    )
    clock = QueryClock.post_close(d)

    # 1. Balance sheet read_financial_history returns non-empty for "balance_sheet"
    lake_market = LakeMarketReader(lake_query=query, control_store=store)
    bs_df = read_financial_history(lake_market, "balance_sheet", 1, clock)
    assert bs_df is not None
    assert bs_df.height == 1

    # 2. Panel builder: earnings drop (-0.60) triggers exclusion and
    #    eq.industry_net_amount aggregates SW PIT sum(net_amount)/sum(amount)=0.20
    builder = FactorPanelBuilder(lake_query=query, control_store=store)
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
