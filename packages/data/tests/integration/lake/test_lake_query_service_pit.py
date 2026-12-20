"""Comprehensive PIT future-sentinel tests for all 18 lake families via QueryClock."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any, cast

import polars as pl
import pytest
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.lake.cache import LakeHotCache
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.reference.store import ReferenceStore
from ditto_kernel.query_clock import QueryClock


def _seed_calendar(store: ReferenceStore) -> None:
    """Seed June 2026 trading calendar (Mon-Fri open, Sat-Sun closed)."""
    days: list[tuple[date, bool]] = []
    for day_num in range(1, 31):
        d = date(2026, 6, day_num)
        days.append((d, d.weekday() < 5))
    # Also include May 2026 and July 2026 weekdays for macro lag & month boundary tests
    for day_num in range(1, 32):
        d = date(2026, 5, day_num)
        days.append((d, d.weekday() < 5))
    for day_num in range(1, 32):
        d = date(2026, 7, day_num)
        days.append((d, d.weekday() < 5))
    store.upsert_trading_calendar("SSE", days)


def _build_env(
    tmp_path: Path,
) -> tuple[ReferenceStore, LakePartitionWriter, LakeQueryService]:
    state_root = tmp_path / "state"
    reference = ReferenceStore(state_root)
    catalog = LakeCatalogStore(state_root)
    _seed_calendar(reference)
    lake_root = tmp_path / "data" / "lake"
    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=catalog)
    reader = LakePartitionReader(lake_root=lake_root)
    cache = LakeHotCache(reader=reader, catalog_store=catalog)
    service = LakeQueryService(cache=cache, reference_store=reference)
    return reference, writer, service


@pytest.mark.pit
def test_query_service_fails_closed_on_missing_clock(tmp_path: Path) -> None:
    _, _, service = _build_env(tmp_path)
    with pytest.raises(TypeError):
        service.query("eq_bars_daily", clock=cast(Any, None))


@pytest.mark.pit
def test_pit_post_close_daily_families_and_quarantine(tmp_path: Path) -> None:
    """Daily market/basic/smart-money/index/basis/fx: POST_CLOSE(D) visibility."""
    _, writer, service = _build_env(tmp_path)
    d_allowed = date(2026, 6, 4)
    d_target = date(2026, 6, 5)
    d_future = date(2026, 6, 8)

    # 1. eq_bars_daily (+ SUSPECT_JUMP quarantine row)
    writer.write_partition(
        "eq_bars_daily",
        pl.DataFrame(
            {
                "instrument_id": [1, 1, 1, 2],
                "trade_date": [d_allowed, d_target, d_future, d_target],
                "ticker": ["000001.SZ", "000001.SZ", "000001.SZ", "920001.BJ"],
                "board": ["main", "main", "main", "bse"],
                "open": [10.0, 11.0, 9999.0, 5.0],
                "high": [10.5, 11.5, 9999.0, 5.5],
                "low": [9.8, 10.8, 9999.0, 4.9],
                "close": [10.2, 11.2, 9999.0, 5.2],
                "pre_close": [10.0, 10.2, 11.2, 5.0],
                "volume": [1000.0] * 4,
                "amount": [10000.0] * 4,
                "adj_factor": [1.0, 1.0, 1.0, 5.0],
                "up_limit": [11.0, 11.22, 12.32, 6.5],
                "down_limit": [9.0, 9.18, 10.08, 3.5],
                "limit_rule": ["NORMAL"] * 4,
                "is_suspended": [False] * 4,
                "is_st": [False] * 4,
                "is_limit_up": [False] * 4,
                "is_limit_down": [False] * 4,
                "is_one_word_limit": [False] * 4,
                "adj_status": ["OK", "OK", "OK", "SUSPECT_JUMP"],
                "source": ["tushare"] * 4,
            }
        ),
        partition_key="2026",
    )

    pre = service.query("eq_bars_daily", clock=QueryClock.pre_open(d_target))
    assert pre["trade_date"].to_list() == [d_allowed]

    post = service.query("eq_bars_daily", clock=QueryClock.post_close(d_target))
    assert post["trade_date"].to_list() == [d_allowed, d_target]
    assert post["instrument_id"].to_list() == [1, 1]  # SUSPECT_JUMP quarantined out
    assert 9999.0 not in post["close"].to_list()

    post_with_q = service.query(
        "eq_bars_daily",
        clock=QueryClock.post_close(d_target),
        include_quarantined=True,
    )
    assert set(post_with_q["instrument_id"].to_list()) == {1, 2}

    # 2. eq_valuation_daily, moneyflow, chip_dist, limit_hit, dragon_tiger,
    #    sector_moneyflow, idx_valuation_daily, fut_index_basis_daily, fx_commodity
    writer.write_partition(
        "eq_valuation_daily",
        pl.DataFrame(
            {
                "instrument_id": [1, 1],
                "trade_date": [d_target, d_future],
                "ticker": ["000001.SZ", "000001.SZ"],
                "pe": [8.0, 999.0],
                "pe_ttm": [7.5, 999.0],
                "pb": [0.7, 999.0],
                "ps": [1.2, 999.0],
                "ps_ttm": [1.1, 999.0],
                "dividend_yield": [0.04, 0.99],
                "dividend_yield_ttm": [0.045, 0.99],
                "total_market_cap": [2e11, 9e12],
                "float_market_cap": [1.8e11, 9e12],
                "free_float_shares": [1e10, 1e10],
                "free_float_turnover_rate": [0.015, 0.99],
                "volume_ratio": [1.2, 99.0],
            }
        ),
        partition_key="2026",
    )
    assert service.query(
        "eq_valuation_daily", clock=QueryClock.pre_open(d_target)
    ).is_empty()
    basic_post = service.query(
        "eq_valuation_daily", clock=QueryClock.post_close(d_target)
    )
    assert basic_post["trade_date"].to_list() == [d_target]

    writer.write_partition(
        "fut_index_basis_daily",
        pl.DataFrame(
            {
                "trade_date": [d_target, d_future],
                "product": ["IF", "IF"],
                "ticker": ["IF.CFX", "IF.CFX"],
                "spot_index_code": ["000300.SH", "000300.SH"],
                "futures_close": [3980.0, 9999.0],
                "futures_settle": [3982.0, 9999.0],
                "spot_close": [4000.0, 4000.0],
                "basis": [-20.0, 5999.0],
                "basis_rate": [-0.005, 1.5],
                "annualized_basis_rate": [-0.06, 18.0],
                "volume": [70000.0, 70000.0],
                "open_interest": [110000.0, 110000.0],
            }
        ),
        partition_key="all",
    )
    assert service.query(
        "fut_index_basis_daily", clock=QueryClock.pre_open(d_target)
    ).is_empty()
    assert service.query(
        "fut_index_basis_daily", clock=QueryClock.post_close(d_target)
    )["trade_date"].to_list() == [d_target]


@pytest.mark.pit
def test_pit_margin_and_etf_shares_visible_only_at_pre_open_d_plus_1(
    tmp_path: Path,
) -> None:
    """Margin detail & ETF shares for day D are strictly invisible at POST_CLOSE(D)."""
    _, writer, service = _build_env(tmp_path)
    fri = date(2026, 6, 5)
    mon = date(2026, 6, 8)  # next CN trading day after Fri

    writer.write_partition(
        "eq_margin_daily",
        pl.DataFrame(
            {
                "instrument_id": [1],
                "trade_date": [fri],
                "ticker": ["000001.SZ"],
                "margin_buy_balance": [1e9],
                "short_sell_balance": [1e7],
                "margin_buy_amount": [5e7],
                "short_sell_volume": [1000.0],
                "is_margin_eligible": [True],
            }
        ),
        partition_key="2026",
    )
    writer.write_partition(
        "corp_equity_pledge_weekly",
        pl.DataFrame(
            {
                "instrument_id": [1],
                "trade_date": [fri],
                "ticker": ["000001.SZ"],
                "pledge_ratio": [0.05],
                "total_shares": [1e10],
            }
        ),
        partition_key="2026",
    )

    # At POST_CLOSE(Fri): neither margin nor Fri pledge announcement is visible (T1.8)
    assert service.query("eq_margin_daily", clock=QueryClock.post_close(fri)).is_empty()
    assert service.query(
        "corp_equity_pledge_weekly", clock=QueryClock.post_close(fri)
    ).is_empty()

    # At PRE_OPEN(Mon): both Fri margin and Fri pledge become visible!
    mon_margin = service.query("eq_margin_daily", clock=QueryClock.pre_open(mon))
    assert mon_margin.height == 1
    assert mon_margin["margin_buy_balance"][0] == pytest.approx(1e9)
    mon_pledge = service.query(
        "corp_equity_pledge_weekly", clock=QueryClock.pre_open(mon)
    )
    assert mon_pledge.height == 1
    assert mon_pledge["pledge_ratio"][0] == pytest.approx(0.05)

    # ETF daily: price at POST_CLOSE(Fri); shares & domestic NAV at PRE_OPEN(Mon);
    # QDII NAV (nav_available_date=Tue) at PRE_OPEN(Wed).
    tue = date(2026, 6, 9)
    wed = date(2026, 6, 10)
    writer.write_partition(
        "etf_bars_nav_daily",
        pl.DataFrame(
            {
                "instrument_id": [10, 20],
                "trade_date": [fri, fri],
                "ticker": ["510300.SH", "513100.SH"],
                "etf_category": ["broad_equity", "cross_border_qdii"],
                "open": [4.0, 1.5],
                "high": [4.1, 1.6],
                "low": [3.9, 1.4],
                "close": [4.05, 1.55],
                "pre_close": [4.0, 1.5],
                "volume": [1e7, 5e6],
                "amount": [4e7, 7.5e6],
                "adj_factor": [1.0, 1.0],
                "adj_status": ["OK", "OK"],
                "unit_nav": [4.04, 1.52],
                "accum_nav": [4.04, 1.52],
                "nav_as_of_date": [fri, fri],
                "nav_available_date": [fri, tue],  # QDII D+2 trading/calendar arrival
                "nav_premium_rate": [0.0025, None],
                "lagged_premium_rate": [0.0025, 0.0197],
                "fund_shares": [1e9, 2e8],
                "share_as_of_date": [fri, fri],
                "share_change_1d": [1e7, 5e6],
                "est_net_flow_cny": [4.05e7, 7.75e6],
                "settlement_cycle": [1, 0],
                "price_limit_rate": [0.10, 0.10],
                "source": ["tushare", "tushare"],
            }
        ),
        partition_key="2026",
    )

    etf_fri_post = service.query("etf_bars_nav_daily", clock=QueryClock.post_close(fri))
    rows_fri = {r["ticker"]: r for r in etf_fri_post.to_dicts()}
    # Prices visible for both
    assert rows_fri["510300.SH"]["close"] == 4.05
    assert rows_fri["513100.SH"]["close"] == 1.55
    # Shares MUST be masked at POST_CLOSE(Fri)
    assert rows_fri["510300.SH"]["fund_shares"] is None
    assert rows_fri["513100.SH"]["fund_shares"] is None
    # Domestic NAV & QDII NAV MUST be masked at POST_CLOSE(Fri) (T1.8)
    assert rows_fri["510300.SH"]["unit_nav"] is None
    assert rows_fri["510300.SH"]["nav_premium_rate"] is None
    assert rows_fri["513100.SH"]["unit_nav"] is None
    assert rows_fri["513100.SH"]["nav_premium_rate"] is None
    # The QDII lagged premium only uses NAVs published by Friday: visible with the bar
    assert rows_fri["513100.SH"]["lagged_premium_rate"] == pytest.approx(0.0197)
    # ...while the flow waits for the shares, and so does the domestic flow
    assert rows_fri["513100.SH"]["est_net_flow_cny"] is None
    assert rows_fri["510300.SH"]["est_net_flow_cny"] is None

    etf_mon_pre = service.query("etf_bars_nav_daily", clock=QueryClock.pre_open(mon))
    rows_mon = {r["ticker"]: r for r in etf_mon_pre.to_dicts()}
    assert rows_mon["510300.SH"]["fund_shares"] == 1e9
    assert rows_mon["510300.SH"]["unit_nav"] == 4.04
    assert rows_mon["513100.SH"]["fund_shares"] == 2e8
    assert rows_mon["513100.SH"]["unit_nav"] is None  # Still waiting for Wed PRE_OPEN!
    # Shares arrived; both flows use a NAV that was already known on Friday
    assert rows_mon["513100.SH"]["est_net_flow_cny"] == pytest.approx(7.75e6)
    assert rows_mon["510300.SH"]["est_net_flow_cny"] == pytest.approx(4.05e7)

    etf_tue_post = service.query("etf_bars_nav_daily", clock=QueryClock.post_close(tue))
    rows_tue = {r["ticker"]: r for r in etf_tue_post.to_dicts()}
    assert rows_tue["513100.SH"]["unit_nav"] is None

    etf_wed_pre = service.query("etf_bars_nav_daily", clock=QueryClock.pre_open(wed))
    rows_wed = {r["ticker"]: r for r in etf_wed_pre.to_dicts()}
    assert rows_wed["513100.SH"]["unit_nav"] == 1.52
    assert rows_wed["513100.SH"]["nav_as_of_date"] == fri
    assert rows_wed["513100.SH"]["lagged_premium_rate"] == pytest.approx(0.0197)


@pytest.mark.pit
def test_pit_financial_and_event_disclosures_weekend_shift_and_null_drop(
    tmp_path: Path,
) -> None:
    """Trading-day ann -> POST_CLOSE(A); weekend -> PRE_OPEN(next); nulls dropped."""
    _, writer, service = _build_env(tmp_path)
    fri = date(2026, 6, 5)
    sat = date(2026, 6, 6)
    mon = date(2026, 6, 8)

    writer.write_partition(
        "fin_metrics_ttm",
        pl.DataFrame(
            {
                "instrument_id": [1, 2, 3, 4],
                "ticker": ["000001.SZ", "000002.SZ", "600000.SH", "600036.SH"],
                "period_end_date": [date(2026, 3, 31)] * 4,
                "first_ann_date": [fri, sat, None, None],
                "ann_date": [fri, sat, fri, None],
                "available_date": [fri, mon, fri, None],
                "revenue_q": [1e9, 2e9, 3e9, 9e12],
                "net_profit_q": [1e8, 2e8, 3e8, 9e12],
                "revenue_ttm": [4e9, 8e9, 12e9, 9e12],
                "net_profit_ttm": [4e8, 8e8, 12e8, 9e12],
                "deducted_net_profit_ttm": [3.8e8, 7.5e8, 11e8, 9e12],
                "roe_q": [0.03, 0.04, 0.05, 0.99],
                "fcff_ttm": [2e8, 3e8, 4e8, 9e12],
            }
        ),
        partition_key="all",
    )

    # PRE_OPEN(Fri) & POST_CLOSE(Fri): none visible (T1.8 PRE_OPEN next trading day)
    assert service.query("fin_metrics_ttm", clock=QueryClock.pre_open(fri)).is_empty()
    assert service.query("fin_metrics_ttm", clock=QueryClock.post_close(fri)).is_empty()
    # PRE_OPEN(Mon): #1, #2 (Sat), #3 visible; #4 (both null) stays dropped.
    mon_pre = service.query("fin_metrics_ttm", clock=QueryClock.pre_open(mon))
    assert sorted(mon_pre["instrument_id"].to_list()) == [1, 2, 3]

    # Event disclosure: corp_share_unlock_events with weekend ann_date
    writer.write_partition(
        "corp_share_unlock_events",
        pl.DataFrame(
            {
                "instrument_id": [1, 2],
                "ticker": ["000001.SZ", "000002.SZ"],
                "ann_date": [fri, sat],
                "unlock_date": [date(2026, 6, 20), date(2026, 6, 25)],
                "unlock_shares": [1e6, 2e6],
                "unlock_share_ratio": [0.02, 0.05],
                "holder_name": ["股东A", "股东B"],
                "share_type": ["首发原股东限售股份", "定增限售股份"],
            }
        ),
        partition_key="all",
    )
    assert service.query(
        "corp_share_unlock_events", clock=QueryClock.pre_open(fri)
    ).is_empty()
    assert service.query(
        "corp_share_unlock_events", clock=QueryClock.post_close(fri)
    ).is_empty()
    assert sorted(
        service.query("corp_share_unlock_events", clock=QueryClock.pre_open(mon))[
            "instrument_id"
        ].to_list()
    ) == [1, 2]


@pytest.mark.pit
def test_pit_index_weights_industry_half_open_global_alfred_and_cn_macro(
    tmp_path: Path,
) -> None:
    """Verify index_weights, industry half-open, US->CN shift, ALFRED, and CN macro."""
    _, writer, service = _build_env(tmp_path)
    fri = date(2026, 6, 5)
    mon = date(2026, 6, 8)
    tue = date(2026, 6, 9)

    # 1. idx_constituent_weights_monthly: obs_date=Fri -> PRE_OPEN(Mon)
    writer.write_partition(
        "idx_constituent_weights_monthly",
        pl.DataFrame(
            {
                "index_code": ["000300.SH", "000300.SH"],
                "instrument_id": [1, 2],
                "ticker": ["000001.SZ", "600519.SH"],
                "obs_date": [fri, mon],
                "weight": [0.05, 0.08],
            }
        ),
        partition_key="2026",
    )
    assert service.query(
        "idx_constituent_weights_monthly", clock=QueryClock.post_close(fri)
    ).is_empty()
    assert service.query(
        "idx_constituent_weights_monthly", clock=QueryClock.pre_open(mon)
    )["obs_date"].to_list() == [fri]
    assert sorted(
        service.query(
            "idx_constituent_weights_monthly", clock=QueryClock.pre_open(tue)
        )["obs_date"].to_list()
    ) == [fri, mon]

    # 2. ref_industry_membership_intervals: half-open [effective_from, effective_to)
    writer.write_partition(
        "ref_industry_membership_intervals",
        pl.DataFrame(
            {
                "instrument_id": [1, 1],
                "ticker": ["000001.SZ", "000001.SZ"],
                "industry_code": ["801780.SI", "801790.SI"],
                "industry_name": ["银行", "非银金融"],
                "effective_from": [date(2026, 6, 1), mon],
                "effective_to": [mon, None],
            }
        ),
        partition_key="all",
    )
    ind_fri = service.query(
        "ref_industry_membership_intervals", clock=QueryClock.post_close(fri)
    )
    assert ind_fri["industry_code"].to_list() == ["801780.SI"]
    ind_mon = service.query(
        "ref_industry_membership_intervals", clock=QueryClock.pre_open(mon)
    )
    assert ind_mon["industry_code"].to_list() == ["801790.SI"]

    # 3. idx_bars_daily: CN POST_CLOSE(D) vs Global PRE_OPEN(first CN trading day > U)
    writer.write_partition(
        "idx_bars_daily",
        pl.DataFrame(
            {
                "index_code": ["000300.SH", "SPX"],
                "trade_date": [fri, fri],
                "market": ["CN", "GLOBAL"],
                "open": [4000.0, 5500.0],
                "high": [4020.0, 5520.0],
                "low": [3990.0, 5490.0],
                "close": [4010.0, 5510.0],
                "pre_close": [4000.0, 5500.0],
                "volume": [1e9, 2e9],
                "amount": [3e11, 0.0],
                "change_rate": [0.0025, 0.0018],
            }
        ),
        partition_key="2026",
    )
    assert service.query("idx_bars_daily", clock=QueryClock.post_close(fri))[
        "index_code"
    ].to_list() == ["000300.SH"]
    assert sorted(
        service.query("idx_bars_daily", clock=QueryClock.pre_open(mon))[
            "index_code"
        ].to_list()
    ) == ["000300.SH", "SPX"]

    # 4. macro_us_indicators_pit: daily market (is_pit_revised=False) + ALFRED revised
    writer.write_partition(
        "macro_us_indicators_pit",
        pl.DataFrame(
            {
                "indicator_code": ["US_BOND_YIELD_10Y", "US_CPI_INDEX", "US_CPI_INDEX"],
                "series_id": ["DGS10", "CPIAUCSL", "CPIAUCSL"],
                "obs_date": [fri, date(2026, 5, 1), date(2026, 5, 1)],
                "realtime_start": [fri, fri, mon],
                "realtime_end": [date(9999, 12, 31), mon, date(9999, 12, 31)],
                "value": [0.0425, 315.1, 315.9],
                "is_pit_revised": [False, True, True],
                "frequency": ["daily", "monthly", "monthly"],
                "unit": ["decimal", "index", "index"],
            }
        ),
        partition_key="all",
    )
    # At POST_CLOSE(Fri): US Fri close & US Fri ALFRED release not yet arrived in CN!
    assert service.query(
        "macro_us_indicators_pit", clock=QueryClock.post_close(fri)
    ).is_empty()
    # At PRE_OPEN(Mon): DGS10(Fri) and initial CPI (315.1) visible; Mon revision hidden.
    fred_mon = service.query("macro_us_indicators_pit", clock=QueryClock.pre_open(mon))
    fred_mon_map = {r["indicator_code"]: r["value"] for r in fred_mon.to_dicts()}
    assert fred_mon_map == {"US_BOND_YIELD_10Y": 0.0425, "US_CPI_INDEX": 315.1}
    # At PRE_OPEN(Tue): revised CPI (realtime_start=Mon -> 315.9) replaces 315.1!
    fred_tue = service.query("macro_us_indicators_pit", clock=QueryClock.pre_open(tue))
    fred_tue_map = {r["indicator_code"]: r["value"] for r in fred_tue.to_dicts()}
    assert fred_tue_map == {"US_BOND_YIELD_10Y": 0.0425, "US_CPI_INDEX": 315.9}

    # 5. macro_cn_indicators_pit: bond POST_CLOSE(D);
    #    PMI +1d, CPI +12d, M2 +15d, GDP +20d empirical availability lags.
    writer.write_partition(
        "macro_cn_indicators_pit",
        pl.DataFrame(
            {
                "indicator_code": [
                    "CN_BOND_YIELD_10Y",
                    "CN_PMI_MFG",
                    "CN_CPI_YOY",
                    "CN_M2_YOY",
                    "CN_GDP_YOY",
                    "CN_LPR_1Y",
                ],
                "obs_date": [
                    fri,
                    date(2026, 5, 1),
                    date(2026, 5, 1),
                    date(2026, 5, 1),
                    date(2026, 4, 1),
                    fri,
                ],
                "period_end": [
                    fri,
                    date(2026, 5, 31),
                    date(2026, 5, 31),
                    date(2026, 5, 31),
                    date(2026, 6, 30),
                    fri,
                ],
                "available_date": [
                    fri,
                    date(2026, 6, 1),  # May 31 + 1d
                    date(2026, 6, 12),  # May 31 + 12d
                    date(2026, 6, 15),  # May 31 + 15d
                    date(2026, 7, 20),  # Jun 30 + 20d
                    fri,  # +0d
                ],
                "value": [0.0215, 50.2, 0.004, 0.078, 0.051, 0.031],
                "frequency": [
                    "daily",
                    "monthly",
                    "monthly",
                    "monthly",
                    "quarterly",
                    "monthly",
                ],
                "source": [
                    "cn_bond",
                    "tushare",
                    "tushare",
                    "tushare",
                    "tushare",
                    "tushare",
                ],
            }
        ),
        partition_key="all",
    )
    # June 5 POST_CLOSE: bond, PMI (Jun 1), LPR (Jun 5) visible; CPI/M2/GDP excluded.
    cn_jun5 = service.query("macro_cn_indicators_pit", clock=QueryClock.post_close(fri))
    assert set(cn_jun5["indicator_code"].to_list()) == {
        "CN_BOND_YIELD_10Y",
        "CN_PMI_MFG",
        "CN_LPR_1Y",
    }
    # June 12 PRE_OPEN: CPI (+12d = Jun 12) hidden; visible at June 12 POST_CLOSE.
    cn_jun12_pre = service.query(
        "macro_cn_indicators_pit", clock=QueryClock.pre_open(date(2026, 6, 12))
    )
    assert "CN_CPI_YOY" not in cn_jun12_pre["indicator_code"].to_list()
    cn_jun12_post = service.query(
        "macro_cn_indicators_pit", clock=QueryClock.post_close(date(2026, 6, 12))
    )
    assert "CN_CPI_YOY" in cn_jun12_post["indicator_code"].to_list()
    assert "CN_M2_YOY" not in cn_jun12_post["indicator_code"].to_list()
    # June 15 POST_CLOSE: M2 (+15d = Jun 15) visible; Q2 GDP (+20d) excluded.
    cn_jun15_post = service.query(
        "macro_cn_indicators_pit", clock=QueryClock.post_close(date(2026, 6, 15))
    )
    assert "CN_M2_YOY" in cn_jun15_post["indicator_code"].to_list()
    assert "CN_GDP_YOY" not in cn_jun15_post["indicator_code"].to_list()
    # On July 20 POST_CLOSE: Q2 GDP visible
    cn_jul20_post = service.query(
        "macro_cn_indicators_pit", clock=QueryClock.post_close(date(2026, 7, 20))
    )
    assert "CN_GDP_YOY" in cn_jul20_post["indicator_code"].to_list()


@pytest.mark.pit
def test_pit_remaining_lake_tables_future_sentinel_pairs(tmp_path: Path) -> None:
    """Paired future-sentinel exclusion and inclusion for remaining 14 lake tables."""
    _, writer, service = _build_env(tmp_path)
    fri = date(2026, 6, 5)
    sat = date(2026, 6, 6)
    mon = date(2026, 6, 8)

    # POST_CLOSE(Fri) tables with Mon future sentinel
    post_close_samples: list[tuple[str, str, pl.DataFrame]] = [
        (
            "eq_moneyflow_daily",
            "2026",
            pl.DataFrame(
                {
                    "instrument_id": [1, 1],
                    "trade_date": [fri, mon],
                    "ticker": ["000001.SZ", "000001.SZ"],
                    "source_caliber": ["tushare", "tushare"],
                    "net_amount": [1e6, 9e9],
                    "buy_elg_amount": [5e5, 5e9],
                    "sell_elg_amount": [1e5, 1e5],
                    "buy_lg_amount": [6e5, 4e9],
                    "sell_lg_amount": [2e5, 1e5],
                    "buy_md_amount": [1e5, 1e5],
                    "sell_md_amount": [1e5, 1e5],
                    "buy_sm_amount": [1e5, 1e5],
                    "sell_sm_amount": [1e5, 1e5],
                    "net_amount_rate": [0.05, 0.99],
                }
            ),
        ),
        (
            "eq_chip_dist_daily",
            "2026",
            pl.DataFrame(
                {
                    "instrument_id": [1, 1],
                    "trade_date": [fri, mon],
                    "ticker": ["000001.SZ", "000001.SZ"],
                    "hist_low_price": [8.0, 8.0],
                    "hist_high_price": [15.0, 15.0],
                    "chip_cost_p05": [9.0, 9.0],
                    "chip_cost_p15": [9.5, 9.5],
                    "chip_cost_p50": [10.5, 10.5],
                    "chip_cost_p85": [11.5, 11.5],
                    "chip_cost_p95": [12.0, 12.0],
                    "weighted_avg_cost": [10.6, 10.6],
                    "winner_rate": [0.65, 0.99],
                }
            ),
        ),
        (
            "eq_limit_hit_daily",
            "2026",
            pl.DataFrame(
                {
                    "instrument_id": [1, 1],
                    "trade_date": [fri, mon],
                    "ticker": ["000001.SZ", "000001.SZ"],
                    "limit_type": ["U", "U"],
                    "close": [11.0, 12.1],
                    "change_rate": [0.10, 0.10],
                    "amount": [1e8, 2e8],
                    "limit_turnover_amount": [5e7, 9e7],
                    "open_times": [0, 0],
                    "limit_times": [1, 2],
                }
            ),
        ),
        (
            "eq_dragon_tiger_inst_daily",
            "2026",
            pl.DataFrame(
                {
                    "instrument_id": [1, 1],
                    "trade_date": [fri, mon],
                    "ticker": ["000001.SZ", "000001.SZ"],
                    "side": ["0", "0"],
                    "seat_name": ["机构专用", "机构专用"],
                    "reason": ["涨停", "涨停"],
                    "buy_amount": [1e7, 9e8],
                    "sell_amount": [0.0, 0.0],
                    "net_buy_amount": [1e7, 9e8],
                }
            ),
        ),
        (
            "idx_ths_sector_moneyflow_daily",
            "2026",
            pl.DataFrame(
                {
                    "trade_date": [fri, mon],
                    "sector_code": ["881101.TI", "881101.TI"],
                    "sector_name": ["银行", "银行"],
                    "lead_stock": ["平安银行", "平安银行"],
                    "change_rate": [0.01, 0.09],
                    "constituent_count": [42, 42],
                    "net_buy_amount": [2e9, 9e9],
                    "net_sell_amount": [1e9, 1e9],
                    "net_amount": [1e9, 8e9],
                }
            ),
        ),
    ]
    for key, part, df in post_close_samples:
        writer.write_partition(key, df, partition_key=part)
        assert service.query(key, clock=QueryClock.pre_open(fri)).is_empty(), key
        visible = service.query(key, clock=QueryClock.post_close(fri))
        assert visible.height == 1, key
        assert visible["trade_date"].to_list() == [fri], key

    # idx_valuation_daily & mkt_fx_commodity_bars_daily follow next_pre_open_trade_date
    writer.write_dataset_frame(
        "idx_valuation_daily",
        pl.DataFrame(
            {
                "index_code": ["000300.SH", "000300.SH"],
                "trade_date": [fri, mon],
                "total_market_cap": [5e13, 6e13],
                "float_market_cap": [3e13, 4e13],
                "pe": [12.0, 99.0],
                "pe_ttm": [11.5, 99.0],
                "pb": [1.3, 9.9],
                "turnover_rate": [0.005, 0.09],
            }
        ),
    )
    assert service.query(
        "idx_valuation_daily", clock=QueryClock.post_close(fri)
    ).is_empty()
    iv_mon = service.query("idx_valuation_daily", clock=QueryClock.pre_open(mon))
    assert iv_mon["trade_date"].to_list() == [fri]

    # mkt_fx_commodity_bars_daily follows offshore next_pre_open_trade_date visibility
    writer.write_partition(
        "mkt_fx_commodity_bars_daily",
        pl.DataFrame(
            {
                "symbol": ["USDCNH", "USDCNH"],
                "trade_date": [fri, mon],
                "category": ["fx", "fx"],
                "close": [7.21, 9.99],
                "change_rate": [0.001, 0.38],
                "source": ["tushare", "tushare"],
            }
        ),
        partition_key="2026",
    )
    assert service.query(
        "mkt_fx_commodity_bars_daily", clock=QueryClock.post_close(fri)
    ).is_empty()
    fx_mon = service.query(
        "mkt_fx_commodity_bars_daily", clock=QueryClock.pre_open(mon)
    )
    assert fx_mon["trade_date"].to_list() == [fri]

    # Event & financial tables: Fri -> POST_CLOSE(Fri); Sat -> PRE_OPEN(Mon).
    event_samples: list[tuple[str, str, pl.DataFrame]] = [
        (
            "fin_statements_pit",
            "2026",
            pl.DataFrame(
                {
                    "instrument_id": [1, 2],
                    "ticker": ["000001.SZ", "000002.SZ"],
                    "period_end_date": [date(2026, 3, 31)] * 2,
                    "first_ann_date": [fri, sat],
                    "ann_date": [fri, sat],
                    "statement_type": ["income", "income"],
                    "report_type": [1, 1],
                    "update_flag": [1, 1],
                    "total_revenue": [1e9, 2e9],
                    "net_profit_parent": [1e8, 2e8],
                    "total_assets": [1e10, 2e10],
                    "total_liabilities": [5e9, 1e10],
                    "parent_equity": [5e9, 1e10],
                    "operating_cash_flow": [2e8, 3e8],
                }
            ),
        ),
        (
            "fin_earnings_events",
            "all",
            pl.DataFrame(
                {
                    "instrument_id": [1, 2],
                    "ticker": ["000001.SZ", "000002.SZ"],
                    "event_type": ["forecast", "express"],
                    "period_end_date": [date(2026, 6, 30)] * 2,
                    "ann_date": [fri, sat],
                    "net_profit_yoy_min": [0.10, None],
                    "net_profit_yoy_max": [0.20, None],
                    "net_profit_min": [1e8, None],
                    "net_profit_max": [1.2e8, None],
                    "total_revenue": [None, 5e9],
                    "net_profit_parent": [None, 3e8],
                    "summary": ["预增", "快报"],
                }
            ),
        ),
        (
            "corp_repurchase_events",
            "all",
            pl.DataFrame(
                {
                    "instrument_id": [1, 2],
                    "ticker": ["000001.SZ", "000002.SZ"],
                    "ann_date": [fri, sat],
                    "cutoff_date": [fri, sat],
                    "expiration_date": [date(2026, 12, 31)] * 2,
                    "stage": ["实施", "完成"],
                    "repurchased_shares": [1e6, 2e6],
                    "amount": [1e7, 2e7],
                }
            ),
        ),
        (
            "corp_holder_count_events",
            "all",
            pl.DataFrame(
                {
                    "instrument_id": [1, 2],
                    "ticker": ["000001.SZ", "000002.SZ"],
                    "ann_date": [fri, sat],
                    "record_date": [date(2026, 5, 31)] * 2,
                    "holder_count": [300_000, 150_000],
                }
            ),
        ),
        (
            "corp_insider_trade_events",
            "all",
            pl.DataFrame(
                {
                    "instrument_id": [1, 2],
                    "ticker": ["000001.SZ", "000002.SZ"],
                    "ann_date": [fri, sat],
                    "holder_name": ["股东甲", "股东乙"],
                    "holder_type": ["C", "P"],
                    "trade_direction": ["decrease", "increase"],
                    "change_shares": [5e5, 1e6],
                    "change_ratio": [0.005, 0.01],
                    "post_trade_shares": [1e7, 2e7],
                    "post_trade_holding_ratio": [0.05, 0.10],
                    "avg_price": [11.0, 20.0],
                    "total_shares": [2e8, 2e8],
                    "begin_date": [fri, sat],
                    "close_date": [fri, sat],
                }
            ),
        ),
        (
            "etf_dividend_events",
            "all",
            pl.DataFrame(
                {
                    "instrument_id": [10, 20],
                    "ticker": ["510300.SH", "510500.SH"],
                    "ann_date": [fri, sat],
                    "ex_date": [mon, date(2026, 6, 10)],
                    "record_date": [fri, mon],
                    "pay_date": [date(2026, 6, 12), date(2026, 6, 15)],
                    "cash_div_per_unit": [0.05, 0.08],
                }
            ),
        ),
        (
            "corp_dividend_events",
            "all",
            pl.DataFrame(
                {
                    "instrument_id": [1, 2],
                    "ticker": ["000001.SZ", "000002.SZ"],
                    "ann_date": [fri, sat],
                    "imp_ann_date": [fri, sat],
                    "ex_date": [mon, date(2026, 6, 10)],
                    "record_date": [fri, mon],
                    "pay_date": [date(2026, 6, 12), date(2026, 6, 15)],
                    "cash_div_per_share_pretax": [0.5, 1.0],
                    "stock_div_per_share": [0.0, 0.0],
                    "stage": ["实施", "实施"],
                }
            ),
        ),
    ]
    for key, part, df in event_samples:
        writer.write_partition(key, df, partition_key=part)
        assert service.query(key, clock=QueryClock.pre_open(fri)).is_empty(), key
        assert service.query(key, clock=QueryClock.post_close(fri)).is_empty(), key
        mon_vis = service.query(key, clock=QueryClock.pre_open(mon))
        assert mon_vis.height == 2, key


@pytest.mark.pit
def test_pit_announcement_and_financial_fail_closed_on_missing_calendar(
    tmp_path: Path,
) -> None:
    """Missing/truncated trading calendar must fail closed (never weekday()<5)."""
    state_root = tmp_path / "state"
    reference = ReferenceStore(state_root)
    catalog = LakeCatalogStore(state_root)
    # Deliberately leave trading_calendar empty for October 2026 (National Day!)
    lake_root = tmp_path / "data" / "lake"
    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=catalog)
    reader = LakePartitionReader(lake_root=lake_root)
    cache = LakeHotCache(reader=reader, catalog_store=catalog)
    service = LakeQueryService(cache=cache, reference_store=reference)

    holiday_thursday = date(2026, 10, 1)  # Thursday, statutory holiday!
    writer.write_partition(
        "fin_metrics_ttm",
        pl.DataFrame(
            {
                "instrument_id": [1],
                "ticker": ["000001.SZ"],
                "period_end_date": [date(2026, 6, 30)],
                "first_ann_date": [holiday_thursday],
                "ann_date": [holiday_thursday],
                "available_date": [holiday_thursday],
                "revenue_q": [1e9],
                "net_profit_q": [1e8],
                "revenue_ttm": [4e9],
                "net_profit_ttm": [4e8],
                "deducted_net_profit_ttm": [3.8e8],
                "roe_q": [0.03],
                "fcff_ttm": [2e8],
            }
        ),
        partition_key="all",
    )
    writer.write_partition(
        "corp_share_unlock_events",
        pl.DataFrame(
            {
                "instrument_id": [1],
                "ticker": ["000001.SZ"],
                "ann_date": [holiday_thursday],
                "unlock_date": [date(2026, 10, 15)],
                "unlock_shares": [1e6],
                "unlock_share_ratio": [0.02],
                "holder_name": ["股东A"],
                "share_type": ["首发原股东限售股份"],
            }
        ),
        partition_key="all",
    )

    assert service.query(
        "fin_metrics_ttm", clock=QueryClock.post_close(holiday_thursday)
    ).is_empty()
    assert service.query(
        "corp_share_unlock_events", clock=QueryClock.post_close(holiday_thursday)
    ).is_empty()


@pytest.mark.pit
def test_pit_index_daily_allowlists_cn_markets_and_defers_us_hk_global(
    tmp_path: Path,
) -> None:
    """Only CN/SSE/SZSE/BSE/CSI/SW are same-day; US/HK/global defer to next PRE_OPEN."""
    _, writer, service = _build_env(tmp_path)
    fri = date(2026, 6, 5)
    mon = date(2026, 6, 8)
    writer.write_partition(
        "idx_bars_daily",
        pl.DataFrame(
            {
                "index_code": ["000300.SH", "000905.SH", "SPX", "HSI", "NDX"],
                "trade_date": [fri] * 5,
                "market": ["CSI", "SSE", "US", "HK", "global"],
                "open": [4000.0] * 5,
                "high": [4020.0] * 5,
                "low": [3990.0] * 5,
                "close": [4010.0] * 5,
                "pre_close": [4000.0] * 5,
                "volume": [1e9] * 5,
                "amount": [3e11] * 5,
                "change_rate": [0.0025] * 5,
            }
        ),
        partition_key="2026",
    )
    fri_codes = set(
        service.query("idx_bars_daily", clock=QueryClock.post_close(fri))[
            "index_code"
        ].to_list()
    )
    assert fri_codes == {"000300.SH", "000905.SH"}
    mon_codes = set(
        service.query("idx_bars_daily", clock=QueryClock.pre_open(mon))[
            "index_code"
        ].to_list()
    )
    assert mon_codes == {"000300.SH", "000905.SH", "SPX", "HSI", "NDX"}


@pytest.mark.pit
def test_pit_alfred_null_retraction_and_non_daily_realtime_start(
    tmp_path: Path,
) -> None:
    """Null ALFRED retraction suppresses prior vintage; non-daily anchors realtime."""
    _, writer, service = _build_env(tmp_path)
    wed = date(2026, 6, 3)
    thu = date(2026, 6, 4)
    fri = date(2026, 6, 5)
    mon = date(2026, 6, 8)
    tue = date(2026, 6, 9)

    writer.write_partition(
        "macro_us_indicators_pit",
        pl.DataFrame(
            {
                "indicator_code": [
                    "US_CPI_INDEX",
                    "US_CPI_INDEX",
                    "US_FED_BALANCE_SHEET",
                ],
                "series_id": ["CPIAUCSL", "CPIAUCSL", "WALCL"],
                "obs_date": [date(2026, 5, 1), date(2026, 5, 1), wed],
                "realtime_start": [fri, mon, fri],
                "realtime_end": [mon, date(9999, 12, 31), date(9999, 12, 31)],
                "value": [315.1, None, 6_800_000.0],
                "is_pit_revised": [True, True, False],
                "frequency": ["monthly", "monthly", "weekly"],
                "unit": ["index", "index", "million_usd"],
            }
        ),
        partition_key="all",
    )
    # Weekly WALCL (obs=Wed, realtime_start=Fri) MUST NOT leak on Thu or Fri!
    assert service.query(
        "macro_us_indicators_pit", clock=QueryClock.pre_open(thu)
    ).is_empty()
    assert service.query(
        "macro_us_indicators_pit", clock=QueryClock.post_close(fri)
    ).is_empty()

    # At PRE_OPEN(Mon): initial CPI (315.1) and WALCL (released Fri) visible.
    mon_df = service.query("macro_us_indicators_pit", clock=QueryClock.pre_open(mon))
    mon_map = {r["indicator_code"]: r["value"] for r in mon_df.to_dicts()}
    assert mon_map == {"US_CPI_INDEX": 315.1, "US_FED_BALANCE_SHEET": 6_800_000.0}

    # At PRE_OPEN(Tue): Mon null retraction suppresses CPI (no fallback to 315.1).
    tue_df = service.query("macro_us_indicators_pit", clock=QueryClock.pre_open(tue))
    tue_map = {r["indicator_code"]: r["value"] for r in tue_df.to_dicts()}
    assert "US_CPI_INDEX" not in tue_map
    assert tue_map == {"US_FED_BALANCE_SHEET": 6_800_000.0}


@pytest.mark.pit
def test_pit_financial_date_range_coalesces_null_f_ann_date(tmp_path: Path) -> None:
    """start_date/end_date filter must not drop rows where first_ann_date is null."""
    _, writer, service = _build_env(tmp_path)
    fri = date(2026, 6, 5)
    writer.write_partition(
        "fin_metrics_ttm",
        pl.DataFrame(
            {
                "instrument_id": [3],
                "ticker": ["600000.SH"],
                "period_end_date": [date(2026, 3, 31)],
                "first_ann_date": pl.Series([None], dtype=pl.Date),
                "ann_date": [fri],
                "available_date": [fri],
                "revenue_q": [3e9],
                "net_profit_q": [3e8],
                "revenue_ttm": [12e9],
                "net_profit_ttm": [12e8],
                "deducted_net_profit_ttm": [11e8],
                "roe_q": [0.05],
                "fcff_ttm": [4e8],
            }
        ),
        partition_key="all",
    )
    mon = date(2026, 6, 8)
    df = service.query(
        "fin_metrics_ttm",
        clock=QueryClock.pre_open(mon),
        start_date=date(2026, 6, 1),
        end_date=date(2026, 6, 10),
    )
    assert df["instrument_id"].to_list() == [3]

    # Exercise instrument_ids, empty dataset, and start/end date filters
    assert (
        service.query(
            "fin_metrics_ttm",
            clock=QueryClock.pre_open(mon),
            instrument_ids=[3],
        ).height
        == 1
    )
    assert service.query(
        "fin_metrics_ttm",
        clock=QueryClock.pre_open(mon),
        instrument_ids=[999],
    ).is_empty()
    assert service.query(
        "eq_bars_daily",
        clock=QueryClock.post_close(fri),
        start_date=date(2026, 6, 1),
        end_date=date(2026, 6, 10),
    ).is_empty()

    writer.write_partition(
        "ref_industry_membership_intervals",
        pl.DataFrame(
            {
                "instrument_id": [1],
                "ticker": ["000001.SZ"],
                "industry_code": ["801780.SI"],
                "industry_name": ["银行"],
                "effective_from": [date(2026, 6, 1)],
                "effective_to": [None],
            }
        ),
        partition_key="all",
    )
    assert (
        service.query(
            "ref_industry_membership_intervals",
            clock=QueryClock.post_close(fri),
            start_date=date(2026, 6, 1),
            end_date=date(2026, 6, 10),
        ).height
        == 1
    )

    # Out-of-int64 instrument_ids must not crash Polars Int64 is_in filtering.
    huge_neg = -(1 << 100)
    huge_pos = 1 << 100
    assert service.query(
        "ref_industry_membership_intervals",
        clock=QueryClock.post_close(fri),
        instrument_ids=[huge_neg, huge_pos],
    ).is_empty()
    assert (
        service.query(
            "ref_industry_membership_intervals",
            clock=QueryClock.post_close(fri),
            instrument_ids=[huge_neg, 1, huge_pos],
        ).height
        == 1
    )
    assert service.query_industry_history(
        clock=QueryClock.post_close(fri),
        instrument_ids=[huge_neg, huge_pos],
    ).is_empty()
    assert (
        service.query_industry_history(
            clock=QueryClock.post_close(fri),
            instrument_ids=[huge_neg, 1],
        ).height
        == 1
    )
