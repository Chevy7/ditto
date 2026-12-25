"""Application-layer unit tests for local-214 (catchup, doctor, B3, events)."""

from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import polars as pl
import pytest
from ditto_application.processes.backtest_lake import load_lake_cash_dividends
from ditto_application.processes.execution.signal_readiness_gate import (
    _load_daily_closes_by_date,
)
from ditto_apps.jobs.scheduler import (
    EmbeddedWaveScheduler,
    SchedulerOptions,
    WaveExecutionOutcome,
)
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.ingestion.doctor import DataLakeDoctor
from ditto_data.ingestion.wave_catchup import (
    SHANGHAI_TZ,
    WaveCatchupProbe,
)
from ditto_data.ingestion.wave_scheduler import (
    DataLakeWaveScheduler,
    WaveTaskPayload,
)
from ditto_data.ingestion.waves import WAVE_DEFINITIONS, WaveName
from ditto_data.lake.cache import LakeHotCache
from ditto_data.lake.contracts import build_parquet_lineage_metadata
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.schemas import LAKE_SCHEMAS
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.reference.store import ReferenceStore
from ditto_data.services.lake_market import LakeMarketReader
from ditto_kernel.query_clock import QueryClock
from ditto_kernel.reference import InstrumentMasterRow


def _seed_calendar(store: ReferenceStore, start: date, end: date) -> None:
    days: list[tuple[date, bool]] = []
    cur = start
    while cur <= end:
        days.append((cur, cur.weekday() < 5))
        cur += timedelta(days=1)
    store.upsert_trading_calendar("SSE", days)


@pytest.mark.unit
def test_t22_weekly_and_monthly_wakeup_catchup_and_non_core_wave1_unblock(
    tmp_path: Path,
) -> None:
    """Weekend sleep catches weekly/monthly; non-core wave1 still allows wave2."""
    ref_store = ReferenceStore(tmp_path / "state")
    ref_store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=300001,
                vendor_code="000300.SH",
                ticker="000300",
                name="沪深300",
                asset_class="index",
                exchange="SSE",
            )
        ]
    )
    cat_store = LakeCatalogStore(tmp_path / "state")
    # 2026-06-06 is the first Saturday of June 2026!
    _seed_calendar(ref_store, date(2026, 6, 1), date(2026, 6, 15))
    probe = WaveCatchupProbe(
        reference_store=ref_store,
        catalog_store=cat_store,
        state_root=tmp_path / "state",
    )

    assert WAVE_DEFINITIONS["weekly"].schedule_time_shanghai == "Sat 07:00"
    assert "macro_us_indicator_vintages" in WAVE_DEFINITIONS["weekly"].datasets
    assert "fx_bar_daily" in WAVE_DEFINITIONS["weekly"].datasets
    assert "commodity_spot_bar_daily" in WAVE_DEFINITIONS["weekly"].datasets
    assert "idx_global_bar_daily" in WAVE_DEFINITIONS["weekly"].datasets
    assert WAVE_DEFINITIONS["wave2"].retries_failed_daily is True

    # Monday 2026-06-08 09:00 after weekend sleep across First Sat 2026-06-06.
    mon_0900 = datetime(2026, 6, 8, 9, 0, tzinfo=SHANGHAI_TZ)
    plan = probe.plan_catchup(mon_0900)
    assert ("weekly", date(2026, 6, 6)) in plan.catchup_items
    assert ("monthly", date(2026, 6, 6)) in plan.catchup_items

    # Non-core wave1 failure (index_futures_basis) must NOT defer same-day wave2!
    clock = [datetime(2026, 6, 8, 21, 0, tzinfo=SHANGHAI_TZ)]
    dispatched: list[tuple[WaveName, date]] = []

    def _non_core_fail_runner(
        wave: WaveName, target_date: date
    ) -> WaveExecutionOutcome:
        dispatched.append((wave, target_date))
        iso = clock[0].isoformat()
        if wave == "wave1" and target_date == date(2026, 6, 8):
            return WaveExecutionOutcome(
                wave=wave,
                target_date=target_date.isoformat(),
                status="failed",
                started_at=iso,
                finished_at=iso,
                duration_ms=5.0,
                failed_datasets=("fut_index_basis_daily",),
                error_message="index_futures_basis failed",
            )
        return WaveExecutionOutcome(
            wave=wave,
            target_date=target_date.isoformat(),
            status="success",
            started_at=iso,
            finished_at=iso,
            duration_ms=5.0,
        )

    sched = EmbeddedWaveScheduler(
        state_root=tmp_path,
        catchup_probe=probe,
        wave_runner=_non_core_fail_runner,
        clock=lambda: clock[0],
        options=SchedulerOptions(auto_catchup=False, run_in_subprocess=False),
    )
    asyncio.run(sched.reconcile_due_waves(reason="wakeup"))
    assert ("wave1", date(2026, 6, 8)) in dispatched
    assert ("wave2", date(2026, 6, 8)) in dispatched


@pytest.mark.unit
def test_t22_wave_scheduler_selective_retry_skips_already_succeeded_tables(
    tmp_path: Path,
) -> None:
    """Retry of partially failed wave skips already-ready datasets on target_date."""
    ref_store = ReferenceStore(tmp_path / "state")
    ref_store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=300001,
                vendor_code="000300.SH",
                ticker="000300",
                name="沪深300",
                asset_class="index",
                exchange="SSE",
            )
        ]
    )
    cat_store = LakeCatalogStore(tmp_path / "state")
    day = date(2026, 6, 12)
    _seed_calendar(ref_store, date(2026, 6, 1), date(2026, 6, 30))
    writer = LakePartitionWriter(lake_root=tmp_path / "lake", catalog_store=cat_store)
    reader = LakePartitionReader(tmp_path / "lake")

    call_counts = {"idx_bar_daily": 0, "idx_valuation_daily": 0}
    fail_val = [True]

    def _index_daily_handler(d: date) -> WaveTaskPayload:
        call_counts["idx_bar_daily"] += 1
        return WaveTaskPayload(
            frame=pl.DataFrame(
                {
                    "instrument_id": [300001],
                    "trade_date": [d],
                    "open": [4000.0],
                    "high": [4010.0],
                    "low": [3990.0],
                    "close": [4005.0],
                    "pre_close": [4000.0],
                    "volume": [1e8],
                    "amount": [1e11],
                    "change_rate": [0.00125],
                }
            ),
            partition_key=str(d.year),
        )

    def _index_val_handler(d: date) -> WaveTaskPayload:
        call_counts["idx_valuation_daily"] += 1
        if fail_val[0]:
            raise RuntimeError("transient valuation error")
        return WaveTaskPayload(
            frame=pl.DataFrame(
                {
                    "instrument_id": [300001],
                    "trade_date": [d],
                    "available_date": [d + timedelta(days=1)],
                    "total_market_cap": [1e13],
                    "float_market_cap": [8e12],
                    "pe": [12.0],
                    "pe_ttm": [12.5],
                    "pb": [1.4],
                    "turnover_rate": [0.005],
                }
            ),
            partition_key=str(d.year),
        )

    scheduler = DataLakeWaveScheduler(
        reference_store=ref_store,
        catalog_store=cat_store,
        lake_writer=writer,
        lake_reader=reader,
        task_handlers={
            "idx_bar_daily": _index_daily_handler,
            "idx_valuation_daily": _index_val_handler,
        },
    )

    # First run: index_daily succeeds, index_valuation fails.
    r1 = scheduler.run_wave("wave1", target_date=day)
    assert "idx_valuation_daily" in r1.failed_datasets
    assert call_counts == {"idx_bar_daily": 1, "idx_valuation_daily": 1}

    # Retry run: index_daily MUST NOT be re-fetched; only index_valuation retries!
    fail_val[0] = False
    r2 = scheduler.run_wave("wave1", target_date=day)
    assert not r2.failed_datasets
    assert call_counts == {"idx_bar_daily": 1, "idx_valuation_daily": 2}


@pytest.mark.unit
def test_t22_doctor_reconcile_catalog_repairs_drifted_checksum_and_watermark(
    tmp_path: Path,
) -> None:
    """Doctor --reconcile-catalog repairs drifted checksums and watermarks."""
    ref_store = ReferenceStore(tmp_path / "state")
    ref_store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=300001,
                vendor_code="000300.SH",
                ticker="000300",
                name="沪深300",
                asset_class="index",
                exchange="SSE",
            )
        ]
    )
    cat_store = LakeCatalogStore(tmp_path / "state")
    lake_root = tmp_path / "lake"
    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=cat_store)
    reader = LakePartitionReader(lake_root)

    df = pl.DataFrame(
        {
            "instrument_id": [300001],
            "trade_date": [date(2026, 6, 11)],
            "open": [4000.0],
            "high": [4010.0],
            "low": [3990.0],
            "close": [4005.0],
            "pre_close": [4000.0],
            "volume": [1e8],
            "amount": [1e11],
            "change_rate": [0.00125],
        }
    )
    writer.write_partition("idx_bar_daily", df, partition_key="2026")

    # Simulate power-loss drift: Parquet advances to 06-12 without catalog commit.
    part_path = lake_root / "idx" / "bar_daily" / "2026.parquet"
    df_updated = pl.concat(
        [
            df,
            df.with_columns(pl.lit(date(2026, 6, 12)).alias("trade_date")),
        ]
    )
    df_updated.write_parquet(
        part_path,
        metadata=build_parquet_lineage_metadata("idx_bar_daily"),
    )

    doctor = DataLakeDoctor(
        lake_reader=reader, reference_store=ref_store, catalog_store=cat_store
    )
    before = doctor.run()
    assert before.ok is False
    assert len(before.parquet_errors) >= 1

    after = doctor.run(reconcile_catalog=True)
    assert after.ok is True
    assert not after.parquet_errors
    wm = cat_store.get_watermark("idx_bar_daily")
    assert wm is not None
    assert wm.latest_business_date == date(2026, 6, 12)
    assert wm.row_count == 2


@pytest.mark.unit
def test_t22_b3_load_daily_closes_fails_closed_on_lake_query_exception() -> None:
    """local-206 B3: lake_query.query error propagates instead of fake 0.0 drawdown."""

    class _BrokenLake:
        def query(self, dataset: str, **kwargs: Any) -> pl.DataFrame:
            del kwargs
            raise OSError(f"corrupt parquet in {dataset}")

    with pytest.raises(OSError, match="corrupt parquet"):
        _load_daily_closes_by_date(
            cast(LakeQueryService, _BrokenLake()),
            instrument_ids=[101],
            start_date=date(2026, 6, 1),
            clock=QueryClock.post_close(date(2026, 6, 12)),
        )


@pytest.mark.unit
def test_t23_etf_dividend_backtest_loader_strictly_filters_implemented_only(
    tmp_path: Path,
) -> None:
    """load_lake_cash_dividends(asset_class='etf') ignores non-'实施' proposals."""
    ref_store = ReferenceStore(tmp_path / "state")
    ref_store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=300001,
                vendor_code="000300.SH",
                ticker="000300",
                name="沪深300",
                asset_class="index",
                exchange="SSE",
            )
        ]
    )
    cat_store = LakeCatalogStore(tmp_path / "state")
    _seed_calendar(ref_store, date(2026, 6, 1), date(2026, 6, 30))
    ref_store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=2001,
                vendor_code="510300.SH",
                ticker="510300",
                name="沪深300ETF",
                asset_class="etf",
                exchange="SSE",
            )
        ]
    )
    writer = LakePartitionWriter(lake_root=tmp_path / "lake", catalog_store=cat_store)
    div_df = pl.DataFrame(
        {
            "instrument_id": [2001, 2001],
            "ann_date": [date(2026, 6, 5), date(2026, 6, 8)],
            "available_date": [date(2026, 6, 8), date(2026, 6, 9)],
            "event_key": ["ed-1", "ed-2"],
            "is_cancelled": [False, False],
            "superseded_date": [date(9999, 12, 31), date(9999, 12, 31)],
            "stage": ["预案", "实施"],
            "ex_date": [date(2026, 6, 10), date(2026, 6, 12)],
            "record_date": [date(2026, 6, 9), date(2026, 6, 11)],
            "pay_date": [date(2026, 6, 11), date(2026, 6, 15)],
            "cash_div_per_unit": [0.99, 0.05],
        }
    )
    writer.write_partition("etf_dividend_events", div_df, partition_key="all")

    lake_query = LakeQueryService(
        cache=LakeHotCache(
            reader=LakePartitionReader(tmp_path / "lake"), catalog_store=cat_store
        ),
        reference_store=ref_store,
    )
    market = LakeMarketReader(
        lake_query=lake_query, reference_store=ref_store, catalog_store=cat_store
    )
    dists = load_lake_cash_dividends(
        market,
        asset_class="etf",
        clock=QueryClock.post_close(date(2026, 6, 15)),
        start=date(2026, 6, 1),
        end=date(2026, 6, 30),
        instrument_ids=[2001],
    )
    assert len(dists) == 1
    assert dists[0].ex_date == date(2026, 6, 12)
    assert float(dists[0].gross_per_share) == pytest.approx(0.05)
    assert LAKE_SCHEMAS["etf_dividend_events"]["stage"] == pl.String


@pytest.mark.unit
@pytest.mark.pit
def test_review_regressions_pledge_filter_etf_preopen_doctor_forward_and_alerts(
    tmp_path: Path,
) -> None:
    """Correctness #1, #2, #8, #10 & Spec (a)#3: pledge filter, ETF PRE_OPEN, doctor."""
    from ditto_application.processes.alerts.evaluators import _extract_share_float_rows
    from ditto_application.queries.pledge_history import read_pledge_history
    from ditto_features.market_context.etf_rotation import resolve_lagged_etf_premium

    ref_store = ReferenceStore(tmp_path / "state")
    ref_store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=300001,
                vendor_code="000300.SH",
                ticker="000300",
                name="沪深300",
                asset_class="index",
                exchange="SSE",
            )
        ]
    )
    cat_store = LakeCatalogStore(tmp_path / "state")
    _seed_calendar(ref_store, date(2026, 6, 1), date(2026, 6, 30))
    lake_root = tmp_path / "lake"
    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=cat_store)
    reader = LakePartitionReader(lake_root)

    # #2: margin rows in eq_margin_daily MUST NOT pollute read_pledge_history!
    writer.write_partition(
        "corp_equity_pledge_weekly",
        pl.DataFrame(
            {
                "instrument_id": [101],
                "trade_date": [date(2026, 6, 12)],
                "available_date": [date(2026, 6, 15)],
                "pledge_ratio": [0.25],
            }
        ),
        partition_key="2026",
    )
    writer.write_partition(
        "eq_margin_daily",
        pl.DataFrame(
            {
                "instrument_id": [101, 101],
                "trade_date": [date(2026, 6, 12), date(2026, 6, 15)],
                "available_date": [date(2026, 6, 15), date(2026, 6, 16)],
                "margin_buy_balance": [None, None],
                "short_sell_balance": [None, None],
                "margin_buy_amount": [None, None],
                "short_sell_volume": [None, None],
            }
        ),
        partition_key="2026",
    )
    lake_query = LakeQueryService(
        cache=LakeHotCache(reader=reader, catalog_store=cat_store),
        reference_store=ref_store,
    )
    market = LakeMarketReader(
        lake_query=lake_query, reference_store=ref_store, catalog_store=cat_store
    )
    pledge_hist = read_pledge_history(
        market, 101, QueryClock.pre_open(date(2026, 6, 16))
    )
    assert pledge_hist.height == 1
    assert pledge_hist["report_date"][0] == date(2026, 6, 12)
    assert pledge_hist["pledge_ratio"][0] == pytest.approx(0.25)

    # #8: Domestic ETF queried at PRE_OPEN(06-16) keeps 06-15 visible NAV!
    writer.write_partition(
        "etf_nav_daily",
        pl.DataFrame(
            {
                "instrument_id": [2001, 2001],
                "trade_date": [date(2026, 6, 12), date(2026, 6, 15)],
                "available_date": [date(2026, 6, 15), date(2026, 6, 16)],
                "unit_nav": [1.45, 1.50],
                "accum_nav": [1.45, 1.50],
                "fund_shares": [1e7, 1e7],
                "share_available_date": [date(2026, 6, 15), date(2026, 6, 16)],
            }
        ),
        partition_key="2026",
    )
    preopen_clock = QueryClock.pre_open(date(2026, 6, 16))
    etf_rows = (
        lake_query.query("etf_nav_daily", clock=preopen_clock, instrument_ids=[2001])
        .sort("trade_date")
        .to_dicts()
    )
    nav_as_of, lagged_prem = resolve_lagged_etf_premium(
        etf_rows,
        latest_close=1.515,
        latest_trade_date=date(2026, 6, 15),
        existing_lagged_premium=None,
        clock=preopen_clock,
    )
    assert nav_as_of == date(2026, 6, 15)
    assert lagged_prem is None

    # #10: Doctor reconcile repairs FORWARD-drifted watermark (06-15 -> 06-12).
    part_path = lake_root / "etf" / "nav_daily" / "2026.parquet"
    pl.read_parquet(part_path).filter(
        pl.col("trade_date") <= date(2026, 6, 12)
    ).write_parquet(
        part_path,
        metadata=build_parquet_lineage_metadata("etf_nav_daily"),
    )
    doctor = DataLakeDoctor(
        lake_reader=reader, reference_store=ref_store, catalog_store=cat_store
    )
    reconcile_res = doctor.reconcile_catalog()
    assert "etf_nav_daily" in reconcile_res.repaired_datasets
    wm = cat_store.get_watermark("etf_nav_daily")
    assert wm is not None
    assert wm.latest_business_date == date(2026, 6, 12)

    # Spec (a) #3: share_float alerts aggregate multiple holders on same float_date.
    unlock_rows = _extract_share_float_rows(
        pl.DataFrame(
            {
                "instrument_id": [101, 101],
                "ticker": ["000001.SZ", "000001.SZ"],
                "ann_date": [date(2026, 6, 1), date(2026, 6, 1)],
                "unlock_date": [date(2026, 6, 18), date(2026, 6, 18)],
                "unlock_shares": [100000.0, 200000.0],
                "unlock_share_ratio": [0.01, 0.02],
                "holder_name": ["股东A", "股东B"],
                "share_type": ["首发原股东限售股份", "定向增发机构配售股份"],
            }
        )
    )
    assert len(unlock_rows) == 1
    assert "3.00%" in unlock_rows[0][3]


@pytest.mark.unit
def test_edge_branches_wave_scheduler_doctor_corrupt_and_helpers(
    tmp_path: Path,
) -> None:
    """Cover remaining Batch B branches in waves, scheduler, doctor, and helpers."""
    from ditto_apps.jobs.scheduler import _collect_blocked_wave2_dates
    from ditto_data.ingestion.wave_scheduler import WaveSchedulerHooks
    from ditto_data.ingestion.waves import wave1_failure_blocks_wave2
    from ditto_features.market_context.etf_rotation import latest_visible_etf_nav

    # data_lake_waves & scheduler edge inputs
    assert wave1_failure_blocks_wave2(None) is True
    assert wave1_failure_blocks_wave2(()) is True
    assert wave1_failure_blocks_wave2(("fut_index_basis_daily",)) is False
    assert (
        _collect_blocked_wave2_dates(
            {
                "failed_waves": {"badkey": {}, "wave2::2026-06-12": {}},
                "retry_waves": "not-a-dict",
            },
            frozenset({("wave1", "2026-06-12")}),
        )
        == set()
    )

    # latest_visible_etf_nav skips nav_available_date >= clock.as_of_date
    assert latest_visible_etf_nav(
        [
            {
                "nav_as_of_date": date(2026, 6, 12),
                "nav_available_date": date(2026, 6, 15),
                "unit_nav": 1.2,
            }
        ],
        clock=QueryClock.post_close(date(2026, 6, 15)),
    ) == (None, None)

    # doctor reconcile handles corrupt parquet gracefully (records error)
    ref_store = ReferenceStore(tmp_path / "state")
    ref_store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=300001,
                vendor_code="000300.SH",
                ticker="000300",
                name="沪深300",
                asset_class="index",
                exchange="SSE",
            )
        ]
    )
    cat_store = LakeCatalogStore(tmp_path / "state")
    lake_root = tmp_path / "lake"
    corrupt_path = lake_root / "idx" / "bar_daily" / "2026.parquet"
    corrupt_path.parent.mkdir(parents=True, exist_ok=True)
    corrupt_path.write_bytes(b"not-a-valid-parquet-file")
    reader = LakePartitionReader(lake_root)
    doctor = DataLakeDoctor(
        lake_reader=reader, reference_store=ref_store, catalog_store=cat_store
    )
    res = doctor.reconcile_catalog()
    assert len(res.errors) == 1
    assert "idx_bar_daily/2026" in res.errors[0]

    # wave_scheduler hooks.refetch_instrument & _load_dividend_ex_dates_for_gate(etf)
    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=cat_store)
    writer.write_partition(
        "etf_dividend_events",
        pl.DataFrame(
            {
                "instrument_id": [2001],
                "ann_date": [date(2026, 6, 5)],
                "available_date": [date(2026, 6, 8)],
                "event_key": ["ed-3"],
                "is_cancelled": [False],
                "superseded_date": [date(9999, 12, 31)],
                "stage": ["实施"],
                "ex_date": [date(2026, 6, 12)],
                "record_date": [date(2026, 6, 11)],
                "pay_date": [date(2026, 6, 15)],
                "cash_div_per_unit": [0.05],
            }
        ),
        partition_key="all",
    )
    sched = DataLakeWaveScheduler(
        reference_store=ref_store,
        catalog_store=cat_store,
        lake_writer=writer,
        lake_reader=reader,
        task_handlers={},
    ).with_hooks(WaveSchedulerHooks(refetch_instrument=lambda _code: pl.DataFrame()))
    etf_ex = sched._load_dividend_ex_dates_for_gate("etf_bar_daily")
    assert etf_ex is not None
    assert etf_ex["ex_date"].to_list() == [date(2026, 6, 12)]
