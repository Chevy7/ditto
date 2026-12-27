"""Unit tests for Batch A1D subprocess executor isolation & worker recycling."""

from __future__ import annotations

import os
from datetime import date, datetime
from pathlib import Path

import pytest
from ditto_apps.jobs.scheduler import (
    EmbeddedWaveScheduler,
    SchedulerOptions,
    WaveExecutionOutcome,
)
from ditto_apps.jobs.subprocess_executor import (
    DEFAULT_SUBPROCESS_MAX_TASKS_PER_CHILD,
    BoundedSubprocessExecutor,
    get_subprocess_executor,
    get_wave_subprocess_executor,
    shutdown_subprocess_executor,
)
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.ingestion.wave_catchup import (
    SHANGHAI_TZ,
    WaveCatchupProbe,
)
from ditto_data.ingestion.waves import WaveName
from ditto_data.reference.store import ReferenceStore


def test_subprocess_executor_recycles_worker_after_max_tasks_per_child() -> None:
    executor = BoundedSubprocessExecutor(max_workers=1, max_tasks_per_child=1)
    try:
        assert executor.max_tasks_per_child == 1
        # A top-level test helper makes each spawned worker import the whole
        # scheduler and its data stack just to identify the process.
        pid1 = executor.submit(os.getpid).result(timeout=15.0)
        pid2 = executor.submit(os.getpid).result(timeout=15.0)
        assert os.getpid() not in {pid1, pid2}
        assert pid1 != pid2
    finally:
        executor.shutdown(wait=True, timeout=5.0)


def test_wave_and_research_subprocess_executors_are_isolated() -> None:
    shutdown_subprocess_executor(wait=True, timeout=5.0)
    try:
        research_exec = get_subprocess_executor()
        wave_exec = get_wave_subprocess_executor()
        assert research_exec is not wave_exec
        assert wave_exec.max_workers == 1
        assert (
            research_exec.max_tasks_per_child == DEFAULT_SUBPROCESS_MAX_TASKS_PER_CHILD
        )
        assert wave_exec.max_tasks_per_child == DEFAULT_SUBPROCESS_MAX_TASKS_PER_CHILD
    finally:
        shutdown_subprocess_executor(wait=True, timeout=5.0)


@pytest.mark.asyncio
async def test_scheduler_dispatches_waves_to_dedicated_wave_executor(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    called_with: list[tuple[str, date]] = []

    class _RecordingExecutor(BoundedSubprocessExecutor):
        async def run_async(self, fn, *args, **kwargs):
            called_with.append((str(args[0]), args[1]))
            return fn(*args, **kwargs)

    ref_store = ReferenceStore(tmp_path / "state")
    cat_store = LakeCatalogStore(tmp_path / "state")
    ref_store.upsert_trading_calendar("SSE", [(date(2026, 6, 1), True)])
    probe = WaveCatchupProbe(ref_store, cat_store)

    def _runner(wave: WaveName, target_date: date) -> WaveExecutionOutcome:
        now_iso = datetime(2026, 6, 1, 17, 30, tzinfo=SHANGHAI_TZ).isoformat()
        return WaveExecutionOutcome(
            wave=wave,
            target_date=target_date.isoformat(),
            status="success",
            started_at=now_iso,
            finished_at=now_iso,
            duration_ms=1.0,
        )

    wave_exec = _RecordingExecutor(max_workers=1)
    monkeypatch.setattr(
        "ditto_apps.jobs.scheduler.get_wave_subprocess_executor",
        lambda: wave_exec,
    )

    scheduler = EmbeddedWaveScheduler(
        state_root=tmp_path,
        catchup_probe=probe,
        wave_runner=_runner,
        options=SchedulerOptions(auto_catchup=False, run_in_subprocess=True),
    )
    outcome = await scheduler.trigger_wave("wave1", target_date=date(2026, 6, 1))
    assert outcome.status == "success"
    assert called_with == [("wave1", date(2026, 6, 1))]
