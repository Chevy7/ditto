"""
6-case temporal topology PIT regression matrix & contract suite for AlignedLakeReader.

Covers local-221 G5B-1/G5B-2 Testing Decisions Seam 1:
1. Friday vs Saturday announcement drift (first_trading_day_strictly_after -> Monday).
2. Prior-period restatement non-regression & semi-annual IPO calendar-quarter lag gaps.
3. April Q1-before-FY dual anchor (q0, q0_ttm) preventing 2-week TTM Null gaps.
4. Margin removal Left Equi-Join preventing zombie balance forward-fill.
5. Event revision/cancellation (repurchase sessionization, earnings forecast upward
   revision), future known unlock_date window, and query_active_events right-clamping.
6. Cross-phase PRE_OPEN spine anti-intraday-peek & ClockBoundError boundary guards.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import polars as pl
import pytest
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.lake.cache import LakeHotCache
from ditto_data.lake.corporate_events import (
    enrich_event_lifecycle_columns,
    sessionize_repurchase_events,
)
from ditto_data.lake.dividends import resolve_implemented_dividends
from ditto_data.lake.financial_ttm import build_financial_ttm
from ditto_data.lake.layout import (
    LAKE_PARQUET_DATA_PAGE_SIZE,
    LAKE_PARQUET_STATISTICS,
)
from ditto_data.lake.protocols import AlignedLakeReader, RawLakeReader
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.reference.store import ReferenceStore
from ditto_kernel.lake_alignment import (
    ClockBoundError,
    EvaluationSpine,
    EventWindowSpec,
    LakeAlignmentContractError,
    VintageAlignSpec,
)
from ditto_kernel.query_clock import ClockPhase, QueryClock

_OPEN_ENDED = date(9999, 12, 31)


def _seed_calendar(store: ReferenceStore, start: date, end: date) -> None:
    days: list[tuple[date, bool]] = []
    cur = start
    while cur <= end:
        days.append((cur, cur.weekday() < 5))
        cur += timedelta(days=1)
    store.upsert_trading_calendar("SSE", days)


def _make_env(
    tmp_path: Path,
    *,
    cal_start: date = date(2024, 1, 1),
    cal_end: date = date(2026, 12, 31),
) -> tuple[ReferenceStore, LakeCatalogStore, LakePartitionWriter, LakeQueryService]:
    state_root = tmp_path / "state"
    lake_root = tmp_path / "lake"
    ref_store = ReferenceStore(state_root)
    cat_store = LakeCatalogStore(state_root)
    _seed_calendar(ref_store, cal_start, cal_end)
    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=cat_store)
    reader = LakePartitionReader(lake_root=lake_root)
    cache = LakeHotCache(reader=reader, catalog_store=cat_store)
    qsvc = LakeQueryService(cache=cache, reference_store=ref_store)
    return ref_store, cat_store, writer, qsvc


def _raw_stmt_row(
    *,
    iid: int,
    period_end: date,
    ann: date,
    revenue: float,
    net_profit: float,
    equity: float = 500.0,
    assets: float = 1000.0,
    update_flag: int = 0,
    available_date: date | None = None,
) -> dict[str, object]:
    row: dict[str, object] = {
        "instrument_id": iid,
        "period_end_date": period_end,
        "first_ann_date": ann,
        "ann_date": ann,
        "statement_type": "income",
        "report_type": 1,
        "update_flag": update_flag,
        "total_revenue": revenue,
        "operating_profit": net_profit * 1.5,
        "net_profit_parent": net_profit,
        "parent_equity": equity,
        "total_assets": assets,
        "total_liabilities": assets - equity,
        "operating_cash_flow": net_profit * 1.1,
        "basic_eps": net_profit / 100.0,
        "total_shares": 100.0,
    }
    if available_date is not None:
        row["available_date"] = available_date
    return row


def _attach_stmt_available_date(
    frame: pl.DataFrame, ref_store: ReferenceStore
) -> pl.DataFrame:
    anns = frame.get_column("ann_date").to_list()
    avails = [
        ref_store.first_trading_day_strictly_after(d, exchange="SSE") for d in anns
    ]
    return frame.with_columns(pl.Series("available_date", avails, dtype=pl.Date))


@pytest.mark.pit
def test_case1_friday_and_saturday_announcements_collapse_to_monday(
    tmp_path: Path,
) -> None:
    """Case #1: Fri & Sat financial announcements both unlock at PRE_OPEN(Mon)."""
    ref_store, cat_store, writer, qsvc = _make_env(tmp_path)
    fri = date(2026, 6, 5)
    sat = date(2026, 6, 6)
    mon = date(2026, 6, 8)

    raw = pl.DataFrame(
        [
            _raw_stmt_row(
                iid=1,
                period_end=date(2026, 3, 31),
                ann=fri,
                revenue=100.0,
                net_profit=10.0,
            ),
            _raw_stmt_row(
                iid=2,
                period_end=date(2026, 3, 31),
                ann=sat,
                revenue=200.0,
                net_profit=20.0,
            ),
        ]
    )
    ttm = build_financial_ttm(
        raw, reference_store=ref_store, catalog_store=cat_store
    ).frame
    assert ttm["available_date"].to_list() == [mon, mon]

    writer.write_partition("fin_metric_vintages", ttm, partition_key="all")

    # POST_CLOSE(Fri): neither Friday nor Saturday filing is visible!
    fri_spine = EvaluationSpine(
        frame=pl.DataFrame({"instrument_id": [1, 2], "trade_date": [fri, fri]}),
        decision_phase=ClockPhase.POST_CLOSE,
    )
    fri_out = qsvc.query_aligned(
        "fin_metric_vintages",
        spine=fri_spine,
        clock=QueryClock.post_close(fri),
        columns=("revenue_q",),
        vintage_spec=VintageAlignSpec(),
    )
    assert fri_out.height == 2
    assert fri_out["revenue_q"].to_list() == [None, None]

    # PRE_OPEN(Mon): both Friday and Saturday filings become visible!
    mon_spine = EvaluationSpine(
        frame=pl.DataFrame({"instrument_id": [1, 2], "trade_date": [mon, mon]}),
        decision_phase=ClockPhase.PRE_OPEN,
    )
    mon_out = qsvc.query_aligned(
        "fin_metric_vintages",
        spine=mon_spine,
        clock=QueryClock.pre_open(mon),
        columns=("revenue_q",),
        vintage_spec=VintageAlignSpec(),
    )
    assert mon_out.height == 2
    assert mon_out["revenue_q"].to_list() == pytest.approx([100.0, 200.0])


@pytest.mark.pit
def test_case2_restatement_non_regression_and_semiannual_calendar_lags(
    tmp_path: Path,
) -> None:
    """Case #2: old restatement preserves q0; semi-annual gaps stay Null in _fq1."""
    ref_store, cat_store, writer, qsvc = _make_env(tmp_path)

    # Stock 1: 2024Q4..2026Q1 normal disclosures, then:
    # - 2026-05-11 restates 2024Q4 (old period: q0 MUST stay 2026-03-31!)
    # - 2026-05-18 restates 2025Q1 (refreshes 2026Q1 YoY & TTM!)
    stock1_raw = [
        _raw_stmt_row(
            iid=1,
            period_end=date(2024, 12, 31),
            ann=date(2025, 3, 20),
            revenue=400.0,
            net_profit=40.0,
        ),
        _raw_stmt_row(
            iid=1,
            period_end=date(2025, 3, 31),
            ann=date(2025, 4, 20),
            revenue=100.0,
            net_profit=10.0,
        ),
        _raw_stmt_row(
            iid=1,
            period_end=date(2025, 6, 30),
            ann=date(2025, 8, 20),
            revenue=210.0,
            net_profit=22.0,
        ),
        _raw_stmt_row(
            iid=1,
            period_end=date(2025, 9, 30),
            ann=date(2025, 10, 20),
            revenue=330.0,
            net_profit=34.0,
        ),
        _raw_stmt_row(
            iid=1,
            period_end=date(2025, 12, 31),
            ann=date(2026, 3, 25),
            revenue=460.0,
            net_profit=48.0,
        ),
        _raw_stmt_row(
            iid=1,
            period_end=date(2026, 3, 31),
            ann=date(2026, 4, 24),
            revenue=120.0,
            net_profit=14.0,
        ),
        # Old restatement of 2024Q4 announced on 2026-05-11 (avail 2026-05-12)
        _raw_stmt_row(
            iid=1,
            period_end=date(2024, 12, 31),
            ann=date(2026, 5, 11),
            revenue=390.0,
            net_profit=38.0,
            update_flag=1,
        ),
        # Prior-year Q1 restatement (2025Q1 rev 100 -> 80) on 2026-05-18 (avail May 19)
        _raw_stmt_row(
            iid=1,
            period_end=date(2025, 3, 31),
            ann=date(2026, 5, 18),
            revenue=80.0,
            net_profit=8.0,
            update_flag=1,
        ),
    ]
    # Stock 2: semi-annual IPO history (ONLY 06-30 and 12-31, missing Q1/Q3!)
    stock2_raw = [
        _raw_stmt_row(
            iid=2,
            period_end=date(2024, 12, 31),
            ann=date(2025, 3, 20),
            revenue=500.0,
            net_profit=50.0,
        ),
        _raw_stmt_row(
            iid=2,
            period_end=date(2025, 6, 30),
            ann=date(2025, 8, 20),
            revenue=260.0,
            net_profit=26.0,
        ),
        _raw_stmt_row(
            iid=2,
            period_end=date(2025, 12, 31),
            ann=date(2026, 3, 25),
            revenue=600.0,
            net_profit=60.0,
        ),
    ]
    raw_df = pl.DataFrame(stock1_raw + stock2_raw)
    ttm = build_financial_ttm(
        raw_df, reference_store=ref_store, catalog_store=cat_store
    ).frame
    writer.write_partition("fin_metric_vintages", ttm, partition_key="all")
    writer.write_yearly_frame(
        "fin_statement_vintages", _attach_stmt_available_date(raw_df, ref_store)
    )

    # Stock 1 checks on fin_metric_vintages across May 12 & May 19 restatements
    d_old_restate = date(2026, 5, 12)
    d_yoy_restate = date(2026, 5, 19)
    spine1 = EvaluationSpine(
        frame=pl.DataFrame(
            {"instrument_id": [1, 1], "trade_date": [d_old_restate, d_yoy_restate]}
        ),
        decision_phase=ClockPhase.POST_CLOSE,
    )
    out1 = qsvc.query_aligned(
        "fin_metric_vintages",
        spine=spine1,
        clock=QueryClock.post_close(d_yoy_restate),
        columns=("revenue_q", "revenue_ttm", "revenue_yoy_q", "_anchor_period_end"),
        vintage_spec=VintageAlignSpec(fiscal_lags=(0, 4)),
    )
    rows1 = out1.to_dicts()
    # On May 12: q0 MUST NOT regress to 2024-12-31!
    assert rows1[0]["_anchor_period_end"] == date(2026, 3, 31)
    assert rows1[0]["revenue_q"] == pytest.approx(120.0)
    assert rows1[0]["revenue_ttm"] == pytest.approx(120.0 + 460.0 - 100.0)
    assert rows1[0]["revenue_yoy_q"] == pytest.approx((120.0 - 100.0) / 100.0)
    assert rows1[0]["revenue_q_fq4"] == pytest.approx(100.0)
    # On May 19: restating 2025Q1 (100 -> 80) refreshes 2026Q1 YoY & TTM and _fq4!
    assert rows1[1]["_anchor_period_end"] == date(2026, 3, 31)
    assert rows1[1]["revenue_ttm"] == pytest.approx(120.0 + 460.0 - 80.0)
    assert rows1[1]["revenue_yoy_q"] == pytest.approx((120.0 - 80.0) / 80.0)
    assert rows1[1]["revenue_q_fq4"] == pytest.approx(80.0)

    # Stock 2 checks on fin_statement_vintages with fiscal_lags=(0, 1, 4):
    # q0 = 2025-12-31; q0 - 1 = 2025-09-30 (missing -> MUST be Null, NOT 2025-06-30!);
    # q0 - 4 = 2024-12-31 (present -> 500.0!).
    spine2 = EvaluationSpine(
        frame=pl.DataFrame({"instrument_id": [2], "trade_date": [date(2026, 4, 1)]}),
        decision_phase=ClockPhase.POST_CLOSE,
    )
    out2 = qsvc.query_aligned(
        "fin_statement_vintages",
        spine=spine2,
        clock=QueryClock.post_close(date(2026, 4, 1)),
        columns=("total_revenue", "_anchor_period_end"),
        vintage_spec=VintageAlignSpec(fiscal_lags=(0, 1, 4)),
    )
    row2 = out2.to_dicts()[0]
    assert row2["_anchor_period_end"] == date(2025, 12, 31)
    assert row2["total_revenue"] == pytest.approx(600.0)
    assert row2["total_revenue_fq1"] is None
    assert row2["total_revenue_fq4"] == pytest.approx(500.0)


@pytest.mark.pit
def test_case3_april_q1_before_fy_dual_ttm_anchor_prevents_null_gap(
    tmp_path: Path,
) -> None:
    """Case #3: 2026Q1 disclosed 04-15 before 2025FY on 04-28 -> dual (q0, q0_ttm)."""
    ref_store, cat_store, writer, qsvc = _make_env(tmp_path)

    raw = pl.DataFrame(
        [
            _raw_stmt_row(
                iid=1,
                period_end=date(2024, 3, 31),
                ann=date(2024, 4, 20),
                revenue=100.0,
                net_profit=10.0,
            ),
            _raw_stmt_row(
                iid=1,
                period_end=date(2024, 6, 30),
                ann=date(2024, 8, 20),
                revenue=200.0,
                net_profit=20.0,
            ),
            _raw_stmt_row(
                iid=1,
                period_end=date(2024, 9, 30),
                ann=date(2024, 10, 20),
                revenue=300.0,
                net_profit=30.0,
            ),
            _raw_stmt_row(
                iid=1,
                period_end=date(2024, 12, 31),
                ann=date(2025, 4, 10),
                revenue=400.0,
                net_profit=40.0,
            ),
            _raw_stmt_row(
                iid=1,
                period_end=date(2025, 3, 31),
                ann=date(2025, 4, 20),
                revenue=110.0,
                net_profit=11.0,
            ),
            _raw_stmt_row(
                iid=1,
                period_end=date(2025, 6, 30),
                ann=date(2025, 8, 20),
                revenue=230.0,
                net_profit=23.0,
            ),
            _raw_stmt_row(
                iid=1,
                period_end=date(2025, 9, 30),
                ann=date(2025, 10, 20),
                revenue=360.0,
                net_profit=36.0,
            ),
            # 2026Q1 arrives BEFORE 2025FY!
            _raw_stmt_row(
                iid=1,
                period_end=date(2026, 3, 31),
                ann=date(2026, 4, 15),
                revenue=150.0,
                net_profit=15.0,
            ),
            # 2025FY arrives 2 weeks later on 2026-04-28 (avail 2026-04-29)!
            _raw_stmt_row(
                iid=1,
                period_end=date(2025, 12, 31),
                ann=date(2026, 4, 28),
                revenue=500.0,
                net_profit=50.0,
            ),
        ]
    )
    ttm = build_financial_ttm(
        raw, reference_store=ref_store, catalog_store=cat_store
    ).frame
    writer.write_partition("fin_metric_vintages", ttm, partition_key="all")

    d_before = date(2026, 4, 15)  # 2026Q1 not yet visible
    d_gap_start = date(2026, 4, 16)  # 2026Q1 visible, 2025FY missing
    d_gap_end = date(2026, 4, 28)  # 2025FY still not visible (POST_CLOSE 04-28)
    d_closed = date(2026, 4, 29)  # 2025FY visible -> 2026Q1 TTM closes!

    spine = EvaluationSpine(
        frame=pl.DataFrame(
            {
                "instrument_id": [1, 1, 1, 1],
                "trade_date": [d_before, d_gap_start, d_gap_end, d_closed],
            }
        ),
        decision_phase=ClockPhase.POST_CLOSE,
    )
    out = qsvc.query_aligned(
        "fin_metric_vintages",
        spine=spine,
        clock=QueryClock.post_close(d_closed),
        columns=(
            "revenue_q",
            "revenue_yoy_q",
            "revenue_ttm",
            "net_profit_ttm",
            "_anchor_period_end",
            "_ttm_anchor_period_end",
        ),
        vintage_spec=VintageAlignSpec(dual_ttm_anchor=True),
    )
    rows = out.to_dicts()
    # 2025Q3 closed TTM = 360 + 400 - 300 = 460.0 (np = 46.0)
    assert rows[0]["_anchor_period_end"] == date(2025, 9, 30)
    assert rows[0]["_ttm_anchor_period_end"] == date(2025, 9, 30)
    assert rows[0]["revenue_ttm"] == pytest.approx(460.0)

    # During 04-16 .. 04-28: single-quarter jumps to 2026Q1 (150.0, YoY=(150-110)/110),
    # while TTM stays cleanly at 2025Q3 (460.0) — NEVER Null and NEVER using 2024FY!
    for gap_row in (rows[1], rows[2]):
        assert gap_row["_anchor_period_end"] == date(2026, 3, 31)
        assert gap_row["_ttm_anchor_period_end"] == date(2025, 9, 30)
        assert gap_row["revenue_q"] == pytest.approx(150.0)
        assert gap_row["revenue_yoy_q"] == pytest.approx((150.0 - 110.0) / 110.0)
        assert gap_row["revenue_ttm"] == pytest.approx(460.0)
        assert gap_row["net_profit_ttm"] == pytest.approx(46.0)

    # On 04-29: 2025FY arrives -> TTM closes and jumps to 150 + 500 - 110 = 540.0!
    assert rows[3]["_anchor_period_end"] == date(2026, 3, 31)
    assert rows[3]["_ttm_anchor_period_end"] == date(2026, 3, 31)
    assert rows[3]["revenue_ttm"] == pytest.approx(540.0)
    assert rows[3]["net_profit_ttm"] == pytest.approx(54.0)


@pytest.mark.pit
def test_case4_margin_removal_returns_null_without_zombie_forward_fill(
    tmp_path: Path,
) -> None:
    """Case #4: stock present in eq_margin_daily on T, removed T+1 -> Null on T+2."""
    _ref, _cat, writer, qsvc = _make_env(tmp_path)
    t0 = date(2026, 6, 8)  # Mon
    t1 = date(2026, 6, 9)  # Tue
    t2 = date(2026, 6, 10)  # Wed
    t3 = date(2026, 6, 11)  # Thu

    writer.write_partition(
        "eq_margin_daily",
        pl.DataFrame(
            {
                "instrument_id": [1],
                "trade_date": [t0],
                "available_date": [t1],
                "margin_buy_balance": [1.5e9],
                "short_sell_balance": [2.0e7],
                "margin_buy_amount": [5.0e7],
                "short_sell_volume": [10_000.0],
            }
        ),
        partition_key="2026",
    )

    spine = EvaluationSpine(
        frame=pl.DataFrame(
            {"instrument_id": [1, 1, 1, 1], "trade_date": [t0, t1, t2, t3]}
        ),
        decision_phase=ClockPhase.POST_CLOSE,
    )
    out = qsvc.query_aligned(
        "eq_margin_daily",
        spine=spine,
        clock=QueryClock.post_close(t3),
        columns=("margin_buy_balance",),
    )
    # T0: not visible yet; T1: T0 balance visible; T2/T3: Null (NO zombie!)
    assert out["margin_buy_balance"].to_list() == [None, 1.5e9, None, None]


@pytest.mark.pit
def test_case5_events_revision_cancellation_unlock_window_and_right_clamping(
    tmp_path: Path,
) -> None:
    """Case #5: repurchase lifecycle, forecast revision, unlock window, right clamp."""
    ref_store, _cat, writer, qsvc = _make_env(tmp_path)

    # 1. Repurchase lifecycle: Feb plan -> May progress -> Aug cancelled
    rep_df = pl.DataFrame(
        {
            "instrument_id": [1, 1, 1],
            "ann_date": [date(2026, 2, 10), date(2026, 5, 11), date(2026, 8, 10)],
            "cutoff_date": [date(2026, 2, 10), date(2026, 5, 10), date(2026, 8, 10)],
            "expiration_date": [date(2026, 12, 31)] * 3,
            "stage": ["董事会预案", "实施", "停止实施"],
            "repurchased_shares": [1e6, 5e6, 5e6],
            "amount": [1e7, 5e7, 5e7],
        }
    )
    sess = sessionize_repurchase_events(rep_df)
    assert sess["event_key"].to_list() == ["1:repurchase:1"] * 3
    assert sess["is_cancelled"].to_list() == [False, False, True]
    rep_enriched = enrich_event_lifecycle_columns(
        "corp_repurchase_events", rep_df, reference_store=ref_store
    )
    writer.write_partition("corp_repurchase_events", rep_enriched, partition_key="all")

    d_mar = date(2026, 3, 10)
    d_jun = date(2026, 6, 10)
    d_sep = date(2026, 9, 10)
    rep_spine = EvaluationSpine(
        frame=pl.DataFrame(
            {"instrument_id": [1, 1, 1], "trade_date": [d_mar, d_jun, d_sep]}
        ),
        decision_phase=ClockPhase.POST_CLOSE,
    )
    rep_aligned = qsvc.query_aligned(
        "corp_repurchase_events",
        spine=rep_spine,
        clock=QueryClock.post_close(d_sep),
        event_window=EventWindowSpec(
            anchor_col="available_date",
            offset_start=-365,
            offset_end=0,
            aggs=(
                ("*", "count", "active_plan_count"),
                ("amount", "sum", "active_repurchase_amount"),
            ),
        ),
    )
    # Mar: initial plan (1e7); Jun: progress supersedes plan (5e7, NOT 6e7!);
    # Sep: cancelled supersedes progress -> 0 / None!
    assert rep_aligned["active_plan_count"].to_list() == [1, 1, 0]
    assert rep_aligned["active_repurchase_amount"].to_list() == [1e7, 5e7, None]

    # query_active_events at clock=June MUST clamp superseded_date to 9999-12-31
    # (zero leakage of the August cancellation date!)
    active_jun = qsvc.query_active_events(
        "corp_repurchase_events",
        clock=QueryClock.post_close(d_jun),
        instrument_ids=[1],
    ).sort("available_date")
    assert active_jun.height == 2
    assert active_jun["superseded_date"][0] == date(2026, 5, 12)
    assert active_jun["superseded_date"][1] == _OPEN_ENDED

    # 2. Earnings forecast: initial loss on Jun 1 -> revised upward to profit on Jun 11
    earn_enriched = enrich_event_lifecycle_columns(
        "fin_earnings_events",
        pl.DataFrame(
            {
                "instrument_id": [1, 1],
                "event_type": ["forecast", "forecast"],
                "period_end_date": [date(2026, 6, 30), date(2026, 6, 30)],
                "ann_date": [date(2026, 6, 1), date(2026, 6, 11)],
                "update_flag": [0, 1],
                "net_profit_min": [-5e7, 3e7],
                "net_profit_max": [-3e7, 5e7],
                "net_profit_yoy_min": [-0.80, 0.25],
                "net_profit_yoy_max": [-0.60, 0.40],
                "total_revenue": [None, None],
                "net_profit_parent": [None, None],
                "summary": ["首亏", "扭亏"],
            }
        ),
        reference_store=ref_store,
    )
    writer.write_partition("fin_earnings_events", earn_enriched, partition_key="all")
    earn_spine = EvaluationSpine(
        frame=pl.DataFrame(
            {
                "instrument_id": [1, 1, 1],
                "trade_date": [date(2026, 6, 1), date(2026, 6, 5), date(2026, 6, 15)],
            }
        ),
        decision_phase=ClockPhase.POST_CLOSE,
    )
    earn_out = qsvc.query_aligned(
        "fin_earnings_events",
        spine=earn_spine,
        clock=QueryClock.post_close(date(2026, 6, 15)),
        event_window=EventWindowSpec(
            anchor_col="available_date",
            offset_start=-30,
            offset_end=0,
            filter_expr=(pl.col("net_profit_min") < 0).fill_null(False),
            aggs=(("*", "any", "has_loss_warning"),),
        ),
    )
    # Jun 1: not yet available (False); Jun 5: loss warning active (True);
    # Jun 15: superseded by Jun 12 profit revision -> False!
    assert earn_out["has_loss_warning"].to_list() == [False, True, False]

    # 3. Share unlock announced 2 years ago, approaching unlock_date=2026-06-25
    unlock_enriched = enrich_event_lifecycle_columns(
        "corp_share_unlock_events",
        pl.DataFrame(
            {
                "instrument_id": [1],
                "ann_date": [date(2024, 6, 3)],
                "unlock_date": [date(2026, 6, 25)],
                "unlock_shares": [2e7],
                "unlock_share_ratio": [0.10],
                "holder_name": ["首发大股东"],
                "share_type": ["首发原股东限售股份"],
            }
        ),
        reference_store=ref_store,
    )
    writer.write_partition(
        "corp_share_unlock_events", unlock_enriched, partition_key="all"
    )
    unlock_spine = EvaluationSpine(
        frame=pl.DataFrame(
            {
                "instrument_id": [1, 1, 1],
                "trade_date": [date(2026, 5, 20), date(2026, 6, 10), date(2026, 6, 26)],
            }
        ),
        decision_phase=ClockPhase.POST_CLOSE,
    )
    unlock_out = qsvc.query_aligned(
        "corp_share_unlock_events",
        spine=unlock_spine,
        clock=QueryClock.post_close(date(2026, 6, 26)),
        event_window=EventWindowSpec(
            anchor_col="unlock_date",
            offset_start=0,
            offset_end=30,
            aggs=(
                ("*", "any", "has_upcoming_unlock_30d"),
                ("unlock_share_ratio", "sum", "upcoming_unlock_ratio"),
            ),
        ),
    )
    # May 20 (>30d away): False; Jun 10 (15d away): True; Jun 26 (past): False!
    assert unlock_out["has_upcoming_unlock_30d"].to_list() == [False, True, False]
    assert unlock_out["upcoming_unlock_ratio"].to_list() == [None, 0.10, None]


@pytest.mark.pit
def test_case6_cross_phase_pre_open_spine_and_clock_bound_error(
    tmp_path: Path,
) -> None:
    """Case #6: PRE_OPEN spine sees only d-1 close bars; exceeding clock raises."""
    _ref, _cat, writer, qsvc = _make_env(tmp_path)
    d1 = date(2026, 6, 8)  # Mon
    d2 = date(2026, 6, 9)  # Tue
    d3 = date(2026, 6, 10)  # Wed

    writer.write_partition(
        "eq_bar_daily",
        pl.DataFrame(
            {
                "instrument_id": [1, 1, 1],
                "trade_date": [d1, d2, d3],
                "open": [10.0, 11.0, 12.0],
                "high": [10.5, 11.5, 12.5],
                "low": [9.8, 10.8, 11.8],
                "close": [10.2, 11.2, 12.2],
                "pre_close": [10.0, 10.2, 11.2],
                "volume": [1000.0] * 3,
                "amount": [10_000.0] * 3,
                "adj_factor": [1.0] * 3,
                "up_limit": [11.0, 11.22, 12.32],
                "down_limit": [9.0, 9.18, 10.08],
                "limit_rule": ["main_10pct"] * 3,
                "is_suspended": [False] * 3,
                "adj_status": ["OK"] * 3,
            }
        ),
        partition_key="2026",
    )

    # clock=POST_CLOSE(d3), spine.decision_phase=PRE_OPEN -> row d sees d-1 close!
    pre_spine = EvaluationSpine(
        frame=pl.DataFrame({"instrument_id": [1, 1, 1], "trade_date": [d1, d2, d3]}),
        decision_phase=ClockPhase.PRE_OPEN,
    )
    aligned = qsvc.query_aligned(
        "eq_bar_daily",
        spine=pre_spine,
        clock=QueryClock.post_close(d3),
        columns=("close",),
    )
    assert aligned["close"].to_list() == [None, 10.2, 11.2]

    # Exceeding clock.as_of_date -> ClockBoundError!
    with pytest.raises(ClockBoundError):
        qsvc.query_aligned(
            "eq_bar_daily",
            spine=pre_spine,
            clock=QueryClock.post_close(d2),
            columns=("close",),
        )

    # Same date, spine POST_CLOSE > clock PRE_OPEN -> ClockBoundError!
    post_spine_d2 = EvaluationSpine(
        frame=pl.DataFrame({"instrument_id": [1], "trade_date": [d2]}),
        decision_phase=ClockPhase.POST_CLOSE,
    )
    with pytest.raises(ClockBoundError):
        qsvc.query_aligned(
            "eq_bar_daily",
            spine=post_spine_d2,
            clock=QueryClock.pre_open(d2),
            columns=("close",),
        )


@pytest.mark.pit
def test_aligned_reader_contracts_isomorphism_intervals_and_staleness(
    tmp_path: Path,
) -> None:
    """Verify protocol satisfaction, 1:1 row order, _intervals stripping, staleness."""
    _ref, _cat, writer, qsvc = _make_env(tmp_path)
    assert isinstance(qsvc, AlignedLakeReader)
    assert isinstance(qsvc, RawLakeReader)

    # 1. Missing event_window on _events raises LakeAlignmentContractError
    spine_one = EvaluationSpine(
        frame=pl.DataFrame({"instrument_id": [1], "trade_date": [date(2026, 6, 8)]}),
        decision_phase=ClockPhase.POST_CLOSE,
    )
    with pytest.raises(LakeAlignmentContractError):
        qsvc.query_aligned(
            "corp_share_unlock_events",
            spine=spine_one,
            clock=QueryClock.post_close(date(2026, 6, 8)),
        )

    # 2. query_bar_spine rejects non-bar tables
    with pytest.raises(LakeAlignmentContractError):
        qsvc.query_bar_spine(
            cast(Any, "eq_margin_daily"),
            clock=QueryClock.post_close(date(2026, 6, 8)),
        )

    # 3. _intervals strips boundary columns, requires taxonomy filter, preserves order
    writer.write_partition(
        "ref_industry_intervals",
        pl.DataFrame(
            {
                "taxonomy": ["sw_pit", "sw_pit", "sw_pit"],
                "instrument_id": [1, 1, 2],
                "l1_code": ["801780.SI", "801790.SI", "801120.SI"],
                "l2_code": ["801781.SI", "801791.SI", "801121.SI"],
                "l3_code": ["801782.SI", "801792.SI", "801122.SI"],
                "raw_effective_from": [
                    date(2025, 1, 1),
                    date(2026, 6, 9),
                    date(2025, 1, 1),
                ],
                "effective_from": [
                    date(2025, 1, 1),
                    date(2026, 6, 9),
                    date(2025, 1, 1),
                ],
                "effective_to": [date(2026, 6, 9), date(2026, 6, 20), _OPEN_ENDED],
                "available_date": [
                    date(2025, 1, 1),
                    date(2026, 6, 9),
                    date(2025, 1, 1),
                ],
            }
        ),
        partition_key="all",
    )
    unsorted_spine = EvaluationSpine(
        frame=pl.DataFrame(
            {
                "instrument_id": [2, 1, 1],
                "trade_date": [date(2026, 6, 10), date(2026, 6, 10), date(2026, 6, 8)],
            }
        ),
        decision_phase=ClockPhase.POST_CLOSE,
    )
    with pytest.raises(LakeAlignmentContractError):
        qsvc.query_aligned(
            "ref_industry_intervals",
            spine=unsorted_spine,
            clock=QueryClock.post_close(date(2026, 6, 10)),
        )

    ind_out = qsvc.query_aligned(
        "ref_industry_intervals",
        spine=unsorted_spine,
        clock=QueryClock.post_close(date(2026, 6, 10)),
        partition_filter={"taxonomy": "sw_pit"},
    )
    assert ind_out.height == unsorted_spine.frame.height
    assert ind_out["instrument_id"].to_list() == [2, 1, 1]
    assert ind_out["trade_date"].to_list() == [
        date(2026, 6, 10),
        date(2026, 6, 10),
        date(2026, 6, 8),
    ]
    assert ind_out["l1_code"].to_list() == ["801120.SI", "801790.SI", "801780.SI"]
    for forbidden_col in (
        "effective_from",
        "effective_to",
        "raw_effective_from",
        "available_date",
    ):
        assert forbidden_col not in ind_out.columns

    # 4. max_staleness on corp_equity_pledge_weekly (21d): stale > 21d becomes Null
    writer.write_partition(
        "corp_equity_pledge_weekly",
        pl.DataFrame(
            {
                "instrument_id": [1],
                "trade_date": [date(2026, 5, 1)],
                "available_date": [date(2026, 5, 4)],
                "pledge_ratio": [0.25],
            }
        ),
        partition_key="2026",
    )
    pledge_spine = EvaluationSpine(
        frame=pl.DataFrame(
            {
                "instrument_id": [1, 1],
                "trade_date": [date(2026, 5, 15), date(2026, 6, 5)],
            }
        ),
        decision_phase=ClockPhase.POST_CLOSE,
    )
    pledge_out = qsvc.query_aligned(
        "corp_equity_pledge_weekly",
        spine=pledge_spine,
        clock=QueryClock.post_close(date(2026, 6, 5)),
        columns=("pledge_ratio",),
    )
    assert pledge_out["pledge_ratio"].to_list() == [0.25, None]


@pytest.mark.pit
def test_writer_parquet_page_index_and_full_statistics(tmp_path: Path) -> None:
    """LakePartitionWriter uses 64 KiB data_page_size + full statistics."""
    assert LAKE_PARQUET_DATA_PAGE_SIZE == 65_536
    assert LAKE_PARQUET_STATISTICS == "full"
    _ref, _cat, writer, _qsvc = _make_env(tmp_path)
    res = writer.write_partition(
        "fx_bar_daily",
        pl.DataFrame(
            {
                "instrument_id": [7001] * 3,
                "trade_date": [date(2026, 6, 1), date(2026, 6, 2), date(2026, 6, 3)],
                "available_date": [
                    date(2026, 6, 2),
                    date(2026, 6, 3),
                    date(2026, 6, 4),
                ],
                "open": [7.20, 7.21, 7.22],
                "high": [7.25, 7.26, 7.27],
                "low": [7.18, 7.19, 7.20],
                "close": [7.21, 7.22, 7.23],
                "change_rate": [0.001, 0.001, 0.001],
            }
        ),
        partition_key="2026",
    )
    assert res.path.is_file()
    roundtrip = pl.read_parquet(res.path)
    assert roundtrip.height == 3
    assert roundtrip["close"].to_list() == pytest.approx([7.21, 7.22, 7.23])


@pytest.mark.pit
def test_bounded_asof_holiday_collapse_event_min_max_and_spec_validation(
    tmp_path: Path,
) -> None:
    """Verify holiday collapse, EventWindowSpec min/max, and fail-closed specs."""
    ref_store, cat_store, writer, qsvc = _make_env(tmp_path)
    # Mark May 1..5 as CN Labour Day holiday; May 6 is first open day after holiday.
    cal_days: list[tuple[date, bool]] = []
    cur = date(2026, 4, 25)
    while cur <= date(2026, 5, 31):
        is_open = cur.weekday() < 5 and not (
            date(2026, 5, 1) <= cur <= date(2026, 5, 5)
        )
        cal_days.append((cur, is_open))
        cur += timedelta(days=1)
    ref_store.upsert_trading_calendar("SSE", cal_days)

    # Global FX trades May 1, 4, 5 (CN holiday) -> collapse to May 6 (latest 7.30).
    writer.write_partition(
        "fx_bar_daily",
        pl.DataFrame(
            {
                "instrument_id": [7001, 7001, 7001],
                "trade_date": [date(2026, 5, 1), date(2026, 5, 4), date(2026, 5, 5)],
                "available_date": [
                    date(2026, 5, 6),
                    date(2026, 5, 6),
                    date(2026, 5, 6),
                ],
                "open": [7.10, 7.20, 7.25],
                "high": [7.15, 7.25, 7.35],
                "low": [7.05, 7.15, 7.20],
                "close": [7.12, 7.22, 7.30],
                "change_rate": [0.002, 0.014, 0.011],
            }
        ),
        partition_key="2026",
    )
    fx_spine = EvaluationSpine(
        frame=pl.DataFrame(
            {"trade_date": [date(2026, 5, 6), date(2026, 5, 12), date(2026, 5, 25)]}
        ),
        decision_phase=ClockPhase.POST_CLOSE,
    )
    fx_out = qsvc.query_aligned(
        "fx_bar_daily",
        spine=fx_spine,
        clock=QueryClock.post_close(date(2026, 5, 25)),
        partition_filter={"instrument_id": "7001"},
        columns=("close",),
    )
    assert fx_out.height == 3
    # May 6 (0d): 7.30; May 12 (6d <= 15d): 7.30; May 25 (19d > 15d): None!
    assert fx_out["close"].to_list() == [7.30, 7.30, None]

    # EventWindowSpec min / max over multiple active unlock events
    unlock_df = enrich_event_lifecycle_columns(
        "corp_share_unlock_events",
        pl.DataFrame(
            {
                "instrument_id": [1, 1],
                "ann_date": [date(2026, 4, 27), date(2026, 4, 28)],
                "unlock_date": [date(2026, 5, 8), date(2026, 5, 11)],
                "unlock_shares": [1e6, 3e6],
                "unlock_share_ratio": [0.02, 0.08],
                "holder_name": ["A", "B"],
                "share_type": ["首发", "定增"],
            }
        ),
        reference_store=ref_store,
    )
    writer.write_partition("corp_share_unlock_events", unlock_df, partition_key="all")
    ev_spine = EvaluationSpine(
        frame=pl.DataFrame(
            {
                "instrument_id": [1, 1],
                "trade_date": [date(2026, 5, 6), date(2026, 5, 20)],
            }
        ),
        decision_phase=ClockPhase.POST_CLOSE,
    )
    ev_out = qsvc.query_aligned(
        "corp_share_unlock_events",
        spine=ev_spine,
        clock=QueryClock.post_close(date(2026, 5, 20)),
        event_window=EventWindowSpec(
            anchor_col="unlock_date",
            offset_start=0,
            offset_end=10,
            aggs=(
                ("unlock_share_ratio", "min", "min_ratio"),
                ("unlock_share_ratio", "max", "max_ratio"),
            ),
        ),
    )
    assert ev_out["min_ratio"].to_list() == [0.02, None]
    assert ev_out["max_ratio"].to_list() == [0.08, None]

    # Fail-closed contract validation errors
    with pytest.raises(LakeAlignmentContractError):
        EvaluationSpine(frame=pl.DataFrame(), decision_phase=cast(Any, "post_close"))
    with pytest.raises(LakeAlignmentContractError):
        VintageAlignSpec(fiscal_lags=())
    with pytest.raises(LakeAlignmentContractError):
        VintageAlignSpec(fiscal_lags=(0, -1))
    with pytest.raises(LakeAlignmentContractError):
        VintageAlignSpec(fiscal_lags=(0, 0))
    with pytest.raises(LakeAlignmentContractError):
        EventWindowSpec(offset_start=5, offset_end=0, aggs=(("*", "any", "flag"),))
    with pytest.raises(LakeAlignmentContractError):
        EventWindowSpec(aggs=())
    with pytest.raises(LakeAlignmentContractError):
        EventWindowSpec(aggs=(("*", "sum", "bad"),))
    with pytest.raises(LakeAlignmentContractError):
        EventWindowSpec(aggs=(("*", "any", "dup"), ("*", "count", "dup")))
    _ = cat_store


@pytest.mark.pit
def test_repurchase_sessionizer_multi_plan_lifecycle_and_cancellation() -> None:
    """Sequential repurchase plans increment plan_seq; cancellations close session."""
    df = pl.DataFrame(
        {
            "instrument_id": [1, 1, 1, 1, 1],
            "ann_date": [
                date(2025, 1, 10),
                date(2025, 3, 10),
                date(2025, 6, 10),
                date(2025, 8, 10),
                date(2026, 1, 10),
            ],
            "stage": ["董事会预案", "完成", "董事会预案", "终止", "董事会预案"],
            "amount": [1e7, 2e7, 3e7, 0.0, 4e7],
        }
    )
    out = sessionize_repurchase_events(df)
    assert out["event_key"].to_list() == [
        "1:repurchase:1",
        "1:repurchase:1",
        "1:repurchase:2",
        "1:repurchase:2",
        "1:repurchase:3",
    ]
    assert out["is_cancelled"].to_list() == [False, False, False, True, False]

    # >180d gap with null expiration_date splits into distinct buyback sessions
    null_exp_df = pl.DataFrame(
        {
            "instrument_id": [1, 1],
            "ann_date": [date(2024, 1, 10), date(2026, 1, 10)],
            "expiration_date": [None, None],
            "stage": ["实施", "实施"],
            "amount": [1e7, 2e7],
        },
        schema={
            "instrument_id": pl.Int64,
            "ann_date": pl.Date,
            "expiration_date": pl.Date,
            "stage": pl.String,
            "amount": pl.Float64,
        },
    )
    assert sessionize_repurchase_events(null_exp_df)["event_key"].to_list() == [
        "1:repurchase:1",
        "1:repurchase:2",
    ]

    # Same-day completion of Plan 1 + board proposal of Plan 2 closes 1, opens 2
    same_day_df = pl.DataFrame(
        {
            "instrument_id": [1, 1, 1, 1],
            "ann_date": [
                date(2025, 1, 10),
                date(2025, 3, 10),
                date(2025, 6, 10),
                date(2025, 6, 10),
            ],
            "stage": ["董事会预案", "实施", "完成", "董事会预案"],
            "amount": [1e7, 2e7, 2e7, 5e7],
        }
    )
    assert sessionize_repurchase_events(same_day_df)["event_key"].to_list() == [
        "1:repurchase:1",
        "1:repurchase:1",
        "1:repurchase:1",
        "1:repurchase:2",
    ]


@pytest.mark.pit
def test_orthogonal_etf_and_index_split_query_aligned(
    tmp_path: Path,
) -> None:
    """Verify clean orthogonal query_aligned across all 4 split ETF & index tables."""
    _ref, _cat, writer, qsvc = _make_env(tmp_path)
    d1 = date(2026, 6, 8)  # Mon
    d2 = date(2026, 6, 9)  # Tue
    d3 = date(2026, 6, 10)  # Wed
    d4 = date(2026, 6, 11)  # Thu
    d_stale = date(2026, 6, 30)  # >15d after d2

    # 1. etf_bar_daily: same-calendar POST_CLOSE(d1) equi-join
    writer.write_partition(
        "etf_bar_daily",
        pl.DataFrame(
            {
                "instrument_id": [1, 2],
                "trade_date": [d1, d1],
                "open": [4.0, 2.0],
                "high": [4.1, 2.1],
                "low": [3.9, 1.9],
                "close": [4.05, 2.02],
                "pre_close": [4.0, 2.0],
                "volume": [1000.0, 2000.0],
                "amount": [4050.0, 4040.0],
                "adj_factor": [1.0, 1.0],
                "adj_status": ["OK", "OK"],
            }
        ),
        partition_key="2026",
    )
    etf_bar_post = qsvc.query_aligned(
        "etf_bar_daily",
        spine=EvaluationSpine(
            frame=pl.DataFrame({"instrument_id": [1, 2], "trade_date": [d1, d1]}),
            decision_phase=ClockPhase.POST_CLOSE,
        ),
        clock=QueryClock.post_close(d1),
        columns=("close",),
    )
    assert etf_bar_post["close"].to_list() == pytest.approx([4.05, 2.02])

    etf_bar_pre = qsvc.query_aligned(
        "etf_bar_daily",
        spine=EvaluationSpine(
            frame=pl.DataFrame({"instrument_id": [1, 1], "trade_date": [d1, d2]}),
            decision_phase=ClockPhase.PRE_OPEN,
        ),
        clock=QueryClock.pre_open(d2),
        columns=("close",),
    )
    assert etf_bar_pre["close"].to_list() == [None, 4.05]

    # 2. etf_nav_daily: bounded_asof + column-level share_available_date masking
    # - inst 1 (QDII): NAV arrives d4, shares arrived d2 -> invisible until d4
    # - inst 2 (delayed share): NAV arrives d2, shares arrive d3 -> shares masked on d2!
    writer.write_partition(
        "etf_nav_daily",
        pl.DataFrame(
            {
                "instrument_id": [1, 2],
                "trade_date": [d1, d1],
                "available_date": [d4, d2],
                "unit_nav": [4.06, 2.01],
                "accum_nav": [4.06, 2.01],
                "fund_shares": [1e8, 5e7],
                "share_available_date": [d2, d3],
            }
        ),
        partition_key="2026",
    )
    nav_spine = EvaluationSpine(
        frame=pl.DataFrame(
            {
                "instrument_id": [1, 1, 1, 2, 2, 2, 2],
                "trade_date": [d1, d3, d4, d1, d2, d3, d_stale],
            }
        ),
        decision_phase=ClockPhase.POST_CLOSE,
    )
    nav_out = qsvc.query_aligned(
        "etf_nav_daily",
        spine=nav_spine,
        clock=QueryClock.post_close(d_stale),
        columns=("unit_nav", "fund_shares"),
    )
    assert nav_out["unit_nav"].to_list() == [None, None, 4.06, None, 2.01, 2.01, None]
    assert nav_out["fund_shares"].to_list() == [None, None, 1e8, None, None, 5e7, None]

    # 3. idx_bar_daily: CN index same-calendar POST_CLOSE(d1) equi-join
    writer.write_partition(
        "idx_bar_daily",
        pl.DataFrame(
            {
                "instrument_id": [300],
                "trade_date": [d1],
                "open": [3500.0],
                "high": [3550.0],
                "low": [3480.0],
                "close": [3520.0],
                "pre_close": [3500.0],
                "change_rate": [0.0057],
                "volume": [1e8],
                "amount": [1e11],
            }
        ),
        partition_key="2026",
    )
    idx_cn_d1 = qsvc.query_aligned(
        "idx_bar_daily",
        spine=EvaluationSpine(
            frame=pl.DataFrame({"instrument_id": [300], "trade_date": [d1]}),
            decision_phase=ClockPhase.POST_CLOSE,
        ),
        clock=QueryClock.post_close(d1),
        columns=("close",),
    )
    assert idx_cn_d1["close"].to_list() == pytest.approx([3520.0])

    idx_cn_pre = qsvc.query_aligned(
        "idx_bar_daily",
        spine=EvaluationSpine(
            frame=pl.DataFrame({"instrument_id": [300, 300], "trade_date": [d1, d2]}),
            decision_phase=ClockPhase.PRE_OPEN,
        ),
        clock=QueryClock.pre_open(d2),
        columns=("close",),
    )
    assert idx_cn_pre["close"].to_list() == [None, 3520.0]

    # 4. idx_global_bar_daily: bounded_asof (available_date=d2, max_staleness=15d)
    writer.write_partition(
        "idx_global_bar_daily",
        pl.DataFrame(
            {
                "instrument_id": [500],
                "trade_date": [d1],
                "available_date": [d2],
                "open": [5000.0],
                "high": [5050.0],
                "low": [4980.0],
                "close": [5040.0],
                "pre_close": [5000.0],
                "change_rate": [0.008],
            }
        ),
        partition_key="2026",
    )
    global_out = qsvc.query_aligned(
        "idx_global_bar_daily",
        spine=EvaluationSpine(
            frame=pl.DataFrame(
                {
                    "instrument_id": [500, 500, 500, 500],
                    "trade_date": [d1, d2, d4, d_stale],
                }
            ),
            decision_phase=ClockPhase.POST_CLOSE,
        ),
        clock=QueryClock.post_close(d_stale),
        columns=("close",),
    )
    # d1: hidden (arrives d2); d2/d4: 5040.0 (ASOF carry); d_stale (>15d): None!
    assert global_out["close"].to_list() == [None, 5040.0, 5040.0, None]


@pytest.mark.pit
def test_dividend_conflicts_null_anchors_weekend_vintages_and_macro_retraction(
    tmp_path: Path,
) -> None:
    """Regressions: dividend conflicts, null anchors, weekend ties, macro retraction."""
    ref_store, cat_store, writer, qsvc = _make_env(tmp_path)
    fri = date(2026, 6, 5)
    sat = date(2026, 6, 6)
    mon = date(2026, 6, 8)
    tue = date(2026, 6, 9)
    wed = date(2026, 6, 10)
    thu = date(2026, 6, 11)

    # 1. Conflicting same-day implemented dividends MUST stay distinct for Rule 4!
    div_df = enrich_event_lifecycle_columns(
        "corp_dividend_events",
        pl.DataFrame(
            {
                "instrument_id": [1, 1],
                "period_end_date": [date(2025, 12, 31), date(2025, 12, 31)],
                "ann_date": [mon, mon],
                "imp_ann_date": [mon, mon],
                "ex_date": [date(2026, 6, 15), date(2026, 6, 15)],
                "record_date": [date(2026, 6, 12), date(2026, 6, 12)],
                "pay_date": [date(2026, 6, 15), date(2026, 6, 15)],
                "cash_div_per_share_pretax": [0.04, 0.03937],
                "stock_div_per_share": [0.0, 0.0],
                "bonus_share_ratio": [0.0, 0.0],
                "transfer_share_ratio": [0.0, 0.0],
                "share_listing_date": [None, None],
                "stage": ["实施", "实施"],
            },
            schema_overrides={"share_listing_date": pl.Date},
        ),
        reference_store=ref_store,
    )
    writer.write_partition("corp_dividend_events", div_df, partition_key="all")
    active_divs = qsvc.query_active_events(
        "corp_dividend_events",
        clock=QueryClock.post_close(date(2026, 6, 20)),
        instrument_ids=[1],
    )
    assert active_divs.height == 2
    res = resolve_implemented_dividends(
        active_divs, clock=QueryClock.post_close(date(2026, 6, 20)), rulings={}
    )
    assert res.frame.is_empty()
    assert len(res.unresolved_conflicts) == 1

    # 2. Null anchor_col MUST NOT make an event active forever
    etf_div_df = enrich_event_lifecycle_columns(
        "etf_dividend_events",
        pl.DataFrame(
            {
                "instrument_id": [1],
                "ann_date": [mon],
                "ex_date": [None],
                "record_date": [None],
                "pay_date": [None],
                "cash_div_per_unit": [0.05],
                "stage": ["预案"],
            },
            schema_overrides={
                "ex_date": pl.Date,
                "record_date": pl.Date,
                "pay_date": pl.Date,
            },
        ),
        reference_store=ref_store,
    )
    writer.write_partition("etf_dividend_events", etf_div_df, partition_key="all")
    null_anchor_out = qsvc.query_aligned(
        "etf_dividend_events",
        spine=EvaluationSpine(
            frame=pl.DataFrame({"instrument_id": [1], "trade_date": [thu]}),
            decision_phase=ClockPhase.POST_CLOSE,
        ),
        clock=QueryClock.post_close(thu),
        event_window=EventWindowSpec(
            anchor_col="ex_date",
            offset_start=0,
            offset_end=5,
            aggs=(("*", "any", "has_ex"),),
        ),
    )
    assert null_anchor_out["has_ex"].to_list() == [False]

    # 3. Weekend Fri+Sat revision in reversed order -> Saturday wins;
    #    parent-only report_type=6 NEVER overwrites consolidated report_type=1!
    weekend_raw = pl.DataFrame(
        [
            _raw_stmt_row(
                iid=1,
                period_end=date(2026, 3, 31),
                ann=sat,
                revenue=80.0,
                net_profit=8.0,
            ),
            _raw_stmt_row(
                iid=1,
                period_end=date(2026, 3, 31),
                ann=fri,
                revenue=100.0,
                net_profit=10.0,
            ),
            {
                **_raw_stmt_row(
                    iid=1,
                    period_end=date(2026, 3, 31),
                    ann=sat,
                    revenue=15.0,
                    net_profit=1.5,
                ),
                "report_type": 6,
            },
        ]
    )
    weekend_ttm = build_financial_ttm(
        weekend_raw, reference_store=ref_store, catalog_store=cat_store
    ).frame
    writer.write_partition("fin_metric_vintages", weekend_ttm, partition_key="all")
    ttm_out = qsvc.query_aligned(
        "fin_metric_vintages",
        spine=EvaluationSpine(
            frame=pl.DataFrame({"instrument_id": [1], "trade_date": [mon]}),
            decision_phase=ClockPhase.PRE_OPEN,
        ),
        clock=QueryClock.pre_open(mon),
        columns=("revenue_q",),
        vintage_spec=VintageAlignSpec(),
    )
    assert ttm_out["revenue_q"].to_list() == pytest.approx([80.0])

    # And on fin_statement_vintages directly: parent-only report_type=6 NEVER
    # overwrites consolidated report_type=1 sharing the same available_date!
    writer.write_yearly_frame(
        "fin_statement_vintages",
        pl.DataFrame(
            [
                _raw_stmt_row(
                    iid=1,
                    period_end=date(2026, 3, 31),
                    ann=sat,
                    revenue=80.0,
                    net_profit=8.0,
                    available_date=mon,
                ),
                {
                    **_raw_stmt_row(
                        iid=1,
                        period_end=date(2026, 3, 31),
                        ann=sat,
                        revenue=15.0,
                        net_profit=1.5,
                        available_date=mon,
                    ),
                    "report_type": 6,
                },
            ]
        ),
    )
    stmt_out = qsvc.query_aligned(
        "fin_statement_vintages",
        spine=EvaluationSpine(
            frame=pl.DataFrame({"instrument_id": [1], "trade_date": [mon]}),
            decision_phase=ClockPhase.PRE_OPEN,
        ),
        clock=QueryClock.pre_open(mon),
        columns=("total_revenue",),
        vintage_spec=VintageAlignSpec(),
    )
    assert stmt_out["total_revenue"].to_list() == pytest.approx([80.0])

    # 4. ALFRED macro null retraction clears value to None instead of resurrecting
    writer.write_partition(
        "macro_us_indicator_vintages",
        pl.DataFrame(
            {
                "indicator_code": ["US_10Y", "US_10Y"],
                "series_id": ["DGS10", "DGS10"],
                "obs_date": [mon, mon],
                "available_date": [tue, thu],
                "realtime_start": [mon, wed],
                "value": [4.25, None],
                "unit": ["pct", "pct"],
                "frequency": ["daily", "daily"],
                "is_pit_revised": [False, True],
            }
        ),
        partition_key="all",
    )
    macro_out = qsvc.query_aligned(
        "macro_us_indicator_vintages",
        spine=EvaluationSpine(
            frame=pl.DataFrame({"trade_date": [tue, thu]}),
            decision_phase=ClockPhase.POST_CLOSE,
        ),
        clock=QueryClock.post_close(thu),
        partition_filter={"series_id": "DGS10"},
        columns=("value",),
    )
    assert macro_out["value"].to_list() == [4.25, None]

    # 5. VintageAlignSpec rejects datetime; empty spine returns typed 0-row frame
    with pytest.raises(LakeAlignmentContractError):
        VintageAlignSpec(max_announcement_date=datetime(2026, 6, 8, 15, 0))
    empty_out = qsvc.query_aligned(
        "eq_bar_daily",
        spine=EvaluationSpine(
            frame=pl.DataFrame(
                schema={"instrument_id": pl.Int64, "trade_date": pl.Date}
            ),
            decision_phase=ClockPhase.POST_CLOSE,
        ),
        clock=QueryClock.post_close(thu),
        columns=("close",),
    )
    assert empty_out.is_empty()
    assert empty_out.columns == ["instrument_id", "trade_date", "close"]


@pytest.mark.pit
def test_aligned_lake_reader_cold_scan_projection_and_contract_guards(
    tmp_path: Path,
) -> None:
    """Exercise cold Parquet projection pushdown and all fail-closed contract guards."""
    ref_store, _cat, writer, qsvc = _make_env(
        tmp_path, cal_start=date(2020, 1, 1), cal_end=date(2026, 12, 31)
    )
    d_cold = date(2020, 6, 8)
    d_hot = date(2026, 6, 8)

    def _bar_df(day: date, close: float) -> pl.DataFrame:
        return pl.DataFrame(
            {
                "instrument_id": [1],
                "trade_date": [day],
                "open": [close],
                "high": [close + 0.5],
                "low": [close - 0.5],
                "close": [close],
                "pre_close": [close],
                "volume": [1000.0],
                "amount": [10_000.0],
                "adj_factor": [1.0],
                "up_limit": [close * 1.1],
                "down_limit": [close * 0.9],
                "limit_rule": ["main_10pct"],
                "is_suspended": [False],
                "adj_status": ["OK"],
            }
        )

    writer.write_partition("eq_bar_daily", _bar_df(d_cold, 12.5), partition_key="2020")
    writer.write_partition(
        "eq_bar_daily", _bar_df(date(2024, 6, 7), 18.0), partition_key="2024"
    )
    writer.write_partition(
        "eq_bar_daily", _bar_df(date(2025, 6, 6), 21.0), partition_key="2025"
    )
    writer.write_partition("eq_bar_daily", _bar_df(d_hot, 25.0), partition_key="2026")

    # Cold scan (2020 outside 2yr hot tail) with column projection pushdown
    cold_spine = EvaluationSpine(
        frame=pl.DataFrame({"instrument_id": [1], "trade_date": [d_cold]}),
        decision_phase=ClockPhase.POST_CLOSE,
    )
    cold_out = qsvc.query_aligned(
        "eq_bar_daily",
        spine=cold_spine,
        clock=QueryClock.post_close(d_hot),
        columns=("close",),
    )
    assert cold_out["close"].to_list() == pytest.approx([12.5])

    # Spine validation fail-closed guards
    clk = QueryClock.post_close(d_hot)
    with pytest.raises(LakeAlignmentContractError):
        qsvc.query_aligned("eq_bar_daily", spine=cast(Any, "bad"), clock=clk)
    with pytest.raises(LakeAlignmentContractError):
        qsvc.query_aligned(
            "eq_bar_daily",
            spine=EvaluationSpine(
                frame=cast(Any, []), decision_phase=ClockPhase.POST_CLOSE
            ),
            clock=clk,
        )
    with pytest.raises(LakeAlignmentContractError):
        qsvc.query_aligned(
            "eq_bar_daily",
            spine=EvaluationSpine(
                frame=pl.DataFrame({"instrument_id": [1]}),
                decision_phase=ClockPhase.POST_CLOSE,
            ),
            clock=clk,
        )
    with pytest.raises(LakeAlignmentContractError):
        qsvc.query_aligned(
            "eq_bar_daily",
            spine=EvaluationSpine(
                frame=pl.DataFrame(
                    {"instrument_id": [1], "trade_date": [None]},
                    schema={"instrument_id": pl.Int64, "trade_date": pl.Date},
                ),
                decision_phase=ClockPhase.POST_CLOSE,
            ),
            clock=clk,
        )

    # Partition filter guards (unknown column + ambiguous multi-entity date-only spine)
    date_spine = EvaluationSpine(
        frame=pl.DataFrame({"trade_date": [d_hot]}),
        decision_phase=ClockPhase.POST_CLOSE,
    )
    with pytest.raises(LakeAlignmentContractError):
        qsvc.query_aligned(
            "eq_bar_daily",
            spine=cold_spine,
            clock=clk,
            partition_filter={"nonexistent_col": "x"},
        )
    writer.write_partition(
        "fx_bar_daily",
        pl.DataFrame(
            {
                "instrument_id": [7001, 7002],
                "trade_date": [date(2026, 6, 5), date(2026, 6, 5)],
                "available_date": [d_hot, d_hot],
                "open": [7.2, 1.08],
                "high": [7.25, 1.09],
                "low": [7.15, 1.07],
                "close": [7.22, 1.085],
                "change_rate": [0.001, 0.004],
            }
        ),
        partition_key="2026",
    )
    with pytest.raises(LakeAlignmentContractError):
        qsvc.query_aligned("fx_bar_daily", spine=date_spine, clock=clk)

    # Missing instrument_id on vintages/intervals & bad event columns / non-event table
    with pytest.raises(LakeAlignmentContractError):
        qsvc.query_aligned("fin_metric_vintages", spine=date_spine, clock=clk)
    with pytest.raises(LakeAlignmentContractError):
        qsvc.query_aligned(
            "ref_industry_intervals",
            spine=date_spine,
            clock=clk,
            partition_filter={"taxonomy": "sw_pit"},
        )
    with pytest.raises(LakeAlignmentContractError):
        qsvc.query_active_events("eq_bar_daily", clock=clk)

    # Empty active events returns properly typed empty frame
    empty_ev = qsvc.query_active_events(
        "corp_repurchase_events", clock=clk, instrument_ids=[999]
    )
    assert empty_ev.is_empty()
    assert {"available_date", "event_key", "is_cancelled", "superseded_date"}.issubset(
        set(empty_ev.columns)
    )

    # Unknown anchor_col and unknown sum source column in EventWindowSpec
    unlock_df = enrich_event_lifecycle_columns(
        "corp_share_unlock_events",
        pl.DataFrame(
            {
                "instrument_id": [1],
                "ann_date": [date(2026, 6, 1)],
                "unlock_date": [date(2026, 6, 20)],
                "unlock_shares": [1e6],
                "unlock_share_ratio": [0.05],
                "holder_name": ["A"],
                "share_type": ["首发"],
            }
        ),
        reference_store=ref_store,
    )
    writer.write_partition("corp_share_unlock_events", unlock_df, partition_key="all")
    with pytest.raises(LakeAlignmentContractError):
        qsvc.query_aligned(
            "corp_share_unlock_events",
            spine=EvaluationSpine(
                frame=pl.DataFrame({"instrument_id": [1], "trade_date": [d_hot]}),
                decision_phase=ClockPhase.POST_CLOSE,
            ),
            clock=clk,
            event_window=EventWindowSpec(
                anchor_col="missing_col",
                offset_start=0,
                offset_end=30,
                aggs=(("*", "any", "flag"),),
            ),
        )
    with pytest.raises(LakeAlignmentContractError):
        qsvc.query_aligned(
            "corp_share_unlock_events",
            spine=EvaluationSpine(
                frame=pl.DataFrame({"instrument_id": [1], "trade_date": [d_hot]}),
                decision_phase=ClockPhase.POST_CLOSE,
            ),
            clock=clk,
            event_window=EventWindowSpec(
                anchor_col="unlock_date",
                offset_start=0,
                offset_end=30,
                aggs=(("missing_val", "sum", "bad_sum"),),
            ),
        )


@pytest.mark.pit
def test_aligned_lake_reader_cn_macro_vintages_and_intervals_edge_cases(
    tmp_path: Path,
) -> None:
    """Exercise CN yield/macro PRE_OPEN/POST_CLOSE availability & interval guards."""
    _ref, _cat, writer, qsvc = _make_env(tmp_path)
    fri = date(2026, 6, 5)
    mon = date(2026, 6, 8)
    tue = date(2026, 6, 9)

    # 1. Orthogonal CN bond yield (rate_cn_yield_daily: POST_CLOSE same_calendar_equi)
    writer.write_partition(
        "rate_cn_yield_daily",
        pl.DataFrame(
            {
                "instrument_id": [9001, 9001],
                "trade_date": [fri, mon],
                "yield_rate": [0.022, 0.023],
            }
        ),
        partition_key="all",
    )
    spine_both = EvaluationSpine(
        frame=pl.DataFrame({"trade_date": [fri, mon, tue]}),
        decision_phase=ClockPhase.POST_CLOSE,
    )
    bond_post = qsvc.query_aligned(
        "rate_cn_yield_daily",
        spine=spine_both,
        clock=QueryClock.post_close(tue),
        partition_filter={"instrument_id": "9001"},
        columns=("yield_rate",),
    )
    assert bond_post["yield_rate"].to_list() == [0.022, 0.023, None]

    # CN bond yield on PRE_OPEN spine: Fri close is NOT visible at PRE_OPEN(Fri)!
    bond_pre = qsvc.query_aligned(
        "rate_cn_yield_daily",
        spine=EvaluationSpine(
            frame=pl.DataFrame({"trade_date": [fri, mon]}),
            decision_phase=ClockPhase.PRE_OPEN,
        ),
        clock=QueryClock.post_close(tue),
        partition_filter={"instrument_id": "9001"},
        columns=("yield_rate",),
    )
    assert bond_pre["yield_rate"].to_list() == [None, 0.022]

    # 2. macro_cn_indicator_vintages (vintages_macro with multi-series guard)
    writer.write_partition(
        "macro_cn_indicator_vintages",
        pl.DataFrame(
            {
                "indicator_code": ["CN_PMI_MFG", "CN_PMI_MFG", "CN_M2_YOY"],
                "obs_date": [date(2026, 5, 1), date(2026, 5, 1), date(2026, 5, 1)],
                "period_end_date": [
                    date(2026, 5, 31),
                    date(2026, 5, 31),
                    date(2026, 5, 31),
                ],
                "available_date": [fri, mon, mon],
                "value": [50.1, 50.5, 0.078],
                "frequency": ["monthly", "monthly", "monthly"],
            }
        ),
        partition_key="all",
    )
    # Multi-series without partition_filter -> LakeAlignmentContractError
    with pytest.raises(LakeAlignmentContractError):
        qsvc.query_aligned(
            "macro_cn_indicator_vintages",
            spine=spine_both,
            clock=QueryClock.post_close(tue),
            columns=("value",),
        )

    pmi_out = qsvc.query_aligned(
        "macro_cn_indicator_vintages",
        spine=spine_both,
        clock=QueryClock.post_close(tue),
        partition_filter={"indicator_code": "CN_PMI_MFG"},
        columns=("value",),
    )
    assert pmi_out["value"].to_list() == pytest.approx([50.1, 50.5, 50.5])

    m2_out = qsvc.query_aligned(
        "macro_cn_indicator_vintages",
        spine=spine_both,
        clock=QueryClock.post_close(tue),
        partition_filter={"indicator_code": "CN_M2_YOY"},
        columns=("value",),
    )
    assert m2_out["value"].to_list() == [None, 0.078, 0.078]

    # 3. Intervals: future-only interval returns None cleanly without crashing
    writer.write_partition(
        "ref_industry_intervals",
        pl.DataFrame(
            {
                "taxonomy": ["sw_pit"],
                "instrument_id": [1],
                "l1_code": ["801780.SI"],
                "raw_effective_from": [date(2026, 7, 1)],
                "effective_from": [date(2026, 7, 1)],
                "effective_to": [_OPEN_ENDED],
                "available_date": [date(2026, 7, 1)],
            }
        ),
        partition_key="all",
    )
    future_ind = qsvc.query_aligned(
        "ref_industry_intervals",
        spine=EvaluationSpine(
            frame=pl.DataFrame({"instrument_id": [1], "trade_date": [mon]}),
            decision_phase=ClockPhase.POST_CLOSE,
        ),
        clock=QueryClock.post_close(mon),
        partition_filter={"taxonomy": "sw_pit"},
        columns=("l1_code",),
    )
    assert future_ind["l1_code"].to_list() == [None]


@pytest.mark.parametrize("closing", [True, False])
def test_same_day_repurchase_keys_survive_replay_in_any_input_order(
    closing: bool,
) -> None:
    first = date(2026, 4, 1)
    second = date(2026, 4, 10)
    earlier, later = date(2027, 3, 30), date(2027, 4, 24)
    frame = pl.DataFrame(
        {
            "instrument_id": [1] * 5,
            "ann_date": [first, second, second, second, second],
            "stage": ["预案", "完成" if closing else "实施", "预案", "预案", "预案"],
            "expiration_date": [first, first, None, earlier, later],
        }
    )

    def keys(rows: pl.DataFrame) -> dict[tuple[object, ...], str]:
        tagged = sessionize_repurchase_events(rows)
        return {
            row[:-1]: row[-1]
            for row in tagged.select(*frame.columns, "event_key").iter_rows()
        }

    result = keys(frame)
    assert result == keys(frame.reverse())
    assert result[(1, second, "预案", earlier)] != result[(1, second, "预案", later)]
    if closing:
        assert result[(1, second, "完成", first)] == result[(1, first, "预案", first)]


@pytest.mark.parametrize("progress", ["实施", "完成", "股东大会通过", "终止"])
@pytest.mark.parametrize("missing_plan_expiry", [False, True])
def test_parallel_proposals_never_infer_progress_from_order(
    progress: str, missing_plan_expiry: bool
) -> None:
    first, second = date(2026, 4, 1), date(2026, 4, 10)
    expiries: list[date | None] = [date(2027, 3, 30), date(2027, 4, 24)]
    if missing_plan_expiry:
        expiries.append(None)
    count = len(expiries)
    frame = pl.DataFrame(
        {
            "instrument_id": [1] * (count + 1),
            "ann_date": [first] * count + [second],
            "stage": ["预案"] * count + [progress],
            "expiration_date": [*expiries, None],
        }
    )
    tagged = sessionize_repurchase_events(frame)
    assert tagged["event_key"].n_unique() == count + 1
    assert tagged["is_cancelled"].to_list() == [False] * count + [progress == "终止"]
    assert tagged.equals(sessionize_repurchase_events(frame.reverse()).reverse())


def test_unidentified_approval_cannot_replace_parallel_purchase() -> None:
    events = pl.DataFrame(
        {
            "instrument_id": [2] * 6,
            "ann_date": [date(2026, 12, d) for d in (11, 11, 23, 29, 30, 31)],
            "stage": ["预案", "预案", "实施", "股东大会通过", "预案", "实施"],
            "expiration_date": [
                None,
                date(2027, 3, 10),
                None,
                None,
                date(2027, 9, 1),
                None,
            ],
        }
    )
    keys = sessionize_repurchase_events(events)["event_key"].to_list()
    assert len(set(keys[:4])) == 4
    assert keys[4] == keys[5]
    assert keys[4] not in keys[:4]


def test_missing_expiry_does_not_disambiguate_older_overlapping_plans() -> None:
    frame = pl.DataFrame(
        {
            "instrument_id": [1] * 4,
            "ann_date": [
                date(2018, 4, 10),
                date(2018, 4, 10),
                date(2018, 5, 26),
                date(2018, 6, 8),
            ],
            "stage": ["预案", "预案", "预案", "完成"],
            "expiration_date": [date(2018, 6, 5), date(2018, 6, 7), None, None],
        }
    )
    assert sessionize_repurchase_events(frame)["event_key"].n_unique() == 4
