"""Application-layer facade for System v2 operator actions."""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import date
from typing import Literal

from ditto_data.ingestion.guards import (
    FallbackSourceState,
    FuyaoEmergencyFallbackGuard,
)
from ditto_data.state.backup import SQLiteBackupReceipt, SQLiteBackupService

from ditto_application.processes.ingestion.doctor_v2 import (
    DataLakeDoctorV2,
    DoctorReport,
)
from ditto_application.processes.ingestion.wave_scheduler import (
    DataLakeWaveScheduler,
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
        backup_service: SQLiteBackupService,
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
        wave: Literal["wave4", "wave1", "wave2", "wave3", "weekly", "monthly"]
        | None = None,
    ) -> WaveTaskOutcome:
        """Execute targeted refetch for a single lake dataset."""
        return self._scheduler.run_single_dataset(
            dataset_key,
            target_date=target_date,
            wave=wave,
        )

    def run_doctor(self) -> DoctorReport:
        """Execute fast (<30s) Parquet + SQLite + backup health inspection."""
        return self._doctor.run()

    def backup_sqlite(self) -> SQLiteBackupReceipt:
        """Execute verified online hot backup of ``ditto.sqlite``."""
        return self._backup.create_backup()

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
