"""Application-layer PIT panel, health radar & bounded 3-worker DAG tests."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Generator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import date, timedelta
from pathlib import Path

import polars as pl
import pytest
from ditto_application.providers.lake import (
    WaveSchedulerSignalContext,
    _resolve_priority_audit_ts_codes,
)
from ditto_application.queries.system_data_health import SystemDataHealthQueryService
from ditto_data.catalog.lake_catalog_store import LakeCommitRecord
from ditto_data.ingestion.guards import FuyaoEmergencyFallbackGuard
from ditto_data.ingestion.wave_scheduler import (
    DataLakeWaveScheduler,
    WaveSchedulerHooks,
    WaveTaskPayload,
)
from ditto_data.lake.cache import LakeHotCache
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.services.lake_runtime import build_lake_runtime
from ditto_features.panel.panel_builder import (
    FactorPanelBuilder,
    PanelBuildRequest,
)
from ditto_features.panel.strategy_dependencies import (
    extract_expression_ast_datasets,
)
from ditto_features.panel.tradable_mask import (
    TradableMaskConfig,
    apply_tradable_mask,
)
from ditto_kernel.query_clock import QueryClock
from ditto_kernel.reference import InstrumentMasterRow, TaxonomySectorRow
from ditto_portfolio.account_ledger import AccountEventType
from ditto_strategy.specs.models import UniverseMaskBlock


@pytest.mark.unit
@pytest.mark.pit
def test_panel_audit_delay_raw_close_face_value_and_sw_l1_pit(
    tmp_path: Path,
) -> None:
    """Verify audit mask, delayed_disclosure_flag PIT, raw_close & SW_L1."""
    bundle = build_lake_runtime(
        data_root=tmp_path / "data",
        state_root=tmp_path / "state",
    )
    ref_store = bundle.reference_store
    cat_store = bundle.catalog_store
    writer = bundle.partition_writer
    reader = bundle.partition_reader
    query = LakeQueryService(
        cache=LakeHotCache(reader=reader, catalog_store=cat_store),
        reference_store=ref_store,
    )
    d1, d2 = date(2026, 4, 20), date(2026, 4, 21)
    ref_store.upsert_trading_calendar(
        "SSE",
        [
            (date(2026, 4, 15), True),
            (date(2026, 4, 16), True),
            (date(2026, 4, 17), True),
            (d1, True),
            (d2, True),
            (date(2026, 4, 22), True),
        ],
    )
    ref_store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=1,
                vendor_code="000001.SZ",
                ticker="000001",
                name="平安银行",
                asset_class="stock",
                exchange="SZSE",
                board="MAIN",
                list_date=date(1995, 1, 1),
            ),
            InstrumentMasterRow(
                instrument_id=2,
                vendor_code="600519.SH",
                ticker="600519",
                name="低价老股",
                asset_class="stock",
                exchange="SSE",
                board="MAIN",
                list_date=date(1995, 1, 1),
            ),
        ]
    )

    ref_store.upsert_taxonomy_sectors(
        [
            TaxonomySectorRow(
                taxonomy="sw_pit",
                sector_code="801780.SI",
                sector_name="银行",
                level=1,
            ),
            TaxonomySectorRow(
                taxonomy="sw_pit",
                sector_code="801120.SI",
                sector_name="食品饮料",
                level=1,
            ),
        ]
    )

    # Stock 1: raw_close=10.0, adj_factor=1.0 -> eq.close=10.0; non-standard audit
    # + delayed disclosure.
    # Stock 2: raw_close=1.50, adj_factor=20.0 -> eq.close=30.0 (high adjusted!)
    # but face-value delisting mask MUST inspect eq.raw_close (< 2.0)!
    writer.write_partition(
        "eq_bar_daily",
        pl.DataFrame(
            {
                "instrument_id": [1, 2],
                "trade_date": [d1, d1],
                "open": [10.0, 1.50],
                "high": [10.5, 1.55],
                "low": [9.8, 1.45],
                "close": [10.0, 1.50],
                "pre_close": [9.9, 1.48],
                "volume": [100_000.0, 200_000.0],
                "amount": [5e7, 5e7],
                "adj_factor": [1.0, 20.0],
                "adj_status": ["OK", "OK"],
                "up_limit": [11.0, 1.65],
                "down_limit": [9.0, 1.35],
                "is_suspended": [False, False],
                "limit_rule": ["main_10pct", "main_10pct"],
            }
        ),
        partition_key="2026",
    )
    writer.write_partition(
        "eq_valuation_daily",
        pl.DataFrame(
            {
                "instrument_id": [1, 2],
                "trade_date": [d1, d1],
                "free_float_turnover_rate": [0.015, 0.015],
                "volume_ratio": [1.0, 1.0],
                "pe": [10.0, 20.0],
                "pe_ttm": [10.0, 20.0],
                "pb": [1.0, 2.0],
                "ps": [1.0, 2.0],
                "ps_ttm": [1.0, 2.0],
                "dividend_yield": [0.02, 0.01],
                "dividend_yield_ttm": [0.02, 0.01],
                "total_shares": [1e9, 1e9],
                "float_shares": [1e9, 1e9],
                "free_float_shares": [5e8, 5e8],
                "float_market_cap": [5e10, 5e10],
                "total_market_cap": [5e10, 5e10],
            }
        ),
        partition_key="2026",
    )
    writer.write_partition(
        "eq_chip_distribution_daily",
        pl.DataFrame(
            {
                "instrument_id": [1, 2],
                "trade_date": [d1, d1],
                "hist_low_price": [8.0, 1.0],
                "hist_high_price": [12.0, 2.5],
                "chip_cost_p05": [9.0, 1.3],
                "chip_cost_p15": [9.5, 1.4],
                "chip_cost_p50": [10.0, 1.60],
                "chip_cost_p85": [10.5, 1.8],
                "chip_cost_p95": [11.0, 2.0],
                "weighted_avg_cost": [10.0, 1.60],
                "winner_rate": [0.50, 0.40],
            }
        ),
        partition_key="2026",
    )
    # Industry member has SW_L1 (l1_code -> 银行 / 食品饮料) and SW_L3.
    writer.write_partition(
        "ref_industry_intervals",
        pl.DataFrame(
            {
                "taxonomy": ["sw_pit", "sw_pit"],
                "instrument_id": [1, 2],
                "l1_code": ["801780.SI", "801120.SI"],
                "l2_code": ["801781.SI", "801121.SI"],
                "l3_code": ["801782.SI", "801122.SI"],
                "raw_effective_from": [date(2020, 1, 1), date(2020, 1, 1)],
                "effective_from": [date(2020, 1, 1), date(2020, 1, 1)],
                "effective_to": [date(9999, 12, 31), date(9999, 12, 31)],
                "available_date": [date(2020, 1, 1), date(2020, 1, 1)],
            }
        ),
        partition_key="all",
    )
    # Audit + disclosure events (plus a FUTURE audit event on d2 as PIT sentinel).
    writer.write_partition(
        "fin_earnings_events",
        pl.DataFrame(
            {
                "instrument_id": [1, 2, 1, 2],
                "event_type": ["audit", "audit", "disclosure", "audit"],
                "period_end_date": [
                    date(2025, 12, 31),
                    date(2025, 12, 31),
                    date(2025, 12, 31),
                    date(2026, 3, 31),
                ],
                "ann_date": [
                    date(2026, 4, 15),
                    date(2026, 4, 15),
                    date(2026, 4, 16),
                    d2,  # Future sentinel: must NOT leak at POST_CLOSE(d1)!
                ],
                "available_date": [
                    date(2026, 4, 16),
                    date(2026, 4, 16),
                    date(2026, 4, 17),
                    date(2026, 4, 22),
                ],
                "event_key": ["a1", "a2", "d1", "a3"],
                "event_stage": ["audit", "audit", "disclosure", "audit"],
                "is_cancelled": [False, False, False, False],
                "superseded_date": [date(9999, 12, 31)] * 4,
                "update_flag": [0, 0, 0, 0],
                "net_profit_yoy_min": [None, None, None, None],
                "net_profit_yoy_max": [None, None, None, None],
                "net_profit_min": [None, None, None, None],
                "net_profit_max": [None, None, None, None],
                "total_revenue": [None, None, None, None],
                "net_profit_parent": [None, None, None, None],
                "summary": [None, None, None, None],
                "audit_result": ["保留意见", "标准无保留意见", None, "无法表示意见"],
                "pre_date": [None, None, date(2026, 4, 18), None],
                "modify_date": [None, None, "20260429", None],
            }
        ),
        partition_key="all",
    )

    builder = FactorPanelBuilder(
        lake_query=query, reference_store=ref_store, catalog_store=cat_store
    )
    mask_cfg = TradableMaskConfig(
        min_adv_20d=0.0,
        exclude_non_standard_audit=True,
        exclude_face_value_delisting_risk=True,
    )
    panel = builder.build_panel(
        PanelBuildRequest(
            clock=QueryClock.post_close(d1),
            start_date=d1,
            end_date=d1,
            dependencies=(
                "eq.raw_close",
                "eq.weighted_avg_cost",
                "eq.delayed_disclosure_flag",
            ),
            mask_config=mask_cfg,
        )
    )
    by_id = {int(r["instrument_id"]): r for r in panel.to_dicts()}

    # SW_L1 enforced for industry / eq.industry (never SW_L3).
    assert by_id[1]["industry"] == "银行"
    assert by_id[2]["industry"] == "食品饮料"
    # Raw vs adjusted close + unadjusted weighted_avg_cost ratio.
    assert by_id[2]["eq.close"] == pytest.approx(30.0)
    assert by_id[2]["eq.raw_close"] == pytest.approx(1.50)
    assert by_id[2]["eq.raw_close"] / by_id[2]["eq.weighted_avg_cost"] == pytest.approx(
        1.50 / 1.60
    )
    # Audit & delayed disclosure flags (Stock 2 future audit on d2 did NOT leak!).
    assert by_id[1]["has_non_standard_audit"] is True
    assert by_id[2]["has_non_standard_audit"] is False
    assert by_id[1]["eq.delayed_disclosure_flag"] is True
    assert by_id[2]["eq.delayed_disclosure_flag"] is False

    masked, summary = apply_tradable_mask(panel, mask_cfg)
    assert summary.excluded_non_standard_audit == 1  # Stock 1
    assert (
        summary.excluded_face_value_delisting_risk == 1
    )  # Stock 2 (raw_close=1.50 < 2.0)
    assert masked["__tradable_mask__"].to_list() == [False, False]

    # UniverseMaskBlock canonical serialization keeps hash when flags are False.
    default_block = UniverseMaskBlock()
    assert "exclude_non_standard_audit" not in default_block.to_canonical_dict()
    assert "exclude_face_value_delisting_risk" not in default_block.to_canonical_dict()
    strict_block = UniverseMaskBlock(
        exclude_non_standard_audit=True,
        exclude_face_value_delisting_risk=True,
    )
    canon = strict_block.to_canonical_dict()
    assert canon["exclude_non_standard_audit"] is True
    assert canon["exclude_face_value_delisting_risk"] is True


@pytest.mark.unit
def test_system_data_health_fred_staleness_and_silent_drift_radar(
    tmp_path: Path,
) -> None:
    """FRED frequency-aware staleness heartbeat + >3d silent historical drift radar."""
    bundle = build_lake_runtime(
        data_root=tmp_path / "data",
        state_root=tmp_path / "state",
    )
    ref_store = bundle.reference_store
    cat_store = bundle.catalog_store
    writer = bundle.partition_writer
    reader = bundle.partition_reader

    today = date.today()
    writer.write_partition(
        "macro_us_indicator_vintages",
        pl.DataFrame(
            {
                "indicator_code": [
                    "US_10Y_YIELD",
                    "US_SOFR",
                    "US_FED_WALCL",
                    "US_CPI_INDEX",
                    "US_GDP_QOQ",
                ],
                "series_id": ["DGS10", "SOFR", "WALCL", "CPIAUCSL", "A191RL1Q225SBEA"],
                "obs_date": [
                    today - timedelta(days=2),  # daily fresh (<=7d)
                    today - timedelta(days=12),  # daily stale (>7d)
                    today - timedelta(days=25),  # weekly stale (>16d)
                    today - timedelta(days=60),  # monthly stale (>48d)
                    today - timedelta(days=130),  # quarterly stale (>115d)
                ],
                "available_date": [today] * 5,
                "realtime_start": [today - timedelta(days=1)] * 5,
                "value": [4.2, 4.3, 7000.0, 315.0, 2.5],
                "is_pit_revised": [False, False, False, True, True],
                "frequency": ["daily", "daily", "weekly", "monthly", "quarterly"],
                "unit": ["%", "%", "M$", "idx", "%"],
            }
        ),
        partition_key="all",
    )

    # Record a silent historical drift (>3d old rows modified) + a normal recent append.
    cat_store.commit_lake_write(
        LakeCommitRecord(
            dataset_key="eq_bar_daily",
            partition_key="2025",
            wave="wave1",
            latest_business_date=today,
            row_count=100,
            checksum_sha256="abc",
            drift_counts=(0, 0, 5),
            drift_date_range=(today - timedelta(days=10), today),
            drift_sample_keys=("1|2025-01-02",),
        )
    )
    cat_store.commit_lake_write(
        LakeCommitRecord(
            dataset_key="idx_bar_daily",
            partition_key="2026",
            wave="wave1",
            latest_business_date=today,
            row_count=50,
            checksum_sha256="def",
            drift_counts=(10, 0, 0),
            drift_date_range=(today, today),
        )
    )

    svc = SystemDataHealthQueryService(
        reference_store=ref_store,
        catalog_store=cat_store,
        fallback_guard=FuyaoEmergencyFallbackGuard(
            state_root=tmp_path / "state" / "runtime"
        ),
        lake_reader=reader,
    )
    view = svc.get_data_health()
    stale_codes = {entry.indicator_code for entry in view.stale_fred_series}
    assert stale_codes == {"US_SOFR", "US_FED_WALCL", "US_CPI_INDEX", "US_GDP_QOQ"}
    assert "US_10Y_YIELD" not in stale_codes
    assert len(view.silent_historical_drifts) == 1
    assert view.silent_historical_drifts[0].dataset_key == "eq_bar_daily"
    assert "global_macro" in view.affected_uses
    assert "historical_drift_audit" in view.affected_uses


@pytest.mark.unit
def test_wave_scheduler_bounded_3_worker_dag_shared_context_and_hooks(
    tmp_path: Path,
) -> None:
    """Verify <=3 workers, topological order, ContextVar propagation & hooks."""
    bundle = build_lake_runtime(
        data_root=tmp_path / "data",
        state_root=tmp_path / "state",
    )
    ref_store = bundle.reference_store
    cat_store = bundle.catalog_store
    writer = bundle.partition_writer
    reader = bundle.partition_reader
    target = date(2026, 4, 20)
    ref_store.upsert_trading_calendar("SSE", [(target, True)])

    wave_token: ContextVar[str] = ContextVar("test_wave_shared_client", default="none")
    lock = threading.Lock()
    active_count = 0
    max_active = 0
    seen_tokens: dict[str, str] = {}
    completion_order: list[str] = []

    def _make_handler(ds: str) -> Callable[[date], WaveTaskPayload]:
        def _run(_d: date) -> WaveTaskPayload:
            nonlocal active_count, max_active
            with lock:
                active_count += 1
                max_active = max(max_active, active_count)
                seen_tokens[ds] = wave_token.get()
            time.sleep(0.03)
            with lock:
                active_count -= 1
                completion_order.append(ds)
            if ds == "idx_bar_daily":
                return WaveTaskPayload(
                    frame=pl.DataFrame(
                        {
                            "instrument_id": [1],
                            "trade_date": [_d],
                            "open": [3500.0],
                            "high": [3520.0],
                            "low": [3490.0],
                            "close": [3510.0],
                            "pre_close": [3500.0],
                            "volume": [1000.0],
                            "amount": [3.5e6],
                            "change_rate": [0.0028],
                        }
                    ),
                    partition_key=str(_d.year),
                )
            if ds == "fin_statement_vintages":
                return WaveTaskPayload(
                    frame=pl.DataFrame(
                        {
                            "instrument_id": [1],
                            "period_end_date": [date(_d.year, 3, 31)],
                            "available_date": [_d],
                            "first_ann_date": [_d],
                            "ann_date": [_d],
                            "statement_type": ["income"],
                            "report_type": ["1"],
                            "update_flag": ["0"],
                            "company_type": ["1"],
                            "period_type": ["Q1"],
                            "total_revenue": [1e9],
                            "operating_cost": [7e8],
                            "operating_profit": [2e8],
                            "net_profit_parent": [1.5e8],
                            "basic_eps": [0.5],
                            "rd_expense": [5e7],
                            "total_shares": [3e8],
                            "total_assets": [5e9],
                            "total_liabilities": [2e9],
                            "parent_equity": [3e9],
                            "cash_and_equivalents": [8e8],
                            "total_current_assets": [2e9],
                            "total_current_liabilities": [1e9],
                            "operating_cash_flow": [1.8e8],
                            "capex": [3e7],
                            "free_cashflow": [1.5e8],
                        }
                    ),
                    partition_key=str(_d.year),
                )
            return WaveTaskPayload(
                frame=pl.DataFrame(),
                partition_key="all",
                optional_skip=True,
            )

        return _run

    datasets = (
        "idx_bar_daily",
        "idx_valuation_daily",
        "fut_index_basis_daily",
        "fin_statement_vintages",
        "fin_metric_vintages",
        "macro_cn_indicator_vintages",
    )
    handlers = {ds: _make_handler(ds) for ds in datasets}

    @contextmanager
    def _shared_ctx() -> Generator[str]:
        tok = wave_token.set("shared-wave-client-v1")
        try:
            yield "shared-wave-client-v1"
        finally:
            wave_token.reset(tok)

    monthly_cal_called: list[date] = []
    weekly_audit_called: list[date] = []

    scheduler = DataLakeWaveScheduler(
        reference_store=ref_store,
        catalog_store=cat_store,
        lake_writer=writer,
        lake_reader=reader,
        task_handlers=handlers,
    ).with_hooks(
        WaveSchedulerHooks(
            wave_context_factory=_shared_ctx,
            on_monthly_calendar_refresh=monthly_cal_called.append,
            on_weekly_dual_source_audit=weekly_audit_called.append,
            max_workers=3,
        )
    )

    report = scheduler.run_wave("wave1", target_date=target, only_datasets=datasets)
    # Deterministic outcome order matches target_datasets.
    assert tuple(o.dataset_key for o in report.outcomes) == datasets
    # Bounded concurrency: <= 3 workers active at once, and > 1 ran in parallel.
    assert 2 <= max_active <= 3
    # ContextVar propagated to every worker thread!
    assert all(tok == "shared-wave-client-v1" for tok in seen_tokens.values())
    # Topological dependencies strictly respected.
    assert completion_order.index("idx_bar_daily") < completion_order.index(
        "idx_valuation_daily"
    )
    assert completion_order.index("idx_bar_daily") < completion_order.index(
        "fut_index_basis_daily"
    )
    assert completion_order.index("fin_statement_vintages") < completion_order.index(
        "fin_metric_vintages"
    )

    # Monthly calendar refresh & weekly dual-source audit hooks fire on waves.
    scheduler.run_wave("monthly", target_date=target)
    scheduler.run_wave("weekly", target_date=target)
    assert monthly_cal_called == [target]
    assert weekly_audit_called == [target]


@pytest.mark.unit
@pytest.mark.pit
def test_delayed_disclosure_causality_signed_direction_and_signal_gate(
    tmp_path: Path,
) -> None:
    """Verify advancing disclosure does not flag, future modify_date does not leak."""
    bundle = build_lake_runtime(
        data_root=tmp_path / "data",
        state_root=tmp_path / "state",
    )
    ref_store = bundle.reference_store
    cat_store = bundle.catalog_store
    writer = bundle.partition_writer
    query = bundle.query_service

    ref_store.upsert_trading_calendar(
        "SSE",
        [
            (
                date(2026, 1, 1) + timedelta(days=i),
                (date(2026, 1, 1) + timedelta(days=i)).weekday() < 5,
            )
            for i in range(150)
        ],
    )
    ref_store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=1,
                vendor_code="000001.SZ",
                ticker="000001",
                name="平安银行",
                asset_class="stock",
                exchange="SZSE",
                board="main",
                list_date=date(2000, 1, 1),
                delist_date=None,
                is_active=True,
            ),
            InstrumentMasterRow(
                instrument_id=2,
                vendor_code="600519.SH",
                ticker="600519",
                name="贵州茅台",
                asset_class="stock",
                exchange="SSE",
                board="main",
                list_date=date(2001, 8, 27),
                delist_date=None,
                is_active=True,
            ),
            InstrumentMasterRow(
                instrument_id=3,
                vendor_code="000002.SZ",
                ticker="000002",
                name="万科A",
                asset_class="stock",
                exchange="SZSE",
                board="main",
                list_date=date(2000, 1, 1),
                delist_date=None,
                is_active=True,
            ),
        ]
    )
    feb2 = date(2026, 2, 2)
    apr6 = date(2026, 4, 6)
    apr15 = date(2026, 4, 15)
    bar_rows = [
        (iid, code, td)
        for td in (feb2, apr6, apr15)
        for iid, code in ((1, "000001.SZ"), (2, "600519.SH"), (3, "000002.SZ"))
    ]
    writer.write_partition(
        "eq_bar_daily",
        pl.DataFrame(
            {
                "instrument_id": [r[0] for r in bar_rows],
                "trade_date": [r[2] for r in bar_rows],
                "open": [10.0] * len(bar_rows),
                "high": [10.2] * len(bar_rows),
                "low": [9.8] * len(bar_rows),
                "close": [10.0] * len(bar_rows),
                "pre_close": [10.0] * len(bar_rows),
                "volume": [1e6] * len(bar_rows),
                "amount": [1e7] * len(bar_rows),
                "adj_factor": [1.0] * len(bar_rows),
                "adj_status": ["OK"] * len(bar_rows),
                "up_limit": [11.0] * len(bar_rows),
                "down_limit": [9.0] * len(bar_rows),
                "limit_rule": ["main_10pct"] * len(bar_rows),
                "is_suspended": [False] * len(bar_rows),
            }
        ),
        partition_key="2026",
    )
    # Stock 1: single row with modify_date postponed +15d (Apr 10 -> Apr 25);
    #          must NOT leak onto Feb 2, DOES flag on Apr 15.
    # Stock 2: moved EARLIER by 15d (Apr 25 -> Apr 10); must NEVER flag.
    # Stock 3: two causal announcements (Jan 15 pre Apr 10, then Apr 3 pre Apr 25);
    #          must NOT flag on Feb 2, DOES flag causally on Apr 6 (after Apr 3 ann).
    writer.write_partition(
        "fin_earnings_events",
        pl.DataFrame(
            {
                "instrument_id": [1, 2, 3, 3],
                "event_type": ["disclosure"] * 4,
                "period_end_date": [date(2025, 12, 31)] * 4,
                "ann_date": [
                    date(2026, 1, 15),
                    date(2026, 1, 15),
                    date(2026, 1, 15),
                    date(2026, 4, 3),
                ],
                "available_date": [
                    date(2026, 1, 16),
                    date(2026, 1, 16),
                    date(2026, 1, 16),
                    date(2026, 4, 4),
                ],
                "event_key": ["e1", "e2", "e3", "e4"],
                "event_stage": ["disclosure"] * 4,
                "is_cancelled": [False] * 4,
                "superseded_date": [date(9999, 12, 31)] * 4,
                "update_flag": [0, 0, 0, 1],
                "net_profit_yoy_min": [None, None, None, None],
                "net_profit_yoy_max": [None, None, None, None],
                "net_profit_min": [None, None, None, None],
                "net_profit_max": [None, None, None, None],
                "total_revenue": [None, None, None, None],
                "net_profit_parent": [None, None, None, None],
                "summary": [None, None, None, None],
                "pre_date": [
                    date(2026, 4, 10),
                    date(2026, 4, 25),
                    date(2026, 4, 10),
                    date(2026, 4, 25),
                ],
                "modify_date": ["20260425", "20260410", None, None],
            }
        ),
        partition_key="all",
    )

    builder = FactorPanelBuilder(
        lake_query=query, reference_store=ref_store, catalog_store=cat_store
    )
    panel = builder.build_panel(
        PanelBuildRequest(
            clock=QueryClock.post_close(apr15),
            start_date=feb2,
            end_date=apr15,
            dependencies=("eq.delayed_disclosure_flag",),
        )
    )
    flags = {
        (int(r["instrument_id"]), r["trade_date"]): bool(
            r["eq.delayed_disclosure_flag"]
        )
        for r in panel.to_dicts()
    }
    # Stock 1: no look-ahead on Feb 2 or Apr 6; flags on Apr 15 after pre_date Apr 10.
    assert flags[(1, feb2)] is False
    assert flags[(1, apr6)] is False
    assert flags[(1, apr15)] is True
    # Stock 2: moved earlier -> never delayed!
    assert flags[(2, feb2)] is False
    assert flags[(2, apr6)] is False
    assert flags[(2, apr15)] is False
    # Stock 3: multi-row revision -> False on Feb 2, True causally on Apr 6 & Apr 15.
    assert flags[(3, feb2)] is False
    assert flags[(3, apr6)] is True
    assert flags[(3, apr15)] is True

    # AST resolver maps delayed_disclosure_flag cleanly via schema_dictionary.
    inferred = extract_expression_ast_datasets(
        "not eq.delayed_disclosure_flag and not has_non_standard_audit"
    )
    assert "fin_earnings_events" in inferred


@pytest.mark.unit
def test_system_health_ignores_recent_t1_merge_and_surfaces_fred_read_error(
    tmp_path: Path,
) -> None:
    """Routine T+1 merge must NOT degrade health; corrupt FRED parquet MUST surface."""
    bundle = build_lake_runtime(
        data_root=tmp_path / "data",
        state_root=tmp_path / "state",
    )
    ref_store = bundle.reference_store
    cat_store = bundle.catalog_store
    writer = bundle.partition_writer
    reader = bundle.partition_reader

    d_old = date(2026, 1, 5)
    d_t1 = date(2026, 6, 15)
    d_t = date(2026, 6, 16)
    ref_store.upsert_trading_calendar("SSE", [(d_old, True), (d_t1, True), (d_t, True)])
    ref_store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=10,
                vendor_code="510300.SH",
                ticker="510300",
                name="沪深300ETF",
                asset_class="etf",
                exchange="SSE",
                board=None,
                list_date=date(2012, 5, 28),
                delist_date=None,
                is_active=True,
                etf_category="broad_equity",
                settlement_cycle=1,
                price_limit_rate=0.10,
                nav_lag_days=0,
            )
        ]
    )
    base_df = pl.DataFrame(
        {
            "instrument_id": [10, 10],
            "trade_date": [d_old, d_t1],
            "available_date": [d_old, d_t],
            "unit_nav": [4.0, None],
            "accum_nav": [4.5, 4.6],
            "fund_shares": [5e8, 5e8],
            "share_available_date": [d_old, d_t],
        }
    )
    writer.write_partition("etf_nav_daily", base_df, partition_key="2026")
    # Routine T+1 Wave 4 merge updates ONLY d_t1's unit_nav (1 day old).
    t1_update = base_df.filter(pl.col("trade_date") == d_t1).with_columns(
        pl.lit(4.11).alias("unit_nav")
    )
    writer.write_partition(
        "etf_nav_daily", t1_update, partition_key="2026", merge_existing=True
    )

    # Write a corrupt Parquet for macro_us_indicator_vintages to surface errors.
    fred_path = bundle.lake_root / "macro" / "us_indicator_vintages.parquet"
    fred_path.parent.mkdir(parents=True, exist_ok=True)
    fred_path.write_bytes(b"NOT_A_PARQUET_FILE")

    svc = SystemDataHealthQueryService(
        reference_store=ref_store,
        catalog_store=cat_store,
        fallback_guard=FuyaoEmergencyFallbackGuard(
            state_root=tmp_path / "state" / "runtime"
        ),
        tushare_configured=True,
        fred_configured=True,
        lake_reader=reader,
    )
    # Routine drift row on d_t1 has business_date_min == d_t1 (NOT d_old).
    drifts = cat_store.list_drift_logs(dataset_key="etf_nav_daily", limit=10)
    mod_drift = next(r for r in drifts if r.rows_modified > 0)
    assert mod_drift.business_date_min == d_t1
    assert mod_drift.business_date_max == d_t1

    # Corrupt FRED file must surface __FRED_LAKE_READ_ERROR__ rather than return ().
    stale = svc._detect_stale_fred_series(today=d_t)
    assert len(stale) == 1
    assert stale[0].indicator_code == "__FRED_LAKE_READ_ERROR__"


@pytest.mark.unit
def test_resolve_priority_audit_ts_codes_merges_holdings_and_watchlist(
    tmp_path: Path,
) -> None:
    """Cover _resolve_priority_audit_ts_codes with holdings (buy/sell) + watchlist."""
    from typing import Any, cast

    bundle = build_lake_runtime(
        data_root=tmp_path / "data",
        state_root=tmp_path / "state",
    )
    ref_store = bundle.reference_store
    ref_store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=1,
                vendor_code="000001.SZ",
                ticker="000001",
                name="平安银行",
                asset_class="stock",
                exchange="SZSE",
                board="main",
                list_date=date(2000, 1, 1),
                delist_date=None,
                is_active=True,
            ),
            InstrumentMasterRow(
                instrument_id=2,
                vendor_code="600519.SH",
                ticker="600519",
                name="贵州茅台",
                asset_class="stock",
                exchange="SSE",
                board="main",
                list_date=date(2001, 8, 27),
                delist_date=None,
                is_active=True,
            ),
            InstrumentMasterRow(
                instrument_id=3,
                vendor_code="000002.SZ",
                ticker="000002",
                name="万科A",
                asset_class="stock",
                exchange="SZSE",
                board="main",
                list_date=date(2000, 1, 1),
                delist_date=None,
                is_active=True,
            ),
        ]
    )

    class _Acct:
        account_id = "acct-1"

    class _Ev:
        def __init__(
            self,
            instrument_id: int | None,
            event_type: AccountEventType,
            quantity: float,
        ) -> None:
            self.instrument_id = instrument_id
            self.event_type = event_type
            self.quantity = quantity

    class _Journal:
        def list_accounts(self) -> list[_Acct]:
            return [_Acct()]

        def list_events(self, _aid: str) -> list[_Ev]:
            return [
                _Ev(None, AccountEventType.DEPOSIT, 0.0),
                _Ev(1, AccountEventType.BUY, 200.0),
                _Ev(1, AccountEventType.SELL, 100.0),
                _Ev(2, AccountEventType.OPENING_POSITION, 100.0),
                _Ev(2, AccountEventType.TRANSFER_OUT, 100.0),
            ]

    class _WatchItem:
        def __init__(self, instrument_id: int) -> None:
            self.instrument_id = instrument_id

    class _MarketStore:
        def list_watchlist_items(self) -> list[_WatchItem]:
            return [_WatchItem(3)]

    ctx = WaveSchedulerSignalContext(
        eod_signal_automation=cast(Any, None),
        strategy_store=cast(Any, None),
        signal_store=cast(Any, None),
        account_journal=cast(Any, _Journal()),
        market_store=cast(Any, _MarketStore()),
    )
    codes = _resolve_priority_audit_ts_codes(ctx, ref_store)
    # Stock 1 held (net 100), Stock 2 sold out (net 0), Stock 3 watchlisted.
    assert codes == ("000001.SZ", "000002.SZ")

    empty_ctx = WaveSchedulerSignalContext(
        eod_signal_automation=cast(Any, None),
        strategy_store=cast(Any, None),
        signal_store=cast(Any, None),
    )
    assert _resolve_priority_audit_ts_codes(empty_ctx, ref_store) == ()
