"""Application-layer wave scheduler facade and contracts for background jobs."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime
from pathlib import Path
from typing import Any, Literal, Protocol

from ditto_data.ingestion.schema_migration import (
    LakeSchemaMigrationError,
    LakeSchemaMigrationLockError,
    LakeSchemaMigrationSpaceError,
    dry_run_lake_schema_migration,
    execute_lake_schema_migration,
)
from ditto_data.ingestion.wave_catchup import (
    DAILY_WAVE_SCHEDULE,
    DEFAULT_PRIOR_DAY_LOOKBACK_DAYS,
    SevereDqScanResult,
    WaveCatchupPlan,
    WaveCatchupProbe,
)
from ditto_data.ingestion.wave_scheduler import (
    DataLakeWaveScheduler,
    WaveRunReport,
)
from ditto_data.ingestion.waves import (
    WAVE_DEFINITIONS,
    WEEKLY_SCHEDULE_HOUR_SHANGHAI,
    WaveName,
    wave1_failure_blocks_wave2,
)

from ditto_application.exceptions import AppProcessError

__all__ = [
    "LakeSchemaMigrationAppError",
    "WaveCatchupProbePort",
    "WaveKind",
    "WaveSchedulerFacade",
    "dry_run_lake_schema_migration_app",
    "execute_lake_schema_migration_app",
    "get_daily_wave_schedule",
    "get_prior_day_lookback_days",
    "get_wave_label",
    "get_weekly_schedule_hour",
    "is_wave1_failure_blocking_wave2",
]

type WaveKind = Literal["wave1", "wave2", "wave3", "wave4", "weekly", "monthly"]


class LakeSchemaMigrationAppError(AppProcessError):
    """Application-boundary error wrapping Data Lake schema migration failures."""

    def __init__(self, message: str, *, reason_code: str) -> None:
        super().__init__(message, details={"reason_code": reason_code})
        self.reason_code = reason_code


def dry_run_lake_schema_migration_app(state_root: Path) -> dict[str, Any]:
    """Run offline Lake schema migration dry-run via application boundary."""
    try:
        return dry_run_lake_schema_migration(state_root).to_dict()
    except LakeSchemaMigrationLockError as exc:
        raise LakeSchemaMigrationAppError(
            str(exc), reason_code="LAKE_SCHEMA_MIGRATION_ACTIVE_LOCK"
        ) from exc
    except LakeSchemaMigrationSpaceError as exc:
        raise LakeSchemaMigrationAppError(
            str(exc), reason_code="LAKE_SCHEMA_MIGRATION_INSUFFICIENT_SPACE"
        ) from exc
    except (LakeSchemaMigrationError, OSError) as exc:
        raise LakeSchemaMigrationAppError(
            str(exc), reason_code="LAKE_SCHEMA_MIGRATION_FAILED"
        ) from exc


def execute_lake_schema_migration_app(state_root: Path) -> dict[str, Any]:
    """Execute offline atomic Lake schema migration via application boundary."""
    try:
        return execute_lake_schema_migration(state_root).to_dict()
    except LakeSchemaMigrationLockError as exc:
        raise LakeSchemaMigrationAppError(
            str(exc), reason_code="LAKE_SCHEMA_MIGRATION_ACTIVE_LOCK"
        ) from exc
    except LakeSchemaMigrationSpaceError as exc:
        raise LakeSchemaMigrationAppError(
            str(exc), reason_code="LAKE_SCHEMA_MIGRATION_INSUFFICIENT_SPACE"
        ) from exc
    except (LakeSchemaMigrationError, OSError) as exc:
        raise LakeSchemaMigrationAppError(
            str(exc), reason_code="LAKE_SCHEMA_MIGRATION_FAILED"
        ) from exc


class WaveCatchupProbePort(Protocol):
    """Structural contract for catch-up probing injected into background jobs."""

    def is_trading_day(self, day: date, *, exchange: str = "SSE") -> bool | None:
        """Return whether ``day`` is a trading day for ``exchange``, or ``None``."""
        ...

    def is_wave_complete(
        self,
        wave: WaveName,
        target_date: date,
        *,
        persisted_completed: bool = False,
        require_exact_watermark: bool = False,
    ) -> bool:
        """Return whether ``wave`` has completed for ``target_date``."""
        ...

    def plan_catchup(
        self,
        now: datetime,
        *,
        persisted_completed_waves: frozenset[tuple[str, str]] = frozenset(),
        skip_failed_waves: frozenset[tuple[str, str]] = frozenset(),
        retryable_waves: frozenset[tuple[str, str]] = frozenset(),
        max_lookback_days: int = ...,
    ) -> WaveCatchupPlan:
        """Plan overdue wave catch-up tasks relative to ``now``."""
        ...

    def scan_severe_dq_anomalies(
        self,
        *,
        since_anomaly_id: int = 0,
    ) -> SevereDqScanResult:
        """Scan severe DQ anomalies recorded after ``since_anomaly_id``."""
        ...

    def latest_anomaly_id(self) -> int:
        """Return the highest recorded DQ anomaly ID."""
        ...


class WaveSchedulerFacade:
    """Thin application-layer facade over ``DataLakeWaveScheduler``."""

    def __init__(self, scheduler: DataLakeWaveScheduler) -> None:
        self._scheduler = scheduler

    def run_wave(
        self,
        wave: WaveName,
        *,
        target_date: date,
        only_datasets: tuple[str, ...] | None = None,
        force: bool = False,
    ) -> WaveRunReport:
        """Execute one Data Lake wave on ``target_date``."""
        if force:
            return self._scheduler.run_wave(
                wave,
                target_date=target_date,
                only_datasets=only_datasets,
                force=force,
            )
        return self._scheduler.run_wave(
            wave,
            target_date=target_date,
            only_datasets=only_datasets,
        )


def get_daily_wave_schedule() -> tuple[tuple[WaveKind, int, int], ...]:
    """Return chronological daily Shanghai wave schedule."""
    return DAILY_WAVE_SCHEDULE


def get_weekly_schedule_hour() -> int:
    """Return Shanghai hour for weekly wave execution."""
    return WEEKLY_SCHEDULE_HOUR_SHANGHAI


def get_prior_day_lookback_days() -> int:
    """Return default catch-up lookback days for prior sessions."""
    return DEFAULT_PRIOR_DAY_LOOKBACK_DAYS


def get_wave_label(wave: WaveKind) -> str:
    """Return human-readable label for a wave."""
    return WAVE_DEFINITIONS[wave].label


def is_wave1_failure_blocking_wave2(
    failed_datasets: Sequence[str] | None,
) -> bool:
    """Return whether wave1 failures block wave2 execution."""
    return wave1_failure_blocks_wave2(failed_datasets or ())


_PROBE_CONFORMANCE_CHECK: type[WaveCatchupProbePort] = WaveCatchupProbe
