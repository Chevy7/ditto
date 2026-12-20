"""Batch C (local-215) application-layer tests: panel masks, health radar & DAG."""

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
from ditto_application.factor_engine.panel_builder import (
    FactorPanelBuilder,
    PanelBuildRequest,
)
from ditto_application.factor_engine.tradable_mask import (
    TradableMaskConfig,
    apply_tradable_mask,
)
from ditto_application.processes.ingestion.wave_scheduler import (
    DataLakeWaveScheduler,
    WaveSchedulerHooks,
    WaveTaskPayload,
)
from ditto_application.queries.system_data_health import SystemDataHealthQueryService
from ditto_data.ingestion.guards import FuyaoEmergencyFallbackGuard
from ditto_data.lake.cache import LakeHotCache
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.services.lake_v2_runtime import build_lake_v2_runtime
from ditto_data.state.control_store import (
    InstrumentMasterRow,
    LakeCommitRecord,
)
from ditto_kernel.query_clock import QueryClock
from ditto_strategy.spec_v3.models import UniverseMaskBlock


@pytest.mark.unit
@pytest.mark.pit
def test_t31_t32_panel_audit_delay_raw_close_face_value_and_sw_l1_pit(
    tmp_path: Path,
) -> None:
    """Verify audit mask, delayed_disclosure_flag PIT, raw_close & SW_L1."""
    bundle = build_lake_v2_runtime(
        data_root=tmp_path / "data",
        state_root=tmp_path / "state",
    )
    store = bundle.control_store
    writer = bundle.partition_writer
    reader = bundle.partition_reader
    query = LakeQueryService(
        cache=LakeHotCache(reader=reader, control_store=store),
        control_store=store,
    )
    d1, d2 = date(2026, 4, 20), date(2026, 4, 21)
    store.upsert_trading_calendar(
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
    store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=1,
                ts_code="000001.SZ",
                ticker="000001",
                name="平安银行",
                asset_class="stock",
                exchange="SZSE",
                board="MAIN",
                list_date=date(1995, 1, 1),
            ),
            InstrumentMasterRow(
                instrument_id=2,
                ts_code="600519.SH",
                ticker="600519",
                name="低价老股",
                asset_class="stock",
                exchange="SSE",
                board="MAIN",
                list_date=date(1995, 1, 1),
            ),
        ]
    )

    # Stock 1: raw_close=10.0, adj_factor=1.0 -> eq.close=10.0; non-standard audit
    # + delayed disclosure.
    # Stock 2: raw_close=1.50, adj_factor=20.0 -> eq.close=30.0 (high adjusted!)
    # but face-value delisting mask MUST inspect eq.raw_close (< 2.0)!
    writer.write_partition(
        "equity_daily",
        pl.DataFrame(
            {
                "instrument_id": [1, 2],
                "ts_code": ["000001.SZ", "600519.SH"],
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
                "is_st": [False, False],
                "is_suspended": [False, False],
                "is_limit_up": [False, False],
                "is_limit_down": [False, False],
                "is_one_word_limit": [False, False],
                "board": ["main", "main"],
                "limit_rule": ["main_10pct", "main_10pct"],
                "source": ["tushare", "tushare"],
            }
        ),
        partition_key="2026",
    )
    writer.write_partition(
        "equity_daily_basic",
        pl.DataFrame(
            {
                "instrument_id": [1, 2],
                "ts_code": ["000001.SZ", "600519.SH"],
                "trade_date": [d1, d1],
                "turnover_rate": [0.01, 0.01],
                "turnover_rate_f": [0.015, 0.015],
                "volume_ratio": [1.0, 1.0],
                "pe": [10.0, 20.0],
                "pe_ttm": [10.0, 20.0],
                "pb": [1.0, 2.0],
                "ps": [1.0, 2.0],
                "ps_ttm": [1.0, 2.0],
                "dv_ratio": [0.02, 0.01],
                "dv_ttm": [0.02, 0.01],
                "total_share": [1e9, 1e9],
                "float_share": [1e9, 1e9],
                "free_share": [5e8, 5e8],
                "circ_mv": [5e10, 5e10],
                "total_mv": [5e10, 5e10],
            }
        ),
        partition_key="2026",
    )
    writer.write_partition(
        "equity_cyq_perf",
        pl.DataFrame(
            {
                "instrument_id": [1, 2],
                "ts_code": ["000001.SZ", "600519.SH"],
                "trade_date": [d1, d1],
                "his_low": [8.0, 1.0],
                "his_high": [12.0, 2.5],
                "cost_5pct": [9.0, 1.3],
                "cost_15pct": [9.5, 1.4],
                "cost_50pct": [10.0, 1.60],
                "cost_85pct": [10.5, 1.8],
                "cost_95pct": [11.0, 2.0],
                "weight_avg": [10.0, 1.60],
                "winner_rate": [50.0, 40.0],
            }
        ),
        partition_key="2026",
    )
    # Industry member has SW_L1 (l1_name="银行") and SW_L3 (industry_name="股份制银行").
    writer.write_partition(
        "ref_industry_member",
        pl.DataFrame(
            {
                "instrument_id": [1, 2],
                "ts_code": ["000001.SZ", "600519.SH"],
                "industry_code": ["801781.SI", "801121.SI"],
                "industry_name": ["股份制银行", "白酒III"],
                "l1_name": ["银行", "食品饮料"],
                "effective_from": [date(2020, 1, 1), date(2020, 1, 1)],
                "effective_to": [None, None],
            }
        ),
        partition_key="all",
    )
    # Audit + disclosure events (plus a FUTURE audit event on d2 as PIT sentinel).
    writer.write_partition(
        "equity_earnings_events",
        pl.DataFrame(
            {
                "instrument_id": [1, 2, 1, 2],
                "ts_code": ["000001.SZ", "600519.SH", "000001.SZ", "600519.SH"],
                "event_type": ["audit", "audit", "disclosure", "audit"],
                "end_date": [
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
                "update_flag": [0, 0, 0, 0],
                "p_change_min": [None, None, None, None],
                "p_change_max": [None, None, None, None],
                "net_profit_min": [None, None, None, None],
                "net_profit_max": [None, None, None, None],
                "revenue": [None, None, None, None],
                "n_income": [None, None, None, None],
                "summary": [None, None, None, None],
                "audit_result": ["保留意见", "标准无保留意见", None, "无法表示意见"],
                "pre_date": [None, None, date(2026, 4, 18), None],
                "modify_date": [None, None, "20260429", None],
            }
        ),
        partition_key="all",
    )

    builder = FactorPanelBuilder(lake_query=query, control_store=store)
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
def test_t34_system_data_health_fred_staleness_and_silent_drift_radar(
    tmp_path: Path,
) -> None:
    """FRED frequency-aware staleness heartbeat + >3d silent historical drift radar."""
    bundle = build_lake_v2_runtime(
        data_root=tmp_path / "data",
        state_root=tmp_path / "state",
    )
    store = bundle.control_store
    writer = bundle.partition_writer
    reader = bundle.partition_reader

    today = date.today()
    writer.write_partition(
        "macro_us_fred",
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
                "realtime_start": [today - timedelta(days=1)] * 5,
                "realtime_end": [date(9999, 12, 31)] * 5,
                "value": [4.2, 4.3, 7000.0, 315.0, 2.5],
                "need_pit": [False, False, False, True, True],
                "frequency": ["daily", "daily", "weekly", "monthly", "quarterly"],
                "unit": ["%", "%", "M$", "idx", "%"],
            }
        ),
        partition_key="all",
    )

    # Record a silent historical drift (>3d old rows modified) + a normal recent append.
    store.commit_lake_write(
        LakeCommitRecord(
            dataset_key="equity_daily",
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
    store.commit_lake_write(
        LakeCommitRecord(
            dataset_key="index_daily",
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
        control_store=store,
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
    assert view.silent_historical_drifts[0].dataset_key == "equity_daily"
    assert "global_macro" in view.affected_uses
    assert "historical_drift_audit" in view.affected_uses


@pytest.mark.unit
def test_t34_wave_scheduler_bounded_3_worker_dag_shared_context_and_hooks(
    tmp_path: Path,
) -> None:
    """Verify <=3 workers, topological order, ContextVar propagation & hooks."""
    bundle = build_lake_v2_runtime(
        data_root=tmp_path / "data",
        state_root=tmp_path / "state",
    )
    store = bundle.control_store
    writer = bundle.partition_writer
    reader = bundle.partition_reader
    target = date(2026, 4, 20)
    store.upsert_trading_calendar("SSE", [(target, True)])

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
            return WaveTaskPayload(
                frame=pl.DataFrame(),
                partition_key="all",
                optional_skip=True,
            )

        return _run

    datasets = (
        "index_daily",
        "index_valuation",
        "index_futures_basis",
        "equity_financial_raw",
        "equity_financial_ttm",
        "macro_cn_macro",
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
        control_store=store,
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
    assert completion_order.index("index_daily") < completion_order.index(
        "index_valuation"
    )
    assert completion_order.index("index_daily") < completion_order.index(
        "index_futures_basis"
    )
    assert completion_order.index("equity_financial_raw") < completion_order.index(
        "equity_financial_ttm"
    )

    # Monthly calendar refresh & weekly dual-source audit hooks fire on waves.
    scheduler.run_wave("monthly", target_date=target)
    scheduler.run_wave("weekly", target_date=target)
    assert monthly_cal_called == [target]
    assert weekly_audit_called == [target]
