"""Integration tests for AST signal gate, C0 provenance, 5D SLO, and alerts."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

import polars as pl
import pytest
from ditto_application.processes.alerts.catalog import ALERT_RULE_CATALOG
from ditto_application.processes.alerts.preferences_store import (
    SQLiteAlertPreferencesStore,
)
from ditto_application.processes.alerts.service import (
    AlertChannelReadiness,
    TieredAlertService,
)
from ditto_application.queries.system_data_health import (
    SignalReadinessSources,
    SystemDataHealthQueryService,
)
from ditto_data.catalog.lake_catalog_store import (
    IngestionRunInput,
    LakeCatalogStore,
)
from ditto_data.config import DataSourceSettings
from ditto_data.errors.network import DataSourceError
from ditto_data.ingestion import signal_gate as signal_gate_mod
from ditto_data.ingestion.guards import FuyaoEmergencyFallbackGuard
from ditto_data.ingestion.signal_gate import (
    PerStrategyGateDecision,
    StrategyDatasetRequirement,
    evaluate_per_strategy_signal_gate,
)
from ditto_data.ingestion.wave_scheduler import (
    DataLakeWaveScheduler,
    WaveSchedulerHooks,
    WaveTaskPayload,
)
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.writer import LakePartitionWriter, LakeWriteOptions
from ditto_data.reference.store import ReferenceStore
from ditto_data.services.lake_runtime import (
    build_lake_wave_handlers,
    fetch_c0_bars_eltdx_emergency,
)
from ditto_data.sources.eltdx.adapter import EldtxDailyBar
from ditto_features.panel.strategy_dependencies import (
    extract_expression_ast_datasets,
    extract_strategy_ast_datasets,
)
from ditto_kernel.reference import InstrumentMasterRow
from ditto_platform.foundation.db.sqlite_pool import SQLitePool
from ditto_platform.services.notification import (
    ChannelDeliveryResult,
    NotificationLevel,
)
from ditto_strategy.specs.models import (
    AlphaFactorTerm,
    AlphaRankingBlock,
    RegimeExitBlock,
    ScreenerFilterRule,
    StrategySpec,
    UniverseMaskBlock,
)
from ditto_strategy.specs.store import (
    EodSignalItem,
    EodSignalPackage,
    SQLiteEodSignalStore,
    SQLiteStrategySpecStore,
)


def _seed_calendar(ref: ReferenceStore, start: date, end: date) -> list[date]:
    rows: list[tuple[date, bool]] = []
    days: list[date] = []
    cur = start
    while cur <= end:
        is_open = cur.weekday() < 5
        rows.append((cur, is_open))
        if is_open:
            days.append(cur)
        cur += timedelta(days=1)
    ref.upsert_trading_calendar("SSE", rows)
    return days


def _seed_instruments(ref: ReferenceStore) -> None:
    ref.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=1,
                vendor_code="000001.SZ",
                ticker="000001",
                name="PingAn",
                asset_class="stock",
                exchange="SZSE",
                list_date=date(2010, 1, 1),
            ),
            InstrumentMasterRow(
                instrument_id=2,
                vendor_code="510300.SH",
                ticker="510300",
                name="HS300ETF",
                asset_class="etf",
                exchange="SSE",
                list_date=date(2012, 5, 28),
            ),
            InstrumentMasterRow(
                instrument_id=3,
                vendor_code="000300.SH",
                ticker="000300",
                name="CSI300",
                asset_class="index",
                exchange="SSE",
                list_date=date(2005, 4, 8),
            ),
        ]
    )


def _eq_bar(day: date, close: float = 10.0, adj: float = 1.5) -> pl.DataFrame:
    return pl.DataFrame(
        {
            "instrument_id": [1],
            "trade_date": [day],
            "open": [close],
            "high": [close],
            "low": [close],
            "close": [close],
            "pre_close": [close],
            "volume": [100_000.0],
            "amount": [1_000_000.0],
            "adj_factor": [adj],
            "up_limit": [round(close * 1.1, 2)],
            "down_limit": [round(close * 0.9, 2)],
            "limit_rule": ["main_10pct"],
            "limit_source": ["exchange"],
            "is_suspended": [False],
            "adj_status": ["OK"],
        }
    )


def _eq_val(day: date) -> pl.DataFrame:
    return pl.DataFrame(
        {
            "instrument_id": [1],
            "trade_date": [day],
            "pe": [11.5],
            "pe_ttm": [12.0],
            "pb": [1.5],
            "ps": [1.9],
            "ps_ttm": [2.0],
            "dividend_yield": [0.02],
            "dividend_yield_ttm": [0.02],
            "total_market_cap": [1e10],
            "float_market_cap": [8e9],
            "turnover_rate": [0.02],
            "free_float_turnover_rate": [0.03],
            "volume_ratio": [1.1],
            "total_shares": [1e9],
            "float_shares": [8e8],
            "free_float_shares": [6e8],
        }
    )


def _eq_chip(day: date) -> pl.DataFrame:
    return pl.DataFrame(
        {
            "instrument_id": [1],
            "trade_date": [day],
            "hist_low_price": [8.0],
            "hist_high_price": [12.0],
            "chip_cost_p05": [8.5],
            "chip_cost_p15": [9.0],
            "chip_cost_p50": [10.0],
            "chip_cost_p85": [11.0],
            "chip_cost_p95": [11.5],
            "weighted_avg_cost": [10.1],
            "winner_rate": [0.65],
        }
    )


class _StubAlertTransport:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str, str, frozenset[str]]] = []

    def channel_readiness(self) -> AlertChannelReadiness:
        return AlertChannelReadiness(
            macos_available=True, macos_enabled=True, email_configured=True
        )

    def send_direct(
        self,
        *,
        title: str,
        body: str,
        level: NotificationLevel,
        channels: object,
        subtitle: str | None = None,
        sound: str | None = None,
    ) -> dict[str, ChannelDeliveryResult]:
        del level, subtitle, sound
        ch_set = (
            frozenset(str(c) for c in channels)
            if isinstance(channels, (list, set, frozenset, tuple))
            else frozenset()
        )
        self.sent.append((title, body, ",".join(sorted(ch_set)), ch_set))
        return {
            ch: ChannelDeliveryResult(channel=ch, ok=True, status="sent")
            for ch in ch_set
        }

    def extra_legacy_channels(self) -> frozenset[str]:
        return frozenset()

    def send_legacy_template(self, *args: object, **kwargs: object) -> dict[str, bool]:
        del args, kwargs
        return {}


class _StubEldtxAdapter:
    def __init__(self, bars_by_code: dict[str, list[object]]) -> None:
        self._bars = bars_by_code

    def fetch_daily_bars(self, symbol: str, *, count: int = 10) -> tuple[object, ...]:
        del count
        return tuple(self._bars.get(symbol, ()))


@pytest.mark.integration
def test_ast_dependency_resolver_replaces_regex_and_handles_let_and_aliases() -> None:
    """AST resolver maps canonical/aliased DSL refs without regex prefix guessing."""
    assert not hasattr(signal_gate_mod, "_DSL_PREFIX_TO_DATASET")
    assert not hasattr(signal_gate_mod, "extract_strategy_dsl_datasets")

    # Local `let` variable names must NOT be misclassified as external datasets.
    expr_deps = extract_expression_ast_datasets(
        "winner_rate = eq.close / ts_delay(eq.close, 5); cs_rank(winner_rate)"
    )
    assert expr_deps == frozenset({"eq_bar_daily"})

    # Canonical & legacy alias expressions resolve accurately via schema_dictionary.
    assert extract_expression_ast_datasets(
        "cs_rank(eq.winner_rate) + cs_zscore(fin.roe_ttm) + fut.annualized_basis_rate"
    ) == frozenset(
        {
            "eq_chip_distribution_daily",
            "fin_metric_vintages",
            "fut_index_basis_daily",
        }
    )
    assert extract_expression_ast_datasets("cs_rank(eq.cost_50pct)") == frozenset(
        {"eq_chip_distribution_daily"}
    )

    now = datetime(2026, 6, 1, 9, 0, tzinfo=UTC)
    spec = StrategySpec(
        strategy_id="strat-ast",
        version=1,
        name="AST Multi-Domain",
        universe=UniverseMaskBlock(
            asset_class="stock",
            exclude_recent_unlock_30d=True,
        ),
        alpha=AlphaRankingBlock(
            factors=(
                AlphaFactorTerm(
                    name="chip_roe",
                    expression="cs_rank(eq.winner_rate) + cs_rank(fin.roe_ttm)",
                    weight=1.0,
                ),
            ),
            filter_rules=(
                ScreenerFilterRule(
                    column="eq.pledge_ratio", operator="lt", threshold=0.3
                ),
            ),
            top_k=5,
        ),
        regime=RegimeExitBlock(benchmark_ma_window=20),
        created_at=now,
        updated_at=now,
    )
    assert extract_strategy_ast_datasets(spec) == frozenset(
        {
            "eq_bar_daily",
            "eq_valuation_daily",
            "eq_chip_distribution_daily",
            "fin_metric_vintages",
            "corp_share_unlock_events",
            "corp_equity_pledge_weekly",
            "idx_bar_daily",
        }
    )


@pytest.mark.integration
def test_per_strategy_zero_collateral_isolation_wave3_recovery_and_c3_silence(
    tmp_path: Path,
) -> None:
    """Dual-strategy gate: price-vol A emits in wave2 while chip B waits for wave3."""
    ref = ReferenceStore(tmp_path)
    cat = LakeCatalogStore(tmp_path)
    _seed_calendar(ref, date(2026, 6, 1), date(2026, 6, 15))
    _seed_instruments(ref)
    writer = LakePartitionWriter(
        lake_root=tmp_path / "lake", catalog_store=cat, reference_store=ref
    )
    reader = LakePartitionReader(tmp_path / "lake")
    target = date(2026, 6, 10)
    now = datetime(2026, 6, 1, 9, 0, tzinfo=UTC)

    strat_a = StrategySpec(
        strategy_id="strat-pv",
        version=1,
        name="PriceVol A",
        universe=UniverseMaskBlock(asset_class="stock"),
        alpha=AlphaRankingBlock(
            factors=(
                AlphaFactorTerm(
                    name="mom",
                    expression="cs_rank(eq.close / ts_delay(eq.close, 5))",
                    weight=1.0,
                ),
            ),
            top_k=5,
        ),
        state="active",
        created_at=now,
        updated_at=now,
    )
    strat_b = StrategySpec(
        strategy_id="strat-chip",
        version=1,
        name="Chip B",
        universe=UniverseMaskBlock(asset_class="stock"),
        alpha=AlphaRankingBlock(
            factors=(
                AlphaFactorTerm(
                    name="chip", expression="cs_rank(eq.winner_rate)", weight=1.0
                ),
            ),
            top_k=5,
        ),
        state="active",
        created_at=now,
        updated_at=now,
    )
    reqs = (
        StrategyDatasetRequirement(
            strategy_id=strat_a.strategy_id,
            strategy_name=strat_a.name,
            asset_class="stock",
            required_datasets=extract_strategy_ast_datasets(strat_a),
        ),
        StrategyDatasetRequirement(
            strategy_id=strat_b.strategy_id,
            strategy_name=strat_b.name,
            asset_class="stock",
            required_datasets=extract_strategy_ast_datasets(strat_b),
        ),
    )

    chip_should_fail = [True]
    emitted_calls: list[tuple[date, tuple[str, ...] | None, tuple[str, ...]]] = []
    tier2_alerts: list[tuple[date, tuple[str, ...]]] = []
    partial_holds: list[
        tuple[date, tuple[str, ...], tuple[PerStrategyGateDecision, ...]]
    ] = []

    def _on_signal(
        d: date,
        *,
        degraded_datasets: tuple[str, ...] = (),
        only_strategy_ids: tuple[str, ...] | None = None,
    ) -> None:
        emitted_calls.append((d, only_strategy_ids, degraded_datasets))

    def _chip_handler(d: date) -> WaveTaskPayload:
        if chip_should_fail[0]:
            raise RuntimeError("cyq_perf timeout")
        return WaveTaskPayload(frame=_eq_chip(d), partition_key=str(d.year))

    def _c3_skip(_d: date) -> WaveTaskPayload:
        return WaveTaskPayload(
            frame=pl.DataFrame(),
            partition_key="2026",
            optional_skip=True,
            degraded_reason="C3 permission unavailable",
        )

    sched = DataLakeWaveScheduler(
        reference_store=ref,
        catalog_store=cat,
        lake_writer=writer,
        lake_reader=reader,
        task_handlers={
            "eq_bar_daily": lambda d: WaveTaskPayload(
                frame=_eq_bar(d), partition_key=str(d.year)
            ),
            "eq_valuation_daily": lambda d: WaveTaskPayload(
                frame=_eq_val(d), partition_key=str(d.year)
            ),
            "eq_chip_distribution_daily": _chip_handler,
            "eq_dragon_tiger_seat_daily": _c3_skip,
        },
        on_eod_signal_ready=_on_signal,
    ).with_hooks(
        WaveSchedulerHooks(
            active_strategy_requirements_resolver=lambda: reqs,
            on_tier2_degraded_alert=lambda d, ds: tier2_alerts.append((d, ds)),
            on_partial_hold_alert=lambda d, e, h: partial_holds.append((d, e, h)),
            max_workers=1,
        )
    )

    # Wave 1 succeeds for eq_bar_daily + eq_valuation_daily
    w1 = sched.run_wave(
        "wave1",
        target_date=target,
        only_datasets=("eq_bar_daily", "eq_valuation_daily"),
    )
    assert not w1.failed_datasets

    # Wave 2: eq_chip_distribution_daily fails + C3 dragon_tiger optional_skip
    w2 = sched.run_wave(
        "wave2",
        target_date=target,
        only_datasets=("eq_chip_distribution_daily", "eq_dragon_tiger_seat_daily"),
    )
    assert w2.triggered_downstream_signal is True
    by_sid = {d.strategy_id: d for d in w2.strategy_gate_decisions}
    assert by_sid["strat-pv"].status == "emitted"
    assert by_sid["strat-chip"].status == "held_pending_recovery"
    assert by_sid["strat-chip"].blocked_by_datasets == ("eq_chip_distribution_daily",)
    # Strategy A emitted immediately; Strategy B held; partial-hold alert fired!
    assert len(emitted_calls) == 1
    assert emitted_calls[0][1] == ("strat-pv",)
    assert len(partial_holds) == 1
    assert partial_holds[0][1] == ("strat-pv",)

    # Wave 3: eq_chip_distribution_daily recovers -> ONLY Strategy B emits!
    chip_should_fail[0] = False
    w3 = sched.run_wave("wave3", target_date=target)
    assert w3.triggered_downstream_signal is True
    assert len(emitted_calls) == 2
    assert emitted_calls[1][1] == ("strat-chip",)
    # Re-running Wave 3 is idempotent (neither Strategy A nor B re-emits!)
    w3_again = sched.run_wave("wave3", target_date=target)
    assert w3_again.triggered_downstream_signal is False
    assert len(emitted_calls) == 2

    # When ONLY C3 table is optional_skip on a fresh date, zero tier2 push alert fires!
    next_day = date(2026, 6, 11)
    tier2_alerts.clear()
    sched.run_wave(
        "wave1",
        target_date=next_day,
        only_datasets=("eq_bar_daily", "eq_valuation_daily"),
    )
    sched.run_wave(
        "wave2",
        target_date=next_day,
        only_datasets=("eq_chip_distribution_daily", "eq_dragon_tiger_seat_daily"),
    )
    assert tier2_alerts == []


@pytest.mark.integration
def test_c0_eltdx_emergency_provenance_5d_slo_and_new_q11_alerts(
    tmp_path: Path,
) -> None:
    """Verify C0 eltdx_emergency provenance, 5D SLO health view, and 3 new Q11 rules."""
    ref = ReferenceStore(tmp_path)
    cat = LakeCatalogStore(tmp_path)
    d1 = date(2026, 6, 8)
    d2 = date(2026, 6, 9)
    _seed_calendar(ref, date(2026, 6, 1), d2)
    _seed_instruments(ref)
    writer = LakePartitionWriter(
        lake_root=tmp_path / "lake", catalog_store=cat, reference_store=ref
    )
    reader = LakePartitionReader(tmp_path / "lake")
    fb_guard = FuyaoEmergencyFallbackGuard(state_root=tmp_path)

    # Seed day 1 from primary tushare with adj_factor=1.5
    writer.write_partition(
        "eq_bar_daily", _eq_bar(d1, close=10.0, adj=1.5), partition_key="2026"
    )
    writer.write_partition("eq_valuation_daily", _eq_val(d1), partition_key="2026")
    writer.write_partition("eq_valuation_daily", _eq_val(d2), partition_key="2026")

    # Day 2: Tushare down -> eltdx emergency fallback preserves local adj_factor=1.5
    fb_guard.set_enabled(True, reason="tushare_outage")
    eltdx = _StubEldtxAdapter(
        {
            "000001.SZ": [
                EldtxDailyBar("000001.SZ", d1, 10.0, 10.2, 9.9, 10.0, 100_000.0, 1e6),
                EldtxDailyBar(
                    "000001.SZ", d2, 10.1, 10.5, 10.0, 10.4, 120_000.0, 1.24e6
                ),
            ],
            "510300.SH": [
                EldtxDailyBar("510300.SH", d2, 4.0, 4.1, 3.95, 4.05, 500_000.0, 2e6),
            ],
            "000300.SH": [
                EldtxDailyBar(
                    "000300.SH", d1, 3500.0, 3520.0, 3490.0, 3500.0, 1e8, 1e11
                ),
                EldtxDailyBar(
                    "000300.SH", d2, 3510.0, 3550.0, 3505.0, 3535.0, 1.1e8, 1.1e11
                ),
            ],
        }
    )
    eq_batch = fetch_c0_bars_eltdx_emergency(
        dataset_key="eq_bar_daily",
        eltdx_adapter=eltdx,
        reference_store=ref,
        target_date=d2,
        fallback_guard=fb_guard,
        lake_reader=reader,
    )
    assert (
        eq_batch.source,
        eq_batch.frame.height,
        eq_batch.frame["adj_factor"].to_list(),
        eq_batch.frame["pre_close"].to_list(),
        eq_batch.frame["volume"].to_list(),
        eq_batch.frame["amount"].to_list(),
        eq_batch.frame["is_suspended"].to_list(),
    ) == ("eltdx_emergency", 1, [1.5], [10.0], [120_000.0], [1.24e6], [False])

    etf_batch = fetch_c0_bars_eltdx_emergency(
        dataset_key="etf_bar_daily",
        eltdx_adapter=eltdx,
        reference_store=ref,
        target_date=d2,
        fallback_guard=fb_guard,
        lake_reader=reader,
    )
    assert (
        etf_batch.source,
        etf_batch.frame.height,
        etf_batch.frame["volume"].to_list(),
        etf_batch.frame["amount"].to_list(),
    ) == ("eltdx_emergency", 1, [500_000.0], [2e6])

    idx_batch = fetch_c0_bars_eltdx_emergency(
        dataset_key="idx_bar_daily",
        eltdx_adapter=eltdx,
        reference_store=ref,
        target_date=d2,
        fallback_guard=fb_guard,
        lake_reader=reader,
    )
    assert idx_batch.source == "eltdx_emergency"
    assert idx_batch.frame["change_rate"].to_list()[0] == pytest.approx(0.01)

    # Write emergency batch -> watermark & generation stamped with eltdx_emergency
    writer.write_partition(
        "eq_bar_daily",
        eq_batch.frame,
        partition_key="2026",
        options=LakeWriteOptions(
            source=eq_batch.source,
            degraded_reason=eq_batch.degraded_reason,
        ),
    )
    wm = cat.get_watermark("eq_bar_daily")
    assert wm is not None
    assert wm.source == "eltdx_emergency"

    # EodSignalPackage round-trips data_provenance cleanly in SQLite
    ws_pool = SQLitePool(str(tmp_path / "workstation.sqlite"))
    sig_store = SQLiteEodSignalStore(ws_pool)
    sig_store.init_schema()
    strat_store = SQLiteStrategySpecStore(ws_pool)
    strat_store.init_schema()
    now = datetime(2026, 6, 9, 10, 0, tzinfo=UTC)
    active_spec = StrategySpec(
        strategy_id="strat-chip-live",
        version=1,
        name="Live Chip",
        universe=UniverseMaskBlock(asset_class="stock"),
        alpha=AlphaRankingBlock(
            factors=(
                AlphaFactorTerm(
                    name="chip", expression="cs_rank(eq.winner_rate)", weight=1.0
                ),
            ),
            top_k=5,
        ),
        state="active",
        created_at=now,
        updated_at=now,
    )
    strat_store.save(active_spec)
    pkg = EodSignalPackage(
        package_id="pkg-emg-1",
        strategy_id="strat-chip-live",
        strategy_version=1,
        strategy_name="Live Chip",
        signal_date=d2,
        intended_trade_date=date(2026, 6, 10),
        spec_hash="h1",
        created_at=now,
        items=(
            EodSignalItem(
                signal_id="s1",
                instrument_id=1,
                ticker="000001.SZ",
                name="PingAn",
                direction="buy",
                target_weight=1.0,
                score=1.0,
                rank=1,
                reference_price=10.4,
            ),
        ),
        degraded_datasets=("eq_bar_daily",),
        data_provenance=(("eq_bar_daily", "eltdx_emergency"),),
    )
    sig_store.save_package(pkg)
    reloaded = sig_store.list_by_date(d2)
    assert reloaded[0].data_provenance == (("eq_bar_daily", "eltdx_emergency"),)

    # SystemDataHealthQueryService exposes 5D SLO, telemetry & strategy gate matrix
    health_svc = SystemDataHealthQueryService(
        reference_store=ref,
        catalog_store=cat,
        fallback_guard=fb_guard,
        lake_reader=reader,
        signal_sources=SignalReadinessSources(strat_store, sig_store),
    )
    # An identically dated, identically numbered receipt for a different spec
    # must never become evidence that this active strategy shipped.
    assert (
        health_svc.get_data_health().signal_dispatches[active_spec.strategy_id].state
        == "missing"
    )
    sig_store.save_package(replace(pkg, spec_hash=active_spec.spec_hash))
    view = health_svc.get_data_health()
    receipt = view.signal_dispatches[active_spec.strategy_id]
    assert (receipt.scheduled_at.date(), receipt.item_count, receipt.issued_at) == (
        d2,
        1,
        now,
    )
    assert receipt.state == "sent"
    # A source outage must not turn a known delivery into a missing package
    # or hide the independently computed eligibility for this strategy.
    with patch.object(sig_store, "list_by_date", side_effect=OSError("unavailable")):
        disconnected = health_svc.get_data_health()
    assert disconnected.strategy_gate_decisions == view.strategy_gate_decisions
    assert active_spec.strategy_id not in disconnected.signal_dispatches
    assert health_svc.get_data_health().signal_dispatches == view.signal_dispatches
    by_ds = {d.dataset_key: d for d in view.datasets}
    assert (
        by_ds["eq_bar_daily"].criticality_tier,
        by_ds["eq_bar_daily"].authority_tier,
        by_ds["eq_bar_daily"].data_provenance,
    ) == ("C0", "statutory_exchange", "eltdx_emergency")
    assert by_ds["eq_bar_daily"].max_staleness_days is not None
    assert (
        "strat-chip-live" in by_ds["eq_chip_distribution_daily"].promoted_by_strategies
    )
    assert view.ingestion_telemetry is not None
    assert view.ingestion_telemetry.circuit_breaker_state in {
        "closed",
        "open",
        "half_open",
    }
    assert (
        len(view.strategy_gate_decisions),
        view.strategy_gate_decisions[0].status,
        "eq_chip_distribution_daily"
        in view.strategy_gate_decisions[0].blocked_by_datasets,
    ) == (1, "held_pending_recovery", True)

    # Package evidence is an as-issued fact, even after another failure and
    # more than a full diagnostic page of unrelated ingestion attempts.
    sig_store.save_package(
        replace(
            pkg, spec_hash=active_spec.spec_hash, created_at=now + timedelta(hours=5)
        )
    )
    for wave, status, hour, count in (
        ("wave2", "failed", 12, 0),
        ("wave3", "success", 14, 1),
        ("wave2", "failed", 16, 0),
    ):
        with patch(
            "ditto_data.catalog.lake_catalog_store._now_iso",
            return_value=now.replace(hour=hour).isoformat(),
        ):
            cat.record_ingestion_run(
                IngestionRunInput(
                    wave=wave,
                    dataset_key="eq_chip_distribution_daily",
                    target_date=d2,
                    status=status,
                    rows_written=count,
                )
            )

    def dispatch_state() -> str:
        return (
            health_svc.get_data_health()
            .signal_dispatches[active_spec.strategy_id]
            .state
        )

    assert dispatch_state() == "reissued"
    for _ in range(121):
        cat.record_ingestion_run(
            IngestionRunInput(
                wave="wave2",
                dataset_key="eq_bar_daily",
                target_date=d1,
                status="skipped",
            )
        )
    assert dispatch_state() == "reissued"


@pytest.mark.integration
def test_new_q11_alerts_and_scheduler_historical_tamper_hook(
    tmp_path: Path,
) -> None:
    """Verify 3 new Q11 rules (dedup) and scheduler L1 tamper callback hook."""
    from ditto_data.lake.writer import LakeWriteOptions

    ref = ReferenceStore(tmp_path)
    cat = LakeCatalogStore(tmp_path)
    _seed_calendar(ref, date(2026, 6, 1), date(2026, 6, 15))
    _seed_instruments(ref)
    writer = LakePartitionWriter(
        lake_root=tmp_path / "lake", catalog_store=cat, reference_store=ref
    )
    reader = LakePartitionReader(tmp_path / "lake")
    ws_pool = SQLitePool(str(tmp_path / "workstation.sqlite"))
    now = datetime(2026, 6, 9, 10, 0, tzinfo=UTC)
    d1 = date(2026, 6, 8)
    d2 = date(2026, 6, 9)

    # All 3 new Q11 alert rules exist and dispatch cleanly with dedup
    for key, tier in (
        ("ops_calendar_hole_detected", "P0"),
        ("ops_historical_tamper_blocked", "P0"),
        ("decision_strategy_partial_hold", "P1"),
    ):
        assert key in ALERT_RULE_CATALOG
        assert ALERT_RULE_CATALOG[key].tier == tier

    pref_store = SQLiteAlertPreferencesStore(ws_pool)
    pref_store.init_schema()
    transport = _StubAlertTransport()
    alert_svc = TieredAlertService(
        preferences_store=pref_store,
        catalog_store=cat,
        transport=transport,
        clock=lambda: now,
    )
    r_hole = alert_svc.notify_calendar_hole_detected(
        target_date="2026-06-09",
        hole_summary="eq_bar_daily(C0:1)",
        hole_count=1,
    )
    r_tamper = alert_svc.notify_historical_tamper_blocked(
        dataset_key="eq_bar_daily",
        target_date="2026-06-09",
        detail="removed=20",
    )
    r_partial = alert_svc.notify_strategy_partial_hold(
        target_date="2026-06-09",
        emitted_strategies=("strat-pv",),
        held_details=("strat-chip(eq_chip_distribution_daily)",),
    )
    assert r_hole.dispatched is True
    assert r_tamper.dispatched is True
    assert r_partial.dispatched is True
    # Repeat partial hold same day -> suppressed (once_per_day)
    r_partial_dup = alert_svc.notify_strategy_partial_hold(
        target_date="2026-06-09",
        emitted_strategies=("strat-pv",),
        held_details=("strat-chip(eq_chip_distribution_daily)",),
    )
    assert r_partial_dup.dispatched is False
    assert r_partial_dup.suppressed_reason == "deduped_daily"

    # HistoricalTamperError inside scheduler triggers on_historical_tamper_blocked hook
    tamper_events: list[tuple[str, date, str]] = []
    # Seed 8 trading days at once so early June days are sealed (>3 open days old)
    seeded_days = [
        date(2026, 6, 1),
        date(2026, 6, 2),
        date(2026, 6, 3),
        date(2026, 6, 4),
        date(2026, 6, 5),
        d1,
        d2,
        date(2026, 6, 10),
    ]
    writer.write_partition(
        "eq_bar_daily",
        pl.concat([_eq_bar(d, close=10.0, adj=1.5) for d in seeded_days]),
        partition_key="2026",
        options=LakeWriteOptions(allow_historical_rewrite=True),
    )
    tamper_sched = DataLakeWaveScheduler(
        reference_store=ref,
        catalog_store=cat,
        lake_writer=writer,
        lake_reader=reader,
        task_handlers={
            "eq_bar_daily": lambda _d: WaveTaskPayload(
                # Omit sealed 2026-06-01..2026-06-03 rows with merge_existing=False
                frame=pl.concat(
                    [_eq_bar(d, close=10.0, adj=1.5) for d in seeded_days[3:]]
                ),
                partition_key="2026",
                merge_existing=False,
            )
        },
    ).with_hooks(
        WaveSchedulerHooks(
            on_historical_tamper_blocked=lambda ds, dt, msg: tamper_events.append(
                (ds, dt, msg)
            )
        )
    )
    t_rep = tamper_sched.run_wave(
        "wave1", target_date=date(2026, 6, 10), only_datasets=("eq_bar_daily",)
    )
    assert "eq_bar_daily" in t_rep.failed_datasets
    assert len(tamper_events) == 1
    assert tamper_events[0][0] == "eq_bar_daily"
    assert "L1_HISTORICAL_TAMPER_SUSPECT" in tamper_events[0][2]


@pytest.mark.integration
def test_ast_edge_cases_blocked_c0_wave3_hole_alert_and_c0_no_token_handlers(
    tmp_path: Path,
) -> None:
    """Cover composite_expression, supplemental cols, blocked_c0, holes & no-token."""
    now = datetime(2026, 6, 9, 10, 0, tzinfo=UTC)
    assert extract_expression_ast_datasets("   ") == frozenset()
    assert extract_expression_ast_datasets(
        "eq.buy_elg_amount + eq.is_margin_eligible"
    ) == frozenset({"eq_moneyflow_daily", "ref_margin_eligibility_intervals"})
    assert extract_expression_ast_datasets("pledge_ratio") == frozenset(
        {"corp_equity_pledge_weekly"}
    )
    assert extract_expression_ast_datasets("(((") == frozenset()

    comp_spec = StrategySpec(
        strategy_id="strat-comp",
        version=1,
        name="Composite Only",
        universe=UniverseMaskBlock(
            asset_class="stock",
            exclude_recent_holder_reduce_30d=True,
            exclude_non_standard_audit=True,
        ),
        alpha=AlphaRankingBlock(
            factors=(),
            composite_expression=(
                "cs_rank(eq.hist_low_price) + cs_rank(eq.margin_buy_amount)"
            ),
            top_k=5,
        ),
        regime=RegimeExitBlock(macro_regime_filter="risk_on_only"),
        created_at=now,
        updated_at=now,
    )
    comp_deps = extract_strategy_ast_datasets(comp_spec)
    assert {
        "eq_bar_daily",
        "eq_valuation_daily",
        "eq_chip_distribution_daily",
        "eq_margin_daily",
        "corp_insider_trade_events",
        "fin_earnings_events",
        "idx_bar_daily",
        "macro_cn_indicator_vintages",
    }.issubset(comp_deps)

    ref = ReferenceStore(tmp_path)
    cat = LakeCatalogStore(tmp_path)
    _seed_calendar(ref, date(2026, 6, 1), date(2026, 6, 15))
    _seed_instruments(ref)
    writer = LakePartitionWriter(
        lake_root=tmp_path / "lake", catalog_store=cat, reference_store=ref
    )
    reader = LakePartitionReader(tmp_path / "lake")
    fb_guard = FuyaoEmergencyFallbackGuard(state_root=tmp_path)
    fb_guard.set_enabled(True, reason="no_tushare_token")

    # Unsupported adapter raises DataSourceError
    with pytest.raises(DataSourceError):
        fetch_c0_bars_eltdx_emergency(
            dataset_key="eq_bar_daily",
            eltdx_adapter=object(),
            reference_store=ref,
            target_date=date(2026, 6, 9),
        )

    # No-tushare-token wave handlers wire eltdx emergency across eq/etf/idx
    eltdx = _StubEldtxAdapter(
        {
            "000001.SZ": [
                EldtxDailyBar(
                    "000001.SZ", date(2026, 6, 9), 10.0, 10.2, 9.9, 10.1, 50_000.0, 5e5
                )
            ],
            "510300.SH": [
                EldtxDailyBar(
                    "510300.SH", date(2026, 6, 9), 4.0, 4.1, 3.9, 4.05, 80_000.0, 3.2e5
                )
            ],
            "000300.SH": [
                EldtxDailyBar(
                    "000300.SH",
                    date(2026, 6, 9),
                    3500.0,
                    3520.0,
                    3490.0,
                    3510.0,
                    1e8,
                    1e11,
                )
            ],
        }
    )
    handlers = build_lake_wave_handlers(
        reference_store=ref,
        catalog_store=cat,
        cn_bond_provider=MagicMock(),
        source_settings=DataSourceSettings(tushare_token="", fuyao_api_key=""),
        lake_reader=reader,
        fallback_guard=fb_guard,
        eltdx_emergency_adapter=eltdx,
    )
    assert {"eq_bar_daily", "etf_bar_daily", "idx_bar_daily"}.issubset(handlers)
    assert handlers["eq_bar_daily"](date(2026, 6, 9)).source == "eltdx_emergency"
    assert handlers["etf_bar_daily"](date(2026, 6, 9)).source == "eltdx_emergency"
    assert handlers["idx_bar_daily"](date(2026, 6, 9)).source == "eltdx_emergency"

    # blocked_c0 when eq_bar_daily is missing
    decisions = evaluate_per_strategy_signal_gate(
        target_date=date(2026, 6, 9),
        catalog_store=cat,
        registered_datasets=frozenset({"eq_bar_daily", "eq_valuation_daily"}),
        current_wave_statuses={"eq_bar_daily": "failed"},
        strategy_requirements=(
            StrategyDatasetRequirement(
                "s1", "S1", "stock", frozenset({"eq_bar_daily"})
            ),
        ),
    )
    assert decisions[0].status == "blocked_c0"

    # Post-Wave3 C0 calendar hole fires on_calendar_hole_detected
    writer.write_partition(
        "eq_bar_daily",
        pl.concat(
            [_eq_bar(date(2026, 6, 1)), _eq_bar(date(2026, 6, 3))]
        ),  # 2026-06-02 hole!
        partition_key="2026",
    )
    hole_alerts: list[tuple[date, int, str]] = []
    sched = DataLakeWaveScheduler(
        reference_store=ref,
        catalog_store=cat,
        lake_writer=writer,
        lake_reader=reader,
        task_handlers={},
    ).with_hooks(
        WaveSchedulerHooks(
            on_calendar_hole_detected=lambda d, cnt, msg: hole_alerts.append(
                (d, cnt, msg)
            )
        )
    )
    sched.run_wave("wave3", target_date=date(2026, 6, 3))
    assert len(hole_alerts) == 1
    assert hole_alerts[0][1] == 1
    assert "eq_bar_daily(C0:1)" in hole_alerts[0][2]


@pytest.mark.integration
def test_health_service_c3_failure_non_critical_and_stale_upstream_block_cleared(
    tmp_path: Path,
) -> None:
    """C3 failure stays degraded (not critical); recovered watermark clears block."""
    ref = ReferenceStore(tmp_path)
    cat = LakeCatalogStore(tmp_path)
    _seed_calendar(ref, date(2026, 6, 1), date(2026, 6, 10))
    _seed_instruments(ref)
    writer = LakePartitionWriter(
        lake_root=tmp_path / "lake", catalog_store=cat, reference_store=ref
    )
    reader = LakePartitionReader(tmp_path / "lake")
    fb_guard = FuyaoEmergencyFallbackGuard(state_root=tmp_path)

    # Record C3 failure -> overall_status degraded (not critical)
    cat.record_ingestion_run(
        IngestionRunInput(
            wave="wave2",
            dataset_key="eq_dragon_tiger_seat_daily",
            target_date=date(2026, 6, 5),
            status="failed",
            rows_fetched=0,
            rows_written=0,
            duration_ms=5.0,
            error_message="timeout",
            update_watermark_status="failed",
        )
    )
    # Record upstream block on eq_valuation_daily, then recover watermark on same date
    cat.record_ingestion_run(
        IngestionRunInput(
            wave="wave1",
            dataset_key="eq_valuation_daily",
            target_date=date(2026, 6, 5),
            status="skipped",
            rows_fetched=0,
            rows_written=0,
            duration_ms=0.0,
            error_message="BLOCKED_BY_UPSTREAM:eq_bar_daily",
        )
    )
    svc = SystemDataHealthQueryService(
        reference_store=ref,
        catalog_store=cat,
        fallback_guard=fb_guard,
        lake_reader=reader,
    )
    view1 = svc.get_data_health()
    by_ds1 = {d.dataset_key: d for d in view1.datasets}
    assert view1.overall_status == "degraded"
    assert by_ds1["eq_valuation_daily"].blocked_by_upstream == ("eq_bar_daily",)

    # Direct write heals eq_valuation_daily -> stale block clears & hole cache refreshes
    writer.write_partition(
        "eq_valuation_daily", _eq_val(date(2026, 6, 5)), partition_key="2026"
    )
    view2 = svc.get_data_health()
    by_ds2 = {d.dataset_key: d for d in view2.datasets}
    assert by_ds2["eq_valuation_daily"].blocked_by_upstream == ()
    assert by_ds2["eq_valuation_daily"].latest_business_date == date(2026, 6, 5)


@pytest.mark.integration
def test_partial_signal_emission_isolates_paper_autofollow_and_defers_netted_portfolio(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Partial emission isolates Paper bindings and defers incomplete portfolios."""
    from ditto_application.processes.execution.paper_auto_follow import (
        PaperAutoFollowRunReceipt,
    )
    from ditto_application.processes.execution.signal_readiness_gate import (
        Wave2AutomationStores,
    )
    from ditto_application.processes.execution.wave2_signal_automation import (
        Wave2EodSignalAutomation,
    )
    from ditto_strategy.specs.portfolio_store import (
        StrategyPortfolio,
        StrategyPortfolioMember,
    )

    ws_pool = SQLitePool(str(tmp_path / "workstation.sqlite"))
    sig_store = SQLiteEodSignalStore(ws_pool)
    sig_store.init_schema()
    strat_store = SQLiteStrategySpecStore(ws_pool)
    strat_store.init_schema()
    now = datetime(2026, 6, 9, 10, 0, tzinfo=UTC)
    target = date(2026, 6, 9)
    for sid, expr in (
        ("strat-a", "cs_rank(eq.close)"),
        ("strat-b", "cs_rank(eq.winner_rate)"),
    ):
        strat_store.save(
            StrategySpec(
                strategy_id=sid,
                version=1,
                name=sid.upper(),
                universe=UniverseMaskBlock(asset_class="stock"),
                alpha=AlphaRankingBlock(
                    factors=(AlphaFactorTerm(name="f", expression=expr, weight=1.0),),
                    top_k=5,
                ),
                state="active",
                created_at=now,
                updated_at=now,
            )
        )

    auto = object.__new__(Wave2EodSignalAutomation)
    paper_store = MagicMock()
    paper_store.list_auto_follow_bindings.return_value = [
        MagicMock(account_id="paper-a", strategy_id="strat-a"),
        MagicMock(account_id="paper-b", strategy_id="strat-b"),
    ]
    portfolio_store = MagicMock()
    portfolio_store.list_all.return_value = [
        StrategyPortfolio(
            portfolio_id="port-ab",
            name="A+B Portfolio",
            weighting_mode="fixed",
            members=(
                StrategyPortfolioMember(
                    strategy_id="strat-a", enabled=True, fixed_weight=0.5
                ),
                StrategyPortfolioMember(
                    strategy_id="strat-b", enabled=True, fixed_weight=0.5
                ),
            ),
            status="active",
            created_at=now,
            updated_at=now,
        )
    ]
    ref = ReferenceStore(tmp_path)
    _seed_calendar(ref, date(2026, 6, 1), date(2026, 6, 15))
    _seed_instruments(ref)
    lake_q = MagicMock()
    lake_q.query.return_value = pl.DataFrame()
    auto = Wave2EodSignalAutomation(
        stores=Wave2AutomationStores(
            strategy_store=strat_store,
            signal_store=sig_store,
            reference_store=ref,
            paper_store=paper_store,
            account_journal=MagicMock(),
            portfolio_store=portfolio_store,
        ),
        panel_builder=MagicMock(),
        lake_query=lake_q,
        operate_paper=MagicMock(),
        clock_fn=lambda: now,
    )

    paper_ran: list[str] = []

    def _run_paper(*, account_id: str, trade_date: date) -> PaperAutoFollowRunReceipt:
        paper_ran.append(account_id)
        return PaperAutoFollowRunReceipt(
            account_id=account_id,
            strategy_id=account_id.replace("paper-", "strat-"),
            trade_date=trade_date,
            session_id="s1",
            price_mode="next_open",
            filled_count=0,
            deferred_count=0,
            rejected_count=0,
        )

    def _gen_pkg(
        spec: StrategySpec,
        *,
        signal_date: date,
        **_kw: object,
    ) -> EodSignalPackage:
        return EodSignalPackage(
            package_id=f"pkg-{spec.strategy_id}",
            strategy_id=spec.strategy_id,
            strategy_version=spec.version,
            strategy_name=spec.name,
            signal_date=signal_date,
            intended_trade_date=date(2026, 6, 10),
            spec_hash=spec.spec_hash,
            created_at=now,
            items=(),
            degraded_datasets=("panel_extra",),
        )

    monkeypatch.setattr(auto.paper_executor, "run_account", _run_paper)
    monkeypatch.setattr(auto.signal_generator, "preview_strategy", _gen_pkg)
    monkeypatch.setattr(
        auto.readiness_gate, "compute_strategy_drawdown", lambda _s, **_kw: 0.0
    )
    monkeypatch.setattr(
        auto.signal_generator._portfolio_netter,
        "_resolve_portfolio_capital_cny",
        lambda *_a, **_kw: 1_000_000.0,
    )
    monkeypatch.setattr(
        auto.readiness_gate,
        "evaluate_precheck",
        lambda _p, **_kw: MagicMock(
            passed=True, kill_switch_decision=None, blocked_buy_count=0
        ),
    )

    r_w2 = auto.on_eod_signal_ready(
        target,
        degraded_datasets=("eq_chip_distribution_daily",),
        only_strategy_ids=("strat-a",),
        data_provenance={"eq_bar_daily": "eltdx_emergency"},
    )
    assert paper_ran == ["paper-a"]
    assert [p.strategy_id for p in r_w2.generated_packages] == ["strat-a"]
    assert r_w2.generated_packages[0].degraded_datasets == (
        "eq_chip_distribution_daily",
        "panel_extra",
    )
    assert r_w2.generated_packages[0].data_provenance == (
        ("eq_bar_daily", "eltdx_emergency"),
    )
    assert r_w2.portfolio_netted_packages == ()

    r_w3 = auto.on_eod_signal_ready(target, only_strategy_ids=("strat-b",))
    assert paper_ran == ["paper-a", "paper-b"]
    assert [p.strategy_id for p in r_w3.generated_packages] == ["strat-b"]
    assert len(r_w3.portfolio_netted_packages) == 1
    assert r_w3.portfolio_netted_packages[0].strategy_id == "portfolio:port-ab"


@pytest.mark.integration
def test_build_scheduler_signal_callbacks_wires_all_g6c_hooks(
    tmp_path: Path,
) -> None:
    """Verify AppLakeProvider signal/alert callback bundle dispatches all G6C hooks."""
    from ditto_application.providers.lake import (
        WaveSchedulerSignalContext,
        _build_scheduler_signal_callbacks,
    )

    ws_pool = SQLitePool(str(tmp_path / "workstation.sqlite"))
    sig_store = SQLiteEodSignalStore(ws_pool)
    sig_store.init_schema()
    strat_store = SQLiteStrategySpecStore(ws_pool)
    strat_store.init_schema()
    now = datetime(2026, 6, 9, 10, 0, tzinfo=UTC)
    target = date(2026, 6, 9)
    for sid, expr in (
        ("strat-a", "cs_rank(eq.close)"),
        ("strat-b", "cs_rank(eq.winner_rate)"),
    ):
        strat_store.save(
            StrategySpec(
                strategy_id=sid,
                version=1,
                name=sid.upper(),
                universe=UniverseMaskBlock(asset_class="stock"),
                alpha=AlphaRankingBlock(
                    factors=(AlphaFactorTerm(name="f", expression=expr, weight=1.0),),
                    top_k=5,
                ),
                state="active",
                created_at=now,
                updated_at=now,
            )
        )
    sig_store.save_package(
        EodSignalPackage(
            package_id="pkg-strat-a",
            strategy_id="strat-a",
            strategy_version=1,
            strategy_name="STRAT-A",
            signal_date=target,
            intended_trade_date=date(2026, 6, 10),
            spec_hash="h",
            created_at=now,
            items=(),
        )
    )
    cat = LakeCatalogStore(tmp_path)
    alert_mock = MagicMock()
    (
        _,
        active_ds_fn,
        active_reqs_fn,
        emitted_fn,
        is_emitted_fn,
        t2_cb,
        ph_cb,
        ht_cb,
        ch_cb,
    ) = _build_scheduler_signal_callbacks(
        catalog_store=cat,
        signal_context=WaveSchedulerSignalContext(
            eod_signal_automation=MagicMock(),
            strategy_store=strat_store,
            signal_store=sig_store,
            alert_service=alert_mock,
            account_journal=MagicMock(),
            market_store=MagicMock(),
        ),
    )
    assert "eq_chip_distribution_daily" in active_ds_fn()
    assert len(active_reqs_fn()) == 2
    assert emitted_fn(target) == frozenset({"strat-a"})
    assert is_emitted_fn(target) is False
    t2_cb(target, ("eq_moneyflow_daily",))
    ph_cb(
        target,
        ("strat-a",),
        (
            PerStrategyGateDecision(
                "strat-b",
                "STRAT-B",
                "stock",
                "held_pending_recovery",
                (),
                ("eq_chip_distribution_daily",),
                (),
            ),
        ),
    )
    ht_cb("eq_bar_daily", target, "tamper")
    ch_cb(target, 1, "eq_bar_daily(C0:1)")
    alert_mock.notify_dq_severe.assert_called_once()
    alert_mock.notify_strategy_partial_hold.assert_called_once()
    alert_mock.notify_historical_tamper_blocked.assert_called_once()
    alert_mock.notify_calendar_hole_detected.assert_called_once()
