"""Comprehensive PIT future-sentinel tests for all 34 lake tables via QueryClock."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any, cast

import polars as pl
import pytest
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.errors.persistence import ValidationError
from ditto_data.ingestion.fetchers.corporate_events import (
    ShareFloatFetchOptions,
    fetch_corp_equity_pledge_weekly_dates,
    fetch_smart_share_float_range,
)
from ditto_data.lake.cache import LakeHotCache
from ditto_data.lake.calendar_fallback import (
    next_trading_day_with_fallback,
    offset_trading_days_with_fallback,
)
from ditto_data.lake.contracts import get_lake_field_contract
from ditto_data.lake.corporate_events import (
    active_unlock_versions,
    aggregate_share_float_by_unlock_date,
    enrich_event_lifecycle_columns,
)
from ditto_data.lake.financial_ttm import build_financial_ttm
from ditto_data.lake.intervals import build_margin_eligibility_intervals
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.unlock_review import UnlockHold, UnlockReview
from ditto_data.lake.writer import LakePartitionWriter, LakeWriteOptions
from ditto_data.reference.store import ReferenceStore
from ditto_data.sources.tushare.adapters.capital_corporate import (
    normalize_share_float_frame,
)
from ditto_data.sources.tushare.client import TushareClient
from ditto_kernel.lake_alignment import (
    EvaluationSpine,
    EventWindowSpec,
    LakeAlignmentContractError,
)
from ditto_kernel.query_clock import ClockPhase, QueryClock
from ditto_kernel.reference import InstrumentMasterRow

_OPEN_ENDED = date(9999, 12, 31)


def _seed_calendar(store: ReferenceStore) -> None:
    """Seed May-July 2026 trading calendar (Mon-Fri open, Sat-Sun closed)."""
    days: list[tuple[date, bool]] = []
    for day_num in range(1, 32):
        d = date(2026, 5, day_num)
        days.append((d, d.weekday() < 5))
    for day_num in range(1, 31):
        d = date(2026, 6, day_num)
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
        service.query("eq_bar_daily", clock=cast(Any, None))


@pytest.mark.pit
def test_pit_post_close_daily_families_and_quarantine(tmp_path: Path) -> None:
    """Daily CN equity/ETF/valuation/basis/CN yield: POST_CLOSE(D) visibility."""
    _, writer, service = _build_env(tmp_path)
    d_allowed = date(2026, 6, 4)
    d_target = date(2026, 6, 5)
    d_future = date(2026, 6, 8)

    # 1. eq_bar_daily (+ SUSPECT_JUMP quarantine row)
    writer.write_partition(
        "eq_bar_daily",
        pl.DataFrame(
            {
                "instrument_id": [1, 1, 1, 2],
                "trade_date": [d_allowed, d_target, d_future, d_target],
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
                "adj_status": ["OK", "OK", "OK", "SUSPECT_JUMP"],
            }
        ),
        partition_key="2026",
    )

    pre = service.query("eq_bar_daily", clock=QueryClock.pre_open(d_target))
    assert pre["trade_date"].to_list() == [d_allowed]

    post = service.query("eq_bar_daily", clock=QueryClock.post_close(d_target))
    assert post["trade_date"].to_list() == [d_allowed, d_target]
    assert post["instrument_id"].to_list() == [1, 1]  # SUSPECT_JUMP quarantined out
    assert 9999.0 not in post["close"].to_list()

    post_with_q = service.query(
        "eq_bar_daily",
        clock=QueryClock.post_close(d_target),
        include_quarantined=True,
    )
    assert set(post_with_q["instrument_id"].to_list()) == {1, 2}

    # 2. etf_bar_daily (+ SUSPECT_JUMP quarantine row)
    writer.write_partition(
        "etf_bar_daily",
        pl.DataFrame(
            {
                "instrument_id": [10, 10, 30],
                "trade_date": [d_target, d_future, d_target],
                "open": [4.0, 999.0, 6.0],
                "high": [4.1, 999.0, 6.1],
                "low": [3.9, 999.0, 5.9],
                "close": [4.05, 999.0, 6.05],
                "pre_close": [4.0, 4.05, 6.0],
                "volume": [1e7, 1e7, 2e6],
                "amount": [4e7, 4e7, 1.2e7],
                "adj_factor": [1.0, 1.0, 5.0],
                "adj_status": ["OK", "OK", "SUSPECT_JUMP"],
            }
        ),
        partition_key="2026",
    )
    assert service.query(
        "etf_bar_daily", clock=QueryClock.pre_open(d_target)
    ).is_empty()
    etf_post = service.query("etf_bar_daily", clock=QueryClock.post_close(d_target))
    assert etf_post["instrument_id"].to_list() == [10]
    assert 999.0 not in etf_post["close"].to_list()
    etf_post_q = service.query(
        "etf_bar_daily",
        clock=QueryClock.post_close(d_target),
        include_quarantined=True,
    )
    assert set(etf_post_q["instrument_id"].to_list()) == {10, 30}

    # 3. eq_valuation_daily
    writer.write_partition(
        "eq_valuation_daily",
        pl.DataFrame(
            {
                "instrument_id": [1, 1],
                "trade_date": [d_target, d_future],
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

    # 4. fut_index_basis_daily
    writer.write_partition(
        "fut_index_basis_daily",
        pl.DataFrame(
            {
                "instrument_id": [1001, 1001],
                "trade_date": [d_target, d_future],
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

    # 5. rate_cn_yield_daily (CN treasury yield split from CN macro)
    writer.write_partition(
        "rate_cn_yield_daily",
        pl.DataFrame(
            {
                "instrument_id": [9001, 9001],
                "trade_date": [d_target, d_future],
                "yield_rate": [0.0215, 0.99],
            }
        ),
        partition_key="all",
    )
    assert service.query(
        "rate_cn_yield_daily", clock=QueryClock.pre_open(d_target)
    ).is_empty()
    cn_yield_post = service.query(
        "rate_cn_yield_daily", clock=QueryClock.post_close(d_target)
    )
    assert cn_yield_post["trade_date"].to_list() == [d_target]
    assert cn_yield_post["yield_rate"].to_list() == pytest.approx([0.0215])


@pytest.mark.pit
def test_pit_margin_and_etf_shares_visible_only_at_pre_open_d_plus_1(
    tmp_path: Path,
) -> None:
    """Margin, pledge, ETF NAV & shares for day D stay hidden at POST_CLOSE(D)."""
    _, writer, service = _build_env(tmp_path)
    fri = date(2026, 6, 5)
    mon = date(2026, 6, 8)  # next CN trading day after Fri
    tue = date(2026, 6, 9)
    wed = date(2026, 6, 10)

    writer.write_partition(
        "eq_margin_daily",
        pl.DataFrame(
            {
                "instrument_id": [1],
                "trade_date": [fri],
                "available_date": [mon],
                "margin_buy_balance": [1e9],
                "short_sell_balance": [1e7],
                "margin_buy_amount": [5e7],
                "short_sell_volume": [1000.0],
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
                "available_date": [tue],
                "pledge_ratio": [0.05],
            }
        ),
        partition_key="2026",
    )

    # At POST_CLOSE(Fri): neither margin nor Fri pledge announcement is visible (T1.8)
    assert service.query("eq_margin_daily", clock=QueryClock.post_close(fri)).is_empty()
    assert service.query(
        "corp_equity_pledge_weekly", clock=QueryClock.post_close(fri)
    ).is_empty()

    # At PRE_OPEN(Mon): Fri margin (T+1) is visible; weekly pledge (T+2) stays hidden
    mon_margin = service.query("eq_margin_daily", clock=QueryClock.pre_open(mon))
    assert mon_margin.height == 1
    assert mon_margin["margin_buy_balance"][0] == pytest.approx(1e9)
    assert service.query(
        "corp_equity_pledge_weekly", clock=QueryClock.pre_open(mon)
    ).is_empty()
    assert service.query(
        "corp_equity_pledge_weekly", clock=QueryClock.post_close(mon)
    ).is_empty()
    tue_pledge = service.query(
        "corp_equity_pledge_weekly", clock=QueryClock.pre_open(tue)
    )
    assert tue_pledge.height == 1
    assert tue_pledge["pledge_ratio"][0] == pytest.approx(0.05)

    # Orthogonal ETF split:
    # - etf_bar_daily: prices visible at POST_CLOSE(Fri)
    # - etf_nav_daily: domestic NAV/shares at PRE_OPEN(Mon), delayed shares masked
    #   by share_available_date until PRE_OPEN(Tue), QDII NAV at PRE_OPEN(Wed).
    writer.write_partition(
        "etf_bar_daily",
        pl.DataFrame(
            {
                "instrument_id": [10, 20, 21],
                "trade_date": [fri, fri, fri],
                "open": [4.0, 1.5, 2.0],
                "high": [4.1, 1.6, 2.1],
                "low": [3.9, 1.4, 1.9],
                "close": [4.05, 1.55, 2.05],
                "pre_close": [4.0, 1.5, 2.0],
                "volume": [1e7, 5e6, 3e6],
                "amount": [4e7, 7.5e6, 6e6],
                "adj_factor": [1.0, 1.0, 1.0],
                "adj_status": ["OK", "OK", "OK"],
            }
        ),
        partition_key="2026",
    )
    writer.write_partition(
        "etf_nav_daily",
        pl.DataFrame(
            {
                "instrument_id": [10, 20, 21],
                "trade_date": [fri, fri, fri],
                "available_date": [mon, wed, mon],
                "unit_nav": [4.04, 1.52, 2.02],
                "accum_nav": [4.04, 1.52, 2.02],
                "fund_shares": [1e9, 2e8, 3e8],
                "share_available_date": [mon, mon, tue],
            }
        ),
        partition_key="2026",
    )

    # Bar prices visible at POST_CLOSE(Fri), NAV/shares completely hidden!
    bar_fri_post = service.query("etf_bar_daily", clock=QueryClock.post_close(fri))
    bar_map = {r["instrument_id"]: r["close"] for r in bar_fri_post.to_dicts()}
    assert bar_map == {10: 4.05, 20: 1.55, 21: 2.05}
    assert service.query("etf_nav_daily", clock=QueryClock.post_close(fri)).is_empty()

    # PRE_OPEN(Mon): domestic #10 fully visible; #21 NAV visible but shares masked
    # until Tue; QDII #20 still hidden until Wed!
    nav_mon_pre = service.query("etf_nav_daily", clock=QueryClock.pre_open(mon))
    rows_mon = {r["instrument_id"]: r for r in nav_mon_pre.to_dicts()}
    assert set(rows_mon) == {10, 21}
    assert rows_mon[10]["unit_nav"] == pytest.approx(4.04)
    assert rows_mon[10]["fund_shares"] == pytest.approx(1e9)
    assert rows_mon[21]["unit_nav"] == pytest.approx(2.02)
    assert rows_mon[21]["fund_shares"] is None
    assert rows_mon[21]["share_available_date"] is None

    # PRE_OPEN(Tue) / POST_CLOSE(Tue): #21 shares unlock; QDII #20 still hidden!
    nav_tue_post = service.query("etf_nav_daily", clock=QueryClock.post_close(tue))
    rows_tue = {r["instrument_id"]: r for r in nav_tue_post.to_dicts()}
    assert set(rows_tue) == {10, 21}
    assert rows_tue[21]["fund_shares"] == pytest.approx(3e8)
    assert rows_tue[21]["share_available_date"] == tue

    # PRE_OPEN(Wed): QDII #20 arrives with unit_nav and fund_shares!
    nav_wed_pre = service.query("etf_nav_daily", clock=QueryClock.pre_open(wed))
    rows_wed = {r["instrument_id"]: r for r in nav_wed_pre.to_dicts()}
    assert set(rows_wed) == {10, 20, 21}
    assert rows_wed[20]["unit_nav"] == pytest.approx(1.52)
    assert rows_wed[20]["fund_shares"] == pytest.approx(2e8)


@pytest.mark.pit
def test_pit_financial_and_event_disclosures_weekend_shift_and_null_drop(
    tmp_path: Path,
) -> None:
    """Fri & Sat disclosures unlock at PRE_OPEN(Mon); null available_date rejected."""
    reference, writer, service = _build_env(tmp_path)
    fri = date(2026, 6, 5)
    sat = date(2026, 6, 6)
    mon = date(2026, 6, 8)

    # Null available_date MUST be rejected fail-closed at L1 write validation
    with pytest.raises(ValueError, match="available_date"):
        writer.write_partition(
            "fin_metric_vintages",
            pl.DataFrame(
                {
                    "instrument_id": [4],
                    "period_end_date": [date(2026, 3, 31)],
                    "first_ann_date": pl.Series([None], dtype=pl.Date),
                    "ann_date": pl.Series([None], dtype=pl.Date),
                    "available_date": pl.Series([None], dtype=pl.Date),
                    "revenue_q": [9e12],
                    "net_profit_q": [9e12],
                    "revenue_ttm": [9e12],
                    "net_profit_ttm": [9e12],
                    "deducted_net_profit_ttm": [9e12],
                    "roe_q": [0.99],
                    "fcff_ttm": [9e12],
                }
            ),
            partition_key="all",
        )

    writer.write_partition(
        "fin_metric_vintages",
        pl.DataFrame(
            {
                "instrument_id": [1, 2, 3],
                "period_end_date": [date(2026, 3, 31)] * 3,
                "first_ann_date": [fri, sat, None],
                "ann_date": [fri, sat, fri],
                "available_date": [mon, mon, mon],
                "revenue_q": [1e9, 2e9, 3e9],
                "net_profit_q": [1e8, 2e8, 3e8],
                "revenue_ttm": [4e9, 8e9, 12e9],
                "net_profit_ttm": [4e8, 8e8, 12e8],
                "deducted_net_profit_ttm": [3.8e8, 7.5e8, 11e8],
                "roe_q": [0.03, 0.04, 0.05],
                "fcff_ttm": [2e8, 3e8, 4e8],
            }
        ),
        partition_key="all",
    )

    # PRE_OPEN(Fri) & POST_CLOSE(Fri): none visible (T1.8 PRE_OPEN next trading day)
    assert service.query(
        "fin_metric_vintages", clock=QueryClock.pre_open(fri)
    ).is_empty()
    assert service.query(
        "fin_metric_vintages", clock=QueryClock.post_close(fri)
    ).is_empty()
    # PRE_OPEN(Mon): #1 (Fri), #2 (Sat), #3 (null first_ann -> Fri) all visible!
    mon_pre = service.query("fin_metric_vintages", clock=QueryClock.pre_open(mon))
    assert sorted(mon_pre["instrument_id"].to_list()) == [1, 2, 3]

    # Event disclosure: corp_share_unlock_events with Fri & Sat ann_date -> Mon
    unlock_df = enrich_event_lifecycle_columns(
        "corp_share_unlock_events",
        pl.DataFrame(
            {
                "instrument_id": [1, 2],
                "ann_date": [fri, sat],
                "unlock_date": [date(2026, 6, 20), date(2026, 6, 25)],
                "unlock_shares": [1e6, 2e6],
                "unlock_share_ratio": [0.02, 0.05],
                "holder_name": ["股东A", "股东B"],
                "share_type": ["首发原股东限售股份", "定增限售股份"],
            }
        ),
        reference_store=reference,
    )
    writer.write_partition("corp_share_unlock_events", unlock_df, partition_key="all")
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
    """Verify index weights, intervals, split idx/rates, ALFRED, and CN macro."""
    _, writer, service = _build_env(tmp_path)
    fri = date(2026, 6, 5)
    mon = date(2026, 6, 8)
    tue = date(2026, 6, 9)

    # 1. idx_constituent_weight_monthly: obs_date=Fri -> PRE_OPEN(Mon)
    writer.write_partition(
        "idx_constituent_weight_monthly",
        pl.DataFrame(
            {
                "index_instrument_id": [300, 300],
                "instrument_id": [1, 2],
                "obs_date": [fri, mon],
                "available_date": [mon, tue],
                "weight": [0.05, 0.08],
            }
        ),
        partition_key="2026",
    )
    assert service.query(
        "idx_constituent_weight_monthly", clock=QueryClock.post_close(fri)
    ).is_empty()
    assert service.query(
        "idx_constituent_weight_monthly", clock=QueryClock.pre_open(mon)
    )["obs_date"].to_list() == [fri]
    assert sorted(
        service.query("idx_constituent_weight_monthly", clock=QueryClock.pre_open(tue))[
            "obs_date"
        ].to_list()
    ) == [fri, mon]

    # 2. ref_industry_intervals: half-open [effective_from, effective_to) + right-clamp
    writer.write_partition(
        "ref_industry_intervals",
        pl.DataFrame(
            {
                "taxonomy": ["sw_pit", "sw_pit"],
                "instrument_id": [1, 1],
                "l1_code": ["801780.SI", "801790.SI"],
                "l2_code": ["801781.SI", "801791.SI"],
                "l3_code": ["801782.SI", "801792.SI"],
                "raw_effective_from": [date(2026, 6, 1), mon],
                "effective_from": [date(2026, 6, 1), mon],
                "effective_to": [mon, _OPEN_ENDED],
                "available_date": [date(2026, 6, 1), mon],
            }
        ),
        partition_key="all",
    )
    ind_fri = service.query("ref_industry_intervals", clock=QueryClock.post_close(fri))
    assert ind_fri["l1_code"].to_list() == ["801780.SI"]
    assert ind_fri["effective_to"].to_list() == [_OPEN_ENDED]  # clamped (no mon leak!)
    ind_mon = service.query("ref_industry_intervals", clock=QueryClock.pre_open(mon))
    assert ind_mon["l1_code"].to_list() == ["801790.SI"]

    # 3. Orthogonal split: idx_bar_daily (CN) vs idx_global_bar_daily (next PRE_OPEN)
    writer.write_partition(
        "idx_bar_daily",
        pl.DataFrame(
            {
                "instrument_id": [300],
                "trade_date": [fri],
                "open": [4000.0],
                "high": [4020.0],
                "low": [3990.0],
                "close": [4010.0],
                "pre_close": [4000.0],
                "volume": [1e9],
                "amount": [3e11],
                "change_rate": [0.0025],
            }
        ),
        partition_key="2026",
    )
    writer.write_partition(
        "idx_global_bar_daily",
        pl.DataFrame(
            {
                "instrument_id": [500],
                "trade_date": [fri],
                "available_date": [mon],
                "open": [5500.0],
                "high": [5520.0],
                "low": [5490.0],
                "close": [5510.0],
                "pre_close": [5500.0],
                "volume": [2e9],
                "amount": [0.0],
                "change_rate": [0.0018],
            }
        ),
        partition_key="2026",
    )
    assert service.query("idx_bar_daily", clock=QueryClock.post_close(fri))[
        "instrument_id"
    ].to_list() == [300]
    assert service.query(
        "idx_global_bar_daily", clock=QueryClock.post_close(fri)
    ).is_empty()
    assert service.query("idx_global_bar_daily", clock=QueryClock.pre_open(mon))[
        "instrument_id"
    ].to_list() == [500]

    # 4. Orthogonal US split: rate_us_yield_daily + macro_us_indicator_vintages (ALFRED)
    writer.write_partition(
        "rate_us_yield_daily",
        pl.DataFrame(
            {
                "instrument_id": [9101],
                "trade_date": [fri],
                "available_date": [mon],
                "yield_rate": [0.0425],
            }
        ),
        partition_key="all",
    )
    writer.write_partition(
        "macro_us_indicator_vintages",
        pl.DataFrame(
            {
                "indicator_code": ["US_CPI_INDEX", "US_CPI_INDEX"],
                "series_id": ["CPIAUCSL", "CPIAUCSL"],
                "obs_date": [date(2026, 5, 1), date(2026, 5, 1)],
                "available_date": [mon, tue],
                "realtime_start": [fri, mon],
                "value": [315.1, 315.9],
                "is_pit_revised": [True, True],
                "frequency": ["monthly", "monthly"],
                "unit": ["index", "index"],
            }
        ),
        partition_key="all",
    )
    # At POST_CLOSE(Fri): US Fri close & US Fri ALFRED release not yet arrived in CN!
    assert service.query(
        "rate_us_yield_daily", clock=QueryClock.post_close(fri)
    ).is_empty()
    assert service.query(
        "macro_us_indicator_vintages", clock=QueryClock.post_close(fri)
    ).is_empty()
    # At PRE_OPEN(Mon): US 10Y (0.0425) and initial CPI (315.1) visible; Tue hidden.
    us_yield_mon = service.query("rate_us_yield_daily", clock=QueryClock.pre_open(mon))
    assert us_yield_mon["yield_rate"].to_list() == pytest.approx([0.0425])
    fred_mon = service.query(
        "macro_us_indicator_vintages", clock=QueryClock.pre_open(mon)
    )
    assert {r["indicator_code"]: r["value"] for r in fred_mon.to_dicts()} == {
        "US_CPI_INDEX": 315.1
    }
    # At PRE_OPEN(Tue): revised CPI (available_date=Tue -> 315.9) replaces 315.1!
    fred_tue = service.query(
        "macro_us_indicator_vintages", clock=QueryClock.pre_open(tue)
    )
    assert {r["indicator_code"]: r["value"] for r in fred_tue.to_dicts()} == {
        "US_CPI_INDEX": 315.9
    }

    # 5. Orthogonal CN split: rate_cn_yield_daily + macro_cn_indicator_vintages
    writer.write_partition(
        "rate_cn_yield_daily",
        pl.DataFrame(
            {
                "instrument_id": [9001],
                "trade_date": [fri],
                "yield_rate": [0.0215],
            }
        ),
        partition_key="all",
    )
    writer.write_partition(
        "macro_cn_indicator_vintages",
        pl.DataFrame(
            {
                "indicator_code": [
                    "CN_PMI_MFG",
                    "CN_CPI_YOY",
                    "CN_M2_YOY",
                    "CN_GDP_YOY",
                    "CN_LPR_1Y",
                ],
                "obs_date": [
                    date(2026, 5, 1),
                    date(2026, 5, 1),
                    date(2026, 5, 1),
                    date(2026, 4, 1),
                    fri,
                ],
                "period_end_date": [
                    date(2026, 5, 31),
                    date(2026, 5, 31),
                    date(2026, 5, 31),
                    date(2026, 6, 30),
                    fri,
                ],
                "available_date": [
                    date(2026, 6, 1),  # May 31 + 1d
                    date(2026, 6, 12),  # May 31 + 12d
                    date(2026, 6, 15),  # May 31 + 15d
                    date(2026, 7, 20),  # Jun 30 + 20d
                    fri,  # +0d
                ],
                "value": [50.2, 0.004, 0.078, 0.051, 0.031],
                "frequency": [
                    "monthly",
                    "monthly",
                    "monthly",
                    "quarterly",
                    "monthly",
                ],
            }
        ),
        partition_key="all",
    )
    assert service.query(
        "rate_cn_yield_daily", clock=QueryClock.pre_open(fri)
    ).is_empty()
    assert service.query("rate_cn_yield_daily", clock=QueryClock.post_close(fri))[
        "yield_rate"
    ].to_list() == pytest.approx([0.0215])

    # June 5 POST_CLOSE: PMI (Jun 1), LPR (Jun 5) visible; CPI/M2/GDP excluded.
    cn_jun5 = service.query(
        "macro_cn_indicator_vintages", clock=QueryClock.post_close(fri)
    )
    assert set(cn_jun5["indicator_code"].to_list()) == {"CN_PMI_MFG", "CN_LPR_1Y"}
    # June 11 POST_CLOSE: CPI (available Jun 12) hidden; visible at June 12 PRE_OPEN.
    cn_jun11_post = service.query(
        "macro_cn_indicator_vintages", clock=QueryClock.post_close(date(2026, 6, 11))
    )
    assert "CN_CPI_YOY" not in cn_jun11_post["indicator_code"].to_list()
    cn_jun12_pre = service.query(
        "macro_cn_indicator_vintages", clock=QueryClock.pre_open(date(2026, 6, 12))
    )
    assert "CN_CPI_YOY" in cn_jun12_pre["indicator_code"].to_list()
    assert "CN_M2_YOY" not in cn_jun12_pre["indicator_code"].to_list()
    # June 15 PRE_OPEN: M2 visible; Q2 GDP (+20d) excluded.
    cn_jun15_pre = service.query(
        "macro_cn_indicator_vintages", clock=QueryClock.pre_open(date(2026, 6, 15))
    )
    assert "CN_M2_YOY" in cn_jun15_pre["indicator_code"].to_list()
    assert "CN_GDP_YOY" not in cn_jun15_pre["indicator_code"].to_list()
    # July 20 PRE_OPEN: Q2 GDP visible.
    cn_jul20_pre = service.query(
        "macro_cn_indicator_vintages", clock=QueryClock.pre_open(date(2026, 7, 20))
    )
    assert "CN_GDP_YOY" in cn_jul20_pre["indicator_code"].to_list()


@pytest.mark.pit
def test_pit_remaining_lake_tables_future_sentinel_pairs(tmp_path: Path) -> None:
    """Paired future-sentinel exclusion and inclusion for remaining lake tables."""
    reference, writer, service = _build_env(tmp_path)
    fri = date(2026, 6, 5)
    sat = date(2026, 6, 6)
    mon = date(2026, 6, 8)
    tue = date(2026, 6, 9)

    # POST_CLOSE(Fri) tables with Mon future sentinel
    post_close_samples: list[tuple[str, str, pl.DataFrame]] = [
        (
            "eq_moneyflow_daily",
            "2026",
            pl.DataFrame(
                {
                    "instrument_id": [1, 1],
                    "trade_date": [fri, mon],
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
            "eq_chip_distribution_daily",
            "2026",
            pl.DataFrame(
                {
                    "instrument_id": [1, 1],
                    "trade_date": [fri, mon],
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
                    "limit_type": ["U", "U"],
                    "limit_turnover_amount": [5e7, 9e7],
                    "open_times": [0, 0],
                    "limit_times": [1, 2],
                }
            ),
        ),
        (
            "eq_dragon_tiger_seat_daily",
            "2026",
            pl.DataFrame(
                {
                    "instrument_id": [1, 1],
                    "trade_date": [fri, mon],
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
            "idx_sector_moneyflow_daily",
            "2026",
            pl.DataFrame(
                {
                    "taxonomy": ["ths", "ths"],
                    "sector_code": ["881101.TI", "881101.TI"],
                    "trade_date": [fri, mon],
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

    # available_date (NEXT_PRE_OPEN) tables: idx_valuation_daily, fx_bar_daily,
    # commodity_spot_bar_daily
    writer.write_dataset_frame(
        "idx_valuation_daily",
        pl.DataFrame(
            {
                "instrument_id": [300, 300],
                "trade_date": [fri, mon],
                "available_date": [mon, tue],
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

    writer.write_partition(
        "fx_bar_daily",
        pl.DataFrame(
            {
                "instrument_id": [7001, 7001],
                "trade_date": [fri, mon],
                "available_date": [mon, tue],
                "close": [7.21, 9.99],
                "change_rate": [0.001, 0.38],
            }
        ),
        partition_key="2026",
    )
    assert service.query("fx_bar_daily", clock=QueryClock.post_close(fri)).is_empty()
    fx_mon = service.query("fx_bar_daily", clock=QueryClock.pre_open(mon))
    assert fx_mon["trade_date"].to_list() == [fri]

    writer.write_partition(
        "commodity_spot_bar_daily",
        pl.DataFrame(
            {
                "instrument_id": [7101, 7101],
                "trade_date": [fri, mon],
                "available_date": [mon, tue],
                "close": [560.0, 9999.0],
                "change_rate": [0.004, 0.99],
            }
        ),
        partition_key="2026",
    )
    assert service.query(
        "commodity_spot_bar_daily", clock=QueryClock.post_close(fri)
    ).is_empty()
    cmd_mon = service.query("commodity_spot_bar_daily", clock=QueryClock.pre_open(mon))
    assert cmd_mon["trade_date"].to_list() == [fri]

    # New SCD2 intervals: ref_security_status_intervals & ref_margin_eligibility_*
    writer.write_partition(
        "ref_security_status_intervals",
        pl.DataFrame(
            {
                "instrument_id": [1, 1],
                "is_st": [False, True],
                "status_reason": ["normal", "st_warning"],
                "raw_effective_from": [date(2026, 6, 1), mon],
                "effective_from": [date(2026, 6, 1), mon],
                "effective_to": [mon, _OPEN_ENDED],
                "available_date": [date(2026, 6, 1), mon],
            }
        ),
        partition_key="all",
    )
    st_fri = service.query(
        "ref_security_status_intervals", clock=QueryClock.post_close(fri)
    )
    assert st_fri["is_st"].to_list() == [False]
    assert st_fri["effective_to"].to_list() == [_OPEN_ENDED]
    st_mon = service.query(
        "ref_security_status_intervals", clock=QueryClock.pre_open(mon)
    )
    assert st_mon["is_st"].to_list() == [True]

    writer.write_partition(
        "ref_margin_eligibility_intervals",
        pl.DataFrame(
            {
                "instrument_id": [1, 1],
                "is_margin_buy_eligible": [True, False],
                "is_short_sell_eligible": [True, False],
                "raw_effective_from": [date(2026, 6, 1), mon],
                "effective_from": [date(2026, 6, 1), mon],
                "effective_to": [mon, _OPEN_ENDED],
                "available_date": [date(2026, 6, 1), mon],
            }
        ),
        partition_key="all",
    )
    me_fri = service.query(
        "ref_margin_eligibility_intervals", clock=QueryClock.post_close(fri)
    )
    assert me_fri["is_margin_buy_eligible"].to_list() == [True]
    assert me_fri["effective_to"].to_list() == [_OPEN_ENDED]
    me_mon = service.query(
        "ref_margin_eligibility_intervals", clock=QueryClock.pre_open(mon)
    )
    assert me_mon["is_margin_buy_eligible"].to_list() == [False]

    # Financial & event tables: Fri & Sat announcements -> available_date=Mon
    event_samples: list[tuple[str, str, pl.DataFrame]] = [
        (
            "fin_statement_vintages",
            "2026",
            pl.DataFrame(
                {
                    "instrument_id": [1, 2],
                    "period_end_date": [date(2026, 3, 31)] * 2,
                    "available_date": [mon, mon],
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
            enrich_event_lifecycle_columns(
                "fin_earnings_events",
                pl.DataFrame(
                    {
                        "instrument_id": [1, 2],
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
                reference_store=reference,
            ),
        ),
        (
            "corp_repurchase_events",
            "all",
            enrich_event_lifecycle_columns(
                "corp_repurchase_events",
                pl.DataFrame(
                    {
                        "instrument_id": [1, 2],
                        "ann_date": [fri, sat],
                        "cutoff_date": [fri, sat],
                        "expiration_date": [date(2026, 12, 31)] * 2,
                        "stage": ["实施", "完成"],
                        "repurchased_shares": [1e6, 2e6],
                        "amount": [1e7, 2e7],
                    }
                ),
                reference_store=reference,
            ),
        ),
        (
            "corp_holder_count_events",
            "all",
            enrich_event_lifecycle_columns(
                "corp_holder_count_events",
                pl.DataFrame(
                    {
                        "instrument_id": [1, 2],
                        "ann_date": [fri, sat],
                        "record_date": [date(2026, 5, 31)] * 2,
                        "holder_count": [300_000, 150_000],
                    }
                ),
                reference_store=reference,
            ),
        ),
        (
            "corp_insider_trade_events",
            "all",
            enrich_event_lifecycle_columns(
                "corp_insider_trade_events",
                pl.DataFrame(
                    {
                        "instrument_id": [1, 2],
                        "ann_date": [fri, sat],
                        "holder_name": ["股东甲", "股东乙"],
                        "holder_type": ["C", "P"],
                        "trade_direction": ["decrease", "increase"],
                        "change_shares": [5e5, 1e6],
                        "change_ratio": [0.005, 0.01],
                        "post_trade_shares": [1e7, 2e7],
                        "post_trade_holding_ratio": [0.05, 0.10],
                        "avg_price": [11.0, 20.0],
                        "begin_date": [fri, sat],
                        "close_date": [fri, sat],
                    }
                ),
                reference_store=reference,
            ),
        ),
        (
            "etf_dividend_events",
            "all",
            enrich_event_lifecycle_columns(
                "etf_dividend_events",
                pl.DataFrame(
                    {
                        "instrument_id": [10, 20],
                        "ann_date": [fri, sat],
                        "ex_date": [mon, date(2026, 6, 10)],
                        "record_date": [fri, mon],
                        "pay_date": [date(2026, 6, 12), date(2026, 6, 15)],
                        "cash_div_per_unit": [0.05, 0.08],
                    }
                ),
                reference_store=reference,
            ),
        ),
        (
            "corp_dividend_events",
            "all",
            enrich_event_lifecycle_columns(
                "corp_dividend_events",
                pl.DataFrame(
                    {
                        "instrument_id": [1, 2],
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
                reference_store=reference,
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
    next_weekday_holiday = date(2026, 10, 2)  # Friday, still National Day holiday!
    post_holiday_open = date(2026, 10, 9)

    # 1. build_financial_ttm with missing calendar MUST fail closed (LookupError)
    raw_fin = pl.DataFrame(
        {
            "instrument_id": [1],
            "period_end_date": [date(2026, 6, 30)],
            "first_ann_date": [holiday_thursday],
            "ann_date": [holiday_thursday],
            "statement_type": ["income"],
            "report_type": [1],
            "update_flag": [0],
            "total_revenue": [1e9],
            "net_profit_parent": [1e8],
            "total_assets": [1e10],
            "total_liabilities": [5e9],
            "parent_equity": [5e9],
            "operating_cash_flow": [2e8],
        }
    )
    with pytest.raises(LookupError):
        build_financial_ttm(raw_fin, reference_store=reference, catalog_store=catalog)

    # 2. PRE_OPEN spine on missing calendar fails closed (never weekday()<5)
    writer.write_partition(
        "eq_bar_daily",
        pl.DataFrame(
            {
                "instrument_id": [1],
                "trade_date": [holiday_thursday],
                "open": [10.0],
                "high": [10.5],
                "low": [9.5],
                "close": [10.2],
                "pre_close": [10.0],
                "volume": [1000.0],
                "amount": [10000.0],
                "adj_factor": [1.0],
                "up_limit": [11.0],
                "down_limit": [9.0],
                "limit_rule": ["NORMAL"],
                "is_suspended": [False],
                "adj_status": ["OK"],
            }
        ),
        partition_key="2026",
    )
    aligned_missing_cal = service.query_aligned(
        "eq_bar_daily",
        spine=EvaluationSpine(
            frame=pl.DataFrame(
                {"instrument_id": [1], "trade_date": [next_weekday_holiday]}
            ),
            decision_phase=ClockPhase.PRE_OPEN,
        ),
        clock=QueryClock.pre_open(next_weekday_holiday),
        columns=("close",),
    )
    assert aligned_missing_cal["close"].to_list() == [None]

    # 3. Materialized post-holiday available_date never leaks on Oct 1 or Oct 2
    writer.write_partition(
        "fin_metric_vintages",
        pl.DataFrame(
            {
                "instrument_id": [1],
                "period_end_date": [date(2026, 6, 30)],
                "first_ann_date": [holiday_thursday],
                "ann_date": [holiday_thursday],
                "available_date": [post_holiday_open],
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
                "ann_date": [holiday_thursday],
                "available_date": [post_holiday_open],
                "event_key": ["1:2026-10-15:股东A"],
                "is_cancelled": [False],
                "superseded_date": [_OPEN_ENDED],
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
        "fin_metric_vintages", clock=QueryClock.post_close(holiday_thursday)
    ).is_empty()
    assert service.query(
        "corp_share_unlock_events", clock=QueryClock.post_close(holiday_thursday)
    ).is_empty()


@pytest.mark.pit
def test_pit_index_daily_allowlists_cn_markets_and_defers_us_hk_global(
    tmp_path: Path,
) -> None:
    """CN indices (idx_bar_daily) are POST_CLOSE; global defer to next PRE_OPEN."""
    _, writer, service = _build_env(tmp_path)
    fri = date(2026, 6, 5)
    mon = date(2026, 6, 8)
    writer.write_partition(
        "idx_bar_daily",
        pl.DataFrame(
            {
                "instrument_id": [300, 905],
                "trade_date": [fri, fri],
                "open": [4000.0, 5000.0],
                "high": [4020.0, 5020.0],
                "low": [3990.0, 4990.0],
                "close": [4010.0, 5010.0],
                "pre_close": [4000.0, 5000.0],
                "volume": [1e9, 1e9],
                "amount": [3e11, 2e11],
                "change_rate": [0.0025, 0.002],
            }
        ),
        partition_key="2026",
    )
    writer.write_partition(
        "idx_global_bar_daily",
        pl.DataFrame(
            {
                "instrument_id": [5001, 5002, 5003],
                "trade_date": [fri] * 3,
                "available_date": [mon] * 3,
                "open": [5500.0] * 3,
                "high": [5520.0] * 3,
                "low": [5490.0] * 3,
                "close": [5510.0] * 3,
                "pre_close": [5500.0] * 3,
                "change_rate": [0.0018] * 3,
            }
        ),
        partition_key="2026",
    )
    assert service.query("idx_bar_daily", clock=QueryClock.pre_open(fri)).is_empty()
    assert service.query(
        "idx_global_bar_daily", clock=QueryClock.post_close(fri)
    ).is_empty()

    fri_cn_ids = set(
        service.query("idx_bar_daily", clock=QueryClock.post_close(fri))[
            "instrument_id"
        ].to_list()
    )
    assert fri_cn_ids == {300, 905}

    mon_cn_ids = set(
        service.query("idx_bar_daily", clock=QueryClock.pre_open(mon))[
            "instrument_id"
        ].to_list()
    )
    mon_global_ids = set(
        service.query("idx_global_bar_daily", clock=QueryClock.pre_open(mon))[
            "instrument_id"
        ].to_list()
    )
    assert mon_cn_ids == {300, 905}
    assert mon_global_ids == {5001, 5002, 5003}


@pytest.mark.pit
def test_pit_alfred_null_retraction_and_non_daily_realtime_start(
    tmp_path: Path,
) -> None:
    """Null ALFRED retraction drops prior vintage; non-daily anchors avail date."""
    _, writer, service = _build_env(tmp_path)
    wed = date(2026, 6, 3)
    thu = date(2026, 6, 4)
    fri = date(2026, 6, 5)
    mon = date(2026, 6, 8)
    tue = date(2026, 6, 9)

    writer.write_partition(
        "macro_us_indicator_vintages",
        pl.DataFrame(
            {
                "indicator_code": [
                    "US_CPI_INDEX",
                    "US_CPI_INDEX",
                    "US_FED_BALANCE_SHEET",
                ],
                "series_id": ["CPIAUCSL", "CPIAUCSL", "WALCL"],
                "obs_date": [date(2026, 5, 1), date(2026, 5, 1), wed],
                "available_date": [mon, tue, mon],
                "realtime_start": [fri, mon, fri],
                "value": [315.1, None, 6_800_000.0],
                "is_pit_revised": [True, True, False],
                "frequency": ["monthly", "monthly", "weekly"],
                "unit": ["index", "index", "million_usd"],
            }
        ),
        partition_key="all",
    )
    # Weekly WALCL (obs=Wed, realtime_start=Fri, available_date=Mon) MUST NOT leak!
    assert service.query(
        "macro_us_indicator_vintages", clock=QueryClock.pre_open(thu)
    ).is_empty()
    assert service.query(
        "macro_us_indicator_vintages", clock=QueryClock.post_close(fri)
    ).is_empty()

    # At PRE_OPEN(Mon): initial CPI (315.1) and WALCL (released Fri) visible.
    mon_df = service.query(
        "macro_us_indicator_vintages", clock=QueryClock.pre_open(mon)
    )
    mon_map = {r["indicator_code"]: r["value"] for r in mon_df.to_dicts()}
    assert mon_map == {"US_CPI_INDEX": 315.1, "US_FED_BALANCE_SHEET": 6_800_000.0}

    # At PRE_OPEN(Tue): Mon null retraction suppresses CPI (no fallback to 315.1).
    tue_df = service.query(
        "macro_us_indicator_vintages", clock=QueryClock.pre_open(tue)
    )
    tue_map = {r["indicator_code"]: r["value"] for r in tue_df.to_dicts()}
    assert "US_CPI_INDEX" not in tue_map
    assert tue_map == {"US_FED_BALANCE_SHEET": 6_800_000.0}


@pytest.mark.pit
def test_pit_financial_date_range_coalesces_null_f_ann_date(tmp_path: Path) -> None:
    """start_date/end_date filter must not drop rows where first_ann_date is null."""
    _, writer, service = _build_env(tmp_path)
    fri = date(2026, 6, 5)
    mon = date(2026, 6, 8)
    writer.write_partition(
        "fin_metric_vintages",
        pl.DataFrame(
            {
                "instrument_id": [3],
                "period_end_date": [date(2026, 3, 31)],
                "first_ann_date": pl.Series([None], dtype=pl.Date),
                "ann_date": [fri],
                "available_date": [mon],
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
    df = service.query(
        "fin_metric_vintages",
        clock=QueryClock.pre_open(mon),
        start_date=date(2026, 6, 1),
        end_date=date(2026, 6, 10),
    )
    assert df["instrument_id"].to_list() == [3]

    # Exercise instrument_ids, empty dataset, and start/end date filters
    assert (
        service.query(
            "fin_metric_vintages",
            clock=QueryClock.pre_open(mon),
            instrument_ids=[3],
        ).height
        == 1
    )
    assert service.query(
        "fin_metric_vintages",
        clock=QueryClock.pre_open(mon),
        instrument_ids=[999],
    ).is_empty()
    assert service.query(
        "eq_bar_daily",
        clock=QueryClock.post_close(fri),
        start_date=date(2026, 6, 1),
        end_date=date(2026, 6, 10),
    ).is_empty()

    writer.write_partition(
        "ref_industry_intervals",
        pl.DataFrame(
            {
                "taxonomy": ["sw_pit"],
                "instrument_id": [1],
                "l1_code": ["801780.SI"],
                "raw_effective_from": [date(2026, 6, 1)],
                "effective_from": [date(2026, 6, 1)],
                "effective_to": [_OPEN_ENDED],
                "available_date": [date(2026, 6, 1)],
            }
        ),
        partition_key="all",
    )
    assert (
        service.query(
            "ref_industry_intervals",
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
        "ref_industry_intervals",
        clock=QueryClock.post_close(fri),
        instrument_ids=[huge_neg, huge_pos],
    ).is_empty()
    assert (
        service.query(
            "ref_industry_intervals",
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


@pytest.mark.pit
def test_pit_weekly_pledge_fetcher_to_query_holiday_and_horizon_bounds(
    tmp_path: Path,
) -> None:
    """Weekly pledge fetcher derives T+2 open-session lag across holidays & horizon."""
    reference, writer, service = _build_env(tmp_path)
    # Mark Monday 2026-06-15 as a holiday so Fri 2026-06-12 shifts to Wed 2026-06-17.
    reference.upsert_trading_calendar("SSE", [(date(2026, 6, 15), False)])
    reference.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=101,
                vendor_code="000001.SZ",
                ticker="000001",
                name="平安银行",
                asset_class="stock",
                exchange="SZSE",
                board="main",
            )
        ]
    )

    class _PledgeClient:
        def query(self, api_name: str, fields: str = "", **params: Any) -> pl.DataFrame:
            del fields
            if api_name != "pledge_stat":
                return pl.DataFrame()
            end_str = str(params["end_date"])
            ratio_pct = 5.0 if end_str == "20260605" else 8.0
            return pl.DataFrame(
                {
                    "ts_code": ["000001.SZ"],
                    "end_date": [end_str],
                    "pledge_count": [3],
                    "unrest_pledge": [100.0],
                    "rest_pledge": [0.0],
                    "pledge_ratio": [ratio_pct],
                    "total_share": [2000.0],
                }
            )

    fri_normal = date(2026, 6, 5)
    fri_holiday = date(2026, 6, 12)
    fetched = fetch_corp_equity_pledge_weekly_dates(
        client=cast(TushareClient, _PledgeClient()),
        reference_store=reference,
        trade_dates=(fri_normal, fri_holiday),
    )
    writer.write_partition("corp_equity_pledge_weekly", fetched, partition_key="2026")

    # 1. Normal week (Fri 2026-06-05 -> Tue 2026-06-09 PRE_OPEN).
    for forbidden in (
        QueryClock.post_close(fri_normal),
        QueryClock.pre_open(date(2026, 6, 8)),
        QueryClock.post_close(date(2026, 6, 8)),
    ):
        assert service.query("corp_equity_pledge_weekly", clock=forbidden).is_empty()
    tue_rows = service.query(
        "corp_equity_pledge_weekly",
        clock=QueryClock.pre_open(date(2026, 6, 9)),
    )
    assert tue_rows["trade_date"].to_list() == [fri_normal]
    assert tue_rows["pledge_ratio"].to_list() == pytest.approx([0.05])

    # 2. Monday-holiday week (Fri 2026-06-12 -> Mon 06-15 closed -> Wed 06-17 PRE_OPEN).
    for before_wed in (
        QueryClock.post_close(fri_holiday),
        QueryClock.pre_open(date(2026, 6, 15)),
        QueryClock.pre_open(date(2026, 6, 16)),
        QueryClock.post_close(date(2026, 6, 16)),
    ):
        visible = service.query("corp_equity_pledge_weekly", clock=before_wed)
        assert visible["trade_date"].to_list() == [fri_normal]
    wed_rows = service.query(
        "corp_equity_pledge_weekly",
        clock=QueryClock.pre_open(date(2026, 6, 17)),
    )
    assert sorted(wed_rows["trade_date"].to_list()) == [fri_normal, fri_holiday]

    # 3. Partial calendar horizon: calendar seeded only through closed Monday 06-22.
    # Fallback must still honor recorded holiday 06-22 instead of exposing on Tue 06-23.
    partial_ref = ReferenceStore(tmp_path / "partial_state")
    partial_ref.upsert_trading_calendar(
        "SSE",
        [
            (date(2026, 6, 19), True),
            (date(2026, 6, 20), False),
            (date(2026, 6, 21), False),
            (date(2026, 6, 22), False),
        ],
    )
    partial_ref.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=101,
                vendor_code="000001.SZ",
                ticker="000001",
                name="平安银行",
                asset_class="stock",
                exchange="SZSE",
                board="main",
            )
        ]
    )
    horizon_df = fetch_corp_equity_pledge_weekly_dates(
        client=cast(TushareClient, _PledgeClient()),
        reference_store=partial_ref,
        trade_dates=(date(2026, 6, 19),),
    )
    assert horizon_df["available_date"].to_list() == [date(2026, 6, 24)]

    # Sibling interval & event builders share the same single-authority fallback and
    # skip recorded holiday 06-22 (deriving Tue 06-23 instead of closed Mon 06-22).
    elig_df = build_margin_eligibility_intervals(
        pl.DataFrame(
            {
                "instrument_id": [101],
                "trade_date": [date(2026, 6, 19)],
                "is_margin_buy_eligible": [True],
            }
        ),
        reference_store=partial_ref,
    )
    assert elig_df["available_date"].to_list() == [date(2026, 6, 23)]
    ev_df = enrich_event_lifecycle_columns(
        "corp_repurchase_events",
        pl.DataFrame(
            {
                "instrument_id": [101],
                "ann_date": [date(2026, 6, 19)],
                "proc": ["预案"],
            }
        ),
        reference_store=partial_ref,
    )
    assert ev_df["available_date"].to_list() == [date(2026, 6, 23)]

    # 4. Pre-horizon dates (e.g. warmup years before min_open=06-19) and >20d unseeded
    # holes must fall back to weekdays instead of teleporting forward to min_open.
    assert next_trading_day_with_fallback(date(2026, 6, 5), partial_ref) == date(
        2026, 6, 8
    )
    assert offset_trading_days_with_fallback(date(2026, 6, 5), 2, partial_ref) == date(
        2026, 6, 9
    )
    gapped_ref = ReferenceStore(tmp_path / "gapped_state")
    gapped_ref.upsert_trading_calendar(
        "SSE",
        [(date(2026, 5, 4), True), (date(2026, 6, 19), True)],
    )
    assert next_trading_day_with_fallback(date(2026, 5, 4), gapped_ref) == date(
        2026, 5, 5
    )
    assert offset_trading_days_with_fallback(date(2026, 5, 4), 2, gapped_ref) == date(
        2026, 5, 6
    )

    # 5. Open-only calendar fixtures omitting interior closed holidays: Fri 06-12 &
    # Tue 06-16 open (Mon 06-15 omitted holiday, Wed 06-17 beyond right horizon) must
    # still derive T+2 = Wed 06-17 rather than collapsing to T+1 = Tue 06-16.
    open_only_ref = ReferenceStore(tmp_path / "open_only_state")
    open_only_ref.upsert_trading_calendar(
        "SSE",
        [(date(2026, 6, 12), True), (date(2026, 6, 16), True)],
    )
    open_only_ref.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=101,
                vendor_code="000001.SZ",
                ticker="000001",
                name="平安银行",
                asset_class="stock",
                exchange="SZSE",
                board="main",
            )
        ]
    )
    open_only_df = fetch_corp_equity_pledge_weekly_dates(
        client=cast(TushareClient, _PledgeClient()),
        reference_store=open_only_ref,
        trade_dates=(date(2026, 6, 12),),
    )
    assert open_only_df["available_date"].to_list() == [date(2026, 6, 17)]


@pytest.mark.pit
@pytest.mark.parametrize(("ann_day", "next_open"), [(5, 8), (12, 16)])
def test_share_unlock_source_units_survive_both_fetches_and_pit(
    tmp_path: Path, ann_day: int, next_open: int
) -> None:
    reference, writer, service = _build_env(tmp_path)
    reference.upsert_trading_calendar("SSE", [(date(2026, 6, 15), False)])
    reference.upsert_instruments(
        [
            InstrumentMasterRow(
                101, "000001.SZ", "000001", "平安银行", "stock", "SZSE", board="main"
            )
        ]
    )
    announcement = date(2026, 6, ann_day)
    unlock = date(2026, 6, 25)
    dataset = "corp_share_unlock_events"
    sample = pl.DataFrame(
        {
            "ts_code": ["000001.SZ"] * 3,
            "ann_date": [announcement.strftime("%Y%m%d")] * 3,
            "float_date": ["20260625"] * 3,
            "float_share": ["50", "0", None],
            "float_ratio": ["2.5", "0", None],
            "holder_name": ["A", "B", "C"],
            "share_type": ["首发"] * 3,
        }
    )

    class Source:
        def query(self, api_name: str, fields: str = "", **params: Any) -> pl.DataFrame:
            assert api_name == "share_float"
            assert "float_share" in fields
            return sample

    expected = [(50.0, 0.025), (0.0, 0.0), (None, None)]
    assert (
        normalize_share_float_frame(sample).select("float_share", "float_ratio").rows()
        == expected
    )
    for by_ann_date, target in [(False, unlock), (True, announcement)]:
        fetched = fetch_smart_share_float_range(
            client=cast(TushareClient, Source()),
            reference_store=reference,
            start_date=target,
            end_date=target,
            options=ShareFloatFetchOptions(by_ann_date=by_ann_date),
        )
        writer.write_partition(dataset, fetched, merge_existing=True)
        assert service.query(
            dataset, clock=QueryClock.post_close(date(2026, 6, next_open - 1))
        ).is_empty()
        visible = service.query(
            dataset, clock=QueryClock.pre_open(date(2026, 6, next_open))
        )
        assert (
            visible.sort("holder_name")
            .select("unlock_shares", "unlock_share_ratio")
            .rows()
            == expected
        )
    assert get_lake_field_contract(dataset, "unlock_shares").vendor_scale == 1
    assert get_lake_field_contract(dataset, "unlock_share_ratio").vendor_scale == 0.01

    original = sample
    for field in ("float_share", "float_ratio"):
        for invalid in ("oops", True, float("inf"), float("nan"), -1):
            sample = original.with_columns(pl.lit(invalid).alias(field))
            with pytest.raises(ValidationError, match=field):
                normalize_share_float_frame(sample)
            with pytest.raises(ValidationError, match=field):
                fetch_smart_share_float_range(
                    client=cast(TushareClient, Source()),
                    reference_store=reference,
                    start_date=unlock,
                    end_date=unlock,
                )
    sample = original.drop("float_share", "float_ratio")
    assert (
        normalize_share_float_frame(sample).select("float_share", "float_ratio").rows()
        == [(None, None)] * 3
    )
    missing = fetch_smart_share_float_range(
        client=cast(TushareClient, Source()),
        reference_store=reference,
        start_date=unlock,
        end_date=unlock,
    )
    assert (
        missing.select("unlock_shares", "unlock_share_ratio").rows()
        == [(None, None)] * 3
    )


@pytest.mark.pit
def test_same_open_unlock_revisions_agree_on_raw_active_and_aligned_reads(
    tmp_path: Path,
) -> None:
    reference, writer, service = _build_env(tmp_path)
    dataset = "corp_share_unlock_events"
    friday, saturday, monday = (date(2026, 6, d) for d in (5, 6, 8))
    rows = pl.DataFrame(
        {
            "instrument_id": [1, 1, 2, 2],
            "ann_date": [friday, saturday] * 2,
            "unlock_date": [date(2026, 6, 25)] * 4,
            "holder_name": ["甲"] * 4,
            "share_type": ["首发"] * 4,
            "is_cancelled": [True, False, False, True],
            "unlock_shares": [0.0, 50.0, 50.0, 0.0],
            "unlock_share_ratio": [0.0, 0.06, 0.06, 0.0],
        }
    )
    writer.write_partition(
        dataset,
        enrich_event_lifecycle_columns(dataset, rows, reference_store=reference),
    )
    clock = QueryClock.pre_open(monday)
    expected = [(1, saturday, 0.06)]
    for frame in (
        service.query(dataset, clock=clock),
        service.query_active_events(dataset, clock=clock),
    ):
        visible = active_unlock_versions(frame, as_of=monday)
        assert (
            visible.select("instrument_id", "ann_date", "unlock_share_ratio").rows()
            == expected
        )
    fresh = service.query_upcoming_unlocks(
        clock=clock,
        instrument_ids=[1, 2],
        available_since=monday,
        unlock_through=date(2026, 6, 25),
    )
    assert fresh.select(
        "instrument_id", "available_date", "unlock_share_ratio"
    ).rows() == [(1, monday, 0.06)]
    assert service.query_upcoming_unlocks(
        clock=QueryClock.post_close(saturday),
        instrument_ids=[1, 2],
        available_since=friday,
        unlock_through=date(2026, 6, 25),
    ).is_empty()
    aligned = service.query_aligned(
        dataset,
        spine=EvaluationSpine(
            frame=pl.DataFrame(
                {"instrument_id": [1, 2], "trade_date": [monday, monday]}
            ),
            decision_phase=ClockPhase.PRE_OPEN,
        ),
        clock=clock,
        event_window=EventWindowSpec(
            anchor_col="unlock_date",
            offset_start=0,
            offset_end=30,
            aggs=(("*", "any", "upcoming"),),
        ),
    )
    assert aligned.sort("instrument_id")["upcoming"].to_list() == [True, False]


@pytest.mark.pit
@pytest.mark.parametrize("by_ann_date", [True, False])
def test_unlock_missing_announcements_and_master_mapping_are_accounted_for(
    tmp_path: Path, *, by_ann_date: bool
) -> None:
    reference, writer, service = _build_env(tmp_path)
    reference.upsert_instruments(
        [
            InstrumentMasterRow(
                101, "000425.SZ", "000425", "A", "stock", "SZSE", board="main"
            )
        ]
    )
    catalog = LakeCatalogStore(tmp_path / "state")
    raw = pl.DataFrame(
        {
            "ts_code": ["000425.SZ"] * 4 + ["874885"],
            "ann_date": ["20260605", None, "bad", "20260605", "20260605"],
            "float_date": ["20260625"] * 3 + [None, "20260625"],
            "float_share": [2_372_385, 99, 88, 77, 66],
            "float_ratio": [4.9999, 1.0, 1.0, 1.0, 1.0],
            "holder_name": ["A", "B", "C", "D", "E"],
            "share_type": ["首发"] * 5,
        }
    )

    class Source:
        def query(self, api_name: str, fields: str = "", **params: Any) -> pl.DataFrame:
            assert api_name == "share_float"
            return raw

    target = date(2026, 6, 5 if by_ann_date else 25)
    rows = fetch_smart_share_float_range(
        client=cast(TushareClient, Source()),
        reference_store=reference,
        catalog_store=catalog,
        start_date=target,
        end_date=target,
        options=ShareFloatFetchOptions(by_ann_date=by_ann_date),
    )
    dataset = "corp_share_unlock_events"
    writer.write_partition(dataset, rows)
    assert service.query(
        dataset, clock=QueryClock.post_close(date(2026, 6, 5))
    ).is_empty()
    visible = service.query(dataset, clock=QueryClock.pre_open(date(2026, 6, 8)))
    assert visible["unlock_shares"].to_list() == [2_372_385.0]
    assert visible["unlock_share_ratio"].to_list() == pytest.approx([0.049999])
    anomalies = {
        a.rule_code: a.reason for a in catalog.list_dq_anomalies(dataset_key=dataset)
    }
    assert "874885" in anomalies["UNMAPPED_TS_CODE_DROPPED"]
    assert "ann_date=2" in anomalies["SHARE_FLOAT_INVALID_DATES"]
    assert "float_date=1" in anomalies["SHARE_FLOAT_INVALID_DATES"]
    raw = raw.tail(1)  # A whole supplemental day can miss the master.
    unmapped_day = fetch_smart_share_float_range(
        client=cast(TushareClient, Source()),
        reference_store=reference,
        start_date=target,
        end_date=target,
        options=ShareFloatFetchOptions(by_ann_date=by_ann_date),
    )
    assert unmapped_day.is_empty()
    assert pl.concat([unmapped_day, rows]).equals(rows)


@pytest.mark.pit
def test_denominator_review_preserves_original_unlock_conflicts(tmp_path: Path) -> None:
    reference, writer, service = _build_env(tmp_path)
    dataset = "corp_share_unlock_events"
    first, next_day, review, unlock = (date(2026, 6, n) for n in (4, 5, 9, 15))
    early, late = QueryClock.pre_open(review), QueryClock.post_close(review)
    # Valid across two announcements, >100% on one, genuinely incomplete
    # across two, and a corrected lot whose obsolete ratio must not count.
    rows = enrich_event_lifecycle_columns(
        dataset,
        pl.DataFrame(
            {
                "instrument_id": [1, 1, 2, 2, 3, 3, 4, 4, 4],
                "ann_date": [
                    first,
                    next_day,
                    first,
                    first,
                    first,
                    next_day,
                    first,
                    next_day,
                    first,
                ],
                "unlock_date": [unlock] * 9,
                "holder_name": ["甲", "乙"] * 3 + ["甲", "甲", "乙"],
                "share_type": ["首发"] * 9,
                "unlock_shares": [100.0, 200.0] * 3 + [900.0, 100.0, 200.0],
                "unlock_share_ratio": [
                    0.01,
                    0.02,
                    0.60,
                    0.41,
                    None,
                    0.02,
                    0.99,
                    0.01,
                    0.02,
                ],
            }
        ),
        reference_store=reference,
    )
    ids = [1, 2, 3, 4]
    holds = tuple(
        UnlockHold(
            instrument_id=i, unlock_date=unlock, effective=late, reason="denominator"
        )
        for i in ids
    )
    writer.write_partition(
        dataset, rows, options=LakeWriteOptions(unlock_review=UnlockReview(holds=holds))
    )
    for clock, ratio in ((early, 0.03), (late, None), (early, 0.03)):
        expected = [
            (1, 300.0, ratio),
            (2, None, None),
            (3, None, None),
            (4, 300.0, ratio),
        ]
        visible = service.query(dataset, clock=clock)
        if clock == late:
            assert visible["unlock_share_ratio"].null_count() == 9
        daily = aggregate_share_float_by_unlock_date(
            active_unlock_versions(visible, as_of=review)
        )
        upcoming = service.query_upcoming_unlocks(
            clock=clock,
            instrument_ids=ids,
            available_since=first,
            unlock_through=unlock,
        )
        for totals in (daily, upcoming):
            assert (
                totals.sort("instrument_id")
                .select("instrument_id", "unlock_shares", "unlock_share_ratio")
                .rows()
                == expected
            )


@pytest.mark.pit
def test_unlock_review_preserves_prior_clock_and_survives_refresh(
    tmp_path: Path,
) -> None:
    reference, writer, service = _build_env(tmp_path)
    dataset = "corp_share_unlock_events"
    announcement, review, first, second = (date(2026, 6, n) for n in (5, 9, 15, 16))
    rows = enrich_event_lifecycle_columns(
        dataset,
        pl.DataFrame(
            {
                "instrument_id": [1, 1, 2, 3],
                "ann_date": [announcement] * 4,
                "unlock_date": [first, second, first, first],
                "holder_name": ["甲"] * 4,
                "share_type": ["首发"] * 4,
                "unlock_shares": [500.0, 200.0, 120.0, 0.0],
                "unlock_share_ratio": [0.05, 0.02, 0.06, 0.0],
            }
        ),
        reference_store=reference,
    )
    writer.write_partition(dataset, rows)
    early = QueryClock.pre_open(review)
    late = QueryClock.post_close(review)
    cols = ["instrument_id", "unlock_date", "unlock_shares", "unlock_share_ratio"]
    raw = [
        (1, first, 500.0, 0.05),
        (1, second, 200.0, 0.02),
        (2, first, 120.0, 0.06),
        (3, first, 0.0, 0.0),
    ]
    limited = [(1, first, None, None), raw[1], (2, first, 120.0, None), raw[3]]
    assert sorted(service.query(dataset, clock=late, columns=cols).rows()) == raw
    next_open = QueryClock.pre_open(date(2026, 6, 10))
    restriction = UnlockReview(
        holds=(
            UnlockHold(
                instrument_id=1, unlock_date=first, effective=late, reason="quantity"
            ),
            UnlockHold(
                instrument_id=2, unlock_date=first, effective=late, reason="denominator"
            ),
            UnlockHold(
                instrument_id=1,
                unlock_date=second,
                effective=next_open,
                reason="quantity",
            ),
        )
    )
    writer.write_partition(
        dataset, rows, options=LakeWriteOptions(unlock_review=restriction)
    )
    delayed = [limited[0], (1, second, None, None), *limited[2:]]
    for clock, expected in [
        (late, limited),
        (early, raw),
        (next_open, delayed),
        (late, limited),
    ]:
        assert (
            sorted(service.query(dataset, clock=clock, columns=cols).rows()) == expected
        )
        assert (
            sorted(
                service.query_active_events(dataset, clock=clock, columns=cols).rows()
            )
            == expected
        )
    # A later query includes decisions from both sides of each review boundary.
    for phase, expected in [
        (ClockPhase.PRE_OPEN, [1, 1, 0]),
        (ClockPhase.POST_CLOSE, [1, 0, 0]),
    ]:
        history = service.query_aligned(
            dataset,
            spine=EvaluationSpine(
                frame=pl.DataFrame(
                    {
                        "instrument_id": [1] * 3,
                        "trade_date": [date(2026, 6, n) for n in [8, 9, 10]],
                    }
                ),
                decision_phase=phase,
            ),
            clock=QueryClock.post_close(date(2026, 6, 10)),
            event_window=EventWindowSpec(
                anchor_col="unlock_date",
                offset_start=0,
                offset_end=30,
                filter_expr=pl.col("unlock_share_ratio") >= 0.05,
                aggs=(("*", "count", "large"),),
            ),
        )
        assert history["large"].to_list() == expected
    # A hold never removes a visible event, even with consecutive decisions.
    counts = service.query_aligned(
        dataset,
        spine=EvaluationSpine(
            frame=pl.DataFrame(
                {
                    "instrument_id": [1, 1, 1, 2, 2, 3],
                    "trade_date": [date(2026, 6, n) for n in (8, 9, 10, 8, 9, 9)],
                }
            ),
            decision_phase=ClockPhase.POST_CLOSE,
        ),
        clock=QueryClock.post_close(date(2026, 6, 10)),
        event_window=EventWindowSpec(
            anchor_col="unlock_date",
            offset_start=0,
            offset_end=30,
            aggs=(("*", "count", "events"), ("unlock_shares", "sum", "shares")),
        ),
    )
    assert counts["events"].to_list() == [2, 2, 2, 1, 1, 1]
    assert counts["shares"].to_list() == [700.0, 200.0, None, 120.0, 120.0, 0.0]
    with pytest.raises(ValueError, match="full unlock partition"):
        writer.write_partition(
            dataset,
            rows,
            merge_existing=True,
            options=LakeWriteOptions(unlock_review=UnlockReview(holds=())),
        )
    update = rows.filter(pl.col("instrument_id") == 2).with_columns(
        pl.lit(130.0).alias("unlock_shares")
    )
    writer.write_partition(dataset, update, merge_existing=True)
    upcoming = service.query_upcoming_unlocks(
        clock=late,
        instrument_ids=[1, 2, 3],
        available_since=announcement,
        unlock_through=second,
    )
    assert sorted(upcoming.select(cols).rows()) == [
        limited[0],
        raw[1],
        (2, first, 130.0, None),
        raw[3],
    ]


@pytest.mark.pit
@pytest.mark.parametrize(
    "payload", ["", "{}", '{"holds":[{"reason":"unknown"}]}', '{"holds":[],"holds":[]}']
)
def test_unlock_review_rejects_invalid_receipts(payload: str) -> None:
    with pytest.raises(LakeAlignmentContractError, match="复核记录无效"):
        UnlockReview.decode(payload)
