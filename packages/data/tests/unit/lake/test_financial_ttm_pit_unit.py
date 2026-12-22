"""PIT and math tests for A-share financial single-quarter & TTM builder."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import polars as pl
import pytest
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.lake.cache import LakeHotCache
from ditto_data.lake.financial_ttm import (
    _as_float,
    build_financial_ttm,
    deduplicate_financial_disclosures,
)
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.reference.store import ReferenceStore
from ditto_kernel.query_clock import QueryClock


def _seed_calendar(store: ReferenceStore, start: date, end: date) -> None:
    days: list[tuple[date, bool]] = []
    cur = start
    while cur <= end:
        days.append((cur, cur.weekday() < 5))
        cur += timedelta(days=1)
    store.upsert_trading_calendar("SSE", days)


@pytest.mark.unit
@pytest.mark.pit
def test_dedup_coalesces_late_nulls_and_records_dq_anomaly(tmp_path: Path) -> None:
    """local-162: late partial receipt must not erase prior non-null fields."""
    cat_store = LakeCatalogStore(tmp_path / "state")
    raw = pl.DataFrame(
        {
            "instrument_id": [1, 1, 1],
            "ticker": ["600015.SH", "600015.SH", "600015.SH"],
            "period_end_date": [date(2024, 12, 31)] * 3,
            "first_ann_date": [date(2025, 4, 25)] * 3,
            "ann_date": [date(2025, 4, 25)] * 3,
            "statement_type": ["income", "income", "income"],
            "report_type": [4, 1, 1],
            "update_flag": [0, 0, 1],
            "total_revenue": [900.0, 1000.0, 1050.0],
            # Latest update_flag=1 receipt arrives with NULL net_profit_parent & eps!
            "operating_profit": [200.0, 220.0, None],
            "net_profit_parent": [150.0, 180.0, None],
            "basic_eps": [1.50, 1.62, None],
            "total_assets": [None, None, None],
            "total_liabilities": [None, None, None],
            "parent_equity": [None, None, None],
            "operating_cash_flow": [None, None, None],
        }
    )

    result = deduplicate_financial_disclosures(raw, catalog_store=cat_store)

    assert result.frame.height == 1
    row = result.frame.to_dicts()[0]
    # Preferred (report_type=1, update_flag=1) value kept where non-null
    assert row["total_revenue"] == pytest.approx(1050.0)
    # Earlier non-null values backfilled instead of erased to NULL!
    assert row["operating_profit"] == pytest.approx(220.0)
    assert row["net_profit_parent"] == pytest.approx(180.0)
    assert row["basic_eps"] == pytest.approx(1.62)
    assert result.erased_field_count == 3
    assert result.erased_fields_by_column == {
        "operating_profit": 1,
        "net_profit_parent": 1,
        "basic_eps": 1,
    }

    anomalies = cat_store.list_dq_anomalies(
        dataset_key="fin_statement_vintages", limit=20
    )
    assert len(anomalies) == 1
    assert anomalies[0].rule_code == "FINANCIAL_NULL_ERASE_BACKFILLED"
    assert "3" in anomalies[0].reason


@pytest.mark.unit
@pytest.mark.pit
def test_financial_ttm_causal_decomposition_and_future_restatement_sentinel(
    tmp_path: Path,
) -> None:
    """Single-quarter Q(q), TTM(q), and YoY must never leak future restatements."""
    store = ReferenceStore(tmp_path / "state")
    cat_store = LakeCatalogStore(tmp_path / "state")
    _seed_calendar(store, date(2024, 1, 1), date(2026, 6, 30))

    # 2024 Q1..FY + 2025 Q1..Q2 normal disclosures + a FUTURE restatement of 2025 Q1
    # announced on 2025-10-20 (AFTER 2025 Q2 was announced on 2025-08-20).
    base_rows = [
        # (end_date, f_ann_date, revenue, op_profit, n_income,
        #  equity, assets, liab, ocf, eps)
        (
            date(2024, 3, 31),
            date(2024, 4, 25),
            100.0,
            20.0,
            10.0,
            500.0,
            1000.0,
            500.0,
            12.0,
            0.10,
        ),
        (
            date(2024, 6, 30),
            date(2024, 8, 20),
            220.0,
            45.0,
            25.0,
            520.0,
            1020.0,
            500.0,
            28.0,
            0.25,
        ),
        (
            date(2024, 9, 30),
            date(2024, 10, 25),
            360.0,
            75.0,
            40.0,
            540.0,
            1040.0,
            500.0,
            45.0,
            0.40,
        ),
        (
            date(2024, 12, 31),
            date(2025, 4, 15),
            500.0,
            110.0,
            60.0,
            560.0,
            1060.0,
            500.0,
            65.0,
            0.60,
        ),
        (
            date(2025, 3, 31),
            date(2025, 4, 28),
            130.0,
            28.0,
            15.0,
            580.0,
            1080.0,
            500.0,
            16.0,
            0.15,
        ),
        # Weekend announcement (Sat 2025-08-23 -> Mon 2025-08-25 PRE_OPEN)
        (
            date(2025, 6, 30),
            date(2025, 8, 23),
            280.0,
            62.0,
            35.0,
            600.0,
            1100.0,
            500.0,
            36.0,
            0.35,
        ),
    ]
    # Future sentinel: restate 2025 Q1 to outrageous 9999.0 announced AFTER 2025 Q2!
    sentinel_row = (
        date(2025, 3, 31),
        date(2025, 10, 20),
        9999.0,
        9999.0,
        9999.0,
        580.0,
        1080.0,
        500.0,
        9999.0,
        99.99,
    )

    def _make_raw(rows: Sequence[tuple[object, ...]]) -> pl.DataFrame:
        return pl.DataFrame(
            {
                "instrument_id": [1] * len(rows),
                "ticker": ["000001.SZ"] * len(rows),
                "period_end_date": [r[0] for r in rows],
                "first_ann_date": [r[1] for r in rows],
                "ann_date": [r[1] for r in rows],
                "statement_type": ["merged"] * len(rows),
                "report_type": [1] * len(rows),
                "update_flag": [0] * len(rows),
                "total_revenue": [r[2] for r in rows],
                "operating_profit": [r[3] for r in rows],
                "net_profit_parent": [r[4] for r in rows],
                "parent_equity": [r[5] for r in rows],
                "total_assets": [r[6] for r in rows],
                "total_liabilities": [r[7] for r in rows],
                "operating_cash_flow": [r[8] for r in rows],
                "basic_eps": [r[9] for r in rows],
            }
        )

    fina_ind = pl.DataFrame(
        {
            "instrument_id": [1, 1, 1, 1],
            "ts_code": ["000001.SZ"] * 4,
            "end_date": [
                date(2024, 6, 30),
                date(2024, 12, 31),
                date(2025, 3, 31),
                date(2025, 6, 30),
            ],
            "ann_date": [
                date(2024, 8, 20),
                date(2025, 4, 15),
                date(2025, 4, 28),
                date(2025, 8, 23),
            ],
            "update_flag": [0, 0, 0, 0],
            "profit_dedt": [22.0, 52.0, 14.0, 32.0],  # YTD yuan
            "fcff": [18.0, 48.0, 10.0, 26.0],  # YTD yuan
            "q_roe": [2.8, 3.5, 2.5, 3.2],  # % -> decimal 0.032
            "q_dtprofit_yoy": [10.0, 15.0, 20.0, 35.0],
            "grossprofit_margin": [30.0, 31.0, 32.0, 33.0],
            "netprofit_margin": [11.0, 12.0, 11.5, 12.5],
            "debt_to_assets": [49.0, 47.0, 46.0, 45.45],
            "current_ratio": [1.8, 1.9, 2.0, 2.1],
            "bps": [5.2, 5.6, 5.8, 6.0],
            "ocfps": [0.28, 0.65, 0.16, 0.36],
        }
    )

    clean = build_financial_ttm(
        _make_raw(base_rows),
        fina_indicator=fina_ind,
        reference_store=store,
        catalog_store=cat_store,
    ).frame
    with_sentinel = build_financial_ttm(
        _make_raw([*base_rows, sentinel_row]),
        fina_indicator=fina_ind,
        reference_store=store,
        catalog_store=cat_store,
    ).frame

    q2_clean = clean.filter(
        (pl.col("period_end_date") == date(2025, 6, 30))
        & (pl.col("first_ann_date") == date(2025, 8, 23))
    ).to_dicts()[0]
    q2_sent = with_sentinel.filter(
        (pl.col("period_end_date") == date(2025, 6, 30))
        & (pl.col("first_ann_date") == date(2025, 8, 23))
    ).to_dicts()[0]

    # Exact hand-calculated ground truth for 2025 Q2:
    # Q2_rev = 280 - 130 = 150.0; TTM_rev = 280 + 500 - 220 = 560.0
    # 2024 Q2_rev = 220 - 100 = 120.0 -> revenue_yoy_q = (150 - 120) / 120 = 0.25
    # Q2_np = 35 - 15 = 20.0; TTM_np = 35 + 60 - 25 = 70.0
    # 2024 Q2_np = 25 - 10 = 15.0 -> net_profit_yoy_q = (20 - 15) / 15 = 1/3
    # deducted_net_profit_ttm = 32 + 52 - 22 = 62.0; fcff_ttm = 26 + 48 - 18 = 56.0
    assert q2_clean["revenue_q"] == pytest.approx(150.0)
    assert q2_clean["revenue_ttm"] == pytest.approx(560.0)
    assert q2_clean["revenue_yoy_q"] == pytest.approx(0.25)
    assert q2_clean["net_profit_q"] == pytest.approx(20.0)
    assert q2_clean["net_profit_ttm"] == pytest.approx(70.0)
    assert q2_clean["net_profit_yoy_q"] == pytest.approx(5.0 / 15.0)
    assert q2_clean["deducted_net_profit_ttm"] == pytest.approx(62.0)
    assert q2_clean["fcff_ttm"] == pytest.approx(56.0)
    assert q2_clean["roe_q"] == pytest.approx(0.032)
    assert q2_clean["gross_margin"] == pytest.approx(0.33)
    # Saturday 2025-08-23 -> Monday 2025-08-25
    assert q2_clean["available_date"] == date(2025, 8, 25)

    # Future sentinel on 2025-10-20 MUST NOT change 2025-08-23 Q2 numbers!
    for key in (
        "revenue_q",
        "revenue_ttm",
        "revenue_yoy_q",
        "net_profit_q",
        "net_profit_ttm",
        "deducted_net_profit_ttm",
        "fcff_ttm",
    ):
        assert q2_sent[key] == pytest.approx(q2_clean[key])

    # Verify round-trip write + QueryClock single business-time anchor (no double lag)
    lake_root = tmp_path / "lake"
    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=cat_store)
    reader = LakePartitionReader(lake_root=lake_root)
    cache = LakeHotCache(reader=reader, catalog_store=cat_store)
    qsvc = LakeQueryService(cache=cache, reference_store=store)
    writer.write_partition("fin_metric_vintages", with_sentinel, partition_key="all")

    # Trading day 2025-04-28 (Mon): hidden at PRE_OPEN & POST_CLOSE (T1.8),
    # visible at PRE_OPEN(Tue 2025-04-29).
    pre_q1 = qsvc.query(
        "fin_metric_vintages", clock=QueryClock.post_close(date(2025, 4, 28))
    )
    assert date(2025, 3, 31) not in pre_q1["period_end_date"].to_list()
    next_q1 = qsvc.query(
        "fin_metric_vintages", clock=QueryClock.pre_open(date(2025, 4, 29))
    )
    assert date(2025, 3, 31) in next_q1["period_end_date"].to_list()

    # Weekend 2025-08-23 (Sat): hidden at Fri POST_CLOSE, visible at Mon PRE_OPEN.
    fri_post = qsvc.query(
        "fin_metric_vintages", clock=QueryClock.post_close(date(2025, 8, 22))
    )
    assert (
        date(2025, 6, 30)
        not in fri_post.filter(pl.col("period_end_date") == date(2025, 6, 30))[
            "period_end_date"
        ].to_list()
    )
    mon_pre = qsvc.query(
        "fin_metric_vintages", clock=QueryClock.pre_open(date(2025, 8, 25))
    )
    assert date(2025, 6, 30) in mon_pre["period_end_date"].to_list()
    # And 2025-10-20 sentinel restatement MUST NOT be visible at 2025-08-25!
    assert date(2025, 10, 20) not in mon_pre["first_ann_date"].to_list()


@pytest.mark.unit
def test_as_float_narrows_supported_types_cleanly() -> None:
    """Standards #3: _as_float narrows bool, int, float, Decimal, str, non-finite."""
    assert _as_float(None) is None
    assert _as_float(True) is None
    assert _as_float(False) is None
    assert _as_float(42) == 42.0
    assert _as_float(3.14) == pytest.approx(3.14)
    assert _as_float(Decimal("12.50")) == pytest.approx(12.5)
    assert _as_float(" 99.25 ") == pytest.approx(99.25)
    assert _as_float("") is None
    assert _as_float("not-a-number") is None
    assert _as_float(float("nan")) is None
    assert _as_float(float("inf")) is None
    assert _as_float(Decimal("NaN")) is None


@pytest.mark.unit
@pytest.mark.pit
def test_prior_period_restatement_refreshes_latest_active_ttm_without_reverting(
    tmp_path: Path,
) -> None:
    """Correctness #8a: restating FY2023 after Q1 2024 refreshes Q1 2024 TTM."""
    store = ReferenceStore(tmp_path / "state")
    cat_store = LakeCatalogStore(tmp_path / "state")
    _seed_calendar(store, date(2023, 1, 1), date(2025, 12, 31))

    raw = pl.DataFrame(
        {
            "instrument_id": [1, 1, 1, 1],
            "ticker": ["000001.SZ"] * 4,
            "period_end_date": [
                date(2023, 3, 31),
                date(2023, 12, 31),
                date(2024, 3, 31),
                # Prior-period restatement of FY2023 announced AFTER Q1 2024!
                date(2023, 12, 31),
            ],
            "first_ann_date": [
                date(2023, 4, 20),
                date(2024, 3, 20),
                date(2024, 4, 25),
                date(2024, 5, 15),
            ],
            "ann_date": [
                date(2023, 4, 20),
                date(2024, 3, 20),
                date(2024, 4, 25),
                date(2024, 5, 15),
            ],
            "statement_type": ["merged"] * 4,
            "report_type": [1, 1, 1, 1],
            "update_flag": [0, 0, 0, 1],
            "total_revenue": [100.0, 400.0, 120.0, 450.0],
            "operating_profit": [20.0, 80.0, 25.0, 95.0],
            "net_profit_parent": [10.0, 40.0, 15.0, 50.0],
            "parent_equity": [500.0, 520.0, 530.0, 525.0],
            "total_assets": [1000.0, 1020.0, 1030.0, 1025.0],
            "total_liabilities": [500.0, 500.0, 500.0, 500.0],
            "operating_cash_flow": [12.0, 48.0, 16.0, 55.0],
            "basic_eps": [0.10, 0.40, 0.15, 0.50],
        }
    )

    ttm = build_financial_ttm(raw, reference_store=store, catalog_store=cat_store).frame
    lake_root = tmp_path / "lake"
    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=cat_store)
    reader = LakePartitionReader(lake_root=lake_root)
    qsvc = LakeQueryService(
        cache=LakeHotCache(reader=reader, catalog_store=cat_store),
        reference_store=store,
    )
    writer.write_partition("fin_metric_vintages", ttm, partition_key="all")

    # Future sentinel: at 2024-05-15 POST_CLOSE (T1.8), Q1 2024 TTM stays 420.0
    before = qsvc.query(
        "fin_metric_vintages", clock=QueryClock.post_close(date(2024, 5, 15))
    ).sort(["available_date", "period_end_date"])
    last_before = before.tail(1).to_dicts()[0]
    assert last_before["period_end_date"] == date(2024, 3, 31)
    assert last_before["revenue_ttm"] == pytest.approx(420.0)
    assert last_before["net_profit_ttm"] == pytest.approx(45.0)

    # At 2024-05-16 PRE_OPEN: sorting by (available_date, period_end_date) must not
    # revert backward to FY2023; latest row must be refreshed Q1 2024 (470)!
    after = qsvc.query(
        "fin_metric_vintages", clock=QueryClock.pre_open(date(2024, 5, 16))
    ).sort(["available_date", "period_end_date"])
    last_after = after.tail(1).to_dicts()[0]
    assert last_after["available_date"] == date(2024, 5, 16)
    assert last_after["period_end_date"] == date(2024, 3, 31)
    assert last_after["revenue_ttm"] == pytest.approx(470.0)
    assert last_after["net_profit_ttm"] == pytest.approx(55.0)


@pytest.mark.unit
@pytest.mark.pit
def test_standalone_late_fina_indicator_is_drained_and_emitted_causally(
    tmp_path: Path,
) -> None:
    """Correctness #8b: fina_indicator announced after last raw statement is emitted."""
    store = ReferenceStore(tmp_path / "state")
    cat_store = LakeCatalogStore(tmp_path / "state")
    _seed_calendar(store, date(2024, 1, 1), date(2025, 12, 31))

    raw = pl.DataFrame(
        {
            "instrument_id": [1],
            "ticker": ["000001.SZ"],
            "period_end_date": [date(2024, 3, 31)],
            "first_ann_date": [date(2024, 4, 25)],
            "ann_date": [date(2024, 4, 25)],
            "statement_type": ["merged"],
            "report_type": [1],
            "update_flag": [0],
            "total_revenue": [120.0],
            "operating_profit": [25.0],
            "net_profit_parent": [15.0],
            "parent_equity": [500.0],
            "total_assets": [1000.0],
            "total_liabilities": [500.0],
            "operating_cash_flow": [16.0],
            "basic_eps": [0.15],
        }
    )
    # Arrives strictly later than last raw disclosure (Mon 2024-05-06)
    fina = pl.DataFrame(
        {
            "instrument_id": [1],
            "ts_code": ["000001.SZ"],
            "end_date": [date(2024, 3, 31)],
            "ann_date": [date(2024, 5, 6)],
            "update_flag": [0],
            "profit_dedt": [14.0],
            "fcff": [11.0],
            "q_roe": [4.5],
            "bps": [6.25],
        }
    )

    ttm = build_financial_ttm(
        raw, fina_indicator=fina, reference_store=store, catalog_store=cat_store
    ).frame
    lake_root = tmp_path / "lake"
    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=cat_store)
    reader = LakePartitionReader(lake_root=lake_root)
    qsvc = LakeQueryService(
        cache=LakeHotCache(reader=reader, catalog_store=cat_store),
        reference_store=store,
    )
    writer.write_partition("fin_metric_vintages", ttm, partition_key="all")

    # At 2024-05-06 POST_CLOSE (T1.8): late fina_indicator MUST NOT leak!
    pre = qsvc.query(
        "fin_metric_vintages", clock=QueryClock.post_close(date(2024, 5, 6))
    ).sort(["available_date", "period_end_date"])
    assert pre.height == 1
    assert pre.to_dicts()[0]["deducted_net_profit_q"] is None
    assert pre.to_dicts()[0]["bps"] is None

    # At 2024-05-07 PRE_OPEN: drained fina_indicator row merges with raw fields
    post = qsvc.query(
        "fin_metric_vintages", clock=QueryClock.pre_open(date(2024, 5, 7))
    ).sort(["available_date", "period_end_date"])
    assert post.height == 2
    latest = post.tail(1).to_dicts()[0]
    assert latest["available_date"] == date(2024, 5, 7)
    assert latest["period_end_date"] == date(2024, 3, 31)
    assert latest["revenue_q"] == pytest.approx(120.0)
    assert latest["deducted_net_profit_q"] == pytest.approx(14.0)
    assert latest["roe_q"] == pytest.approx(0.045)
    assert latest["bps"] == pytest.approx(6.25)
