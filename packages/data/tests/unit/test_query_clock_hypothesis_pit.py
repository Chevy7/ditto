"""Property-based PIT fuzz tests for QueryClock and LakeQueryService.

Covers QueryClock total-ordering / parsing laws and zero-future-leakage +
monotonicity invariants across all 34 Tier 1 lake datasets (22 families,
7 visibility rules) over a multi-week seeded lake with weekends, a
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
from ditto_data.lake.corporate_events import enrich_event_lifecycle_columns
from ditto_data.lake.layout import (
    LAKE_DATASET_SPECS,
    VisibilityRule,
    list_lake_families,
)
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.schemas import attach_dividend_terms_hash
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.reference.store import ReferenceStore
from ditto_kernel.query_clock import POST_CLOSE, PRE_OPEN, QueryClock, QueryPhase
from hypothesis import given, settings
from hypothesis import strategies as st

pytestmark = [pytest.mark.unit, pytest.mark.pit]

_OPEN_ENDED = date(9999, 12, 31)
_ETF_NAV_SHARE_COLUMNS = ("fund_shares", "share_available_date")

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
    date(2026, 6, 5),  # Fri trading day -> PRE_OPEN(Mon Jun 8)
    date(2026, 6, 6),  # Sat weekend -> PRE_OPEN(Mon Jun 8)
    date(2026, 6, 18),  # Thu trading day -> PRE_OPEN(Mon Jun 22)
    date(2026, 6, 19),  # Fri holiday -> PRE_OPEN(Mon Jun 22)
    date(2026, 6, 24),  # Wed trading day -> PRE_OPEN(Thu Jun 25)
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
    if spec.visibility_rule
    not in {"intervals_half_open", "us_fred_alfred", "cn_macro_vintages"}
)
_INTERVAL_DATASET_KEYS: tuple[str, ...] = (
    "ref_industry_intervals",
    "ref_security_status_intervals",
    "ref_margin_eligibility_intervals",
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

    # 1. eq_bar_daily (+ OK, SUSPECT_JUMP, and null adj_status rows)
    eq_rows: list[dict[str, Any]] = []
    for idx, td in enumerate(all_dates):
        is_sentinel = td == _SENTINEL_DATE
        px = 999999.0 if is_sentinel else 10.0 + idx
        eq_rows.append(
            {
                "instrument_id": 1,
                "trade_date": td,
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
                "adj_status": "OK",
            }
        )
    # Quarantined SUSPECT_JUMP rows (including a future sentinel quarantined row)
    for td in (date(2026, 6, 5), date(2026, 6, 18), _SENTINEL_DATE):
        eq_rows.append(
            {
                "instrument_id": 2,
                "trade_date": td,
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
                "adj_status": "SUSPECT_JUMP",
            }
        )
    # Null adj_status row (must NOT be excluded by default quarantine filter)
    eq_rows.append(
        {
            "instrument_id": 3,
            "trade_date": date(2026, 6, 12),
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
            "adj_status": None,
        }
    )
    eq_df = pl.DataFrame(eq_rows)
    writer.write_partition("eq_bar_daily", eq_df, partition_key="2026")
    raw_frames["eq_bar_daily"] = eq_df

    # 2. eq_valuation_daily
    pe_values = [
        9999.0 if d == _SENTINEL_DATE else 10.0 + i for i, d in enumerate(all_dates)
    ]
    basic_df = pl.DataFrame(
        {
            "instrument_id": [1] * n,
            "trade_date": all_dates,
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

    # 4. eq_chip_distribution_daily
    cyq_df = pl.DataFrame(
        {
            "instrument_id": [1] * n,
            "trade_date": all_dates,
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
    writer.write_partition("eq_chip_distribution_daily", cyq_df, partition_key="2026")
    raw_frames["eq_chip_distribution_daily"] = cyq_df

    # 5. eq_limit_hit_daily
    lim_df = pl.DataFrame(
        {
            "instrument_id": [1] * n,
            "trade_date": all_dates,
            "limit_type": ["U"] * n,
            "limit_turnover_amount": [5e7] * n,
            "open_times": [0] * n,
            "limit_times": [1] * n,
        }
    )
    writer.write_partition("eq_limit_hit_daily", lim_df, partition_key="2026")
    raw_frames["eq_limit_hit_daily"] = lim_df

    # 6. eq_dragon_tiger_seat_daily
    top_df = pl.DataFrame(
        {
            "instrument_id": [1] * n,
            "trade_date": all_dates,
            "side": ["0"] * n,
            "seat_name": ["机构专用"] * n,
            "reason": ["涨停"] * n,
            "buy_amount": [1e7] * n,
            "sell_amount": [0.0] * n,
            "net_buy_amount": [1e7] * n,
        }
    )
    writer.write_partition("eq_dragon_tiger_seat_daily", top_df, partition_key="2026")
    raw_frames["eq_dragon_tiger_seat_daily"] = top_df

    # 7. etf_bar_daily (+ OK and SUSPECT_JUMP rows)
    etf_bar_rows: list[dict[str, Any]] = []
    for idx, td in enumerate(all_dates):
        etf_bar_rows.append(
            {
                "instrument_id": 10,
                "trade_date": td,
                "open": 4.0,
                "high": 4.1,
                "low": 3.9,
                "close": 9999.0 if td == _SENTINEL_DATE else 4.05 + idx * 0.01,
                "pre_close": 4.0,
                "volume": 1e7,
                "amount": 4e7,
                "adj_factor": 1.0,
                "adj_status": "OK",
            }
        )
        etf_bar_rows.append(
            {
                "instrument_id": 20,
                "trade_date": td,
                "open": 1.5,
                "high": 1.6,
                "low": 1.4,
                "close": 9999.0 if td == _SENTINEL_DATE else 1.55 + idx * 0.01,
                "pre_close": 1.5,
                "volume": 5e6,
                "amount": 7.5e6,
                "adj_factor": 1.0,
                "adj_status": "OK",
            }
        )
    for td in (date(2026, 6, 5), date(2026, 6, 18), _SENTINEL_DATE):
        etf_bar_rows.append(
            {
                "instrument_id": 30,
                "trade_date": td,
                "open": 6.0,
                "high": 6.1,
                "low": 5.9,
                "close": 6.05,
                "pre_close": 6.0,
                "volume": 2e6,
                "amount": 1.2e7,
                "adj_factor": 5.0,
                "adj_status": "SUSPECT_JUMP",
            }
        )
    etf_bar_df = pl.DataFrame(etf_bar_rows)
    writer.write_partition("etf_bar_daily", etf_bar_df, partition_key="2026")
    raw_frames["etf_bar_daily"] = etf_bar_df

    # 8. idx_bar_daily (CN + SW indices only)
    idx_cn_rows: list[dict[str, Any]] = []
    for td in all_dates:
        for iid in (300, 1, 399001, 899050, 905, 801010):
            idx_cn_rows.append(
                {
                    "instrument_id": iid,
                    "trade_date": td,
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
    idx_cn_df = pl.DataFrame(idx_cn_rows)
    writer.write_partition("idx_bar_daily", idx_cn_df, partition_key="2026")
    raw_frames["idx_bar_daily"] = idx_cn_df

    # 9. idx_sector_moneyflow_daily
    ind_flow_df = pl.DataFrame(
        {
            "taxonomy": ["ths"] * n,
            "sector_code": ["881101.TI"] * n,
            "trade_date": all_dates,
            "change_rate": [0.01] * n,
            "constituent_count": [42] * n,
            "net_buy_amount": [2e9] * n,
            "net_sell_amount": [1e9] * n,
            "net_amount": [1e9] * n,
        }
    )
    writer.write_partition(
        "idx_sector_moneyflow_daily", ind_flow_df, partition_key="2026"
    )
    raw_frames["idx_sector_moneyflow_daily"] = ind_flow_df

    # 10. fut_index_basis_daily
    basis_df = pl.DataFrame(
        {
            "instrument_id": [1001] * n,
            "trade_date": all_dates,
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

    # 11. rate_cn_yield_daily
    cn_yield_df = pl.DataFrame(
        {
            "instrument_id": [9001] * n,
            "trade_date": all_dates,
            "yield_rate": [99.0 if d == _SENTINEL_DATE else 0.0215 for d in all_dates],
        }
    )
    writer.write_partition("rate_cn_yield_daily", cn_yield_df, partition_key="all")
    raw_frames["rate_cn_yield_daily"] = cn_yield_df
    _seed_fut_cn_bar_daily(all_dates, writer, raw_frames)


def _seed_fut_cn_bar_daily(
    all_dates: list[date],
    writer: LakePartitionWriter,
    raw_frames: dict[str, pl.DataFrame],
) -> None:
    """Seed 12. fut_cn_bar_daily (domestic POST_CLOSE)."""
    n = len(all_dates)
    fut_cn_df = pl.DataFrame(
        {
            "instrument_id": [1001] * n,
            "trade_date": all_dates,
            "dominant_contract": ["IF2606.CFX"] * n,
            "open": [3990.0] * n,
            "high": [4010.0] * n,
            "low": [3970.0] * n,
            "close": [999999.0 if d == _SENTINEL_DATE else 4000.0 for d in all_dates],
            "settle": [999999.0 if d == _SENTINEL_DATE else 4002.0 for d in all_dates],
            "pre_close": [3985.0] * n,
            "pre_settle": [3988.0] * n,
            "volume": [70000.0] * n,
            "amount": [8.4e10] * n,
            "open_interest": [110000.0] * n,
            "change_rate": [0.003] * n,
            "is_roll_day": [False] * n,
        }
    )
    writer.write_partition("fut_cn_bar_daily", fut_cn_df, partition_key="2026")
    raw_frames["fut_cn_bar_daily"] = fut_cn_df
    cb_df = pl.DataFrame(
        {
            "instrument_id": [1101] * n,
            "trade_date": all_dates,
            "open": [110.0] * n,
            "high": [112.0] * n,
            "low": [109.0] * n,
            "close": [999.0 if d == _SENTINEL_DATE else 111.0 for d in all_dates],
            "pre_close": [110.0] * n,
            "volume": [10000.0] * n,
            "amount": [1.11e6] * n,
            "current_convert_price": [10.0] * n,
            "conversion_value": [105.0] * n,
            "conversion_premium_rate": [0.057] * n,
            "pure_bond_value": [95.0] * n,
            "pure_bond_premium_rate": [0.168] * n,
            "active_call_waiver_until": [None] * n,
            "call_status": ["none"] * n,
        }
    )
    writer.write_partition("cb_bar_daily", cb_df, partition_key="2026")
    raw_frames["cb_bar_daily"] = cb_df
    repo_df = pl.DataFrame(
        {
            "instrument_id": [204001] * n,
            "trade_date": all_dates,
            "open_rate": [0.02] * n,
            "high_rate": [0.025] * n,
            "low_rate": [0.018] * n,
            "close_rate": [0.99 if d == _SENTINEL_DATE else 0.021 for d in all_dates],
            "pre_close_rate": [0.02] * n,
            "weighted_avg_rate": [
                0.99 if d == _SENTINEL_DATE else 0.0205 for d in all_dates
            ],
            "volume": [5000.0] * n,
            "amount": [5.0e9] * n,
        }
    )
    writer.write_partition("rate_exchange_repo_daily", repo_df, partition_key="2026")
    raw_frames["rate_exchange_repo_daily"] = repo_df


def _seed_available_date_datasets(
    store: ReferenceStore,
    next_open_map: dict[date, date],
    writer: LakePartitionWriter,
    raw_frames: dict[str, pl.DataFrame],
) -> None:
    all_dates = [*_TRADING_DATES, _SENTINEL_DATE]
    avail_dates = [next_open_map[d] for d in all_dates]
    n = len(all_dates)

    # 12. eq_margin_daily
    margin_df = pl.DataFrame(
        {
            "instrument_id": [1] * n,
            "trade_date": all_dates,
            "available_date": avail_dates,
            "margin_buy_balance": [1e9] * n,
            "short_sell_balance": [1e7] * n,
            "margin_buy_amount": [5e7] * n,
            "short_sell_volume": [1000.0] * n,
        }
    )
    writer.write_partition("eq_margin_daily", margin_df, partition_key="2026")
    raw_frames["eq_margin_daily"] = margin_df

    # 35. crypto_bar_daily (UTC 00:00 -> NEXT_PRE_OPEN available_date)
    crypto_df = pl.DataFrame(
        {
            "instrument_id": [9501] * n,
            "trade_date": all_dates,
            "available_date": avail_dates,
            "open": [90000.0] * n,
            "high": [92000.0] * n,
            "low": [89000.0] * n,
            "close": [999999.0 if d == _SENTINEL_DATE else 91000.0 for d in all_dates],
            "pre_close": [90000.0] * n,
            "volume": [1000.0] * n,
            "quote_amount": [9.1e7] * n,
            "trade_count": [15000] * n,
            "change_rate": [0.011] * n,
        }
    )
    writer.write_partition("crypto_bar_daily", crypto_df, partition_key="2026")
    raw_frames["crypto_bar_daily"] = crypto_df

    # 36. fut_global_bar_daily (overnight -> NEXT_PRE_OPEN available_date)
    fut_global_df = pl.DataFrame(
        {
            "instrument_id": [9601] * n,
            "trade_date": all_dates,
            "available_date": avail_dates,
            "open": [5900.0] * n,
            "high": [5960.0] * n,
            "low": [5890.0] * n,
            "close": [999999.0 if d == _SENTINEL_DATE else 5950.0 for d in all_dates],
            "pre_close": [5900.0] * n,
            "volume": [500000.0] * n,
            "change_rate": [0.008] * n,
        }
    )
    writer.write_partition("fut_global_bar_daily", fut_global_df, partition_key="2026")
    raw_frames["fut_global_bar_daily"] = fut_global_df

    # 13. etf_nav_daily (domestic D+1, QDII D+3, delayed share_available_date)
    etf_nav_rows: list[dict[str, Any]] = []
    for idx, td in enumerate(all_dates):
        next_td = next_open_map[td]
        qdii_pub = store.offset_trading_days(td, 2, exchange="SSE")
        qdii_avail = next_open_map[qdii_pub]
        etf_nav_rows.append(
            {
                "instrument_id": 10,
                "trade_date": td,
                "available_date": next_td,
                "unit_nav": 4.04 + idx * 0.01,
                "accum_nav": 4.04 + idx * 0.01,
                "fund_shares": 1e9 + idx * 1e6,
                "share_available_date": next_td,
            }
        )
        etf_nav_rows.append(
            {
                "instrument_id": 20,
                "trade_date": td,
                "available_date": qdii_avail,
                "unit_nav": 1.52 + idx * 0.01,
                "accum_nav": 1.52 + idx * 0.01,
                "fund_shares": 2e8 + idx * 1e5,
                "share_available_date": next_td,
            }
        )
    # Delayed-share ETF: NAV arrives Mon Jun 8, shares arrive Wed Jun 10!
    etf_nav_rows.append(
        {
            "instrument_id": 21,
            "trade_date": date(2026, 6, 4),
            "available_date": date(2026, 6, 8),
            "unit_nav": 2.02,
            "accum_nav": 2.02,
            "fund_shares": 3e8,
            "share_available_date": date(2026, 6, 10),
        }
    )
    etf_nav_df = pl.DataFrame(etf_nav_rows)
    writer.write_partition("etf_nav_daily", etf_nav_df, partition_key="2026")
    raw_frames["etf_nav_daily"] = etf_nav_df

    # 14. idx_global_bar_daily (SPX, HSI, NDX)
    idx_global_rows: list[dict[str, Any]] = []
    for td, av in zip(all_dates, avail_dates, strict=True):
        for iid in (5001, 5002, 5003):
            idx_global_rows.append(
                {
                    "instrument_id": iid,
                    "trade_date": td,
                    "available_date": av,
                    "open": 5000.0,
                    "high": 5020.0,
                    "low": 4990.0,
                    "close": 999999.0 if td == _SENTINEL_DATE else 5010.0,
                    "pre_close": 5000.0,
                    "change_rate": 0.002,
                }
            )
    idx_global_df = pl.DataFrame(idx_global_rows)
    writer.write_partition("idx_global_bar_daily", idx_global_df, partition_key="2026")
    raw_frames["idx_global_bar_daily"] = idx_global_df

    # 15. idx_valuation_daily
    idx_val_df = pl.DataFrame(
        {
            "instrument_id": [300] * n,
            "trade_date": all_dates,
            "available_date": avail_dates,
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

    # 16. idx_constituent_weight_monthly
    w_df = pl.DataFrame(
        {
            "index_instrument_id": [300] * n,
            "instrument_id": [1] * n,
            "obs_date": all_dates,
            "available_date": avail_dates,
            "weight": [0.99 if d == _SENTINEL_DATE else 0.05 for d in all_dates],
        }
    )
    writer.write_partition("idx_constituent_weight_monthly", w_df, partition_key="2026")
    raw_frames["idx_constituent_weight_monthly"] = w_df

    # 17. rate_us_yield_daily
    us_yield_df = pl.DataFrame(
        {
            "instrument_id": [9101] * n,
            "trade_date": all_dates,
            "available_date": avail_dates,
            "yield_rate": [99.0 if d == _SENTINEL_DATE else 0.0425 for d in all_dates],
        }
    )
    writer.write_partition("rate_us_yield_daily", us_yield_df, partition_key="all")
    raw_frames["rate_us_yield_daily"] = us_yield_df

    # 18. fx_bar_daily
    fx_df = pl.DataFrame(
        {
            "instrument_id": [7001] * n,
            "trade_date": all_dates,
            "available_date": avail_dates,
            "close": [
                9.99 if d == _SENTINEL_DATE else 7.20 + i * 0.01
                for i, d in enumerate(all_dates)
            ],
            "change_rate": [0.001] * n,
        }
    )
    writer.write_partition("fx_bar_daily", fx_df, partition_key="2026")
    raw_frames["fx_bar_daily"] = fx_df

    # 19. commodity_spot_bar_daily
    cmd_df = pl.DataFrame(
        {
            "instrument_id": [7101] * n,
            "trade_date": all_dates,
            "available_date": avail_dates,
            "close": [
                9999.0 if d == _SENTINEL_DATE else 560.0 + i
                for i, d in enumerate(all_dates)
            ],
            "change_rate": [0.002] * n,
        }
    )
    writer.write_partition("commodity_spot_bar_daily", cmd_df, partition_key="2026")
    raw_frames["commodity_spot_bar_daily"] = cmd_df

    # 20. corp_equity_pledge_weekly
    pledge_df = pl.DataFrame(
        {
            "instrument_id": [1] * len(_EVENT_DATES),
            "trade_date": list(_EVENT_DATES),
            "available_date": [next_open_map[d] for d in _EVENT_DATES],
            "pledge_ratio": [0.05] * len(_EVENT_DATES),
        }
    )
    writer.write_partition("corp_equity_pledge_weekly", pledge_df, partition_key="2026")
    raw_frames["corp_equity_pledge_weekly"] = pledge_df


def _seed_financial_and_event_datasets(
    store: ReferenceStore,
    next_open_map: dict[date, date],
    writer: LakePartitionWriter,
    raw_frames: dict[str, pl.DataFrame],
) -> None:
    # Trading day, weekend, holiday, null first_ann_date fallback, sentinel
    fin_specs: list[tuple[int, date | None, date]] = [
        (1, date(2026, 6, 5), date(2026, 6, 5)),
        (2, date(2026, 6, 6), date(2026, 6, 6)),
        (3, date(2026, 6, 19), date(2026, 6, 19)),
        (4, None, date(2026, 6, 8)),
        (5, None, date(2026, 6, 14)),
        (6, date(2026, 6, 18), date(2026, 6, 18)),
        (9999, _SENTINEL_DATE, _SENTINEL_DATE),
    ]
    fin_avails = [next_open_map[s[1] or s[2]] for s in fin_specs]

    # 21. fin_statement_vintages
    fin_raw_df = pl.DataFrame(
        {
            "instrument_id": [s[0] for s in fin_specs],
            "period_end_date": [date(2026, 3, 31)] * len(fin_specs),
            "available_date": fin_avails,
            "first_ann_date": pl.Series([s[1] for s in fin_specs], dtype=pl.Date),
            "ann_date": pl.Series([s[2] for s in fin_specs], dtype=pl.Date),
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
    writer.write_partition("fin_statement_vintages", fin_raw_df, partition_key="2026")
    raw_frames["fin_statement_vintages"] = fin_raw_df

    # 22. fin_metric_vintages
    fin_ttm_df = pl.DataFrame(
        {
            "instrument_id": [s[0] for s in fin_specs],
            "period_end_date": [date(2026, 3, 31)] * len(fin_specs),
            "available_date": fin_avails,
            "first_ann_date": pl.Series([s[1] for s in fin_specs], dtype=pl.Date),
            "ann_date": pl.Series([s[2] for s in fin_specs], dtype=pl.Date),
            "revenue_q": [1e9] * len(fin_specs),
            "net_profit_q": [1e8] * len(fin_specs),
            "revenue_ttm": [4e9] * len(fin_specs),
            "net_profit_ttm": [4e8] * len(fin_specs),
            "deducted_net_profit_ttm": [3.8e8] * len(fin_specs),
            "roe_q": [0.03] * len(fin_specs),
            "fcff_ttm": [2e8] * len(fin_specs),
        }
    )
    writer.write_partition("fin_metric_vintages", fin_ttm_df, partition_key="all")
    raw_frames["fin_metric_vintages"] = fin_ttm_df

    # All 7 event_available_date datasets
    m = len(_EVENT_DATES)
    iids = [i + 1 for i in range(m)]

    # 23. fin_earnings_events
    earnings_df = enrich_event_lifecycle_columns(
        "fin_earnings_events",
        pl.DataFrame(
            {
                "instrument_id": iids,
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
        ),
        reference_store=store,
    )
    writer.write_partition("fin_earnings_events", earnings_df, partition_key="all")
    raw_frames["fin_earnings_events"] = earnings_df

    # 24. corp_share_unlock_events
    float_df = enrich_event_lifecycle_columns(
        "corp_share_unlock_events",
        pl.DataFrame(
            {
                "instrument_id": iids,
                "ann_date": list(_EVENT_DATES),
                "unlock_date": [date(2026, 8, 1)] * m,
                "unlock_shares": [1e6] * m,
                "unlock_share_ratio": [0.02] * m,
                "holder_name": [f"股东{i}" for i in range(m)],
                "share_type": ["限售股"] * m,
            }
        ),
        reference_store=store,
    )
    writer.write_partition("corp_share_unlock_events", float_df, partition_key="all")
    raw_frames["corp_share_unlock_events"] = float_df

    # 25. corp_repurchase_events
    repurchase_df = enrich_event_lifecycle_columns(
        "corp_repurchase_events",
        pl.DataFrame(
            {
                "instrument_id": iids,
                "ann_date": list(_EVENT_DATES),
                "cutoff_date": list(_EVENT_DATES),
                "expiration_date": [date(2026, 12, 31)] * m,
                "stage": ["实施"] * m,
                "repurchased_shares": [1e6] * m,
                "amount": [1e7] * m,
            }
        ),
        reference_store=store,
    )
    writer.write_partition("corp_repurchase_events", repurchase_df, partition_key="all")
    raw_frames["corp_repurchase_events"] = repurchase_df

    # 26. corp_holder_count_events
    holder_num_df = enrich_event_lifecycle_columns(
        "corp_holder_count_events",
        pl.DataFrame(
            {
                "instrument_id": iids,
                "ann_date": list(_EVENT_DATES),
                "record_date": [date(2026, 5, 31)] * m,
                "holder_count": [200_000] * m,
            }
        ),
        reference_store=store,
    )
    writer.write_partition(
        "corp_holder_count_events", holder_num_df, partition_key="all"
    )
    raw_frames["corp_holder_count_events"] = holder_num_df

    # 27. corp_insider_trade_events
    holder_trade_df = enrich_event_lifecycle_columns(
        "corp_insider_trade_events",
        pl.DataFrame(
            {
                "instrument_id": iids,
                "ann_date": list(_EVENT_DATES),
                "holder_name": [f"股东{i}" for i in range(m)],
                "holder_type": ["C"] * m,
                "trade_direction": ["decrease"] * m,
                "change_shares": [5e5] * m,
                "change_ratio": [0.005] * m,
                "post_trade_shares": [1e7] * m,
                "post_trade_holding_ratio": [0.05] * m,
                "avg_price": [11.0] * m,
                "begin_date": list(_EVENT_DATES),
                "close_date": list(_EVENT_DATES),
            }
        ),
        reference_store=store,
    )
    writer.write_partition(
        "corp_insider_trade_events", holder_trade_df, partition_key="all"
    )
    raw_frames["corp_insider_trade_events"] = holder_trade_df

    # 28. etf_dividend_events
    etf_div_df = enrich_event_lifecycle_columns(
        "etf_dividend_events",
        pl.DataFrame(
            {
                "instrument_id": [10 + i for i in range(m)],
                "ann_date": list(_EVENT_DATES),
                "stage": ["实施"] * m,
                "ex_date": [date(2026, 8, 10)] * m,
                "record_date": [date(2026, 8, 7)] * m,
                "pay_date": [date(2026, 8, 15)] * m,
                "cash_div_per_unit": [0.05] * m,
            }
        ),
        reference_store=store,
    )
    writer.write_partition("etf_dividend_events", etf_div_df, partition_key="all")
    raw_frames["etf_dividend_events"] = etf_div_df

    # 29. corp_dividend_events
    ref_div_df = attach_dividend_terms_hash(
        enrich_event_lifecycle_columns(
            "corp_dividend_events",
            pl.DataFrame(
                {
                    "instrument_id": iids,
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
            ),
            reference_store=store,
        )
    )
    writer.write_partition("corp_dividend_events", ref_div_df, partition_key="all")
    raw_frames["corp_dividend_events"] = ref_div_df


def _seed_intervals_and_macro_datasets(
    next_open_map: dict[date, date],
    writer: LakePartitionWriter,
    raw_frames: dict[str, pl.DataFrame],
) -> None:
    eff_starts = [
        date(2026, 6, 1),
        date(2026, 6, 10),
        date(2026, 6, 20),
        date(2026, 6, 12),
        _SENTINEL_DATE,
        date(2026, 7, 1),
    ]
    eff_ends = [
        date(2026, 6, 10),
        date(2026, 6, 20),
        _OPEN_ENDED,
        date(2026, 6, 22),
        _OPEN_ENDED,
        _OPEN_ENDED,
    ]

    # 30. ref_industry_intervals (intervals_half_open)
    ind_df = pl.DataFrame(
        {
            "taxonomy": ["sw_pit"] * 6,
            "instrument_id": [1, 1, 1, 2, 2, 3],
            "l1_code": [
                "801780.SI",
                "801790.SI",
                "801010.SI",
                "801050.SI",
                "801999.SI",
                "801888.SI",
            ],
            "l2_code": [
                "801781.SI",
                "801791.SI",
                "801011.SI",
                "801051.SI",
                "801991.SI",
                "801881.SI",
            ],
            "l3_code": [
                "801782.SI",
                "801792.SI",
                "801012.SI",
                "801052.SI",
                "801992.SI",
                "801882.SI",
            ],
            "raw_effective_from": eff_starts,
            "effective_from": eff_starts,
            "effective_to": eff_ends,
            "available_date": eff_starts,
        }
    )
    writer.write_partition("ref_industry_intervals", ind_df, partition_key="all")
    raw_frames["ref_industry_intervals"] = ind_df

    # 31. ref_security_status_intervals (intervals_half_open)
    status_df = pl.DataFrame(
        {
            "instrument_id": [1, 1, 1, 2, 2, 3],
            "is_st": [False, True, False, False, True, True],
            "status_reason": ["normal", "st", "dest", "normal", "sentinel", "sentinel"],
            "raw_effective_from": eff_starts,
            "effective_from": eff_starts,
            "effective_to": eff_ends,
            "available_date": eff_starts,
        }
    )
    writer.write_partition(
        "ref_security_status_intervals", status_df, partition_key="all"
    )
    raw_frames["ref_security_status_intervals"] = status_df

    # 32. ref_margin_eligibility_intervals (intervals_half_open)
    margin_elig_df = pl.DataFrame(
        {
            "instrument_id": [1, 1, 1, 2, 2, 3],
            "is_margin_buy_eligible": [True, False, True, True, False, False],
            "is_short_sell_eligible": [True, False, True, False, False, False],
            "raw_effective_from": eff_starts,
            "effective_from": eff_starts,
            "effective_to": eff_ends,
            "available_date": eff_starts,
        }
    )
    writer.write_partition(
        "ref_margin_eligibility_intervals", margin_elig_df, partition_key="all"
    )
    raw_frames["ref_margin_eligibility_intervals"] = margin_elig_df

    # 33. macro_us_indicator_vintages (us_fred_alfred: revisions + null retraction)
    us_rt_starts = [
        date(2026, 6, 5),
        date(2026, 6, 4),
        date(2026, 6, 12),
        date(2026, 6, 18),
        _SENTINEL_DATE,
        date(2026, 6, 15),
        date(2026, 6, 24),
        date(2026, 6, 5),
        date(2026, 6, 18),
    ]
    fred_df = pl.DataFrame(
        {
            "indicator_code": [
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
            "available_date": [next_open_map[d] for d in us_rt_starts],
            "realtime_start": us_rt_starts,
            "value": pl.Series(
                [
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
            "is_pit_revised": [False, True, True, True, True, True, True, True, True],
            "frequency": [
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
    writer.write_partition("macro_us_indicator_vintages", fred_df, partition_key="all")
    raw_frames["macro_us_indicator_vintages"] = fred_df

    # 34. macro_cn_indicator_vintages (cn_macro_vintages: revisions + future sentinel)
    cn_macro_df = pl.DataFrame(
        {
            "indicator_code": [
                "CN_PMI_MFG",
                "CN_LPR_1Y",
                "CN_CPI_YOY",
                "CN_CPI_YOY",
                "CN_M2_YOY",
                "CN_IND_PROD_YOY",
                "CN_GDP_YOY",
            ],
            "obs_date": [
                date(2026, 5, 1),
                date(2026, 6, 1),
                date(2026, 5, 1),
                date(2026, 5, 1),
                date(2026, 5, 1),
                date(2026, 5, 1),
                date(2026, 4, 1),
            ],
            "period_end_date": [
                date(2026, 5, 31),
                date(2026, 6, 1),
                date(2026, 5, 31),
                date(2026, 5, 31),
                date(2026, 5, 31),
                date(2026, 5, 31),
                date(2026, 6, 30),
            ],
            "available_date": [
                date(2026, 6, 1),
                date(2026, 6, 8),
                date(2026, 6, 12),
                date(2026, 6, 22),  # revision of May CPI
                date(2026, 6, 22),
                date(2026, 6, 24),
                _SENTINEL_GDP_DATE,
            ],
            "value": [50.2, 0.031, 0.004, 0.005, 0.078, 0.056, 999.0],
            "frequency": [
                "monthly",
                "monthly",
                "monthly",
                "monthly",
                "monthly",
                "monthly",
                "quarterly",
            ],
        }
    )
    writer.write_partition(
        "macro_cn_indicator_vintages", cn_macro_df, partition_key="all"
    )
    raw_frames["macro_cn_indicator_vintages"] = cn_macro_df


@pytest.fixture(scope="module")
def seeded_lake(tmp_path_factory: pytest.TempPathFactory) -> SeededPitLake:
    """Build and seed all 34 lake datasets once per module for sub-5s fuzzing."""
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
    _seed_available_date_datasets(store, next_open_map, writer, raw_frames)
    _seed_financial_and_event_datasets(store, next_open_map, writer, raw_frames)
    _seed_intervals_and_macro_datasets(next_open_map, writer, raw_frames)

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
    dataset_key: str,
    row: dict[str, Any],
) -> QueryClock | None:
    """Independent reference visibility slot for one row of a cumulative dataset."""
    spec = LAKE_DATASET_SPECS[dataset_key]
    rule = spec.visibility_rule
    slot: QueryClock | None = None

    if spec.quarantine_column and row.get(spec.quarantine_column) == "SUSPECT_JUMP":
        slot = None
    elif rule == "post_close_trade_date":
        slot = QueryClock.post_close(row[spec.date_column])
    elif rule in {"available_date", "financial_available_date"}:
        avail = row.get("available_date")
        slot = QueryClock.pre_open(avail) if isinstance(avail, date) else None
    elif rule == "event_available_date":
        avail = row.get("available_date")
        if spec.date_column == "imp_ann_date" and row.get("imp_ann_date") is None:
            slot = None
        else:
            slot = QueryClock.pre_open(avail) if isinstance(avail, date) else None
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
        slot = _oracle_row_slot(dataset_key, row)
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
            seeded_lake.service.query("eq_bar_daily", clock=cast(Any, bad_clock))


# ---------------------------------------------------------------------------
# 2. Coverage Guard & Exhaustive All-34-Dataset Boundary Sweep
# ---------------------------------------------------------------------------


def test_seeded_lake_covers_all_39_datasets_27_families_and_7_rules(
    seeded_lake: SeededPitLake,
) -> None:
    """Verify all registered datasets, families, and rules are oracle-exact."""
    assert set(seeded_lake.raw_frames) == set(LAKE_DATASET_SPECS)
    assert len(LAKE_DATASET_SPECS) == 39
    assert len(list_lake_families()) == 27

    seeded_rules = {
        LAKE_DATASET_SPECS[key].visibility_rule
        for key, frame in seeded_lake.raw_frames.items()
        if frame.height > 0
    }
    all_rules = set(get_args(VisibilityRule.__value__))
    assert seeded_rules == all_rules
    assert len(all_rules) == 7

    # Deterministic full sweep across all 29 cumulative datasets over critical slots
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
    if not next_df.is_empty():
        for col in (date_col, "available_date"):
            if col in next_df.columns:
                dates = next_df.get_column(col).drop_nulls().to_list()
                assert _SENTINEL_DATE not in dates, (
                    f"{dataset_key} leaked at {c_next_pre}"
                )
                assert _SENTINEL_GDP_DATE not in dates, (
                    f"{dataset_key} leaked GDP sentinel"
                )


# ---------------------------------------------------------------------------
# 4. Orthogonal Split & Specialized Visibility Rules
# ---------------------------------------------------------------------------


@settings(max_examples=40, deadline=None)
@given(c_a=_FUZZ_CLOCK_ST, c_b=_FUZZ_CLOCK_ST)
def test_hypothesis_etf_nav_daily_share_masking_and_monotonicity(
    seeded_lake: SeededPitLake,
    c_a: QueryClock,
    c_b: QueryClock,
) -> None:
    """ETF bars (POST_CLOSE) and NAV/shares (avail + share mask) stay monotonic."""
    c1, c2 = (c_a, c_b) if c_a <= c_b else (c_b, c_a)
    bar1 = seeded_lake.service.query("etf_bar_daily", clock=c1)
    bar2 = seeded_lake.service.query("etf_bar_daily", clock=c2)
    assert _pk_set("etf_bar_daily", bar1) <= _pk_set("etf_bar_daily", bar2)
    for row in bar2.to_dicts():
        assert QueryClock.post_close(row["trade_date"]) <= c2

    df1 = seeded_lake.service.query("etf_nav_daily", clock=c1)
    df2 = seeded_lake.service.query("etf_nav_daily", clock=c2)
    map1 = {(r["instrument_id"], r["trade_date"]): r for r in df1.to_dicts()}
    map2 = {(r["instrument_id"], r["trade_date"]): r for r in df2.to_dicts()}
    assert set(map1) <= set(map2)

    # Cell-level monotonicity for NAV & share_available_date-masked share fields
    for key, row1 in map1.items():
        row2 = map2[key]
        assert row2["unit_nav"] == row1["unit_nav"]
        for col in _ETF_NAV_SHARE_COLUMNS:
            if row1[col] is not None:
                assert row2[col] == row1[col]

    # Zero future leakage for NAVs and shares at both clocks
    for clock, row_map in ((c1, map1), (c2, map2)):
        for row in row_map.values():
            assert row["available_date"] <= clock.as_of_date
            if row["fund_shares"] is not None:
                assert row["share_available_date"] is not None
                assert row["share_available_date"] <= clock.as_of_date
            else:
                for col in _ETF_NAV_SHARE_COLUMNS:
                    assert row[col] is None


def test_etf_daily_exact_share_d_plus_1_and_qdii_nav_boundaries(
    seeded_lake: SeededPitLake,
) -> None:
    """Exact boundaries: bars POST_CLOSE(D), domestic D+1, QDII D+3, delayed shares."""
    for td in _TRADING_DATES:
        post_bar = seeded_lake.service.query(
            "etf_bar_daily", clock=QueryClock.post_close(td)
        )
        bar_ids = set(
            post_bar.filter(pl.col("trade_date") == td)["instrument_id"].to_list()
        )
        assert bar_ids == {10, 20}

        # T1.8: both domestic and QDII NAVs are absent at POST_CLOSE(D)
        post_nav = seeded_lake.service.query(
            "etf_nav_daily", clock=QueryClock.post_close(td)
        )
        assert post_nav.filter(pl.col("trade_date") == td).is_empty()

        next_td = seeded_lake.next_open_map[td]
        next_pre = seeded_lake.service.query(
            "etf_nav_daily", clock=QueryClock.pre_open(next_td)
        )
        next_rows = {
            r["instrument_id"]: r
            for r in next_pre.filter(pl.col("trade_date") == td).to_dicts()
        }
        assert set(next_rows) == {10}
        assert next_rows[10]["fund_shares"] is not None
        assert next_rows[10]["unit_nav"] is not None

        qdii_pub = seeded_lake.store.offset_trading_days(td, 2, exchange="SSE")
        qdii_avail = seeded_lake.next_open_map[qdii_pub]
        post_qdii_pub = seeded_lake.service.query(
            "etf_nav_daily", clock=QueryClock.post_close(qdii_pub)
        )
        assert post_qdii_pub.filter(
            (pl.col("instrument_id") == 20) & (pl.col("trade_date") == td)
        ).is_empty()

        qdii_vis = seeded_lake.service.query(
            "etf_nav_daily", clock=QueryClock.pre_open(qdii_avail)
        )
        qdii_row = qdii_vis.filter(
            (pl.col("instrument_id") == 20) & (pl.col("trade_date") == td)
        ).to_dicts()[0]
        assert qdii_row["unit_nav"] is not None
        assert qdii_row["available_date"] == qdii_avail

    # Delayed-share ETF #21: NAV visible Mon Jun 8, fund_shares masked until Wed Jun 10!
    mon_df = seeded_lake.service.query(
        "etf_nav_daily", clock=QueryClock.pre_open(date(2026, 6, 8))
    )
    mon_row = mon_df.filter(pl.col("instrument_id") == 21).to_dicts()[0]
    assert mon_row["unit_nav"] == pytest.approx(2.02)
    assert mon_row["fund_shares"] is None
    assert mon_row["share_available_date"] is None

    wed_df = seeded_lake.service.query(
        "etf_nav_daily", clock=QueryClock.pre_open(date(2026, 6, 10))
    )
    wed_row = wed_df.filter(pl.col("instrument_id") == 21).to_dicts()[0]
    assert wed_row["unit_nav"] == pytest.approx(2.02)
    assert wed_row["fund_shares"] == pytest.approx(3e8)
    assert wed_row["share_available_date"] == date(2026, 6, 10)


@settings(max_examples=40, deadline=None)
@given(clock=_FUZZ_CLOCK_ST)
def test_hypothesis_pledge_margin_and_orthogonal_global_indices_rates(
    seeded_lake: SeededPitLake,
    clock: QueryClock,
) -> None:
    """Margin/pledge/global idx/US yield/FX/cmd -> next PRE_OPEN; CN POST_CLOSE."""
    for ds_key in (
        "eq_margin_daily",
        "corp_equity_pledge_weekly",
        "idx_global_bar_daily",
        "rate_us_yield_daily",
        "fx_bar_daily",
        "commodity_spot_bar_daily",
    ):
        df = seeded_lake.service.query(ds_key, clock=clock)
        for row in df.to_dicts():
            assert seeded_lake.next_pre_open_slot(row["trade_date"]) <= clock
            assert row["available_date"] <= clock.as_of_date

    for cn_key in ("idx_bar_daily", "rate_cn_yield_daily"):
        cn_df = seeded_lake.service.query(cn_key, clock=clock)
        for row in cn_df.to_dicts():
            assert QueryClock.post_close(row["trade_date"]) <= clock


@settings(max_examples=40, deadline=None)
@given(
    dataset_key=st.sampled_from(("fin_statement_vintages", "fin_metric_vintages")),
    clock=_FUZZ_CLOCK_ST,
)
def test_hypothesis_financial_weekend_holiday_and_null_fallback(
    seeded_lake: SeededPitLake,
    dataset_key: str,
    clock: QueryClock,
) -> None:
    """Financial disclosures shift non-trading days to next PRE_OPEN, drop sentinels."""
    df = seeded_lake.service.query(dataset_key, clock=clock)
    iids = set(df["instrument_id"].to_list()) if not df.is_empty() else set()
    assert 9999 not in iids

    # Weekend Sat Jun 6 (#2) -> PRE_OPEN(Mon Jun 8)
    assert (2 in iids) == (QueryClock.pre_open(date(2026, 6, 8)) <= clock)
    # Holiday Fri Jun 19 (#3) -> PRE_OPEN(Mon Jun 22)
    assert (3 in iids) == (QueryClock.pre_open(date(2026, 6, 22)) <= clock)
    # Null first_ann_date -> trading ann_date Mon Jun 8 (#4) -> PRE_OPEN(Tue Jun 9)
    assert (4 in iids) == (QueryClock.pre_open(date(2026, 6, 9)) <= clock)
    # Null first_ann_date -> weekend ann_date Sun Jun 14 (#5) -> PRE_OPEN(Mon Jun 15)
    assert (5 in iids) == (QueryClock.pre_open(date(2026, 6, 15)) <= clock)

    # Range filter on available_date preserves null-first_ann_date fallback rows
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
@given(
    dataset_key=st.sampled_from(_INTERVAL_DATASET_KEYS),
    clock=_FUZZ_CLOCK_ST,
)
def test_hypothesis_intervals_half_open_exact_membership(
    seeded_lake: SeededPitLake,
    dataset_key: str,
    clock: QueryClock,
) -> None:
    """All 3 SCD2 interval tables enforce [effective_from, effective_to) + clamping."""
    df = seeded_lake.service.query(dataset_key, clock=clock)
    as_of = clock.as_of_date
    pk_cols = LAKE_DATASET_SPECS[dataset_key].primary_key_columns

    expected = {
        tuple(r[col] for col in pk_cols)
        for r in seeded_lake.raw_frames[dataset_key].to_dicts()
        if r["effective_from"] <= as_of < r["effective_to"]
        and r["available_date"] <= as_of
    }
    actual = _pk_set(dataset_key, df)
    assert actual == expected

    for row in df.to_dicts():
        assert row["effective_from"] <= as_of
        assert row["available_date"] <= as_of
        # Right-clamped: future termination dates MUST NOT leak!
        assert row["effective_to"] == _OPEN_ENDED
        assert row["instrument_id"] != 3

    # Instrument 1 has contiguous coverage across the fuzz window: always 1 row
    inst1 = df.filter(pl.col("instrument_id") == 1)
    assert inst1.height == 1

    # Half-open depends only on as_of_date: PRE_OPEN(D) == POST_CLOSE(D)
    pre_keys = _pk_set(
        dataset_key,
        seeded_lake.service.query(dataset_key, clock=QueryClock.pre_open(as_of)),
    )
    post_keys = _pk_set(
        dataset_key,
        seeded_lake.service.query(dataset_key, clock=QueryClock.post_close(as_of)),
    )
    assert pre_keys == post_keys


@settings(max_examples=40, deadline=None)
@given(c_a=_FUZZ_CLOCK_ST, c_b=_FUZZ_CLOCK_ST)
def test_hypothesis_us_fred_alfred_vintage_selection_and_monotonicity(
    seeded_lake: SeededPitLake,
    c_a: QueryClock,
    c_b: QueryClock,
) -> None:
    """US ALFRED vintage selection leaks nothing, retracts nulls, stays monotonic."""
    c1, c2 = (c_a, c_b) if c_a <= c_b else (c_b, c_a)
    raw_rows = seeded_lake.raw_frames["macro_us_indicator_vintages"].to_dicts()

    results: list[tuple[QueryClock, pl.DataFrame]] = []
    for clock in (c1, c2):
        df = seeded_lake.service.query("macro_us_indicator_vintages", clock=clock)
        results.append((clock, df))
        rows = df.to_dicts()

        # Zero future vintage leakage on available_date & realtime_start
        for row in rows:
            assert row["available_date"] <= clock.as_of_date
            assert seeded_lake.next_pre_open_slot(row["realtime_start"]) <= clock
            assert row["value"] is not None
            assert row["value"] != 999999.0

        # Backward as-of vintage selection for all (indicator_code, obs_date) pairs
        by_key: dict[tuple[str, date], list[dict[str, Any]]] = {}
        for r in raw_rows:
            if r["available_date"] <= clock.as_of_date:
                by_key.setdefault((r["indicator_code"], r["obs_date"]), []).append(r)

        expected: dict[tuple[str, date], tuple[date, float]] = {}
        for key, vintages in by_key.items():
            latest = max(
                vintages,
                key=lambda item: (item["available_date"], item["realtime_start"]),
            )
            if latest["value"] is not None:
                expected[key] = (latest["realtime_start"], latest["value"])

        row_keys = [(r["indicator_code"], r["obs_date"]) for r in rows]
        assert len(row_keys) == len(set(row_keys))
        actual = {
            (r["indicator_code"], r["obs_date"]): (r["realtime_start"], r["value"])
            for r in rows
        }
        assert actual == expected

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
@given(c_a=_FUZZ_CLOCK_ST, c_b=_FUZZ_CLOCK_ST)
def test_hypothesis_cn_macro_vintages_selection_and_monotonicity(
    seeded_lake: SeededPitLake,
    c_a: QueryClock,
    c_b: QueryClock,
) -> None:
    """CN macro vintages pick latest available_date per (indicator, obs_date)."""
    c1, c2 = (c_a, c_b) if c_a <= c_b else (c_b, c_a)
    raw_rows = seeded_lake.raw_frames["macro_cn_indicator_vintages"].to_dicts()

    obs_maps: list[dict[tuple[str, date], date]] = []
    for clock in (c1, c2):
        df = seeded_lake.service.query("macro_cn_indicator_vintages", clock=clock)
        rows = df.to_dicts()
        for row in rows:
            assert row["available_date"] <= clock.as_of_date
            assert row["available_date"] != _SENTINEL_GDP_DATE
            assert row["value"] != 999.0

        by_key: dict[tuple[str, date], list[dict[str, Any]]] = {}
        for r in raw_rows:
            if r["available_date"] <= clock.as_of_date:
                by_key.setdefault((r["indicator_code"], r["obs_date"]), []).append(r)

        expected = {
            key: (
                max(vintages, key=lambda item: item["available_date"])[
                    "available_date"
                ],
                max(vintages, key=lambda item: item["available_date"])["value"],
            )
            for key, vintages in by_key.items()
        }
        actual = {
            (r["indicator_code"], r["obs_date"]): (r["available_date"], r["value"])
            for r in rows
        }
        assert actual == expected
        obs_maps.append(
            {(r["indicator_code"], r["obs_date"]): r["available_date"] for r in rows}
        )

    assert set(obs_maps[0]) <= set(obs_maps[1])
    for key, av1 in obs_maps[0].items():
        assert av1 <= obs_maps[1][key]


@settings(max_examples=40, deadline=None)
@given(
    dataset_key=st.sampled_from(("eq_bar_daily", "etf_bar_daily")),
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
