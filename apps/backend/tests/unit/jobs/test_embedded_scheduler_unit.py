"""Unit & integration tests for APScheduler 3.11 EmbeddedWaveScheduler."""

from __future__ import annotations

import asyncio
import json
import os
import time
from concurrent.futures.process import BrokenProcessPool
from datetime import date, datetime
from pathlib import Path
from typing import Any, cast

import pytest
from ditto_apps.jobs.scheduler import (
    EmbeddedWaveScheduler,
    SchedulerOptions,
    WaveExecutionOutcome,
)
from ditto_apps.jobs.subprocess_executor import (
    BoundedSubprocessExecutor,
    shutdown_subprocess_executor,
)
from ditto_data.catalog.lake_catalog_store import (
    DQAnomalyInput,
    IngestionRunInput,
    LakeCatalogStore,
    LakeCommitRecord,
)
from ditto_data.ingestion.wave_catchup import (
    SHANGHAI_TZ,
    WaveCatchupProbe,
)
from ditto_data.ingestion.waves import WaveName
from ditto_data.reference.store import ReferenceStore
from ditto_platform.services import (
    AlertManager,
    Notification,
    NotificationLevel,
    TemplateEngine,
)


def _crash_subprocess_worker() -> int:
    os._exit(1)


def _sleep_worker(seconds: float, ready_file: str | None = None) -> str:
    if ready_file is not None:
        Path(ready_file).write_text("ready", encoding="utf-8")
    time.sleep(seconds)
    return "slept"


def _seed_calendar(store: ReferenceStore) -> None:
    store.upsert_trading_calendar(
        "SSE",
        [
            (date(2026, 6, 12), True),  # Fri
            (date(2026, 6, 13), False),  # Sat
            (date(2026, 6, 14), False),  # Sun
            (date(2026, 6, 15), False),  # Holiday
            (date(2026, 6, 16), True),  # Tue
        ],
    )


class _RecordingSender:
    channel_name = "webhook"

    def __init__(self) -> None:
        self.payloads: list[dict[str, Any]] = []

    def send(self, rendered_content: str) -> bool:
        self.payloads.append(json.loads(rendered_content))
        return True


def _make_alert_manager() -> tuple[AlertManager, _RecordingSender]:
    template_dir = (
        Path(__file__).resolve().parents[3]
        / "src"
        / "ditto_apps"
        / "registry"
        / "infra"
        / "notification_templates"
    )
    sender = _RecordingSender()
    return AlertManager(TemplateEngine([template_dir]), [sender]), sender


def _slow_subprocess_wave(wave: WaveName, target_date: date) -> WaveExecutionOutcome:
    """Top-level picklable worker proving child process isolation."""
    time.sleep(0.35)
    now_iso = datetime.now(SHANGHAI_TZ).isoformat()
    return WaveExecutionOutcome(
        wave=wave,
        target_date=target_date.isoformat(),
        status="success",
        started_at=now_iso,
        finished_at=now_iso,
        duration_ms=350.0,
        error_message=f"worker_pid={os.getpid()}",
    )


@pytest.mark.asyncio
async def test_sleep_wakeup_catches_up_missed_waves_in_order_and_is_idempotent(
    tmp_path: Path,
) -> None:
    ref_store = ReferenceStore(tmp_path / "state")
    cat_store = LakeCatalogStore(tmp_path / "state")
    _seed_calendar(ref_store)
    probe = WaveCatchupProbe(ref_store, cat_store)

    # Start at 09:00 on trading day 2026-06-12 (wave4 already done via state)
    current_time = [datetime(2026, 6, 12, 9, 0, tzinfo=SHANGHAI_TZ)]
    executed: list[tuple[WaveName, date]] = []

    def _runner(wave: WaveName, day: date) -> WaveExecutionOutcome:
        executed.append((wave, day))
        iso = current_time[0].isoformat()
        return WaveExecutionOutcome(
            wave=wave,
            target_date=day.isoformat(),
            status="success",
            started_at=iso,
            finished_at=iso,
            duration_ms=5.0,
        )

    scheduler = EmbeddedWaveScheduler(
        state_root=tmp_path,
        catchup_probe=probe,
        clock=lambda: current_time[0],
        wave_runner=_runner,
        options=SchedulerOptions(auto_catchup=False, run_in_subprocess=False),
    )
    scheduler.start()
    try:
        assert scheduler.is_alive() is True
        snap = scheduler.snapshot()
        assert snap.running is True
        assert snap.next_run_by_wave["wave1"] is not None
        assert snap.next_run_by_wave["wave2"] is not None

        # Initial catch-up at 09:00 runs only wave4 (08:45)
        first = await scheduler.reconcile_due_waves(reason="startup")
        assert [o.wave for o in first] == ["wave4"]

        # Simulate laptop sleep across 17:30 (wave1) and 20:15 (wave2), waking at 21:00
        current_time[0] = datetime(2026, 6, 12, 21, 0, tzinfo=SHANGHAI_TZ)
        caught = await scheduler.patrol_tick()
        assert [o.wave for o in caught] == ["wave1", "wave2"]
        jump_seconds = scheduler.snapshot().last_wakeup_jump_seconds
        assert jump_seconds is not None
        assert jump_seconds > 10000

        # Repeat patrol tick at 21:05 must be completely idempotent (zero duplicates)
        current_time[0] = datetime(2026, 6, 12, 21, 5, tzinfo=SHANGHAI_TZ)
        again = await scheduler.patrol_tick()
        assert again == ()
        assert [w for w, _ in executed] == ["wave4", "wave1", "wave2"]

        # After 22:15, wave3 runs even though wave1 already updated etf_bars_nav_daily
        current_time[0] = datetime(2026, 6, 12, 22, 20, tzinfo=SHANGHAI_TZ)
        late = await scheduler.patrol_tick()
        assert [o.wave for o in late] == ["wave3"]
    finally:
        scheduler.shutdown(wait=False)


@pytest.mark.asyncio
async def test_scheduler_skips_weekends_and_a_share_holidays(tmp_path: Path) -> None:
    ref_store = ReferenceStore(tmp_path / "state")
    cat_store = LakeCatalogStore(tmp_path / "state")
    _seed_calendar(ref_store)
    probe = WaveCatchupProbe(ref_store, cat_store)
    executed: list[WaveName] = []

    def _runner(wave: WaveName, day: date) -> WaveExecutionOutcome:
        executed.append(wave)
        iso = datetime.now(SHANGHAI_TZ).isoformat()
        return WaveExecutionOutcome(
            wave=wave,
            target_date=day.isoformat(),
            status="success",
            started_at=iso,
            finished_at=iso,
            duration_ms=1.0,
        )

    # Seed Friday 2026-06-12 post-close waves as already settled so weekend/holiday
    # checks focus strictly on skipping non-trading-day waves.
    now_fri = datetime(2026, 6, 12, 22, 30, tzinfo=SHANGHAI_TZ)
    current_time = [now_fri]
    scheduler = EmbeddedWaveScheduler(
        state_root=tmp_path,
        catchup_probe=probe,
        clock=lambda: current_time[0],
        wave_runner=_runner,
        options=SchedulerOptions(auto_catchup=False, run_in_subprocess=False),
    )
    scheduler.start()
    try:
        # Seed Friday 2026-06-12 post-close waves + Saturday 2026-06-13 weekly wave
        # as settled so weekend/holiday checks focus strictly on skipping daily waves.
        for prior_wave in ("wave1", "wave2", "wave3"):
            await scheduler.trigger_wave(prior_wave, target_date=date(2026, 6, 12))
        await scheduler.trigger_wave("weekly", target_date=date(2026, 6, 13))
        executed.clear()

        # Monday 2026-06-15 is marked holiday (is_open=False)
        current_time[0] = datetime(2026, 6, 15, 21, 30, tzinfo=SHANGHAI_TZ)
        outcomes = await scheduler.patrol_tick()
        assert outcomes == ()
        assert executed == []

        # Weekend Saturday 2026-06-13 also skipped
        current_time[0] = datetime(2026, 6, 13, 21, 30, tzinfo=SHANGHAI_TZ)
        assert await scheduler.patrol_tick() == ()
        assert executed == []
    finally:
        scheduler.shutdown(wait=False)


@pytest.mark.asyncio
async def test_heavy_wave_runs_in_subprocess_without_blocking_event_loop(
    tmp_path: Path,
) -> None:
    ref_store = ReferenceStore(tmp_path / "state")
    cat_store = LakeCatalogStore(tmp_path / "state")
    _seed_calendar(ref_store)
    probe = WaveCatchupProbe(ref_store, cat_store)
    executor = BoundedSubprocessExecutor(max_workers=1)
    scheduler = EmbeddedWaveScheduler(
        state_root=tmp_path,
        catchup_probe=probe,
        subprocess_executor=executor,
        wave_runner=_slow_subprocess_wave,
        options=SchedulerOptions(auto_catchup=False, run_in_subprocess=True),
    )
    scheduler.start()
    try:
        wave_task = asyncio.create_task(
            scheduler.trigger_wave("wave1", target_date=date(2026, 6, 12))
        )
        # Event loop remains responsive while subprocess executes the 350ms job.
        probe_ticks = 0
        while not wave_task.done():
            t0 = time.perf_counter()
            await asyncio.sleep(0.02)
            assert (time.perf_counter() - t0) < 0.25
            assert scheduler.is_alive() is True
            probe_ticks += 1
        outcome = await wave_task
        assert probe_ticks >= 3
        assert outcome.status == "success"
        assert outcome.error_message is not None
        assert outcome.error_message != f"worker_pid={os.getpid()}"
    finally:
        scheduler.shutdown(wait=False)
        executor.shutdown(wait=True)


@pytest.mark.asyncio
async def test_failure_dq_and_backup_alerts_emit_receipts_without_retry_storm(
    tmp_path: Path,
) -> None:
    ref_store = ReferenceStore(tmp_path / "state")
    cat_store = LakeCatalogStore(tmp_path / "state")
    _seed_calendar(ref_store)
    probe = WaveCatchupProbe(ref_store, cat_store)
    alert_manager, sender = _make_alert_manager()

    calls = 0

    def _failing_runner(wave: WaveName, day: date) -> WaveExecutionOutcome:
        nonlocal calls
        calls += 1
        iso = datetime(2026, 6, 12, 22, 20, tzinfo=SHANGHAI_TZ).isoformat()
        if wave == "wave3":
            return WaveExecutionOutcome(
                wave=wave,
                target_date=day.isoformat(),
                status="failed",
                started_at=iso,
                finished_at=iso,
                duration_ms=10.0,
                backup_status="failed",
                backup_error="Insufficient disk free space (< 2 GiB)",
                error_message="Insufficient disk free space (< 2 GiB)",
            )
        return WaveExecutionOutcome(
            wave=wave,
            target_date=day.isoformat(),
            status="failed",
            started_at=iso,
            finished_at=iso,
            duration_ms=10.0,
            failed_datasets=("eq_bars_daily",),
            error_message="Tushare HTTP 503",
        )

    now = datetime(2026, 6, 12, 18, 0, tzinfo=SHANGHAI_TZ)
    scheduler = EmbeddedWaveScheduler(
        state_root=tmp_path,
        catchup_probe=probe,
        alert_manager=alert_manager,
        clock=lambda: now,
        wave_runner=_failing_runner,
        options=SchedulerOptions(
            auto_catchup=False,
            run_in_subprocess=False,
            max_auto_retries=0,
        ),
    )
    scheduler.start()
    try:
        # First catch-up fails wave4 & wave1 -> fires wave_failure alerts
        await scheduler.patrol_tick()
        assert calls == 2
        categories = [p["category"] for p in sender.payloads]
        assert categories.count("wave_failure") == 2

        # Second patrol tick does NOT storm-retry already failed waves
        await scheduler.patrol_tick()
        assert calls == 2

        # Record a severe L1 DQ anomaly -> next patrol dispatches dq_severe_anomaly once
        cat_store.record_dq_anomaly(
            DQAnomalyInput(
                dataset_key="eq_bars_daily",
                trade_date=date(2026, 6, 12),
                severity="L1_REJECT_WRITE",
                rule_code="EMPTY_SUSPECT",
                reason="Zero rows on open trading day",
                disposition="open",
            )
        )
        await scheduler.patrol_tick()
        assert any(p["category"] == "dq_severe_anomaly" for p in sender.payloads)
        dq_count_after_first = sum(
            1 for p in sender.payloads if p["category"] == "dq_severe_anomaly"
        )
        await scheduler.patrol_tick()
        assert (
            sum(1 for p in sender.payloads if p["category"] == "dq_severe_anomaly")
            == dq_count_after_first
        )

        # Manual trigger of wave3 with backup failure -> dispatches backup_failure
        await scheduler.trigger_wave("wave3", target_date=date(2026, 6, 12))
        assert any(p["category"] == "backup_failure" for p in sender.payloads)
        assert scheduler.snapshot().last_alert is not None
    finally:
        scheduler.shutdown(wait=False)


@pytest.mark.asyncio
async def test_scheduler_state_interleaving_future_date_prior_dq_and_heartbeat(
    tmp_path: Path,
) -> None:
    """Concurrent wave + DQ patrol must preserve both state keys & live heartbeat."""
    ref_store = ReferenceStore(tmp_path / "state")
    cat_store = LakeCatalogStore(tmp_path / "state")
    _seed_calendar(ref_store)
    probe = WaveCatchupProbe(ref_store, cat_store)
    alert_manager, sender = _make_alert_manager()
    now_dt = datetime(2026, 6, 12, 22, 30, tzinfo=SHANGHAI_TZ)

    def _slow_in_thread(wave: WaveName, day: date) -> WaveExecutionOutcome:
        time.sleep(0.55)
        iso = now_dt.isoformat()
        return WaveExecutionOutcome(
            wave=wave,
            target_date=day.isoformat(),
            status="success",
            started_at=iso,
            finished_at=iso,
            duration_ms=550.0,
        )

    scheduler = EmbeddedWaveScheduler(
        state_root=tmp_path,
        catchup_probe=probe,
        alert_manager=alert_manager,
        clock=lambda: now_dt,
        wave_runner=_slow_in_thread,
        options=SchedulerOptions(
            auto_catchup=False,
            wakeup_interval_seconds=0.1,
            heartbeat_max_age_seconds=0.35,
            run_in_subprocess=False,
        ),
    )
    scheduler.start()
    try:
        # 1. Start a wave longer than heartbeat_max_age_seconds (0.55s > 0.35s).
        wave_task = asyncio.create_task(
            scheduler.trigger_wave("wave3", target_date=date(2026, 6, 12))
        )
        await asyncio.sleep(0.12)

        # Record a PRIOR-DATE (T-1) severe DQ anomaly while wave3 is in flight.
        cat_store.record_dq_anomaly(
            DQAnomalyInput(
                dataset_key="etf_bars_nav_daily",
                trade_date=date(2026, 6, 11),
                severity="L2_QUARANTINE_ROW",
                rule_code="OUTLIER_NAV",
                reason="Prior-day severe anomaly",
                disposition="open",
            )
        )
        # Interleave patrol_tick while wave3 runs (must not clobber or hang).
        await scheduler.patrol_tick()
        assert scheduler.is_alive() is True

        await asyncio.sleep(0.32)
        # Dedicated heartbeat job kept is_alive() True past heartbeat_max_age_seconds!
        assert scheduler.is_alive() is True
        await wave_task

        # Both wave3 completion and updated DQ cursor survive in state file.
        persisted = json.loads(
            (tmp_path / "runtime" / "scheduler_state.json").read_text(encoding="utf-8")
        )
        assert "wave3::2026-06-12" in persisted["completed_waves"]
        assert persisted["last_dq_anomaly_id"] >= 1
        assert any(
            p["category"] == "dq_severe_anomaly" and "2026-06-11" in str(p["detail"])
            for p in sender.payloads
        )

        # 2. Manual trigger with a FAR-FUTURE target_date must NOT prune today's state!
        await scheduler.trigger_wave("wave1", target_date=date(2026, 8, 1))
        persisted_after = json.loads(
            (tmp_path / "runtime" / "scheduler_state.json").read_text(encoding="utf-8")
        )
        assert "wave3::2026-06-12" in persisted_after["completed_waves"]
    finally:
        scheduler.shutdown(wait=False)


@pytest.mark.asyncio
async def test_subprocess_executor_recycles_broken_process_pool() -> None:
    """Abrupt worker death (os._exit) must not permanently brick subsequent calls."""
    executor = BoundedSubprocessExecutor(max_workers=1)
    try:
        with pytest.raises(BrokenProcessPool):
            await executor.run_async(_crash_subprocess_worker)
        # Very next submission transparently recreates the pool and succeeds!
        pid = await executor.run_async(os.getpid)
        assert pid != os.getpid()
    finally:
        executor.shutdown(wait=True)


def test_telegram_ops_alert_template_renders_valid_markdown() -> None:
    """Telegram ops alert must use escaped Markdown matching TelegramSender."""
    templates_dir = (
        Path(__file__).resolve().parents[3]
        / "src"
        / "ditto_apps"
        / "registry"
        / "infra"
        / "notification_templates"
    )
    engine = TemplateEngine([templates_dir])
    notification = Notification(
        template="system_ops_alert",
        level=NotificationLevel.ERROR,
        timestamp=datetime(2026, 6, 12, 22, 15, tzinfo=SHANGHAI_TZ),
        context={
            "category": "backup_failure",
            "summary": "Wave wave3 post-close backup failed on 2026-06-12",
            "wave": "wave3",
            "target_date": "2026-06-12",
            "detail": "Insufficient disk free space (< 2 GiB) for trading_sqlite",
            "timestamp": "2026-06-12T22:15:00+08:00",
        },
    )
    rendered = engine.render(notification, "telegram")
    assert "<b>" not in rendered
    assert "<i>" not in rendered
    assert r"backup\_failure" in rendered
    assert r"trading\_sqlite" in rendered
    assert "*Category:*" in rendered


def _add_with_kw(a: int, *, b: int) -> int:
    return a + b


def test_execute_wave_in_subprocess_covers_all_statuses_and_errors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cover execute_wave_in_subprocess statuses, backup failure, and errors."""
    from types import SimpleNamespace

    from ditto_apps.jobs import scheduler as sched_mod

    reports: list[object] = []

    class _FakeWaveScheduler:
        def run_wave(self, wave: WaveName, *, target_date: date) -> object:
            nxt = reports.pop(0)
            if isinstance(nxt, Exception):
                raise nxt
            return nxt

    closed_count = 0

    class _FakeContainer:
        def get(self, _dep: object) -> object:
            return _FakeWaveScheduler()

        def close(self) -> None:
            nonlocal closed_count
            closed_count += 1

    monkeypatch.setattr(sched_mod, "make_app_container", _FakeContainer)

    def _mk_report(
        *,
        failed_datasets: tuple[str, ...] = (),
        backup_status: str | None = None,
        backup_error: str | None = None,
        outcome_status: str = "success",
    ) -> SimpleNamespace:
        return SimpleNamespace(
            started_at="2026-06-12T15:00:00+08:00",
            finished_at="2026-06-12T15:00:01+08:00",
            duration_ms=12.5,
            failed_datasets=failed_datasets,
            skipped_datasets=(),
            triggered_downstream_signal=False,
            backup_created=backup_status == "completed",
            backup_path=None,
            backup_status=backup_status,
            backup_error=backup_error,
            outcomes=(SimpleNamespace(status=outcome_status),),
        )

    reports.extend(
        [
            _mk_report(),
            _mk_report(outcome_status="degraded"),
            _mk_report(failed_datasets=("etf_bars_nav_daily",)),
            _mk_report(backup_status="failed", backup_error="disk full"),
            RuntimeError("container boom"),
        ]
    )

    # Prior DITTO_STATE_ROOT present -> restored after run.
    monkeypatch.setenv("DITTO_STATE_ROOT", "/tmp/original-state")
    ok = sched_mod.execute_wave_in_subprocess("wave1", "2026-06-12", str(tmp_path))
    assert ok.status == "success"
    assert os.environ["DITTO_STATE_ROOT"] == "/tmp/original-state"

    # Prior DITTO_STATE_ROOT absent -> popped after run.
    monkeypatch.delenv("DITTO_STATE_ROOT", raising=False)
    deg = sched_mod.execute_wave_in_subprocess("wave1", "2026-06-12", str(tmp_path))
    assert deg.status == "degraded"
    assert "DITTO_STATE_ROOT" not in os.environ

    ds_fail = sched_mod.execute_wave_in_subprocess("wave1", "2026-06-12", str(tmp_path))
    assert ds_fail.status == "failed"
    assert "etf_bars_nav_daily" in (ds_fail.error_message or "")

    bk_fail = sched_mod.execute_wave_in_subprocess("wave3", "2026-06-12", str(tmp_path))
    assert bk_fail.status == "failed"
    assert bk_fail.error_message == "disk full"

    exc_fail = sched_mod.execute_wave_in_subprocess(
        "wave2", "2026-06-12", str(tmp_path)
    )
    assert exc_fail.status == "failed"
    assert "RuntimeError: container boom" in (exc_fail.error_message or "")
    assert closed_count == 5


def test_scheduler_state_file_corrupt_json_and_key_parser(tmp_path: Path) -> None:
    """Corrupt or non-dict scheduler_state.json falls back to empty state."""
    from ditto_apps.jobs import scheduler as sched_mod

    state_file = tmp_path / "state" / "scheduler_state.json"
    state_file.parent.mkdir(parents=True, exist_ok=True)
    sf = sched_mod._SchedulerStateFile(state_file)
    state_file.write_text("{broken", encoding="utf-8")
    assert sf.load()["completed_waves"] == {}
    state_file.write_text('["not-a-dict"]', encoding="utf-8")
    assert sf.load()["last_dq_anomaly_id"] == 0
    assert sched_mod._parse_state_keys("not-a-dict") == frozenset()


@pytest.mark.asyncio
async def test_scheduler_state_file_lifecycle_and_dispatch_edges(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cover naive clock, auto_catchup, cron skip, & DQ overflow alerts."""
    state_file = tmp_path / "runtime" / "scheduler_state.json"
    state_file.parent.mkdir(parents=True, exist_ok=True)

    # Seed pre-existing last_alert + historical DQ anomaly before scheduler.start().
    ref_store = ReferenceStore(tmp_path)
    cat_store = LakeCatalogStore(tmp_path)
    cat_store.record_dq_anomaly(
        DQAnomalyInput(
            dataset_key="etf_bars_nav_daily",
            trade_date=date(2026, 6, 11),
            severity="L2_QUARANTINE_ROW",
            rule_code="PRE_EXISTING",
            reason="Historical anomaly",
            disposition="open",
        )
    )
    state_file.write_text(
        json.dumps(
            {
                "completed_waves": {},
                "failed_waves": {},
                "last_dq_anomaly_id": 0,
                "last_alert": {
                    "summary": "prior alert",
                    "sent_at": "2026-06-11T00:00:00",
                },
            }
        ),
        encoding="utf-8",
    )

    probe = WaveCatchupProbe(ref_store, cat_store)
    alerts, sender = _make_alert_manager()

    def _local_unpicklable_runner(wave: WaveName, day: date) -> WaveExecutionOutcome:
        if wave == "wave2":
            raise RuntimeError("runner exploded")
        iso = datetime(2026, 6, 12, 16, 0, tzinfo=SHANGHAI_TZ).isoformat()
        return WaveExecutionOutcome(
            wave=wave,
            target_date=day.isoformat(),
            status="success",
            started_at=iso,
            finished_at=iso,
            duration_ms=1.0,
        )

    # Naive clock exercises _now() tz replacement; auto_catchup runs startup task.
    now_naive = [datetime(2026, 6, 12, 16, 0)]
    scheduler = EmbeddedWaveScheduler(
        state_root=tmp_path,
        catchup_probe=probe,
        alert_manager=alerts,
        clock=lambda: now_naive[0],
        wave_runner=_local_unpicklable_runner,
        options=SchedulerOptions(
            wakeup_interval_seconds=60,
            auto_catchup=True,
            run_in_subprocess=True,
        ),
    )
    assert scheduler.is_alive() is False

    scheduler.start()
    try:
        scheduler.start()
        assert (scheduler.snapshot().last_alert or {})["summary"] == "prior alert"

        await asyncio.sleep(0.05)
        assert await scheduler.reconcile_due_waves(reason="test") == ()
        assert await scheduler._run_scheduled_wave("wave1") is None

        _seed_calendar(ref_store)
        now_naive[0] = datetime(2026, 6, 13, 16, 0)  # Saturday
        assert await scheduler._run_scheduled_wave("wave1") is None

        now_naive[0] = datetime(2026, 6, 12, 16, 0)  # Friday trading day
        res = await scheduler._run_scheduled_wave("wave1")
        assert res is not None
        assert res.status == "success"
        # Re-running same non-forced scheduled wave skips as already complete.
        assert await scheduler._run_scheduled_wave("wave1") is None

        fail_res = await scheduler.trigger_wave("wave2", target_date=date(2026, 6, 12))
        assert fail_res.status == "failed"
        assert "runner exploded" in (fail_res.error_message or "")

        for idx in range(6):
            cat_store.record_dq_anomaly(
                DQAnomalyInput(
                    dataset_key="etf_bars_nav_daily",
                    trade_date=date(2026, 6, 12),
                    severity="L1_REJECT_WRITE",
                    rule_code=f"OVERFLOW_{idx}",
                    reason=f"Severe #{idx}",
                    disposition="open",
                )
            )
        await scheduler._check_and_alert_severe_dq(
            today=date(2026, 6, 12), wave="wave1"
        )
        assert any("(+1 more)" in str(p.get("detail", "")) for p in sender.payloads)

        monkeypatch.setattr(
            probe,
            "scan_severe_dq_anomalies",
            lambda **_kw: (_ for _ in ()).throw(RuntimeError("sqlite locked")),
        )
        await scheduler._check_and_alert_severe_dq(today=date(2026, 6, 12), wave=None)
        monkeypatch.undo()

        scheduler._heartbeat_mono = None
        assert scheduler.is_alive() is False

        blocker = asyncio.get_running_loop().create_task(asyncio.sleep(60))
        scheduler._background_tasks.add(blocker)
    finally:
        scheduler.shutdown(wait=False)
        shutdown_subprocess_executor(wait=True)
        await asyncio.sleep(0)


@pytest.mark.asyncio
async def test_scheduler_default_dispatch_and_cursor_error_fallback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cover default wave_runner=None dispatch paths and startup cursor fallback."""
    from ditto_apps.jobs import scheduler as sched_mod

    ref_store = ReferenceStore(tmp_path / "state")
    cat_store = LakeCatalogStore(tmp_path / "state")
    probe = WaveCatchupProbe(ref_store, cat_store)
    fake_outcome = WaveExecutionOutcome(
        wave="wave1",
        target_date="2026-06-12",
        status="success",
        started_at="2026-06-12T16:00:00+08:00",
        finished_at="2026-06-12T16:00:01+08:00",
        duration_ms=1.0,
    )
    monkeypatch.setattr(
        sched_mod, "execute_wave_in_subprocess", lambda *_a, **_kw: fake_outcome
    )
    s_thread = EmbeddedWaveScheduler(
        state_root=tmp_path,
        catchup_probe=probe,
        options=SchedulerOptions(run_in_subprocess=False),
    )
    res_thread = await s_thread._dispatch_wave_execution("wave1", date(2026, 6, 12))
    assert res_thread.status == "success"

    class _FakeExec:
        async def run_async(self, fn: Any, *args: Any, **kwargs: Any) -> Any:
            return fn(*args, **kwargs)

    s_sub = EmbeddedWaveScheduler(
        state_root=tmp_path,
        catchup_probe=probe,
        subprocess_executor=cast(Any, _FakeExec()),
        options=SchedulerOptions(run_in_subprocess=True),
    )
    res_sub = await s_sub._dispatch_wave_execution("wave1", date(2026, 6, 12))
    assert res_sub.status == "success"

    monkeypatch.setattr(
        probe,
        "latest_anomaly_id",
        lambda: (_ for _ in ()).throw(RuntimeError("db missing")),
    )
    s_err = EmbeddedWaveScheduler(
        state_root=tmp_path,
        catchup_probe=probe,
        options=SchedulerOptions(auto_catchup=False),
    )
    s_err.start()
    s_err.shutdown(wait=False)


@pytest.mark.asyncio
async def test_subprocess_executor_config_validation_submit_and_shutdown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cover _configured_max_workers, bounds, active, submit, kwargs & shutdown."""
    from concurrent.futures import Future

    from ditto_apps.jobs import subprocess_executor as se_mod

    monkeypatch.setenv("DITTO_SUBPROCESS_MAX_WORKERS", "3")
    assert se_mod._configured_max_workers() == 3
    monkeypatch.setenv("DITTO_SUBPROCESS_MAX_WORKERS", "invalid")
    assert se_mod._configured_max_workers() == se_mod.DEFAULT_SUBPROCESS_MAX_WORKERS
    monkeypatch.setenv("DITTO_SUBPROCESS_MAX_WORKERS", "99")
    assert se_mod._configured_max_workers() == se_mod.MAX_SUBPROCESS_WORKERS
    monkeypatch.delenv("DITTO_SUBPROCESS_MAX_WORKERS", raising=False)

    with pytest.raises(ValueError, match="between 1 and"):
        BoundedSubprocessExecutor(max_workers=0)
    with pytest.raises(ValueError, match="between 1 and"):
        BoundedSubprocessExecutor(max_workers=99)

    executor = BoundedSubprocessExecutor(max_workers=1)
    assert executor.max_workers == 1
    assert executor.active is False
    try:
        # run_async with kwargs uses partial(...)
        assert await executor.run_async(_add_with_kw, 4, b=6) == 10
        assert executor.active is True

        # submit() happy path
        fut = executor.submit(_add_with_kw, 7, b=8)
        assert fut.result(timeout=15) == 15

        # Replacing a broken pool inside _ensure_pool + _discard_pool mismatch guard.
        class _BrokenFakePool:
            _broken = True
            shutdown_called = False

            def shutdown(self, **_kw: object) -> None:
                self.shutdown_called = True

            def submit(self, *_a: object, **_kw: object) -> Future[int]:
                raise BrokenProcessPool("dead on submit")

        stale = _BrokenFakePool()
        executor._discard_pool(cast(Any, stale))  # pool mismatch -> no-op
        old_pool = executor._pool
        executor._pool = cast(Any, stale)
        assert executor.active is False
        new_pool = executor._ensure_pool()
        assert stale.shutdown_called is True
        assert new_pool is not stale
        if old_pool is not None:
            old_pool.shutdown(wait=True, cancel_futures=True)
        new_pool.shutdown(wait=True, cancel_futures=True)

        # submit() catching BrokenProcessPool synchronously recycles pool.
        monkeypatch.setattr(executor, "_ensure_pool", lambda: stale)
        executor._pool = cast(Any, stale)
        with pytest.raises(BrokenProcessPool):
            executor.submit(_add_with_kw, 1, b=2)
        assert executor._pool is None
        monkeypatch.undo()
    finally:
        executor.shutdown(wait=True)

    # Process-wide singleton get + shutdown.
    shared = se_mod.get_subprocess_executor()
    assert shared is se_mod.get_subprocess_executor()
    se_mod.shutdown_subprocess_executor(wait=True)


def test_subprocess_executor_submit_recycles_on_worker_crash() -> None:
    """submit() done callback recycles pool when a subprocess worker crashes."""
    executor = BoundedSubprocessExecutor(max_workers=1)
    try:
        fut_broken = executor.submit(_crash_subprocess_worker)
        with pytest.raises(BrokenProcessPool):
            fut_broken.result(timeout=15)
    finally:
        executor.shutdown(wait=True)


def test_wave_catchup_probe_backup_receipt_and_failure_edges(
    tmp_path: Path,
) -> None:
    """Cover WaveCatchupProbe unseeded calendar, backup receipt parsing & DQ wrapper."""
    ref_store = ReferenceStore(tmp_path / "state")
    cat_store = LakeCatalogStore(tmp_path / "state")
    probe_no_root = WaveCatchupProbe(ref_store, cat_store)
    assert probe_no_root.is_trading_day(date(2026, 6, 12)) is None
    assert probe_no_root._backup_receipt_ok_for_date(date(2026, 6, 12)) is True
    unseeded_plan = probe_no_root.plan_catchup(
        datetime(2026, 6, 12, 23, 0, tzinfo=SHANGHAI_TZ)
    )
    assert unseeded_plan.calendar_seeded is False

    probe = WaveCatchupProbe(ref_store, cat_store, state_root=tmp_path)
    receipt_path = tmp_path / "backups" / "workstation" / "latest-receipt.json"
    receipt_path.parent.mkdir(parents=True, exist_ok=True)
    # Missing receipt -> False.
    assert probe._backup_receipt_ok_for_date(date(2026, 6, 12)) is False
    # Failed receipt -> False.
    receipt_path.write_text(json.dumps({"status": "failed"}), encoding="utf-8")
    assert probe._backup_receipt_ok_for_date(date(2026, 6, 12)) is False
    # Missing timestamp -> False.
    receipt_path.write_text(json.dumps({"status": "completed"}), encoding="utf-8")
    assert probe._backup_receipt_ok_for_date(date(2026, 6, 12)) is False
    # Invalid ISO timestamp -> False.
    receipt_path.write_text(
        json.dumps({"status": "completed", "checked_at": "not-iso"}),
        encoding="utf-8",
    )
    assert probe._backup_receipt_ok_for_date(date(2026, 6, 12)) is False
    # Naive ISO timestamp -> interpreted in Asia/Shanghai -> True.
    receipt_path.write_text(
        json.dumps(
            {"status": "skipped_unchanged", "checked_at": "2026-06-12T22:10:00"}
        ),
        encoding="utf-8",
    )
    assert probe._backup_receipt_ok_for_date(date(2026, 6, 12)) is True

    # Watermark-ready fast path for wave4 (non-backup wave).
    from ditto_data.ingestion.waves import WAVE_DEFINITIONS

    for ds in WAVE_DEFINITIONS["wave4"].datasets:
        cat_store.commit_lake_write(
            LakeCommitRecord(
                dataset_key=ds,
                partition_key="2026",
                wave="wave4",
                latest_business_date=date(2026, 6, 12),
                row_count=10,
                checksum_sha256="sha256:test",
                status="ready",
            )
        )
    assert probe.is_wave_complete("wave4", date(2026, 6, 12)) is True

    # Run-history path with other target dates + failed attempt + wave1 complete.
    for ds in WAVE_DEFINITIONS["wave1"].datasets:
        cat_store.record_ingestion_run(
            IngestionRunInput(
                run_id=f"other-{ds}",
                wave="wave1",
                dataset_key=ds,
                target_date=date(2026, 6, 11),
                status="failed",
                rows_written=0,
            )
        )
        cat_store.record_ingestion_run(
            IngestionRunInput(
                run_id=f"ok-{ds}",
                wave="wave1",
                dataset_key=ds,
                target_date=date(2026, 6, 12),
                status="success",
                rows_written=5,
            )
        )
    assert probe.is_wave_complete("wave1", date(2026, 6, 12)) is True
    assert probe.has_failed_attempt("wave1", date(2026, 6, 12)) is False
    assert probe.has_failed_attempt("wave1", date(2026, 6, 11)) is True

    # Running non-ready status for wave2 returns False.
    for ds in WAVE_DEFINITIONS["wave2"].datasets:
        cat_store.record_ingestion_run(
            IngestionRunInput(
                run_id=f"fail-{ds}",
                wave="wave2",
                dataset_key=ds,
                target_date=date(2026, 6, 12),
                status="failed",
                rows_written=0,
            )
        )
    assert probe.is_wave_complete("wave2", date(2026, 6, 12)) is False

    # Non-severe DQ row ignored; severe DQ row returned via severe_dq_anomalies().
    cat_store.record_dq_anomaly(
        DQAnomalyInput(
            dataset_key="etf_bars_nav_daily",
            trade_date=date(2026, 6, 12),
            severity="L3_DEGRADE_WITH_BADGE",
            rule_code="MINOR",
            reason="Low severity",
            disposition="open",
        )
    )
    cat_store.record_dq_anomaly(
        DQAnomalyInput(
            dataset_key="etf_bars_nav_daily",
            trade_date=date(2026, 6, 12),
            severity="L2_QUARANTINE_ROW",
            rule_code="MAJOR",
            reason="High severity",
            disposition="open",
        )
    )
    findings = probe.severe_dq_anomalies(date(2026, 6, 12))
    assert len(findings) == 1
    assert "MAJOR" in findings[0]


def test_runtime_handles_backup_summary_and_probe_errors(tmp_path: Path) -> None:
    """Cover read_latest_backup_summary statuses and _probe_target error paths."""
    from ditto_apps.registry.runtime_handles import (
        _probe_target,
        _sqlite_size_bytes,
        read_latest_backup_summary,
    )

    assert read_latest_backup_summary(None).status == "never_run"
    receipt_path = tmp_path / "backups" / "workstation" / "latest-receipt.json"
    receipt_path.parent.mkdir(parents=True, exist_ok=True)
    for raw_status, expected in (
        ("completed", "completed"),
        ("skipped_unchanged", "skipped_unchanged"),
        ("failed", "failed"),
        ("weird", "never_run"),
    ):
        receipt_path.write_text(
            json.dumps(
                {
                    "status": raw_status,
                    "profile": "core",
                    "included_dbs": ["trading"],
                    "archive_path": "/tmp/a.tar.gz",
                    "compressed_bytes": 123,
                    "combined_logical_sha256": "sha256:abc",
                    "skipped_unchanged": raw_status == "skipped_unchanged",
                    "retained_archives": 2,
                    "dir_total_bytes": 456,
                    "created_at": "2026-06-12T22:00:00+00:00",
                    "checked_at": "2026-06-12T22:00:00+00:00",
                    "error": "boom" if raw_status == "failed" else None,
                }
            ),
            encoding="utf-8",
        )
        summary = read_latest_backup_summary(tmp_path)
        assert summary.status == expected
        assert summary.included_dbs == ("trading",)
        assert summary.compressed_bytes == 123

    class _FalseTarget:
        db_path = None

        def ping(self) -> bool:
            return False

        def user_version(self) -> int:
            return 0

    class _ErrorTarget:
        db_path = None

        def ping(self) -> bool:
            raise RuntimeError("io err")

        def user_version(self) -> int:
            return 0

    assert _probe_target(_FalseTarget()) == (False, "sqlite ping returned false", 0)
    assert _probe_target(_ErrorTarget()) == (False, "sqlite error: RuntimeError", 0)
    assert _sqlite_size_bytes(tmp_path / "nonexistent.sqlite") == 0


@pytest.mark.asyncio
async def test_system_v2_action_trigger_wave_live_and_fallback(tmp_path: Path) -> None:
    """Cover POST /system/actions/trigger-wave both with live scheduler and fallback."""
    from types import SimpleNamespace

    from ditto_apps.api.routes.system_ops import action_trigger_wave
    from ditto_apps.models.system_ops import TriggerWaveActionRequest

    class _FakeDishkaContainer:
        def __init__(self, actions_obj: object) -> None:
            self._actions = actions_obj

        async def get(self, *_args: object, **_kw: object) -> object:
            return self._actions

    ref_store = ReferenceStore(tmp_path / "state")
    cat_store = LakeCatalogStore(tmp_path / "state")
    probe = WaveCatchupProbe(ref_store, cat_store)
    scheduler = EmbeddedWaveScheduler(
        state_root=tmp_path,
        catchup_probe=probe,
        wave_runner=lambda w, d: WaveExecutionOutcome(
            wave=w,
            target_date=d.isoformat(),
            status="success",
            started_at="2026-06-12T16:00:00+08:00",
            finished_at="2026-06-12T16:00:01+08:00",
            duration_ms=4.2,
        ),
        options=SchedulerOptions(run_in_subprocess=False),
    )

    trigger_fn: Any = action_trigger_wave
    req_live = SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(wave_scheduler=scheduler)),
        state=SimpleNamespace(dishka_container=_FakeDishkaContainer(SimpleNamespace())),
    )
    live_resp = await trigger_fn(
        request=req_live,
        body=TriggerWaveActionRequest(wave="wave1", target_date=date(2026, 6, 12)),
    )
    assert live_resp.data.ok is True
    assert live_resp.data.status == "success"

    # Fallback path (no live wave_scheduler) covering success, degraded, and failed.
    for outcome_status, failed_ds, expected_status, expected_ok in (
        ("success", (), "success", True),
        ("degraded", (), "degraded", True),
        ("success", ("etf_bars_nav_daily",), "failed", False),
    ):
        report = SimpleNamespace(
            wave="wave1",
            target_date=date(2026, 6, 12),
            failed_datasets=failed_ds,
            skipped_datasets=(),
            triggered_downstream_signal=False,
            backup_created=False,
            backup_status=None,
            backup_path=None,
            backup_error=None,
            duration_ms=2.5,
            outcomes=(SimpleNamespace(status=outcome_status),),
        )
        fake_actions = SimpleNamespace(trigger_wave=lambda *_a, _r=report, **_kw: _r)
        req_fallback = SimpleNamespace(
            app=SimpleNamespace(state=SimpleNamespace(wave_scheduler=None)),
            state=SimpleNamespace(dishka_container=_FakeDishkaContainer(fake_actions)),
        )
        fb_resp = await trigger_fn(
            request=req_fallback,
            body=TriggerWaveActionRequest(wave="wave1", target_date=date(2026, 6, 12)),
        )
        assert fb_resp.data.status == expected_status
        assert fb_resp.data.ok is expected_ok


@pytest.mark.asyncio
async def test_transient_wakeup_network_failure_recovers_via_bounded_backoff_retry(
    tmp_path: Path,
) -> None:
    """Wakeup transient failures retry with bounded backoff before alerting."""
    from datetime import timedelta

    ref_store = ReferenceStore(tmp_path / "state")
    cat_store = LakeCatalogStore(tmp_path / "state")
    _seed_calendar(ref_store)
    probe = WaveCatchupProbe(ref_store, cat_store)
    alerts, sender = _make_alert_manager()

    attempts: dict[str, int] = {"wave4": 0, "wave1": 0}
    now = [datetime(2026, 6, 12, 18, 0, tzinfo=SHANGHAI_TZ)]

    def _flaky_runner(wave: WaveName, day: date) -> WaveExecutionOutcome:
        attempts[wave] = attempts.get(wave, 0) + 1
        iso = now[0].isoformat()
        # wave4 recovers on attempt #3 (2nd auto retry); wave1 stays broken permanently.
        if wave == "wave4" and attempts[wave] >= 3:
            return WaveExecutionOutcome(
                wave=wave,
                target_date=day.isoformat(),
                status="success",
                started_at=iso,
                finished_at=iso,
                duration_ms=5.0,
            )
        # Also record failed ingestion_runs in ditto.sqlite to prove retryable_waves
        # bypasses has_failed_attempt() until retry budget is exhausted.
        cat_store.record_ingestion_run(
            IngestionRunInput(
                run_id=f"{wave}-attempt-{attempts[wave]}",
                wave=wave,
                dataset_key="eq_bars_daily",
                target_date=day,
                status="failed",
                rows_written=0,
            )
        )
        return WaveExecutionOutcome(
            wave=wave,
            target_date=day.isoformat(),
            status="failed",
            started_at=iso,
            finished_at=iso,
            duration_ms=5.0,
            failed_datasets=("eq_bars_daily",),
            error_message="Network unreachable after wakeup",
        )

    scheduler = EmbeddedWaveScheduler(
        state_root=tmp_path,
        catchup_probe=probe,
        alert_manager=alerts,
        clock=lambda: now[0],
        wave_runner=_flaky_runner,
        options=SchedulerOptions(
            auto_catchup=False,
            run_in_subprocess=False,
            max_auto_retries=2,
            retry_backoff_seconds=(120.0, 300.0),
        ),
    )
    scheduler.start()
    try:
        # Attempt 1 fails -> scheduled for +120s retry, ZERO alerts yet.
        await scheduler.patrol_tick()
        assert attempts == {"wave4": 1, "wave1": 1}
        assert sender.payloads == []

        # +60s (still within 120s backoff) -> no retry storm.
        now[0] += timedelta(seconds=60)
        assert await scheduler.patrol_tick() == ()
        assert attempts == {"wave4": 1, "wave1": 1}

        # +120s -> Attempt 2 fails -> scheduled for +300s, still ZERO alerts.
        now[0] += timedelta(seconds=61)
        await scheduler.patrol_tick()
        assert attempts == {"wave4": 2, "wave1": 2}
        assert sender.payloads == []

        # +300s -> Attempt 3: wave4 recovers (0 alerts), wave1 exhausts retries.
        now[0] += timedelta(seconds=301)
        await scheduler.patrol_tick()
        assert attempts == {"wave4": 3, "wave1": 3}
        wave_alerts = [p for p in sender.payloads if p["category"] == "wave_failure"]
        assert len(wave_alerts) == 1
        assert wave_alerts[0]["wave"] == "wave1"

        # +1h later -> neither completed wave4 nor exhausted wave1 retries.
        now[0] += timedelta(hours=1)
        assert await scheduler.patrol_tick() == ()
        assert attempts == {"wave4": 3, "wave1": 3}
    finally:
        scheduler.shutdown(wait=False)


@pytest.mark.asyncio
async def test_overnight_wakeup_catches_up_previous_closed_trading_day_post_close_waves(
    tmp_path: Path,
) -> None:
    """Fri 16:30 lid-close -> Sat/Tue wakeup catches up Fri post-close waves."""
    ref_store = ReferenceStore(tmp_path / "state")
    cat_store = LakeCatalogStore(tmp_path / "state")
    _seed_calendar(ref_store)
    probe = WaveCatchupProbe(ref_store, cat_store)

    executed: list[tuple[WaveName, date]] = []
    now = [datetime(2026, 6, 16, 9, 0, tzinfo=SHANGHAI_TZ)]  # Tue 09:00

    def _runner(wave: WaveName, day: date) -> WaveExecutionOutcome:
        executed.append((wave, day))
        iso = now[0].isoformat()
        return WaveExecutionOutcome(
            wave=wave,
            target_date=day.isoformat(),
            status="success",
            started_at=iso,
            finished_at=iso,
            duration_ms=2.0,
        )

    scheduler = EmbeddedWaveScheduler(
        state_root=tmp_path,
        catchup_probe=probe,
        clock=lambda: now[0],
        wave_runner=_runner,
        options=SchedulerOptions(auto_catchup=False, run_in_subprocess=False),
    )
    scheduler.start()
    try:
        # Tue 09:00 catches up missed Fri wave1..wave3, Sat weekly, then Tue wave4.
        outcomes = await scheduler.patrol_tick()
        assert [(o.wave, o.target_date) for o in outcomes] == [
            ("wave1", "2026-06-12"),
            ("wave2", "2026-06-12"),
            ("wave3", "2026-06-12"),
            ("weekly", "2026-06-13"),
            ("wave4", "2026-06-16"),
        ]
        # Repeat tick is idempotent.
        assert await scheduler.patrol_tick() == ()
    finally:
        scheduler.shutdown(wait=False)

    # Saturday 09:00 wakeup catches up Friday post-close waves + Saturday 07:00 weekly.
    sat_root = tmp_path / "sat_case"
    sat_ref_store = ReferenceStore(sat_root / "state")
    sat_cat_store = LakeCatalogStore(sat_root / "state")
    _seed_calendar(sat_ref_store)
    sat_probe = WaveCatchupProbe(sat_ref_store, sat_cat_store)
    sat_now = [datetime(2026, 6, 13, 9, 0, tzinfo=SHANGHAI_TZ)]  # Sat 09:00
    sat_sched = EmbeddedWaveScheduler(
        state_root=sat_root,
        catchup_probe=sat_probe,
        clock=lambda: sat_now[0],
        wave_runner=_runner,
        options=SchedulerOptions(auto_catchup=False, run_in_subprocess=False),
    )
    sat_sched.start()
    try:
        sat_outcomes = await sat_sched.patrol_tick()
        assert [(o.wave, o.target_date) for o in sat_outcomes] == [
            ("wave1", "2026-06-12"),
            ("wave2", "2026-06-12"),
            ("wave3", "2026-06-12"),
            ("weekly", "2026-06-13"),
        ]
        assert await sat_sched.patrol_tick() == ()
    finally:
        sat_sched.shutdown(wait=False)


@pytest.mark.asyncio
async def test_prior_day_wave1_catchup_not_masked_by_today_watermark(
    tmp_path: Path,
) -> None:
    """Today's wave1 watermark (> prev_day) must NOT mask a missed prior day."""
    from ditto_data.ingestion.waves import WAVE_DEFINITIONS

    ref_store = ReferenceStore(tmp_path / "state")
    cat_store = LakeCatalogStore(tmp_path / "state")
    _seed_calendar(ref_store)
    probe = WaveCatchupProbe(ref_store, cat_store)

    # Commit watermarks and ingestion_runs ONLY for Tue 2026-06-16 (Fri skipped).
    for ds in WAVE_DEFINITIONS["wave1"].datasets:
        cat_store.commit_lake_write(
            LakeCommitRecord(
                dataset_key=ds,
                partition_key="2026",
                wave="wave1",
                latest_business_date=date(2026, 6, 16),
                row_count=100,
                checksum_sha256="sha256:tue",
                status="ready",
            )
        )
        cat_store.record_ingestion_run(
            IngestionRunInput(
                run_id=f"tue-wave1-{ds}",
                wave="wave1",
                dataset_key=ds,
                target_date=date(2026, 6, 16),
                status="success",
                rows_written=100,
            )
        )

    tue_1735 = datetime(2026, 6, 16, 17, 35, tzinfo=SHANGHAI_TZ)
    plan = probe.plan_catchup(tue_1735)
    assert ("wave1", date(2026, 6, 12)) in plan.catchup_items
    assert ("wave1", date(2026, 6, 16)) not in plan.catchup_items

    # Verify EmbeddedWaveScheduler actually executes the prior-day wave1 catchup too.
    executed: list[tuple[WaveName, date]] = []

    def _runner(wave: WaveName, day: date) -> WaveExecutionOutcome:
        executed.append((wave, day))
        iso = tue_1735.isoformat()
        return WaveExecutionOutcome(
            wave=wave,
            target_date=day.isoformat(),
            status="success",
            started_at=iso,
            finished_at=iso,
            duration_ms=2.0,
        )

    scheduler = EmbeddedWaveScheduler(
        state_root=tmp_path,
        catchup_probe=probe,
        clock=lambda: tue_1735,
        wave_runner=_runner,
        options=SchedulerOptions(auto_catchup=False, run_in_subprocess=False),
    )
    scheduler.start()
    try:
        outcomes = await scheduler.patrol_tick()
        assert ("wave1", "2026-06-12") in [(o.wave, o.target_date) for o in outcomes]
        assert ("wave1", date(2026, 6, 12)) in executed
        assert ("wave1", date(2026, 6, 16)) not in executed
        # Subsequent tick is idempotent once completed_waves persists Fri wave1.
        assert await scheduler.patrol_tick() == ()
    finally:
        scheduler.shutdown(wait=False)


@pytest.mark.asyncio
async def test_prior_day_catchup_bounded_by_state_retention_prevents_retry_storm(
    tmp_path: Path,
) -> None:
    """A prev_trading_day older than lookback retention must not retry infinitely."""
    from datetime import timedelta

    from ditto_data.ingestion.wave_catchup import DEFAULT_PRIOR_DAY_LOOKBACK_DAYS

    ref_store = ReferenceStore(tmp_path / "state")
    cat_store = LakeCatalogStore(tmp_path / "state")
    span = DEFAULT_PRIOR_DAY_LOOKBACK_DAYS + 5
    days: list[tuple[date, bool]] = [(date(2026, 1, 1), True)]
    for offset in range(1, span + 1):
        days.append((date(2026, 1, 1) + timedelta(days=offset), False))
    ref_store.upsert_trading_calendar("SSE", days)
    probe = WaveCatchupProbe(ref_store, cat_store)

    now = datetime.combine(
        date(2026, 1, 1) + timedelta(days=span),
        datetime.min.time(),
        tzinfo=SHANGHAI_TZ,
    ).replace(hour=10)
    plan = probe.plan_catchup(now)
    assert plan.catchup_items == ()

    attempts = 0

    def _failing_runner(wave: WaveName, day: date) -> WaveExecutionOutcome:
        nonlocal attempts
        attempts += 1
        iso = now.isoformat()
        return WaveExecutionOutcome(
            wave=wave,
            target_date=day.isoformat(),
            status="failed",
            started_at=iso,
            finished_at=iso,
            duration_ms=1.0,
            error_message="upstream error",
        )

    scheduler = EmbeddedWaveScheduler(
        state_root=tmp_path,
        catchup_probe=probe,
        clock=lambda: now,
        wave_runner=_failing_runner,
        options=SchedulerOptions(
            auto_catchup=False,
            run_in_subprocess=False,
            max_auto_retries=2,
            retry_backoff_seconds=(120.0, 300.0),
        ),
    )
    scheduler.start()
    try:
        for _ in range(3):
            assert await scheduler.patrol_tick() == ()
        assert attempts == 0
    finally:
        scheduler.shutdown(wait=False)


def test_execute_wave_in_subprocess_does_not_mutate_process_environ(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """In-process execution must not race on global os.environ['DITTO_STATE_ROOT']."""
    from types import SimpleNamespace

    from ditto_apps.config.runtime import configured_state_root
    from ditto_apps.jobs import scheduler as sched_mod

    observed: dict[str, object] = {}

    class _CheckingContainer:
        def __init__(self) -> None:
            observed["env_during_run"] = os.environ.get("DITTO_STATE_ROOT")
            observed["resolved_root"] = configured_state_root()

        def get(self, _dep: object) -> object:
            return SimpleNamespace(
                run_wave=lambda *_a, **_kw: SimpleNamespace(
                    started_at="2026-06-12T15:00:00+08:00",
                    finished_at="2026-06-12T15:00:01+08:00",
                    duration_ms=1.0,
                    failed_datasets=(),
                    skipped_datasets=(),
                    triggered_downstream_signal=False,
                    backup_created=False,
                    backup_path=None,
                    backup_status=None,
                    backup_error=None,
                    outcomes=(),
                )
            )

        def close(self) -> None:
            return None

    monkeypatch.setenv("DITTO_STATE_ROOT", "/tmp/global-api-state-root")
    monkeypatch.setattr(sched_mod, "make_app_container", _CheckingContainer)

    outcome = sched_mod.execute_wave_in_subprocess("wave1", "2026-06-12", str(tmp_path))
    assert outcome.status == "success"
    assert observed["env_during_run"] == "/tmp/global-api-state-root"
    assert observed["resolved_root"] == tmp_path.resolve()


@pytest.mark.parametrize("conflicting_env", [True, False])
def test_execute_wave_in_subprocess_uses_real_container_with_override_state_root(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    conflicting_env: bool,
) -> None:
    """Real make_app_container() in execute_wave_in_subprocess uses override root."""
    from types import SimpleNamespace

    from ditto_apps.jobs import scheduler as sched_mod
    from ditto_data.config.data_store import DataStoreSettings
    from ditto_data.ingestion.wave_scheduler import (
        DataLakeWaveScheduler,
    )

    override_root = tmp_path / "wave-state"
    conflicting_root = tmp_path / "conflicting-state"
    monkeypatch.setenv("DITTO_ENV", "testing")
    monkeypatch.setenv("DITTO_CONFIG_ROOT", str(tmp_path / "config"))
    monkeypatch.setenv("DITTO_CACHE_ROOT", str(tmp_path / "cache"))
    for alias in ("DITTO_STATE_ROOT", "DITTO_DATA_ROOT", "DATA_ROOT"):
        monkeypatch.delenv(alias, raising=False)
    if conflicting_env:
        monkeypatch.setenv("DITTO_STATE_ROOT", str(conflicting_root))

    expected_env = str(conflicting_root) if conflicting_env else None
    observed: dict[str, object] = {}
    real_make_container = sched_mod.make_app_container

    def _inspecting_make_container():
        container = real_make_container()
        observed["data_root"] = container.get(DataStoreSettings).data_root
        observed["env_during_run"] = os.environ.get("DITTO_STATE_ROOT")
        return container

    def _stub_run_wave(
        self: DataLakeWaveScheduler,
        wave: WaveName,
        *,
        target_date: date,
        only_datasets: tuple[str, ...] | None = None,
    ) -> object:
        del wave, target_date, only_datasets
        observed["store_db_path"] = self._catalog_store.db_path
        return SimpleNamespace(
            started_at="2026-06-12T15:00:00+08:00",
            finished_at="2026-06-12T15:00:01+08:00",
            duration_ms=1.0,
            failed_datasets=(),
            skipped_datasets=(),
            triggered_downstream_signal=False,
            backup_created=False,
            backup_path=None,
            backup_status=None,
            backup_error=None,
            outcomes=(),
        )

    monkeypatch.setattr(sched_mod, "make_app_container", _inspecting_make_container)
    monkeypatch.setattr(DataLakeWaveScheduler, "run_wave", _stub_run_wave)

    outcome = sched_mod.execute_wave_in_subprocess(
        "wave1", "2026-06-12", str(override_root)
    )
    assert outcome.status == "success", outcome.error_message
    assert observed["data_root"] == override_root.resolve()
    assert (
        observed["store_db_path"]
        == override_root.resolve() / "catalog" / "lake_catalog.sqlite"
    )
    assert observed["env_during_run"] == expected_env
    assert os.environ.get("DITTO_STATE_ROOT") == expected_env


def test_subprocess_executor_graceful_shutdown_waits_for_fast_job(
    tmp_path: Path,
) -> None:
    """shutdown(wait=True, timeout=...) lets a fast job finish cleanly."""
    # Wait for worker spawn first so cold Python interpreter import under xdist
    # + coverage does not eat the shutdown timeout budget.
    fast_ready = tmp_path / "fast-worker.ready"
    fast_exec = BoundedSubprocessExecutor(max_workers=1)
    fast_fut = fast_exec.submit(_sleep_worker, 0.15, str(fast_ready))
    fast_deadline = time.monotonic() + 15.0
    while not fast_ready.exists():
        assert time.monotonic() < fast_deadline, (
            "fast subprocess worker did not become ready"
        )
        time.sleep(0.01)
    fast_exec.shutdown(wait=True, timeout=5.0)
    assert fast_fut.done()
    assert fast_fut.result(timeout=1.0) == "slept"


def test_subprocess_executor_graceful_shutdown_timeout(tmp_path: Path) -> None:
    """shutdown(wait=True, timeout=...) forcibly terminates a stuck worker promptly."""
    ready_file = tmp_path / "slow-worker.ready"
    slow_exec = BoundedSubprocessExecutor(max_workers=1)
    slow_exec.submit(_sleep_worker, 10.0, str(ready_file))
    deadline = time.monotonic() + 10.0
    while not ready_file.exists():
        assert time.monotonic() < deadline, "subprocess worker did not become ready"
        time.sleep(0.01)
    t0 = time.monotonic()
    slow_exec.shutdown(wait=True, timeout=0.25)
    elapsed = time.monotonic() - t0
    assert elapsed < 3.0


def test_subprocess_executor_shutdown_handles_closed_worker() -> None:
    """A closed Process raising ValueError must not block killing hung workers."""

    class _ClosedProc:
        def is_alive(self) -> bool:
            raise ValueError("process object is closed")

        def terminate(self) -> None:
            raise ValueError("process object is closed")

        def kill(self) -> None:
            raise ValueError("process object is closed")

        def join(self, timeout: float | None = None) -> None:
            del timeout
            raise ValueError("process object is closed")

    class _HungProc:
        def __init__(self) -> None:
            self.alive = True
            self.terminated = False
            self.killed = False
            self.join_calls = 0

        def is_alive(self) -> bool:
            return self.alive

        def terminate(self) -> None:
            self.terminated = True

        def kill(self) -> None:
            self.killed = True
            self.alive = False

        def join(self, timeout: float | None = None) -> None:
            del timeout
            self.join_calls += 1

    class _FakeHangingPool:
        def __init__(self, procs: dict[int, object]) -> None:
            self._processes = procs
            self._release = False

        def shutdown(self, **_kwargs: object) -> None:
            deadline = time.monotonic() + 2.0
            while not self._release and time.monotonic() < deadline:
                if not hung.is_alive():
                    return
                time.sleep(0.01)

    hung = _HungProc()
    fake_pool = _FakeHangingPool({101: _ClosedProc(), 102: hung})
    executor = BoundedSubprocessExecutor(max_workers=2)
    executor._pool = cast(Any, fake_pool)

    executor.shutdown(wait=True, timeout=0.05)

    assert hung.terminated is True
    assert hung.killed is True
    assert hung.alive is False
    assert hung.join_calls >= 2


def test_reconcile_due_waves_defers_wave2_when_same_day_wave1_fails_or_cools_down(
    tmp_path: Path,
) -> None:
    """Transient wave1 failure must defer same-day wave2 until wave1 succeeds."""
    ref_store = ReferenceStore(tmp_path / "state")
    cat_store = LakeCatalogStore(tmp_path / "state")
    _seed_calendar(ref_store)
    probe = WaveCatchupProbe(ref_store, cat_store, state_root=tmp_path)

    clock = [datetime(2026, 6, 16, 21, 0, tzinfo=SHANGHAI_TZ)]
    dispatched: list[tuple[WaveName, date]] = []
    fail_wave1 = [True]

    def _runner(wave: WaveName, target_date: date) -> WaveExecutionOutcome:
        dispatched.append((wave, target_date))
        status = "failed" if (wave == "wave1" and fail_wave1[0]) else "success"
        now_iso = clock[0].isoformat()
        return WaveExecutionOutcome(
            wave=wave,
            target_date=target_date.isoformat(),
            status=status,
            started_at=now_iso,
            finished_at=now_iso,
            duration_ms=10.0,
            error_message="transient network error" if status == "failed" else None,
        )

    sched = EmbeddedWaveScheduler(
        state_root=tmp_path,
        catchup_probe=probe,
        wave_runner=_runner,
        clock=lambda: clock[0],
        options=SchedulerOptions(
            run_in_subprocess=False,
            max_auto_retries=2,
            retry_backoff_seconds=(120.0, 300.0),
        ),
    )

    # Pass 1 (21:00): wave1 fails -> same-day wave2 must NOT execute in this loop!
    asyncio.run(sched.reconcile_due_waves(reason="wakeup"))
    assert ("wave1", date(2026, 6, 16)) in dispatched
    assert ("wave2", date(2026, 6, 16)) not in dispatched

    # Pass 2 (21:01, wave1 still cooling down < 120s): wave2 must STILL stay deferred!
    clock[0] = datetime(2026, 6, 16, 21, 1, tzinfo=SHANGHAI_TZ)
    asyncio.run(sched.reconcile_due_waves(reason="patrol"))
    assert ("wave2", date(2026, 6, 16)) not in dispatched

    # Pass 3 (21:03, backoff elapsed & wave1 succeeds): wave2 now executes cleanly!
    fail_wave1[0] = False
    clock[0] = datetime(2026, 6, 16, 21, 3, tzinfo=SHANGHAI_TZ)
    asyncio.run(sched.reconcile_due_waves(reason="patrol"))
    assert ("wave2", date(2026, 6, 16)) in dispatched


@pytest.mark.asyncio
async def test_scheduler_defers_during_bootstrap_lock_and_heals_on_patrol(
    tmp_path: Path,
) -> None:
    """G6A: .bootstrap.lock defers scheduled waves; 1 patrol tick heals after."""
    from ditto_data.ingestion.bootstrap_lock import acquire_bootstrap_lock

    ref_store = ReferenceStore(tmp_path / "state")
    cat_store = LakeCatalogStore(tmp_path / "state")
    _seed_calendar(ref_store)
    probe = WaveCatchupProbe(ref_store, cat_store, state_root=tmp_path)

    now = datetime(2026, 6, 16, 18, 0, tzinfo=SHANGHAI_TZ)
    dispatched: list[tuple[WaveName, date]] = []

    def _runner(wave: WaveName, target_date: date) -> WaveExecutionOutcome:
        dispatched.append((wave, target_date))
        now_iso = now.isoformat()
        return WaveExecutionOutcome(
            wave=wave,
            target_date=target_date.isoformat(),
            status="success",
            started_at=now_iso,
            finished_at=now_iso,
            duration_ms=5.0,
        )

    sched = EmbeddedWaveScheduler(
        state_root=tmp_path,
        catchup_probe=probe,
        wave_runner=_runner,
        clock=lambda: now,
        options=SchedulerOptions(run_in_subprocess=False),
    )

    with acquire_bootstrap_lock(tmp_path, kind="cli_bootstrap", fetch_lanes=4):
        cron_outcome = await sched._run_scheduled_wave("wave1")
        patrol_outcomes = await sched.patrol_tick()
        snap_during = sched.snapshot()

        assert cron_outcome is None
        assert patrol_outcomes == ()
        assert dispatched == []
        assert snap_during.is_bootstrap_lock_active is True
        assert "wave1" in snap_during.waves_deferred_by_bootstrap

    # First heartbeat/patrol tick after release automatically catches up deferred waves
    healed_outcomes = await sched.patrol_tick()
    snap_after = sched.snapshot()

    assert len(healed_outcomes) >= 1
    assert ("wave1", date(2026, 6, 16)) in dispatched
    assert snap_after.is_bootstrap_lock_active is False
    assert snap_after.waves_deferred_by_bootstrap == ()


@pytest.mark.asyncio
async def test_scheduler_defers_remaining_catchup_waves_if_lock_acquired_mid_run(
    tmp_path: Path,
) -> None:
    """If .bootstrap.lock becomes active during catch-up, remaining waves defer."""
    from contextlib import ExitStack

    from ditto_data.ingestion.bootstrap_lock import acquire_bootstrap_lock

    ref_store = ReferenceStore(tmp_path / "state")
    cat_store = LakeCatalogStore(tmp_path / "state")
    _seed_calendar(ref_store)
    probe = WaveCatchupProbe(ref_store, cat_store, state_root=tmp_path)

    now = datetime(2026, 6, 16, 21, 0, tzinfo=SHANGHAI_TZ)
    dispatched: list[tuple[WaveName, date]] = []
    lock_stack = ExitStack()

    def _runner(wave: WaveName, target_date: date) -> WaveExecutionOutcome:
        dispatched.append((wave, target_date))
        if wave == "wave1" and target_date == date(2026, 6, 16):
            lock_stack.enter_context(
                acquire_bootstrap_lock(tmp_path, kind="cli_bootstrap")
            )
        now_iso = now.isoformat()
        return WaveExecutionOutcome(
            wave=wave,
            target_date=target_date.isoformat(),
            status="success",
            started_at=now_iso,
            finished_at=now_iso,
            duration_ms=5.0,
        )

    sched = EmbeddedWaveScheduler(
        state_root=tmp_path,
        catchup_probe=probe,
        wave_runner=_runner,
        clock=lambda: now,
        options=SchedulerOptions(run_in_subprocess=False),
    )

    try:
        await sched.reconcile_due_waves(reason="patrol")
        assert ("wave1", date(2026, 6, 16)) in dispatched
        assert ("wave2", date(2026, 6, 16)) not in dispatched
        assert sched.snapshot().is_bootstrap_lock_active is True
    finally:
        lock_stack.close()

    await sched.patrol_tick()
    assert ("wave2", date(2026, 6, 16)) in dispatched
    assert sched.snapshot().waves_deferred_by_bootstrap == ()


@pytest.mark.asyncio
async def test_scheduler_run_one_wave_under_lock_defers_when_bootstrap_lock_active(
    tmp_path: Path,
) -> None:
    """Inside _run_one_wave_under_lock, an active .bootstrap.lock aborts dispatch."""
    from ditto_data.ingestion.bootstrap_lock import acquire_bootstrap_lock

    ref_store = ReferenceStore(tmp_path / "state")
    cat_store = LakeCatalogStore(tmp_path / "state")
    _seed_calendar(ref_store)
    probe = WaveCatchupProbe(ref_store, cat_store, state_root=tmp_path)
    now = datetime(2026, 6, 16, 18, 0, tzinfo=SHANGHAI_TZ)
    dispatched: list[tuple[WaveName, date]] = []

    def _runner(wave: WaveName, target_date: date) -> WaveExecutionOutcome:
        dispatched.append((wave, target_date))
        now_iso = now.isoformat()
        return WaveExecutionOutcome(
            wave=wave,
            target_date=target_date.isoformat(),
            status="success",
            started_at=now_iso,
            finished_at=now_iso,
            duration_ms=5.0,
        )

    sched = EmbeddedWaveScheduler(
        state_root=tmp_path,
        catchup_probe=probe,
        wave_runner=_runner,
        clock=lambda: now,
        options=SchedulerOptions(run_in_subprocess=False),
    )
    with acquire_bootstrap_lock(tmp_path, kind="cli_bootstrap"):
        outcome = await sched._run_one_wave_under_lock(
            wave="wave1",
            target_date=date(2026, 6, 16),
            force=False,
            reason="scheduled",
        )
    assert outcome is None
    assert dispatched == []
    assert "wave1" in sched.snapshot().waves_deferred_by_bootstrap
