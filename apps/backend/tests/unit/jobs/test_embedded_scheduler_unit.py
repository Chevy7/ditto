"""Unit & integration tests for APScheduler 3.11 EmbeddedWaveScheduler."""

from __future__ import annotations

import asyncio
import json
import os
import time
from concurrent.futures.process import BrokenProcessPool
from datetime import date, datetime
from pathlib import Path
from typing import Any

import pytest
from ditto_application.data_lake_waves import WaveName
from ditto_application.processes.ingestion.wave_catchup import (
    SHANGHAI_TZ,
    WaveCatchupProbe,
)
from ditto_apps.jobs.scheduler import (
    EmbeddedWaveScheduler,
    SchedulerOptions,
    WaveExecutionOutcome,
)
from ditto_apps.jobs.subprocess_executor import BoundedSubprocessExecutor
from ditto_data.state.control_store import (
    DQAnomalyInput,
    StateControlStore,
)
from ditto_platform.services import (
    AlertManager,
    Notification,
    NotificationLevel,
    TemplateEngine,
)


def _crash_subprocess_worker() -> int:
    os._exit(1)


def _seed_calendar(store: StateControlStore) -> None:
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
    store = StateControlStore(tmp_path / "state" / "ditto.sqlite")
    _seed_calendar(store)
    probe = WaveCatchupProbe(store)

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

        # After 22:15, wave3 runs even though wave1 already updated etf_daily
        current_time[0] = datetime(2026, 6, 12, 22, 20, tzinfo=SHANGHAI_TZ)
        late = await scheduler.patrol_tick()
        assert [o.wave for o in late] == ["wave3"]
    finally:
        scheduler.shutdown(wait=False)


@pytest.mark.asyncio
async def test_scheduler_skips_weekends_and_a_share_holidays(tmp_path: Path) -> None:
    store = StateControlStore(tmp_path / "state" / "ditto.sqlite")
    _seed_calendar(store)
    probe = WaveCatchupProbe(store)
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

    # Monday 2026-06-15 is marked holiday (is_open=False)
    current_time = [datetime(2026, 6, 15, 21, 30, tzinfo=SHANGHAI_TZ)]
    scheduler = EmbeddedWaveScheduler(
        state_root=tmp_path,
        catchup_probe=probe,
        clock=lambda: current_time[0],
        wave_runner=_runner,
        options=SchedulerOptions(auto_catchup=False, run_in_subprocess=False),
    )
    scheduler.start()
    try:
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
    store = StateControlStore(tmp_path / "state" / "ditto.sqlite")
    _seed_calendar(store)
    probe = WaveCatchupProbe(store)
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
    store = StateControlStore(tmp_path / "state" / "ditto.sqlite")
    _seed_calendar(store)
    probe = WaveCatchupProbe(store)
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
            failed_datasets=("equity_daily",),
            error_message="Tushare HTTP 503",
        )

    now = datetime(2026, 6, 12, 18, 0, tzinfo=SHANGHAI_TZ)
    scheduler = EmbeddedWaveScheduler(
        state_root=tmp_path,
        catchup_probe=probe,
        alert_manager=alert_manager,
        clock=lambda: now,
        wave_runner=_failing_runner,
        options=SchedulerOptions(auto_catchup=False, run_in_subprocess=False),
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
        store.record_dq_anomaly(
            DQAnomalyInput(
                dataset_key="equity_daily",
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
    store = StateControlStore(tmp_path / "state" / "ditto.sqlite")
    _seed_calendar(store)
    probe = WaveCatchupProbe(store)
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
        store.record_dq_anomaly(
            DQAnomalyInput(
                dataset_key="etf_daily",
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
            (tmp_path / "state" / "scheduler_state.json").read_text(encoding="utf-8")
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
            (tmp_path / "state" / "scheduler_state.json").read_text(encoding="utf-8")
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
