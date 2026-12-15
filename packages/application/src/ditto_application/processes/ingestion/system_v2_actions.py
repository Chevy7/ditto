"""Application-layer facade for System v2 operator actions."""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import date

from ditto_data.ingestion.guards import (
    FallbackSourceState,
    FuyaoEmergencyFallbackGuard,
)
from ditto_platform.foundation.storage.workstation_backup import (
    WorkstationBackupReceipt,
    WorkstationBackupService,
)

from ditto_application.data_lake_waves import WaveName
from ditto_application.exceptions import AppProcessError
from ditto_application.processes.ingestion.doctor_v2 import (
    DataLakeDoctorV2,
    DoctorReport,
)
from ditto_application.processes.ingestion.wave_scheduler import (
    DataLakeWaveScheduler,
    WaveRunReport,
    WaveTaskOutcome,
)

__all__ = [
    "FallbackToggleReceipt",
    "SystemV2OperatorActions",
]


@dataclass(frozen=True, slots=True)
class FallbackToggleReceipt:
    """Receipt emitted after toggling the manual ``fuyao_fallback`` source."""

    enabled: bool
    active_source: str
    reason: str | None
    updated_at: str
    duration_ms: float


class SystemV2OperatorActions:
    """Application facade executing real Data Layer v2 operational actions."""

    def __init__(
        self,
        *,
        wave_scheduler: DataLakeWaveScheduler,
        doctor: DataLakeDoctorV2,
        backup_service: WorkstationBackupService,
        fallback_guard: FuyaoEmergencyFallbackGuard,
    ) -> None:
        self._scheduler = wave_scheduler
        self._doctor = doctor
        self._backup = backup_service
        self._fallback = fallback_guard

    def refetch_dataset(
        self,
        *,
        dataset_key: str,
        target_date: date,
        start_date: date | None = None,
        end_date: date | None = None,
        wave: WaveName | None = None,
    ) -> WaveTaskOutcome:
        """Execute targeted single-day or date-range refetch for a lake dataset."""
        resolved_start = start_date or target_date
        resolved_end = end_date or target_date
        if resolved_end < resolved_start:
            msg = (
                f"end_date ({resolved_end.isoformat()}) must be >= "
                f"start_date ({resolved_start.isoformat()})"
            )
            raise AppProcessError(msg)
        return self._scheduler.run_date_range(
            dataset_key,
            start_date=resolved_start,
            end_date=resolved_end,
            wave=wave,
        )

    def trigger_wave(
        self,
        wave: WaveName,
        *,
        target_date: date,
    ) -> WaveRunReport:
        """Manually execute one complete Data Layer v2 wave on demand."""
        return self._scheduler.run_wave(wave, target_date=target_date)

    def run_doctor(self) -> DoctorReport:
        """Execute fast (<30s) Parquet + SQLite + backup health inspection."""
        return self._doctor.run()

    def backup_sqlite(self) -> WorkstationBackupReceipt:
        """Execute verified tiered core hot backup via ``WorkstationBackupService``."""
        return self._backup.backup(profile="core")

    def set_fallback_source(
        self,
        *,
        enabled: bool,
        reason: str | None = None,
    ) -> FallbackToggleReceipt:
        """Persist manual ``fuyao_fallback`` source toggle."""
        started = time.perf_counter()
        state: FallbackSourceState = self._fallback.set_enabled(enabled, reason=reason)
        return FallbackToggleReceipt(
            enabled=state.enabled,
            active_source=state.source,
            reason=state.reason,
            updated_at=state.updated_at,
            duration_ms=(time.perf_counter() - started) * 1000.0,
        )
