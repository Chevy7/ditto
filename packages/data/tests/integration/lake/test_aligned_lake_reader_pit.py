"""
6-case temporal topology PIT regression matrix & contract suite for AlignedLakeReader.

Covers local-221 G5B-1 Testing Decisions Seam 1:
1. Friday vs Saturday announcement drift (first_trading_day_strictly_after -> Monday).
2. Prior-period restatement non-regression & semi-annual IPO calendar-quarter lag gaps.
3. April Q1-before-FY dual anchor (q0, q0_ttm) preventing 2-week TTM Null gaps.
4. Margin removal Left Equi-Join preventing zombie balance forward-fill.
5. Event revision/cancellation (repurchase sessionization, earnings forecast upward
   revision), future known unlock_date window, and query_active_events right-clamping.
6. Cross-phase PRE_OPEN spine anti-intraday-peek & ClockBoundError boundary guards.
"""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
from typing import Any, cast

import polars as pl
import pytest
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.lake.cache import LakeHotCache
from ditto_data.lake.corporate_events import sessionize_repurchase_events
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
) -> dict[str, object]:
    return {
        "instrument_id": iid,
        "ticker": f"{iid:06d}.SZ",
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

    writer.write_partition("fin_metrics_ttm", ttm, partition_key="all")

    # POST_CLOSE(Fri): neither Friday nor Saturday filing is visible!
    fri_spine = EvaluationSpine(
        frame=pl.DataFrame({"instrument_id": [1, 2], "trade_date": [fri, fri]}),
        decision_phase=ClockPhase.POST_CLOSE,
    )
    fri_out = qsvc.query_aligned(
        "fin_metrics_ttm",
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
        "fin_metrics_ttm",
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
    writer.write_partition("fin_metrics_ttm", ttm, partition_key="all")
    writer.write_yearly_frame("fin_statements_pit", raw_df)

    # Stock 1 checks on fin_metrics_ttm across May 12 & May 19 restatements
    d_old_restate = date(2026, 5, 12)
    d_yoy_restate = date(2026, 5, 19)
    spine1 = EvaluationSpine(
        frame=pl.DataFrame(
            {"instrument_id": [1, 1], "trade_date": [d_old_restate, d_yoy_restate]}
        ),
        decision_phase=ClockPhase.POST_CLOSE,
    )
    out1 = qsvc.query_aligned(
        "fin_metrics_ttm",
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

    # Stock 2 checks on fin_statements_pit with fiscal_lags=(0, 1, 4):
    # q0 = 2025-12-31; q0 - 1 = 2025-09-30 (missing -> MUST be Null, NOT 2025-06-30!);
    # q0 - 4 = 2024-12-31 (present -> 500.0!).
    spine2 = EvaluationSpine(
        frame=pl.DataFrame({"instrument_id": [2], "trade_date": [date(2026, 4, 1)]}),
        decision_phase=ClockPhase.POST_CLOSE,
    )
    out2 = qsvc.query_aligned(
        "fin_statements_pit",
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
    writer.write_partition("fin_metrics_ttm", ttm, partition_key="all")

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
        "fin_metrics_ttm",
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
                "ticker": ["000001.SZ"],
                "margin_buy_balance": [1.5e9],
                "short_sell_balance": [2.0e7],
                "margin_buy_amount": [5.0e7],
                "short_sell_volume": [10_000.0],
                "is_margin_eligible": [True],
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
    _ref, _cat, writer, qsvc = _make_env(tmp_path)

    # 1. Repurchase lifecycle: Feb plan -> May progress -> Aug cancelled
    rep_df = pl.DataFrame(
        {
            "instrument_id": [1, 1, 1],
            "ticker": ["000001.SZ"] * 3,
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
    writer.write_partition("corp_repurchase_events", rep_df, partition_key="all")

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
    assert active_jun["superseded_date"][1] == date(9999, 12, 31)

    # 2. Earnings forecast: initial loss on Jun 1 -> revised upward to profit on Jun 11
    writer.write_partition(
        "fin_earnings_events",
        pl.DataFrame(
            {
                "instrument_id": [1, 1],
                "ticker": ["000001.SZ", "000001.SZ"],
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
        partition_key="all",
    )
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
    writer.write_partition(
        "corp_share_unlock_events",
        pl.DataFrame(
            {
                "instrument_id": [1],
                "ticker": ["000001.SZ"],
                "ann_date": [date(2024, 6, 3)],
                "unlock_date": [date(2026, 6, 25)],
                "unlock_shares": [2e7],
                "unlock_share_ratio": [0.10],
                "holder_name": ["首发大股东"],
                "share_type": ["首发原股东限售股份"],
            }
        ),
        partition_key="all",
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
        "eq_bars_daily",
        pl.DataFrame(
            {
                "instrument_id": [1, 1, 1],
                "trade_date": [d1, d2, d3],
                "ticker": ["000001.SZ"] * 3,
                "board": ["main"] * 3,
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
                "is_st": [False] * 3,
                "is_limit_up": [False] * 3,
                "is_limit_down": [False] * 3,
                "is_one_word_limit": [False] * 3,
                "adj_status": ["OK"] * 3,
                "source": ["tushare"] * 3,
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
        "eq_bars_daily",
        spine=pre_spine,
        clock=QueryClock.post_close(d3),
        columns=("close",),
    )
    assert aligned["close"].to_list() == [None, 10.2, 11.2]

    # Exceeding clock.as_of_date -> ClockBoundError!
    with pytest.raises(ClockBoundError):
        qsvc.query_aligned(
            "eq_bars_daily",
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
            "eq_bars_daily",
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

    # 3. _intervals strips boundary columns and preserves unsorted spine order
    writer.write_partition(
        "ref_industry_membership_intervals",
        pl.DataFrame(
            {
                "instrument_id": [1, 1, 2],
                "ticker": ["000001.SZ", "000001.SZ", "000002.SZ"],
                "industry_code": ["801780.SI", "801790.SI", "801120.SI"],
                "industry_name": ["银行", "非银金融", "食品饮料"],
                "l1_code": ["801780.SI", "801790.SI", "801120.SI"],
                "l1_name": ["银行", "非银金融", "食品饮料"],
                "effective_from": [
                    date(2025, 1, 1),
                    date(2026, 6, 9),
                    date(2025, 1, 1),
                ],
                "effective_to": [date(2026, 6, 9), date(2026, 6, 20), None],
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
    ind_out = qsvc.query_aligned(
        "ref_industry_membership_intervals",
        spine=unsorted_spine,
        clock=QueryClock.post_close(date(2026, 6, 10)),
    )
    assert ind_out.height == unsorted_spine.frame.height
    assert ind_out["instrument_id"].to_list() == [2, 1, 1]
    assert ind_out["trade_date"].to_list() == [
        date(2026, 6, 10),
        date(2026, 6, 10),
        date(2026, 6, 8),
    ]
    assert ind_out["l1_name"].to_list() == ["食品饮料", "非银金融", "银行"]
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
                "ticker": ["000001.SZ"],
                "pledge_ratio": [0.25],
                "total_shares": [1e9],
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
        "mkt_fx_commodity_bars_daily",
        pl.DataFrame(
            {
                "symbol": ["USDCNH"] * 3,
                "category": ["fx"] * 3,
                "trade_date": [date(2026, 6, 1), date(2026, 6, 2), date(2026, 6, 3)],
                "open": [7.20, 7.21, 7.22],
                "high": [7.25, 7.26, 7.27],
                "low": [7.18, 7.19, 7.20],
                "close": [7.21, 7.22, 7.23],
                "change_rate": [0.001, 0.001, 0.001],
                "volume": [100.0, 200.0, 300.0],
                "source": ["akshare"] * 3,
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
        "mkt_fx_commodity_bars_daily",
        pl.DataFrame(
            {
                "symbol": ["USDCNH", "USDCNH", "USDCNH"],
                "category": ["fx", "fx", "fx"],
                "trade_date": [date(2026, 5, 1), date(2026, 5, 4), date(2026, 5, 5)],
                "open": [7.10, 7.20, 7.25],
                "high": [7.15, 7.25, 7.35],
                "low": [7.05, 7.15, 7.20],
                "close": [7.12, 7.22, 7.30],
                "change_rate": [0.002, 0.014, 0.011],
                "volume": [1.0, 2.0, 3.0],
                "source": ["akshare"] * 3,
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
        "mkt_fx_commodity_bars_daily",
        spine=fx_spine,
        clock=QueryClock.post_close(date(2026, 5, 25)),
        partition_filter={"symbol": "USDCNH"},
        columns=("close",),
    )
    assert fx_out.height == 3
    # May 6 (0d): 7.30; May 12 (6d <= 15d): 7.30; May 25 (19d > 15d): None!
    assert fx_out["close"].to_list() == [7.30, 7.30, None]

    # EventWindowSpec min / max over multiple active unlock events
    writer.write_partition(
        "corp_share_unlock_events",
        pl.DataFrame(
            {
                "instrument_id": [1, 1],
                "ticker": ["000001.SZ", "000001.SZ"],
                "ann_date": [date(2026, 4, 27), date(2026, 4, 28)],
                "unlock_date": [date(2026, 5, 8), date(2026, 5, 11)],
                "unlock_shares": [1e6, 3e6],
                "unlock_share_ratio": [0.02, 0.08],
                "holder_name": ["A", "B"],
                "share_type": ["首发", "定增"],
            }
        ),
        partition_key="all",
    )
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
