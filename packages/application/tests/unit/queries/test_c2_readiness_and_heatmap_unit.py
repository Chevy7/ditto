"""Unit tests for C2.6 wave core criticality, AST deps, and 4-tuple DQ counts."""

from __future__ import annotations

from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Literal, cast
from zoneinfo import ZoneInfo

import polars as pl
from ditto_application.processes.research.factor_lab import FactorLabApplicationService
from ditto_application.queries.system_data_health import (
    BUSINESS_USE_REQUIREMENTS,
    SystemDataHealthQueryService,
    _evaluate_one_use,
)
from ditto_data.catalog.lake_catalog_store import (
    DatasetWatermarkRow,
    DQAnomalyInput,
    IngestionRunInput,
    LakeCatalogStore,
)
from ditto_data.ingestion.waves import WAVE1_CORE_DATASETS, wave1_failure_blocks_wave2
from ditto_features.panel.strategy_dependencies import (
    StrategySpecLike,
    extract_strategy_ast_datasets,
)
from ditto_kernel.query_clock import QueryClock


def test_rate_cn_yield_daily_is_core_and_macro_filter_dependency() -> None:
    """Verify rate_cn_yield_daily blocks wave2, uses, and ERP-filtered strategies."""
    assert "rate_cn_yield_daily" in WAVE1_CORE_DATASETS
    assert wave1_failure_blocks_wave2(["rate_cn_yield_daily"]) is True

    by_use = {
        spec.use_key: spec.required_datasets for spec in BUSINESS_USE_REQUIREMENTS
    }
    assert "rate_cn_yield_daily" in by_use["market_watch"]
    assert "rate_cn_yield_daily" in by_use["next_day_signals"]
    assert "rate_cn_yield_daily" in by_use["review"]

    spec = SimpleNamespace(
        universe=SimpleNamespace(
            asset_class="stock",
            exclude_recent_unlock_30d=False,
            exclude_recent_holder_reduce_30d=False,
            exclude_recent_earnings_loss_30d=False,
            exclude_non_standard_audit=False,
        ),
        regime=SimpleNamespace(
            macro_regime_filter="erp_high",
            benchmark_ma_window=None,
        ),
        alpha=SimpleNamespace(factors=(), composite_expression=None, filter_rules=()),
    )
    deps = extract_strategy_ast_datasets(cast(StrategySpecLike, spec))
    assert "rate_cn_yield_daily" in deps
    assert "idx_valuation_daily" in deps


def test_catalog_count_dq_anomalies_separates_blocking_and_total(
    tmp_path: Path,
) -> None:
    """0 blocking / 5 unresolved across >0 rows returns exact aggregate tuple."""
    store = LakeCatalogStore(tmp_path / "catalog.sqlite")
    for i in range(5):
        store.record_dq_anomaly(
            DQAnomalyInput(
                dataset_key="eq_cyq_perf_daily",
                trade_date=date(2026, 12, 24),
                instrument_id=None,
                severity="L3_DEGRADE_WITH_BADGE",
                rule_code=f"AUX_RULE_{i}",
                reason="auxiliary warning",
                disposition="open",
            )
        )
    # Resolved row should not inflate unresolved count
    store.record_dq_anomaly(
        DQAnomalyInput(
            dataset_key="eq_cyq_perf_daily",
            trade_date=date(2026, 12, 23),
            instrument_id=None,
            severity="L1_REJECT_WRITE",
            rule_code="OLD_RESOLVED",
            reason="already resolved",
            disposition="resolved",
        )
    )
    blocking, total = store.count_dq_anomalies()
    assert blocking == 0
    assert total == 5

    store.record_dq_anomaly(
        DQAnomalyInput(
            dataset_key="rate_cn_yield_daily",
            trade_date=date(2026, 12, 24),
            instrument_id=None,
            severity="L1_REJECT_WRITE",
            rule_code="CORE_MISSING",
            reason="missing curve",
            disposition="quarantined",
        )
    )
    blocking2, total2 = store.count_dq_anomalies()
    assert blocking2 == 1
    assert total2 == 6


def test_resolve_wave_cutoff_statuses_and_compute_monthly_regimes() -> None:
    """Verify wave cutoff state machine and FactorLab compute_monthly_regimes."""
    tz = ZoneInfo("Asia/Shanghai")
    anchor = date(2026, 12, 24)
    svc = object.__new__(SystemDataHealthQueryService)
    wm_ready = {
        "eq_bar_daily": DatasetWatermarkRow(
            dataset_key="eq_bar_daily",
            wave="wave1",
            latest_business_date=anchor,
            row_count=100,
            lake_generation_id=1,
            status="ready",
            source="tushare",
            degraded_reason=None,
            optional_skip=False,
            updated_at="2026-12-24T17:35:00+08:00",
        )
    }

    assert svc._resolve_wave_cutoff(
        wave_name="wave1",
        schedule_time_shanghai="17:30",
        now_shanghai=None,
        anchor_date=anchor,
        dataset_keys=("eq_bar_daily",),
        watermarks_by_key=wm_ready,
        last_run_at=None,
    ) == (None, "unknown")
    assert svc._resolve_wave_cutoff(
        wave_name="wave1",
        schedule_time_shanghai="17:30",
        now_shanghai=datetime(2026, 12, 24, 18, 0, tzinfo=tz),
        anchor_date=anchor,
        dataset_keys=("eq_bar_daily",),
        watermarks_by_key=wm_ready,
        last_run_at="2026-12-24T17:45:00+08:00",
    ) == (anchor, "caught_up")
    assert svc._resolve_wave_cutoff(
        wave_name="wave1",
        schedule_time_shanghai="17:30",
        now_shanghai=datetime(2026, 12, 24, 18, 0, tzinfo=tz),
        anchor_date=anchor,
        dataset_keys=("eq_bar_daily",),
        watermarks_by_key=wm_ready,
        last_run_at="2026-12-24T17:20:00+08:00",
    ) == (anchor, "ready")
    assert svc._resolve_wave_cutoff(
        wave_name="wave1",
        schedule_time_shanghai="17:30",
        now_shanghai=datetime(2026, 12, 24, 16, 0, tzinfo=tz),
        anchor_date=anchor,
        dataset_keys=("eq_bar_daily",),
        watermarks_by_key={},
        last_run_at=None,
    ) == (anchor, "pending_window")
    assert svc._resolve_wave_cutoff(
        wave_name="wave1",
        schedule_time_shanghai="17:30",
        now_shanghai=datetime(2026, 12, 24, 19, 0, tzinfo=tz),
        anchor_date=anchor,
        dataset_keys=("eq_bar_daily",),
        watermarks_by_key={},
        last_run_at=None,
    ) == (anchor, "overdue")
    # Non-daily weekly wave not caught up -> unknown (never weekday overdue)
    assert svc._resolve_wave_cutoff(
        wave_name="weekly",
        schedule_time_shanghai="Sat 07:00",
        now_shanghai=datetime(2026, 12, 24, 19, 0, tzinfo=tz),
        anchor_date=anchor,
        dataset_keys=("eq_bar_daily",),
        watermarks_by_key={},
        last_run_at=None,
    ) == (anchor, "unknown")
    # Saturday 10:00 after Friday 23:00 late run (anchor=Friday 2026-12-25) -> caught_up
    fri = date(2026, 12, 25)
    wm_fri = {
        "eq_bar_daily": DatasetWatermarkRow(
            dataset_key="eq_bar_daily",
            wave="wave1",
            latest_business_date=fri,
            row_count=100,
            lake_generation_id=1,
            status="ready",
            source="tushare",
            degraded_reason=None,
            optional_skip=False,
            updated_at="2026-12-25T23:05:00+08:00",
        )
    }
    assert svc._resolve_wave_cutoff(
        wave_name="wave1",
        schedule_time_shanghai="17:30",
        now_shanghai=datetime(2026, 12, 26, 10, 0, tzinfo=tz),
        anchor_date=fri,
        dataset_keys=("eq_bar_daily",),
        watermarks_by_key=wm_fri,
        last_run_at="2026-12-25T23:00:00+08:00",
    ) == (fri, "caught_up")
    # Corrupt last_run_at -> unknown
    assert svc._resolve_wave_cutoff(
        wave_name="wave1",
        schedule_time_shanghai="17:30",
        now_shanghai=datetime(2026, 12, 25, 19, 0),  # naive datetime handled
        anchor_date=fri,
        dataset_keys=("eq_bar_daily",),
        watermarks_by_key=wm_fri,
        last_run_at="not-an-iso",
    ) == (fri, "unknown")
    # wave4 missing calendar prev_trading_day -> (None, unknown)
    missing_ref_svc = object.__new__(SystemDataHealthQueryService)

    def _raise_lookup(_d: date) -> date:
        raise LookupError("empty calendar")

    missing_ref_svc._reference_store = cast(
        Any, SimpleNamespace(prev_trading_day=_raise_lookup)
    )
    assert missing_ref_svc._resolve_wave_cutoff(
        wave_name="wave4",
        schedule_time_shanghai="08:45",
        now_shanghai=datetime(2026, 12, 24, 9, 0, tzinfo=tz),
        anchor_date=anchor,
        dataset_keys=("eq_bar_daily",),
        watermarks_by_key={},
        last_run_at=None,
    ) == (None, "unknown")

    # FactorLab compute_monthly_regimes paths
    clock = QueryClock(as_of_date=date(2026, 3, 31), phase="POST_CLOSE")
    empty_ref = SimpleNamespace(resolve_instrument_id=lambda _code: None)
    svc_missing_ref = FactorLabApplicationService(
        factor_lab=cast(Any, None),
        factor_combiner=cast(Any, None),
        lake_query=cast(Any, SimpleNamespace()),
        reference_store=cast(Any, empty_ref),
    )
    assert (
        svc_missing_ref.compute_monthly_regimes(
            clock=clock, start_date=date(2026, 2, 1), end_date=date(2026, 3, 31)
        )
        == {}
    )

    frame_empty = SimpleNamespace(query=lambda *_a, **_kw: pl.DataFrame())
    ref_ok = SimpleNamespace(resolve_instrument_id=lambda _code: 900001)
    svc_empty_frame = FactorLabApplicationService(
        factor_lab=cast(Any, None),
        factor_combiner=cast(Any, None),
        lake_query=cast(Any, frame_empty),
        reference_store=cast(Any, ref_ok),
    )
    assert (
        svc_empty_frame.compute_monthly_regimes(
            clock=clock, start_date=date(2026, 2, 1), end_date=date(2026, 3, 31)
        )
        == {}
    )

    days = [date(2026, 1, 30)] + [date(2026, 2, d) for d in range(2, 15)]
    closes = [100.0] + [100.0 - i * 1.0 for i in range(1, len(days))]
    bars_df = pl.DataFrame({"trade_date": days, "close": closes})
    lake_ok = SimpleNamespace(query=lambda *_a, **_kw: bars_df)
    svc_ok = FactorLabApplicationService(
        factor_lab=cast(Any, None),
        factor_combiner=cast(Any, None),
        lake_query=cast(Any, lake_ok),
        reference_store=cast(Any, ref_ok),
    )
    regimes = svc_ok.compute_monthly_regimes(
        clock=clock, start_date=date(2026, 2, 1), end_date=date(2026, 2, 28)
    )
    assert regimes["2026-02"].regime == "crash"
    assert regimes["2026-02"].rule_version == "regime_rule_v1"

    # SSE calendar month-end closure: Fri 2026-05-29 POST_CLOSE closes May (30-31 wknd)
    may_days = [date(2026, 4, 30)] + [
        date(2026, 5, d) for d in range(11, 30) if date(2026, 5, d).weekday() < 5
    ]
    may_closes = [100.0] + [100.0 + i * 0.6 for i in range(1, len(may_days))]
    may_df = pl.DataFrame({"trade_date": may_days, "close": may_closes})
    ref_may = SimpleNamespace(
        resolve_instrument_id=lambda _code: 900001,
        list_trading_days=lambda _s, _e: tuple(may_days),
    )
    svc_may = FactorLabApplicationService(
        factor_lab=cast(Any, None),
        factor_combiner=cast(Any, None),
        lake_query=cast(Any, SimpleNamespace(query=lambda *_a, **_kw: may_df)),
        reference_store=cast(Any, ref_may),
    )
    may_regimes = svc_may.compute_monthly_regimes(
        clock=QueryClock(as_of_date=date(2026, 5, 29), phase="POST_CLOSE"),
        start_date=date(2026, 5, 1),
        end_date=date(2026, 5, 29),
    )
    assert may_regimes["2026-05"].regime == "uptrend"


def test_saturday_signal_gate_does_not_step_back_twice(tmp_path: Path) -> None:
    from ditto_data.ingestion.guards import FuyaoEmergencyFallbackGuard
    from ditto_data.reference.store import ReferenceStore

    ref = ReferenceStore(tmp_path)
    thursday, friday, saturday = (date(2026, 12, day) for day in (24, 25, 26))
    ref.upsert_trading_calendar(
        "SSE", [(thursday, True), (friday, True), (saturday, False)]
    )
    svc = SystemDataHealthQueryService(
        reference_store=ref,
        catalog_store=LakeCatalogStore(tmp_path),
        fallback_guard=FuyaoEmergencyFallbackGuard(state_root=tmp_path),
    )
    for day, expected in ((saturday, friday), (friday, thursday)):
        assert (
            svc._resolve_gate_target_date(
                anchor_date=friday, phase="PRE_OPEN", calendar_seeded=True, today_cn=day
            )
            == expected
        )


def test_future_watermark_is_neither_usable_nor_a_completed_wave() -> None:
    service = object.__new__(SystemDataHealthQueryService)
    anchor = date(2026, 12, 25)
    future = date(2026, 12, 28)
    spec = BUSINESS_USE_REQUIREMENTS[0]
    rows = {
        ds: DatasetWatermarkRow(
            ds,
            "wave1",
            future,
            3,
            1,
            "ready",
            "tushare",
            None,
            False,
            "2026-12-26T00:00:00Z",
        )
        for ds in spec.required_datasets
    }
    assert not service._collect_dataset_health(rows, anchor_date=anchor)[3]
    use = _evaluate_one_use(
        spec,
        rows,
        calendar_seeded=True,
        fallback_enabled=False,
        any_populated_required=True,
        anchor_date=anchor,
    )
    assert use.latest_available_date is None
    assert use.status == "blocked"
    assert service._resolve_anchor_date(
        today_cn=date(2026, 12, 26), calendar_seeded=False, cal_max=future
    ) <= date(2026, 12, 26)


def test_wave_counts_exclude_empty_and_future_even_when_the_source_says_ready(
    tmp_path: Path,
) -> None:
    from ditto_data.ingestion.guards import FuyaoEmergencyFallbackGuard
    from ditto_data.reference.store import ReferenceStore

    ref = ReferenceStore(tmp_path)
    anchor = date(2026, 12, 25)
    ref.upsert_trading_calendar("SSE", [(date(2026, 12, 24), True), (anchor, True)])
    svc = SystemDataHealthQueryService(
        reference_store=ref,
        catalog_store=LakeCatalogStore(tmp_path),
        fallback_guard=FuyaoEmergencyFallbackGuard(state_root=tmp_path),
    )
    now = datetime(2026, 12, 26, 8, tzinfo=ZoneInfo("Asia/Shanghai"))
    for day, count, expected in (
        (anchor, 2, 1),
        (anchor, 0, 0),
        (date(2026, 12, 28), 3, 0),
    ):
        row = DatasetWatermarkRow(
            "eq_bar_daily",
            "wave1",
            day,
            count,
            1,
            "ready",
            "tushare",
            None,
            False,
            "2026-12-26T00:00:00Z",
        )
        waves = svc._build_wave_summaries(
            {"eq_bar_daily": row}, now_shanghai=now, anchor_date=anchor
        )
        wave = next(wave for wave in waves if wave.wave == "wave1")
        assert wave.ready_datasets == expected
        assert wave.cutoff_status == "overdue"


def test_empty_wave_and_future_watermark_never_satisfy_current_cutoff() -> None:
    service = object.__new__(SystemDataHealthQueryService)
    anchor = date(2026, 12, 25)
    for day, count in ((anchor, 0), (date(2026, 12, 28), 4)):
        rows = {
            "eq_bar_daily": DatasetWatermarkRow(
                "eq_bar_daily",
                "wave1",
                day,
                count,
                1,
                "ready",
                "tushare",
                None,
                False,
                "2026-12-26T00:00:00Z",
            )
        }
        assert service._resolve_wave_cutoff(
            wave_name="wave1",
            schedule_time_shanghai="17:30",
            now_shanghai=datetime(2026, 12, 26, 8, tzinfo=ZoneInfo("Asia/Shanghai")),
            anchor_date=anchor,
            dataset_keys=("eq_bar_daily",),
            watermarks_by_key=rows,
            last_run_at=None,
        ) == (anchor, "overdue")


def test_last_success_by_wave_survives_more_than_a_page_of_failed_runs(
    tmp_path: Path,
) -> None:
    store = LakeCatalogStore(tmp_path)
    assert store.last_success_by_wave() == {}
    store.record_ingestion_run(
        IngestionRunInput(
            wave="wave1", dataset_key="eq_bar_daily", status="success", rows_written=2
        )
    )
    last = store.list_ingestion_runs()[0].finished_at
    assert last
    for _ in range(26):
        store.record_ingestion_run(
            IngestionRunInput(wave="wave1", dataset_key="eq_bar_daily", status="failed")
        )
    store.record_ingestion_run(
        IngestionRunInput(wave="wave2", dataset_key="eq_bar_daily", status="skipped")
    )
    assert store.last_success_by_wave() == {"wave1": last}


def test_pre_open_use_and_waves_do_not_consume_same_day_close(tmp_path: Path) -> None:
    from unittest.mock import patch

    from ditto_data.ingestion.guards import FuyaoEmergencyFallbackGuard
    from ditto_data.reference.store import ReferenceStore

    day = date(2026, 12, 25)
    ref = ReferenceStore(tmp_path)
    ref.upsert_trading_calendar("SSE", [(date(2026, 12, 24), True), (day, True)])
    cat = LakeCatalogStore(tmp_path)
    spec = BUSINESS_USE_REQUIREMENTS[0]
    rows = [
        DatasetWatermarkRow(
            ds,
            "wave1",
            day,
            3,
            1,
            "ready",
            "tushare",
            None,
            False,
            "2026-12-25T01:00:00Z",
        )
        for ds in spec.required_datasets
    ]

    def at(hour: int):
        return SystemDataHealthQueryService(
            reference_store=ref,
            catalog_store=cat,
            fallback_guard=FuyaoEmergencyFallbackGuard(state_root=tmp_path),
            cst_clock=lambda: datetime(
                2026, 12, 25, hour, tzinfo=ZoneInfo("Asia/Shanghai")
            ),
        ).get_data_health()

    with patch.object(cat, "list_watermarks", return_value=rows):
        am, pm = at(9), at(17)
    assert am.latest_available_date is None
    assert am.use_readiness[0].latest_available_date is None
    assert sum(w.ready_datasets for w in am.waves) == 0
    assert pm.latest_available_date == pm.use_readiness[0].latest_available_date == day
    assert sum(w.ready_datasets for w in pm.waves) > 0


def test_weekend_pre_open_health_does_not_adopt_the_future_financial_date(
    tmp_path: Path,
) -> None:
    from unittest.mock import patch

    from ditto_data.ingestion.guards import FuyaoEmergencyFallbackGuard
    from ditto_data.reference.store import ReferenceStore

    fri = date(2026, 12, 25)
    sat = date(2026, 12, 26)
    mon = date(2026, 12, 28)
    ref = ReferenceStore(tmp_path)
    ref.upsert_trading_calendar("SSE", [(fri, True), (sat, False), (mon, True)])
    cat = LakeCatalogStore(tmp_path)

    def row(
        dataset: str, day: date, status: Literal["ready", "degraded"] = "ready"
    ) -> DatasetWatermarkRow:
        return DatasetWatermarkRow(
            dataset,
            "wave1",
            day,
            9,
            1,
            status,
            "test",
            "zero valid rows" if status == "degraded" else None,
            False,
            "2026-12-25T12:00:00Z",
        )

    rows = [
        row("eq_bar_daily", fri),
        row("fin_metric_vintages", mon),
        row("rate_cn_yield_daily", fri, "degraded"),
        row("eq_valuation_daily", date(2026, 12, 17)),
        row("fin_statement_vintages", fri),
        row("idx_bar_daily", fri),
    ]
    with patch.object(cat, "list_watermarks", return_value=rows):
        health = SystemDataHealthQueryService(
            reference_store=ref,
            catalog_store=cat,
            fallback_guard=FuyaoEmergencyFallbackGuard(state_root=tmp_path),
            cst_clock=lambda: datetime(
                2026, 12, 26, 9, tzinfo=ZoneInfo("Asia/Shanghai")
            ),
        ).get_data_health()
    assert health.current_clock == QueryClock.pre_open(sat)
    assert health.latest_available_date == fri
    datasets = {item.dataset_key: item for item in health.datasets}
    assert datasets["fin_metric_vintages"].latest_business_date == mon
    assert datasets["rate_cn_yield_daily"].degraded_reason == "zero valid rows"
    assert datasets["eq_valuation_daily"].latest_business_date == date(2026, 12, 17)
    factor = next(
        use for use in health.use_readiness if use.use_key == "factor_research"
    )
    assert factor.status == "blocked"
    assert factor.latest_available_date is None
    assert all(
        use.latest_available_date is None or use.latest_available_date <= fri
        for use in health.use_readiness
    )
