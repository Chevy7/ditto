"""Fault-injection tests for ingestion DAG, write gates, catchup & hole healing."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from pathlib import Path

import polars as pl
import pytest
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.ingestion.bootstrap import BootstrapSources, DataLakeBootstrap
from ditto_data.ingestion.doctor import DataLakeDoctor
from ditto_data.ingestion.hole_healer import DataLakeHoleHealer
from ditto_data.ingestion.wave_catchup import SHANGHAI_TZ, WaveCatchupProbe
from ditto_data.ingestion.wave_scheduler import (
    DataLakeWaveScheduler,
    WaveSchedulerHooks,
    WaveTaskPayload,
)
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.writer import (
    HistoricalTamperError,
    LakePartitionWriter,
    LakeWriteOptions,
)
from ditto_data.quality.lake_dq_gate import (
    CompanionCoverageDeficitError,
    LakeDQEvaluationOptions,
    LakeDQGateService,
)
from ditto_data.reference.store import ReferenceStore
from ditto_data.services.lake_runtime import build_lake_wave3_handlers
from ditto_data.sources.bond.cn_bond_yield import CnBondYieldProvider
from ditto_kernel.reference import InstrumentMasterRow


def _seed_weekdays(store: ReferenceStore, start: date, end: date) -> list[date]:
    rows: list[tuple[date, bool]] = []
    open_days: list[date] = []
    cur = start
    while cur <= end:
        is_open = cur.weekday() < 5
        rows.append((cur, is_open))
        if is_open:
            open_days.append(cur)
        cur += timedelta(days=1)
    store.upsert_trading_calendar("SSE", rows)
    return open_days


def _seed_instruments(store: ReferenceStore, count: int = 10) -> None:
    store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=i,
                vendor_code=f"{i:06d}.SZ",
                ticker=f"{i:06d}",
                name=f"Stock-{i}",
                asset_class="stock",
                exchange="SZSE",
                list_date=date(2010, 1, 1),
            )
            for i in range(1, count + 1)
        ]
    )


def _eq_bar_frame(
    day: date,
    ids: list[int],
    *,
    close: float = 10.0,
    adj_factor: float = 1.0,
    suspended_ids: set[int] | None = None,
) -> pl.DataFrame:
    susp = suspended_ids or set()
    return pl.DataFrame(
        {
            "instrument_id": ids,
            "trade_date": [day] * len(ids),
            "open": [close] * len(ids),
            "high": [close * 1.02] * len(ids),
            "low": [close * 0.98] * len(ids),
            "close": [close] * len(ids),
            "pre_close": [close] * len(ids),
            "volume": [0.0 if i in susp else 1000.0 for i in ids],
            "amount": [0.0 if i in susp else 10000.0 for i in ids],
            "adj_factor": [adj_factor] * len(ids),
            "up_limit": [close * 1.1] * len(ids),
            "down_limit": [close * 0.9] * len(ids),
            "limit_rule": ["NORMAL"] * len(ids),
            "is_suspended": [i in susp for i in ids],
            "adj_status": ["OK"] * len(ids),
        }
    )


def _eq_valuation_frame(day: date, ids: list[int]) -> pl.DataFrame:
    return pl.DataFrame(
        {
            "instrument_id": ids,
            "trade_date": [day] * len(ids),
            "pe": [10.0] * len(ids),
            "pe_ttm": [10.0] * len(ids),
            "pb": [1.5] * len(ids),
            "ps": [2.0] * len(ids),
            "ps_ttm": [2.0] * len(ids),
            "dividend_yield": [0.03] * len(ids),
            "dividend_yield_ttm": [0.03] * len(ids),
            "total_market_cap": [1e10] * len(ids),
            "float_market_cap": [8e9] * len(ids),
            "free_float_shares": [1e9] * len(ids),
            "free_float_turnover_rate": [0.02] * len(ids),
            "volume_ratio": [1.0] * len(ids),
        }
    )


def _etf_bar_frame(day: date, ids: list[int]) -> pl.DataFrame:
    return pl.DataFrame(
        {
            "instrument_id": ids,
            "trade_date": [day] * len(ids),
            "open": [1.0] * len(ids),
            "high": [1.02] * len(ids),
            "low": [0.98] * len(ids),
            "close": [1.01] * len(ids),
            "pre_close": [1.0] * len(ids),
            "volume": [5000.0] * len(ids),
            "amount": [5050.0] * len(ids),
            "adj_factor": [1.0] * len(ids),
            "up_limit": [1.1] * len(ids),
            "down_limit": [0.9] * len(ids),
            "limit_source": ["EXCHANGE"] * len(ids),
            "adj_status": ["OK"] * len(ids),
        }
    )


def _etf_nav_frame(day: date, ids: list[int]) -> pl.DataFrame:
    return pl.DataFrame(
        {
            "instrument_id": ids,
            "trade_date": [day] * len(ids),
            "available_date": [day + timedelta(days=1)] * len(ids),
            "unit_nav": [1.01] * len(ids),
            "accum_nav": [1.05] * len(ids),
            "accum_div": [0.04] * len(ids),
            "net_asset": [1e8] * len(ids),
            "total_net_asset": [1e8] * len(ids),
            "nav_lag_days": [1] * len(ids),
        }
    )


@pytest.mark.parametrize("max_workers", [1, 3])
def test_hard_dependency_failure_blocks_downstream_without_advancing_watermark(
    tmp_path: Path,
    max_workers: int,
) -> None:
    """When fin_statement_vintages fails, fin_metric_vintages is 100% skipped."""
    ref_store = ReferenceStore(tmp_path)
    cat_store = LakeCatalogStore(tmp_path)
    _seed_weekdays(ref_store, date(2026, 6, 1), date(2026, 6, 10))
    writer = LakePartitionWriter(
        lake_root=tmp_path / "lake",
        catalog_store=cat_store,
        reference_store=ref_store,
    )
    metric_called = [False]

    def _fail_fin(_day: date) -> WaveTaskPayload:
        raise RuntimeError("upstream financial statement timeout")

    def _metric_handler(_day: date) -> WaveTaskPayload:
        metric_called[0] = True
        return WaveTaskPayload(frame=pl.DataFrame(), partition_key="all")

    scheduler = DataLakeWaveScheduler(
        reference_store=ref_store,
        catalog_store=cat_store,
        lake_writer=writer,
        task_handlers={
            "fin_statement_vintages": _fail_fin,
            "fin_metric_vintages": _metric_handler,
        },
    ).with_hooks(WaveSchedulerHooks(max_workers=max_workers))

    report = scheduler.run_wave(
        "wave2",
        target_date=date(2026, 6, 5),
        only_datasets=("fin_statement_vintages", "fin_metric_vintages"),
    )
    outcomes = {o.dataset_key: o for o in report.outcomes}
    assert outcomes["fin_statement_vintages"].status == "failed"
    assert outcomes["fin_metric_vintages"].status == "skipped"
    assert (
        outcomes["fin_metric_vintages"].error_message
        == "BLOCKED_BY_UPSTREAM:fin_statement_vintages"
    )
    assert metric_called[0] is False
    assert cat_store.get_watermark("fin_metric_vintages") is None


def test_cross_wave_hard_dep_soft_dep_degradation_and_c0_to_c3_priority(
    tmp_path: Path,
) -> None:
    """Verify cross-wave hard block, soft dep degraded badge, and C0->C3 queue order."""
    ref_store = ReferenceStore(tmp_path)
    cat_store = LakeCatalogStore(tmp_path)
    _seed_weekdays(ref_store, date(2026, 6, 1), date(2026, 6, 10))
    _seed_instruments(ref_store, 2)
    writer = LakePartitionWriter(
        lake_root=tmp_path / "lake",
        catalog_store=cat_store,
        reference_store=ref_store,
    )
    target = date(2026, 6, 5)
    execution_order: list[str] = []

    def _record_skip(ds: str) -> WaveTaskPayload:
        execution_order.append(ds)
        return WaveTaskPayload(
            frame=pl.DataFrame(), partition_key="all", optional_skip=True
        )

    # 1. C0 -> C1 -> C2 -> C3 strict ready-queue priority order (max_workers=1)
    prio_scheduler = DataLakeWaveScheduler(
        reference_store=ref_store,
        catalog_store=cat_store,
        lake_writer=writer,
        task_handlers={
            "eq_dragon_tiger_seat_daily": lambda _d: _record_skip(
                "eq_dragon_tiger_seat_daily"
            ),  # C3
            "idx_global_bar_daily": lambda _d: _record_skip(
                "idx_global_bar_daily"
            ),  # C2
            "rate_cn_yield_daily": lambda _d: _record_skip("rate_cn_yield_daily"),  # C1
            "idx_bar_daily": lambda _d: _record_skip("idx_bar_daily"),  # C0
        },
    ).with_hooks(WaveSchedulerHooks(max_workers=1))

    prio_scheduler.run_wave(
        "wave1",
        target_date=target,
        only_datasets=(
            "eq_dragon_tiger_seat_daily",
            "idx_global_bar_daily",
            "rate_cn_yield_daily",
            "idx_bar_daily",
        ),
    )
    assert execution_order == [
        "idx_bar_daily",
        "rate_cn_yield_daily",
        "idx_global_bar_daily",
        "eq_dragon_tiger_seat_daily",
    ]

    # 2. Soft dependency fails -> downstream eq_bar_daily proceeds with degraded badge;
    #    Cross-wave hard dep: eq_bar_daily fails -> wave2 eq_moneyflow_daily blocked!
    mf_called = [False]

    def _fail_div(_d: date) -> WaveTaskPayload:
        raise RuntimeError("dividend endpoint down")

    def _eq_bar_ok(d: date) -> WaveTaskPayload:
        return WaveTaskPayload(
            frame=_eq_bar_frame(d, [1, 2]),
            partition_key=str(d.year),
        )

    def _eq_bar_fail(_d: date) -> WaveTaskPayload:
        raise RuntimeError("eq_bar_daily down")

    def _mf_handler(_d: date) -> WaveTaskPayload:
        mf_called[0] = True
        return WaveTaskPayload(frame=pl.DataFrame(), partition_key="2026")

    soft_sched = DataLakeWaveScheduler(
        reference_store=ref_store,
        catalog_store=cat_store,
        lake_writer=writer,
        task_handlers={
            "corp_dividend_events": _fail_div,
            "eq_bar_daily": _eq_bar_ok,
        },
    ).with_hooks(WaveSchedulerHooks(max_workers=1))

    soft_report = soft_sched.run_wave(
        "wave1",
        target_date=target,
        only_datasets=("eq_bar_daily", "corp_dividend_events"),
    )
    soft_outcomes = {o.dataset_key: o for o in soft_report.outcomes}
    assert soft_outcomes["corp_dividend_events"].status == "failed"
    assert soft_outcomes["eq_bar_daily"].status == "degraded"
    assert soft_outcomes["eq_bar_daily"].error_message is not None
    assert "soft_upstream_degraded" in soft_outcomes["eq_bar_daily"].error_message
    anomalies = cat_store.list_dq_anomalies(dataset_key="eq_bar_daily")
    assert any(a.rule_code == "SOFT_UPSTREAM_DEGRADED" for a in anomalies)

    # Cross-wave hard dependency block on next trading day when eq_bar_daily fails
    next_day = date(2026, 6, 8)
    xwave_sched = DataLakeWaveScheduler(
        reference_store=ref_store,
        catalog_store=cat_store,
        lake_writer=writer,
        task_handlers={
            "eq_bar_daily": _eq_bar_fail,
            "eq_moneyflow_daily": _mf_handler,
        },
    )
    w1 = xwave_sched.run_wave(
        "wave1", target_date=next_day, only_datasets=("eq_bar_daily",)
    )
    assert "eq_bar_daily" in w1.failed_datasets
    w2 = xwave_sched.run_wave(
        "wave2", target_date=next_day, only_datasets=("eq_moneyflow_daily",)
    )
    assert w2.outcomes[0].status == "skipped"
    assert w2.outcomes[0].error_message == "BLOCKED_BY_UPSTREAM:eq_bar_daily"
    assert mf_called[0] is False


def test_companion_join_coverage_gate_rejects_partial_batch_and_retries(
    tmp_path: Path,
) -> None:
    """85% eq_valuation_daily coverage fails 99% gate; 99% & 98% ETF pass."""
    ref_store = ReferenceStore(tmp_path)
    cat_store = LakeCatalogStore(tmp_path)
    _seed_weekdays(ref_store, date(2026, 6, 1), date(2026, 6, 10))
    _seed_instruments(ref_store, 105)
    writer = LakePartitionWriter(
        lake_root=tmp_path / "lake",
        catalog_store=cat_store,
        reference_store=ref_store,
    )
    target = date(2026, 6, 5)

    # 100 active stocks + 5 suspended stocks in eq_bar_daily
    active_ids = list(range(1, 101))
    suspended_ids = set(range(101, 106))
    bar_df = _eq_bar_frame(target, list(range(1, 106)), suspended_ids=suspended_ids)

    # 85/100 active stocks (15% drop -> escapes 30% EMPTY_SUSPECT, caught by 99% gate!)
    val_85 = _eq_valuation_frame(target, active_ids[:85])
    val_99 = _eq_valuation_frame(target, active_ids[:99])

    calls = [0]

    def _always_85(_d: date) -> WaveTaskPayload:
        calls[0] += 1
        return WaveTaskPayload(frame=val_85, partition_key="2026")

    sched = DataLakeWaveScheduler(
        reference_store=ref_store,
        catalog_store=cat_store,
        lake_writer=writer,
        task_handlers={
            "eq_bar_daily": lambda _d: WaveTaskPayload(
                frame=bar_df, partition_key="2026"
            ),
            "eq_valuation_daily": _always_85,
        },
    ).with_empty_suspect_policy(max_attempts=2, backoff_seconds=0.0)

    rep = sched.run_wave(
        "wave1",
        target_date=target,
        only_datasets=("eq_bar_daily", "eq_valuation_daily"),
    )
    by_ds = {o.dataset_key: o for o in rep.outcomes}
    assert by_ds["eq_bar_daily"].status == "success"
    assert by_ds["eq_valuation_daily"].status == "empty_suspect"
    assert calls[0] == 2
    wm_val = cat_store.get_watermark("eq_valuation_daily")
    assert wm_val is not None
    assert wm_val.status == "empty_suspect"
    assert wm_val.latest_business_date is None
    anomalies = cat_store.list_dq_anomalies(dataset_key="eq_valuation_daily")
    assert any(a.rule_code == "COMPANION_COVERAGE_DEFICIT" for a in anomalies)

    # Retry succeeds once 99% active stocks are returned
    retry_attempts = [0]

    def _heal_on_retry(_d: date) -> WaveTaskPayload:
        retry_attempts[0] += 1
        return WaveTaskPayload(
            frame=val_85 if retry_attempts[0] == 1 else val_99,
            partition_key="2026",
        )

    sched_ok = DataLakeWaveScheduler(
        reference_store=ref_store,
        catalog_store=cat_store,
        lake_writer=writer,
        task_handlers={"eq_valuation_daily": _heal_on_retry},
    ).with_empty_suspect_policy(max_attempts=2, backoff_seconds=0.0)
    ok_outcome = sched_ok.run_single_dataset("eq_valuation_daily", target_date=target)
    assert ok_outcome.status == "success"
    assert retry_attempts[0] == 2

    # Direct LakeDQGateService check for etf_nav_daily (98% threshold)
    gate = LakeDQGateService(catalog_store=cat_store, reference_store=ref_store)
    etf_anchor = _etf_bar_frame(target, list(range(1, 101)))
    with pytest.raises(
        CompanionCoverageDeficitError, match="COMPANION_COVERAGE_DEFICIT"
    ):
        gate.evaluate(
            "etf_nav_daily",
            _etf_nav_frame(target, list(range(1, 95))),
            target_date=target,
            options=LakeDQEvaluationOptions(companion_anchor_frame=etf_anchor),
        )
    ok_etf = gate.evaluate(
        "etf_nav_daily",
        _etf_nav_frame(target, list(range(1, 99))),
        target_date=target,
        options=LakeDQEvaluationOptions(companion_anchor_frame=etf_anchor),
    )
    assert ok_etf.status == "ready"


@pytest.mark.parametrize("has_healthy_peer", [False, True])
def test_bootstrap_cross_year_adj_factor_continuity_quarantines_unexplained_jump(
    tmp_path: Path,
    *,
    has_healthy_peer: bool,
) -> None:
    """Writing 2025 eq_bar_daily loads 2024-12-31 prior bar to detect adj jump."""
    ref_store = ReferenceStore(tmp_path)
    cat_store = LakeCatalogStore(tmp_path)
    writer = LakePartitionWriter(
        lake_root=tmp_path / "lake",
        catalog_store=cat_store,
        reference_store=ref_store,
    )
    reader = LakePartitionReader(tmp_path / "lake")
    doctor = DataLakeDoctor(
        lake_reader=reader, catalog_store=cat_store, reference_store=ref_store
    )
    dq_gate = LakeDQGateService(catalog_store=cat_store, reference_store=ref_store)

    def _yearly_fetch(ds: str, year: int) -> pl.DataFrame:
        if ds != "eq_bar_daily":
            return pl.DataFrame()
        if year == 2024:
            return _eq_bar_frame(date(2024, 12, 31), [1], close=10.0, adj_factor=1.0)
        # Unexplained 2x adj_factor jump across New Year without dividend ex-date
        suspect = _eq_bar_frame(date(2025, 1, 2), [1], close=10.0, adj_factor=2.0)
        if has_healthy_peer:
            return pl.concat([suspect, _eq_bar_frame(date(2025, 1, 2), [2])])
        return suspect

    bs = DataLakeBootstrap(
        reference_store=ref_store,
        catalog_store=cat_store,
        lake_writer=writer,
        doctor=doctor,
        dq_gate=dq_gate,
        sources=BootstrapSources(
            calendar_fetcher=lambda: [
                (date(2024, 12, 31), True),
                (date(2025, 1, 2), True),
            ],
            instrument_fetcher=lambda: [
                InstrumentMasterRow(
                    instrument_id=idx,
                    vendor_code=f"{idx:06d}.SZ",
                    ticker=f"{idx:06d}",
                    name=f"Stock-{idx}",
                    asset_class="stock",
                    exchange="SZSE",
                    list_date=date(2010, 1, 1),
                )
                for idx in ([1, 2] if has_healthy_peer else [1])
            ],
            yearly_dataset_fetcher=_yearly_fetch,
            dataset_keys=("eq_bar_daily",),
        ),
    )
    report = bs.run(start_year=2024, end_year=2025)
    # L2 evidence survives even when it is the only incoming row. A normal
    # query would see no 2025 bars, so this year must remain resumable.
    anomalies = cat_store.list_instrument_dq_anomalies(1, disposition="quarantined")
    assert any(row["rule_code"] == "ADJ_SUSPECT_JUMP" for row in anomalies)
    if not has_healthy_peer:
        assert not report.ok
        assert report.completed_partitions == 1
        assert cat_store.load_bootstrap_checkpoint() == {"eq_bar_daily:2024"}
        assert [(fp.dataset_key, fp.year) for fp in report.failed_partitions] == [
            ("eq_bar_daily", 2025)
        ]
        assert reader.list_partitions("eq_bar_daily") == ("2024",)
        return
    assert report.completed_partitions == 2
    part_2025 = reader.read_partition("eq_bar_daily", "2025").sort("instrument_id")
    assert part_2025.get_column("adj_status").to_list() == ["SUSPECT_JUMP", "OK"]


def test_historical_mass_rewrite_breaker_protects_sealed_rows(tmp_path: Path) -> None:
    """Deleting or mass-modifying rows >3 trading days old triggers L1 breaker."""
    ref_store = ReferenceStore(tmp_path)
    cat_store = LakeCatalogStore(tmp_path)
    open_days = _seed_weekdays(ref_store, date(2026, 6, 1), date(2026, 6, 19))
    writer = LakePartitionWriter(
        lake_root=tmp_path / "lake",
        catalog_store=cat_store,
        reference_store=ref_store,
    )
    reader = LakePartitionReader(tmp_path / "lake")

    # Seed 10 trading days x 10 stocks = 100 rows
    initial = pl.concat([_eq_bar_frame(d, list(range(1, 11))) for d in open_days[:10]])
    first_receipt = writer.write_partition(
        "eq_bar_daily",
        initial,
        partition_key="2026",
        options=LakeWriteOptions(target_date=open_days[9]),
    )
    original_checksum = first_receipt.checksum_sha256

    # 1. Removing rows from oldest sealed day (open_days[0]) -> BLOCKED!
    without_day0 = initial.filter(pl.col("trade_date") != open_days[0])
    with pytest.raises(HistoricalTamperError, match="L1_HISTORICAL_TAMPER_SUSPECT"):
        writer.write_partition(
            "eq_bar_daily",
            without_day0,
            partition_key="2026",
            merge_existing=False,
            options=LakeWriteOptions(target_date=open_days[9]),
        )
    # Golden Parquet file untouched!
    assert reader.read_partition("eq_bar_daily", "2026").height == 100
    assert (
        reader.scan_partition_metadata("eq_bar_daily", "2026").checksum_sha256
        == original_checksum
    )
    anomalies = cat_store.list_dq_anomalies(dataset_key="eq_bar_daily")
    assert any(a.rule_code == "L1_HISTORICAL_TAMPER_SUSPECT" for a in anomalies)

    # 2. Modifying >5 core close prices on sealed day -> BLOCKED!
    tampered_prices = _eq_bar_frame(open_days[0], list(range(1, 9)), close=999.0)
    with pytest.raises(HistoricalTamperError):
        writer.write_partition(
            "eq_bar_daily",
            tampered_prices,
            partition_key="2026",
            merge_existing=True,
            options=LakeWriteOptions(target_date=open_days[9]),
        )

    # 3. Updating recent day (<=3 trading days ago) succeeds normally
    recent_update = _eq_bar_frame(open_days[9], list(range(1, 11)), close=11.5)
    ok_recent = writer.write_partition(
        "eq_bar_daily",
        recent_update,
        partition_key="2026",
        merge_existing=True,
        options=LakeWriteOptions(target_date=open_days[9]),
    )
    assert ok_recent.rows_modified == 10

    # 4. Explicit maintenance override allow_historical_rewrite=True is permitted
    ok_override = writer.write_partition(
        "eq_bar_daily",
        tampered_prices,
        partition_key="2026",
        merge_existing=True,
        options=LakeWriteOptions(
            target_date=open_days[9], allow_historical_rewrite=True
        ),
    )
    assert ok_override.rows_modified == 8


def test_multiday_sleep_wakeup_catchup_recovers_all_5_missed_trading_days(
    tmp_path: Path,
) -> None:
    """Sleeping 5 consecutive trading days schedules all 5 days in ascending order."""
    ref_store = ReferenceStore(tmp_path)
    cat_store = LakeCatalogStore(tmp_path)
    open_days = _seed_weekdays(ref_store, date(2026, 6, 1), date(2026, 6, 15))
    writer = LakePartitionWriter(
        lake_root=tmp_path / "lake",
        catalog_store=cat_store,
        reference_store=ref_store,
    )
    reader = LakePartitionReader(tmp_path / "lake")

    # Bootstrap physical data for Week 1 (Jun 1..5), sleep all of Week 2 (Jun 8..12)
    week1 = open_days[:5]
    week2 = open_days[5:10]
    for ds in ("eq_bar_daily", "eq_valuation_daily"):
        frame = (
            pl.concat([_eq_bar_frame(d, [1]) for d in week1])
            if ds == "eq_bar_daily"
            else pl.concat([_eq_valuation_frame(d, [1]) for d in week1])
        )
        writer.write_partition(ds, frame, partition_key="2026")

    probe = WaveCatchupProbe(
        ref_store, cat_store, state_root=tmp_path, lake_reader=reader
    )
    # Wake up Monday 2026-06-15 at 09:00 CST (before wave1, after wave4)
    plan = probe.plan_catchup(datetime(2026, 6, 15, 9, 0, tzinfo=SHANGHAI_TZ))
    wave1_dates = [d for w, d in plan.catchup_items if w == "wave1"]
    assert week2 == [d for d in wave1_dates if d in week2]
    # Dates strictly ascending and Week 1 physical dates did not trigger false wave1
    assert wave1_dates == sorted(wave1_dates)
    assert all(d not in wave1_dates for d in week1)

    # Also verify internal hole detection: even if watermark is Jun 12, missing Jun 9
    # in eq_bar_daily forces wave1 catchup for Jun 9!
    with_hole = pl.concat(
        [
            _eq_bar_frame(d, [1])
            for d in [*week1, week2[0], week2[2], week2[3], week2[4]]
        ]
    )
    writer.write_partition(
        "eq_bar_daily",
        with_hole,
        partition_key="2026",
        options=LakeWriteOptions(allow_historical_rewrite=True),
    )
    plan_hole = probe.plan_catchup(
        datetime(2026, 6, 15, 9, 0, tzinfo=SHANGHAI_TZ),
        persisted_completed_waves=frozenset({("wave1", d.isoformat()) for d in week2}),
    )
    assert ("wave1", week2[1]) in plan_hole.catchup_items


def test_doctor_calendar_hole_audit_and_heal_holes_end_to_end(
    tmp_path: Path,
) -> None:
    """Carving out 2 interior trading days is caught by Doctor and healed to 0."""
    ref_store = ReferenceStore(tmp_path)
    cat_store = LakeCatalogStore(tmp_path)
    open_days = _seed_weekdays(ref_store, date(2024, 1, 2), date(2026, 1, 30))
    _seed_instruments(ref_store, 2)
    writer = LakePartitionWriter(
        lake_root=tmp_path / "lake",
        catalog_store=cat_store,
        reference_store=ref_store,
    )
    reader = LakePartitionReader(tmp_path / "lake")
    doctor = DataLakeDoctor(
        lake_reader=reader,
        catalog_store=cat_store,
        reference_store=ref_store,
    )

    # Carve out 2 interior days in 2025 from C0 eq_bar_daily
    hole_days = {date(2025, 3, 12), date(2025, 7, 15)}
    kept_days = [d for d in open_days if d not in hole_days]
    eq_df = pl.concat([_eq_bar_frame(d, [1]) for d in kept_days])
    writer.write_yearly_frame("eq_bar_daily", eq_df, merge_existing=False)

    # Also seed overseas rate_us_yield_daily with normal 1-day US holiday gap -> 0 holes
    us_days = [d for i, d in enumerate(open_days) if i % 17 != 0]
    us_df = pl.DataFrame(
        {
            "instrument_id": [1] * len(us_days),
            "trade_date": us_days,
            "available_date": [d + timedelta(days=1) for d in us_days],
            "yield_rate": [0.042] * len(us_days),
        }
    )
    writer.write_partition("rate_us_yield_daily", us_df, partition_key="all")

    # Also seed weekly corp_equity_pledge_weekly grid table
    fridays = [d for d in open_days if d.weekday() == 4]
    pledge_df = pl.DataFrame(
        {
            "instrument_id": [1] * len(fridays),
            "trade_date": fridays,
            "available_date": [d + timedelta(days=1) for d in fridays],
            "pledge_count": [10] * len(fridays),
            "unrestricted_pledge_shares": [100.0] * len(fridays),
            "restricted_pledge_shares": [50.0] * len(fridays),
            "total_shares": [1000.0] * len(fridays),
            "pledge_ratio": [0.15] * len(fridays),
        }
    )
    writer.write_yearly_frame(
        "corp_equity_pledge_weekly", pledge_df, merge_existing=False
    )

    # Doctor must fail on C0 holes and report exact 2 missing dates
    before_report = doctor.run()
    assert before_report.ok is False
    hole_check = next(
        c for c in before_report.checks if c.name == "calendar_hole_audit"
    )
    assert hole_check.status == "fail"
    eq_audit = next(
        e for e in before_report.calendar_holes if e.dataset_key == "eq_bar_daily"
    )
    assert set(eq_audit.missing_sessions) == hole_days
    us_audit = next(
        e
        for e in before_report.calendar_holes
        if e.dataset_key == "rate_us_yield_daily"
    )
    assert us_audit.missing_sessions == ()

    # Wire healer with targeted fetcher -> dry_run first, then live heal
    fetched_dates: list[date] = []

    def _heal_eq(day: date) -> WaveTaskPayload:
        fetched_dates.append(day)
        return WaveTaskPayload(
            frame=_eq_bar_frame(day, [1]),
            partition_key=str(day.year),
            merge_existing=True,
        )

    scheduler = DataLakeWaveScheduler(
        reference_store=ref_store,
        catalog_store=cat_store,
        lake_writer=writer,
        lake_reader=reader,
        task_handlers={"eq_bar_daily": _heal_eq},
    )
    healer = DataLakeHoleHealer(doctor=doctor, scheduler=scheduler)

    dry = healer.heal(datasets=("eq_bar_daily",), dry_run=True)
    assert dry.is_dry_run is True
    assert dry.total_detected_holes == 2
    assert dry.total_attempted_holes == 0
    assert fetched_dates == []

    healed = healer.heal(datasets=("eq_bar_daily",), max_holes=60, dry_run=False)
    assert healed.ok is True
    assert healed.total_detected_holes == 2
    assert healed.total_healed_holes == 2
    assert healed.total_remaining_holes == 0
    assert set(fetched_dates) == hole_days
    assert healed.doctor_report is not None
    assert healed.doctor_report.ok is True


def test_tamper_breaker_holiday_window_and_null_backfill_allowed(
    tmp_path: Path,
) -> None:
    """Holiday-spanning 1-session updates and NULL->value fills are never blocked."""
    ref_store = ReferenceStore(tmp_path)
    cat_store = LakeCatalogStore(tmp_path)
    _seed_instruments(ref_store, 10)
    holiday_cal = [(date(2026, 1, 23), True)]
    for offset in range(1, 10):
        holiday_cal.append((date(2026, 1, 23) + timedelta(days=offset), False))
    holiday_cal.append((date(2026, 2, 2), True))
    holiday_cal.extend([(date(2026, 2, 3) + timedelta(days=i), True) for i in range(4)])
    ref_store.upsert_trading_calendar("SSE", holiday_cal)

    writer = LakePartitionWriter(
        lake_root=tmp_path / "lake",
        catalog_store=cat_store,
        reference_store=ref_store,
    )
    # Across a 10-calendar-day holiday (only 1 trading day), Jan 23 is NOT sealed
    writer.write_partition(
        "eq_bar_daily",
        _eq_bar_frame(date(2026, 1, 23), list(range(1, 9)), close=10.0),
        partition_key="2026",
        options=LakeWriteOptions(target_date=date(2026, 1, 23)),
    )
    ok_after_holiday = writer.write_partition(
        "eq_bar_daily",
        _eq_bar_frame(date(2026, 1, 23), list(range(1, 9)), close=10.5),
        partition_key="2026",
        merge_existing=True,
        options=LakeWriteOptions(target_date=date(2026, 2, 2)),
    )
    assert ok_after_holiday.rows_modified == 8

    # NULL -> non-NULL backfill on sealed rows (without reference_store) is allowed
    writer_no_ref = LakePartitionWriter(
        lake_root=tmp_path / "lake_noref",
        catalog_store=LakeCatalogStore(tmp_path / "cat_noref"),
    )
    ten_days = [date(2026, 3, 2) + timedelta(days=i) for i in range(10)]
    nav_with_nulls = pl.concat(
        [
            _etf_nav_frame(d, list(range(1, 9))).with_columns(
                pl.lit(None).cast(pl.Float64).alias("accum_nav")
            )
            for d in ten_days
        ]
    )
    writer_no_ref.write_partition("etf_nav_daily", nav_with_nulls, partition_key="2026")
    backfill_non_null = _etf_nav_frame(ten_days[0], list(range(1, 9)))
    receipt_fill = writer_no_ref.write_partition(
        "etf_nav_daily",
        backfill_non_null,
        partition_key="2026",
        merge_existing=True,
        options=LakeWriteOptions(target_date=ten_days[-1]),
    )
    assert receipt_fill.rows_modified == 8


def test_monthly_c2_hole_warn_and_healer_hard_dep_blocking(tmp_path: Path) -> None:
    """Monthly C2 hole warns without failing doctor; healer enforces hard deps."""
    ref2 = ReferenceStore(tmp_path / "s2")
    cat2 = LakeCatalogStore(tmp_path / "s2")
    _seed_instruments(ref2, 2)
    open_3m = _seed_weekdays(ref2, date(2026, 1, 2), date(2026, 3, 31))
    w2 = LakePartitionWriter(
        lake_root=tmp_path / "lake2",
        catalog_store=cat2,
        reference_store=ref2,
    )
    r2 = LakePartitionReader(tmp_path / "lake2")
    doc2 = DataLakeDoctor(lake_reader=r2, catalog_store=cat2, reference_store=ref2)
    w2.write_partition(
        "idx_constituent_weight_monthly",
        pl.DataFrame(
            {
                "index_instrument_id": [1, 1],
                "instrument_id": [2, 2],
                "obs_date": [date(2026, 1, 30), date(2026, 3, 31)],
                "available_date": [date(2026, 2, 2), date(2026, 4, 1)],
                "weight": [1.0, 1.0],
            }
        ),
        partition_key="2026",
    )
    rep_warn = doc2.run()
    assert rep_warn.ok is True
    chk = next(c for c in rep_warn.checks if c.name == "calendar_hole_audit")
    assert chk.status == "warn"
    m_audit = next(
        e
        for e in rep_warn.calendar_holes
        if e.dataset_key == "idx_constituent_weight_monthly"
    )
    assert len(m_audit.missing_sessions) == 1
    assert m_audit.missing_sessions[0].month == 2

    w2.write_partition(
        "eq_bar_daily",
        pl.concat([_eq_bar_frame(d, [1]) for d in open_3m if d != open_3m[5]]),
        partition_key="2026",
    )
    w2.write_partition(
        "eq_valuation_daily",
        pl.concat([_eq_valuation_frame(d, [1]) for d in open_3m if d != open_3m[5]]),
        partition_key="2026",
    )
    val_called_for_blocked = [False]

    def _fail_bar(_d: date) -> WaveTaskPayload:
        raise RuntimeError("bar outage")

    def _ok_val(d: date) -> WaveTaskPayload:
        val_called_for_blocked[0] = True
        return WaveTaskPayload(frame=_eq_valuation_frame(d, [1]), partition_key="2026")

    healer2 = DataLakeHoleHealer(
        doctor=doc2,
        scheduler=DataLakeWaveScheduler(
            reference_store=ref2,
            catalog_store=cat2,
            lake_writer=w2,
            lake_reader=r2,
            task_handlers={"eq_bar_daily": _fail_bar, "eq_valuation_daily": _ok_val},
        ),
    )
    with pytest.raises(ValueError, match="max_holes"):
        healer2.heal(max_holes=0)
    blocked_heal = healer2.heal(
        datasets=("eq_valuation_daily", "eq_bar_daily"),
        start_date=open_3m[0],
        end_date=open_3m[-1],
    )
    assert blocked_heal.ok is False
    assert val_called_for_blocked[0] is False
    by_res = {r.dataset_key: r for r in blocked_heal.datasets}
    assert any(
        "BLOCKED_BY_UPSTREAM:eq_bar_daily" in e
        for e in by_res["eq_valuation_daily"].error_messages
    )
    wm_bar = cat2.get_watermark("eq_bar_daily")
    assert wm_bar is not None
    assert wm_bar.status == "ready"


def test_wave4_preopen_retry_upstream_recovery_empty_retry_and_etf_qdii_lag(
    tmp_path: Path,
) -> None:
    """Verify wave3/wave4 upstream-blocked recovery, empty retry & ETF QDII lag."""
    ref3 = ReferenceStore(tmp_path / "s3")
    cat3 = LakeCatalogStore(tmp_path / "s3")
    _seed_instruments(ref3, 2)
    d_t1, d_t = date(2026, 6, 4), date(2026, 6, 5)
    ref3.upsert_trading_calendar("SSE", [(d_t1, True), (d_t, True)])
    w3 = LakePartitionWriter(
        lake_root=tmp_path / "lake3", catalog_store=cat3, reference_store=ref3
    )
    r3 = LakePartitionReader(tmp_path / "lake3")
    fail_bar_once = [True]

    def _bar_h(d: date) -> WaveTaskPayload:
        if fail_bar_once[0]:
            raise RuntimeError("transient bar error")
        return WaveTaskPayload(frame=_eq_bar_frame(d, [1, 2]), partition_key="2026")

    def _val_h(d: date) -> WaveTaskPayload:
        return WaveTaskPayload(
            frame=_eq_valuation_frame(d, [1, 2]), partition_key="2026"
        )

    sched3 = DataLakeWaveScheduler(
        reference_store=ref3,
        catalog_store=cat3,
        lake_writer=w3,
        lake_reader=r3,
        task_handlers={"eq_bar_daily": _bar_h, "eq_valuation_daily": _val_h},
    )
    rep1 = sched3.run_wave(
        "wave1", target_date=d_t1, only_datasets=("eq_bar_daily", "eq_valuation_daily")
    )
    assert rep1.outcomes[1].error_message == "BLOCKED_BY_UPSTREAM:eq_bar_daily"
    fail_bar_once[0] = False
    rep3 = sched3.run_wave("wave3", target_date=d_t1)
    rep3_map = {o.dataset_key: o for o in rep3.outcomes}
    assert rep3_map["eq_bar_daily"].status == "success"
    assert rep3_map["eq_valuation_daily"].status == "success"
    rep4 = sched3.run_wave(
        "wave4", target_date=d_t, only_datasets=("eq_valuation_daily",)
    )
    assert rep4.outcomes[0].status == "success"

    # Empty retry after companion coverage breach must NOT bypass EMPTY_SUSPECT
    d_t2 = date(2026, 6, 3)
    ref3.upsert_trading_calendar("SSE", [(d_t2, True), (d_t1, True), (d_t, True)])
    w3.write_partition(
        "eq_bar_daily",
        _eq_bar_frame(d_t2, [1, 2]),
        partition_key="2026",
        merge_existing=True,
    )
    retry_step = [0]

    def _empty_on_retry(d: date) -> WaveTaskPayload:
        retry_step[0] += 1
        if retry_step[0] == 1:
            return WaveTaskPayload(
                frame=_eq_valuation_frame(d, [1]), partition_key="2026"
            )
        return WaveTaskPayload(frame=pl.DataFrame(), partition_key="2026")

    sched_empty_retry = DataLakeWaveScheduler(
        reference_store=ref3,
        catalog_store=cat3,
        lake_writer=w3,
        lake_reader=r3,
        task_handlers={"eq_valuation_daily": _empty_on_retry},
    ).with_empty_suspect_policy(max_attempts=2, backoff_seconds=0.0)
    out_empty_retry = sched_empty_retry.run_single_dataset(
        "eq_valuation_daily", target_date=d_t2, preserve_watermark_on_failure=True
    )
    assert out_empty_retry.status == "empty_suspect"
    wm_val3 = cat3.get_watermark("eq_valuation_daily")
    assert wm_val3 is not None
    assert wm_val3.status == "ready"

    # Multi-day etf_nav_daily batch tolerates immature T/T-1 QDII lag
    gate3 = LakeDQGateService(catalog_store=cat3, reference_store=ref3)
    etf_anchor_3d = pl.concat(
        [_etf_bar_frame(d, list(range(1, 101))) for d in (d_t2, d_t1, d_t)]
    )
    etf_nav_3d = pl.concat(
        [
            _etf_nav_frame(d_t2, list(range(1, 100))),
            _etf_nav_frame(d_t1, list(range(1, 90))),
            _etf_nav_frame(d_t, list(range(1, 80))),
        ]
    )
    nav_outcome = gate3.evaluate(
        "etf_nav_daily",
        etf_nav_3d,
        target_date=d_t,
        options=LakeDQEvaluationOptions(companion_anchor_frame=etf_anchor_3d),
    )
    assert nav_outcome.status == "ready"


def _curve_environment(
    tmp_path: Path,
) -> tuple[ReferenceStore, LakeCatalogStore, LakePartitionReader, list[int]]:
    store = ReferenceStore(tmp_path)
    catalog = LakeCatalogStore(tmp_path)
    _seed_weekdays(store, date(2026, 6, 3), date(2026, 6, 7))
    terms = [1, 2, 5, 10, 30]
    store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=i,
                vendor_code=f"CN{i}Y",
                ticker=f"CN{i}Y",
                name=f"国债{i}年",
                asset_class="rate",
                exchange="CHINABOND",
                is_active=True,
            )
            for i in terms
        ]
    )
    reader = LakePartitionReader(tmp_path / "lake")
    return store, catalog, reader, terms


@pytest.mark.parametrize(
    ("source", "expected_ids"),
    [
        ("eastmoney_carry_forward", [2, 5, 10, 30]),
        ("chinabond", [1, 2, 5, 10, 30]),
        ("eastmoney+carry_forward_10y", [1, 2, 5, 10, 30]),
    ],
)
def test_night_wave_replaces_only_same_day_carried_bond_yields(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    source: str,
    expected_ids: list[int],
) -> None:
    """Four real tenors replace five placeholders but must preserve a real 1Y."""
    day, tomorrow = date(2026, 6, 4), date(2026, 6, 5)
    previous = day - timedelta(days=1)
    store, catalog, reader, terms = _curve_environment(tmp_path)
    calls: list[date] = []
    key = "rate_cn_yield_daily"
    provider = CnBondYieldProvider(provider_mode="eastmoney")

    real = source == "chinabond"

    def published(start_date: date, end_date: date) -> pl.DataFrame:
        assert start_date == end_date == day
        if calls.count(day) == 2:
            return pl.DataFrame()
        return pl.DataFrame(
            {
                "indicator_code": [f"CN_BOND_YIELD_{i}Y" for i in terms[1:]],
                "obs_date": [day] * 4,
                "value": [0.019] * 4,
            }
        )

    monkeypatch.setattr(provider, "_fetch_eastmoney", published)
    night = build_lake_wave3_handlers(
        cn_bond_provider=provider,
        reference_store=store,
        catalog_store=catalog,
        lake_reader=reader,
    )[key]

    def fetch(target: date) -> WaveTaskPayload:
        calls.append(target)
        if len(calls) == 1 or target == previous:
            provisional = not real or target == previous
            return WaveTaskPayload(
                frame=pl.DataFrame(
                    {
                        "instrument_id": terms,
                        "trade_date": [target] * 5,
                        "yield_rate": [0.021] * 5,
                    }
                ),
                partition_key="all",
                source="eastmoney_carry_forward" if target == previous else source,
                degraded_reason="curve not published" if provisional else None,
            )
        batch = night(target)
        return WaveTaskPayload(
            frame=batch.frame,
            partition_key=batch.partition_key,
            source=batch.source,
            degraded_reason=batch.degraded_reason,
            optional_skip=batch.optional_skip,
            replace_window=batch.replace_window,
        )

    scheduler = DataLakeWaveScheduler(
        reference_store=store,
        catalog_store=catalog,
        lake_writer=LakePartitionWriter(
            lake_root=tmp_path / "lake", catalog_store=catalog, reference_store=store
        ),
        lake_reader=reader,
        task_handlers={key: fetch},
    )
    initial = scheduler.run_wave("wave1", target_date=day, only_datasets=(key,))
    assert initial.outcomes[0].status == ("success" if real else "degraded")
    scheduler.run_wave("wave3", target_date=tomorrow)
    assert calls == [day]
    if real:
        # An older backfill can change the source of the table watermark
        # without changing its maximum date. It cannot disown today's 1Y.
        scheduler.run_wave("wave1", target_date=previous, only_datasets=(key,))
        scheduler.run_wave("wave3", target_date=day)
        assert calls == [day, previous]
        # A same-day outage on manual refresh cannot demote known quotes.
        scheduler.run_wave("wave1", target_date=day, only_datasets=(key,))
    else:
        scheduler.run_wave("wave3", target_date=day)
    after_outage = catalog.get_watermark(key)
    assert after_outage is not None
    assert after_outage.status == "degraded"
    assert after_outage.source == source
    if real:
        scheduler.run_wave("wave1", target_date=day, only_datasets=(key,))
    else:
        scheduler.run_wave("wave3", target_date=day)
    assert calls == ([day, previous, day, day] if real else [day, day, day])
    assert reader.read_partition(key, "all").filter(pl.col("trade_date") == day).sort(
        "instrument_id"
    ).select("instrument_id", "trade_date", "yield_rate").rows() == [
        (i, day, 0.021 if i == 1 else 0.019) for i in expected_ids
    ]
    wm = catalog.get_watermark(key)
    assert wm is not None
    assert wm.status == "ready"
    assert wm.source == "eastmoney"
    scheduler.run_wave("wave3", target_date=day)
    assert calls == ([day, previous, day, day] if real else [day, day, day])


def test_weekend_refresh_retires_fridays_provisional_curve(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, catalog, reader, terms = _curve_environment(tmp_path)
    key = "rate_cn_yield_daily"
    friday, saturday, sunday = (date(2026, 6, n) for n in (5, 6, 7))
    writer = LakePartitionWriter(
        lake_root=tmp_path / "lake", catalog_store=catalog, reference_store=store
    )
    writer.write_partition(
        key,
        pl.DataFrame(
            {
                "instrument_id": terms,
                "trade_date": [friday] * 5,
                "yield_rate": [0.021] * 5,
            }
        ),
        options=LakeWriteOptions(
            source="chinabond_carry_forward",
            run_id="friday",
            target_date=friday,
            status="degraded",
            degraded_reason="no quotes",
        ),
    )
    provider = CnBondYieldProvider(provider_mode="chinabond")

    def published(start_date: date, end_date: date) -> pl.DataFrame:
        assert start_date == end_date == friday
        return pl.DataFrame(
            {
                "indicator_code": [f"CN_BOND_YIELD_{i}Y" for i in terms],
                "obs_date": [friday] * len(terms),
                "value": [0.019] * len(terms),
            }
        )

    monkeypatch.setattr(provider, "_fetch_chinabond", published)
    quotes = build_lake_wave3_handlers(
        cn_bond_provider=provider,
        reference_store=store,
        catalog_store=catalog,
        lake_reader=reader,
    )[key]

    def fetch(target: date) -> WaveTaskPayload:
        batch = quotes(target)
        return WaveTaskPayload(
            frame=batch.frame,
            partition_key=batch.partition_key,
            source=batch.source,
            degraded_reason=batch.degraded_reason,
            replace_window=batch.replace_window,
        )

    scheduler = DataLakeWaveScheduler(
        reference_store=store,
        catalog_store=catalog,
        lake_writer=writer,
        lake_reader=reader,
        task_handlers={key: fetch},
    )
    for requested in (saturday, sunday):
        result = scheduler.run_date_range(key, start_date=requested, end_date=requested)
        assert result.status == "success"
        terms = terms[1:]
    assert reader.read_partition(key, "all").sort("instrument_id").select(
        "instrument_id", "trade_date", "yield_rate"
    ).rows() == [(i, friday, 0.019) for i in (1, 2, 5, 10, 30)]
    receipt = catalog.latest_day_write(key, friday)
    assert receipt is not None
    assert receipt.status == "success"
    assert catalog.latest_day_write(key, saturday) is None
    assert catalog.latest_day_write(key, sunday) is None


@pytest.mark.parametrize("offsets", [(1,), (-1, 0)])
def test_curve_rejects_future_or_mixed_session_receipts(
    tmp_path: Path,
    offsets: tuple[int, ...],
) -> None:
    store, catalog, reader, _ = _curve_environment(tmp_path)
    key = "rate_cn_yield_daily"
    day = date(2026, 6, 4)

    def fetch(target: date) -> WaveTaskPayload:
        return WaveTaskPayload(
            frame=pl.DataFrame(
                {
                    "instrument_id": [10] * len(offsets),
                    "trade_date": [target + timedelta(days=i) for i in offsets],
                    "yield_rate": [0.015] * len(offsets),
                }
            ),
            partition_key="all",
            source="chinabond",
        )

    scheduler = DataLakeWaveScheduler(
        reference_store=store,
        catalog_store=catalog,
        lake_writer=LakePartitionWriter(
            lake_root=tmp_path / "lake", catalog_store=catalog, reference_store=store
        ),
        lake_reader=reader,
        task_handlers={key: fetch},
    )
    out = scheduler.run_single_dataset(key, target_date=day)
    assert out.status == "failed"
    assert "one non-future session" in (out.error_message or "")
    assert catalog.latest_day_write(key, day) is None
    assert not reader.list_partitions(key)
