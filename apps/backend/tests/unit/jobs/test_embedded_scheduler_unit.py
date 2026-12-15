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
from ditto_apps.jobs.subprocess_executor import (
    BoundedSubprocessExecutor,
    shutdown_subprocess_executor,
)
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
            _mk_report(failed_datasets=("etf_daily",)),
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
    assert "etf_daily" in (ds_fail.error_message or "")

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
    state_file = tmp_path / "state" / "scheduler_state.json"
    state_file.parent.mkdir(parents=True, exist_ok=True)

    # Seed pre-existing last_alert + historical DQ anomaly before scheduler.start().
    store = StateControlStore(tmp_path / "state" / "ditto.sqlite")
    store.record_dq_anomaly(
        DQAnomalyInput(
            dataset_key="etf_daily",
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

    probe = WaveCatchupProbe(store)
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
        last_alert = scheduler.snapshot().last_alert
        assert last_alert is not None
        assert last_alert["summary"] == "prior alert"

        await asyncio.sleep(0.05)
        assert await scheduler.reconcile_due_waves(reason="test") == ()
        assert await scheduler._run_scheduled_wave("wave1") is None

        _seed_calendar(store)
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
            store.record_dq_anomaly(
                DQAnomalyInput(
                    dataset_key="etf_daily",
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

    store = StateControlStore(tmp_path / "state" / "ditto.sqlite")
    probe = WaveCatchupProbe(store)
    fake_outcome = WaveExecutionOutcome(
        wave="wave1",
        target_date="2026-06-12",
        status="success",
        started_at="2026-06-12T16:00:00+08:00",
        finished_at="2026-06-12T16:00:01+08:00",
        duration_ms=1.0,
    )
    monkeypatch.setattr(
        sched_mod, "execute_wave_in_subprocess", lambda *_a: fake_outcome
    )
    s_thread = EmbeddedWaveScheduler(
        state_root=tmp_path,
        catchup_probe=probe,
        options=SchedulerOptions(run_in_subprocess=False),
    )
    res_thread = await s_thread._dispatch_wave_execution("wave1", date(2026, 6, 12))
    assert res_thread.status == "success"

    class _FakeExec:
        async def run_async(self, fn: Any, *args: Any) -> Any:
            return fn(*args)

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

        # submit() done callback on cancelled & BrokenProcessPool future.
        fut_broken = executor.submit(_crash_subprocess_worker)
        with pytest.raises(BrokenProcessPool):
            fut_broken.result(timeout=15)
    finally:
        executor.shutdown(wait=True)

    # Process-wide singleton get + shutdown.
    shared = se_mod.get_subprocess_executor()
    assert shared is se_mod.get_subprocess_executor()
    se_mod.shutdown_subprocess_executor(wait=True)


def test_wave_catchup_probe_backup_receipt_and_failure_edges(
    tmp_path: Path,
) -> None:
    """Cover WaveCatchupProbe unseeded calendar, backup receipt parsing & DQ wrapper."""
    from ditto_data.state.control_store import (
        IngestionRunInput,
        LakeCommitRecord,
    )

    store = StateControlStore(tmp_path / "state" / "ditto.sqlite")
    probe_no_root = WaveCatchupProbe(store)
    assert probe_no_root.is_trading_day(date(2026, 6, 12)) is None
    assert probe_no_root._backup_receipt_ok_for_date(date(2026, 6, 12)) is True
    unseeded_plan = probe_no_root.plan_catchup(
        datetime(2026, 6, 12, 23, 0, tzinfo=SHANGHAI_TZ)
    )
    assert unseeded_plan.calendar_seeded is False

    probe = WaveCatchupProbe(store, state_root=tmp_path)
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
    from ditto_application.data_lake_waves import WAVE_DEFINITIONS

    for ds in WAVE_DEFINITIONS["wave4"].datasets:
        store.commit_lake_write(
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
        store.record_ingestion_run(
            IngestionRunInput(
                run_id=f"other-{ds}",
                wave="wave1",
                dataset_key=ds,
                target_date=date(2026, 6, 11),
                status="failed",
                rows_written=0,
            )
        )
        store.record_ingestion_run(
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
        store.record_ingestion_run(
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
    store.record_dq_anomaly(
        DQAnomalyInput(
            dataset_key="etf_daily",
            trade_date=date(2026, 6, 12),
            severity="L3_DEGRADE_WITH_BADGE",
            rule_code="MINOR",
            reason="Low severity",
            disposition="open",
        )
    )
    store.record_dq_anomaly(
        DQAnomalyInput(
            dataset_key="etf_daily",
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

    from ditto_apps.api.routes.system_v2 import action_trigger_wave
    from ditto_apps.models.system_v2 import TriggerWaveActionRequest

    class _FakeDishkaContainer:
        def __init__(self, actions_obj: object) -> None:
            self._actions = actions_obj

        async def get(self, *_args: object, **_kw: object) -> object:
            return self._actions

    store = StateControlStore(tmp_path / "state" / "ditto.sqlite")
    probe = WaveCatchupProbe(store)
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
        ("success", ("etf_daily",), "failed", False),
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
