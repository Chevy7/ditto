"""TDD tests for local-213 T1.5: 2-year financial warmup and Non-Null SLA gates."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import polars as pl
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.ingestion.bootstrap import (
    BootstrapSources,
    DataLakeBootstrap,
)
from ditto_data.ingestion.doctor import DataLakeDoctor
from ditto_data.ingestion.wave_scheduler import (
    DataLakeWaveScheduler,
    WaveSchedulerHooks,
    WaveTaskPayload,
)
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.quality.lake_dq_gate import (
    EXPECTED_NON_NULL_SLAS,
    LakeDQEvaluationOptions,
    LakeDQGateService,
)
from ditto_data.reference.store import ReferenceStore
from ditto_kernel.reference import InstrumentMasterRow


def _make_fin_raw(year: int) -> pl.DataFrame:
    rows = []
    for q_month, q_day, ann_m, ann_d, rev, ni in (
        (3, 31, 4, 28, 100.0, 20.0),
        (6, 30, 8, 28, 220.0, 45.0),
        (9, 30, 10, 28, 350.0, 75.0),
        (12, 31, 4, 25, 500.0, 110.0),
    ):
        ann_year = year + 1 if q_month == 12 else year
        for stmt in ("income", "balance", "cashflow"):
            rows.append(
                {
                    "instrument_id": 1,
                    "period_end_date": date(year, q_month, q_day),
                    "first_ann_date": date(ann_year, ann_m, ann_d),
                    "ann_date": date(ann_year, ann_m, ann_d),
                    "available_date": date(ann_year, ann_m, ann_d) + timedelta(days=1),
                    "statement_type": stmt,
                    "report_type": 1,
                    "update_flag": 0,
                    "total_revenue": rev if stmt == "income" else None,
                    "operating_profit": rev * 0.25 if stmt == "income" else None,
                    "net_profit_parent": ni if stmt == "income" else None,
                    "basic_eps": ni / 100.0 if stmt == "income" else None,
                    "total_assets": 2000.0 if stmt == "balance" else None,
                    "total_liabilities": 800.0 if stmt == "balance" else None,
                    "parent_equity": 1200.0 if stmt == "balance" else None,
                    "operating_cash_flow": ni * 1.1 if stmt == "cashflow" else None,
                }
            )
    return pl.DataFrame(rows)


def test_bootstrap_single_year_2026_prefetches_2024_2025_financial_warmup(
    tmp_path: Path,
) -> None:
    ref_store = ReferenceStore(tmp_path / "state")
    cat_store = LakeCatalogStore(tmp_path / "state")
    lake_root = tmp_path / "lake"
    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=cat_store)
    reader = LakePartitionReader(lake_root=lake_root)
    doctor = DataLakeDoctor(
        lake_reader=reader, reference_store=ref_store, catalog_store=cat_store
    )

    requested_fin_years: list[int] = []

    def _calendar_fetcher() -> list[tuple[date, bool]]:
        days = []
        cur = date(2024, 1, 1)
        while cur <= date(2026, 12, 31):
            days.append((cur, cur.weekday() < 5))
            cur += timedelta(days=1)
        return days

    def _instrument_fetcher() -> list[InstrumentMasterRow]:
        return [
            InstrumentMasterRow(
                instrument_id=1,
                vendor_code="600001.SH",
                ticker="600001",
                name="测试股",
                asset_class="stock",
                exchange="SSE",
                board="main",
                list_date=date(2015, 1, 5),
                delist_date=None,
                is_active=True,
            )
        ]

    def _yearly_fetcher(dataset_key: str, year: int) -> pl.DataFrame:
        if dataset_key == "fin_statement_vintages":
            requested_fin_years.append(year)
            return _make_fin_raw(year)
        return pl.DataFrame()

    bootstrap = DataLakeBootstrap(
        reference_store=ref_store,
        catalog_store=cat_store,
        lake_writer=writer,
        doctor=doctor,
        sources=BootstrapSources(
            calendar_fetcher=_calendar_fetcher,
            instrument_fetcher=_instrument_fetcher,
            yearly_dataset_fetcher=_yearly_fetcher,
            dataset_keys=("fin_statement_vintages",),
        ),
        dq_gate=LakeDQGateService(catalog_store=cat_store),
    )
    bootstrap.run(start_year=2026, end_year=2026)
    assert requested_fin_years == [2024, 2025, 2026]


def test_non_null_sla_gate_and_doctor_flag_all_null_ttm(tmp_path: Path) -> None:
    assert "fin_metric_vintages" in EXPECTED_NON_NULL_SLAS
    ref_store = ReferenceStore(tmp_path / "state")
    cat_store = LakeCatalogStore(tmp_path / "state")
    lake_root = tmp_path / "lake"
    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=cat_store)
    reader = LakePartitionReader(lake_root=lake_root)

    all_null_ttm = pl.DataFrame(
        {
            "instrument_id": [1, 2],
            "period_end_date": [date(2026, 3, 31), date(2026, 3, 31)],
            "first_ann_date": [date(2026, 4, 28), date(2026, 4, 28)],
            "ann_date": [date(2026, 4, 28), date(2026, 4, 28)],
            "available_date": [date(2026, 4, 29), date(2026, 4, 29)],
            "revenue_q": [100.0, 200.0],
            "net_profit_q": [10.0, 20.0],
            "revenue_ttm": [None, None],
            "net_profit_ttm": [None, None],
            "deducted_net_profit_ttm": [None, None],
            "roe_q": [0.05, 0.06],
            "fcff_ttm": [None, None],
        }
    )

    gate = LakeDQGateService(catalog_store=cat_store)
    outcome = gate.evaluate("fin_metric_vintages", all_null_ttm)
    assert outcome.status == "degraded"
    assert outcome.degraded_reason is not None
    assert "revenue_ttm" in outcome.degraded_reason
    anomalies = cat_store.list_dq_anomalies(dataset_key="fin_metric_vintages")
    assert any(a.rule_code == "NON_NULL_SLA_BREACH" for a in anomalies)

    writer.write_partition("fin_metric_vintages", all_null_ttm, partition_key="all")
    doctor = DataLakeDoctor(
        lake_reader=reader, reference_store=ref_store, catalog_store=cat_store
    )
    report = doctor.run()
    assert report.ok is False
    sla_checks = [c for c in report.checks if c.name == "non_null_sla"]
    assert len(sla_checks) == 1
    assert sla_checks[0].status == "fail"
    assert "fin_metric_vintages" in sla_checks[0].detail


def test_wave_scheduler_honors_merge_existing_false_for_macro_us_fred(
    tmp_path: Path,
) -> None:
    ref_store = ReferenceStore(tmp_path / "state")
    cat_store = LakeCatalogStore(tmp_path / "state")
    lake_root = tmp_path / "lake"
    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=cat_store)
    reader = LakePartitionReader(lake_root=lake_root)

    # Seed stale pseudo-vintage row in macro/us_indicator_vintages.parquet
    stale = pl.DataFrame(
        {
            "indicator_code": ["US_BOND_YIELD_10Y"],
            "series_id": ["DGS10"],
            "obs_date": [date(2026, 5, 11)],
            "available_date": [date(2026, 5, 12)],
            "realtime_start": [date(2026, 5, 11)],
            "value": [0.0425],
            "unit": ["decimal_rate"],
            "frequency": ["daily"],
            "is_pit_revised": [False],
        }
    )
    writer.write_dataset_frame("macro_us_indicator_vintages", stale)

    fresh = stale.with_columns(
        pl.lit(date(2026, 5, 12)).alias("realtime_start"),
        pl.lit(date(2026, 5, 13)).alias("available_date"),
    )
    scheduler = DataLakeWaveScheduler(
        reference_store=ref_store,
        catalog_store=cat_store,
        lake_writer=writer,
        task_handlers={
            "macro_us_indicator_vintages": lambda _d: WaveTaskPayload(
                frame=fresh,
                partition_key="all",
                merge_existing=False,
            )
        },
    ).with_hooks(WaveSchedulerHooks(dq_gate=LakeDQGateService(catalog_store=cat_store)))
    outcome = scheduler.run_single_dataset(
        "macro_us_indicator_vintages",
        target_date=date(2026, 5, 15),
    )
    assert outcome.status == "success"
    persisted = reader.read_dataset("macro_us_indicator_vintages")
    assert persisted.height == 1
    assert persisted["realtime_start"].item() == date(2026, 5, 12)


def test_incremental_small_batch_skips_partial_statistical_sla_but_fails_all_null(
    tmp_path: Path,
) -> None:
    """Small Wave 2 financial deltas with >= 1 non-null must not falsely degrade."""
    cat_store = LakeCatalogStore(tmp_path / "state")
    gate = LakeDQGateService(catalog_store=cat_store)

    small_partial = pl.DataFrame(
        {
            "instrument_id": [101, 102],
            "period_end_date": [date(2026, 9, 30), date(2026, 9, 30)],
            "ann_date": [date(2026, 12, 18), date(2026, 12, 18)],
            "first_ann_date": [date(2026, 12, 18), date(2026, 12, 18)],
            "available_date": [date(2026, 12, 19), date(2026, 12, 19)],
            "report_type": [1, 1],
            "statement_type": ["income", "income"],
            "update_flag": [0, 0],
            "total_revenue": [100.0, 200.0],
            "net_profit_parent": [10.0, None],
            "total_assets": [None, None],
            "total_liabilities": [None, None],
            "parent_equity": [None, None],
            "operating_cash_flow": [None, None],
            "basic_eps": [None, None],
        }
    )
    inc_outcome = gate.evaluate(
        "fin_statement_vintages",
        small_partial,
        options=LakeDQEvaluationOptions(incremental_merge=True),
    )
    assert inc_outcome.status == "ready"

    # Full-partition check (incremental_merge=False) stays strict
    full_outcome = gate.evaluate(
        "fin_statement_vintages",
        small_partial,
        options=LakeDQEvaluationOptions(incremental_merge=False),
    )
    assert full_outcome.status == "degraded"
    assert full_outcome.degraded_reason is not None
    assert "net_profit_parent" in full_outcome.degraded_reason

    # All-null batch (0/2) still degrades even when incremental_merge=True
    all_null = small_partial.with_columns(
        pl.lit(None, dtype=pl.Float64).alias("net_profit_parent")
    )
    zero_outcome = gate.evaluate(
        "fin_statement_vintages",
        all_null,
        options=LakeDQEvaluationOptions(incremental_merge=True),
    )
    assert zero_outcome.status == "degraded"
    assert zero_outcome.degraded_reason is not None
    assert "net_profit_parent" in zero_outcome.degraded_reason


def test_bootstrap_single_file_checkpoint_is_scoped_by_year_range(
    tmp_path: Path,
) -> None:
    """Single-file bootstrap checkpoints must be scoped by (start_year, end_year)."""
    lake_root = tmp_path / "lake"
    ref_store = ReferenceStore(tmp_path / "state")
    cat_store = LakeCatalogStore(tmp_path / "state")
    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=cat_store)
    reader = LakePartitionReader(lake_root=lake_root)
    doctor = DataLakeDoctor(
        lake_reader=reader, reference_store=ref_store, catalog_store=cat_store
    )
    calls: list[tuple[str, int]] = []

    def _fetch(dataset_key: str, year: int) -> pl.DataFrame:
        calls.append((dataset_key, year))
        return pl.DataFrame(
            {
                "indicator_code": ["CN_CPI"],
                "obs_date": [date(year, 1, 1)],
                "period_end_date": [date(year, 1, 31)],
                "available_date": [date(year, 2, 12)],
                "value": [0.02],
                "frequency": ["monthly"],
                "unit": ["decimal_rate"],
            }
        )

    bootstrap = DataLakeBootstrap(
        reference_store=ref_store,
        catalog_store=cat_store,
        lake_writer=writer,
        doctor=doctor,
        sources=BootstrapSources(
            calendar_fetcher=lambda: [
                (date(2015, 1, 5), True),
                (date(2026, 1, 5), True),
            ],
            instrument_fetcher=lambda: [],
            yearly_dataset_fetcher=_fetch,
            dataset_keys=("macro_cn_indicator_vintages",),
        ),
    )

    rep_2026 = bootstrap.run(start_year=2026, end_year=2026)
    assert rep_2026.skipped_from_checkpoint == 0
    assert calls == [("macro_cn_indicator_vintages", 2026)]

    # Different historical range 2014-2015 MUST fetch instead of colliding on ':all'
    rep_hist = bootstrap.run(start_year=2014, end_year=2015)
    assert rep_hist.skipped_from_checkpoint == 0
    assert calls == [
        ("macro_cn_indicator_vintages", 2026),
        ("macro_cn_indicator_vintages", 2015),
    ]

    # Re-running the exact same 2014-2015 range skips cleanly via checkpoint
    rep_hist_repeat = bootstrap.run(start_year=2014, end_year=2015)
    assert rep_hist_repeat.skipped_from_checkpoint == 1
    assert calls == [
        ("macro_cn_indicator_vintages", 2026),
        ("macro_cn_indicator_vintages", 2015),
    ]
