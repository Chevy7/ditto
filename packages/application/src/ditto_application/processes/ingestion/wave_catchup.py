"""Application-layer trading-calendar & watermark catch-up checks for 4-wave jobs."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import Final
from zoneinfo import ZoneInfo

from ditto_data.state.control_store import StateControlStore

from ditto_application.data_lake_waves import WAVE_DEFINITIONS, WaveName

__all__ = [
    "DAILY_WAVE_SCHEDULE",
    "SHANGHAI_TZ",
    "WaveCatchupPlan",
    "WaveCatchupProbe",
]

SHANGHAI_TZ: Final[ZoneInfo] = ZoneInfo("Asia/Shanghai")

# Chronological daily trading-day wave order (Shanghai local time).
DAILY_WAVE_SCHEDULE: Final[tuple[tuple[WaveName, int, int], ...]] = (
    ("wave4", 8, 45),
    ("wave1", 17, 30),
    ("wave2", 20, 15),
    ("wave3", 22, 15),
)

_READY_WATERMARK_STATUSES: Final[frozenset[str]] = frozenset(
    {"ready", "degraded", "optional_skip"}
)
_DONE_RUN_STATUSES: Final[frozenset[str]] = frozenset(
    {"success", "degraded", "skipped"}
)
_SEVERE_DQ_SEVERITIES: Final[frozenset[str]] = frozenset(
    {"L1_REJECT_WRITE", "L2_QUARANTINE_ROW"}
)


@dataclass(frozen=True, slots=True)
class WaveCatchupPlan:
    """Ordered set of daily waves due and not yet completed for ``target_date``."""

    target_date: date
    is_trading_day: bool
    calendar_seeded: bool
    due_waves: tuple[WaveName, ...]
    missing_waves: tuple[WaveName, ...]


class WaveCatchupProbe:
    """Read-only probe over Tier 2 ``ditto.sqlite`` for idempotent wave catch-up."""

    def __init__(self, control_store: StateControlStore) -> None:
        self._store = control_store

    def is_trading_day(self, day: date, *, exchange: str = "SSE") -> bool | None:
        """Return trading-day status, or ``None`` if calendar is unseeded."""
        try:
            return self._store.is_trading_day(day, exchange=exchange)
        except LookupError:
            return None

    def is_wave_complete(
        self,
        wave: WaveName,
        target_date: date,
        *,
        persisted_completed: bool = False,
    ) -> bool:
        """Return whether ``wave`` already succeeded/settled for ``target_date``."""
        spec = WAVE_DEFINITIONS[wave]
        datasets = spec.datasets
        watermarks = {wm.dataset_key: wm for wm in self._store.list_watermarks()}

        if persisted_completed and not any(
            (wm := watermarks.get(ds)) is not None
            and wm.status in {"failed", "empty_suspect"}
            for ds in datasets
        ):
            return True

        # Waves that own post-close backup / retry responsibilities (wave3) share
        # datasets with earlier waves (e.g. etf_daily in wave1), so watermark-only
        # readiness does not prove the wave itself executed.
        if (
            not spec.runs_sqlite_backup
            and datasets
            and all(
                (wm := watermarks.get(ds)) is not None
                and wm.latest_business_date is not None
                and wm.latest_business_date >= target_date
                and wm.status in _READY_WATERMARK_STATUSES
                for ds in datasets
            )
        ):
            return True

        runs = self._store.list_ingestion_runs(wave=wave, limit=100)
        done_datasets = {
            run.dataset_key
            for run in runs
            if run.target_date == target_date and run.status in _DONE_RUN_STATUSES
        }
        return bool(datasets) and set(datasets).issubset(done_datasets)

    def has_failed_attempt(self, wave: WaveName, target_date: date) -> bool:
        """Return whether ``wave`` already recorded a failure for ``target_date``."""
        runs = self._store.list_ingestion_runs(wave=wave, limit=100)
        latest_by_dataset: dict[str, str] = {}
        for run in runs:
            if run.target_date != target_date:
                continue
            latest_by_dataset.setdefault(run.dataset_key, run.status)
        return any(
            status in {"failed", "empty_suspect"}
            for status in latest_by_dataset.values()
        )

    def plan_catchup(
        self,
        now: datetime,
        *,
        persisted_completed_waves: frozenset[tuple[str, str]] = frozenset(),
        skip_failed_waves: frozenset[tuple[str, str]] = frozenset(),
    ) -> WaveCatchupPlan:
        """Compute chronologically ordered due & missing waves as of ``now``."""
        shanghai_now = now.astimezone(SHANGHAI_TZ)
        today = shanghai_now.date()
        today_iso = today.isoformat()
        trading = self.is_trading_day(today)
        if trading is None:
            return WaveCatchupPlan(
                target_date=today,
                is_trading_day=False,
                calendar_seeded=False,
                due_waves=(),
                missing_waves=(),
            )
        if not trading:
            return WaveCatchupPlan(
                target_date=today,
                is_trading_day=False,
                calendar_seeded=True,
                due_waves=(),
                missing_waves=(),
            )

        due: list[WaveName] = []
        missing: list[WaveName] = []
        for wave, hour, minute in DAILY_WAVE_SCHEDULE:
            due_at = datetime(
                today.year, today.month, today.day, hour, minute, tzinfo=SHANGHAI_TZ
            )
            if shanghai_now < due_at:
                continue
            due.append(wave)
            key = (wave, today_iso)
            if self.is_wave_complete(
                wave, today, persisted_completed=key in persisted_completed_waves
            ):
                continue
            if key in skip_failed_waves or self.has_failed_attempt(wave, today):
                continue
            missing.append(wave)

        return WaveCatchupPlan(
            target_date=today,
            is_trading_day=True,
            calendar_seeded=True,
            due_waves=tuple(due),
            missing_waves=tuple(missing),
        )

    def severe_dq_anomalies(
        self,
        target_date: date,
        *,
        since_anomaly_id: int = 0,
    ) -> tuple[str, ...]:
        """Return concise descriptions of L1/L2 DQ anomalies detected after cursor."""
        rows = self._store.list_dq_anomalies(limit=200)
        findings: list[str] = []
        for row in rows:
            if row.anomaly_id <= since_anomaly_id:
                continue
            if row.severity not in _SEVERE_DQ_SEVERITIES:
                continue
            if row.trade_date is not None and row.trade_date != target_date:
                continue
            findings.append(
                f"{row.severity}:{row.dataset_key}:{row.rule_code} ({row.reason})"
            )
        return tuple(findings)

    def latest_anomaly_id(self) -> int:
        """Return highest persisted ``dq_anomalies.anomaly_id`` (0 when empty)."""
        rows = self._store.list_dq_anomalies(limit=1)
        return rows[0].anomaly_id if rows else 0
