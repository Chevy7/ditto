"""PIT & exact nav_as_of_date binding tests for ETF rotation metrics."""

from __future__ import annotations

from datetime import date, timedelta

import polars as pl
import pytest
from ditto_features.market_context.etf_rotation import (
    compute_etf_rotation_item_metrics,
    etf_ranking_bars,
    etf_ranking_candidates,
    latest_visible_etf_nav,
    resolve_lagged_etf_premium,
)
from ditto_kernel.query_clock import QueryClock
from ditto_kernel.reference import InstrumentMasterRow


def _etf_meta(*, nav_lag_days: int = 0) -> InstrumentMasterRow:
    return InstrumentMasterRow(
        instrument_id=510300,
        vendor_code="510300.SH",
        ticker="510300",
        name="沪深300ETF",
        asset_class="etf",
        exchange="SSE",
        board="MAIN",
        etf_category="broad_index",
        settlement_cycle=1,
        price_limit_rate=0.10,
        nav_lag_days=nav_lag_days,
    )


def _seed_bars_and_nav() -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    days = [date(2026, 12, 14) + timedelta(days=i) for i in (0, 1, 2, 3, 4, 7, 8)]
    assert days[-1] == date(2026, 12, 22)
    bars: list[dict[str, object]] = []
    navs: list[dict[str, object]] = []
    for idx, d in enumerate(days):
        close = round(4.00 + idx * 0.02, 4)
        pre_close = round(4.00 + max(0, idx - 1) * 0.02, 4)
        bars.append(
            {
                "instrument_id": 510300,
                "ticker": "510300.SH",
                "trade_date": d,
                "close": close,
                "pre_close": pre_close,
                "amount": 1e9,
                "adj_factor": 1.0,
                "adj_status": "OK",
            }
        )
        navs.append(
            {
                "instrument_id": 510300,
                "trade_date": d,
                "available_date": d,
                "unit_nav": round(3.98 + idx * 0.02, 4),
                "fund_shares": 1e9 + idx * 1e6,
                "share_available_date": d,
            }
        )
    return bars, navs


@pytest.mark.unit
@pytest.mark.pit
def test_etf_rotation_pre_open_excludes_future_nav_and_shares() -> None:
    """PRE_OPEN(12-23) excludes 12-23 NAV/share rows; POST_CLOSE(12-23) includes."""
    bars, navs = _seed_bars_and_nav()
    bars_with_23 = [
        *bars,
        {
            "instrument_id": 510300,
            "ticker": "510300.SH",
            "trade_date": date(2026, 12, 23),
            "close": 4.30,
            "pre_close": 4.12,
            "amount": 2e9,
            "adj_factor": 1.0,
            "adj_status": "OK",
        },
    ]
    navs_with_23 = [
        *navs,
        {
            "instrument_id": 510300,
            "trade_date": date(2026, 12, 23),
            "available_date": date(2026, 12, 23),
            "unit_nav": 4.25,
            "fund_shares": 1.506e9,  # +5e8 massive creation
            "share_available_date": date(2026, 12, 23),
        },
    ]

    meta = _etf_meta(nav_lag_days=0)
    base_pre = compute_etf_rotation_item_metrics(
        instrument_id=510300,
        meta=meta,
        history=bars,
        nav_history=navs,
        clock=QueryClock.pre_open(date(2026, 12, 23)),
    )
    with_23_pre = compute_etf_rotation_item_metrics(
        instrument_id=510300,
        meta=meta,
        history=bars_with_23,
        nav_history=navs_with_23,
        clock=QueryClock.pre_open(date(2026, 12, 23)),
    )

    assert with_23_pre == base_pre
    assert with_23_pre.trade_date == date(2026, 12, 22)
    assert with_23_pre.nav_as_of_date == date(2026, 12, 22)
    assert with_23_pre.share_change_5d == pytest.approx(5e6)
    expected_flow_22 = sum(1e6 * (3.98 + idx * 0.02) for idx in range(2, 7))
    assert with_23_pre.net_flow_5d_cny == pytest.approx(expected_flow_22)
    assert with_23_pre.nav_premium_rate == pytest.approx((4.12 - 4.10) / 4.10)

    # Also test same-day 12-23 row when available_date is omitted or 12-24.
    navs_omitted_avail = [
        *navs,
        {
            "instrument_id": 510300,
            "trade_date": date(2026, 12, 23),
            "unit_nav": 9.99,
            "fund_shares": 9.99e9,
        },
    ]
    assert (
        compute_etf_rotation_item_metrics(
            instrument_id=510300,
            meta=meta,
            history=bars_with_23,
            nav_history=navs_omitted_avail,
            clock=QueryClock.pre_open(date(2026, 12, 23)),
        )
        == base_pre
    )

    # Adjacent boundary: advancing the EXACT same inputs to POST_CLOSE(2026-12-23).
    post_23 = compute_etf_rotation_item_metrics(
        instrument_id=510300,
        meta=meta,
        history=bars_with_23,
        nav_history=navs_with_23,
        clock=QueryClock.post_close(date(2026, 12, 23)),
    )
    assert post_23.trade_date == date(2026, 12, 23)
    assert post_23.nav_as_of_date == date(2026, 12, 23)
    assert post_23.share_change_5d == pytest.approx(4e6 + 5e8)
    expected_flow_23 = (
        sum(1e6 * (3.98 + idx * 0.02) for idx in range(3, 7)) + 5e8 * 4.25
    )
    assert post_23.net_flow_5d_cny == pytest.approx(expected_flow_23)
    assert post_23.nav_premium_rate == pytest.approx((4.30 - 4.25) / 4.25)


@pytest.mark.unit
@pytest.mark.pit
def test_etf_rotation_binds_same_day_unit_nav_and_latest_revision() -> None:
    """nav_lag_days==0 binds unit_nav by nav_as_of_date, never blind nav_history[-1]."""
    bars, navs = _seed_bars_and_nav()
    # Inject same-day revision for 12-22, a trailing share-only row (unit_nav=None),
    # and an older out-of-order row at the tail.
    navs_messy = [
        *navs,
        {
            "instrument_id": 510300,
            "trade_date": date(2026, 12, 22),
            "available_date": date(2026, 12, 22),
            "unit_nav": 4.20,
            "fund_shares": 1.008e9,
            "share_available_date": date(2026, 12, 22),
        },
        {
            "instrument_id": 510300,
            "trade_date": date(2026, 12, 22),
            "available_date": date(2026, 12, 22),
            "unit_nav": None,
            "fund_shares": 1.009e9,
            "share_available_date": date(2026, 12, 22),
        },
        {
            "instrument_id": 510300,
            "trade_date": date(2026, 12, 20),
            "available_date": date(2026, 12, 20),
            "unit_nav": 1.20,
            "fund_shares": 0.99e9,
            "share_available_date": date(2026, 12, 20),
        },
    ]

    clock = QueryClock.post_close(date(2026, 12, 22))
    assert latest_visible_etf_nav(navs_messy, clock=clock) == (date(2026, 12, 22), 4.20)
    nav_as_of, lagged = resolve_lagged_etf_premium(
        navs_messy,
        latest_close=4.12,
        latest_trade_date=date(2026, 12, 22),
        existing_lagged_premium=None,
        clock=clock,
    )
    assert nav_as_of == date(2026, 12, 22)
    assert lagged is None

    metrics = compute_etf_rotation_item_metrics(
        instrument_id=510300,
        meta=_etf_meta(nav_lag_days=0),
        history=bars,
        nav_history=navs_messy,
        clock=clock,
    )
    assert metrics.nav_as_of_date == date(2026, 12, 22)
    assert metrics.nav_premium_rate == pytest.approx((4.12 - 4.20) / 4.20)


@pytest.mark.unit
@pytest.mark.pit
def test_etf_rotation_future_sentinel_and_delayed_share_available_date_invariant() -> (
    None
):
    """Future NAV/share rows & delayed share_available_date never perturb output."""
    bars, navs = _seed_bars_and_nav()
    clock = QueryClock.post_close(date(2026, 12, 22))
    meta = _etf_meta(nav_lag_days=0)

    baseline = compute_etf_rotation_item_metrics(
        instrument_id=510300,
        meta=meta,
        history=bars,
        nav_history=navs,
        clock=clock,
    )

    mutated_navs = [dict(r) for r in navs]
    mutated_navs[-1]["fund_shares"] = 9.99e11
    mutated_navs[-1]["share_available_date"] = date(2026, 12, 23)
    mutated_navs.append(
        {
            "instrument_id": 510300,
            "trade_date": date(2026, 12, 24),
            "available_date": date(2026, 12, 24),
            "unit_nav": 999.0,
            "fund_shares": 9.99e11,
            "share_available_date": date(2026, 12, 24),
        }
    )

    # Compare against baseline where last row has no share (delayed until 12-23).
    no_last_share = [dict(r) for r in navs]
    no_last_share[-1]["fund_shares"] = None
    expected_without_delayed = compute_etf_rotation_item_metrics(
        instrument_id=510300,
        meta=meta,
        history=bars,
        nav_history=no_last_share,
        clock=clock,
    )
    actual_with_delayed_and_future = compute_etf_rotation_item_metrics(
        instrument_id=510300,
        meta=meta,
        history=bars,
        nav_history=mutated_navs,
        clock=clock,
    )
    assert actual_with_delayed_and_future == expected_without_delayed
    assert actual_with_delayed_and_future.net_flow_5d_cny != baseline.net_flow_5d_cny
    assert actual_with_delayed_and_future.nav_as_of_date == date(2026, 12, 22)
    assert actual_with_delayed_and_future.nav_premium_rate == baseline.nav_premium_rate


@pytest.mark.unit
@pytest.mark.pit
def test_etf_rotation_out_of_order_vintages_select_latest_available_date() -> None:
    """Out-of-order vintages for one trade_date select the latest available_date."""
    bars, navs = _seed_bars_and_nav()
    navs_without_last = navs[:-1]
    out_of_order_vintages = [
        *navs_without_last,
        {
            "instrument_id": 510300,
            "trade_date": date(2026, 12, 22),
            "available_date": date(2026, 12, 24),
            "unit_nav": 4.25,
            "fund_shares": 1.02e9,
            "share_available_date": date(2026, 12, 24),
        },
        {
            "instrument_id": 510300,
            "trade_date": date(2026, 12, 22),
            "available_date": date(2026, 12, 23),
            "unit_nav": 4.10,
            "fund_shares": 1.00e9,
            "share_available_date": date(2026, 12, 23),
        },
    ]

    clock_23 = QueryClock.post_close(date(2026, 12, 23))
    assert latest_visible_etf_nav(out_of_order_vintages, clock=clock_23) == (
        date(2026, 12, 22),
        4.10,
    )
    clock = QueryClock.post_close(date(2026, 12, 24))
    assert latest_visible_etf_nav(out_of_order_vintages, clock=clock) == (
        date(2026, 12, 22),
        4.25,
    )
    metrics = compute_etf_rotation_item_metrics(
        instrument_id=510300,
        meta=_etf_meta(nav_lag_days=0),
        history=bars,
        nav_history=out_of_order_vintages,
        clock=clock,
    )
    assert metrics.nav_as_of_date == date(2026, 12, 22)
    assert metrics.nav_premium_rate == pytest.approx((4.12 - 4.25) / 4.25)
    # 5-day delta ends with 1.02e9 - 1.005e9 (+1.5e7) replacing 1.006e9 - 1.005e9
    assert metrics.share_change_5d == pytest.approx(4e6 + 1.5e7)


@pytest.mark.unit
@pytest.mark.pit
def test_etf_rotation_without_clock_keeps_all_rows_and_skips_share_only_tail() -> None:
    """clock=None keeps all NAV/share rows; share-only tail rows skip unit_nav."""
    bars, navs = _seed_bars_and_nav()
    navs_with_share_tail = [
        *navs,
        {
            "instrument_id": 510300,
            "trade_date": date(2026, 12, 23),
            "available_date": date(2026, 12, 23),
            "unit_nav": None,
            "fund_shares": 1.011e9,
            "share_available_date": date(2026, 12, 25),
        },
    ]

    metrics = compute_etf_rotation_item_metrics(
        instrument_id=510300,
        meta=_etf_meta(nav_lag_days=0),
        history=bars,
        nav_history=navs_with_share_tail,
        clock=None,
    )
    assert metrics.trade_date == date(2026, 12, 22)
    assert metrics.nav_as_of_date == date(2026, 12, 22)
    assert metrics.nav_premium_rate == pytest.approx((4.12 - 4.10) / 4.10)
    # 5-day delta spans the trailing 12-23 share-only row (1.011e9 - 1.002e9).
    assert metrics.share_change_5d == pytest.approx(9e6)


@pytest.mark.unit
@pytest.mark.pit
def test_etf_rotation_handles_dateless_and_mixed_nav_rows() -> None:
    """Dateless NAV rows work alone and are ignored when dated rows are present."""
    bars, navs = _seed_bars_and_nav()
    clock = QueryClock.post_close(date(2026, 12, 22))
    meta = _etf_meta(nav_lag_days=0)

    dateless_navs = [
        {"fund_shares": 1e9 + idx * 1e6, "unit_nav": 4.00} for idx in range(6)
    ]
    dateless_metrics = compute_etf_rotation_item_metrics(
        instrument_id=510300,
        meta=meta,
        history=bars,
        nav_history=dateless_navs,
        clock=clock,
    )
    assert dateless_metrics.nav_as_of_date is None
    assert dateless_metrics.share_change_5d == pytest.approx(5e6)
    assert dateless_metrics.net_flow_5d_cny == pytest.approx(2e7)

    baseline = compute_etf_rotation_item_metrics(
        instrument_id=510300,
        meta=meta,
        history=bars,
        nav_history=navs,
        clock=clock,
    )
    mixed_navs = [
        {"fund_shares": 9.99e11, "unit_nav": 999.0},
        *navs,
    ]
    mixed_metrics = compute_etf_rotation_item_metrics(
        instrument_id=510300,
        meta=meta,
        history=bars,
        nav_history=mixed_navs,
        clock=clock,
    )
    assert mixed_metrics == baseline


@pytest.mark.unit
def test_etf_ranking_bars_bound_work_without_losing_price_basis_or_quarantine() -> None:
    # All four histories have the same recent trend. An early jump, or an
    # adjusted series followed by 21 raw prices, must still suppress it.
    bars = pl.DataFrame(
        [
            {
                "instrument_id": iid,
                "trade_date": date(2026, 1, 1) + timedelta(days=k),
                "close": float(k + 1) if k != 25 else None,
                "adj_factor": 1.0 if iid == 1 or (iid == 2 and k == 0) else None,
                "adj_status": "SUSPECT_JUMP" if iid == 3 and k == 0 else "OK",
            }
            for k in reversed(range(42))
            for iid in (1, 2, 3, 4)
        ],
        infer_schema_length=None,
    )
    ranking = etf_ranking_bars(bars)
    for iid in (1, 2, 3, 4):
        part = ranking.filter(pl.col("instrument_id") == iid)
        assert part.height <= 24
        metrics = compute_etf_rotation_item_metrics(
            instrument_id=iid, meta=None, history=part.to_dicts()
        )
        assert metrics.trade_date == date(2026, 2, 11)
        if iid in (1, 4):
            assert metrics.return_20d == pytest.approx(42 / 21 - 1)
            assert metrics.slope_r2_20d is not None
        else:
            assert metrics.return_20d is metrics.slope_r2_20d is None
    # A missing latest close cannot quietly promote yesterday's quote.
    stale = bars.filter(pl.col("instrument_id") == 1).with_columns(
        pl.when(pl.col("trade_date") != date(2026, 2, 11)).then(pl.col("close"))
    )
    quote = etf_ranking_bars(stale).select("trade_date", "close").row(-1)
    assert quote == (date(2026, 2, 11), None)
    assert etf_ranking_bars(bars.clear()).equals(bars.clear())


@pytest.mark.unit
@pytest.mark.pit
def test_etf_shortlist_counts_every_current_quote_and_keeps_all_cutoff_ties() -> None:
    day = date(2026, 3, 31)
    bars = pl.DataFrame(
        [
            {
                "instrument_id": iid,
                "trade_date": day - timedelta(days=lag),
                "close": None
                if (iid, lag) in {(6, 0), (3, 10)}
                else (float(200 if iid == 1 else 150) if lag == 0 else 100.0),
                "adj_factor": (
                    0.5
                    if iid == 2 and lag == 0
                    else 1.0
                    if iid == 2 or (iid == 4 and lag == 28)
                    else None
                ),
                "adj_status": "SUSPECT_JUMP" if (iid, lag) == (5, 28) else "OK",
            }
            for iid in range(1, 9)
            for lag in range(29)
            if (iid, lag) != (7, 0)
        ],
        infer_schema_length=None,
    )
    ranked = etf_ranking_bars(bars)
    # 1 returns +100%, 3 and 8 tie at +50%, 2 is adjusted to -25%.
    # 4 and 5 have current quotes but an unusable trend. 6 and 7 lack quotes.
    assert etf_ranking_candidates(ranked, day, limit=2) == (6, {1, 3, 8})
    assert etf_ranking_candidates(ranked, day, limit=4) == (6, {1, 2, 3, 8})
    # M02: 4 and 5 lack a valid 20D trend (`adj_factor` gap / `SUSPECT_JUMP`), so they
    # still count in `current_quote_count` (6) but never enter the 20D shortlist.
    assert etf_ranking_candidates(ranked, day, limit=5) == (6, {1, 2, 3, 8})
    assert etf_ranking_candidates(ranked, day + timedelta(days=1), limit=2) == (
        0,
        set(),
    )
