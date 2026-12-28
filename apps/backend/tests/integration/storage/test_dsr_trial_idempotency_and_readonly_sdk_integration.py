"""Integration tests for local-225 Batch H2 exit gates.

Covers:
1. workstation.sqlite v7 -> v8 migration (strategy_trial_dedup STRICT WITHOUT ROWID).
2. Fast-screen idempotency across restart and data-lake generation bumps.
3. 2D Parameter Sweep 5x5 grid per-cell atomic dedup (+25 -> +0 -> partial +N).
4. Walk-Forward meta-strategy independent counting (1 design = 1 trial, never F*P,
   never mixing IS fold sharpes), concurrent race invariance, core backup/restore
   invariance, and step_days/purge_days sensitivity.
5. Cancel checkpoints (COMPUTATION_CANCELLED) and bounded singleflight gate
   (coalescing + COMPUTATION_QUEUE_FULL).
6. open_research_client / open_research_workspace default read_only=True isolation
   (0 files created on empty root, read works on populated root, writes blocked with
   RESEARCH_READ_ONLY, backtest_track2 does not mutate trial counters).
7. `ditto ops reset-trial-counters` CLI confirmation gate, archive snapshot, and
   atomic reset.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path
from typing import NamedTuple

import polars as pl
import pytest
from ditto_application.config.backup_spec import ditto_backup_layout
from ditto_application.exceptions import (
    AppCommandError,
    AppConflictError,
    AppValidationError,
)
from ditto_application.processes.execution._dual_speed_dedup import (
    CancelToken,
    SingleflightBoundedGate,
    _InFlightCall,
)
from ditto_application.processes.execution.dual_speed_backtest import (
    DualSpeedBacktestService,
    DualSpeedScreenConfig,
    FastScreenOutput,
    FastScreenRequest,
    ParameterSweepOutput,
    ParameterSweepRequest,
    WalkForwardOutput,
    WalkForwardRequest,
    _PanelLoadSpec,
)
from ditto_application.research.client import open_research_client
from ditto_apps.cli.commands.ops import app as ops_app
from ditto_apps.registry.infra.workstation_storage import (
    initialize_workstation_storage,
)
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.lake.cache import LakeHotCache
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.reference.store import ReferenceStore
from ditto_features.custom_factors import CustomFactorInput
from ditto_features.panel.panel_builder import FactorPanelBuilder
from ditto_features.panel.tradable_mask import TradableMaskConfig
from ditto_kernel.query_clock import QueryClock
from ditto_kernel.reference import InstrumentMasterRow
from ditto_platform.foundation import (
    SQLitePool,
    UnsupportedHistoricalSchemaVersionError,
)
from ditto_platform.foundation.storage.workstation_backup import (
    WorkstationBackupService,
)
from ditto_strategy.storage.sqlite.trial_counter import (
    SQLiteStrategyTrialCounterStore,
)
from ditto_strategy.trial_counter import TrialDedupEntry, TrialPublicationError
from typer.testing import CliRunner

pytestmark = [pytest.mark.integration]

_RUNNER = CliRunner()


class _FakeDiskUsage(NamedTuple):
    total: int
    used: int
    free: int


def _seed_h2_workstation(root: Path, *, n_days: int = 70) -> list[date]:
    """Seed a full Lake v2 + workstation v8 + reference + catalog sandbox."""
    (root / "workstation").mkdir(parents=True, exist_ok=True)
    ws_pool = SQLitePool(str(root / "workstation" / "workstation.sqlite"))
    try:
        initialize_workstation_storage(ws_pool)
    finally:
        ws_pool.close_all()

    ref_store = ReferenceStore(root)
    cat_store = LakeCatalogStore(root)

    days: list[date] = []
    cur = date(2024, 1, 2)
    while len(days) < n_days:
        if cur.weekday() < 5:
            days.append(cur)
        cur += timedelta(days=1)

    ref_store.upsert_trading_calendar("SSE", [(d, True) for d in days])
    ref_store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=100 + i,
                vendor_code=f"60000{i}.SH",
                ticker=f"60000{i}",
                name=f"测试股票{i}",
                asset_class="stock",
                exchange="SSE",
                board="MAIN",
                list_date=date(2018, 1, 1),
                is_active=True,
            )
            for i in range(1, 7)
        ]
    )

    eq_rows: list[dict[str, object]] = []
    val_rows: list[dict[str, object]] = []
    for idx, td in enumerate(days):
        for i in range(1, 7):
            drift = 0.002 * (i - 3) + (0.004 if (idx + i) % 5 == 0 else -0.001)
            base = max(2.0, 10.0 + i * 2.0 + idx * drift * 5.0)
            eq_rows.append(
                {
                    "instrument_id": 100 + i,
                    "trade_date": td,
                    "open": base * 0.998,
                    "high": base * 1.015,
                    "low": base * 0.985,
                    "close": base,
                    "pre_close": base * 0.995,
                    "volume": 250_000.0 + i * 10_000.0,
                    "amount": base * (250_000.0 + i * 10_000.0),
                    "adj_factor": 1.0,
                    "up_limit": base * 1.1,
                    "down_limit": base * 0.9,
                    "limit_rule": "MAIN_10",
                    "is_suspended": False,
                    "adj_status": "OK",
                }
            )
            val_rows.append(
                {
                    "instrument_id": 100 + i,
                    "trade_date": td,
                    "pe": 12.0 + i,
                    "pe_ttm": 12.0 + i,
                    "pb": 1.8,
                    "ps": 2.5,
                    "ps_ttm": 2.5,
                    "dividend_yield": 1.5,
                    "dividend_yield_ttm": 1.5,
                    "total_market_cap": 1e10 * i,
                    "float_market_cap": 8e9 * i,
                    "free_float_shares": 5e8 * i,
                    "free_float_turnover_rate": 1.2,
                    "volume_ratio": 1.0,
                }
            )

    writer = LakePartitionWriter(lake_root=root / "lake", catalog_store=cat_store)
    writer.write_dataset_frame("eq_bar_daily", pl.DataFrame(eq_rows))
    writer.write_dataset_frame("eq_valuation_daily", pl.DataFrame(val_rows))
    return days


def _make_dual_speed_service(
    root: Path,
) -> tuple[DualSpeedBacktestService, SQLitePool, SQLiteStrategyTrialCounterStore]:
    pool = SQLitePool(str(root / "workstation" / "workstation.sqlite"))
    store = SQLiteStrategyTrialCounterStore(pool)
    ref_store = ReferenceStore(root, read_only=True)
    cat_store = LakeCatalogStore(root, read_only=True)
    reader = LakePartitionReader(root / "lake")
    cache = LakeHotCache(reader=reader, catalog_store=cat_store)
    lake_query = LakeQueryService(
        cache=cache,
        reference_store=ref_store,
    )
    panel_builder = FactorPanelBuilder(
        lake_query=lake_query,
        reference_store=ref_store,
        catalog_store=cat_store,
    )
    svc = DualSpeedBacktestService(
        panel_builder=panel_builder,
        trial_counter_store=store,
        state_root=root,
    )
    return svc, pool, store


def test_workstation_v8_baseline_creates_strict_dedup_and_blocks_v7(
    tmp_path: Path,
) -> None:
    """Single-step v8 baseline creates STRICT WITHOUT ROWID dedup & rejects v7."""
    ws_path = tmp_path / "workstation" / "workstation.sqlite"
    ws_path.parent.mkdir(parents=True, exist_ok=True)

    pool = SQLitePool(str(ws_path))
    try:
        initialize_workstation_storage(pool)
        conn = pool.get_connection()
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 9
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []

        ddl = conn.execute(
            "SELECT sql FROM sqlite_master "
            "WHERE type = 'table' AND name = 'strategy_trial_dedup'"
        ).fetchone()[0]
        assert "STRICT" in ddl.upper()
        assert "WITHOUT ROWID" in ddl.upper()

        idx = conn.execute(
            "SELECT name FROM sqlite_master "
            "WHERE type = 'index' AND name = 'idx_strategy_trial_dedup_family_scope'"
        ).fetchone()
        assert idx is not None

        with conn:
            conn.execute(
                """
                INSERT INTO strategy_trial_counter (
                    strategy_family, trial_count, sharpe_samples_json,
                    best_sharpe, updated_at
                ) VALUES ('live_v8_fam', 4, '[0.8, 1.1, 1.2, 1.4]', 1.4,
                          '2026-12-01T00:00:00Z')
                """
            )

        # Idempotent re-opening at v8 preserves rows and creates zero backups.
        initialize_workstation_storage(pool)
        preserved = conn.execute(
            "SELECT trial_count, best_sharpe FROM strategy_trial_counter "
            "WHERE strategy_family = 'live_v8_fam'"
        ).fetchone()
        assert preserved is not None
        assert tuple(preserved) == (4, 1.4)
        assert not (ws_path.parent / "pre_migration_backups").exists()
    finally:
        pool.close_all()

    # Retired historical v7 database fails closed immediately.
    old_v7 = tmp_path / "old_v7" / "workstation.sqlite"
    old_v7.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(old_v7)) as conn:
        conn.execute("PRAGMA user_version = 7")
        conn.commit()
    old_pool = SQLitePool(str(old_v7))
    try:
        with pytest.raises(UnsupportedHistoricalSchemaVersionError) as exc_info:
            initialize_workstation_storage(old_pool)
        assert exc_info.value.current_version == 7
        assert exc_info.value.required_version == 8
    finally:
        old_pool.close_all()


def test_fast_screen_and_5x5_parameter_sweep_atomic_dedup_and_generation_invariance(
    tmp_path: Path,
) -> None:
    """Fast-screen ignores lake generation bumps; 5x5 sweep records +25 -> +0 -> +5."""
    days = _seed_h2_workstation(tmp_path, n_days=55)
    mask = TradableMaskConfig(min_listing_days=0, min_adv_20d=0.0)
    clock = QueryClock.post_close(days[-1])

    # 1. Fast-screen idempotency across restart + lake generation bump (data repair)
    svc1, pool1, _ = _make_dual_speed_service(tmp_path)
    try:
        fs_req = FastScreenRequest(
            expression="ts_pct_change(eq.close, 5)",
            start_date=days[10],
            end_date=days[-1],
            clock=clock,
            strategy_family="h2_fast_family",
            mask=mask,
        )
        out1 = svc1.run_fast_screen(fs_req)
        assert out1.trial_count == 1
        assert out1.trial_incremented is True
    finally:
        pool1.close_all()

    # Simulate data repair bumping lake_generation_id in catalog (slightly repaired bar)
    cat_store = LakeCatalogStore(tmp_path)
    before_gen = cat_store.latest_generation_id("eq_bar_daily") or 0
    existing_bars = LakePartitionReader(tmp_path / "lake").read_dataset("eq_bar_daily")
    repaired_bars = existing_bars.with_columns(
        pl.when((pl.col("trade_date") == days[0]) & (pl.col("instrument_id") == 101))
        .then(pl.col("volume") + 100.0)
        .otherwise(pl.col("volume"))
        .alias("volume")
    )
    LakePartitionWriter(
        lake_root=tmp_path / "lake", catalog_store=cat_store
    ).write_dataset_frame("eq_bar_daily", repaired_bars)
    after_gen = cat_store.latest_generation_id("eq_bar_daily") or 0
    assert after_gen > before_gen

    svc2, pool2, store2 = _make_dual_speed_service(tmp_path)
    try:
        out2 = svc2.run_fast_screen(fs_req)
        assert out2.trial_count == 1
        assert out2.trial_incremented is False
        assert out2.dsr.deflated_sharpe_prob == pytest.approx(
            out1.dsr.deflated_sharpe_prob
        )
        assert not (tmp_path / "workstation" / "trial_dedup_keys.json").exists()

        # 2. 5x5 parameter sweep: +25 on first run, +0 on identical rerun
        sweep_req = ParameterSweepRequest(
            expression_template="ts_pct_change(eq.close, {win})",
            start_date=days[10],
            end_date=days[-1],
            clock=clock,
            strategy_family="h2_sweep_5x5",
            param_x_name="win",
            param_x_values=(2, 3, 4, 5, 6),
            param_y_name="top_k",
            param_y_values=(1, 2, 3, 4, 5),
            mask=mask,
        )
        sw1 = svc2.run_parameter_sweep(sweep_req)
        assert len(sw1.sweep.cells) == 25
        assert sw1.trial_count == 25
        assert sw1.newly_recorded_trial_count == 25
        assert sw1.trial_incremented is True

        sw2 = svc2.run_parameter_sweep(sweep_req)
        assert sw2.trial_count == 25
        assert sw2.newly_recorded_trial_count == 0
        assert sw2.trial_incremented is False

        # Partial overlap (win in {5, 6, 7} x top_k in {4, 5, 6} -> 4 seen, 5 new)
        sw3 = svc2.run_parameter_sweep(
            ParameterSweepRequest(
                expression_template="ts_pct_change(eq.close, {win})",
                start_date=days[10],
                end_date=days[-1],
                clock=clock,
                strategy_family="h2_sweep_5x5",
                param_x_name="win",
                param_x_values=(5, 6, 7),
                param_y_name="top_k",
                param_y_values=(4, 5, 6),
                mask=mask,
            )
        )
        assert sw3.trial_count == 30
        assert sw3.newly_recorded_trial_count == 5
        assert sw3.trial_incremented is True
        counter = store2.get_strategy_trial_counter("h2_sweep_5x5")
        assert counter is not None
        assert counter.trial_count == 30
    finally:
        pool2.close_all()


def _run_concurrent_wf_pair(
    source_root: Path, wf_req: WalkForwardRequest
) -> tuple[WalkForwardOutput, Path]:
    svc_a, pool_a, store_a = _make_dual_speed_service(source_root)
    svc_b, pool_b, _ = _make_dual_speed_service(source_root)
    barrier = threading.Barrier(2)
    results: list[object] = []
    errors: list[BaseException] = []

    def _run_wf(svc: DualSpeedBacktestService) -> None:
        try:
            barrier.wait()
            results.append(svc.run_walk_forward(wf_req))
        except BaseException as exc:
            errors.append(exc)

    try:
        t1 = threading.Thread(target=_run_wf, args=(svc_a,))
        t2 = threading.Thread(target=_run_wf, args=(svc_b,))
        t1.start()
        t2.start()
        t1.join(timeout=30.0)
        t2.join(timeout=30.0)
        assert not errors
        assert len(results) == 2

        out_a = svc_a.run_walk_forward(wf_req)
        assert len(out_a.summary.folds) >= 2
        assert out_a.trial_incremented is False

        counter = store_a.get_strategy_trial_counter("h2_wf_meta")
        assert counter is not None
        assert counter.trial_count == 1
        assert len(counter.sharpe_samples) == 1
        assert counter.sharpe_samples[0] == pytest.approx(
            out_a.summary.combined_oos_sharpe
        )

        backup_svc = WorkstationBackupService(
            ditto_backup_layout(source_root),
            disk_usage_fn=lambda _: _FakeDiskUsage(10**12, 10**11, 50 * 1024**3),
        )
        receipt = backup_svc.backup(profile="core", force=True)
        assert receipt.archive_path is not None
        assert receipt.included_dbs == ("workstation", "reference")
        return out_a, receipt.archive_path
    finally:
        pool_a.close_all()
        pool_b.close_all()


def test_walk_forward_meta_counting_concurrent_and_backup_restore_invariance(
    tmp_path: Path,
) -> None:
    """WF counts 1 per design, survives concurrent race & core backup/restore."""
    import shutil

    source_root = tmp_path / "source_ws"
    days = _seed_h2_workstation(source_root, n_days=70)
    mask = TradableMaskConfig(min_listing_days=0, min_adv_20d=0.0)
    clock = QueryClock.post_close(days[-1])

    wf_req = WalkForwardRequest(
        expression_template="ts_pct_change(eq.close, {win})",
        start_date=days[10],
        end_date=days[-1],
        clock=clock,
        strategy_family="h2_wf_meta",
        param_name="win",
        param_values=(3, 5),
        train_days=20,
        test_days=10,
        step_days=10,
        purge_days=1,
        embargo_days=1,
        mask=mask,
    )

    out_a, archive_path = _run_concurrent_wf_pair(source_root, wf_req)

    restored_root = tmp_path / "restored_ws"
    restored_root.mkdir(parents=True, exist_ok=True)
    restore_receipt = WorkstationBackupService(
        ditto_backup_layout(restored_root)
    ).restore(archive_path)
    assert restore_receipt.restored_dbs == ("workstation", "reference")

    shutil.copytree(source_root / "lake", restored_root / "lake", dirs_exist_ok=True)
    shutil.copytree(
        source_root / "catalog", restored_root / "catalog", dirs_exist_ok=True
    )

    svc_r, pool_r, store_r = _make_dual_speed_service(restored_root)
    try:
        out_restored = svc_r.run_walk_forward(wf_req)
        assert out_restored.trial_incremented is False
        assert out_restored.dsr.deflated_sharpe_prob == pytest.approx(
            out_a.dsr.deflated_sharpe_prob
        )
        c_restored = store_r.get_strategy_trial_counter("h2_wf_meta")
        assert c_restored is not None
        assert c_restored.trial_count == 1

        wf_changed_step = WalkForwardRequest(
            expression_template="ts_pct_change(eq.close, {win})",
            start_date=days[10],
            end_date=days[-1],
            clock=clock,
            strategy_family="h2_wf_meta",
            param_name="win",
            param_values=(3, 5),
            train_days=20,
            test_days=10,
            step_days=5,
            purge_days=1,
            embargo_days=1,
            mask=mask,
        )
        out_step = svc_r.run_walk_forward(wf_changed_step)
        assert out_step.trial_incremented is True
        c_after = store_r.get_strategy_trial_counter("h2_wf_meta")
        assert c_after is not None
        assert c_after.trial_count == 2
        assert len(c_after.sharpe_samples) == 2
    finally:
        pool_r.close_all()


def test_cancel_checkpoint_aborts_sweep_and_wf_with_zero_trials(
    tmp_path: Path,
) -> None:
    """Pre-set cancel_event aborts sweep & Walk-Forward with 0 recorded trials."""
    days = _seed_h2_workstation(tmp_path, n_days=55)
    mask = TradableMaskConfig(min_listing_days=0, min_adv_20d=0.0)
    clock = QueryClock.post_close(days[-1])

    svc, pool, store = _make_dual_speed_service(tmp_path)
    try:
        cancel = threading.Event()
        cancel.set()

        with pytest.raises(AppCommandError) as exc_sw:
            svc.run_parameter_sweep(
                ParameterSweepRequest(
                    expression_template="ts_pct_change(eq.close, {win})",
                    start_date=days[10],
                    end_date=days[-1],
                    clock=clock,
                    strategy_family="cancelled_family",
                    param_x_name="win",
                    param_x_values=(3, 5),
                    param_y_name="top_k",
                    param_y_values=(2, 3),
                    mask=mask,
                ),
                cancel_event=cancel,
            )
        assert exc_sw.value.details["code"] == "COMPUTATION_CANCELLED"

        with pytest.raises(AppCommandError) as exc_wf:
            svc.run_walk_forward(
                WalkForwardRequest(
                    expression_template="ts_pct_change(eq.close, {win})",
                    start_date=days[10],
                    end_date=days[-1],
                    clock=clock,
                    strategy_family="cancelled_family",
                    param_name="win",
                    param_values=(3, 5),
                    train_days=20,
                    test_days=10,
                    step_days=10,
                    mask=mask,
                ),
                cancel_event=cancel,
            )
        assert exc_wf.value.details["code"] == "COMPUTATION_CANCELLED"
        assert store.get_strategy_trial_counter("cancelled_family") is None
    finally:
        pool.close_all()


def test_bounded_singleflight_gate_coalesces_isolates_cancel_and_caps_waiters() -> None:
    """Gate coalesces identical keys, isolates follower cancel, and caps waiters."""
    gate = SingleflightBoundedGate(max_in_flight=1, max_waiters=1)
    started = threading.Event()
    release = threading.Event()
    queued = threading.Event()
    executions = 0
    exec_lock = threading.Lock()

    def _slow_job(_token: CancelToken, val: str) -> str:
        nonlocal executions
        with exec_lock:
            executions += 1
        started.set()
        release.wait(timeout=5.0)
        return val

    # 1. Identical concurrent keys coalesce into 1 execution
    sf_results: list[str] = []
    t_lead = threading.Thread(
        target=lambda: sf_results.append(
            gate.run("same-key", lambda tok: _slow_job(tok, "shared"))
        )
    )
    t_lead.start()
    assert started.wait(timeout=5.0)
    # Cancelled follower exits without aborting the live leader/follower flight
    follower_cancel = threading.Event()
    follower_errors: list[BaseException] = []

    def _follower_cancelled() -> None:
        try:
            gate.run(
                "same-key",
                lambda tok: _slow_job(tok, "should-not-run"),
                cancel_event=follower_cancel,
            )
        except BaseException as exc:
            follower_errors.append(exc)

    t_join_live = threading.Thread(
        target=lambda: sf_results.append(
            gate.run("same-key", lambda tok: _slow_job(tok, "should-not-run"))
        )
    )
    t_join_cancel = threading.Thread(target=_follower_cancelled)
    t_join_live.start()
    t_join_cancel.start()

    # 2. One distinct waiter occupies max_waiters=1; second distinct waiter overflows
    waiter_done: list[str] = []
    t_waiter = threading.Thread(
        target=lambda: waiter_done.append(
            gate.run(
                "queued-key",
                lambda _tok: "queued-ok",
                on_queued=queued.set,
            )
        )
    )
    t_waiter.start()
    assert queued.wait(timeout=5.0)

    with pytest.raises(AppCommandError) as exc_full:
        gate.run("overflow-key", lambda _tok: "overflow")
    assert exc_full.value.details["code"] == "COMPUTATION_QUEUE_FULL"

    follower_cancel.set()
    t_join_cancel.join(timeout=5.0)
    assert len(follower_errors) == 1
    assert isinstance(follower_errors[0], AppCommandError)
    assert follower_errors[0].details["code"] == "COMPUTATION_CANCELLED"

    release.set()
    t_lead.join(timeout=5.0)
    t_join_live.join(timeout=5.0)
    t_waiter.join(timeout=5.0)

    assert executions == 1
    assert sf_results == ["shared", "shared"]
    assert waiter_done == ["queued-ok"]


def test_open_research_client_default_readonly_zero_files_and_write_guard(
    tmp_path: Path,
) -> None:
    """Default open_research_client(empty) creates 0 files; writes fail closed."""
    empty_root = tmp_path / "empty_research_root"
    empty_root.mkdir(parents=True, exist_ok=True)
    with pytest.raises(FileNotFoundError):
        open_research_client(empty_root)
    assert list(empty_root.rglob("*")) == []

    # Populated workspace opens in read-only mode cleanly
    populated = tmp_path / "populated_ws"
    days = _seed_h2_workstation(populated, n_days=40)
    ro_client = open_research_client(populated)
    assert ro_client.read_only is True

    panel = ro_client.load_panel(
        start_date=days[5],
        end_date=days[-1],
        as_of_date=days[-1],
        dependencies=("eq.close",),
    )
    assert not panel.is_empty()

    # Write APIs are explicitly rejected with RESEARCH_READ_ONLY
    with pytest.raises(AppValidationError) as exc_cf:
        ro_client.save_custom_factor(
            CustomFactorInput(name="blocked_ro", expression="eq.close")
        )
    assert exc_cf.value.error_code == "RESEARCH_READ_ONLY"

    sig_df = pl.DataFrame(
        {"trade_date": [days[5]], "instrument_id": [101], "alpha_score": [1.0]}
    )
    with pytest.raises(AppValidationError) as exc_sig:
        ro_client.register_external_signal("blocked_sig", sig_df)
    assert exc_sig.value.error_code == "RESEARCH_READ_ONLY"

    # Catalog checkpoint mutations are also blocked in read-only mode
    with pytest.raises(PermissionError):
        ro_client.catalog_store.save_bootstrap_checkpoint(["eq_bar_daily"])
    with pytest.raises(PermissionError):
        ro_client.catalog_store.clear_bootstrap_checkpoint()

    # Explicit read_only=False unlocks persistence
    rw_client = open_research_client(populated, read_only=False)
    saved = rw_client.save_custom_factor(
        CustomFactorInput(name="allowed_rw", expression="cs_rank(eq.close)")
    )
    assert saved.name == "allowed_rw"
    assert len(ro_client.list_custom_factors()) == 1


def test_ops_reset_trial_counters_cli_confirmation_archive_and_atomic_clear(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """CLI requires --yes, writes archive JSON snapshot, and zeroes both tables."""
    for env_var in (
        "SQLITE_PATH",
        "DITTO_WORKSTATION_SQLITE_PATH",
    ):
        monkeypatch.delenv(env_var, raising=False)
    _seed_h2_workstation(tmp_path, n_days=20)
    ws_db = tmp_path / "workstation" / "workstation.sqlite"
    store = SQLiteStrategyTrialCounterStore(ws_db)

    store.record_strategy_trials_idempotent(
        "cli_reset_fam",
        (
            TrialDedupEntry("k1", "fp1", 1.2),
            TrialDedupEntry("k2", "fp2", 1.7),
        ),
        trial_scope="candidate",
    )

    # 1. Without --yes -> exit 2, nothing deleted
    no_yes = _RUNNER.invoke(
        ops_app,
        ["reset-trial-counters", "--state-root", str(tmp_path)],
    )
    assert no_yes.exit_code == 2
    assert json.loads(no_yes.stdout)["status"] == "confirmation_required"
    assert store.get_strategy_trial_counter("cli_reset_fam") is not None

    # 2. With --yes -> exit 0, archive created, counter + dedup both cleared
    archive_dir = tmp_path / "custom_archives"
    with_yes = _RUNNER.invoke(
        ops_app,
        [
            "reset-trial-counters",
            "--state-root",
            str(tmp_path),
            "--archive-dir",
            str(archive_dir),
            "--reason",
            "pre_v010_baseline_reset",
            "--yes",
        ],
    )
    assert with_yes.exit_code == 0, with_yes.stdout
    payload = json.loads(with_yes.stdout)
    assert payload["status"] == "reset"
    assert payload["cleared_counter_count"] == 1
    assert payload["cleared_dedup_count"] == 2
    snap_path = Path(payload["archived_snapshot_path"])
    assert snap_path.is_file()
    snap = json.loads(snap_path.read_text(encoding="utf-8"))
    assert snap["counters"][0]["strategy_family"] == "cli_reset_fam"
    assert snap["counters"][0]["trial_count"] == 2

    assert store.list_strategy_trial_counters() == []
    with closing(sqlite3.connect(ws_db)) as conn:
        assert (
            conn.execute("SELECT COUNT(*) FROM strategy_trial_dedup").fetchone()[0] == 0
        )


def test_singleflight_isolates_clock_phase_and_sweep_universe(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """PRE_OPEN vs POST_CLOSE & distinct sweep universes never coalesce."""
    days = _seed_h2_workstation(tmp_path, n_days=55)
    mask = TradableMaskConfig(min_listing_days=0, min_adv_20d=0.0)

    svc, pool, store = _make_dual_speed_service(tmp_path)
    try:
        orig_load = svc._load_evaluated_panel
        barrier = threading.Barrier(2)

        def _sync_load(spec: _PanelLoadSpec) -> object:
            barrier.wait(timeout=5.0)
            return orig_load(spec)

        monkeypatch.setattr(svc, "_load_evaluated_panel", _sync_load)
        out_pair: dict[str, FastScreenOutput] = {}

        def _run_fs(phase: str, clk: QueryClock) -> None:
            out_pair[phase] = svc.run_fast_screen(
                FastScreenRequest(
                    expression="ts_pct_change(eq.close, 5)",
                    start_date=days[10],
                    end_date=days[-1],
                    clock=clk,
                    strategy_family="pit_phase_family",
                    mask=mask,
                )
            )

        t_post = threading.Thread(
            target=_run_fs, args=("post", QueryClock.post_close(days[-1]))
        )
        t_pre = threading.Thread(
            target=_run_fs, args=("pre", QueryClock.pre_open(days[-1]))
        )
        t_post.start()
        t_pre.start()
        t_post.join(timeout=15.0)
        t_pre.join(timeout=15.0)

        assert days[-1].isoformat() in out_pair["post"].result.dates
        assert days[-1].isoformat() not in out_pair["pre"].result.dates
        counter = store.get_strategy_trial_counter("pit_phase_family")
        assert counter is not None
        assert counter.trial_count == 2

        barrier2 = threading.Barrier(2)

        def _sync_load2(spec: _PanelLoadSpec) -> object:
            barrier2.wait(timeout=5.0)
            return orig_load(spec)

        monkeypatch.setattr(svc, "_load_evaluated_panel", _sync_load2)
        sw_pair: dict[str, ParameterSweepOutput] = {}

        def _run_sw(tag: str, ids: tuple[int, ...]) -> None:
            sw_pair[tag] = svc.run_parameter_sweep(
                ParameterSweepRequest(
                    expression_template="ts_pct_change(eq.close, {win})",
                    start_date=days[10],
                    end_date=days[-1],
                    clock=QueryClock.post_close(days[-1]),
                    strategy_family="sweep_universe_family",
                    instrument_ids=ids,
                    param_x_name="win",
                    param_x_values=(3, 5),
                    param_y_name="top_k",
                    param_y_values=(1, 2),
                    mask=mask,
                )
            )

        ta = threading.Thread(target=_run_sw, args=("a", (101, 102, 103)))
        tb = threading.Thread(target=_run_sw, args=("b", (104, 105, 106)))
        ta.start()
        tb.start()
        ta.join(timeout=15.0)
        tb.join(timeout=15.0)

        assert len(sw_pair) == 2
        sw_counter = store.get_strategy_trial_counter("sweep_universe_family")
        assert sw_counter is not None
        assert sw_counter.trial_count == 8
    finally:
        pool.close_all()


def test_effective_cutoff_dedup_and_track2_post_reset_baseline(
    tmp_path: Path,
) -> None:
    """Truncated cutoff -> full window increments; Track 2 records after reset."""
    days = _seed_h2_workstation(tmp_path, n_days=55)
    mask = TradableMaskConfig(min_listing_days=0, min_adv_20d=0.0)

    svc, pool, store = _make_dual_speed_service(tmp_path)
    try:
        trunc_out = svc.run_fast_screen(
            FastScreenRequest(
                expression="ts_pct_change(eq.close, 5)",
                start_date=days[10],
                end_date=days[-1],
                clock=QueryClock.post_close(days[35]),
                strategy_family="cutoff_family",
                mask=mask,
            )
        )
        assert trunc_out.trial_count == 1
        assert trunc_out.trial_incremented is True

        full_out = svc.run_fast_screen(
            FastScreenRequest(
                expression="ts_pct_change(eq.close, 5)",
                start_date=days[10],
                end_date=days[-1],
                clock=QueryClock.post_close(days[-1]),
                strategy_family="cutoff_family",
                mask=mask,
            )
        )
        assert full_out.trial_count == 2
        assert full_out.trial_incremented is True

        # Track 2 post-reset: already_persisted=True must NOT suppress fresh baseline
        t2_before = svc.record_or_dedup_trial(
            strategy_family="track2_reset_fam",
            spec_fingerprint="spec:sha256:t2-hash",
            start_date=days[10],
            end_date=days[-1],
            sharpe=1.35,
            record=True,
            already_persisted=False,
        )
        assert t2_before[0] == 1
        assert t2_before[2] is True

        svc.reset_trial_counters(reason="test_track2_reset")
        assert store.get_strategy_trial_counter("track2_reset_fam") is None

        t2_after_reset = svc.record_or_dedup_trial(
            strategy_family="track2_reset_fam",
            spec_fingerprint="spec:sha256:t2-hash",
            start_date=days[10],
            end_date=days[-1],
            sharpe=1.35,
            record=True,
            already_persisted=True,
        )
        assert t2_after_reset[0] == 1
        assert t2_after_reset[2] is True

        t2_replay = svc.record_or_dedup_trial(
            strategy_family="track2_reset_fam",
            spec_fingerprint="spec:sha256:t2-hash",
            start_date=days[10],
            end_date=days[-1],
            sharpe=1.35,
            record=True,
            already_persisted=True,
        )
        assert t2_replay[0] == 1
        assert t2_replay[2] is False
    finally:
        pool.close_all()


@pytest.mark.parametrize("change", ["none", "capital", "generation"])
def test_overlapping_studio_screens_keep_their_own_nav(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    days = _seed_h2_workstation(tmp_path, n_days=55)
    svc, pool, store = _make_dual_speed_service(tmp_path)
    first = FastScreenRequest(
        expression="ts_pct_change(eq.close, 5)",
        start_date=days[10],
        end_date=days[-1],
        clock=QueryClock.post_close(days[-1]),
        strategy_family="studio",
        spec_hash="a" * 64,
        mask=TradableMaskConfig(min_listing_days=0, min_adv_20d=0.0),
    )
    second = (
        replace(first, config=replace(first.config, initial_cash=500000.0))
        if change == "capital"
        else first
    )
    loaded, release = threading.Event(), threading.Event()
    load = svc._load_evaluated_panel
    wait = svc._compute_gate._wait_follower
    owners: list[_PanelLoadSpec] = []

    def blocking_load(spec: _PanelLoadSpec) -> object:
        owners.append(spec)
        panel = load(spec)
        if len(owners) == 1:
            loaded.set()
            assert release.wait(30)
        else:
            release.set()
        return panel

    def joined(flight: _InFlightCall, cancel_event: threading.Event | None) -> object:
        release.set()
        return wait(flight, cancel_event)

    try:
        with (
            monkeypatch.context() as patch,
            ThreadPoolExecutor(max_workers=2) as workers,
        ):
            patch.setattr(svc, "_load_evaluated_panel", blocking_load)
            patch.setattr(svc._compute_gate, "_wait_follower", joined)
            leader = workers.submit(svc.run_fast_screen, first)
            try:
                assert loaded.wait(30)
                if change == "generation":
                    catalog = LakeCatalogStore(tmp_path)
                    before = catalog.latest_generation_id()
                    bars = LakePartitionReader(tmp_path / "lake").read_dataset(
                        "eq_bar_daily"
                    )
                    LakePartitionWriter(
                        lake_root=tmp_path / "lake", catalog_store=catalog
                    ).write_dataset_frame(
                        "eq_bar_daily",
                        bars.with_columns(
                            pl.when(pl.col("trade_date") == days[-1])
                            .then(pl.col("close") * 1.05)
                            .otherwise(pl.col("close"))
                            .alias("close")
                        ),
                    )
                    assert catalog.latest_generation_id() > before
                follower = workers.submit(svc.run_fast_screen, second)
                if change == "generation":
                    with pytest.raises(AppConflictError) as exc:
                        leader.result(timeout=30)
                    assert exc.value.details["code"] == "LAKE_GENERATION_CHANGED"
                else:
                    original = leader.result(timeout=30)
                    assert original.result.nav[0] > 900000
                observed = follower.result(timeout=30)
            finally:
                release.set()
        serial = svc.run_fast_screen(second)
        assert observed.result.nav == serial.result.nav
        assert len(owners) == (1 if change == "none" else 2)
        counter = store.get_strategy_trial_counter("studio")
        assert counter is not None
        assert counter.trial_count == 1
    finally:
        pool.close_all()


@pytest.mark.parametrize("walk_forward", [False, True], ids=["sweep", "walk_forward"])
@pytest.mark.parametrize("scenario", ["owner_cancel", "repair", "cost", "read_only"])
def test_interactive_callers_share_only_identical_inputs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    walk_forward: bool,
    scenario: str,
) -> None:
    days = _seed_h2_workstation(tmp_path, n_days=70)
    svc, pool, store = _make_dual_speed_service(tmp_path)
    first = threading.Event()
    awaiting, release = threading.Event(), threading.Event()
    loads: list[_PanelLoadSpec] = []
    original = svc._load_evaluated_panel
    wait = svc._compute_gate._wait_follower

    def load(spec: _PanelLoadSpec) -> object:
        loads.append(spec)
        if len(loads) == 1:
            awaiting.set()
            assert release.wait(30)
        else:
            release.set()
        return original(spec)

    def notify(flight: _InFlightCall, cancel_event: threading.Event | None) -> object:
        if scenario == "owner_cancel":
            first.set()
        release.set()
        return wait(flight, cancel_event)

    monkeypatch.setattr(svc, "_load_evaluated_panel", load)
    monkeypatch.setattr(svc._compute_gate, "_wait_follower", notify)

    def run(
        cancel: threading.Event, *, second: bool = False
    ) -> ParameterSweepOutput | WalkForwardOutput:
        mask = TradableMaskConfig(min_listing_days=0, min_adv_20d=0.0)
        clock = QueryClock.post_close(days[-1])
        config = DualSpeedScreenConfig(top_k=2)
        if second and scenario == "cost":
            config = replace(config, commission_rate=0.001)
        record = not (second and scenario == "read_only")
        if walk_forward:
            return svc.run_walk_forward(
                WalkForwardRequest(
                    expression_template="ts_pct_change(eq.close, {win})",
                    start_date=days[10],
                    end_date=days[-1],
                    clock=clock,
                    strategy_family="interactive",
                    param_name="win",
                    param_values=(3, 5),
                    train_days=20,
                    test_days=10,
                    step_days=10,
                    purge_days=1,
                    embargo_days=1,
                    mask=mask,
                    base_config=config,
                    record_trials=record,
                ),
                cancel_event=cancel,
            )
        return svc.run_parameter_sweep(
            ParameterSweepRequest(
                expression_template="ts_pct_change(eq.close, {win})",
                start_date=days[10],
                end_date=days[-1],
                clock=clock,
                strategy_family="interactive",
                param_x_name="win",
                param_x_values=(3, 5),
                param_y_name="top_k",
                param_y_values=(2, 3),
                mask=mask,
                base_config=config,
                record_trials=record,
            ),
            cancel_event=cancel,
        )

    try:
        with ThreadPoolExecutor(2) as workers:
            a = workers.submit(run, first)
            try:
                assert awaiting.wait(30)
                if scenario == "repair":
                    catalog = LakeCatalogStore(tmp_path)
                    before = catalog.latest_generation_id()
                    bars = LakePartitionReader(tmp_path / "lake").read_dataset(
                        "eq_bar_daily"
                    )
                    LakePartitionWriter(
                        lake_root=tmp_path / "lake", catalog_store=catalog
                    ).write_dataset_frame(
                        "eq_bar_daily",
                        pl.concat(
                            [
                                bars,
                                bars.filter(
                                    pl.col("trade_date") == days[-1]
                                ).with_columns(
                                    pl.lit(days[-1] + timedelta(days=1)).alias(
                                        "trade_date"
                                    )
                                ),
                            ]
                        ),
                    )
                    assert catalog.latest_generation_id() > before
                b = workers.submit(run, threading.Event(), second=True)
                if scenario == "owner_cancel":
                    with pytest.raises(AppCommandError) as exc:
                        a.result(timeout=30)
                    assert exc.value.details["code"] == "COMPUTATION_CANCELLED"
                elif scenario == "repair":
                    with pytest.raises(AppConflictError) as conflict:
                        a.result(timeout=30)
                    assert conflict.value.details["code"] == "LAKE_GENERATION_CHANGED"
                else:
                    assert a.result(timeout=30).trial_incremented
                result = b.result(timeout=30)
            finally:
                release.set()
        assert result.trial_incremented == (scenario != "read_only")
        assert len(loads) == (1 if scenario == "owner_cancel" else 2)
        counter = store.get_strategy_trial_counter("interactive")
        assert counter is not None
        assert counter.trial_count == (1 if walk_forward else 4) * (
            2 if scenario == "cost" else 1
        )
    finally:
        pool.close_all()


def test_studio_trial_receipts_are_atomic_and_scoped_to_one_run(tmp_path: Path) -> None:
    _seed_h2_workstation(tmp_path, n_days=20)
    db = tmp_path / "workstation/workstation.sqlite"
    store = SQLiteStrategyTrialCounterStore(db)
    first = TrialDedupEntry("window1", "spec", 0.13, publication_run_id="run-a")

    def register(entry: TrialDedupEntry):
        return store.record_strategy_trials_idempotent(
            "family", [entry], trial_scope="candidate"
        )

    with pytest.raises(TrialPublicationError, match="no matching"):
        register(first)
    assert store.get_strategy_trial_counter("family") is None
    with closing(sqlite3.connect(db)) as conn, conn:
        assert conn.execute("SELECT COUNT(*) FROM strategy_trial_dedup").fetchone() == (
            0,
        )
        conn.executemany(
            "INSERT INTO backtest_run(run_id, strategy_id) VALUES (?, 'family')",
            [("run-a",), ("run-b",)],
        )

    a = register(first)
    assert a.counter.sharpe_samples == (0.13,)
    assert a.newly_recorded_count == 1
    register(TrialDedupEntry("window2", "spec", 1.3))
    store = SQLiteStrategyTrialCounterStore(db)
    assert register(first) == a
    # A separate request with the same hypothesis sees the current family.
    second = replace(first, publication_run_id="run-b")
    b = register(second)
    assert b.counter.sharpe_samples == (0.13, 1.3)
    assert b.newly_recorded_count == 0
    assert register(second) == b
    with pytest.raises(TrialPublicationError, match="Invalid studio trial"):
        register(replace(first, dedup_key="another-window"))
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute(
            "UPDATE backtest_artifact SET metadata = "
            "json_set(metadata, '$.counter.trial_count', 9) WHERE run_id='run-a'"
        )
    with pytest.raises(TrialPublicationError, match="Invalid studio trial"):
        register(first)
    assert store.get_strategy_trial_counter("family") == b.counter
