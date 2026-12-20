"""Composition-layer runtime probes for the 3 active SQLite databases and scheduler."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol

from dishka import Provider, Scope, provide
from ditto_application.config.backup_spec import latest_ditto_backup_receipt
from ditto_application.processes.alerts import (
    SchedulerAlertEvaluators,
    TieredAlertService,
)
from ditto_application.processes.alerts.preferences_store import (
    AlertPreferencesStorePort,
    SQLiteAlertPreferencesStore,
)
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.ingestion.wave_catchup import WaveCatchupProbe
from ditto_data.reference.store import ReferenceStore
from ditto_platform.foundation import (
    SQLitePool,
    WorkstationDatabase,
)
from ditto_platform.services import AlertManager

__all__ = [
    "BackupReceiptSummary",
    "DatabaseRuntimeSummary",
    "RuntimeDatabaseHandles",
    "RuntimeHandlesProvider",
    "read_latest_backup_summary",
]

type BackupReceiptStatus = Literal[
    "completed", "skipped_unchanged", "failed", "never_run"
]


class _SQLiteProbeTarget(Protocol):
    """Minimal shared SQLite liveness & version protocol."""

    @property
    def db_path(self) -> Path | None: ...

    def ping(self) -> bool: ...

    def user_version(self) -> int: ...


@dataclass(frozen=True, slots=True)
class DatabaseRuntimeSummary:
    """Live health, schema version, and byte size for one active SQLite DB."""

    name: str
    path: str
    ok: bool
    user_version: int
    size_bytes: int
    detail: str


@dataclass(frozen=True, slots=True)
class BackupReceiptSummary:
    """Normalized view of the latest workstation backup receipt for system routes."""

    status: BackupReceiptStatus = "never_run"
    profile: str | None = None
    included_dbs: tuple[str, ...] = ()
    archive_path: str | None = None
    compressed_bytes: int | None = None
    combined_logical_sha256: str | None = None
    skipped_unchanged: bool = False
    retained_archives: int = 0
    dir_total_bytes: int = 0
    created_at: str | None = None
    checked_at: str | None = None
    error: str | None = None


def read_latest_backup_summary(state_root: Path | None) -> BackupReceiptSummary:
    """Read and normalize the latest workstation backup receipt (never raises)."""
    if state_root is None:
        return BackupReceiptSummary()
    receipt = latest_ditto_backup_receipt(state_root)
    if receipt is None:
        return BackupReceiptSummary()
    raw_status = str(receipt.get("status", "never_run"))
    status: BackupReceiptStatus = (
        "completed"
        if raw_status == "completed"
        else "skipped_unchanged"
        if raw_status == "skipped_unchanged"
        else "failed"
        if raw_status == "failed"
        else "never_run"
    )
    raw_dbs = receipt.get("included_dbs")
    included_dbs = (
        tuple(str(item) for item in raw_dbs) if isinstance(raw_dbs, list) else ()
    )
    raw_compressed = receipt.get("compressed_bytes")
    raw_retained = receipt.get("retained_archives")
    raw_dir_bytes = receipt.get("dir_total_bytes")
    return BackupReceiptSummary(
        status=status,
        profile=str(receipt["profile"]) if receipt.get("profile") else None,
        included_dbs=included_dbs,
        archive_path=(
            str(receipt["archive_path"]) if receipt.get("archive_path") else None
        ),
        compressed_bytes=int(raw_compressed)
        if isinstance(raw_compressed, int)
        else None,
        combined_logical_sha256=(
            str(receipt["combined_logical_sha256"])
            if receipt.get("combined_logical_sha256")
            else None
        ),
        skipped_unchanged=bool(receipt.get("skipped_unchanged", False)),
        retained_archives=int(raw_retained) if isinstance(raw_retained, int) else 0,
        dir_total_bytes=int(raw_dir_bytes) if isinstance(raw_dir_bytes, int) else 0,
        created_at=str(receipt["created_at"]) if receipt.get("created_at") else None,
        checked_at=str(receipt["checked_at"]) if receipt.get("checked_at") else None,
        error=str(receipt["error"]) if receipt.get("error") else None,
    )


@dataclass(frozen=True, slots=True)
class RuntimeDatabaseHandles:
    """App-lifetime handles exposed to ``/readyz`` and ``/system/data-health``."""

    workstation_pool: SQLitePool
    reference_store: ReferenceStore
    catalog_store: LakeCatalogStore
    catchup_probe: WaveCatchupProbe
    alert_manager: AlertManager
    alert_service: TieredAlertService | None = None
    alert_evaluators: SchedulerAlertEvaluators | None = None

    def ping_all(self) -> dict[str, tuple[bool, str]]:
        """Probe connectivity of all 3 active SQLite databases (ADR 0024)."""
        return {
            "workstation_db": _probe_target(self.workstation_pool)[:2],
            "reference_db": _probe_target(self.reference_store.db)[:2],
            "lake_catalog_db": _probe_target(self.catalog_store.db)[:2],
        }

    def database_summaries(self) -> tuple[DatabaseRuntimeSummary, ...]:
        """Return connectivity, ``PRAGMA user_version``, and size for all 3 DBs."""
        return (
            _summarize_target("workstation", self.workstation_pool),
            _summarize_target("reference", self.reference_store.db),
            _summarize_target("lake_catalog", self.catalog_store.db),
        )


def _sqlite_size_bytes(path: Path) -> int:
    total = 0
    for suffix in ("", "-wal", "-shm"):
        candidate = path.with_name(f"{path.name}{suffix}")
        try:
            total += candidate.stat().st_size
        except OSError:
            continue
    return total


def _probe_target(target: _SQLiteProbeTarget) -> tuple[bool, str, int]:
    try:
        ok = target.ping()
        if not ok:
            return False, "sqlite ping returned false", 0
        version = target.user_version()
    except Exception as exc:
        return False, f"sqlite error: {type(exc).__name__}", 0
    return True, f"ok (v{version})", version


def _summarize_target(name: str, target: _SQLiteProbeTarget) -> DatabaseRuntimeSummary:
    ok, detail, version = _probe_target(target)
    db_path = target.db_path
    size = _sqlite_size_bytes(db_path) if db_path is not None else 0
    return DatabaseRuntimeSummary(
        name=name,
        path=str(db_path) if db_path is not None else ":memory:",
        ok=ok,
        user_version=version,
        size_bytes=size,
        detail=detail,
    )


class RuntimeHandlesProvider(Provider):
    """Compose all 3 active SQLite handles + scheduler probe + alert manager."""

    scope = Scope.APP

    @provide
    def alert_preferences_store(
        self,
        workstation_db: WorkstationDatabase,
    ) -> AlertPreferencesStorePort:
        """Bind user-authored Q11 alert preferences to RPO=0 ``workstation.sqlite``."""
        store = SQLiteAlertPreferencesStore(workstation_db.pool)
        if not workstation_db.schema_initialized:
            store.init_schema()
        return store

    @provide
    def runtime_database_handles(
        self,
        workstation_db: WorkstationDatabase,
        reference_store: ReferenceStore,
        catalog_store: LakeCatalogStore,
        catchup_probe: WaveCatchupProbe,
        alert_manager: AlertManager,
        alert_service: TieredAlertService,
        alert_evaluators: SchedulerAlertEvaluators,
    ) -> RuntimeDatabaseHandles:
        """Build the composite runtime probe handles for all 3 SQLite databases."""
        return RuntimeDatabaseHandles(
            workstation_pool=workstation_db.pool,
            reference_store=reference_store,
            catalog_store=catalog_store,
            catchup_probe=catchup_probe,
            alert_manager=alert_manager,
            alert_service=alert_service,
            alert_evaluators=alert_evaluators,
        )
