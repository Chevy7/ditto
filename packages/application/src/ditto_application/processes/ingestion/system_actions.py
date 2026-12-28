"""Application-layer facade for System v2 operator actions."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Sequence
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Literal
from uuid import uuid4

from ditto_data.ingestion.bootstrap import (
    BootstrapFailedPartition,
    BootstrapProgressEvent,
    DataLakeBootstrap,
)
from ditto_data.ingestion.bootstrap_lock import (
    BootstrapLockBusyError,
    acquire_bootstrap_lock,
)
from ditto_data.ingestion.doctor import (
    DataLakeDoctor,
    DoctorReport,
)
from ditto_data.ingestion.guards import (
    FallbackSourceState,
    FuyaoEmergencyFallbackGuard,
)
from ditto_data.ingestion.hole_healer import (
    DEFAULT_MAX_HEAL_HOLES,
    DataLakeHoleHealer,
    HoleHealReport,
)
from ditto_data.ingestion.wave_scheduler import (
    DataLakeWaveScheduler,
    WaveRunReport,
    WaveTaskOutcome,
)
from ditto_data.ingestion.waves import WaveName
from ditto_data.lake.schemas import LAKE_SCHEMAS
from ditto_data.services.lake_runtime import CANONICAL_BOOTSTRAP_DATASETS
from ditto_platform.foundation import failure_detail
from ditto_platform.foundation.storage.workstation_backup import (
    WorkstationBackupError,
    WorkstationBackupReceipt,
    WorkstationBackupService,
    WorkstationBackupSpaceError,
)

from ditto_application.exceptions import AppErrorCategory, AppProcessError

__all__ = [
    "REGISTERED_LAKE_DATASETS",
    "BootstrapDatasetProgress",
    "BootstrapExecutionConfig",
    "BootstrapJobSnapshot",
    "FallbackToggleReceipt",
    "SystemOperatorActions",
]

REGISTERED_LAKE_DATASETS: tuple[str, ...] = tuple(LAKE_SCHEMAS.keys())

type BootstrapJobState = Literal["idle", "running", "completed", "failed"]


@dataclass(frozen=True, slots=True)
class FallbackToggleReceipt:
    """Receipt emitted after toggling the manual ``fuyao_fallback`` source."""

    enabled: bool
    active_source: str
    reason: str | None
    updated_at: str
    duration_ms: float


@dataclass(frozen=True, slots=True)
class BootstrapDatasetProgress:
    """Per-dataset completion status inside a 26-table lake bootstrap run."""

    dataset_key: str
    status: Literal["pending", "running", "succeeded", "skipped", "failed"]
    rows_written: int = 0
    detail: str | None = None


@dataclass(frozen=True, slots=True)
class BootstrapJobSnapshot:
    """Live progress snapshot of a background 26-table historical bootstrap."""

    job_id: str | None
    status: BootstrapJobState
    start_date: str | None
    end_date: str | None
    total_datasets: int
    completed_datasets: int
    failed_datasets: int
    progress_pct: float
    current_dataset: str | None
    started_at: str | None
    finished_at: str | None
    error: str | None
    datasets: tuple[BootstrapDatasetProgress, ...]


def _idle_bootstrap_snapshot() -> BootstrapJobSnapshot:
    return BootstrapJobSnapshot(
        job_id=None,
        status="idle",
        start_date=None,
        end_date=None,
        total_datasets=len(LAKE_SCHEMAS),
        completed_datasets=0,
        failed_datasets=0,
        progress_pct=0.0,
        current_dataset=None,
        started_at=None,
        finished_at=None,
        error=None,
        datasets=(),
    )


@dataclass(frozen=True, slots=True)
class BootstrapExecutionConfig:
    """Unified ``DataLakeBootstrap`` wiring injected into ``SystemOperatorActions``."""

    bootstrap_factory: Callable[[date, date, tuple[str, ...]], DataLakeBootstrap]
    state_root: Path | None = None
    bootstrap_context_factory: Callable[[], AbstractContextManager[object]] | None = (
        None
    )
    fetch_lanes: int = 2


def _map_bootstrap_progress(
    prev: BootstrapDatasetProgress,
    event: BootstrapProgressEvent,
) -> BootstrapDatasetProgress:
    detail = event.detail
    mapped: Literal["pending", "running", "succeeded", "skipped", "failed"]
    if event.status == "running":
        mapped = "running"
        if event.year is not None:
            detail = f"year={event.year}"
    elif event.status == "degraded":
        mapped = "succeeded"
        detail = event.detail or prev.detail or "degraded"
    elif event.status == "skipped":
        mapped = "skipped"
    elif event.status == "failed":
        mapped = "failed"
    else:
        mapped = "succeeded"
    healed = event.phase == "heal_pass" and event.status in {"succeeded", "degraded"}
    rows = (
        prev.rows_written + event.rows_written
        if healed
        else max(prev.rows_written, event.rows_written)
    )
    return BootstrapDatasetProgress(
        dataset_key=prev.dataset_key,
        status=mapped,
        rows_written=rows,
        detail=detail,
    )


@dataclass(frozen=True, slots=True)
class _BootstrapJobMeta:
    job_id: str
    start_date: date
    end_date: date
    started_at: str


def _make_bootstrap_snapshot(
    meta: _BootstrapJobMeta,
    *,
    status: BootstrapJobState,
    progress: Sequence[BootstrapDatasetProgress],
    current_dataset: str | None = None,
    finished_at: str | None = None,
    error: str | None = None,
    force_pct: float | None = None,
) -> BootstrapJobSnapshot:
    completed_cnt = sum(
        1 for item in progress if item.status in {"succeeded", "skipped"}
    )
    failed_cnt = sum(1 for item in progress if item.status == "failed")
    total = max(1, len(progress))
    pct = (
        force_pct
        if force_pct is not None
        else round((completed_cnt + failed_cnt) / total * 100.0, 1)
    )
    return BootstrapJobSnapshot(
        job_id=meta.job_id,
        status=status,
        start_date=meta.start_date.isoformat(),
        end_date=meta.end_date.isoformat(),
        total_datasets=len(progress),
        completed_datasets=completed_cnt,
        failed_datasets=failed_cnt,
        progress_pct=pct,
        current_dataset=current_dataset,
        started_at=meta.started_at,
        finished_at=finished_at,
        error=error,
        datasets=tuple(progress),
    )


class SystemOperatorActions:
    """Application facade executing real Data Layer v2 operational actions."""

    def __init__(
        self,
        *,
        wave_scheduler: DataLakeWaveScheduler,
        doctor: DataLakeDoctor,
        backup_service: WorkstationBackupService,
        fallback_guard: FuyaoEmergencyFallbackGuard,
        bootstrap_config: BootstrapExecutionConfig | None = None,
    ) -> None:
        self._scheduler = wave_scheduler
        self._doctor = doctor
        self._backup = backup_service
        self._fallback = fallback_guard
        self._bootstrap_config = bootstrap_config
        self._bootstrap_lock = threading.Lock()
        self._bootstrap_snapshot: BootstrapJobSnapshot = _idle_bootstrap_snapshot()
        self._bootstrap_thread: threading.Thread | None = None
        self._bootstrap_cancel_event: threading.Event | None = None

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

    def heal_holes(
        self,
        *,
        datasets: Sequence[str] | None = None,
        start_date: date | None = None,
        end_date: date | None = None,
        max_holes: int = DEFAULT_MAX_HEAL_HOLES,
        dry_run: bool = False,
    ) -> HoleHealReport:
        """Audit and idempotently heal internal calendar holes under .bootstrap.lock."""
        healer = DataLakeHoleHealer(doctor=self._doctor, scheduler=self._scheduler)
        if dry_run:
            return healer.heal(
                datasets=datasets,
                start_date=start_date,
                end_date=end_date,
                max_holes=max_holes,
                dry_run=True,
            )
        state_root = (
            self._bootstrap_config.state_root
            if self._bootstrap_config is not None
            else None
        )
        if state_root is None:
            catalog_store = getattr(self._scheduler, "_catalog_store", None)
            candidate_root = getattr(catalog_store, "state_root", None)
            if isinstance(candidate_root, Path):
                state_root = candidate_root
        fetch_lanes = (
            self._bootstrap_config.fetch_lanes
            if self._bootstrap_config is not None
            else 2
        )
        lock_ctx = (
            acquire_bootstrap_lock(
                state_root,
                kind="heal_holes",
                fetch_lanes=fetch_lanes,
            )
            if state_root is not None
            else nullcontext()
        )
        client_ctx = (
            self._bootstrap_config.bootstrap_context_factory()
            if (
                self._bootstrap_config is not None
                and self._bootstrap_config.bootstrap_context_factory is not None
            )
            else nullcontext()
        )
        try:
            with lock_ctx, client_ctx:
                return healer.heal(
                    datasets=datasets,
                    start_date=start_date,
                    end_date=end_date,
                    max_holes=max_holes,
                    dry_run=False,
                )
        except BootstrapLockBusyError as exc:
            raise AppProcessError(str(exc)) from exc

    def backup_sqlite(self) -> WorkstationBackupReceipt:
        """Execute verified tiered core hot backup via ``WorkstationBackupService``."""
        try:
            return self._backup.backup(profile="core")
        except WorkstationBackupSpaceError as exc:
            raise AppProcessError(
                str(exc),
                category=AppErrorCategory.INSUFFICIENT_STORAGE,
                error_code="WORKSTATION_BACKUP_LOW_DISK_SPACE",
            ) from exc
        except WorkstationBackupError as exc:
            raise AppProcessError(
                str(exc),
                category=AppErrorCategory.INTERNAL,
                error_code="WORKSTATION_BACKUP_FAILED",
            ) from exc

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

    def get_bootstrap_status(self) -> BootstrapJobSnapshot:
        """Return live progress snapshot for the 34-table historical bootstrap."""
        with self._bootstrap_lock:
            return self._bootstrap_snapshot

    def cancel_bootstrap(self) -> bool:
        """Request cooperative cancellation of an active background bootstrap."""
        with self._bootstrap_lock:
            if (
                self._bootstrap_snapshot.status == "running"
                and self._bootstrap_cancel_event is not None
            ):
                self._bootstrap_cancel_event.set()
                return True
            return False

    def start_bootstrap(
        self,
        *,
        start_date: date | None = None,
        end_date: date,
        datasets: Sequence[str] | None = None,
        run_async: bool = True,
    ) -> BootstrapJobSnapshot:
        """Launch or synchronously execute a unified 34-table historical bootstrap."""
        resolved_start = start_date or date(2010, 1, 1)
        if end_date < resolved_start:
            raise AppProcessError(
                f"end_date ({end_date.isoformat()}) must be >= "
                f"start_date ({resolved_start.isoformat()})"
            )
        if datasets is not None:
            target_datasets = tuple(dict.fromkeys(datasets))
            if not target_datasets:
                raise AppProcessError("datasets must not be empty for bootstrap")
        else:
            target_datasets = CANONICAL_BOOTSTRAP_DATASETS
        unknown = [ds for ds in target_datasets if ds not in LAKE_SCHEMAS]
        if unknown:
            raise AppProcessError(f"unknown lake datasets for bootstrap: {unknown}")

        with self._bootstrap_lock:
            if self._bootstrap_snapshot.status == "running":
                return self._bootstrap_snapshot
            job_id = f"bootstrap-{uuid4().hex[:12]}"
            started_at = datetime.now(UTC).isoformat()
            cancel_event = threading.Event()
            self._bootstrap_cancel_event = cancel_event
            initial_items = tuple(
                BootstrapDatasetProgress(dataset_key=ds, status="pending")
                for ds in target_datasets
            )
            self._bootstrap_snapshot = BootstrapJobSnapshot(
                job_id=job_id,
                status="running",
                start_date=resolved_start.isoformat(),
                end_date=end_date.isoformat(),
                total_datasets=len(target_datasets),
                completed_datasets=0,
                failed_datasets=0,
                progress_pct=0.0,
                current_dataset=target_datasets[0] if target_datasets else None,
                started_at=started_at,
                finished_at=None,
                error=None,
                datasets=initial_items,
            )

        if not run_async:
            self._execute_bootstrap(
                job_id=job_id,
                start_date=resolved_start,
                end_date=end_date,
                target_datasets=target_datasets,
                started_at=started_at,
                cancel_event=cancel_event,
            )
            return self.get_bootstrap_status()

        worker = threading.Thread(
            target=self._execute_bootstrap,
            kwargs={
                "job_id": job_id,
                "start_date": resolved_start,
                "end_date": end_date,
                "target_datasets": target_datasets,
                "started_at": started_at,
                "cancel_event": cancel_event,
            },
            name=f"ditto-{job_id}",
            daemon=True,
        )
        with self._bootstrap_lock:
            self._bootstrap_thread = worker
        worker.start()
        return self.get_bootstrap_status()

    def _execute_bootstrap(
        self,
        *,
        job_id: str,
        start_date: date,
        end_date: date,
        target_datasets: tuple[str, ...],
        started_at: str,
        cancel_event: threading.Event | None = None,
    ) -> None:
        if self._bootstrap_config is not None:
            self._execute_unified_bootstrap(
                config=self._bootstrap_config,
                job_id=job_id,
                start_date=start_date,
                end_date=end_date,
                target_datasets=target_datasets,
                started_at=started_at,
                cancel_event=cancel_event,
            )
            return
        self._execute_date_range_fallback(
            job_id=job_id,
            start_date=start_date,
            end_date=end_date,
            target_datasets=target_datasets,
            started_at=started_at,
        )

    def _execute_unified_bootstrap(
        self,
        *,
        config: BootstrapExecutionConfig,
        job_id: str,
        start_date: date,
        end_date: date,
        target_datasets: tuple[str, ...],
        started_at: str,
        cancel_event: threading.Event | None,
    ) -> None:
        meta = _BootstrapJobMeta(
            job_id=job_id,
            start_date=start_date,
            end_date=end_date,
            started_at=started_at,
        )
        index_by_ds = {ds: idx for idx, ds in enumerate(target_datasets)}
        progress: list[BootstrapDatasetProgress] = [
            BootstrapDatasetProgress(dataset_key=ds, status="pending")
            for ds in target_datasets
        ]

        def _on_progress(event: BootstrapProgressEvent) -> None:
            ds = event.dataset_key
            if ds is None or ds not in index_by_ds:
                return
            idx = index_by_ds[ds]
            progress[idx] = _map_bootstrap_progress(progress[idx], event)
            self._publish_bootstrap(
                _make_bootstrap_snapshot(
                    meta,
                    status="running",
                    progress=progress,
                    current_dataset=(ds if progress[idx].status == "running" else None),
                )
            )

        lock_ctx: AbstractContextManager[object] = (
            acquire_bootstrap_lock(
                config.state_root.expanduser(),
                kind="web_bootstrap",
                fetch_lanes=max(1, int(config.fetch_lanes)),
                holder_id=job_id,
            )
            if config.state_root is not None
            else nullcontext()
        )
        client_ctx: AbstractContextManager[object] = (
            config.bootstrap_context_factory()
            if config.bootstrap_context_factory is not None
            else nullcontext()
        )
        fatal_error: str | None = None
        try:
            with lock_ctx, client_ctx:
                engine = config.bootstrap_factory(start_date, end_date, target_datasets)
                report = engine.run(
                    start_year=start_date.year,
                    end_year=end_date.year,
                    continue_on_error=True,
                    raise_on_unresolved=False,
                    on_progress=_on_progress,
                    cancel_event=cancel_event,
                )
            self._apply_failed_partitions(
                progress, index_by_ds, report.failed_partitions
            )
            if report.is_cancelled:
                fatal_error = "Bootstrap cancelled by operator"
            elif not report.doctor_report.ok and not report.failed_partitions:
                failed_checks = [
                    c.name for c in report.doctor_report.checks if c.status == "fail"
                ]
                fatal_error = "Post-bootstrap doctor check failed: " + (
                    ", ".join(failed_checks) or "doctor_not_ok"
                )
        except (BootstrapLockBusyError, Exception) as exc:
            fatal_error = failure_detail(exc)

        self._publish_final_bootstrap(meta, progress=progress, fatal_error=fatal_error)

    @staticmethod
    def _apply_failed_partitions(
        progress: list[BootstrapDatasetProgress],
        index_by_ds: dict[str, int],
        failed_partitions: Sequence[BootstrapFailedPartition],
    ) -> None:
        failed_by_ds: dict[str, list[str]] = {}
        for fp in failed_partitions:
            failed_by_ds.setdefault(fp.dataset_key, []).append(
                f"{fp.year or 'all'}: {fp.error}"
            )
        for ds, errs in failed_by_ds.items():
            if ds in index_by_ds:
                idx = index_by_ds[ds]
                progress[idx] = BootstrapDatasetProgress(
                    dataset_key=ds,
                    status="failed",
                    rows_written=progress[idx].rows_written,
                    detail="; ".join(errs),
                )

    def _publish_final_bootstrap(
        self,
        meta: _BootstrapJobMeta,
        *,
        progress: Sequence[BootstrapDatasetProgress],
        fatal_error: str | None,
    ) -> None:
        completed_cnt = sum(
            1 for item in progress if item.status in {"succeeded", "skipped"}
        )
        failed_cnt = sum(1 for item in progress if item.status == "failed")
        total_cnt = len(progress)
        fail_summary = (
            f"{failed_cnt}/{total_cnt} datasets failed during bootstrap"
            if failed_cnt > 0
            else None
        )
        final_status: BootstrapJobState = (
            "failed"
            if fatal_error is not None or (failed_cnt > 0 and completed_cnt == 0)
            else "completed"
        )
        self._publish_bootstrap(
            _make_bootstrap_snapshot(
                meta,
                status=final_status,
                progress=progress,
                finished_at=datetime.now(UTC).isoformat(),
                error=fatal_error or fail_summary,
                force_pct=100.0 if fatal_error is None else None,
            )
        )

    def _execute_date_range_fallback(
        self,
        *,
        job_id: str,
        start_date: date,
        end_date: date,
        target_datasets: tuple[str, ...],
        started_at: str,
    ) -> None:
        progress: list[BootstrapDatasetProgress] = [
            BootstrapDatasetProgress(dataset_key=ds, status="pending")
            for ds in target_datasets
        ]
        completed = 0
        failed = 0
        total = max(1, len(target_datasets))

        for idx, ds in enumerate(target_datasets):
            progress[idx] = BootstrapDatasetProgress(dataset_key=ds, status="running")
            self._publish_bootstrap(
                BootstrapJobSnapshot(
                    job_id=job_id,
                    status="running",
                    start_date=start_date.isoformat(),
                    end_date=end_date.isoformat(),
                    total_datasets=len(target_datasets),
                    completed_datasets=completed,
                    failed_datasets=failed,
                    progress_pct=round((completed + failed) / total * 100.0, 1),
                    current_dataset=ds,
                    started_at=started_at,
                    finished_at=None,
                    error=None,
                    datasets=tuple(progress),
                )
            )
            try:
                outcome = self._scheduler.run_date_range(
                    ds, start_date=start_date, end_date=end_date
                )
                if outcome.status in {"success", "degraded"}:
                    completed += 1
                    progress[idx] = BootstrapDatasetProgress(
                        dataset_key=ds,
                        status="succeeded",
                        rows_written=outcome.rows_written,
                        detail=outcome.error_message,
                    )
                elif outcome.status == "skipped":
                    completed += 1
                    progress[idx] = BootstrapDatasetProgress(
                        dataset_key=ds,
                        status="skipped",
                        rows_written=outcome.rows_written,
                        detail=outcome.error_message,
                    )
                else:
                    failed += 1
                    progress[idx] = BootstrapDatasetProgress(
                        dataset_key=ds,
                        status="failed",
                        rows_written=outcome.rows_written,
                        detail=outcome.error_message,
                    )
            except Exception as exc:
                failed += 1
                progress[idx] = BootstrapDatasetProgress(
                    dataset_key=ds,
                    status="failed",
                    rows_written=0,
                    detail=failure_detail(exc),
                )

        finished_at = datetime.now(UTC).isoformat()
        final_status: BootstrapJobState = (
            "failed" if failed > 0 and completed == 0 else "completed"
        )
        self._publish_bootstrap(
            BootstrapJobSnapshot(
                job_id=job_id,
                status=final_status,
                start_date=start_date.isoformat(),
                end_date=end_date.isoformat(),
                total_datasets=len(target_datasets),
                completed_datasets=completed,
                failed_datasets=failed,
                progress_pct=100.0,
                current_dataset=None,
                started_at=started_at,
                finished_at=finished_at,
                error=(
                    f"{failed}/{len(target_datasets)} datasets failed during bootstrap"
                    if failed > 0
                    else None
                ),
                datasets=tuple(progress),
            )
        )

    def _publish_bootstrap(self, snapshot: BootstrapJobSnapshot) -> None:
        with self._bootstrap_lock:
            self._bootstrap_snapshot = snapshot
