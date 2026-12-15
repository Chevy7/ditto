"""Composition-layer runtime probes for the 3 active SQLite databases and scheduler."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from dishka import Provider, Scope, provide
from ditto_application.processes.ingestion.wave_catchup import WaveCatchupProbe
from ditto_data.state.control_store import StateControlStore
from ditto_execution.di import ExecutionDatabase
from ditto_platform.foundation import SQLitePool
from ditto_platform.services import AlertManager

__all__ = [
    "DatabaseRuntimeSummary",
    "RuntimeDatabaseHandles",
    "RuntimeHandlesProvider",
]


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
class RuntimeDatabaseHandles:
    """App-lifetime handles exposed to ``/readyz`` and ``/system/data-health``."""

    metadata_pool: SQLitePool
    trading_pool: SQLitePool
    state_store: StateControlStore
    catchup_probe: WaveCatchupProbe
    alert_manager: AlertManager

    def ping_all(self) -> dict[str, tuple[bool, str]]:
        """Probe connectivity of all 3 active SQLite databases."""
        return {
            "metadata_db": _probe_pool(self.metadata_pool),
            "trading_db": _probe_pool(self.trading_pool),
            "state_db": _probe_state_store(self.state_store),
        }

    def database_summaries(self) -> tuple[DatabaseRuntimeSummary, ...]:
        """Return connectivity, ``PRAGMA user_version``, and size for all 3 DBs."""
        return (
            _summarize_pool("metadata", self.metadata_pool),
            _summarize_pool("trading", self.trading_pool),
            _summarize_state_store("ditto", self.state_store),
        )


def _sqlite_size_bytes(path: Path) -> int:
    total = 0
    for suffix in ("", "-wal", "-shm"):
        candidate = path.with_name(f"{path.name}{suffix}")
        if candidate.is_file():
            total += candidate.stat().st_size
    return total


def _probe_pool(pool: SQLitePool) -> tuple[bool, str]:
    try:
        ok = pool.ping()
        if not ok:
            return False, "sqlite ping returned false"
        version = pool.user_version()
    except Exception as exc:
        return False, f"sqlite error: {type(exc).__name__}"
    return True, f"ok (v{version})"


def _probe_state_store(store: StateControlStore) -> tuple[bool, str]:
    try:
        ok = store.ping()
        if not ok:
            return False, "sqlite ping returned false"
        version = store.user_version()
    except Exception as exc:
        return False, f"sqlite error: {type(exc).__name__}"
    return True, f"ok (v{version})"


def _summarize_pool(name: str, pool: SQLitePool) -> DatabaseRuntimeSummary:
    ok, detail = _probe_pool(pool)
    version = 0
    if ok:
        try:
            version = pool.user_version()
        except Exception:
            version = 0
    db_path = pool.db_path
    size = _sqlite_size_bytes(db_path) if db_path is not None else 0
    return DatabaseRuntimeSummary(
        name=name,
        path=str(db_path) if db_path is not None else ":memory:",
        ok=ok,
        user_version=version,
        size_bytes=size,
        detail=detail,
    )


def _summarize_state_store(
    name: str,
    store: StateControlStore,
) -> DatabaseRuntimeSummary:
    ok, detail = _probe_state_store(store)
    version = 0
    if ok:
        try:
            version = store.user_version()
        except Exception:
            version = 0
    return DatabaseRuntimeSummary(
        name=name,
        path=str(store.db_path),
        ok=ok,
        user_version=version,
        size_bytes=_sqlite_size_bytes(store.db_path),
        detail=detail,
    )


class RuntimeHandlesProvider(Provider):
    """Compose all 3 active SQLite handles + scheduler probe + alert manager."""

    scope = Scope.APP

    @provide
    def runtime_database_handles(
        self,
        metadata_pool: SQLitePool,
        execution_db: ExecutionDatabase,
        state_store: StateControlStore,
        catchup_probe: WaveCatchupProbe,
        alert_manager: AlertManager,
    ) -> RuntimeDatabaseHandles:
        """Build the composite runtime probe handles for all 3 SQLite databases."""
        return RuntimeDatabaseHandles(
            metadata_pool=metadata_pool,
            trading_pool=execution_db.pool,
            state_store=state_store,
            catchup_probe=catchup_probe,
            alert_manager=alert_manager,
        )
