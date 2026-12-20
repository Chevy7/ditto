"""Property-based PIT fuzz tests for QueryClock and LakeQueryService.

Covers QueryClock total-ordering / parsing laws and zero-future-leakage +
monotonicity invariants across all 26 Tier 1 lake datasets (18 families,
11 visibility rules) over a multi-week seeded lake with weekends, a
multi-day statutory holiday, quarantined rows, and future sentinels.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any, cast, get_args

import polars as pl
import pytest
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.lake.cache import LakeHotCache
from ditto_data.lake.layout import (
    LAKE_DATASET_SPECS,
    VisibilityRule,
    list_lake_families,
)
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.reference.store import ReferenceStore
from ditto_kernel.query_clock import POST_CLOSE, PRE_OPEN, QueryClock, QueryPhase
from hypothesis import given, settings
from hypothesis import strategies as st

pytestmark = [pytest.mark.unit, pytest.mark.pit]

_CN_INDEX_MARKETS = frozenset({"CN", "SSE", "SZSE", "BSE", "CSI", "SW"})
_ETF_SHARE_COLUMNS = (
    "fund_shares",
    "share_as_of_date",
    "share_change_1d",
    "est_net_flow_cny",
)
_ETF_NAV_COLUMNS = (
    "unit_nav",
    "accum_nav",
    "nav_as_of_date",
    "nav_available_date",
    "nav_premium_rate",
)

# Fuzz query domain: 4 weeks in June 2026 including weekends + Fri Jun 19 holiday
_FUZZ_START = date(2026, 6, 1)
_FUZZ_END = date(2026, 6, 28)

# Statutory holiday closures inside our seeded calendar (May 1-5, Jun 19)
_HOLIDAYS = frozenset(
    {
        date(2026, 5, 1),
        date(2026, 5, 4),
        date(2026, 5, 5),
        date(2026, 6, 19),
    }
)

# Representative dates: normal days, Fridays, holiday bridge, future sentinel
_TRADING_DATES = (
    date(2026, 6, 1),  # Mon
    date(2026, 6, 5),  # Fri -> next open Mon Jun 8
    date(2026, 6, 12),  # Fri -> next open Mon Jun 15
    date(2026, 6, 18),  # Thu before Fri Jun 19 holiday -> next open Mon Jun 22
    date(2026, 6, 25),  # Thu
)
_SENTINEL_DATE = date(2026, 7, 6)
_SENTINEL_GDP_DATE = date(2026, 7, 20)
_EVENT_DATES = (
    date(2026, 6, 5),  # Fri trading day -> POST_CLOSE(Jun 5)
    date(2026, 6, 6),  # Sat weekend -> PRE_OPEN(Jun 8)
    date(2026, 6, 18),  # Thu trading day -> POST_CLOSE(Jun 18)
    date(2026, 6, 19),  # Fri holiday -> PRE_OPEN(Jun 22)
    date(2026, 6, 24),  # Wed trading day -> POST_CLOSE(Jun 24)
    _SENTINEL_DATE,  # Future sentinel -> never visible in fuzz window
)

_PHASES_ST = st.sampled_from((PRE_OPEN, POST_CLOSE))
_FUZZ_DATES_ST = st.dates(min_value=_FUZZ_START, max_value=_FUZZ_END)
_FUZZ_CLOCK_ST = st.builds(QueryClock, as_of_date=_FUZZ_DATES_ST, phase=_PHASES_ST)
_ANY_SAFE_DATES_ST = st.dates(
    min_value=date(1990, 1, 1),
    max_value=date(2099, 12, 30),
)
_ANY_CLOCK_ST = st.builds(QueryClock, as_of_date=_ANY_SAFE_DATES_ST, phase=_PHASES_ST)
_ASCII_TEXT_ST = st.text(
    alphabet=st.characters(min_codepoint=32, max_codepoint=126),
    max_size=16,
)

_CUMULATIVE_DATASET_KEYS: tuple[str, ...] = tuple(
    key
    for key, spec in LAKE_DATASET_SPECS.items()
    if spec.visibility_rule not in {"industry_half_open", "us_fred_alfred"}
)


@dataclass(frozen=True, slots=True)
class SeededPitLake:
    """Module-scoped seeded Tier 1 lake + calendar oracle for fast fuzz queries."""

    store: ReferenceStore
    service: LakeQueryService
    raw_frames: dict[str, pl.DataFrame]
    open_days: frozenset[date]
    next_open_map: dict[date, date]

    def announcement_slot(self, day: date) -> QueryClock:
        """Reference local-213 T1.8 announcement slot (PRE_OPEN next open)."""
        return QueryClock.pre_open(self.next_open_map[day])

    def cn_macro_slot(self, day: date) -> QueryClock:
        """Reference CN macro empirical-lag slot (same-day POST_CLOSE if open)."""
        if day in self.open_days:
            return QueryClock.post_close(day)
        return QueryClock.pre_open(self.next_open_map[day])

    def next_pre_open_slot(self, day: date) -> QueryClock:
        """Reference ADR 0021 next-trading-day PRE_OPEN visibility slot."""
        return QueryClock.pre_open(self.next_open_map[day])


def _build_calendar_days() -> tuple[
    list[tuple[date, bool]], frozenset[date], dict[date, date]
]:
    days: list[tuple[date, bool]] = []
    cur = date(2026, 5, 1)
    end = date(2026, 7, 31)
    while cur <= end:
        is_open = cur.weekday() < 5 and cur not in _HOLIDAYS
        days.append((cur, is_open))
        cur += timedelta(days=1)
    open_sorted = [d for d, is_open in days if is_open]
    open_set = frozenset(open_sorted)
    next_open_map: dict[date, date] = {}
    for d, _ in days:
        for cand in open_sorted:
            if cand > d:
                next_open_map[d] = cand
                break
    return days, open_set, next_open_map


def _seed_post_close_datasets(
    writer: LakePartitionWriter,
    raw_frames: dict[str, pl.DataFrame],
) -> None:
    all_dates = [*_TRADING_DATES, _SENTINEL_DATE]
    n = len(all_dates)

    # 1. eq_bars_daily (+ OK, SUSPECT_JUMP, and null adj_status rows)
    eq_rows: list[dict[str, Any]] = []
    for idx, td in enumerate(all_dates):
        is_sentinel = td == _SENTINEL_DATE
        px = 999999.0 if is_sentinel else 10.0 + idx
        eq_rows.append(
            {
                "instrument_id": 1,
                "trade_date": td,
                "ticker": "000001.SZ",
                "board": "main",
                "open": px,
                "high": px + 0.5,
                "low": px - 0.5,
                "close": px,
                "pre_close": px,
                "volume": 1000.0,
                "amount": 10000.0,
                "adj_factor": 1.0,
                "up_limit": px * 1.1,
                "down_limit": px * 0.9,
                "limit_rule": "NORMAL",
                "is_suspended": False,
                "is_st": False,
                "is_limit_up": False,
                "is_limit_down": False,
                "is_one_word_limit": False,
                "adj_status": "OK",
                "source": "tushare",
            }
        )
    # Quarantined SUSPECT_JUMP rows (including a future sentinel quarantined row)
    for td in (date(2026, 6, 5), date(2026, 6, 18), _SENTINEL_DATE):
        eq_rows.append(
            {
                "instrument_id": 2,
                "trade_date": td,
                "ticker": "920001.BJ",
                "board": "bse",
                "open": 5.0,
                "high": 5.5,
                "low": 4.5,
                "close": 5.2,
                "pre_close": 5.0,
                "volume": 500.0,
                "amount": 2500.0,
                "adj_factor": 5.0,
                "up_limit": 6.5,
                "down_limit": 3.5,
                "limit_rule": "NORMAL",
                "is_suspended": False,
                "is_st": False,
                "is_limit_up": False,
                "is_limit_down": False,
                "is_one_word_limit": False,
                "adj_status": "SUSPECT_JUMP",
                "source": "tushare",
            }
        )
    # Null adj_status row (must NOT be excluded by default quarantine filter)
    eq_rows.append(
        {
            "instrument_id": 3,
            "trade_date": date(2026, 6, 12),
            "ticker": "000002.SZ",
            "board": "main",
            "open": 8.0,
            "high": 8.2,
            "low": 7.9,
            "close": 8.1,
            "pre_close": 8.0,
            "volume": 800.0,
            "amount": 6400.0,
            "adj_factor": 1.0,
            "up_limit": 8.8,
            "down_limit": 7.2,
            "limit_rule": "NORMAL",
            "is_suspended": False,
            "is_st": False,
            "is_limit_up": False,
            "is_limit_down": False,
            "is_one_word_limit": False,
            "adj_status": None,
            "source": "tushare",
        }
    )
    eq_df = pl.DataFrame(eq_rows)
    writer.write_partition("eq_bars_daily", eq_df, partition_key="2026")
    raw_frames["eq_bars_daily"] = eq_df

    # 2. eq_valuation_daily
    pe_values = [
        9999.0 if d == _SENTINEL_DATE else 10.0 + i for i, d in enumerate(all_dates)
    ]
    basic_df = pl.DataFrame(
        {
            "instrument_id": [1] * n,
            "trade_date": all_dates,
            "ticker": ["000001.SZ"] * n,
            "pe": pe_values,
            "pe_ttm": [9.5] * n,
            "pb": [1.1] * n,
            "ps": [1.2] * n,
            "ps_ttm": [1.15] * n,
            "dividend_yield": [0.03] * n,
            "dividend_yield_ttm": [0.035] * n,
            "total_market_cap": [2e11] * n,
            "float_market_cap": [1.8e11] * n,
            "free_float_shares": [1e10] * n,
            "free_float_turnover_rate": [0.015] * n,
            "volume_ratio": [1.2] * n,
        }
    )
    writer.write_partition("eq_valuation_daily", basic_df, partition_key="2026")
    raw_frames["eq_valuation_daily"] = basic_df

    # 3. eq_moneyflow_daily
    net_amounts = [
        9e9 if d == _SENTINEL_DATE else 1e6 * (i + 1) for i, d in enumerate(all_dates)
    ]
    mf_df = pl.DataFrame(
        {
            "instrument_id": [1] * n,
            "trade_date": all_dates,
            "ticker": ["000001.SZ"] * n,
            "source_caliber": ["tushare"] * n,
            "net_amount": net_amounts,
            "buy_elg_amount": [5e5] * n,
            "sell_elg_amount": [1e5] * n,
            "buy_lg_amount": [6e5] * n,
            "sell_lg_amount": [2e5] * n,
            "buy_md_amount": [1e5] * n,
            "sell_md_amount": [1e5] * n,
            "buy_sm_amount": [1e5] * n,
            "sell_sm_amount": [1e5] * n,
            "net_amount_rate": [0.05] * n,
        }
    )
    writer.write_partition("eq_moneyflow_daily", mf_df, partition_key="2026")
    raw_frames["eq_moneyflow_daily"] = mf_df

    # 4. eq_chip_dist_daily
    cyq_df = pl.DataFrame(
        {
            "instrument_id": [1] * n,
            "trade_date": all_dates,
            "ticker": ["000001.SZ"] * n,
            "hist_low_price": [8.0] * n,
            "hist_high_price": [15.0] * n,
            "chip_cost_p05": [9.0] * n,
            "chip_cost_p15": [9.5] * n,
            "chip_cost_p50": [10.5] * n,
            "chip_cost_p85": [11.5] * n,
            "chip_cost_p95": [12.0] * n,
            "weighted_avg_cost": [10.6] * n,
            "winner_rate": [0.99 if d == _SENTINEL_DATE else 0.55 for d in all_dates],
        }
    )
    writer.write_partition("eq_chip_dist_daily", cyq_df, partition_key="2026")
    raw_frames["eq_chip_dist_daily"] = cyq_df

    # 5. eq_limit_hit_daily
    lim_df = pl.DataFrame(
        {
            "instrument_id": [1] * n,
            "trade_date": all_dates,
            "ticker": ["000001.SZ"] * n,
            "limit_type": ["U"] * n,
            "close": [11.0] * n,
            "change_rate": [0.10] * n,
            "amount": [1e8] * n,
            "limit_turnover_amount": [5e7] * n,
            "open_times": [0] * n,
            "limit_times": [1] * n,
        }
    )
    writer.write_partition("eq_limit_hit_daily", lim_df, partition_key="2026")
    raw_frames["eq_limit_hit_daily"] = lim_df

    # 6. eq_dragon_tiger_inst_daily
    top_df = pl.DataFrame(
        {
            "instrument_id": [1] * n,
            "trade_date": all_dates,
            "ticker": ["000001.SZ"] * n,
            "side": ["0"] * n,
            "seat_name": ["机构专用"] * n,
            "reason": ["涨停"] * n,
            "buy_amount": [1e7] * n,
            "sell_amount": [0.0] * n,
            "net_buy_amount": [1e7] * n,
        }
    )
    writer.write_partition("eq_dragon_tiger_inst_daily", top_df, partition_key="2026")
    raw_frames["eq_dragon_tiger_inst_daily"] = top_df

    # 7. idx_ths_sector_moneyflow_daily
    ind_flow_df = pl.DataFrame(
        {
            "trade_date": all_dates,
            "sector_code": ["881101.TI"] * n,
            "sector_name": ["银行"] * n,
            "lead_stock": ["平安银行"] * n,
            "change_rate": [0.01] * n,
            "constituent_count": [42] * n,
            "net_buy_amount": [2e9] * n,
            "net_sell_amount": [1e9] * n,
            "net_amount": [1e9] * n,
        }
    )
    writer.write_partition(
        "idx_ths_sector_moneyflow_daily", ind_flow_df, partition_key="2026"
    )
    raw_frames["idx_ths_sector_moneyflow_daily"] = ind_flow_df

    # 8. idx_valuation_daily
    idx_val_df = pl.DataFrame(
        {
            "index_code": ["000300.SH"] * n,
            "trade_date": all_dates,
            "total_market_cap": [5e13] * n,
            "float_market_cap": [3e13] * n,
            "pe": [12.0] * n,
            "pe_ttm": [11.5] * n,
            "pb": [1.3] * n,
            "turnover_rate": [0.005] * n,
        }
    )
    writer.write_dataset_frame("idx_valuation_daily", idx_val_df)
    raw_frames["idx_valuation_daily"] = idx_val_df

    # 9. fut_index_basis_daily
    basis_df = pl.DataFrame(
        {
            "trade_date": all_dates,
            "product": ["IF"] * n,
            "ticker": ["IF.CFX"] * n,
            "spot_index_code": ["000300.SH"] * n,
            "futures_close": [3980.0] * n,
            "futures_settle": [3982.0] * n,
            "spot_close": [4000.0] * n,
            "basis": [-20.0] * n,
            "basis_rate": [-0.005] * n,
            "annualized_basis_rate": [-0.06] * n,
            "volume": [70000.0] * n,
            "open_interest": [110000.0] * n,
        }
    )
    writer.write_partition("fut_index_basis_daily", basis_df, partition_key="all")
    raw_frames["fut_index_basis_daily"] = basis_df


def _seed_composite_and_offshore_datasets(
    store: ReferenceStore,
    writer: LakePartitionWriter,
    raw_frames: dict[str, pl.DataFrame],
) -> None:
    all_dates = [*_TRADING_DATES, _SENTINEL_DATE]
    n = len(all_dates)

    # 10. mkt_fx_commodity_bars_daily (next_pre_open_trade_date, year-partitioned)
    fx_closes = [
        9.99 if d == _SENTINEL_DATE else 7.20 + i * 0.01
        for i, d in enumerate(all_dates)
    ]
    fx_df = pl.DataFrame(
        {
            "symbol": ["USDCNH"] * n,
            "trade_date": all_dates,
            "category": ["fx"] * n,
            "close": fx_closes,
            "change_rate": [0.001] * n,
            "source": ["tushare"] * n,
        }
    )
    writer.write_partition("mkt_fx_commodity_bars_daily", fx_df, partition_key="2026")
    raw_frames["mkt_fx_commodity_bars_daily"] = fx_df

    # 11. etf_bars_nav_daily (etf_daily_composite + SUSPECT_JUMP quarantine)
    etf_rows: list[dict[str, Any]] = []
    for idx, td in enumerate(all_dates):
        qdii_nav_avail = store.offset_trading_days(td, 2, exchange="SSE")
        # Domestic ETF (nav_available_date == trade_date, share D+1)
        etf_rows.append(
            {
                "instrument_id": 10,
                "trade_date": td,
                "ticker": "510300.SH",
                "etf_category": "broad_equity",
                "open": 4.0,
                "high": 4.1,
                "low": 3.9,
                "close": 4.05 + idx * 0.01,
                "pre_close": 4.0,
                "volume": 1e7,
                "amount": 4e7,
                "adj_factor": 1.0,
                "adj_status": "OK",
                "unit_nav": 4.04 + idx * 0.01,
                "accum_nav": 4.04 + idx * 0.01,
                "nav_as_of_date": td,
                "nav_available_date": td,
                "nav_premium_rate": 0.0025,
                "lagged_premium_rate": 0.0025,
                "fund_shares": 1e9 + idx * 1e6,
                "share_as_of_date": td,
                "share_change_1d": 1e7,
                "est_net_flow_cny": 4.05e7,
                "settlement_cycle": 1,
                "price_limit_rate": 0.10,
                "source": "tushare",
            }
        )
        # QDII ETF (nav_available_date == D+2 trading days)
        etf_rows.append(
            {
                "instrument_id": 20,
                "trade_date": td,
                "ticker": "513100.SH",
                "etf_category": "cross_border_qdii",
                "open": 1.5,
                "high": 1.6,
                "low": 1.4,
                "close": 1.55 + idx * 0.01,
                "pre_close": 1.5,
                "volume": 5e6,
                "amount": 7.5e6,
                "adj_factor": 1.0,
                "adj_status": "OK",
                "unit_nav": 1.52 + idx * 0.01,
                "accum_nav": 1.52 + idx * 0.01,
                "nav_as_of_date": td,
                "nav_available_date": qdii_nav_avail,
                "nav_premium_rate": None,
                "lagged_premium_rate": 0.0197,
                "fund_shares": 2e8 + idx * 1e5,
                "share_as_of_date": td,
                "share_change_1d": 5e6,
                "est_net_flow_cny": 7.75e6,
                "settlement_cycle": 0,
                "price_limit_rate": 0.10,
                "source": "tushare",
            }
        )
    # QDII ETF with weekend nav_available_date (Sat Jun 6 -> PRE_OPEN Mon Jun 8)
    etf_rows.append(
        {
            "instrument_id": 21,
            "trade_date": date(2026, 6, 4),
            "ticker": "513500.SH",
            "etf_category": "cross_border_qdii",
            "open": 2.0,
            "high": 2.1,
            "low": 1.9,
            "close": 2.05,
            "pre_close": 2.0,
            "volume": 3e6,
            "amount": 6e6,
            "adj_factor": 1.0,
            "adj_status": "OK",
            "unit_nav": 2.02,
            "accum_nav": 2.02,
            "nav_as_of_date": date(2026, 6, 4),
            "nav_available_date": date(2026, 6, 6),
            "nav_premium_rate": None,
            "lagged_premium_rate": 0.0148,
            "fund_shares": 3e8,
            "share_as_of_date": date(2026, 6, 4),
            "share_change_1d": 2e6,
            "est_net_flow_cny": 4.1e6,
            "settlement_cycle": 0,
            "price_limit_rate": 0.10,
            "source": "tushare",
        }
    )
    # Quarantined SUSPECT_JUMP ETF rows (including future sentinel)
    for td in (date(2026, 6, 5), date(2026, 6, 18), _SENTINEL_DATE):
        etf_rows.append(
            {
                "instrument_id": 30,
                "trade_date": td,
                "ticker": "510500.SH",
                "etf_category": "broad_equity",
                "open": 6.0,
                "high": 6.1,
                "low": 5.9,
                "close": 6.05,
                "pre_close": 6.0,
                "volume": 2e6,
                "amount": 1.2e7,
                "adj_factor": 5.0,
                "adj_status": "SUSPECT_JUMP",
                "unit_nav": 6.04,
                "accum_nav": 6.04,
                "nav_as_of_date": td,
                "nav_available_date": td,
                "nav_premium_rate": 0.001,
                "lagged_premium_rate": 0.001,
                "fund_shares": 5e8,
                "share_as_of_date": td,
                "share_change_1d": 1e6,
                "est_net_flow_cny": 6.05e6,
                "settlement_cycle": 1,
                "price_limit_rate": 0.10,
                "source": "tushare",
            }
        )
    etf_df = pl.DataFrame(etf_rows)
    writer.write_partition("etf_bars_nav_daily", etf_df, partition_key="2026")
    raw_frames["etf_bars_nav_daily"] = etf_df

    # 12a. eq_margin_daily (next_pre_open_trade_date)
    margin_rows: list[dict[str, Any]] = [
        {
            "instrument_id": 1,
            "trade_date": td,
            "ticker": "000001.SZ",
            "margin_buy_balance": 1e9,
            "short_sell_balance": 1e7,
            "margin_buy_amount": 5e7,
            "short_sell_volume": 1000.0,
            "is_margin_eligible": True,
        }
        for td in all_dates
    ]
    margin_df = pl.DataFrame(margin_rows)
    writer.write_partition("eq_margin_daily", margin_df, partition_key="2026")
    raw_frames["eq_margin_daily"] = margin_df

    # 12b. corp_equity_pledge_weekly (next_pre_open_trade_date)
    pledge_rows: list[dict[str, Any]] = [
        {
            "instrument_id": 1,
            "trade_date": td,
            "ticker": "000001.SZ",
            "pledge_ratio": 0.05,
            "total_shares": 1e10,
        }
        for td in _EVENT_DATES
    ]
    pledge_df = pl.DataFrame(pledge_rows)
    writer.write_partition("corp_equity_pledge_weekly", pledge_df, partition_key="2026")
    raw_frames["corp_equity_pledge_weekly"] = pledge_df

    # 13. idx_bars_daily (CN markets: POST_CLOSE, Global/US/HK/null: next PRE_OPEN)
    idx_rows: list[dict[str, Any]] = []
    market_samples = (
        ("000300.SH", "CN"),
        ("000001.SH", "SSE"),
        ("399001.SZ", "SZSE"),
        ("899050.BJ", "BSE"),
        ("000905.SH", "CSI"),
        ("801010.SI", "sw"),
        ("SPX", "US"),
        ("HSI", "HK"),
        ("NDX", "GLOBAL"),
        ("DAX", None),
    )
    for td in all_dates:
        for code, market in market_samples:
            idx_rows.append(
                {
                    "index_code": code,
                    "trade_date": td,
                    "market": market,
                    "open": 4000.0,
                    "high": 4020.0,
                    "low": 3990.0,
                    "close": 999999.0 if td == _SENTINEL_DATE else 4010.0,
                    "pre_close": 4000.0,
                    "volume": 1e9,
                    "amount": 3e11,
                    "change_rate": 0.0025,
                }
            )
    idx_df = pl.DataFrame(idx_rows)
    writer.write_partition("idx_bars_daily", idx_df, partition_key="2026")
    raw_frames["idx_bars_daily"] = idx_df

    # 14. idx_constituent_weights_monthly (index_weights_next_pre_open on obs_date)
    w_df = pl.DataFrame(
        {
            "index_code": ["000300.SH"] * n,
            "instrument_id": [1] * n,
            "ticker": ["000001.SZ"] * n,
            "obs_date": all_dates,
            "weight": [0.99 if d == _SENTINEL_DATE else 0.05 for d in all_dates],
        }
    )
    writer.write_partition(
        "idx_constituent_weights_monthly", w_df, partition_key="2026"
    )
    raw_frames["idx_constituent_weights_monthly"] = w_df


def _seed_financial_and_event_datasets(
    writer: LakePartitionWriter,
    raw_frames: dict[str, pl.DataFrame],
) -> None:
    # Trading day, weekend, holiday, null first_ann_date fallback, double-null, sentinel
    fin_specs: list[tuple[int, str, date | None, date | None]] = [
        (1, "000001.SZ", date(2026, 6, 5), date(2026, 6, 5)),
        (2, "000002.SZ", date(2026, 6, 6), date(2026, 6, 6)),
        (3, "600000.SH", date(2026, 6, 19), date(2026, 6, 19)),
        (4, "600036.SH", None, date(2026, 6, 8)),
        (5, "600519.SH", None, date(2026, 6, 14)),
        (6, "601318.SH", date(2026, 6, 18), date(2026, 6, 18)),
        (99, "600999.SH", None, None),
        (9999, "688999.SH", _SENTINEL_DATE, _SENTINEL_DATE),
    ]

    fin_raw_df = pl.DataFrame(
        {
            "instrument_id": [s[0] for s in fin_specs],
            "ticker": [s[1] for s in fin_specs],
            "period_end_date": [date(2026, 3, 31)] * len(fin_specs),
            "first_ann_date": pl.Series([s[2] for s in fin_specs], dtype=pl.Date),
            "ann_date": pl.Series([s[3] for s in fin_specs], dtype=pl.Date),
            "statement_type": ["income"] * len(fin_specs),
            "report_type": [1] * len(fin_specs),
            "update_flag": [1] * len(fin_specs),
            "total_revenue": [1e9 * (i + 1) for i in range(len(fin_specs))],
            "operating_profit": [2e8] * len(fin_specs),
            "net_profit_parent": [1e8] * len(fin_specs),
            "basic_eps": [1.5] * len(fin_specs),
            "total_assets": [1e10] * len(fin_specs),
            "total_liabilities": [5e9] * len(fin_specs),
            "parent_equity": [5e9] * len(fin_specs),
            "operating_cash_flow": [2e8] * len(fin_specs),
        }
    )
    writer.write_partition("fin_statements_pit", fin_raw_df, partition_key="2026")
    raw_frames["fin_statements_pit"] = fin_raw_df

    fin_ttm_df = pl.DataFrame(
        {
            "instrument_id": [s[0] for s in fin_specs],
            "ticker": [s[1] for s in fin_specs],
            "period_end_date": [date(2026, 3, 31)] * len(fin_specs),
            "first_ann_date": pl.Series([s[2] for s in fin_specs], dtype=pl.Date),
            "ann_date": pl.Series([s[3] for s in fin_specs], dtype=pl.Date),
            "available_date": pl.Series(
                [s[2] or s[3] for s in fin_specs], dtype=pl.Date
            ),
            "revenue_q": [1e9] * len(fin_specs),
            "net_profit_q": [1e8] * len(fin_specs),
            "revenue_ttm": [4e9] * len(fin_specs),
            "net_profit_ttm": [4e8] * len(fin_specs),
            "deducted_net_profit_ttm": [3.8e8] * len(fin_specs),
            "roe_q": [0.03] * len(fin_specs),
            "fcff_ttm": [2e8] * len(fin_specs),
        }
    )
    writer.write_partition("fin_metrics_ttm", fin_ttm_df, partition_key="all")
    raw_frames["fin_metrics_ttm"] = fin_ttm_df

    # All 7 event_ann_date datasets
    m = len(_EVENT_DATES)
    iids = [i + 1 for i in range(m)]
    codes = [f"00000{i + 1}.SZ" for i in range(m)]

    earnings_df = pl.DataFrame(
        {
            "instrument_id": iids,
            "ticker": codes,
            "event_type": ["forecast"] * m,
            "period_end_date": [date(2026, 6, 30)] * m,
            "ann_date": list(_EVENT_DATES),
            "update_flag": [0] * m,
            "net_profit_yoy_min": [0.10] * m,
            "net_profit_yoy_max": [0.20] * m,
            "net_profit_min": [1e8] * m,
            "net_profit_max": [1.2e8] * m,
            "total_revenue": [5e9] * m,
            "net_profit_parent": [3e8] * m,
            "summary": ["预增"] * m,
        }
    )
    writer.write_partition("fin_earnings_events", earnings_df, partition_key="all")
    raw_frames["fin_earnings_events"] = earnings_df

    float_df = pl.DataFrame(
        {
            "instrument_id": iids,
            "ticker": codes,
            "ann_date": list(_EVENT_DATES),
            "unlock_date": [date(2026, 8, 1)] * m,
            "unlock_shares": [1e6] * m,
            "unlock_share_ratio": [0.02] * m,
            "holder_name": [f"股东{i}" for i in range(m)],
            "share_type": ["限售股"] * m,
        }
    )
    writer.write_partition("corp_share_unlock_events", float_df, partition_key="all")
    raw_frames["corp_share_unlock_events"] = float_df

    repurchase_df = pl.DataFrame(
        {
            "instrument_id": iids,
            "ticker": codes,
            "ann_date": list(_EVENT_DATES),
            "cutoff_date": list(_EVENT_DATES),
            "expiration_date": [date(2026, 12, 31)] * m,
            "stage": ["实施"] * m,
            "repurchased_shares": [1e6] * m,
            "amount": [1e7] * m,
        }
    )
    writer.write_partition("corp_repurchase_events", repurchase_df, partition_key="all")
    raw_frames["corp_repurchase_events"] = repurchase_df

    holder_num_df = pl.DataFrame(
        {
            "instrument_id": iids,
            "ticker": codes,
            "ann_date": list(_EVENT_DATES),
            "record_date": [date(2026, 5, 31)] * m,
            "holder_count": [200_000] * m,
        }
    )
    writer.write_partition(
        "corp_holder_count_events", holder_num_df, partition_key="all"
    )
    raw_frames["corp_holder_count_events"] = holder_num_df

    holder_trade_df = pl.DataFrame(
        {
            "instrument_id": iids,
            "ticker": codes,
            "ann_date": list(_EVENT_DATES),
            "holder_name": [f"股东{i}" for i in range(m)],
            "holder_type": ["C"] * m,
            "trade_direction": ["decrease"] * m,
            "change_shares": [5e5] * m,
            "change_ratio": [0.005] * m,
            "post_trade_shares": [1e7] * m,
            "post_trade_holding_ratio": [0.05] * m,
            "avg_price": [11.0] * m,
            "total_shares": [2e8] * m,
            "begin_date": list(_EVENT_DATES),
            "close_date": list(_EVENT_DATES),
        }
    )
    writer.write_partition(
        "corp_insider_trade_events", holder_trade_df, partition_key="all"
    )
    raw_frames["corp_insider_trade_events"] = holder_trade_df

    etf_div_df = pl.DataFrame(
        {
            "instrument_id": [10 + i for i in range(m)],
            "ticker": [f"51030{i}.SH" for i in range(m)],
            "ann_date": list(_EVENT_DATES),
            "stage": ["实施"] * m,
            "ex_date": [date(2026, 8, 10)] * m,
            "record_date": [date(2026, 8, 7)] * m,
            "pay_date": [date(2026, 8, 15)] * m,
            "cash_div_per_unit": [0.05] * m,
        }
    )
    writer.write_partition("etf_dividend_events", etf_div_df, partition_key="all")
    raw_frames["etf_dividend_events"] = etf_div_df

    from ditto_data.lake.schemas import attach_dividend_terms_hash

    ref_div_df = attach_dividend_terms_hash(
        pl.DataFrame(
            {
                "instrument_id": iids,
                "ticker": codes,
                "ann_date": list(_EVENT_DATES),
                "imp_ann_date": list(_EVENT_DATES),
                "ex_date": [date(2026, 8, 10)] * m,
                "period_end_date": [date(2025, 12, 31)] * m,
                "base_date": [date(2025, 12, 31)] * m,
                "record_date": [date(2026, 8, 7)] * m,
                "pay_date": [date(2026, 8, 15)] * m,
                "cash_div_per_share_pretax": [0.5] * m,
                "stock_div_per_share": [0.0] * m,
                "base_shares": [1000.0] * m,
                "stage": ["实施"] * m,
            }
        )
    )
    writer.write_partition("corp_dividend_events", ref_div_df, partition_key="all")
    raw_frames["corp_dividend_events"] = ref_div_df


def _seed_industry_and_macro_datasets(
    writer: LakePartitionWriter,
    raw_frames: dict[str, pl.DataFrame],
) -> None:
    # ref_industry_membership_intervals (industry_half_open)
    ind_df = pl.DataFrame(
        {
            "instrument_id": [1, 1, 1, 2, 2, 3],
            "ticker": [
                "000001.SZ",
                "000001.SZ",
                "000001.SZ",
                "000002.SZ",
                "000002.SZ",
                "600000.SH",
            ],
            "industry_code": [
                "801780.SI",
                "801790.SI",
                "801010.SI",
                "801050.SI",
                "801999.SI",
                "801888.SI",
            ],
            "l3_code": [
                "801780.SI",
                "801790.SI",
                "801010.SI",
                "801050.SI",
                "801999.SI",
                "801888.SI",
            ],
            "industry_name": [
                "银行",
                "非银金融",
                "农林牧渔",
                "有色金属",
                "未来行业",
                "哨兵行业",
            ],
            "effective_from": [
                date(2026, 6, 1),
                date(2026, 6, 10),
                date(2026, 6, 20),
                date(2026, 6, 12),
                _SENTINEL_DATE,
                date(2026, 7, 1),
            ],
            "effective_to": pl.Series(
                [
                    date(2026, 6, 10),
                    date(2026, 6, 20),
                    None,
                    date(2026, 6, 22),
                    None,
                    None,
                ],
                dtype=pl.Date,
            ),
        }
    )
    writer.write_partition(
        "ref_industry_membership_intervals", ind_df, partition_key="all"
    )
    raw_frames["ref_industry_membership_intervals"] = ind_df

    # macro_us_indicators_pit (market next PRE_OPEN + ALFRED revisions + retraction)
    fred_df = pl.DataFrame(
        {
            "indicator_code": [
                "US_BOND_YIELD_10Y",
                "US_BOND_YIELD_10Y",
                "US_BOND_YIELD_10Y",
                "US_BOND_YIELD_10Y",
                "US_FED_BALANCE_SHEET",
                "US_CPI_INDEX",
                "US_CPI_INDEX",
                "US_CPI_INDEX",
                "US_CPI_INDEX",
                "US_CPI_INDEX",
                "US_CPI_INDEX",
                "US_PAYROLLS",
                "US_PAYROLLS",
            ],
            "series_id": [
                "DGS10",
                "DGS10",
                "DGS10",
                "DGS10",
                "WALCL",
                "CPIAUCSL",
                "CPIAUCSL",
                "CPIAUCSL",
                "CPIAUCSL",
                "CPIAUCSL",
                "CPIAUCSL",
                "PAYEMS",
                "PAYEMS",
            ],
            "obs_date": [
                date(2026, 6, 4),
                date(2026, 6, 5),
                date(2026, 6, 18),
                _SENTINEL_DATE,
                date(2026, 6, 3),
                date(2026, 5, 1),
                date(2026, 5, 1),
                date(2026, 5, 1),
                date(2026, 5, 1),
                date(2026, 6, 1),
                date(2026, 6, 1),
                date(2026, 5, 1),
                date(2026, 5, 1),
            ],
            "realtime_start": [
                date(2026, 6, 4),
                date(2026, 6, 5),
                date(2026, 6, 18),
                _SENTINEL_DATE,
                date(2026, 6, 5),
                date(2026, 6, 4),
                date(2026, 6, 12),
                date(2026, 6, 18),
                _SENTINEL_DATE,
                date(2026, 6, 15),
                date(2026, 6, 24),
                date(2026, 6, 5),
                date(2026, 6, 18),
            ],
            "realtime_end": [
                date(9999, 12, 31),
                date(9999, 12, 31),
                date(9999, 12, 31),
                date(9999, 12, 31),
                date(9999, 12, 31),
                date(2026, 6, 12),
                date(2026, 6, 18),
                _SENTINEL_DATE,
                date(9999, 12, 31),
                date(2026, 6, 24),
                date(9999, 12, 31),
                date(2026, 6, 18),
                date(9999, 12, 31),
            ],
            "value": pl.Series(
                [
                    0.0420,
                    0.0425,
                    0.0430,
                    999999.0,
                    6_800_000.0,
                    315.1,
                    315.5,
                    315.9,
                    999999.0,
                    316.2,
                    316.8,
                    158_000.0,
                    None,
                ],
                dtype=pl.Float64,
            ),
            "is_pit_revised": [
                False,
                False,
                False,
                False,
                False,
                True,
                True,
                True,
                True,
                True,
                True,
                True,
                True,
            ],
            "frequency": [
                "daily",
                "daily",
                "daily",
                "daily",
                "weekly",
                "monthly",
                "monthly",
                "monthly",
                "monthly",
                "monthly",
                "monthly",
                "monthly",
                "monthly",
            ],
            "unit": [
                "decimal",
                "decimal",
                "decimal",
                "decimal",
                "million_usd",
                "index",
                "index",
                "index",
                "index",
                "index",
                "index",
                "thousands",
                "thousands",
            ],
        }
    )
    writer.write_partition("macro_us_indicators_pit", fred_df, partition_key="all")
    raw_frames["macro_us_indicators_pit"] = fred_df

    # macro_cn_indicators_pit (cn_macro_empirical_lag: visibility on available_date)
    cn_macro_df = pl.DataFrame(
        {
            "indicator_code": [
                "CN_PMI_MFG",
                "CN_BOND_YIELD_10Y",
                "CN_LPR_1Y",
                "CN_CPI_YOY",
                "CN_M2_YOY",
                "CN_IND_PROD_YOY",
                "CN_GDP_YOY",
            ],
            "obs_date": [
                date(2026, 5, 1),
                date(2026, 6, 5),
                date(2026, 6, 1),
                date(2026, 5, 1),
                date(2026, 5, 1),
                date(2026, 5, 1),
                date(2026, 4, 1),
            ],
            "period_end": [
                date(2026, 5, 31),
                date(2026, 6, 5),
                date(2026, 6, 6),
                date(2026, 5, 31),
                date(2026, 5, 31),
                date(2026, 5, 31),
                date(2026, 6, 30),
            ],
            "available_date": [
                date(2026, 6, 1),
                date(2026, 6, 5),
                date(2026, 6, 6),
                date(2026, 6, 12),
                date(2026, 6, 19),
                date(2026, 6, 24),
                _SENTINEL_GDP_DATE,
            ],
            "value": [50.2, 0.0215, 0.031, 0.004, 0.078, 0.056, 999.0],
            "frequency": [
                "monthly",
                "daily",
                "monthly",
                "monthly",
                "monthly",
                "monthly",
                "quarterly",
            ],
            "source": ["tushare"] * 7,
        }
    )
    writer.write_partition("macro_cn_indicators_pit", cn_macro_df, partition_key="all")
    raw_frames["macro_cn_indicators_pit"] = cn_macro_df


@pytest.fixture(scope="module")
def seeded_lake(tmp_path_factory: pytest.TempPathFactory) -> SeededPitLake:
    """Build and seed all 26 lake datasets once per module for sub-5s fuzzing."""
    root = tmp_path_factory.mktemp("hypothesis_pit_lake")
    state_root = root / "state"
    store = ReferenceStore(state_root)
    catalog_store = LakeCatalogStore(state_root)
    cal_days, open_set, next_open_map = _build_calendar_days()
    store.upsert_trading_calendar("SSE", cal_days)

    lake_root = root / "data" / "lake"
    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=catalog_store)
    raw_frames: dict[str, pl.DataFrame] = {}

    _seed_post_close_datasets(writer, raw_frames)
    _seed_composite_and_offshore_datasets(store, writer, raw_frames)
    _seed_financial_and_event_datasets(writer, raw_frames)
    _seed_industry_and_macro_datasets(writer, raw_frames)

    reader = LakePartitionReader(lake_root=lake_root)
    cache = LakeHotCache(reader=reader, catalog_store=catalog_store)
    service = LakeQueryService(cache=cache, reference_store=store)

    # Warm hot cache once so Hypothesis iterations run purely in memory
    for dataset_key in LAKE_DATASET_SPECS:
        cache.get_dataset(dataset_key)

    return SeededPitLake(
        store=store,
        service=service,
        raw_frames=raw_frames,
        open_days=open_set,
        next_open_map=next_open_map,
    )


def _pk_set(dataset_key: str, frame: pl.DataFrame) -> set[tuple[Any, ...]]:
    pk_cols = list(LAKE_DATASET_SPECS[dataset_key].primary_key_columns)
    if frame.is_empty():
        return set()
    return set(frame.select(pk_cols).iter_rows())


def _oracle_row_slot(
    lake: SeededPitLake,
    dataset_key: str,
    row: dict[str, Any],
) -> QueryClock | None:
    """Independent reference visibility slot for one row of a cumulative dataset."""
    spec = LAKE_DATASET_SPECS[dataset_key]
    rule = spec.visibility_rule
    slot: QueryClock | None = None

    if spec.quarantine_column and row.get(spec.quarantine_column) == "SUSPECT_JUMP":
        slot = None
    elif rule in {"post_close_trade_date", "etf_daily_composite"}:
        slot = QueryClock.post_close(row[spec.date_column])
    elif rule in {"next_pre_open_trade_date", "index_weights_next_pre_open"}:
        slot = lake.next_pre_open_slot(row[spec.date_column])
    elif rule == "financial_ann_date":
        anchor = (
            row["first_ann_date"]
            if row["first_ann_date"] is not None
            else row["ann_date"]
        )
        slot = lake.announcement_slot(anchor) if anchor is not None else None
    elif rule == "event_ann_date":
        anchor = row[spec.date_column]
        slot = lake.announcement_slot(anchor) if anchor is not None else None
    elif rule == "index_daily_market":
        market = row["market"]
        slot = (
            QueryClock.post_close(row["trade_date"])
            if isinstance(market, str) and market.upper() in _CN_INDEX_MARKETS
            else lake.next_pre_open_slot(row["trade_date"])
        )
    elif rule == "cn_macro_empirical_lag":
        slot = lake.cn_macro_slot(row["available_date"])
    else:
        msg = f"Unexpected cumulative visibility rule: {rule}"
        raise AssertionError(msg)
    return slot


def _oracle_visible_pks(
    lake: SeededPitLake,
    dataset_key: str,
    clock: QueryClock,
) -> set[tuple[Any, ...]]:
    pk_cols = LAKE_DATASET_SPECS[dataset_key].primary_key_columns
    expected: set[tuple[Any, ...]] = set()
    for row in lake.raw_frames[dataset_key].to_dicts():
        slot = _oracle_row_slot(lake, dataset_key, row)
        if slot is not None and slot <= clock:
            expected.add(tuple(row[col] for col in pk_cols))
    return expected


# ---------------------------------------------------------------------------
# 1. QueryClock Total Ordering, Parsing Round-Trip, and Fail-Closed Laws
# ---------------------------------------------------------------------------


@settings(max_examples=40, deadline=None)
@given(c1=_ANY_CLOCK_ST, c2=_ANY_CLOCK_ST, c3=_ANY_CLOCK_ST)
def test_query_clock_total_order_laws(
    c1: QueryClock,
    c2: QueryClock,
    c3: QueryClock,
) -> None:
    """QueryClock obeys total-order axioms and PRE_OPEN(D) < POST_CLOSE(D) < D+1."""
    d = c1.as_of_date
    pre_d = QueryClock.pre_open(d)
    post_d = QueryClock.post_close(d)
    pre_next = QueryClock.pre_open(d + timedelta(days=1))
    assert pre_d < post_d < pre_next
    assert pre_d.beijing_cutoff_label() == "09:00 CST"
    assert post_d.beijing_cutoff_label() == "20:30 CST"

    # Reflexivity on distinct equal instance
    c1_copy = QueryClock(as_of_date=c1.as_of_date, phase=c1.phase)
    assert c1 == c1_copy
    assert c1 <= c1_copy
    assert c1 >= c1_copy
    assert not (c1 < c1_copy)
    assert not (c1 > c1_copy)

    # Trichotomy & antisymmetry
    cmp_flags = (c1 < c2, c1 == c2, c1 > c2)
    assert sum(cmp_flags) == 1
    assert (c1 < c2) == (c2 > c1)
    assert (c1 <= c2) == (c2 >= c1)
    le_12 = c1 <= c2
    le_21 = c2 <= c1
    assert (le_12 and le_21) == (c1 == c2)

    # Order isomorphism with slot_key & injectivity of cache key
    assert (c1 < c2) == (c1.slot_key() < c2.slot_key())
    assert (c1 == c2) == (c1.to_cache_key() == c2.to_cache_key())

    # Transitivity
    ordered = sorted([c1, c2, c3])
    assert ordered[0] <= ordered[1] <= ordered[2]
    assert ordered[0] <= ordered[2]
    if ordered[0] < ordered[1] and ordered[1] < ordered[2]:
        assert ordered[0] < ordered[2]


@settings(max_examples=40, deadline=None)
@given(
    d=_ANY_SAFE_DATES_ST,
    phase=_PHASES_ST,
    pad_left=st.sampled_from(("", " ", "  ")),
    pad_right=st.sampled_from(("", " ", "\t")),
)
def test_query_clock_parse_round_trip(
    d: date,
    phase: QueryPhase,
    pad_left: str,
    pad_right: str,
) -> None:
    """QueryClock.parse round-trips date and canonical ISO strings."""
    direct = QueryClock(as_of_date=d, phase=phase)
    assert QueryClock.parse(d, phase) == direct
    assert QueryClock.parse(f"{pad_left}{d.isoformat()}{pad_right}", phase) == direct


@settings(max_examples=40, deadline=None)
@given(
    bad_phase=_ASCII_TEXT_ST.filter(lambda s: s not in {PRE_OPEN, POST_CLOSE}),
    d=_ANY_SAFE_DATES_ST,
)
def test_query_clock_rejects_invalid_phase_and_date_fail_closed(
    bad_phase: str,
    d: date,
) -> None:
    """Invalid phases, missing dates, datetimes, and malformed strings fail closed."""
    with pytest.raises(ValueError):
        QueryClock.parse(d, bad_phase)
    with pytest.raises(ValueError):
        QueryClock(as_of_date=d, phase=cast(QueryPhase, bad_phase))
    with pytest.raises(ValueError):
        QueryClock.parse(None, PRE_OPEN)
    with pytest.raises(ValueError):
        QueryClock.parse(d, None)
    with pytest.raises(TypeError):
        QueryClock(as_of_date=datetime(d.year, d.month, d.day), phase=PRE_OPEN)
    with pytest.raises(TypeError):
        QueryClock.parse(datetime(d.year, d.month, d.day), POST_CLOSE)
    with pytest.raises(TypeError):
        QueryClock(as_of_date=cast(date, d.isoformat()), phase=PRE_OPEN)
    with pytest.raises(ValueError):
        QueryClock.parse(d.strftime("%Y%m%d"), PRE_OPEN)
    with pytest.raises(ValueError):
        QueryClock.parse(f"{d.isoformat()}T09:00:00", PRE_OPEN)


def test_lake_query_service_fails_closed_without_query_clock(
    seeded_lake: SeededPitLake,
) -> None:
    """LakeQueryService rejects None, bare dates, and strings instead of QueryClock."""
    for bad_clock in (None, date(2026, 6, 5), "2026-06-05:POST_CLOSE"):
        with pytest.raises(TypeError):
            seeded_lake.service.query("eq_bars_daily", clock=cast(Any, bad_clock))


# ---------------------------------------------------------------------------
# 2. Coverage Guard & Exhaustive All-27-Dataset Boundary Sweep
# ---------------------------------------------------------------------------


def test_seeded_lake_covers_all_26_datasets_18_families_and_11_rules(
    seeded_lake: SeededPitLake,
) -> None:
    """Verify all registered datasets, families, and rules are oracle-exact."""
    assert set(seeded_lake.raw_frames) == set(LAKE_DATASET_SPECS)
    assert len(LAKE_DATASET_SPECS) == 27
    assert len(list_lake_families()) == 20

    seeded_rules = {
        LAKE_DATASET_SPECS[key].visibility_rule
        for key, frame in seeded_lake.raw_frames.items()
        if frame.height > 0
    }
    all_rules = set(get_args(VisibilityRule.__value__))
    assert seeded_rules == all_rules
    assert len(all_rules) == 10

    # Deterministic full sweep across all 24 cumulative datasets over critical slots
    boundary_clocks = (
        QueryClock.pre_open(date(2026, 6, 5)),
        QueryClock.post_close(date(2026, 6, 6)),  # Weekend Sat
        QueryClock.pre_open(date(2026, 6, 8)),  # Post-weekend Mon
        QueryClock.post_close(date(2026, 6, 19)),  # Statutory holiday Fri
        QueryClock.pre_open(date(2026, 6, 22)),  # Post-holiday Mon
    )
    for dataset_key in _CUMULATIVE_DATASET_KEYS:
        prev_keys: set[tuple[Any, ...]] = set()
        for clock in boundary_clocks:
            df = seeded_lake.service.query(dataset_key, clock=clock)
            actual = _pk_set(dataset_key, df)
            expected = _oracle_visible_pks(seeded_lake, dataset_key, clock)
            assert actual == expected, f"{dataset_key} mismatch at {clock}"
            assert prev_keys <= actual, f"{dataset_key} regressed at {clock}"
            prev_keys = actual


# ---------------------------------------------------------------------------
# 3. Zero Future Leakage + Strict Monotonicity Across Cumulative Rules
# ---------------------------------------------------------------------------


@settings(max_examples=40, deadline=None)
@given(
    dataset_key=st.sampled_from(_CUMULATIVE_DATASET_KEYS),
    c_a=_FUZZ_CLOCK_ST,
    c_b=_FUZZ_CLOCK_ST,
)
def test_hypothesis_cumulative_rules_zero_leakage_and_monotonicity(
    seeded_lake: SeededPitLake,
    dataset_key: str,
    c_a: QueryClock,
    c_b: QueryClock,
) -> None:
    """For random cumulative dataset and c1 <= c2, zero leakage & monotonicity."""
    c1, c2 = (c_a, c_b) if c_a <= c_b else (c_b, c_a)

    df1 = seeded_lake.service.query(dataset_key, clock=c1)
    df2 = seeded_lake.service.query(dataset_key, clock=c2)

    keys1 = _pk_set(dataset_key, df1)
    keys2 = _pk_set(dataset_key, df2)
    expected1 = _oracle_visible_pks(seeded_lake, dataset_key, c1)
    expected2 = _oracle_visible_pks(seeded_lake, dataset_key, c2)

    assert keys1 == expected1, f"{dataset_key} mismatch at {c1}"
    assert keys2 == expected2, f"{dataset_key} mismatch at {c2}"
    assert keys1 <= keys2, f"{dataset_key} violated monotonicity {c1} <= {c2}"


@settings(max_examples=40, deadline=None)
@given(
    dataset_key=st.sampled_from(_CUMULATIVE_DATASET_KEYS),
    d=st.dates(min_value=_FUZZ_START, max_value=_FUZZ_END - timedelta(days=1)),
)
def test_hypothesis_adjacent_phase_chain_monotonicity(
    seeded_lake: SeededPitLake,
    dataset_key: str,
    d: date,
) -> None:
    """Verify visible(PRE_OPEN(D)) <= visible(POST_CLOSE(D)) <= PRE_OPEN(D+1)."""
    c_pre = QueryClock.pre_open(d)
    c_post = QueryClock.post_close(d)
    c_next_pre = QueryClock.pre_open(d + timedelta(days=1))
    assert c_pre < c_post < c_next_pre

    pre_df = seeded_lake.service.query(dataset_key, clock=c_pre)
    post_df = seeded_lake.service.query(dataset_key, clock=c_post)
    next_df = seeded_lake.service.query(dataset_key, clock=c_next_pre)

    k_pre = _pk_set(dataset_key, pre_df)
    k_post = _pk_set(dataset_key, post_df)
    k_next = _pk_set(dataset_key, next_df)
    assert k_pre <= k_post <= k_next, f"{dataset_key} failed chain at {d}"

    # Future sentinels strictly beyond the fuzz window must never appear
    date_col = LAKE_DATASET_SPECS[dataset_key].date_column
    if not next_df.is_empty() and date_col in next_df.columns:
        dates = next_df.get_column(date_col).drop_nulls().to_list()
        assert _SENTINEL_DATE not in dates, f"{dataset_key} leaked at {c_next_pre}"
        assert _SENTINEL_GDP_DATE not in dates, f"{dataset_key} leaked GDP sentinel"


# ---------------------------------------------------------------------------
# 4. Composite & Specialized Visibility Rules
# ---------------------------------------------------------------------------


@settings(max_examples=40, deadline=None)
@given(c_a=_FUZZ_CLOCK_ST, c_b=_FUZZ_CLOCK_ST)
def test_hypothesis_etf_daily_composite_column_masking_and_monotonicity(
    seeded_lake: SeededPitLake,
    c_a: QueryClock,
    c_b: QueryClock,
) -> None:
    """ETF bars, D+1 shares, and domestic/QDII NAVs obey zero-leakage & monotonicity."""
    c1, c2 = (c_a, c_b) if c_a <= c_b else (c_b, c_a)
    df1 = seeded_lake.service.query("etf_bars_nav_daily", clock=c1)
    df2 = seeded_lake.service.query("etf_bars_nav_daily", clock=c2)

    map1 = {(r["instrument_id"], r["trade_date"]): r for r in df1.to_dicts()}
    map2 = {(r["instrument_id"], r["trade_date"]): r for r in df2.to_dicts()}
    assert set(map1) <= set(map2)

    # Cell-level monotonicity for share & NAV fields
    for key, row1 in map1.items():
        row2 = map2[key]
        for col in (*_ETF_SHARE_COLUMNS, *_ETF_NAV_COLUMNS):
            if row1[col] is not None:
                assert row2[col] == row1[col]
        # The lagged premium is computed only from NAVs published by the bar's
        # own day: it arrives with the bar, whatever the same-day NAV knows, and
        # never changes afterwards.
        assert row1["lagged_premium_rate"] is not None
        assert row2["lagged_premium_rate"] == row1["lagged_premium_rate"]

    # Zero future leakage for bars, shares, and NAVs at both clocks
    for clock, row_map in ((c1, map1), (c2, map2)):
        for row in row_map.values():
            assert row["lagged_premium_rate"] is not None
            assert QueryClock.post_close(row["trade_date"]) <= clock
            if row["fund_shares"] is not None:
                assert row["share_as_of_date"] is not None
                assert seeded_lake.next_pre_open_slot(row["share_as_of_date"]) <= clock
            else:
                for col in _ETF_SHARE_COLUMNS:
                    assert row[col] is None
            if row["unit_nav"] is not None:
                assert row["nav_available_date"] is not None
                assert seeded_lake.announcement_slot(row["nav_available_date"]) <= clock
            else:
                for col in _ETF_NAV_COLUMNS:
                    assert row[col] is None


def test_etf_daily_exact_share_d_plus_1_and_qdii_nav_boundaries(
    seeded_lake: SeededPitLake,
) -> None:
    """Exact boundary check: shares null at POST_CLOSE(D), QDII NAV null until D+2."""
    for td in _TRADING_DATES:
        post_d = seeded_lake.service.query(
            "etf_bars_nav_daily", clock=QueryClock.post_close(td)
        )
        post_rows = {
            r["instrument_id"]: r
            for r in post_d.filter(pl.col("trade_date") == td).to_dicts()
        }
        assert set(post_rows) == {10, 20}
        assert post_rows[10]["fund_shares"] is None
        assert post_rows[20]["fund_shares"] is None
        # T1.8: both domestic and QDII NAVs are masked at POST_CLOSE(D)
        assert post_rows[10]["unit_nav"] is None
        assert post_rows[20]["unit_nav"] is None

        next_td = seeded_lake.next_open_map[td]
        next_pre = seeded_lake.service.query(
            "etf_bars_nav_daily", clock=QueryClock.pre_open(next_td)
        )
        next_rows = {
            r["instrument_id"]: r
            for r in next_pre.filter(pl.col("trade_date") == td).to_dicts()
        }
        assert next_rows[10]["fund_shares"] is not None
        assert next_rows[10]["unit_nav"] is not None
        assert next_rows[20]["fund_shares"] is not None
        assert next_rows[20]["unit_nav"] is None

        qdii_avail = seeded_lake.store.offset_trading_days(td, 2, exchange="SSE")
        post_qdii = seeded_lake.service.query(
            "etf_bars_nav_daily", clock=QueryClock.post_close(qdii_avail)
        )
        post_qdii_row = post_qdii.filter(
            (pl.col("instrument_id") == 20) & (pl.col("trade_date") == td)
        ).to_dicts()[0]
        assert post_qdii_row["unit_nav"] is None

        qdii_next_pre = seeded_lake.service.query(
            "etf_bars_nav_daily",
            clock=QueryClock.pre_open(seeded_lake.next_open_map[qdii_avail]),
        )
        qdii_vis_row = qdii_next_pre.filter(
            (pl.col("instrument_id") == 20) & (pl.col("trade_date") == td)
        ).to_dicts()[0]
        assert qdii_vis_row["unit_nav"] is not None
        assert qdii_vis_row["nav_available_date"] == qdii_avail

    # Weekend nav_available_date (Sat Jun 6) hidden Sat, visible PRE_OPEN(Mon Jun 8)
    sat_df = seeded_lake.service.query(
        "etf_bars_nav_daily", clock=QueryClock.post_close(date(2026, 6, 6))
    )
    sat_row = sat_df.filter(pl.col("instrument_id") == 21).to_dicts()[0]
    assert sat_row["unit_nav"] is None

    mon_df = seeded_lake.service.query(
        "etf_bars_nav_daily", clock=QueryClock.pre_open(date(2026, 6, 8))
    )
    mon_row = mon_df.filter(pl.col("instrument_id") == 21).to_dicts()[0]
    assert mon_row["unit_nav"] == 2.02


@settings(max_examples=40, deadline=None)
@given(clock=_FUZZ_CLOCK_ST)
def test_hypothesis_pledge_margin_and_index_daily_composite(
    seeded_lake: SeededPitLake,
    clock: QueryClock,
) -> None:
    """Margin, pledge & global defer to next PRE_OPEN; CN uses POST_CLOSE."""
    margin_df = seeded_lake.service.query("eq_margin_daily", clock=clock)
    for row in margin_df.to_dicts():
        assert seeded_lake.next_pre_open_slot(row["trade_date"]) <= clock

    pledge_df = seeded_lake.service.query("corp_equity_pledge_weekly", clock=clock)
    for row in pledge_df.to_dicts():
        assert seeded_lake.next_pre_open_slot(row["trade_date"]) <= clock

    idx_df = seeded_lake.service.query("idx_bars_daily", clock=clock)
    for row in idx_df.to_dicts():
        market = row["market"]
        if isinstance(market, str) and market.upper() in _CN_INDEX_MARKETS:
            assert QueryClock.post_close(row["trade_date"]) <= clock
        else:
            assert seeded_lake.next_pre_open_slot(row["trade_date"]) <= clock


@settings(max_examples=40, deadline=None)
@given(
    dataset_key=st.sampled_from(("fin_statements_pit", "fin_metrics_ttm")),
    clock=_FUZZ_CLOCK_ST,
)
def test_hypothesis_financial_weekend_holiday_and_null_fallback(
    seeded_lake: SeededPitLake,
    dataset_key: str,
    clock: QueryClock,
) -> None:
    """Financial disclosures shift non-trading dates to next PRE_OPEN and drop nulls."""
    df = seeded_lake.service.query(dataset_key, clock=clock)
    iids = set(df["instrument_id"].to_list()) if not df.is_empty() else set()
    assert 99 not in iids
    assert 9999 not in iids

    # Weekend Sat Jun 6 (#2) -> PRE_OPEN(Mon Jun 8)
    assert (2 in iids) == (QueryClock.pre_open(date(2026, 6, 8)) <= clock)
    # Holiday Fri Jun 19 (#3) -> PRE_OPEN(Mon Jun 22)
    assert (3 in iids) == (QueryClock.pre_open(date(2026, 6, 22)) <= clock)
    # Null f_ann_date -> trading ann_date Mon Jun 8 (#4) -> PRE_OPEN(Tue Jun 9)
    assert (4 in iids) == (QueryClock.pre_open(date(2026, 6, 9)) <= clock)
    # Null f_ann_date -> weekend ann_date Sun Jun 14 (#5) -> PRE_OPEN(Mon Jun 15)
    assert (5 in iids) == (QueryClock.pre_open(date(2026, 6, 15)) <= clock)

    # Range filter on coalesced date preserves null-f_ann_date fallback rows
    ranged = seeded_lake.service.query(
        dataset_key,
        clock=clock,
        start_date=date(2026, 6, 1),
        end_date=date(2026, 6, 28),
    )
    ranged_iids = (
        set(ranged["instrument_id"].to_list()) if not ranged.is_empty() else set()
    )
    assert ranged_iids == iids


@settings(max_examples=40, deadline=None)
@given(clock=_FUZZ_CLOCK_ST)
def test_hypothesis_industry_half_open_exact_membership(
    seeded_lake: SeededPitLake,
    clock: QueryClock,
) -> None:
    """industry_half_open enforces [effective_from, effective_to) without leakage."""
    df = seeded_lake.service.query("ref_industry_membership_intervals", clock=clock)
    as_of = clock.as_of_date

    expected = {
        (r["instrument_id"], r["industry_code"], r["effective_from"])
        for r in seeded_lake.raw_frames["ref_industry_membership_intervals"].to_dicts()
        if r["effective_from"] <= as_of
        and (r["effective_to"] is None or as_of < r["effective_to"])
    }
    actual = _pk_set("ref_industry_membership_intervals", df)
    assert actual == expected

    for row in df.to_dicts():
        assert row["effective_from"] <= as_of
        assert row["effective_to"] is None or as_of < row["effective_to"]
        assert row["industry_code"] not in {"801999.SI", "801888.SI"}

    # Instrument 1 has contiguous coverage across the fuzz window: always 1 row
    inst1 = df.filter(pl.col("instrument_id") == 1)
    assert inst1.height == 1

    # Half-open depends only on as_of_date: PRE_OPEN(D) == POST_CLOSE(D)
    pre_keys = _pk_set(
        "ref_industry_membership_intervals",
        seeded_lake.service.query(
            "ref_industry_membership_intervals", clock=QueryClock.pre_open(as_of)
        ),
    )
    post_keys = _pk_set(
        "ref_industry_membership_intervals",
        seeded_lake.service.query(
            "ref_industry_membership_intervals", clock=QueryClock.post_close(as_of)
        ),
    )
    assert pre_keys == post_keys


@settings(max_examples=40, deadline=None)
@given(c_a=_FUZZ_CLOCK_ST, c_b=_FUZZ_CLOCK_ST)
def test_hypothesis_us_fred_alfred_vintage_selection_and_monotonicity(
    seeded_lake: SeededPitLake,
    c_a: QueryClock,
    c_b: QueryClock,
) -> None:
    """US FRED market + ALFRED vintage selection leak nothing and stay monotonic."""
    c1, c2 = (c_a, c_b) if c_a <= c_b else (c_b, c_a)
    raw_rows = seeded_lake.raw_frames["macro_us_indicators_pit"].to_dicts()

    results: list[tuple[QueryClock, pl.DataFrame]] = []
    for clock in (c1, c2):
        df = seeded_lake.service.query("macro_us_indicators_pit", clock=clock)
        results.append((clock, df))
        rows = df.to_dicts()

        # Zero future vintage leakage on realtime_start
        for row in rows:
            assert seeded_lake.next_pre_open_slot(row["realtime_start"]) <= clock
            assert row["value"] is not None
            assert row["value"] != 999999.0

        expected_market = {
            (r["indicator_code"], r["obs_date"], r["realtime_start"]): r["value"]
            for r in raw_rows
            if not r["is_pit_revised"]
            and r["value"] is not None
            and seeded_lake.next_pre_open_slot(r["realtime_start"]) <= clock
        }
        actual_market = {
            (r["indicator_code"], r["obs_date"], r["realtime_start"]): r["value"]
            for r in rows
            if not r["is_pit_revised"]
        }
        assert actual_market == expected_market

        # Backward as-of vintage selection for ALFRED rows (including null retraction)
        pit_by_key: dict[tuple[str, date], list[dict[str, Any]]] = {}
        for r in raw_rows:
            if (
                r["is_pit_revised"]
                and seeded_lake.next_pre_open_slot(r["realtime_start"]) <= clock
            ):
                pit_by_key.setdefault((r["indicator_code"], r["obs_date"]), []).append(
                    r
                )

        expected_pit: dict[tuple[str, date], tuple[date, float]] = {}
        for key, vintages in pit_by_key.items():
            latest = max(vintages, key=lambda item: item["realtime_start"])
            if latest["value"] is not None:
                expected_pit[key] = (latest["realtime_start"], latest["value"])

        pit_rows = [r for r in rows if r["is_pit_revised"]]
        pit_keys = [(r["indicator_code"], r["obs_date"]) for r in pit_rows]
        assert len(pit_keys) == len(set(pit_keys))
        actual_pit = {
            (r["indicator_code"], r["obs_date"]): (r["realtime_start"], r["value"])
            for r in pit_rows
        }
        assert actual_pit == expected_pit

    # Monotonicity of visible (series_id, obs_date) for non-retracted series
    def _non_retracted_obs(df: pl.DataFrame) -> dict[tuple[str, date], date]:
        return {
            (r["series_id"], r["obs_date"]): r["realtime_start"]
            for r in df.to_dicts()
            if r["indicator_code"] != "US_PAYROLLS"
        }

    obs1 = _non_retracted_obs(results[0][1])
    obs2 = _non_retracted_obs(results[1][1])
    assert set(obs1) <= set(obs2)
    for key, rt1 in obs1.items():
        assert rt1 <= obs2[key]


@settings(max_examples=40, deadline=None)
@given(
    dataset_key=st.sampled_from(("eq_bars_daily", "etf_bars_nav_daily")),
    clock=_FUZZ_CLOCK_ST,
)
def test_hypothesis_suspect_jump_quarantine_exclusion_and_opt_in(
    seeded_lake: SeededPitLake,
    dataset_key: str,
    clock: QueryClock,
) -> None:
    """SUSPECT_JUMP rows stay hidden by default and appear only when opted in."""
    default_df = seeded_lake.service.query(dataset_key, clock=clock)
    with_q_df = seeded_lake.service.query(
        dataset_key, clock=clock, include_quarantined=True
    )

    if not default_df.is_empty():
        statuses = default_df["adj_status"].drop_nulls().to_list()
        assert "SUSPECT_JUMP" not in statuses

    default_pks = _pk_set(dataset_key, default_df)
    with_q_pks = _pk_set(dataset_key, with_q_df)
    assert default_pks <= with_q_pks

    # Delta rows under include_quarantined=True are strictly visible SUSPECT_JUMP
    expected_q_pks = {
        (r["instrument_id"], r["trade_date"])
        for r in seeded_lake.raw_frames[dataset_key].to_dicts()
        if r["adj_status"] == "SUSPECT_JUMP"
        and QueryClock.post_close(r["trade_date"]) <= clock
    }
    assert with_q_pks - default_pks == expected_q_pks
    assert all(td != _SENTINEL_DATE for _, td in with_q_pks)
