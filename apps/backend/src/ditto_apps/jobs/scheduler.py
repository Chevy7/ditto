"""
Embedded APScheduler 3.11 wave scheduler with sleep-wakeup catch-up & alerts.

Runs purely in-memory inside the single-process FastAPI lifespan (zero extra
scheduler database, zero SQLAlchemy/Alembic). Heavy wave ingestion is executed
in the bounded ``spawn`` subprocess pool so ``/readyz`` and HTTP requests stay
non-blocking.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Final, Literal
from zoneinfo import ZoneInfo

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger
from ditto_application.exceptions import IntradayQuotesUnavailableError
from ditto_application.processes.alerts import (
    AlertDispatchOutcome,
    SchedulerAlertEvaluators,
    TieredAlertService,
)
from ditto_application.processes.ingestion.wave_facade import (
    WaveCatchupProbePort,
    WaveSchedulerFacade,
    get_daily_wave_schedule,
    get_prior_day_lookback_days,
    get_wave_label,
    get_weekly_schedule_hour,
    is_bootstrap_lock_active_for_state_root,
    is_wave1_failure_blocking_wave2,
)
from ditto_application.processes.ingestion.wave_facade import (
    WaveKind as WaveName,
)
from ditto_platform.foundation import (
    FileLockManager,
    configure_worker_logging,
    current_request_id,
    get_environment,
    logger,
)
from ditto_platform.services import AlertManager, NotificationLevel

from ditto_apps.config.runtime import override_state_root
from ditto_apps.jobs.subprocess_executor import (
    BoundedSubprocessExecutor,
    get_wave_subprocess_executor,
)
from ditto_apps.registry.container import make_app_container

__all__ = [
    "AlertDispatchReceipt",
    "EmbeddedWaveScheduler",
    "SchedulerOptions",
    "SchedulerRuntimeSnapshot",
    "WaveExecutionOutcome",
    "execute_wave_in_subprocess",
]

DEFAULT_WAKEUP_INTERVAL_SECONDS: Final[int] = 60
DEFAULT_DISK_PATROL_INTERVAL_MINUTES: Final[int] = 30
DEFAULT_DISK_MIN_FREE_BYTES: Final[int] = 2 * 1024 * 1024 * 1024  # 2 GiB
DEFAULT_HEARTBEAT_MAX_AGE_SECONDS: Final[int] = 180
DEFAULT_MAX_AUTO_RETRIES: Final[int] = 3
DEFAULT_RETRY_BACKOFF_SECONDS: Final[tuple[float, ...]] = (300.0, 900.0, 1800.0)


_CLOCK_DRIFT_WAKEUP_SECONDS: Final[float] = 60.0
_MAX_ALERT_DQ_ITEMS: Final[int] = 5
_SHANGHAI_TZ: Final[ZoneInfo] = ZoneInfo("Asia/Shanghai")
_STATE_RETENTION_DAYS: Final[int] = get_prior_day_lookback_days()


@dataclass(frozen=True, slots=True)
class SchedulerOptions:
    """Optional timing, isolation, and alert wiring for ``EmbeddedWaveScheduler``."""

    auto_catchup: bool = True
    wakeup_interval_seconds: float = DEFAULT_WAKEUP_INTERVAL_SECONDS
    heartbeat_max_age_seconds: float = DEFAULT_HEARTBEAT_MAX_AGE_SECONDS
    run_in_subprocess: bool = True
    max_auto_retries: int = DEFAULT_MAX_AUTO_RETRIES
    retry_backoff_seconds: tuple[float, ...] = DEFAULT_RETRY_BACKOFF_SECONDS
    alert_service: TieredAlertService | None = None
    alert_evaluators: SchedulerAlertEvaluators | None = None


_ALL_SCHEDULED_WAVES: Final[tuple[WaveName, ...]] = (
    "wave4",
    "wave1",
    "wave2",
    "wave3",
    "weekly",
    "monthly",
)


@dataclass(frozen=True, slots=True)
class WaveExecutionOutcome:
    """Picklable execution receipt returned from a wave run."""

    wave: WaveName
    target_date: str
    status: Literal["success", "degraded", "failed", "skipped"]
    started_at: str
    finished_at: str
    duration_ms: float
    failed_datasets: tuple[str, ...] = ()
    skipped_datasets: tuple[str, ...] = ()
    triggered_downstream_signal: bool = False
    backup_created: bool = False
    backup_path: str | None = None
    backup_status: str | None = None
    backup_error: str | None = None
    error_message: str | None = None


@dataclass(frozen=True, slots=True)
class AlertDispatchReceipt:
    """Structured receipt for one operational failure notification."""

    category: str
    summary: str
    wave: str | None
    target_date: str | None
    channels: dict[str, bool]
    sent_at: str

    def to_dict(self) -> dict[str, object]:
        """Convert receipt to a JSON-serializable dictionary."""
        return {
            "category": self.category,
            "summary": self.summary,
            "wave": self.wave,
            "target_date": self.target_date,
            "channels": dict(self.channels),
            "sent_at": self.sent_at,
        }


@dataclass(frozen=True, slots=True)
class SchedulerRuntimeSnapshot:
    """Live scheduler state surfaced to ``/readyz``, ``/healthz``, and ``/system``."""

    running: bool
    alive: bool
    timezone: str
    heartbeat_at: str | None
    started_at: str | None
    active_wave: str | None
    last_catchup_at: str | None
    last_catchup_waves: tuple[str, ...]
    last_wakeup_jump_seconds: float | None
    next_run_by_wave: dict[str, str | None]
    last_alert: dict[str, object] | None
    is_bootstrap_lock_active: bool = False
    waves_deferred_by_bootstrap: tuple[str, ...] = ()


def _new_wave_run_id(wave: WaveName, target_date_iso: str) -> str:
    return f"wave-{wave}-{target_date_iso}-{uuid.uuid4().hex[:8]}"


def execute_wave_in_subprocess(
    wave: WaveName,
    target_date_iso: str,
    state_root: str,
    *,
    run_id: str | None = None,
    request_id: str | None = None,
    in_subprocess: bool = True,
) -> WaveExecutionOutcome:
    """Execute one Data Layer v2 wave inside an isolated ``spawn`` child process."""
    target_day = date.fromisoformat(target_date_iso)
    started_at = datetime.now(_SHANGHAI_TZ).isoformat()
    started_mono = time.monotonic()
    resolved_run_id = run_id or _new_wave_run_id(wave, target_date_iso)
    state_path = Path(state_root)
    if in_subprocess:
        configure_worker_logging(state_path / "logs", environment=get_environment())

    ctx_fields: dict[str, object] = {
        "entrypoint": "subprocess" if in_subprocess else "in_process",
        "run_id": resolved_run_id,
        "worker_pid": os.getpid(),
    }
    if request_id is not None:
        ctx_fields["request_id"] = request_id

    locks = FileLockManager(state_path / "runtime")
    try:
        with logger.contextualize(**ctx_fields):
            logger.info(
                "Wave subprocess execution started",
                event="wave_subprocess_started",
                wave=wave,
                target_date=target_date_iso,
            )
            try:
                with (
                    override_state_root(state_root),
                    locks.acquire(f"wave_{wave}", timeout=10.0),
                ):
                    container = make_app_container()
                    try:
                        wave_scheduler = container.get(WaveSchedulerFacade)
                        report = wave_scheduler.run_wave(wave, target_date=target_day)
                        backup_status = getattr(report, "backup_status", None)
                        backup_error = getattr(report, "backup_error", None)
                        if report.failed_datasets:
                            status: Literal[
                                "success", "degraded", "failed", "skipped"
                            ] = "failed"
                            error_message = (
                                f"Failed datasets: {', '.join(report.failed_datasets)}"
                            )
                        elif backup_status == "failed" or backup_error:
                            status = "failed"
                            error_message = backup_error or "Wave backup failed"
                        elif any(item.status == "degraded" for item in report.outcomes):
                            status = "degraded"
                            error_message = None
                        else:
                            status = "success"
                            error_message = None

                        outcome = WaveExecutionOutcome(
                            wave=wave,
                            target_date=target_date_iso,
                            status=status,
                            started_at=report.started_at,
                            finished_at=report.finished_at,
                            duration_ms=report.duration_ms,
                            failed_datasets=report.failed_datasets,
                            skipped_datasets=report.skipped_datasets,
                            triggered_downstream_signal=report.triggered_downstream_signal,
                            backup_created=report.backup_created,
                            backup_path=report.backup_path,
                            backup_status=backup_status,
                            backup_error=backup_error,
                            error_message=error_message,
                        )
                        logger.info(
                            "Wave subprocess execution completed",
                            event="wave_subprocess_completed",
                            wave=wave,
                            target_date=target_date_iso,
                            status=outcome.status,
                            duration_ms=round(outcome.duration_ms, 2),
                        )
                        return outcome
                    finally:
                        container.close()
            except Exception as exc:
                elapsed_ms = (time.monotonic() - started_mono) * 1000.0
                logger.exception(
                    "Wave subprocess execution failed",
                    event="wave_subprocess_failed",
                    wave=wave,
                    target_date=target_date_iso,
                    duration_ms=round(elapsed_ms, 2),
                    error_type=type(exc).__name__,
                )
                return WaveExecutionOutcome(
                    wave=wave,
                    target_date=target_date_iso,
                    status="failed",
                    started_at=started_at,
                    finished_at=datetime.now(_SHANGHAI_TZ).isoformat(),
                    duration_ms=elapsed_ms,
                    error_message=f"{type(exc).__name__}: {exc}",
                )
    finally:
        if in_subprocess:
            logger.complete()


class _SchedulerStateFile:
    """Tiny JSON file recording wave completion/failure & DQ alert cursor."""

    def __init__(self, path: Path) -> None:
        self._path = path

    def load(self) -> dict[str, Any]:
        empty = {
            "completed_waves": {},
            "failed_waves": {},
            "retry_waves": {},
            "last_dq_anomaly_id": 0,
            "last_alert": None,
        }
        if not self._path.is_file():
            return empty
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return empty
        if not isinstance(raw, dict):
            return empty
        return {
            "completed_waves": dict(raw.get("completed_waves") or {}),
            "failed_waves": dict(raw.get("failed_waves") or {}),
            "retry_waves": dict(raw.get("retry_waves") or {}),
            "last_dq_anomaly_id": int(raw.get("last_dq_anomaly_id") or 0),
            "last_alert": raw.get("last_alert"),
        }

    def save(self, state: dict[str, Any], *, today: date) -> None:
        cutoff = (today - timedelta(days=_STATE_RETENTION_DAYS)).isoformat()
        payload = {
            "completed_waves": _prune_by_date_key(
                state.get("completed_waves"), cutoff=cutoff
            ),
            "failed_waves": _prune_by_date_key(
                state.get("failed_waves"), cutoff=cutoff
            ),
            "retry_waves": _prune_by_date_key(state.get("retry_waves"), cutoff=cutoff),
            "last_dq_anomaly_id": int(state.get("last_dq_anomaly_id") or 0),
            "last_alert": state.get("last_alert"),
        }
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_name(
            f".{self._path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp"
        )
        try:
            tmp.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True),
                encoding="utf-8",
            )
            tmp.replace(self._path)
        finally:
            tmp.unlink(missing_ok=True)


def _prune_by_date_key(entries: object, *, cutoff: str) -> dict[str, Any]:
    if not isinstance(entries, dict):
        return {}
    return {
        k: v
        for k, v in entries.items()
        if isinstance(k, str) and k.split("::", 1)[-1] >= cutoff
    }


def _wave_key(wave: str, target_date_iso: str) -> str:
    return f"{wave}::{target_date_iso}"


def _collect_blocked_wave2_dates(
    persisted: dict[str, Any],
    blocked_keys: frozenset[tuple[str, str]],
) -> set[str]:
    """Collect target dates where a core wave1 failure still blocks wave2."""
    blocked_dates: set[str] = set()
    for bucket in (
        persisted.get("failed_waves"),
        persisted.get("retry_waves"),
    ):
        if not isinstance(bucket, dict):
            continue
        for state_key, entry in bucket.items():
            if not isinstance(state_key, str) or "::" not in state_key:
                continue
            wave_name, target_iso = state_key.split("::", 1)
            if wave_name != "wave1" or (wave_name, target_iso) not in blocked_keys:
                continue
            failed_ds = (
                entry.get("failed_datasets") if isinstance(entry, dict) else None
            )
            if is_wave1_failure_blocking_wave2(failed_ds):
                blocked_dates.add(target_iso)
    return blocked_dates


class EmbeddedWaveScheduler:
    """In-process APScheduler 3.11 coordinator for Ditto's 4 daily waves."""

    def __init__(
        self,
        *,
        state_root: Path,
        catchup_probe: WaveCatchupProbePort,
        alert_manager: AlertManager | None = None,
        clock: Callable[[], datetime] | None = None,
        subprocess_executor: BoundedSubprocessExecutor | None = None,
        wave_runner: Callable[[WaveName, date], WaveExecutionOutcome] | None = None,
        options: SchedulerOptions | None = None,
    ) -> None:
        cfg = options or SchedulerOptions()
        self._state_root = state_root.expanduser().resolve(strict=False)
        self._probe = catchup_probe
        self._alert_manager = alert_manager
        self._alert_service = cfg.alert_service
        evaluators = cfg.alert_evaluators or SchedulerAlertEvaluators()
        self._wave2_summary_evaluator = evaluators.wave2_summary
        self._preopen_auction_evaluator = evaluators.preopen_auction
        self._corporate_events_evaluator = evaluators.corporate_events_3d
        self._intraday_stop_evaluator = evaluators.intraday_stop_breaches
        self._watchlist_breakout_evaluator = evaluators.watchlist_breakouts
        self._clock = clock or (lambda: datetime.now(_SHANGHAI_TZ))
        self._executor = subprocess_executor
        self._wave_runner = wave_runner
        self._auto_catchup = cfg.auto_catchup
        self._wakeup_interval_seconds = max(0.05, float(cfg.wakeup_interval_seconds))
        self._heartbeat_max_age_seconds = max(0.2, float(cfg.heartbeat_max_age_seconds))
        self._run_in_subprocess = cfg.run_in_subprocess
        self._max_auto_retries = max(0, int(cfg.max_auto_retries))
        self._retry_backoff_seconds = (
            tuple(max(0.0, float(v)) for v in cfg.retry_backoff_seconds)
            if cfg.retry_backoff_seconds
            else DEFAULT_RETRY_BACKOFF_SECONDS
        )

        self._state_file = _SchedulerStateFile(
            self._state_root / "runtime" / "scheduler_state.json"
        )
        self._state_lock = threading.Lock()
        self._run_lock = asyncio.Lock()
        self._scheduler: AsyncIOScheduler | None = None
        self._background_tasks: set[asyncio.Task[Any]] = set()

        self._started_at: str | None = None
        self._heartbeat_at: str | None = None
        self._heartbeat_mono: float | None = None
        self._last_tick_wall: datetime | None = None
        self._last_tick_mono: float | None = None
        self._last_wakeup_jump_seconds: float | None = None
        self._active_wave: str | None = None
        self._last_catchup_at: str | None = None
        self._last_catchup_waves: tuple[str, ...] = ()
        self._last_alert: dict[str, object] | None = None
        self._waves_deferred_by_bootstrap: list[str] = []
        self._bootstrap_deferred_pending: bool = False

    def _now(self) -> datetime:
        current = self._clock()
        if current.tzinfo is None:
            return current.replace(tzinfo=_SHANGHAI_TZ)
        return current.astimezone(_SHANGHAI_TZ)

    def _touch_heartbeat(self, now: datetime | None = None) -> None:
        ts = now or self._now()
        self._heartbeat_at = ts.isoformat()
        self._heartbeat_mono = time.monotonic()

    def _heartbeat_tick(self) -> None:
        """Lightweight non-blocking liveness tick independent of wave execution."""
        self._touch_heartbeat()

    def _load_state(self) -> dict[str, Any]:
        with self._state_lock:
            return self._state_file.load()

    def _mutate_state(
        self,
        mutator: Callable[[dict[str, Any]], None],
    ) -> dict[str, Any]:
        """Atomically load, mutate, and persist state anchored to current date."""
        anchor_today = self._now().date()
        with self._state_lock:
            state = self._state_file.load()
            mutator(state)
            self._state_file.save(state, today=anchor_today)
            return state

    def start(self) -> None:
        """Start the in-memory ``AsyncIOScheduler`` and register all wave jobs."""
        if self._scheduler is not None and self._scheduler.running:
            return

        now = self._now()
        self._started_at = now.isoformat()
        self._touch_heartbeat(now)
        self._last_tick_wall = now
        self._last_tick_mono = time.monotonic()

        persisted = self._load_state()
        if isinstance(persisted.get("last_alert"), dict):
            self._last_alert = dict(persisted["last_alert"])
        if int(persisted.get("last_dq_anomaly_id") or 0) == 0:
            # Initialize cursor to current highest anomaly so startup does not
            # replay historical anomalies that predate this process.
            try:
                latest_id = self._probe.latest_anomaly_id()
            except Exception:
                latest_id = 0
            if latest_id > 0:

                def _seed_cursor(st: dict[str, Any]) -> None:
                    if int(st.get("last_dq_anomaly_id") or 0) == 0:
                        st["last_dq_anomaly_id"] = latest_id

                self._mutate_state(_seed_cursor)

        scheduler = AsyncIOScheduler(
            timezone=_SHANGHAI_TZ,
            job_defaults={
                "coalesce": True,
                "max_instances": 1,
                "misfire_grace_time": 3600,
            },
        )
        for wave, hour, minute in get_daily_wave_schedule():
            scheduler.add_job(
                self._run_scheduled_wave,
                trigger=CronTrigger(
                    day_of_week="mon-fri",
                    hour=hour,
                    minute=minute,
                    timezone=_SHANGHAI_TZ,
                ),
                id=f"ditto_{wave}",
                name=get_wave_label(wave),
                args=[wave],
                replace_existing=True,
            )

        scheduler.add_job(
            self._run_scheduled_wave,
            trigger=CronTrigger(
                day_of_week="sat",
                hour=get_weekly_schedule_hour(),
                minute=0,
                timezone=_SHANGHAI_TZ,
            ),
            id="ditto_weekly",
            name=get_wave_label("weekly"),
            args=["weekly"],
            replace_existing=True,
        )
        scheduler.add_job(
            self._run_scheduled_wave,
            trigger=CronTrigger(
                day="1-7",
                day_of_week="sat",
                hour=4,
                minute=0,
                timezone=_SHANGHAI_TZ,
            ),
            id="ditto_monthly",
            name=get_wave_label("monthly"),
            args=["monthly"],
            replace_existing=True,
        )
        heartbeat_interval = min(
            30.0,
            self._wakeup_interval_seconds,
            max(0.05, self._heartbeat_max_age_seconds / 3.0),
        )
        scheduler.add_job(
            self._heartbeat_tick,
            trigger=IntervalTrigger(
                seconds=heartbeat_interval,
                timezone=_SHANGHAI_TZ,
            ),
            id="ditto_scheduler_heartbeat",
            name="Embedded scheduler liveness heartbeat",
            replace_existing=True,
        )
        scheduler.add_job(
            self.patrol_tick,
            trigger=IntervalTrigger(
                seconds=self._wakeup_interval_seconds,
                timezone=_SHANGHAI_TZ,
            ),
            id="ditto_wakeup_patrol",
            name="Sleep-wakeup watermark catch-up patrol",
            replace_existing=True,
        )
        scheduler.add_job(
            self.run_preopen_auction_check,
            trigger=CronTrigger(
                day_of_week="mon-fri",
                hour=9,
                minute=24,
                timezone=_SHANGHAI_TZ,
            ),
            id="ditto_preopen_auction_check",
            name="Pre-open 09:24 auction anomaly check",
            replace_existing=True,
        )
        scheduler.add_job(
            self.run_upcoming_corporate_events_check,
            trigger=CronTrigger(
                day_of_week="mon-fri",
                hour=8,
                minute=55,
                timezone=_SHANGHAI_TZ,
            ),
            id="ditto_corporate_events_3d_check",
            name="Upcoming 3-trading-day corporate events check",
            replace_existing=True,
        )
        scheduler.add_job(
            self._run_scheduled_intraday_alert_check,
            trigger=IntervalTrigger(
                minutes=5,
                timezone=_SHANGHAI_TZ,
            ),
            id="ditto_intraday_alert_check",
            name="Intraday 1R stop-loss & watchlist breakout check (09:30-15:00 CST)",
            coalesce=True,
            max_instances=1,
            misfire_grace_time=120,
            replace_existing=True,
        )
        scheduler.add_job(
            self.run_disk_space_patrol,
            trigger=IntervalTrigger(
                minutes=DEFAULT_DISK_PATROL_INTERVAL_MINUTES,
                timezone=_SHANGHAI_TZ,
            ),
            id="ditto_disk_space_patrol",
            name="Workstation free-disk-space <2 GiB circuit-breaker patrol",
            coalesce=True,
            max_instances=1,
            misfire_grace_time=300,
            replace_existing=True,
        )

        scheduler.start()
        self._scheduler = scheduler
        logger.info(
            "Embedded APScheduler started",
            event="scheduler_started",
            timezone=str(_SHANGHAI_TZ),
            auto_catchup=self._auto_catchup,
            wakeup_interval_seconds=self._wakeup_interval_seconds,
        )

        if self._auto_catchup:
            task = asyncio.get_running_loop().create_task(
                self.reconcile_due_waves(reason="startup"),
                name="ditto-scheduler-startup-catchup",
            )
            self._background_tasks.add(task)
            task.add_done_callback(self._background_tasks.discard)

    def shutdown(self, *, wait: bool = False) -> None:
        """Stop APScheduler and cancel pending background catch-up tasks."""
        for task in list(self._background_tasks):
            task.cancel()
        self._background_tasks.clear()
        if self._scheduler is not None:
            if self._scheduler.running:
                self._scheduler.shutdown(wait=wait)
            self._scheduler = None
            logger.info("Embedded APScheduler stopped", event="scheduler_stopped")

    def is_alive(self) -> bool:
        """Return whether APScheduler is running with a fresh heartbeat."""
        if self._scheduler is None or not self._scheduler.running:
            return False
        if self._heartbeat_mono is None:
            return False
        return (time.monotonic() - self._heartbeat_mono) <= (
            self._heartbeat_max_age_seconds
        )

    def snapshot(self) -> SchedulerRuntimeSnapshot:
        """Return structured runtime state for probes and ``/system`` UI."""
        running = bool(self._scheduler is not None and self._scheduler.running)
        next_run_by_wave: dict[str, str | None] = {}
        for wave in _ALL_SCHEDULED_WAVES:
            next_iso: str | None = None
            if self._scheduler is not None:
                job = self._scheduler.get_job(f"ditto_{wave}")
                if job is not None and job.next_run_time is not None:
                    next_iso = job.next_run_time.astimezone(_SHANGHAI_TZ).isoformat()
            next_run_by_wave[wave] = next_iso

        return SchedulerRuntimeSnapshot(
            running=running,
            alive=self.is_alive(),
            timezone=str(_SHANGHAI_TZ),
            heartbeat_at=self._heartbeat_at,
            started_at=self._started_at,
            active_wave=self._active_wave,
            last_catchup_at=self._last_catchup_at,
            last_catchup_waves=self._last_catchup_waves,
            last_wakeup_jump_seconds=self._last_wakeup_jump_seconds,
            next_run_by_wave=next_run_by_wave,
            last_alert=dict(self._last_alert) if self._last_alert else None,
            is_bootstrap_lock_active=is_bootstrap_lock_active_for_state_root(
                self._state_root
            ),
            waves_deferred_by_bootstrap=tuple(self._waves_deferred_by_bootstrap),
        )

    async def patrol_tick(self) -> tuple[WaveExecutionOutcome, ...]:
        """Periodic heartbeat + sleep-wakeup clock-jump detection + catch-up."""
        now = self._now()
        now_mono = time.monotonic()
        self._touch_heartbeat(now)

        if self._last_tick_wall is not None and self._last_tick_mono is not None:
            wall_delta = (now - self._last_tick_wall).total_seconds()
            mono_delta = max(0.0, now_mono - self._last_tick_mono)
            jump_threshold = max(self._wakeup_interval_seconds * 2, 120)
            if (
                wall_delta > jump_threshold
                or (wall_delta - mono_delta) > _CLOCK_DRIFT_WAKEUP_SECONDS
            ):
                self._last_wakeup_jump_seconds = round(wall_delta, 1)
                logger.info(
                    "Detected clock jump / workstation wake-up",
                    event="scheduler_wakeup_detected",
                    wall_delta_seconds=self._last_wakeup_jump_seconds,
                )

        self._last_tick_wall = now
        self._last_tick_mono = now_mono

        await self._check_and_alert_severe_dq(today=now.date(), wave=None)
        if self._run_lock.locked():
            return ()
        reason = (
            "bootstrap_release_catchup"
            if self._bootstrap_deferred_pending
            else "patrol"
        )
        return await self.reconcile_due_waves(reason=reason)

    def _record_bootstrap_deferral(self, wave: str) -> None:
        self._bootstrap_deferred_pending = True
        if wave not in self._waves_deferred_by_bootstrap:
            self._waves_deferred_by_bootstrap.append(wave)

    async def _run_scheduled_wave(self, wave: WaveName) -> WaveExecutionOutcome | None:
        now = self._now()
        self._touch_heartbeat(now)
        today = now.date()

        if await asyncio.to_thread(
            is_bootstrap_lock_active_for_state_root, self._state_root
        ):
            self._record_bootstrap_deferral(wave)
            logger.info(
                "Deferring scheduled wave while .bootstrap.lock is active",
                event="scheduler_wave_deferred_by_bootstrap",
                wave=wave,
                target_date=today.isoformat(),
                status="deferred_by_bootstrap",
            )
            return None

        if wave in {"wave4", "wave1", "wave2", "wave3"}:
            is_trading = await asyncio.to_thread(self._probe.is_trading_day, today)
            if is_trading is None:
                logger.warning(
                    "Skipping scheduled wave because trading_calendar is unseeded",
                    event="scheduler_calendar_unseeded",
                    wave=wave,
                    target_date=today.isoformat(),
                )
                return None
            if not is_trading:
                logger.info(
                    "Skipping scheduled wave on non-trading day",
                    event="scheduler_non_trading_day_skip",
                    wave=wave,
                    target_date=today.isoformat(),
                )
                return None

        return await self._execute_wave_locked(
            wave=wave,
            target_date=today,
            force=False,
            reason="cron",
        )

    async def reconcile_due_waves(
        self,
        *,
        reason: str = "catchup",
    ) -> tuple[WaveExecutionOutcome, ...]:
        """Catch up any due-and-incomplete daily waves in chronological order."""
        now = self._now()
        self._touch_heartbeat(now)
        today = now.date()

        async with self._run_lock:
            if await asyncio.to_thread(
                is_bootstrap_lock_active_for_state_root, self._state_root
            ):
                self._bootstrap_deferred_pending = True
                logger.info(
                    "Deferring catch-up patrol while .bootstrap.lock is active",
                    event="scheduler_catchup_deferred_by_bootstrap",
                    target_date=today.isoformat(),
                    reason=reason,
                    status="deferred_by_bootstrap",
                )
                return ()
            persisted = self._load_state()
            completed_keys = _parse_state_keys(persisted["completed_waves"])
            failed_keys = _parse_state_keys(persisted["failed_waves"])
            cooling_down_keys, retryable_keys = _partition_retry_keys(
                persisted.get("retry_waves"),
                now=now,
            )
            plan = await asyncio.to_thread(
                self._probe.plan_catchup,
                now,
                persisted_completed_waves=completed_keys,
                skip_failed_waves=failed_keys | cooling_down_keys,
                retryable_waves=retryable_keys,
                max_lookback_days=_STATE_RETENTION_DAYS,
            )
            if not plan.calendar_seeded:
                logger.debug(
                    "Catch-up skipped: trading_calendar is unseeded",
                    event="scheduler_catchup_unseeded",
                    target_date=today.isoformat(),
                    reason=reason,
                )
                return ()
            work_items = (
                plan.catchup_items
                if plan.catchup_items
                else tuple((wave, plan.target_date) for wave in plan.missing_waves)
            )
            if not work_items:
                if not plan.is_trading_day:
                    logger.debug(
                        "Catch-up skipped on non-trading day",
                        event="scheduler_catchup_non_trading",
                        target_date=today.isoformat(),
                        reason=reason,
                    )
                self._bootstrap_deferred_pending = False
                self._waves_deferred_by_bootstrap.clear()
                return ()

            (
                outcomes,
                caught_up,
                deferred_mid_run,
            ) = await self._execute_catchup_work_items(
                work_items=work_items,
                blocked_wave2_dates=_collect_blocked_wave2_dates(
                    persisted, failed_keys | cooling_down_keys
                ),
                reason=reason,
            )
            if caught_up:
                self._last_catchup_at = self._now().isoformat()
                self._last_catchup_waves = tuple(caught_up)
            if not deferred_mid_run:
                self._bootstrap_deferred_pending = False
                self._waves_deferred_by_bootstrap.clear()
            return tuple(outcomes)

    async def _execute_catchup_work_items(
        self,
        *,
        work_items: tuple[tuple[WaveName, date], ...],
        blocked_wave2_dates: set[str],
        reason: str,
    ) -> tuple[list[WaveExecutionOutcome], list[str], bool]:
        outcomes: list[WaveExecutionOutcome] = []
        caught_up: list[str] = []
        for wave, item_date in work_items:
            if await asyncio.to_thread(
                is_bootstrap_lock_active_for_state_root, self._state_root
            ):
                self._record_bootstrap_deferral(wave)
                logger.info(
                    "Deferring remaining catch-up waves: .bootstrap.lock became active",
                    event="scheduler_catchup_deferred_by_bootstrap",
                    wave=wave,
                    target_date=item_date.isoformat(),
                    reason=reason,
                    status="deferred_by_bootstrap",
                )
                return outcomes, caught_up, True
            item_iso = item_date.isoformat()
            if wave == "wave2" and item_iso in blocked_wave2_dates:
                logger.warning(
                    "Deferring dependent catch-up wave because upstream wave1 "
                    "failed on core datasets for target date",
                    event="scheduler_catchup_dependent_wave_deferred",
                    wave=wave,
                    target_date=item_iso,
                    reason=reason,
                )
                continue
            outcome = await self._run_one_wave_under_lock(
                wave=wave,
                target_date=item_date,
                force=False,
                reason=reason,
            )
            if outcome is not None:
                outcomes.append(outcome)
                caught_up.append(wave)
                if wave == "wave1":
                    if outcome.status == "failed" and is_wave1_failure_blocking_wave2(
                        outcome.failed_datasets
                    ):
                        blocked_wave2_dates.add(item_iso)
                    else:
                        blocked_wave2_dates.discard(item_iso)
        return outcomes, caught_up, False

    async def trigger_wave(
        self,
        wave: WaveName,
        *,
        target_date: date | None = None,
        request_id: str | None = None,
    ) -> WaveExecutionOutcome:
        """Manually execute one wave on demand (bypasses trading-day/skip gates)."""
        resolved_date = target_date or self._now().date()
        outcome = await self._execute_wave_locked(
            wave=wave,
            target_date=resolved_date,
            force=True,
            reason="manual",
            request_id=request_id,
        )
        if outcome is None:  # pragma: no cover - force=True never skips
            msg = f"Manual trigger unexpectedly returned no outcome for {wave}"
            raise RuntimeError(msg)
        return outcome

    async def _execute_wave_locked(
        self,
        *,
        wave: WaveName,
        target_date: date,
        force: bool,
        reason: str,
        request_id: str | None = None,
    ) -> WaveExecutionOutcome | None:
        async with self._run_lock:
            return await self._run_one_wave_under_lock(
                wave=wave,
                target_date=target_date,
                force=force,
                reason=reason,
                request_id=request_id,
            )

    async def _run_one_wave_under_lock(
        self,
        *,
        wave: WaveName,
        target_date: date,
        force: bool,
        reason: str,
        request_id: str | None = None,
    ) -> WaveExecutionOutcome | None:
        target_iso = target_date.isoformat()
        state = self._load_state()
        key = _wave_key(wave, target_iso)

        if not force:
            if await asyncio.to_thread(
                is_bootstrap_lock_active_for_state_root, self._state_root
            ):
                self._record_bootstrap_deferral(wave)
                logger.info(
                    "Deferring wave inside run lock while .bootstrap.lock is active",
                    event="scheduler_wave_deferred_by_bootstrap",
                    wave=wave,
                    target_date=target_iso,
                    reason=reason,
                    status="deferred_by_bootstrap",
                )
                return None
            already_complete = await asyncio.to_thread(
                self._probe.is_wave_complete,
                wave,
                target_date,
                persisted_completed=key in state["completed_waves"],
                require_exact_watermark=target_date < self._now().date(),
            )
            if already_complete:
                return None

        self._active_wave = wave
        logger.info(
            "Dispatching Data Layer v2 wave",
            event="scheduler_wave_dispatch",
            wave=wave,
            target_date=target_iso,
            reason=reason,
        )
        started_at = self._now().isoformat()
        started_mono = time.monotonic()
        try:
            outcome = await self._dispatch_wave_execution(
                wave, target_date, request_id=request_id
            )
        except Exception as exc:
            outcome = WaveExecutionOutcome(
                wave=wave,
                target_date=target_iso,
                status="failed",
                started_at=started_at,
                finished_at=self._now().isoformat(),
                duration_ms=(time.monotonic() - started_mono) * 1000.0,
                error_message=f"{type(exc).__name__}: {exc}",
            )
        finally:
            self._active_wave = None
            self._touch_heartbeat()

        retry_scheduled_at, retry_attempt, terminal_failure = (
            self._persist_wave_outcome(
                key=key,
                wave=wave,
                target_iso=target_iso,
                outcome=outcome,
                reason=reason,
            )
        )
        if retry_scheduled_at is not None:
            logger.warning(
                "Wave failed transiently; scheduled bounded backoff retry",
                event="scheduler_wave_retry_scheduled",
                wave=wave,
                target_date=target_iso,
                attempt=retry_attempt,
                max_auto_retries=self._max_auto_retries,
                next_retry_at=retry_scheduled_at,
                error=outcome.error_message,
            )

        if outcome.status == "failed" and terminal_failure:
            await self._dispatch_wave_failure_alerts(
                wave=wave,
                target_iso=target_iso,
                outcome=outcome,
            )

        if wave == "wave2" and outcome.status in {"success", "degraded"}:
            await self._dispatch_wave2_signal_summary(target_date=target_date)

        await self._check_and_alert_severe_dq(today=target_date, wave=wave)
        return outcome

    def _persist_wave_outcome(
        self,
        *,
        key: str,
        wave: WaveName,
        target_iso: str,
        outcome: WaveExecutionOutcome,
        reason: str,
    ) -> tuple[str | None, int, bool]:
        """Persist completion, transient backoff retry, or terminal failure."""
        retry_scheduled_at: str | None = None
        retry_attempt = 0
        terminal_failure = False
        now_for_retry = self._now()

        def _record_outcome(st: dict[str, Any]) -> None:
            nonlocal retry_scheduled_at, retry_attempt, terminal_failure
            retries = st.setdefault("retry_waves", {})
            if outcome.status in {"success", "degraded"}:
                st["completed_waves"][key] = {
                    "wave": wave,
                    "target_date": target_iso,
                    "status": outcome.status,
                    "finished_at": outcome.finished_at,
                    "reason": reason,
                }
                st["failed_waves"].pop(key, None)
                retries.pop(key, None)
                return
            if outcome.status != "failed":
                return
            prev_entry = retries.get(key)
            prev_attempts = (
                int(prev_entry.get("attempts") or 0)
                if isinstance(prev_entry, dict)
                else 0
            )
            next_attempt = prev_attempts + 1
            if reason != "manual" and next_attempt <= self._max_auto_retries:
                delay = self._retry_backoff_seconds[
                    min(next_attempt - 1, len(self._retry_backoff_seconds) - 1)
                ]
                next_retry_iso = (now_for_retry + timedelta(seconds=delay)).isoformat()
                retries[key] = {
                    "wave": wave,
                    "target_date": target_iso,
                    "attempts": next_attempt,
                    "next_retry_at": next_retry_iso,
                    "last_error": outcome.error_message or "wave failed",
                    "failed_datasets": list(outcome.failed_datasets),
                    "reason": reason,
                }
                retry_scheduled_at = next_retry_iso
                retry_attempt = next_attempt
                return
            retries.pop(key, None)
            st["failed_waves"][key] = {
                "wave": wave,
                "target_date": target_iso,
                "failed_at": outcome.finished_at,
                "error": outcome.error_message or "wave failed",
                "failed_datasets": list(outcome.failed_datasets),
                "reason": reason,
            }
            terminal_failure = True

        self._mutate_state(_record_outcome)
        return retry_scheduled_at, retry_attempt, terminal_failure

    async def _dispatch_wave_failure_alerts(
        self,
        *,
        wave: WaveName,
        target_iso: str,
        outcome: WaveExecutionOutcome,
    ) -> None:
        """Emit concise backup/wave failure alerts on terminal failure."""
        if outcome.backup_status == "failed" or outcome.backup_error:
            await self.notify_ops_alert(
                category="backup_failure",
                summary=f"Wave {wave} post-close backup failed on {target_iso}",
                detail=outcome.backup_error or outcome.error_message or "",
                wave=wave,
                target_date=target_iso,
            )
        if outcome.failed_datasets or not outcome.backup_error:
            await self.notify_ops_alert(
                category="wave_failure",
                summary=f"Wave {wave} ingestion failed on {target_iso}",
                detail=outcome.error_message
                or f"Failed datasets: {', '.join(outcome.failed_datasets)}",
                wave=wave,
                target_date=target_iso,
            )

    async def _dispatch_wave_execution(
        self,
        wave: WaveName,
        target_date: date,
        *,
        request_id: str | None = None,
    ) -> WaveExecutionOutcome:
        target_iso = target_date.isoformat()

        if self._wave_runner is not None:
            if self._run_in_subprocess:
                executor = self._executor or get_wave_subprocess_executor()
                try:
                    return await executor.run_async(
                        self._wave_runner, wave, target_date
                    )
                except (AttributeError, TypeError):
                    # Unpicklable local test closure falls back to worker thread.
                    return await asyncio.to_thread(self._wave_runner, wave, target_date)
            return await asyncio.to_thread(self._wave_runner, wave, target_date)

        wave_run_id = _new_wave_run_id(wave, target_iso)
        resolved_request_id = request_id or current_request_id()
        if not self._run_in_subprocess:
            return await asyncio.to_thread(
                execute_wave_in_subprocess,
                wave,
                target_iso,
                str(self._state_root),
                run_id=wave_run_id,
                request_id=resolved_request_id,
                in_subprocess=False,
            )

        executor = self._executor or get_wave_subprocess_executor()
        return await executor.run_async(
            execute_wave_in_subprocess,
            wave,
            target_iso,
            str(self._state_root),
            run_id=wave_run_id,
            request_id=resolved_request_id,
            in_subprocess=True,
        )

    async def _check_and_alert_severe_dq(
        self,
        *,
        today: date,
        wave: str | None,
    ) -> None:
        cursor = int(self._load_state().get("last_dq_anomaly_id") or 0)
        try:
            scan = await asyncio.to_thread(
                self._probe.scan_severe_dq_anomalies,
                since_anomaly_id=cursor,
            )
        except Exception as exc:
            logger.debug(
                "DQ anomaly alert scan skipped",
                event="scheduler_dq_scan_error",
                error=str(exc),
            )
            return

        if scan.scanned_max_id > cursor:

            def _advance_cursor(st: dict[str, Any]) -> None:
                prev = int(st.get("last_dq_anomaly_id") or 0)
                if scan.scanned_max_id > prev:
                    st["last_dq_anomaly_id"] = scan.scanned_max_id

            self._mutate_state(_advance_cursor)

        if scan.findings:
            preview = "; ".join(scan.findings[:_MAX_ALERT_DQ_ITEMS])
            if len(scan.findings) > _MAX_ALERT_DQ_ITEMS:
                preview += f" (+{len(scan.findings) - _MAX_ALERT_DQ_ITEMS} more)"
            await self.notify_ops_alert(
                category="dq_severe_anomaly",
                summary=(
                    f"Detected {len(scan.findings)} severe L1/L2 DQ anomaly(ies) "
                    f"on {today.isoformat()}"
                ),
                detail=preview,
                wave=wave,
                target_date=today.isoformat(),
                count=len(scan.findings),
            )

    async def _is_trading_day_open(self, day: date) -> bool:
        is_trading = await asyncio.to_thread(self._probe.is_trading_day, day)
        return bool(is_trading)

    async def _dispatch_wave2_signal_summary(
        self,
        *,
        target_date: date,
    ) -> AlertDispatchOutcome | None:
        if self._alert_service is None or self._wave2_summary_evaluator is None:
            return None
        try:
            summary = await asyncio.to_thread(
                self._wave2_summary_evaluator,
                target_date,
            )
        except Exception as exc:
            logger.warning(
                "Wave 2 signal summary evaluator failed",
                event="scheduler_wave2_summary_error",
                target_date=target_date.isoformat(),
                error=str(exc),
            )
            return None
        if summary is None:
            return None
        now = self._now()
        return await asyncio.to_thread(
            self._alert_service.notify_wave2_signals_ready,
            summary,
            now=now,
        )

    async def run_preopen_auction_check(
        self,
        target_date: date | None = None,
        *,
        ignore_calendar: bool = False,
    ) -> AlertDispatchOutcome | None:
        """Execute 09:24 pre-open auction anomaly check."""
        now = self._now()
        today = target_date or now.date()
        if not ignore_calendar and not await self._is_trading_day_open(today):
            return None
        if self._alert_service is None or self._preopen_auction_evaluator is None:
            return None
        try:
            anomalies = await asyncio.to_thread(
                self._preopen_auction_evaluator,
                today,
            )
        except IntradayQuotesUnavailableError as exc:
            await self._notify_quotes_unavailable(
                check="preopen_auction", error=exc, today=today, now=now
            )
            return None
        except Exception as exc:
            logger.warning(
                "Pre-open auction anomaly evaluator failed",
                event="scheduler_preopen_check_error",
                target_date=today.isoformat(),
                error=str(exc),
            )
            return None
        if not anomalies:
            return None
        return await asyncio.to_thread(
            self._alert_service.notify_preopen_auction_anomalies,
            today,
            anomalies,
            now=now,
        )

    async def run_upcoming_corporate_events_check(
        self,
        target_date: date | None = None,
        *,
        ignore_calendar: bool = False,
    ) -> tuple[AlertDispatchOutcome, ...]:
        """Scan holdings for unlock/dividend/earnings events in next 3 sessions."""
        now = self._now()
        today = target_date or now.date()
        if not ignore_calendar and not await self._is_trading_day_open(today):
            return ()
        if self._alert_service is None or self._corporate_events_evaluator is None:
            return ()
        try:
            events = await asyncio.to_thread(
                self._corporate_events_evaluator,
                today,
            )
        except Exception as exc:
            logger.warning(
                "Upcoming corporate events evaluator failed",
                event="scheduler_corporate_events_check_error",
                target_date=today.isoformat(),
                error=str(exc),
            )
            return ()
        if not events:
            return ()
        return await asyncio.to_thread(
            self._alert_service.notify_upcoming_corporate_events_3d,
            today,
            events,
            now=now,
        )

    async def _notify_quotes_unavailable(
        self,
        *,
        check: str,
        error: IntradayQuotesUnavailableError,
        today: date,
        now: datetime,
    ) -> None:
        """Both quote sources blind is a P0 event, not a quiet empty result."""
        logger.warning(
            "Intraday quotes unavailable",
            event="scheduler_intraday_quotes_unavailable",
            check=check,
            target_date=today.isoformat(),
            error=str(error),
        )
        if self._alert_service is not None:
            await asyncio.to_thread(
                self._alert_service.notify_intraday_quotes_unavailable,
                check=check,
                detail=str(error),
                target_date=today.isoformat(),
                now=now,
            )

    async def _run_intraday_stop_checks(
        self,
        *,
        today: date,
        now: datetime,
    ) -> list[AlertDispatchOutcome]:
        if self._alert_service is None or self._intraday_stop_evaluator is None:
            return []
        try:
            candidates = await asyncio.to_thread(self._intraday_stop_evaluator, today)
        except IntradayQuotesUnavailableError as exc:
            await self._notify_quotes_unavailable(
                check="intraday_stop", error=exc, today=today, now=now
            )
            return []
        except Exception as exc:
            logger.warning(
                "Intraday 1R stop evaluator failed",
                event="scheduler_intraday_stop_check_error",
                target_date=today.isoformat(),
                error=str(exc),
            )
            return []
        outcomes: list[AlertDispatchOutcome] = []
        for candidate in candidates:
            res = await asyncio.to_thread(
                self._alert_service.notify_intraday_1r_stop_breach,
                today,
                candidate,
                now=now,
            )
            if res is not None:
                outcomes.append(res)
        return outcomes

    async def _run_watchlist_breakout_checks(
        self,
        *,
        today: date,
        now: datetime,
    ) -> list[AlertDispatchOutcome]:
        if self._alert_service is None or self._watchlist_breakout_evaluator is None:
            return []
        try:
            candidates = await asyncio.to_thread(
                self._watchlist_breakout_evaluator, today
            )
        except IntradayQuotesUnavailableError as exc:
            await self._notify_quotes_unavailable(
                check="watchlist_breakout", error=exc, today=today, now=now
            )
            return []
        except Exception as exc:
            logger.warning(
                "Watchlist breakout evaluator failed",
                event="scheduler_watchlist_breakout_check_error",
                target_date=today.isoformat(),
                error=str(exc),
            )
            return []
        outcomes: list[AlertDispatchOutcome] = []
        for candidate in candidates:
            res = await asyncio.to_thread(
                self._alert_service.notify_watchlist_entry_breakout,
                today,
                candidate,
                now=now,
            )
            if res is not None:
                outcomes.append(res)
        return outcomes

    @staticmethod
    def _is_a_share_live_session(now: datetime) -> bool:
        """Return True strictly during A-share continuous trading hours (CST)."""
        cst = now.astimezone(_SHANGHAI_TZ)
        hm = (cst.hour, cst.minute)
        return ((9, 30) <= hm <= (11, 30)) or ((13, 0) <= hm <= (15, 0))

    async def _run_scheduled_intraday_alert_check(
        self,
    ) -> tuple[AlertDispatchOutcome, ...]:
        """Scheduled 5-minute intraday alert tick gated to live session hours."""
        return await self.run_intraday_alert_check(enforce_session_hours=True)

    async def run_intraday_alert_check(
        self,
        target_date: date | None = None,
        *,
        ignore_calendar: bool = False,
        enforce_session_hours: bool = False,
    ) -> tuple[AlertDispatchOutcome, ...]:
        """Evaluate intraday 1R stop breaches and watchlist breakouts (1/sym/day)."""
        now = self._now()
        today = target_date or now.date()
        if enforce_session_hours and not self._is_a_share_live_session(now):
            return ()
        if not ignore_calendar and not await self._is_trading_day_open(today):
            return ()
        if self._alert_service is None:
            return ()
        stop_outcomes = await self._run_intraday_stop_checks(today=today, now=now)
        breakout_outcomes = await self._run_watchlist_breakout_checks(
            today=today, now=now
        )
        return (*stop_outcomes, *breakout_outcomes)

    async def run_disk_space_patrol(
        self,
        *,
        min_free_bytes: int = DEFAULT_DISK_MIN_FREE_BYTES,
    ) -> AlertDispatchOutcome | None:
        """Check local free disk space and fire P0 breaker alert if <2 GiB."""
        if self._alert_service is None:
            return None
        probe_path = self._state_root
        while not probe_path.exists() and probe_path.parent != probe_path:
            probe_path = probe_path.parent
        try:
            usage = shutil.disk_usage(probe_path)
        except OSError:
            return None
        if usage.free >= min_free_bytes:
            return None
        now = self._now()
        free_gib = usage.free / (1024**3)
        min_gib = min_free_bytes / (1024**3)
        summary = f"磁盘剩余空间 {free_gib:.2f} GiB 低于 {min_gib:.1f} GiB 熔断线"
        detail = (
            f"low disk free space circuit breaker on {probe_path}: "
            f"free={free_gib:.2f} GiB < min_free={min_gib:.2f} GiB"
        )
        return self._alert_service.notify_backup_failure(
            summary=summary,
            detail=detail,
            target_date=now.date().isoformat(),
            now=now,
        )

    def _dispatch_ops_via_tiered_service(
        self,
        *,
        category: str,
        summary: str,
        detail: str,
        wave: str | None,
        target_date: str | None,
        now: datetime,
        count: int = 1,
    ) -> AlertDispatchOutcome | None:
        if self._alert_service is None:
            return None
        resolved_date = target_date or now.date().isoformat()
        if category in {"backup_failure", "disk_low_circuit_breaker"}:
            return self._alert_service.notify_backup_failure(
                summary=summary,
                detail=detail,
                target_date=resolved_date,
                now=now,
            )
        if category == "dq_severe_anomaly":
            return self._alert_service.notify_dq_severe(
                target_date=resolved_date,
                count=max(1, count),
                detail=detail or summary,
                wave=wave,
                now=now,
            )
        return self._alert_service.notify_wave_failure(
            wave=wave or category,
            target_date=resolved_date,
            detail=detail or summary,
            now=now,
        )

    async def notify_ops_alert(
        self,
        *,
        category: str,
        summary: str,
        detail: str = "",
        wave: str | None = None,
        target_date: str | None = None,
        level: NotificationLevel = NotificationLevel.ERROR,
        count: int = 1,
    ) -> AlertDispatchReceipt:
        """Render and send a concise operational alert through configured channels."""
        now = self._now()
        sent_at = now.isoformat()
        context: dict[str, Any] = {
            "category": category,
            "summary": summary,
            "detail": detail,
            "wave": wave,
            "target_date": target_date,
            "timestamp": sent_at,
        }
        channels: dict[str, bool] = {}
        if self._alert_service is not None:
            outcome = await asyncio.to_thread(
                self._dispatch_ops_via_tiered_service,
                category=category,
                summary=summary,
                detail=detail,
                wave=wave,
                target_date=target_date,
                now=now,
                count=count,
            )
            if outcome is not None:
                channels = {
                    ch: result.ok for ch, result in outcome.channel_results.items()
                }
                extra_channels = self._alert_service.transport.extra_legacy_channels()
                if extra_channels and outcome.suppressed_reason is None:
                    legacy_results = await asyncio.to_thread(
                        self._alert_service.transport.send_legacy_template,
                        "system_ops_alert",
                        context,
                        level,
                        now,
                        channels=extra_channels,
                    )
                    channels.update(legacy_results)
        elif self._alert_manager is not None:
            channels = await asyncio.to_thread(
                self._alert_manager.send_alert,
                "system_ops_alert",
                context,
                level,
                now,
            )

        receipt = AlertDispatchReceipt(
            category=category,
            summary=summary,
            wave=wave,
            target_date=target_date,
            channels=channels,
            sent_at=sent_at,
        )
        receipt_dict = receipt.to_dict()
        self._last_alert = receipt_dict

        def _record_alert(st: dict[str, Any]) -> None:
            st["last_alert"] = receipt_dict

        self._mutate_state(_record_alert)
        logger.warning(
            "Operational alert dispatched",
            event="system_ops_alert_dispatched",
            category=category,
            summary=summary,
            channels=channels,
        )
        return receipt


def _parse_state_keys(raw_map: object) -> frozenset[tuple[str, str]]:
    if not isinstance(raw_map, dict):
        return frozenset()
    parsed: set[tuple[str, str]] = set()
    for key in raw_map:
        if isinstance(key, str) and "::" in key:
            wave_name, target_iso = key.split("::", 1)
            parsed.add((wave_name, target_iso))
    return frozenset(parsed)


def _partition_retry_keys(
    raw_map: object,
    *,
    now: datetime,
) -> tuple[frozenset[tuple[str, str]], frozenset[tuple[str, str]]]:
    """Split pending retry entries into ``(cooling_down, ready_to_retry)`` sets."""
    if not isinstance(raw_map, dict):
        return frozenset(), frozenset()
    cooling_down: set[tuple[str, str]] = set()
    ready: set[tuple[str, str]] = set()
    now_shanghai = now.astimezone(_SHANGHAI_TZ)
    for key, info in raw_map.items():
        if not isinstance(key, str) or "::" not in key:
            continue
        pair = tuple(key.split("::", 1))
        wave_pair = (pair[0], pair[1])
        next_raw = info.get("next_retry_at") if isinstance(info, dict) else None
        if isinstance(next_raw, str) and next_raw:
            try:
                next_dt = datetime.fromisoformat(next_raw)
                if next_dt.tzinfo is None:
                    next_dt = next_dt.replace(tzinfo=_SHANGHAI_TZ)
                if now_shanghai < next_dt.astimezone(_SHANGHAI_TZ):
                    cooling_down.add(wave_pair)
                    continue
            except ValueError:
                pass
        ready.add(wave_pair)
    return frozenset(cooling_down), frozenset(ready)
