"""
ADR 0024 Data Layer v2 SQLite state stores.

- RPO=0 Security Master & Calendar: ``data/reference/reference.sqlite`` (3 tables)
- Rebuildable Lake Catalog & Ops: ``data/catalog/lake_catalog.sqlite`` (6 tables)
- Workstation RPO=0 User Research & Alert State ports/stores bound to
  ``data/workstation/workstation.sqlite`` (``alert_preferences``,
  ``strategy_trial_counter``, ``signal_vetoes``, ``custom_factors``,
  ``external_alpha_signals``).
"""

from __future__ import annotations

import json
import math
import os
import sqlite3
import tempfile
import threading
import uuid
from bisect import bisect_left, bisect_right
from collections.abc import Generator, Iterable, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from importlib.resources import files
from pathlib import Path
from typing import Any, Final, Literal, Protocol, cast

import orjson
from ditto_platform.foundation.db.sqlite_migrator import (
    SQLiteMigration,
    read_sqlite_user_version,
    run_sqlite_migrations,
)
from ditto_platform.foundation.db.sqlite_pool import SQLitePool
from ditto_platform.foundation.storage.sqlite_client import (
    SQLiteClient,
    is_sqlite_int64,
)

__all__ = [
    "CATALOG_TABLE_NAMES",
    "CONTROL_TABLE_NAMES",
    "DEFAULT_ALERT_PREFERENCES",
    "DEFAULT_STATE_SQLITE_BUDGET_BYTES",
    "REFERENCE_TABLE_NAMES",
    "WORKSTATION_RESEARCH_STATE_TABLE_NAMES",
    "AlertDispatchLogInput",
    "AlertDispatchLogRow",
    "AlertPreferenceInput",
    "AlertPreferenceRow",
    "AlertPreferencesStorePort",
    "CustomFactorInput",
    "CustomFactorRow",
    "DQAnomalyInput",
    "DQAnomalyRow",
    "DQDisposition",
    "DQSeverity",
    "DatasetWatermarkRow",
    "ExternalAlphaSignalInput",
    "ExternalAlphaSignalRow",
    "HistoricalDriftRow",
    "IngestionRunInput",
    "IngestionRunRow",
    "InstrumentMasterRow",
    "LakeCommitRecord",
    "LakeGenerationRow",
    "SQLiteAlertPreferencesStore",
    "SQLiteDbHandle",
    "SQLiteSizeBudgetStatus",
    "SQLiteWorkstationResearchStateStore",
    "SignalVetoInput",
    "SignalVetoRow",
    "StateControlStore",
    "StrategyTrialCounterRow",
    "WorkstationResearchStatePort",
    "alert_preferences_for_root",
    "lake_catalog_migrations",
    "reference_store_migrations",
    "workstation_research_state_for_root",
]

REFERENCE_TABLE_NAMES: Final[tuple[str, ...]] = (
    "instrument_master",
    "instrument_alias",
    "trading_calendar",
)

CATALOG_TABLE_NAMES: Final[tuple[str, ...]] = (
    "lake_generations",
    "dataset_watermarks",
    "ingestion_runs",
    "dq_anomalies",
    "historical_drift_log",
    "alert_dispatch_log",
)

CONTROL_TABLE_NAMES: Final[tuple[str, ...]] = (
    *REFERENCE_TABLE_NAMES,
    *CATALOG_TABLE_NAMES,
)

WORKSTATION_RESEARCH_STATE_TABLE_NAMES: Final[tuple[str, ...]] = (
    "strategy_trial_counter",
    "signal_vetoes",
    "custom_factors",
    "external_alpha_signals",
)

DEFAULT_STATE_SQLITE_BUDGET_BYTES: Final[int] = 50 * 1024 * 1024

type WatermarkStatus = Literal[
    "ready", "degraded", "empty_suspect", "failed", "optional_skip", "pending"
]
type RunStatus = Literal[
    "running", "success", "empty_suspect", "degraded", "failed", "skipped"
]
type DQSeverity = Literal[
    "L1_REJECT_WRITE", "L2_QUARANTINE_ROW", "L3_DEGRADE_WITH_BADGE"
]
type DQDisposition = Literal["open", "quarantined", "resolved", "ignored"]
_BOOTSTRAP_CHECKPOINT_FILENAME: Final[str] = "bootstrap_v2_checkpoint.json"
_CN_SHARED_CALENDAR_EXCHANGES: Final[frozenset[str]] = frozenset({"SZSE", "BSE"})
_MAX_TRIAL_SHARPE_SAMPLES: Final[int] = 1000
_MAX_ABS_SHARPE_SAMPLE: Final[float] = 1e9


@dataclass(frozen=True, slots=True)
class CustomFactorInput:
    """Input payload for persisting a custom factor expression in ditto.sqlite."""

    name: str
    expression: str
    asset_class: Literal["stock", "etf"] = "stock"
    category: str = "custom"
    description: str = ""
    tags: tuple[str, ...] = ()
    last_ic: float | None = None
    last_icir: float | None = None
    factor_id: str | None = None


@dataclass(frozen=True, slots=True)
class CustomFactorRow:
    """Persisted custom factor library entry from ``custom_factors``."""

    factor_id: str
    name: str
    expression: str
    asset_class: Literal["stock", "etf"]
    category: str
    description: str
    tags: tuple[str, ...]
    last_ic: float | None
    last_icir: float | None
    created_at: str
    updated_at: str


@dataclass(frozen=True, slots=True)
class ExternalAlphaSignalInput:
    """Input payload for registering a PIT-validated external signal file."""

    signal_name: str
    storage_path: str
    file_format: Literal["parquet", "csv"]
    asset_class: Literal["stock", "etf"] = "stock"
    description: str = ""
    row_count: int = 0
    instrument_count: int = 0
    min_trade_date: date | None = None
    max_trade_date: date | None = None
    has_available_at: bool = False
    checksum_sha256: str = ""


@dataclass(frozen=True, slots=True)
class ExternalAlphaSignalRow:
    """Registered external alpha signal table metadata in ``external_alpha_signals``."""

    signal_name: str
    storage_path: str
    file_format: Literal["parquet", "csv"]
    asset_class: Literal["stock", "etf"]
    description: str
    row_count: int
    instrument_count: int
    min_trade_date: date | None
    max_trade_date: date | None
    has_available_at: bool
    checksum_sha256: str
    registered_at: str
    updated_at: str


@dataclass(frozen=True, slots=True)
class StrategyTrialCounterRow:
    """Cumulative trial counter row for DSR multiple-testing tracking."""

    strategy_family: str
    trial_count: int
    sharpe_samples: tuple[float, ...]
    best_sharpe: float | None
    updated_at: str


@dataclass(frozen=True, slots=True)
class SignalVetoInput:
    """Input payload for persisting one user PA/ICT/Wyckoff signal veto."""

    signal_id: str
    strategy_id: str
    signal_date: date
    instrument_id: int
    direction: Literal["buy", "sell"]
    signal_weight: float
    reference_price: float
    veto_reason_code: str
    ts_code: str = ""
    veto_tags: tuple[str, ...] = ()
    note: str = ""
    account_id: str | None = None
    veto_id: str | None = None


@dataclass(frozen=True, slots=True)
class SignalVetoRow:
    """Persisted signal veto record used by the 4-leg Execution Alpha Waterfall."""

    veto_id: str
    signal_id: str
    strategy_id: str
    signal_date: date
    instrument_id: int
    ts_code: str
    direction: Literal["buy", "sell"]
    signal_weight: float
    reference_price: float
    veto_reason_code: str
    veto_tags: tuple[str, ...]
    note: str
    account_id: str | None
    created_at: str


@dataclass(frozen=True, slots=True)
class InstrumentMasterRow:
    """Stable instrument identity row in ``instrument_master``."""

    instrument_id: int
    ts_code: str
    ticker: str
    name: str
    asset_class: Literal["stock", "etf", "index", "futures"]
    exchange: str
    board: str | None = None
    list_date: date | None = None
    delist_date: date | None = None
    is_active: bool = True
    etf_category: str | None = None
    settlement_cycle: int | None = None
    limit_pct: float | None = None
    nav_lag_days: int | None = None


@dataclass(frozen=True, slots=True)
class LakeGenerationRow:
    """Committed generation entry in ``lake_generations``."""

    lake_generation_id: int
    dataset_key: str
    partition_key: str
    row_count: int
    checksum_sha256: str
    source: str
    committed_at: str


@dataclass(frozen=True, slots=True)
class DatasetWatermarkRow:
    """Authoritative dataset freshness watermark in ``dataset_watermarks``."""

    dataset_key: str
    wave: str
    latest_business_date: date | None
    row_count: int
    lake_generation_id: int
    status: WatermarkStatus
    source: str
    degraded_reason: str | None
    optional_skip: bool
    updated_at: str


@dataclass(frozen=True, slots=True)
class IngestionRunRow:
    """Single wave/dataset execution log entry in ``ingestion_runs``."""

    run_id: str
    wave: str
    dataset_key: str
    target_date: date | None
    status: RunStatus
    source: str
    rows_fetched: int
    rows_written: int
    duration_ms: float
    error_message: str | None
    started_at: str
    finished_at: str | None


@dataclass(frozen=True, slots=True)
class DQAnomalyRow:
    """Quarantined or degraded data-quality finding in ``dq_anomalies``."""

    anomaly_id: int
    dataset_key: str
    trade_date: date | None
    instrument_id: int | None
    ts_code: str | None
    severity: DQSeverity
    rule_code: str
    reason: str
    disposition: DQDisposition
    detected_at: str
    resolved_at: str | None


@dataclass(frozen=True, slots=True)
class HistoricalDriftRow:
    """Upstream retroactive rewrite diff entry in ``historical_drift_log``."""

    drift_id: int
    dataset_key: str
    partition_key: str
    business_date_min: date | None
    business_date_max: date | None
    rows_added: int
    rows_removed: int
    rows_modified: int
    sample_keys: tuple[str, ...]
    recorded_at: str


@dataclass(frozen=True, slots=True)
class SQLiteSizeBudgetStatus:
    """Byte-size audit result for ``ditto.sqlite`` + WAL/SHM sidecars."""

    total_bytes: int
    budget_bytes: int
    within_budget: bool


@dataclass(frozen=True, slots=True)
class LakeCommitRecord:
    """Atomic commit payload for one Tier 1 Parquet partition write."""

    dataset_key: str
    partition_key: str
    wave: str
    latest_business_date: date | None
    row_count: int
    checksum_sha256: str
    source: str = "tushare"
    status: WatermarkStatus = "ready"
    degraded_reason: str | None = None
    optional_skip: bool = False
    drift_counts: tuple[int, int, int] | None = None
    drift_date_range: tuple[date | None, date | None] = (None, None)
    drift_sample_keys: Sequence[str] = ()
    run_id: str | None = None
    target_date: date | None = None
    rows_fetched: int | None = None
    duration_ms: float = 0.0


@dataclass(frozen=True, slots=True)
class IngestionRunInput:
    """Input payload for recording an ingestion run audit entry."""

    wave: str
    dataset_key: str
    status: RunStatus
    target_date: date | None = None
    source: str = "tushare"
    rows_fetched: int = 0
    rows_written: int = 0
    duration_ms: float = 0.0
    error_message: str | None = None
    run_id: str | None = None
    update_watermark_status: WatermarkStatus | None = None
    optional_skip: bool | None = None


@dataclass(frozen=True, slots=True)
class DQAnomalyInput:
    """Input payload for inserting a structured DQ anomaly record."""

    dataset_key: str
    severity: DQSeverity
    rule_code: str
    reason: str
    trade_date: date | None = None
    instrument_id: int | None = None
    ts_code: str | None = None
    disposition: DQDisposition = "quarantined"


@dataclass(frozen=True, slots=True)
class AlertPreferenceInput:
    """Input payload for persisting one tiered alert rule preference."""

    rule_key: str
    enabled: bool
    macos_enabled: bool
    email_enabled: bool
    cooldown_minutes: int


@dataclass(frozen=True, slots=True)
class AlertPreferenceRow:
    """Persisted or default alert rule preference in ``alert_preferences``."""

    rule_key: str
    enabled: bool
    macos_enabled: bool
    email_enabled: bool
    cooldown_minutes: int
    updated_at: str | None


@dataclass(frozen=True, slots=True)
class AlertDispatchLogInput:
    """Input payload for recording one alert dispatch attempt."""

    rule_key: str
    subject_key: str
    trade_date: str
    channel: str
    severity: str
    status: str
    title: str
    body: str
    dispatched_at: str | None = None


@dataclass(frozen=True, slots=True)
class AlertDispatchLogRow:
    """Persisted alert dispatch history row in ``alert_dispatch_log``."""

    dispatch_id: int
    rule_key: str
    subject_key: str
    trade_date: str
    channel: str
    severity: str
    status: str
    title: str
    body: str
    dispatched_at: str


_DELIVERED_ALERT_STATUSES: Final[tuple[str, ...]] = (
    "sent",
    "smtp_accepted",
    "pending_confirmation",
)

# Canonical Q11 defaults:
# - P0 Ops: macOS + email dual-push, 60-minute anti-storm cooldown.
# - P1 Decision/Risk: macOS-only by default (optional email), once-per-day dedup.
DEFAULT_ALERT_PREFERENCES: Final[dict[str, AlertPreferenceInput]] = {
    "ops_wave_failure": AlertPreferenceInput(
        rule_key="ops_wave_failure",
        enabled=True,
        macos_enabled=True,
        email_enabled=True,
        cooldown_minutes=60,
    ),
    "ops_dq_severe": AlertPreferenceInput(
        rule_key="ops_dq_severe",
        enabled=True,
        macos_enabled=True,
        email_enabled=True,
        cooldown_minutes=60,
    ),
    "ops_backup_failure": AlertPreferenceInput(
        rule_key="ops_backup_failure",
        enabled=True,
        macos_enabled=True,
        email_enabled=True,
        cooldown_minutes=60,
    ),
    "ops_disk_low_circuit_breaker": AlertPreferenceInput(
        rule_key="ops_disk_low_circuit_breaker",
        enabled=True,
        macos_enabled=True,
        email_enabled=True,
        cooldown_minutes=60,
    ),
    "ops_intraday_quotes_unavailable": AlertPreferenceInput(
        rule_key="ops_intraday_quotes_unavailable",
        enabled=True,
        macos_enabled=True,
        email_enabled=True,
        cooldown_minutes=60,
    ),
    "decision_wave2_signals_ready": AlertPreferenceInput(
        rule_key="decision_wave2_signals_ready",
        enabled=True,
        macos_enabled=True,
        email_enabled=False,
        cooldown_minutes=0,
    ),
    "decision_preopen_auction_anomaly": AlertPreferenceInput(
        rule_key="decision_preopen_auction_anomaly",
        enabled=True,
        macos_enabled=True,
        email_enabled=False,
        cooldown_minutes=0,
    ),
    "decision_intraday_1r_stop_breach": AlertPreferenceInput(
        rule_key="decision_intraday_1r_stop_breach",
        enabled=True,
        macos_enabled=True,
        email_enabled=False,
        cooldown_minutes=0,
    ),
    "decision_watchlist_entry_breakout": AlertPreferenceInput(
        rule_key="decision_watchlist_entry_breakout",
        enabled=True,
        macos_enabled=True,
        email_enabled=False,
        cooldown_minutes=0,
    ),
    "decision_upcoming_corporate_events_3d": AlertPreferenceInput(
        rule_key="decision_upcoming_corporate_events_3d",
        enabled=True,
        macos_enabled=True,
        email_enabled=False,
        cooldown_minutes=0,
    ),
}

_WORKSTATION_RESEARCH_STATE_DDL: Final[str] = """
CREATE TABLE IF NOT EXISTS strategy_trial_counter (
    strategy_family TEXT PRIMARY KEY,
    trial_count INTEGER NOT NULL DEFAULT 0 CHECK (trial_count >= 0),
    sharpe_samples_json TEXT NOT NULL DEFAULT '[]',
    best_sharpe REAL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS signal_vetoes (
    veto_id TEXT PRIMARY KEY,
    signal_id TEXT NOT NULL,
    strategy_id TEXT NOT NULL,
    signal_date TEXT NOT NULL,
    instrument_id INTEGER NOT NULL,
    ts_code TEXT NOT NULL DEFAULT '',
    direction TEXT NOT NULL CHECK (direction IN ('buy', 'sell')),
    signal_weight REAL NOT NULL CHECK (signal_weight >= 0.0),
    reference_price REAL NOT NULL CHECK (reference_price > 0.0),
    veto_reason_code TEXT NOT NULL,
    veto_tags_json TEXT NOT NULL DEFAULT '[]',
    note TEXT NOT NULL DEFAULT '',
    account_id TEXT,
    created_at TEXT NOT NULL,
    UNIQUE (signal_id, instrument_id)
);

CREATE INDEX IF NOT EXISTS idx_signal_vetoes_date
    ON signal_vetoes (signal_date DESC, strategy_id);

CREATE TABLE IF NOT EXISTS custom_factors (
    factor_id TEXT PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    expression TEXT NOT NULL,
    asset_class TEXT NOT NULL DEFAULT 'stock' CHECK (asset_class IN ('stock', 'etf')),
    category TEXT NOT NULL DEFAULT 'custom',
    description TEXT NOT NULL DEFAULT '',
    tags_json TEXT NOT NULL DEFAULT '[]',
    last_ic REAL,
    last_icir REAL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_custom_factors_updated_at
    ON custom_factors (updated_at DESC);

CREATE TABLE IF NOT EXISTS external_alpha_signals (
    signal_name TEXT PRIMARY KEY,
    storage_path TEXT NOT NULL,
    file_format TEXT NOT NULL CHECK (file_format IN ('parquet', 'csv')),
    asset_class TEXT NOT NULL DEFAULT 'stock' CHECK (asset_class IN ('stock', 'etf')),
    description TEXT NOT NULL DEFAULT '',
    row_count INTEGER NOT NULL DEFAULT 0 CHECK (row_count >= 0),
    instrument_count INTEGER NOT NULL DEFAULT 0 CHECK (instrument_count >= 0),
    min_trade_date TEXT,
    max_trade_date TEXT,
    has_available_at INTEGER NOT NULL DEFAULT 0 CHECK (has_available_at IN (0, 1)),
    checksum_sha256 TEXT NOT NULL DEFAULT '',
    registered_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _parse_optional_date(raw: object) -> date | None:
    if raw is None or raw == "":
        return None
    return date.fromisoformat(str(raw))


def _load_sql_resource(filename: str) -> str:
    return files("ditto_data.state").joinpath(filename).read_text(encoding="utf-8")


def reference_store_migrations() -> tuple[SQLiteMigration, ...]:
    """Return ordered PRAGMA user_version migrations for ``reference.sqlite``."""
    return (
        SQLiteMigration(
            version=1,
            name="initial_reference_master_v1",
            sql=_load_sql_resource("reference_schema.sql"),
        ),
    )


def lake_catalog_migrations() -> tuple[SQLiteMigration, ...]:
    """Return ordered PRAGMA user_version migrations for ``lake_catalog.sqlite``."""
    return (
        SQLiteMigration(
            version=1,
            name="initial_lake_catalog_v1",
            sql=_load_sql_resource("catalog_schema.sql"),
        ),
    )


@contextmanager
def _open_sqlite_path(
    db_path: Path, *, readonly: bool = False
) -> Generator[sqlite3.Connection]:
    if readonly:
        uri = f"{db_path.expanduser().resolve(strict=False).as_uri()}?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=30.0)
    else:
        conn = sqlite3.connect(db_path, timeout=30.0)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA busy_timeout = 15000")
        if not readonly:
            conn.execute("PRAGMA foreign_keys = ON")
        yield conn
    finally:
        conn.close()


def _sqlite_sidecar_bytes(db_path: Path) -> int:
    total = 0
    for suffix in ("", "-wal", "-shm"):
        candidate = Path(f"{db_path}{suffix}")
        if candidate.exists():
            total += candidate.stat().st_size
    return total


class SQLiteDbHandle:
    """Lightweight read-only probe handle for one ADR 0024 SQLite database."""

    def __init__(self, db_path: Path) -> None:
        self._db_path = db_path.expanduser()

    @property
    def db_path(self) -> Path:
        """Return filesystem path of this SQLite database."""
        return self._db_path

    def ping(self) -> bool:
        """Return whether the database is reachable and responds to ``SELECT 1``."""
        try:
            with _open_sqlite_path(self._db_path, readonly=True) as conn:
                conn.execute("SELECT 1")
            return True
        except (OSError, sqlite3.Error):
            return False

    def user_version(self) -> int:
        """Return active ``PRAGMA user_version``."""
        with _open_sqlite_path(self._db_path, readonly=True) as conn:
            return read_sqlite_user_version(conn)

    def journal_mode(self) -> str:
        """Return active SQLite journal mode."""
        with _open_sqlite_path(self._db_path, readonly=True) as conn:
            row = conn.execute("PRAGMA journal_mode").fetchone()
            return str(row[0]) if row is not None else ""

    def table_names(self) -> frozenset[str]:
        """Return user table names present in this SQLite database."""
        with _open_sqlite_path(self._db_path, readonly=True) as conn:
            rows = conn.execute(
                """
                SELECT name FROM sqlite_master
                WHERE type = 'table' AND name NOT LIKE 'sqlite_%'
                """
            ).fetchall()
            return frozenset(str(row["name"]) for row in rows)

    def integrity_check(self) -> str:
        """Execute read-only SQLite ``PRAGMA integrity_check``."""
        with _open_sqlite_path(self._db_path, readonly=True) as conn:
            rows = conn.execute("PRAGMA integrity_check").fetchall()
            messages = [str(row[0]) for row in rows]
            return "ok" if messages == ["ok"] else "; ".join(messages)

    def check_size_budget(
        self,
        *,
        budget_bytes: int = DEFAULT_STATE_SQLITE_BUDGET_BYTES,
    ) -> SQLiteSizeBudgetStatus:
        """Verify this SQLite file + WAL/SHM sidecars stay under ``budget_bytes``."""
        total = _sqlite_sidecar_bytes(self._db_path)
        return SQLiteSizeBudgetStatus(
            total_bytes=total,
            budget_bytes=budget_bytes,
            within_budget=total < budget_bytes,
        )


class StateControlStore:
    """
    ADR 0024 Data Layer v2 coordinating facade over two focused SQLite databases:

    - ``<state_root>/reference/reference.sqlite``: RPO=0 security master & calendar
      (``instrument_master``, ``instrument_alias``, ``trading_calendar``).
    - ``<state_root>/catalog/lake_catalog.sqlite``: rebuildable lake catalog & ops
      metadata (``lake_generations``, ``dataset_watermarks``, ``ingestion_runs``,
      ``dq_anomalies``, ``historical_drift_log``, ``alert_dispatch_log``).
    """

    def __init__(
        self,
        state_root: Path,
        *,
        reference_db_path: Path | None = None,
        catalog_db_path: Path | None = None,
    ) -> None:
        resolved = state_root.expanduser()
        if not resolved.is_absolute():
            msg = f"state_root must be an absolute path, got {state_root!r}"
            raise ValueError(msg)
        self._state_root = resolved
        self._state_root.mkdir(parents=True, exist_ok=True)
        self._reference_db_path = (
            reference_db_path.expanduser()
            if reference_db_path is not None
            else self._state_root / "reference" / "reference.sqlite"
        )
        self._catalog_db_path = (
            catalog_db_path.expanduser()
            if catalog_db_path is not None
            else self._state_root / "catalog" / "lake_catalog.sqlite"
        )
        self._reference_db_path.parent.mkdir(parents=True, exist_ok=True)
        self._catalog_db_path.parent.mkdir(parents=True, exist_ok=True)
        self._checkpoint_path = (
            self._catalog_db_path.parent / _BOOTSTRAP_CHECKPOINT_FILENAME
        )
        self._reference_db = SQLiteDbHandle(self._reference_db_path)
        self._catalog_db = SQLiteDbHandle(self._catalog_db_path)
        self._calendar_lock = threading.Lock()
        self._calendar_local_writes = 0
        self._calendar_cache_sig: (
            tuple[tuple[tuple[int, int] | None, tuple[int, int] | None], int] | None
        ) = None
        self._calendar_all_by_exchange: dict[str, dict[date, bool]] = {}
        self._calendar_open_by_exchange: dict[str, tuple[date, ...]] = {}
        self._ensure_initialized()

    @property
    def state_root(self) -> Path:
        """Return the workstation root directory (``DITTO_STATE_ROOT``)."""
        return self._state_root

    @property
    def reference_db_path(self) -> Path:
        """Return the RPO=0 ``reference/reference.sqlite`` path."""
        return self._reference_db_path

    @property
    def catalog_db_path(self) -> Path:
        """Return the rebuildable ``catalog/lake_catalog.sqlite`` path."""
        return self._catalog_db_path

    @property
    def checkpoint_path(self) -> Path:
        """Return the resumable ``catalog/bootstrap_v2_checkpoint.json`` path."""
        return self._checkpoint_path

    @property
    def reference_db(self) -> SQLiteDbHandle:
        """Return read-only probe handle for ``reference.sqlite``."""
        return self._reference_db

    @property
    def catalog_db(self) -> SQLiteDbHandle:
        """Return read-only probe handle for ``lake_catalog.sqlite``."""
        return self._catalog_db

    @property
    def db_path(self) -> Path:
        """Return the ``catalog/lake_catalog.sqlite`` path."""
        return self._catalog_db_path

    @contextmanager
    def _connect_reference(
        self, *, readonly: bool = False
    ) -> Generator[sqlite3.Connection]:
        with _open_sqlite_path(self._reference_db_path, readonly=readonly) as conn:
            yield conn

    @contextmanager
    def _connect_catalog(
        self, *, readonly: bool = False
    ) -> Generator[sqlite3.Connection]:
        with _open_sqlite_path(self._catalog_db_path, readonly=readonly) as conn:
            yield conn

    def _ensure_initialized(self) -> None:
        with self._connect_reference() as conn:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("PRAGMA synchronous = NORMAL")
            run_sqlite_migrations(conn, reference_store_migrations())
        with self._connect_catalog() as conn:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("PRAGMA synchronous = NORMAL")
            run_sqlite_migrations(conn, lake_catalog_migrations())

    def ping(self) -> bool:
        """Return whether both ``reference.sqlite`` and ``lake_catalog.sqlite`` live."""
        return self._reference_db.ping() and self._catalog_db.ping()

    def user_version(self) -> int:
        """Return active ``PRAGMA user_version`` of ``lake_catalog.sqlite``."""
        return self._catalog_db.user_version()

    def journal_mode(self) -> str:
        """Return active SQLite journal mode of ``lake_catalog.sqlite``."""
        return self._catalog_db.journal_mode()

    def table_names(self) -> frozenset[str]:
        """Return union of user table names across reference and catalog DBs."""
        return self._reference_db.table_names() | self._catalog_db.table_names()

    def integrity_check(self) -> str:
        """Execute read-only SQLite ``PRAGMA integrity_check`` across both stores."""
        ref_status = self._reference_db.integrity_check()
        cat_status = self._catalog_db.integrity_check()
        if ref_status == "ok" and cat_status == "ok":
            return "ok"
        parts: list[str] = []
        if ref_status != "ok":
            parts.append(f"reference.sqlite: {ref_status}")
        if cat_status != "ok":
            parts.append(f"lake_catalog.sqlite: {cat_status}")
        return "; ".join(parts)

    def check_size_budget(
        self,
        *,
        budget_bytes: int = DEFAULT_STATE_SQLITE_BUDGET_BYTES,
    ) -> SQLiteSizeBudgetStatus:
        """Verify reference + catalog SQLite + WAL/SHM stay under 50 MB."""
        total = _sqlite_sidecar_bytes(self._reference_db_path) + _sqlite_sidecar_bytes(
            self._catalog_db_path
        )
        return SQLiteSizeBudgetStatus(
            total_bytes=total,
            budget_bytes=budget_bytes,
            within_budget=total < budget_bytes,
        )

    # ------------------------------------------------------------------
    # Trading Calendar (with precomputed session_ordinal / prev / next)
    # ------------------------------------------------------------------

    def upsert_trading_calendar(
        self,
        exchange: str,
        days: Iterable[tuple[date, bool]],
    ) -> int:
        """Upsert calendar days and recompute ordinal/prev_open/next_open."""
        incoming = {day.isoformat(): 1 if is_open else 0 for day, is_open in days}
        if not incoming:
            return 0
        with self._connect_reference() as conn:
            existing = {
                str(row["trade_date"]): int(row["is_open"])
                for row in conn.execute(
                    """
                    SELECT trade_date, is_open
                    FROM trading_calendar
                    WHERE exchange = ?
                    """,
                    (exchange,),
                ).fetchall()
            }
            merged = {**existing, **incoming}
            sorted_dates = sorted(merged)
            open_dates = [d for d in sorted_dates if merged[d] == 1]

            ordinal_map = {d: idx + 1 for idx, d in enumerate(open_dates)}
            payload: list[tuple[str, str, int, int | None, str | None, str | None]] = []
            for day_str in sorted_dates:
                is_open_flag = merged[day_str]
                left_idx = bisect_left(open_dates, day_str)
                right_idx = bisect_right(open_dates, day_str)
                prev_open = open_dates[left_idx - 1] if left_idx > 0 else None
                next_open = (
                    open_dates[right_idx] if right_idx < len(open_dates) else None
                )
                payload.append(
                    (
                        exchange,
                        day_str,
                        is_open_flag,
                        ordinal_map.get(day_str),
                        prev_open,
                        next_open,
                    )
                )

            with conn:
                conn.executemany(
                    """
                    INSERT INTO trading_calendar (
                        exchange, trade_date, is_open,
                        session_ordinal, prev_open_date, next_open_date
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT(exchange, trade_date) DO UPDATE SET
                        is_open = excluded.is_open,
                        session_ordinal = excluded.session_ordinal,
                        prev_open_date = excluded.prev_open_date,
                        next_open_date = excluded.next_open_date
                    """,
                    payload,
                )
        with self._calendar_lock:
            self._calendar_local_writes += 1
            self._calendar_cache_sig = None
        return len(incoming)

    def _calendar_file_signature(
        self,
    ) -> tuple[tuple[int, int] | None, tuple[int, int] | None]:
        """Return lightweight ``(mtime_ns, size)`` signature for DB + WAL files."""
        try:
            db_st = self._reference_db_path.stat()
            db_sig: tuple[int, int] | None = (db_st.st_mtime_ns, db_st.st_size)
        except OSError:
            db_sig = None
        wal_path = Path(f"{self._reference_db_path}-wal")
        try:
            wal_st = wal_path.stat()
            # A 0-byte WAL created when opening a readonly connection holds zero
            # committed frames; treat it as equivalent to no WAL so readonly opens
            # do not spuriously invalidate the snapshot signature.
            wal_sig: tuple[int, int] | None = (
                (wal_st.st_mtime_ns, wal_st.st_size) if wal_st.st_size > 0 else None
            )
        except OSError:
            wal_sig = None
        return (db_sig, wal_sig)

    def _get_calendar_snapshot(
        self,
    ) -> tuple[dict[str, dict[date, bool]], dict[str, tuple[date, ...]]]:
        """
        Return an mtime-validated in-memory snapshot of ``trading_calendar``.

        Avoids opening/closing thousands of short-lived SQLite connections
        during multi-year PIT queries and backtests while immediately
        observing both in-process ``upsert_trading_calendar`` calls and
        external WAL commits.
        """
        with self._calendar_lock:
            sig_before = (self._calendar_file_signature(), self._calendar_local_writes)
            if self._calendar_cache_sig == sig_before:
                return (
                    self._calendar_all_by_exchange,
                    self._calendar_open_by_exchange,
                )
            with self._connect_reference(readonly=True) as conn:
                rows = conn.execute(
                    """
                    SELECT exchange, trade_date, is_open
                    FROM trading_calendar
                    ORDER BY exchange ASC, trade_date ASC
                    """
                ).fetchall()
            all_by_ex: dict[str, dict[date, bool]] = {}
            open_lists: dict[str, list[date]] = {}
            for row in rows:
                ex = str(row["exchange"])
                d = date.fromisoformat(str(row["trade_date"]))
                is_open = bool(row["is_open"])
                all_by_ex.setdefault(ex, {})[d] = is_open
                if is_open:
                    open_lists.setdefault(ex, []).append(d)
            open_by_ex = {ex: tuple(days) for ex, days in open_lists.items()}
            sig_after = (self._calendar_file_signature(), self._calendar_local_writes)
            self._calendar_all_by_exchange = all_by_ex
            self._calendar_open_by_exchange = open_by_ex
            # Only stamp the cache if no concurrent WAL/local write happened
            # during the read; otherwise leave sig invalidated so next call reloads.
            self._calendar_cache_sig = sig_before if sig_after == sig_before else None
            return all_by_ex, open_by_ex

    @staticmethod
    def _resolve_cached_exchange(
        all_by_ex: Mapping[str, Mapping[date, bool]],
        exchange: str,
    ) -> str:
        if exchange not in _CN_SHARED_CALENDAR_EXCHANGES:
            return exchange
        return exchange if all_by_ex.get(exchange) else "SSE"

    @staticmethod
    def _resolve_calendar_exchange(conn: sqlite3.Connection, exchange: str) -> str:
        """
        Resolve effective calendar exchange key.

        A-share exchanges (SSE/SZSE/BSE) share identical trading sessions and
        ``bootstrap_v2`` seeds ``SSE``. When ``exchange in {"SZSE", "BSE"}``
        has zero rows in ``trading_calendar``, transparently fall back to
        ``"SSE"`` while preserving explicit per-exchange rows if seeded.
        """
        if exchange not in _CN_SHARED_CALENDAR_EXCHANGES:
            return exchange
        row = conn.execute(
            "SELECT 1 FROM trading_calendar WHERE exchange = ? LIMIT 1",
            (exchange,),
        ).fetchone()
        return exchange if row is not None else "SSE"

    def _load_open_days(self, exchange: str = "SSE") -> list[date]:
        all_by_ex, open_by_ex = self._get_calendar_snapshot()
        effective_exchange = self._resolve_cached_exchange(all_by_ex, exchange)
        return list(open_by_ex.get(effective_exchange, ()))

    def is_trading_day(self, day: date, *, exchange: str = "SSE") -> bool:
        """Return whether ``day`` is open (fail-closed if unrecorded)."""
        all_by_ex, _ = self._get_calendar_snapshot()
        effective_exchange = self._resolve_cached_exchange(all_by_ex, exchange)
        exchange_days = all_by_ex.get(effective_exchange)
        if exchange_days is None or day not in exchange_days:
            msg = (
                f"Trading calendar has no record for {day.isoformat()} "
                f"(exchange={exchange})"
            )
            raise LookupError(msg)
        return exchange_days[day]

    def next_trading_day(self, day: date, *, exchange: str = "SSE") -> date:
        """Return the first open trading day strictly after ``day``."""
        all_by_ex, open_by_ex = self._get_calendar_snapshot()
        effective_exchange = self._resolve_cached_exchange(all_by_ex, exchange)
        open_days = open_by_ex.get(effective_exchange, ())
        idx = bisect_right(open_days, day)
        if idx >= len(open_days):
            msg = (
                f"No open trading day strictly after {day.isoformat()} "
                f"(exchange={exchange})"
            )
            raise LookupError(msg)
        return open_days[idx]

    def on_or_next_trading_day(self, day: date, *, exchange: str = "SSE") -> date:
        """Return ``day`` if open, else the first open trading day after ``day``."""
        all_by_ex, open_by_ex = self._get_calendar_snapshot()
        effective_exchange = self._resolve_cached_exchange(all_by_ex, exchange)
        open_days = open_by_ex.get(effective_exchange, ())
        idx = bisect_left(open_days, day)
        if idx >= len(open_days):
            msg = (
                f"No open trading day on or after {day.isoformat()} "
                f"(exchange={exchange})"
            )
            raise LookupError(msg)
        return open_days[idx]

    def prev_trading_day(self, day: date, *, exchange: str = "SSE") -> date:
        """Return the latest open trading day strictly before ``day``."""
        all_by_ex, open_by_ex = self._get_calendar_snapshot()
        effective_exchange = self._resolve_cached_exchange(all_by_ex, exchange)
        open_days = open_by_ex.get(effective_exchange, ())
        idx = bisect_left(open_days, day) - 1
        if idx < 0:
            msg = (
                f"No open trading day strictly before {day.isoformat()} "
                f"(exchange={exchange})"
            )
            raise LookupError(msg)
        return open_days[idx]

    def offset_trading_days(
        self,
        day: date,
        offset: int,
        *,
        exchange: str = "SSE",
    ) -> date:
        """Advance or step back by ``offset`` open trading sessions from ``day``."""
        all_by_ex, open_by_ex = self._get_calendar_snapshot()
        effective_exchange = self._resolve_cached_exchange(all_by_ex, exchange)
        open_days = open_by_ex.get(effective_exchange, ())
        if not open_days:
            msg = f"Trading calendar is empty for exchange={exchange}"
            raise LookupError(msg)
        if offset == 0:
            idx = bisect_left(open_days, day)
            if idx >= len(open_days):
                msg = (
                    f"No open trading day on or after {day.isoformat()} "
                    f"(exchange={exchange})"
                )
                raise LookupError(msg)
            return open_days[idx]
        if offset > 0:
            idx = bisect_left(open_days, day)
            # If day is open, +1 is next open session; if closed, first open > day.
            target_idx = (
                idx + offset
                if idx < len(open_days) and open_days[idx] == day
                else idx + offset - 1
            )
        else:
            idx = bisect_left(open_days, day)
            target_idx = idx + offset
        if target_idx < 0 or target_idx >= len(open_days):
            msg = (
                f"Trading calendar cannot offset {day.isoformat()} by {offset} "
                f"sessions (exchange={exchange})"
            )
            raise LookupError(msg)
        return open_days[target_idx]

    def calendar_bounds(
        self, *, exchange: str = "SSE"
    ) -> tuple[date | None, date | None]:
        """Return ``(min_open_date, max_open_date)`` recorded in the calendar."""
        all_by_ex, open_by_ex = self._get_calendar_snapshot()
        effective_exchange = self._resolve_cached_exchange(all_by_ex, exchange)
        open_days = open_by_ex.get(effective_exchange, ())
        if not open_days:
            return None, None
        return open_days[0], open_days[-1]

    def list_trading_days(
        self,
        start: date | str,
        end: date | str,
        *,
        exchange: str = "SSE",
    ) -> list[date]:
        """Return all open trading dates in ``[start, end]`` sorted ascending."""
        start_d = start if isinstance(start, date) else date.fromisoformat(str(start))
        end_d = end if isinstance(end, date) else date.fromisoformat(str(end))
        if end_d < start_d:
            return []
        all_by_ex, open_by_ex = self._get_calendar_snapshot()
        effective_exchange = self._resolve_cached_exchange(all_by_ex, exchange)
        open_days = open_by_ex.get(effective_exchange, ())
        lo = bisect_left(open_days, start_d)
        hi = bisect_right(open_days, end_d)
        return list(open_days[lo:hi])

    def list_calendar_range(
        self,
        start: date | str,
        end: date | str,
        *,
        exchange: str = "SSE",
    ) -> list[dict[str, object]]:
        """Return all calendar rows (open & closed) in ``[start, end]``."""
        start_s = start.isoformat() if isinstance(start, date) else str(start)
        end_s = end.isoformat() if isinstance(end, date) else str(end)
        with self._connect_reference(readonly=True) as conn:
            effective_exchange = self._resolve_calendar_exchange(conn, exchange)
            rows = conn.execute(
                """
                SELECT exchange, trade_date, is_open, session_ordinal,
                       prev_open_date, next_open_date
                FROM trading_calendar
                WHERE exchange = ? AND trade_date >= ? AND trade_date <= ?
                ORDER BY trade_date ASC
                """,
                (effective_exchange, start_s, end_s),
            ).fetchall()
        return [
            {
                "exchange": str(row["exchange"]),
                "trade_date": str(row["trade_date"]),
                "is_open": bool(row["is_open"]),
                "session_ordinal": row["session_ordinal"],
                "prev_open_date": row["prev_open_date"],
                "next_open_date": row["next_open_date"],
            }
            for row in rows
        ]

    # ------------------------------------------------------------------
    # Instruments & Aliases
    # ------------------------------------------------------------------

    def upsert_instruments(self, rows: Iterable[InstrumentMasterRow]) -> int:
        """Upsert instrument master rows."""
        now = _now_iso()
        items = [
            (
                row.instrument_id,
                row.ts_code,
                row.ticker,
                row.name,
                row.asset_class,
                row.exchange,
                row.board,
                row.list_date.isoformat() if row.list_date else None,
                row.delist_date.isoformat() if row.delist_date else None,
                1 if row.is_active else 0,
                row.etf_category,
                row.settlement_cycle,
                row.limit_pct,
                row.nav_lag_days,
                now,
            )
            for row in rows
        ]
        if not items:
            return 0
        with self._connect_reference() as conn, conn:
            conn.executemany(
                """
                INSERT INTO instrument_master (
                    instrument_id, ts_code, ticker, name, asset_class, exchange, board,
                    list_date, delist_date, is_active, etf_category, settlement_cycle,
                    limit_pct, nav_lag_days, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(instrument_id) DO UPDATE SET
                    ts_code = excluded.ts_code,
                    ticker = excluded.ticker,
                    name = excluded.name,
                    asset_class = excluded.asset_class,
                    exchange = excluded.exchange,
                    board = excluded.board,
                    list_date = excluded.list_date,
                    delist_date = excluded.delist_date,
                    is_active = excluded.is_active,
                    etf_category = excluded.etf_category,
                    settlement_cycle = excluded.settlement_cycle,
                    limit_pct = excluded.limit_pct,
                    nav_lag_days = excluded.nav_lag_days,
                    updated_at = excluded.updated_at
                """,
                items,
            )
        return len(items)

    def upsert_alias(
        self,
        *,
        instrument_id: int,
        source: str,
        alias_code: str,
        effective_from: date,
        effective_to: date | None = None,
    ) -> None:
        """Record a half-open ``[effective_from, effective_to)`` ticker alias."""
        with self._connect_reference() as conn, conn:
            conn.execute(
                """
                INSERT INTO instrument_alias (
                    instrument_id, source, alias_code, effective_from, effective_to
                ) VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(source, alias_code, effective_from) DO UPDATE SET
                    instrument_id = excluded.instrument_id,
                    effective_to = excluded.effective_to
                """,
                (
                    instrument_id,
                    source,
                    alias_code,
                    effective_from.isoformat(),
                    effective_to.isoformat() if effective_to else None,
                ),
            )

    def list_alias_map(self, *, source: str = "tushare") -> dict[str, str]:
        """Return ``{alias_code: canonical_ts_code}`` for ``source``."""
        with self._connect_reference(readonly=True) as conn:
            rows = conn.execute(
                """
                SELECT a.alias_code, m.ts_code
                FROM instrument_alias AS a
                INNER JOIN instrument_master AS m
                    ON m.instrument_id = a.instrument_id
                WHERE a.source = ?
                ORDER BY a.effective_from ASC
                """,
                (source,),
            ).fetchall()
        return {str(row["alias_code"]): str(row["ts_code"]) for row in rows}

    def resolve_instrument_id(
        self,
        code: str,
        *,
        as_of_date: date | None = None,
        source: str = "tushare",
    ) -> int | None:
        """Resolve canonical ``ts_code`` or PIT alias to stable ``instrument_id``."""
        with self._connect_reference(readonly=True) as conn:
            if as_of_date is not None:
                day_str = as_of_date.isoformat()
                alias_row = conn.execute(
                    """
                    SELECT instrument_id FROM instrument_alias
                    WHERE source = ? AND alias_code = ?
                      AND effective_from <= ?
                      AND (effective_to IS NULL OR effective_to > ?)
                    ORDER BY effective_from DESC LIMIT 1
                    """,
                    (source, code, day_str, day_str),
                ).fetchone()
                if alias_row is not None:
                    return int(alias_row["instrument_id"])
            direct = conn.execute(
                "SELECT instrument_id FROM instrument_master WHERE ts_code = ?",
                (code,),
            ).fetchone()
            if direct is not None:
                return int(direct["instrument_id"])
            if as_of_date is None:
                alias_row = conn.execute(
                    """
                    SELECT instrument_id FROM instrument_alias
                    WHERE source = ? AND alias_code = ?
                    ORDER BY effective_from DESC LIMIT 1
                    """,
                    (source, code),
                ).fetchone()
                if alias_row is not None:
                    return int(alias_row["instrument_id"])
        return None

    def exchange_counts(
        self,
        *,
        asset_class: str | None = None,
        is_active: bool | None = None,
        search: str | None = None,
    ) -> dict[str, int]:
        """Return server-side aggregated instrument counts grouped by exchange."""
        active_flag = None if is_active is None else (1 if is_active else 0)
        like_val = f"%{search}%" if search else None
        with self._connect_reference(readonly=True) as conn:
            rows = conn.execute(
                """
                SELECT exchange, COUNT(*) AS cnt
                FROM instrument_master
                WHERE (? IS NULL OR asset_class = ?)
                  AND (? IS NULL OR is_active = ?)
                  AND (
                      ? IS NULL
                      OR ticker LIKE ?
                      OR name LIKE ?
                      OR ts_code LIKE ?
                  )
                GROUP BY exchange
                ORDER BY exchange ASC
                """,
                (
                    asset_class,
                    asset_class,
                    active_flag,
                    active_flag,
                    like_val,
                    like_val,
                    like_val,
                    like_val,
                ),
            ).fetchall()
        return {str(row["exchange"]): int(row["cnt"]) for row in rows}

    def get_instrument(self, instrument_id: int) -> InstrumentMasterRow | None:
        """Read one instrument master row by ``instrument_id``."""
        if isinstance(instrument_id, bool):
            return None
        iid = int(instrument_id)
        if not is_sqlite_int64(iid):
            return None
        with self._connect_reference(readonly=True) as conn:
            row = conn.execute(
                "SELECT * FROM instrument_master WHERE instrument_id = ?",
                (iid,),
            ).fetchone()
        return self._row_to_instrument(row) if row is not None else None

    def list_instruments(
        self,
        *,
        asset_class: str | None = None,
        exchange: str | None = None,
        is_active: bool | None = None,
        search: str | None = None,
        instrument_ids: Iterable[int] | None = None,
        limit: int | None = None,
        offset: int = 0,
    ) -> list[InstrumentMasterRow]:
        """Query ``instrument_master`` with optional filters and pagination."""
        if limit is None:
            limit_val = -1
            offset_val = 0
        else:
            if isinstance(limit, bool) or isinstance(offset, bool):
                return []
            limit_val = int(limit)
            offset_val = int(offset)
            if not is_sqlite_int64(limit_val) or not is_sqlite_int64(offset_val):
                return []
        ids_json: str | None = None
        if instrument_ids is not None:
            id_list = [
                int(i)
                for i in instrument_ids
                if not isinstance(i, bool) and is_sqlite_int64(int(i))
            ]
            if not id_list:
                return []
            ids_json = json.dumps(id_list)
        active_flag = None if is_active is None else (1 if is_active else 0)
        like_val = f"%{search}%" if search else None
        sql = """
            SELECT * FROM instrument_master
            WHERE (? IS NULL OR asset_class = ?)
              AND (? IS NULL OR exchange = ?)
              AND (? IS NULL OR is_active = ?)
              AND (
                  ? IS NULL
                  OR ticker LIKE ?
                  OR name LIKE ?
                  OR ts_code LIKE ?
              )
              AND (
                  ? IS NULL
                  OR instrument_id IN (SELECT value FROM json_each(?))
              )
            ORDER BY instrument_id ASC
            LIMIT ? OFFSET ?
        """
        params: tuple[object, ...] = (
            asset_class,
            asset_class,
            exchange,
            exchange,
            active_flag,
            active_flag,
            like_val,
            like_val,
            like_val,
            like_val,
            ids_json,
            ids_json,
            limit_val,
            offset_val,
        )
        with self._connect_reference(readonly=True) as conn:
            rows = conn.execute(sql, params).fetchall()
        return [self._row_to_instrument(row) for row in rows]

    def get_ts_codes_by_ids(self, instrument_ids: Iterable[int]) -> dict[int, str]:
        """Map ``instrument_id -> ts_code`` for a batch of instruments."""
        id_list = [
            int(i)
            for i in instrument_ids
            if not isinstance(i, bool) and is_sqlite_int64(int(i))
        ]
        if not id_list:
            return {}
        ids_json = json.dumps(id_list)
        with self._connect_reference(readonly=True) as conn:
            rows = conn.execute(
                """
                SELECT instrument_id, ts_code
                FROM instrument_master
                WHERE instrument_id IN (SELECT value FROM json_each(?))
                """,
                (ids_json,),
            ).fetchall()
        return {int(row["instrument_id"]): str(row["ts_code"]) for row in rows}

    def list_instrument_dq_anomalies(
        self,
        instrument_id: int,
        *,
        disposition: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, object]]:
        """List DQ anomaly records for a single ``instrument_id``."""
        if isinstance(instrument_id, bool) or isinstance(limit, bool):
            return []
        iid = int(instrument_id)
        limit_val = int(limit)
        if not is_sqlite_int64(iid) or not is_sqlite_int64(limit_val):
            return []
        with self._connect_catalog(readonly=True) as conn:
            rows = conn.execute(
                """
                SELECT anomaly_id, dataset_key, trade_date, instrument_id, ts_code,
                       severity, rule_code, reason, disposition, detected_at,
                       resolved_at
                FROM dq_anomalies
                WHERE instrument_id = ?
                  AND (? IS NULL OR disposition = ?)
                ORDER BY detected_at DESC, anomaly_id DESC
                LIMIT ?
                """,
                (iid, disposition, disposition, limit_val),
            ).fetchall()
        return [dict(row) for row in rows]

    @staticmethod
    def _coerce_asset_class(
        raw: object,
    ) -> Literal["stock", "etf", "index", "futures"]:
        value = str(raw)
        if value == "stock":
            return "stock"
        if value == "etf":
            return "etf"
        if value == "index":
            return "index"
        if value == "futures":
            return "futures"
        msg = f"Unexpected asset_class in instrument_master: {value!r}"
        raise ValueError(msg)

    @staticmethod
    def _row_to_instrument(row: sqlite3.Row) -> InstrumentMasterRow:
        return InstrumentMasterRow(
            instrument_id=int(row["instrument_id"]),
            ts_code=str(row["ts_code"]),
            ticker=str(row["ticker"]),
            name=str(row["name"]),
            asset_class=StateControlStore._coerce_asset_class(row["asset_class"]),
            exchange=str(row["exchange"]),
            board=str(row["board"]) if row["board"] is not None else None,
            list_date=_parse_optional_date(row["list_date"]),
            delist_date=_parse_optional_date(row["delist_date"]),
            is_active=bool(row["is_active"]),
            etf_category=str(row["etf_category"])
            if row["etf_category"] is not None
            else None,
            settlement_cycle=int(row["settlement_cycle"])
            if row["settlement_cycle"] is not None
            else None,
            limit_pct=float(row["limit_pct"]) if row["limit_pct"] is not None else None,
            nav_lag_days=int(row["nav_lag_days"])
            if row["nav_lag_days"] is not None
            else None,
        )

    # ------------------------------------------------------------------
    # Atomic Lake Generation + Watermark + Drift + Run Commit
    # ------------------------------------------------------------------

    def commit_lake_write(self, record: LakeCommitRecord) -> int:
        """Atomically record a Parquet commit: increment generation + watermark."""
        now = _now_iso()
        with self._connect_catalog() as conn, conn:
            cursor = conn.execute(
                """
                INSERT INTO lake_generations (
                    dataset_key, partition_key, row_count,
                    checksum_sha256, source, committed_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    record.dataset_key,
                    record.partition_key,
                    record.row_count,
                    record.checksum_sha256,
                    record.source,
                    now,
                ),
            )
            generation_id = int(cursor.lastrowid or 0)
            existing_wm = conn.execute(
                """
                SELECT latest_business_date
                FROM dataset_watermarks
                WHERE dataset_key = ?
                """,
                (record.dataset_key,),
            ).fetchone()
            effective_latest: str | None
            if record.source == "doctor_reconcile":
                effective_latest = (
                    record.latest_business_date.isoformat()
                    if record.latest_business_date is not None
                    else None
                )
            elif record.latest_business_date is None:
                effective_latest = (
                    str(existing_wm["latest_business_date"])
                    if existing_wm is not None and existing_wm["latest_business_date"]
                    else None
                )
            else:
                incoming_iso = record.latest_business_date.isoformat()
                prev_iso = (
                    str(existing_wm["latest_business_date"])
                    if existing_wm is not None and existing_wm["latest_business_date"]
                    else None
                )
                effective_latest = (
                    max(prev_iso, incoming_iso)
                    if prev_iso is not None
                    else incoming_iso
                )

            total_rows_row = conn.execute(
                """
                SELECT COALESCE(SUM(g.row_count), 0) AS total_rows
                FROM lake_generations AS g
                INNER JOIN (
                    SELECT partition_key, MAX(lake_generation_id) AS max_gen
                    FROM lake_generations
                    WHERE dataset_key = ?
                    GROUP BY partition_key
                ) AS latest
                    ON g.partition_key = latest.partition_key
                   AND g.lake_generation_id = latest.max_gen
                WHERE g.dataset_key = ?
                """,
                (record.dataset_key, record.dataset_key),
            ).fetchone()
            dataset_total_rows = (
                int(total_rows_row["total_rows"])
                if total_rows_row is not None
                else record.row_count
            )

            conn.execute(
                """
                INSERT INTO dataset_watermarks (
                    dataset_key, wave, latest_business_date, row_count,
                    lake_generation_id, status, source, degraded_reason,
                    optional_skip, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(dataset_key) DO UPDATE SET
                    wave = excluded.wave,
                    latest_business_date = excluded.latest_business_date,
                    row_count = excluded.row_count,
                    lake_generation_id = excluded.lake_generation_id,
                    status = excluded.status,
                    source = excluded.source,
                    degraded_reason = excluded.degraded_reason,
                    optional_skip = excluded.optional_skip,
                    updated_at = excluded.updated_at
                """,
                (
                    record.dataset_key,
                    record.wave,
                    effective_latest,
                    dataset_total_rows,
                    generation_id,
                    record.status,
                    record.source,
                    record.degraded_reason,
                    1 if record.optional_skip else 0,
                    now,
                ),
            )
            if record.drift_counts is not None:
                added, removed, modified = record.drift_counts
                min_d, max_d = record.drift_date_range
                conn.execute(
                    """
                    INSERT INTO historical_drift_log (
                        dataset_key, partition_key, business_date_min,
                        business_date_max, rows_added, rows_removed,
                        rows_modified, sample_keys_json, recorded_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        record.dataset_key,
                        record.partition_key,
                        min_d.isoformat() if min_d else None,
                        max_d.isoformat() if max_d else None,
                        added,
                        removed,
                        modified,
                        json.dumps(list(record.drift_sample_keys), ensure_ascii=False),
                        now,
                    ),
                )
            if record.run_id is not None:
                run_status: RunStatus = (
                    "degraded" if record.status == "degraded" else "success"
                )
                conn.execute(
                    """
                    INSERT INTO ingestion_runs (
                        run_id, wave, dataset_key, target_date, status, source,
                        rows_fetched, rows_written, duration_ms, error_message,
                        started_at, finished_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(run_id) DO UPDATE SET
                        status = excluded.status,
                        rows_fetched = excluded.rows_fetched,
                        rows_written = excluded.rows_written,
                        duration_ms = excluded.duration_ms,
                        error_message = excluded.error_message,
                        finished_at = excluded.finished_at
                    """,
                    (
                        record.run_id,
                        record.wave,
                        record.dataset_key,
                        (
                            record.target_date.isoformat()
                            if record.target_date
                            else effective_latest
                        ),
                        run_status,
                        record.source,
                        (
                            record.row_count
                            if record.rows_fetched is None
                            else record.rows_fetched
                        ),
                        record.row_count,
                        record.duration_ms,
                        record.degraded_reason,
                        now,
                        now,
                    ),
                )
        return generation_id

    def record_ingestion_run(self, record: IngestionRunInput) -> str:
        """Record an ingestion run without advancing business watermark."""
        resolved_run_id = record.run_id or uuid.uuid4().hex
        now = _now_iso()
        with self._connect_catalog() as conn, conn:
            conn.execute(
                """
                INSERT INTO ingestion_runs (
                    run_id, wave, dataset_key, target_date, status, source,
                    rows_fetched, rows_written, duration_ms, error_message,
                    started_at, finished_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(run_id) DO UPDATE SET
                    status = excluded.status,
                    rows_fetched = excluded.rows_fetched,
                    rows_written = excluded.rows_written,
                    duration_ms = excluded.duration_ms,
                    error_message = excluded.error_message,
                    finished_at = excluded.finished_at
                """,
                (
                    resolved_run_id,
                    record.wave,
                    record.dataset_key,
                    record.target_date.isoformat() if record.target_date else None,
                    record.status,
                    record.source,
                    record.rows_fetched,
                    record.rows_written,
                    record.duration_ms,
                    record.error_message,
                    now,
                    now,
                ),
            )
            if record.update_watermark_status is not None:
                existing = conn.execute(
                    """
                    SELECT latest_business_date, row_count,
                           lake_generation_id, optional_skip
                    FROM dataset_watermarks
                    WHERE dataset_key = ?
                    """,
                    (record.dataset_key,),
                ).fetchone()
                prev_date = existing["latest_business_date"] if existing else None
                prev_rows = int(existing["row_count"]) if existing else 0
                prev_gen = int(existing["lake_generation_id"]) if existing else 0
                prev_skip = (
                    int(existing["optional_skip"])
                    if existing and record.optional_skip is None
                    else (1 if record.optional_skip else 0)
                )
                conn.execute(
                    """
                    INSERT INTO dataset_watermarks (
                        dataset_key, wave, latest_business_date, row_count,
                        lake_generation_id, status, source, degraded_reason,
                        optional_skip, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(dataset_key) DO UPDATE SET
                        wave = excluded.wave,
                        status = excluded.status,
                        source = excluded.source,
                        degraded_reason = excluded.degraded_reason,
                        optional_skip = excluded.optional_skip,
                        updated_at = excluded.updated_at
                    """,
                    (
                        record.dataset_key,
                        record.wave,
                        prev_date,
                        prev_rows,
                        prev_gen,
                        record.update_watermark_status,
                        record.source,
                        record.error_message,
                        prev_skip,
                        now,
                    ),
                )
        return resolved_run_id

    def latest_generation_id(
        self,
        dataset_key: str | None = None,
        *,
        partition_key: str | None = None,
    ) -> int:
        """Return latest ``lake_generation_id`` globally, per dataset, or partition."""
        with self._connect_catalog(readonly=True) as conn:
            row = conn.execute(
                """
                SELECT COALESCE(MAX(lake_generation_id), 0) AS max_gen
                FROM lake_generations
                WHERE (? IS NULL OR dataset_key = ?)
                  AND (? IS NULL OR partition_key = ?)
                """,
                (dataset_key, dataset_key, partition_key, partition_key),
            ).fetchone()
        return int(row["max_gen"]) if row is not None else 0

    def latest_partition_generation(
        self,
        dataset_key: str,
        partition_key: str,
    ) -> LakeGenerationRow | None:
        """Return latest committed generation row for one ``(dataset, partition)``."""
        with self._connect_catalog(readonly=True) as conn:
            row = conn.execute(
                """
                SELECT lake_generation_id, dataset_key, partition_key,
                       row_count, checksum_sha256, source, committed_at
                FROM lake_generations
                WHERE dataset_key = ? AND partition_key = ?
                ORDER BY lake_generation_id DESC
                LIMIT 1
                """,
                (dataset_key, partition_key),
            ).fetchone()
        if row is None:
            return None
        return LakeGenerationRow(
            lake_generation_id=int(row["lake_generation_id"]),
            dataset_key=str(row["dataset_key"]),
            partition_key=str(row["partition_key"]),
            row_count=int(row["row_count"]),
            checksum_sha256=str(row["checksum_sha256"]),
            source=str(row["source"]),
            committed_at=str(row["committed_at"]),
        )

    def partition_generations(self, dataset_key: str) -> dict[str, int]:
        """Return ``{partition_key: max_lake_generation_id}`` for cache refresh."""
        with self._connect_catalog(readonly=True) as conn:
            rows = conn.execute(
                """
                SELECT partition_key, MAX(lake_generation_id) AS max_gen
                FROM lake_generations
                WHERE dataset_key = ?
                GROUP BY partition_key
                """,
                (dataset_key,),
            ).fetchall()
        return {str(row["partition_key"]): int(row["max_gen"]) for row in rows}

    def latest_partition_checksums(self, dataset_key: str) -> dict[str, str]:
        """Return latest committed SHA-256 checksum per partition for a dataset."""
        with self._connect_catalog(readonly=True) as conn:
            rows = conn.execute(
                """
                SELECT g.partition_key, g.checksum_sha256
                FROM lake_generations AS g
                INNER JOIN (
                    SELECT partition_key, MAX(lake_generation_id) AS max_gen
                    FROM lake_generations
                    WHERE dataset_key = ?
                    GROUP BY partition_key
                ) AS latest
                    ON g.partition_key = latest.partition_key
                   AND g.lake_generation_id = latest.max_gen
                WHERE g.dataset_key = ?
                """,
                (dataset_key, dataset_key),
            ).fetchall()
        return {str(row["partition_key"]): str(row["checksum_sha256"]) for row in rows}

    def load_bootstrap_checkpoint(self) -> set[str]:
        """Load persisted completed bootstrap partition tokens from ``catalog/``."""
        checkpoint_path = self._checkpoint_path
        if not checkpoint_path.exists():
            return set()
        raw_obj: object = orjson.loads(checkpoint_path.read_bytes())
        if not isinstance(raw_obj, dict):
            return set()
        raw_dict = cast(dict[str, object], raw_obj)
        items = raw_dict.get("completed")
        if not isinstance(items, list):
            return set()
        return {str(item) for item in cast(list[object], items)}

    def save_bootstrap_checkpoint(self, completed: Iterable[str]) -> None:
        """Atomically persist completed bootstrap partition tokens in ``catalog/``."""
        checkpoint_path = self._checkpoint_path
        checkpoint_path.parent.mkdir(parents=True, exist_ok=True)
        payload = orjson.dumps({"completed": sorted(set(completed))})
        fd, tmp_name = tempfile.mkstemp(
            dir=checkpoint_path.parent,
            prefix=f".{_BOOTSTRAP_CHECKPOINT_FILENAME}.",
            suffix=".tmp",
        )
        os.close(fd)
        tmp_path = Path(tmp_name)
        try:
            tmp_path.write_bytes(payload)
            tmp_path.replace(checkpoint_path)
        finally:
            tmp_path.unlink(missing_ok=True)

    def clear_bootstrap_checkpoint(self) -> None:
        """Delete the bootstrap checkpoint file if present."""
        self._checkpoint_path.unlink(missing_ok=True)

    def get_watermark(self, dataset_key: str) -> DatasetWatermarkRow | None:
        """Read one dataset watermark row."""
        with self._connect_catalog(readonly=True) as conn:
            row = conn.execute(
                "SELECT * FROM dataset_watermarks WHERE dataset_key = ?",
                (dataset_key,),
            ).fetchone()
        if row is None:
            return None
        return self._row_to_watermark(row)

    def list_watermarks(self) -> list[DatasetWatermarkRow]:
        """Return all dataset watermarks ordered by wave and dataset key."""
        with self._connect_catalog(readonly=True) as conn:
            rows = conn.execute(
                "SELECT * FROM dataset_watermarks ORDER BY wave ASC, dataset_key ASC"
            ).fetchall()
        return [self._row_to_watermark(row) for row in rows]

    def get_aligned_business_date(self, dataset_keys: Sequence[str]) -> date | None:
        """
        Return the cross-table safe aligned business date ``min(latest_business_date)``.

        Per ``local-214`` D2.5: returns ``None`` if ``dataset_keys`` is empty or
        if any required dataset has no watermark or a null ``latest_business_date``.
        """
        unique_keys = tuple(dict.fromkeys(dataset_keys))
        if not unique_keys:
            return None
        watermarks = {wm.dataset_key: wm for wm in self.list_watermarks()}
        dates: list[date] = []
        for key in unique_keys:
            wm = watermarks.get(key)
            if wm is None or wm.latest_business_date is None:
                return None
            dates.append(wm.latest_business_date)
        return min(dates)

    @staticmethod
    def _row_to_watermark(row: sqlite3.Row) -> DatasetWatermarkRow:
        return DatasetWatermarkRow(
            dataset_key=str(row["dataset_key"]),
            wave=str(row["wave"]),
            latest_business_date=_parse_optional_date(row["latest_business_date"]),
            row_count=int(row["row_count"]),
            lake_generation_id=int(row["lake_generation_id"]),
            status=row["status"],
            source=str(row["source"]),
            degraded_reason=row["degraded_reason"],
            optional_skip=bool(row["optional_skip"]),
            updated_at=str(row["updated_at"]),
        )

    def list_ingestion_runs(
        self,
        *,
        wave: str | None = None,
        dataset_key: str | None = None,
        limit: int = 50,
    ) -> list[IngestionRunRow]:
        """List recent ingestion runs ordered newest first."""
        with self._connect_catalog(readonly=True) as conn:
            rows = conn.execute(
                """
                SELECT * FROM ingestion_runs
                WHERE (? IS NULL OR wave = ?)
                  AND (? IS NULL OR dataset_key = ?)
                ORDER BY started_at DESC
                LIMIT ?
                """,
                (wave, wave, dataset_key, dataset_key, limit),
            ).fetchall()
        return [
            IngestionRunRow(
                run_id=str(row["run_id"]),
                wave=str(row["wave"]),
                dataset_key=str(row["dataset_key"]),
                target_date=_parse_optional_date(row["target_date"]),
                status=row["status"],
                source=str(row["source"]),
                rows_fetched=int(row["rows_fetched"]),
                rows_written=int(row["rows_written"]),
                duration_ms=float(row["duration_ms"]),
                error_message=row["error_message"],
                started_at=str(row["started_at"]),
                finished_at=row["finished_at"],
            )
            for row in rows
        ]

    # ------------------------------------------------------------------
    # DQ Anomalies & Historical Drift Log
    # ------------------------------------------------------------------

    def record_dq_anomaly(self, record: DQAnomalyInput) -> int:
        """Insert a structured DQ anomaly into ``dq_anomalies``."""
        now = _now_iso()
        with self._connect_catalog() as conn, conn:
            cursor = conn.execute(
                """
                INSERT INTO dq_anomalies (
                    dataset_key, trade_date, instrument_id, ts_code, severity,
                    rule_code, reason, disposition, detected_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record.dataset_key,
                    record.trade_date.isoformat() if record.trade_date else None,
                    record.instrument_id,
                    record.ts_code,
                    record.severity,
                    record.rule_code,
                    record.reason,
                    record.disposition,
                    now,
                ),
            )
            return int(cursor.lastrowid or 0)

    def list_dq_anomalies(
        self,
        *,
        dataset_key: str | None = None,
        disposition: DQDisposition | None = None,
        limit: int = 200,
    ) -> list[DQAnomalyRow]:
        """List DQ anomalies ordered newest first."""
        with self._connect_catalog(readonly=True) as conn:
            rows = conn.execute(
                """
                SELECT * FROM dq_anomalies
                WHERE (? IS NULL OR dataset_key = ?)
                  AND (? IS NULL OR disposition = ?)
                ORDER BY anomaly_id DESC
                LIMIT ?
                """,
                (dataset_key, dataset_key, disposition, disposition, limit),
            ).fetchall()
        return [
            DQAnomalyRow(
                anomaly_id=int(row["anomaly_id"]),
                dataset_key=str(row["dataset_key"]),
                trade_date=_parse_optional_date(row["trade_date"]),
                instrument_id=(
                    int(row["instrument_id"])
                    if row["instrument_id"] is not None
                    else None
                ),
                ts_code=row["ts_code"],
                severity=row["severity"],
                rule_code=str(row["rule_code"]),
                reason=str(row["reason"]),
                disposition=row["disposition"],
                detected_at=str(row["detected_at"]),
                resolved_at=row["resolved_at"],
            )
            for row in rows
        ]

    def list_drift_logs(
        self,
        *,
        dataset_key: str | None = None,
        limit: int = 100,
    ) -> list[HistoricalDriftRow]:
        """List historical drift log records ordered newest first."""
        with self._connect_catalog(readonly=True) as conn:
            rows = conn.execute(
                """
                SELECT * FROM historical_drift_log
                WHERE (? IS NULL OR dataset_key = ?)
                ORDER BY drift_id DESC
                LIMIT ?
                """,
                (dataset_key, dataset_key, limit),
            ).fetchall()
        result: list[HistoricalDriftRow] = []
        for row in rows:
            raw_keys = json.loads(str(row["sample_keys_json"] or "[]"))
            result.append(
                HistoricalDriftRow(
                    drift_id=int(row["drift_id"]),
                    dataset_key=str(row["dataset_key"]),
                    partition_key=str(row["partition_key"]),
                    business_date_min=_parse_optional_date(row["business_date_min"]),
                    business_date_max=_parse_optional_date(row["business_date_max"]),
                    rows_added=int(row["rows_added"]),
                    rows_removed=int(row["rows_removed"]),
                    rows_modified=int(row["rows_modified"]),
                    sample_keys=tuple(str(k) for k in raw_keys),
                    recorded_at=str(row["recorded_at"]),
                )
            )
        return result

    # ------------------------------------------------------------------
    # Alert Dispatch Deduplication Log (lake_catalog.sqlite)
    # ------------------------------------------------------------------

    def has_alert_dispatched_for_day(
        self,
        *,
        rule_key: str,
        subject_key: str,
        trade_date: str,
        channel: str | None = None,
        statuses: Sequence[str] = _DELIVERED_ALERT_STATUSES,
    ) -> bool:
        """Return whether an alert was already sent for ``(rule, subject, day)``."""
        if not statuses:
            return False
        statuses_json = json.dumps(list(statuses))
        with self._connect_catalog(readonly=True) as conn:
            row = conn.execute(
                """
                SELECT 1
                FROM alert_dispatch_log
                WHERE rule_key = ?
                  AND subject_key = ?
                  AND trade_date = ?
                  AND (? IS NULL OR channel = ?)
                  AND status IN (SELECT value FROM json_each(?))
                LIMIT 1
                """,
                (rule_key, subject_key, trade_date, channel, channel, statuses_json),
            ).fetchone()
        return row is not None

    def is_alert_in_cooldown(
        self,
        *,
        rule_key: str,
        subject_key: str,
        channel: str,
        cooldown_minutes: int,
        now: datetime | None = None,
        statuses: Sequence[str] = _DELIVERED_ALERT_STATUSES,
    ) -> bool:
        """Return whether ``(rule, subject, channel)`` is inside its cooldown."""
        if cooldown_minutes <= 0 or not statuses:
            return False
        reference_now = (now or datetime.now(UTC)).astimezone(UTC)
        statuses_json = json.dumps(list(statuses))
        with self._connect_catalog(readonly=True) as conn:
            row = conn.execute(
                """
                SELECT dispatched_at
                FROM alert_dispatch_log
                WHERE rule_key = ?
                  AND subject_key = ?
                  AND channel = ?
                  AND status IN (SELECT value FROM json_each(?))
                ORDER BY dispatch_id DESC
                LIMIT 1
                """,
                (rule_key, subject_key, channel, statuses_json),
            ).fetchone()
        if row is None:
            return False
        raw_ts = str(row["dispatched_at"])
        try:
            last_dt = datetime.fromisoformat(raw_ts)
        except ValueError:
            return False
        if last_dt.tzinfo is None:
            last_dt = last_dt.replace(tzinfo=UTC)
        elapsed = reference_now - last_dt.astimezone(UTC)
        return elapsed < timedelta(minutes=cooldown_minutes)

    def record_alert_dispatch(
        self,
        entry: AlertDispatchLogInput,
    ) -> AlertDispatchLogRow:
        """Append one alert dispatch log entry and return the persisted row."""
        rule_key = entry.rule_key.strip()
        subject_key = entry.subject_key.strip()
        trade_date = entry.trade_date.strip()
        channel = entry.channel.strip()
        if not rule_key or not subject_key or not trade_date or not channel:
            msg = "rule_key, subject_key, trade_date, and channel must be non-empty"
            raise ValueError(msg)
        dispatched_at = (entry.dispatched_at or _now_iso()).strip()
        with self._connect_catalog() as conn, conn:
            cur = conn.execute(
                """
                INSERT INTO alert_dispatch_log (
                    rule_key, subject_key, trade_date, channel,
                    severity, status, title, body, dispatched_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    rule_key,
                    subject_key,
                    trade_date,
                    channel,
                    entry.severity.strip() or "info",
                    entry.status.strip() or "unknown",
                    entry.title,
                    entry.body,
                    dispatched_at,
                ),
            )
            dispatch_id = int(cur.lastrowid or 0)
        return AlertDispatchLogRow(
            dispatch_id=dispatch_id,
            rule_key=rule_key,
            subject_key=subject_key,
            trade_date=trade_date,
            channel=channel,
            severity=entry.severity.strip() or "info",
            status=entry.status.strip() or "unknown",
            title=entry.title,
            body=entry.body,
            dispatched_at=dispatched_at,
        )

    def list_alert_dispatch_log(
        self,
        *,
        rule_key: str | None = None,
        subject_key: str | None = None,
        trade_date: str | None = None,
        channel: str | None = None,
        limit: int = 100,
    ) -> list[AlertDispatchLogRow]:
        """Return recent alert dispatch history ordered newest-first."""
        with self._connect_catalog(readonly=True) as conn:
            rows = conn.execute(
                """
                SELECT dispatch_id, rule_key, subject_key, trade_date, channel,
                       severity, status, title, body, dispatched_at
                FROM alert_dispatch_log
                WHERE (? IS NULL OR rule_key = ?)
                  AND (? IS NULL OR subject_key = ?)
                  AND (? IS NULL OR trade_date = ?)
                  AND (? IS NULL OR channel = ?)
                ORDER BY dispatch_id DESC
                LIMIT ?
                """,
                (
                    rule_key,
                    rule_key,
                    subject_key,
                    subject_key,
                    trade_date,
                    trade_date,
                    channel,
                    channel,
                    max(1, int(limit)),
                ),
            ).fetchall()
        return [_row_to_alert_dispatch_log(row) for row in rows]


class WorkstationResearchStatePort(Protocol):
    """Port for RPO=0 user-authored research/veto tables in workstation.sqlite."""

    def record_strategy_trials(
        self,
        strategy_family: str,
        sharpes: Sequence[float],
        *,
        increment_count: int | None = None,
    ) -> StrategyTrialCounterRow:
        """Atomically increment cumulative trial count and append Sharpe samples."""
        ...

    def get_strategy_trial_counter(
        self,
        strategy_family: str,
    ) -> StrategyTrialCounterRow | None:
        """Return persisted trial counter for ``strategy_family`` if present."""
        ...

    def list_strategy_trial_counters(
        self,
        *,
        limit: int = 100,
    ) -> list[StrategyTrialCounterRow]:
        """List strategy trial counters ordered by most recently updated."""
        ...

    def record_signal_veto(self, veto: SignalVetoInput) -> SignalVetoRow:
        """Persist or update one user signal veto with PA/ICT/Wyckoff reason."""
        ...

    def list_signal_vetoes(
        self,
        *,
        start_date: date | None = None,
        end_date: date | None = None,
        strategy_id: str | None = None,
        account_id: str | None = None,
        include_unscoped: bool = False,
        limit: int = 200,
    ) -> list[SignalVetoRow]:
        """List persisted signal vetoes filtered by optional date/strategy/account."""
        ...

    def delete_signal_vetoes(
        self,
        *,
        signal_date: date,
        instrument_id: int,
        account_id: str | None = None,
    ) -> int:
        """Delete recorded signal vetoes matching date, instrument, and account."""
        ...

    def upsert_custom_factor(self, entry: CustomFactorInput) -> CustomFactorRow:
        """Create or update a persistent custom factor expression."""
        ...

    def get_custom_factor(self, factor_id: str) -> CustomFactorRow | None:
        """Fetch one persisted custom factor by id."""
        ...

    def list_custom_factors(
        self,
        *,
        asset_class: Literal["stock", "etf"] | None = None,
    ) -> list[CustomFactorRow]:
        """List persistent custom factors ordered newest-first."""
        ...

    def delete_custom_factor(self, factor_id: str) -> bool:
        """Delete one persisted custom factor by id."""
        ...

    def upsert_external_signal(
        self,
        entry: ExternalAlphaSignalInput,
    ) -> ExternalAlphaSignalRow:
        """Register or update a PIT-validated external alpha signal table."""
        ...

    def get_external_signal(self, signal_name: str) -> ExternalAlphaSignalRow | None:
        """Fetch one registered external alpha signal by name."""
        ...

    def list_external_signals(self) -> list[ExternalAlphaSignalRow]:
        """List all registered external alpha signals ordered by name."""
        ...

    def delete_external_signal(self, signal_name: str) -> bool:
        """Unregister an external alpha signal without deleting user files on disk."""
        ...


class SQLiteWorkstationResearchStateStore:
    """
    RPO=0 SQLite store for user-authored research/veto tables in workstation.sqlite.

    Covers ``strategy_trial_counter``, ``signal_vetoes``, ``custom_factors``,
    and ``external_alpha_signals``.
    """

    def __init__(self, target: SQLitePool | Path) -> None:
        if isinstance(target, Path):
            self._pool: SQLitePool | None = None
            self._db_path: Path | None = target.expanduser()
            self._db_path.parent.mkdir(parents=True, exist_ok=True)
            self.init_schema()
        else:
            self._pool = target
            self._db_path = None

    @contextmanager
    def _connection(self, *, readonly: bool = False) -> Generator[sqlite3.Connection]:
        if self._pool is not None:
            conn = self._pool.get_connection()
            yield conn
            return
        if self._db_path is None:
            msg = "SQLiteWorkstationResearchStateStore missing pool and db_path"
            raise RuntimeError(msg)
        with _open_sqlite_path(self._db_path, readonly=readonly) as conn:
            yield conn

    @contextmanager
    def _write_transaction(self) -> Generator[sqlite3.Connection]:
        """Acquire an immediate SQLite write lock and always roll back on error."""
        with self._connection(readonly=False) as conn:
            started = False
            if not conn.in_transaction:
                conn.execute("BEGIN IMMEDIATE")
                started = True
            try:
                yield conn
            except BaseException:
                if started and conn.in_transaction:
                    conn.rollback()
                raise
            else:
                if started and conn.in_transaction:
                    conn.commit()

    def init_schema(self) -> None:
        """Ensure the 4 user-authored tables exist on the bound workstation DB."""
        if self._pool is not None:
            client = SQLiteClient(self._pool)
            client.executescript(_WORKSTATION_RESEARCH_STATE_DDL)
            client.commit()
            return
        if self._db_path is None:
            msg = "SQLiteWorkstationResearchStateStore missing pool and db_path"
            raise RuntimeError(msg)
        with _open_sqlite_path(self._db_path) as conn:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("PRAGMA synchronous = NORMAL")
            conn.executescript(_WORKSTATION_RESEARCH_STATE_DDL)
            conn.commit()

    def record_strategy_trials(
        self,
        strategy_family: str,
        sharpes: Sequence[float],
        *,
        increment_count: int | None = None,
    ) -> StrategyTrialCounterRow:
        """Atomically increment cumulative trial count and append Sharpe samples."""
        family = strategy_family.strip()
        if not family:
            raise ValueError("strategy_family must be non-empty")
        clean_sharpes = [
            float(s)
            for s in sharpes
            if not isinstance(s, bool)
            and math.isfinite(float(s))
            and abs(float(s)) < _MAX_ABS_SHARPE_SAMPLE
        ]
        delta = (
            len(clean_sharpes)
            if increment_count is None
            else max(0, int(increment_count))
        )
        now = datetime.now(UTC).isoformat()

        with self._write_transaction() as conn:
            row = conn.execute(
                """
                SELECT trial_count, sharpe_samples_json, best_sharpe
                FROM strategy_trial_counter
                WHERE strategy_family = ?
                """,
                (family,),
            ).fetchone()
            if row is None:
                prev_count = 0
                prev_samples: list[float] = []
                prev_best: float | None = None
            else:
                prev_count = int(row["trial_count"])
                raw_list = json.loads(str(row["sharpe_samples_json"] or "[]"))
                prev_samples = [float(x) for x in raw_list]
                prev_best = (
                    float(row["best_sharpe"])
                    if row["best_sharpe"] is not None
                    else None
                )

            new_count = prev_count + delta
            combined = (prev_samples + clean_sharpes)[-_MAX_TRIAL_SHARPE_SAMPLES:]
            candidates = ([prev_best] if prev_best is not None else []) + clean_sharpes
            new_best = max(candidates) if candidates else None
            samples_json = orjson.dumps(combined).decode("utf-8")

            conn.execute(
                """
                INSERT INTO strategy_trial_counter (
                    strategy_family,
                    trial_count,
                    sharpe_samples_json,
                    best_sharpe,
                    updated_at
                ) VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(strategy_family) DO UPDATE SET
                    trial_count = excluded.trial_count,
                    sharpe_samples_json = excluded.sharpe_samples_json,
                    best_sharpe = excluded.best_sharpe,
                    updated_at = excluded.updated_at
                """,
                (family, new_count, samples_json, new_best, now),
            )

        return StrategyTrialCounterRow(
            strategy_family=family,
            trial_count=new_count,
            sharpe_samples=tuple(combined),
            best_sharpe=new_best,
            updated_at=now,
        )

    def get_strategy_trial_counter(
        self,
        strategy_family: str,
    ) -> StrategyTrialCounterRow | None:
        """Return persisted trial counter for ``strategy_family`` if present."""
        with self._connection(readonly=True) as conn:
            row = conn.execute(
                """
                SELECT strategy_family, trial_count, sharpe_samples_json,
                       best_sharpe, updated_at
                FROM strategy_trial_counter
                WHERE strategy_family = ?
                """,
                (strategy_family.strip(),),
            ).fetchone()
        if row is None:
            return None
        raw_list = json.loads(str(row["sharpe_samples_json"] or "[]"))
        return StrategyTrialCounterRow(
            strategy_family=str(row["strategy_family"]),
            trial_count=int(row["trial_count"]),
            sharpe_samples=tuple(float(x) for x in raw_list),
            best_sharpe=(
                float(row["best_sharpe"]) if row["best_sharpe"] is not None else None
            ),
            updated_at=str(row["updated_at"]),
        )

    def list_strategy_trial_counters(
        self,
        *,
        limit: int = 100,
    ) -> list[StrategyTrialCounterRow]:
        """List strategy trial counters ordered by most recently updated."""
        with self._connection(readonly=True) as conn:
            rows = conn.execute(
                """
                SELECT strategy_family, trial_count, sharpe_samples_json,
                       best_sharpe, updated_at
                FROM strategy_trial_counter
                ORDER BY updated_at DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        out: list[StrategyTrialCounterRow] = []
        for row in rows:
            raw_list = json.loads(str(row["sharpe_samples_json"] or "[]"))
            out.append(
                StrategyTrialCounterRow(
                    strategy_family=str(row["strategy_family"]),
                    trial_count=int(row["trial_count"]),
                    sharpe_samples=tuple(float(x) for x in raw_list),
                    best_sharpe=(
                        float(row["best_sharpe"])
                        if row["best_sharpe"] is not None
                        else None
                    ),
                    updated_at=str(row["updated_at"]),
                )
            )
        return out

    def record_signal_veto(self, veto: SignalVetoInput) -> SignalVetoRow:
        """Persist or update one user signal veto with PA/ICT/Wyckoff reason."""
        signal_id = veto.signal_id.strip()
        strategy_id = veto.strategy_id.strip()
        reason_code = veto.veto_reason_code.strip()
        if not signal_id or not strategy_id or not reason_code:
            msg = "signal_id, strategy_id, and veto_reason_code must be non-empty"
            raise ValueError(msg)
        if veto.direction not in ("buy", "sell"):
            msg = f"unsupported veto direction: {veto.direction!r}"
            raise ValueError(msg)
        if not math.isfinite(veto.signal_weight) or veto.signal_weight < 0.0:
            msg = "signal_weight must be finite and non-negative"
            raise ValueError(msg)
        if not math.isfinite(veto.reference_price) or veto.reference_price <= 0.0:
            msg = "reference_price must be finite and positive"
            raise ValueError(msg)
        veto_id = (veto.veto_id or f"veto:{uuid.uuid4().hex[:16]}").strip()
        clean_tags = tuple(
            dict.fromkeys(t.strip() for t in veto.veto_tags if t.strip())
        )
        now = _now_iso()
        tags_json = orjson.dumps(list(clean_tags)).decode("utf-8")
        with self._write_transaction() as conn:
            conn.execute(
                """
                INSERT INTO signal_vetoes (
                    veto_id, signal_id, strategy_id, signal_date, instrument_id,
                    ts_code, direction, signal_weight, reference_price,
                    veto_reason_code, veto_tags_json, note, account_id, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(signal_id, instrument_id) DO UPDATE SET
                    strategy_id = excluded.strategy_id,
                    signal_date = excluded.signal_date,
                    ts_code = excluded.ts_code,
                    direction = excluded.direction,
                    signal_weight = excluded.signal_weight,
                    reference_price = excluded.reference_price,
                    veto_reason_code = excluded.veto_reason_code,
                    veto_tags_json = excluded.veto_tags_json,
                    note = excluded.note,
                    account_id = excluded.account_id
                """,
                (
                    veto_id,
                    signal_id,
                    strategy_id,
                    veto.signal_date.isoformat(),
                    int(veto.instrument_id),
                    veto.ts_code.strip(),
                    veto.direction,
                    float(veto.signal_weight),
                    float(veto.reference_price),
                    reason_code,
                    tags_json,
                    veto.note.strip(),
                    veto.account_id.strip() if veto.account_id else None,
                    now,
                ),
            )
            stored = conn.execute(
                """
                SELECT veto_id, signal_id, strategy_id, signal_date, instrument_id,
                       ts_code, direction, signal_weight, reference_price,
                       veto_reason_code, veto_tags_json, note, account_id, created_at
                FROM signal_vetoes
                WHERE signal_id = ? AND instrument_id = ?
                """,
                (signal_id, int(veto.instrument_id)),
            ).fetchone()
        if stored is None:
            raise RuntimeError("signal veto row missing immediately after upsert")
        return _row_to_signal_veto(stored)

    def list_signal_vetoes(
        self,
        *,
        start_date: date | None = None,
        end_date: date | None = None,
        strategy_id: str | None = None,
        account_id: str | None = None,
        include_unscoped: bool = False,
        limit: int = 200,
    ) -> list[SignalVetoRow]:
        """List persisted signal vetoes filtered by optional date/strategy/account."""
        start_s = start_date.isoformat() if start_date is not None else None
        end_s = end_date.isoformat() if end_date is not None else None
        unscoped_flag = 1 if include_unscoped else 0
        with self._connection(readonly=True) as conn:
            rows = conn.execute(
                """
                SELECT veto_id, signal_id, strategy_id, signal_date, instrument_id,
                       ts_code, direction, signal_weight, reference_price,
                       veto_reason_code, veto_tags_json, note, account_id, created_at
                FROM signal_vetoes
                WHERE (? IS NULL OR signal_date >= ?)
                  AND (? IS NULL OR signal_date <= ?)
                  AND (? IS NULL OR strategy_id = ?)
                  AND (
                      ? IS NULL
                      OR account_id = ?
                      OR (? = 1 AND account_id IS NULL)
                  )
                ORDER BY signal_date DESC, created_at DESC, veto_id ASC
                LIMIT ?
                """,
                (
                    start_s,
                    start_s,
                    end_s,
                    end_s,
                    strategy_id,
                    strategy_id,
                    account_id,
                    account_id,
                    unscoped_flag,
                    limit,
                ),
            ).fetchall()
        return [_row_to_signal_veto(row) for row in rows]

    def delete_signal_vetoes(
        self,
        *,
        signal_date: date,
        instrument_id: int,
        account_id: str | None = None,
    ) -> int:
        """Delete recorded signal vetoes matching date, instrument, and account."""
        day_s = signal_date.isoformat()
        with self._write_transaction() as conn:
            if account_id is not None:
                cur = conn.execute(
                    """
                    DELETE FROM signal_vetoes
                    WHERE signal_date = ?
                      AND instrument_id = ?
                      AND (account_id = ? OR account_id IS NULL)
                    """,
                    (day_s, int(instrument_id), account_id),
                )
            else:
                cur = conn.execute(
                    """
                    DELETE FROM signal_vetoes
                    WHERE signal_date = ? AND instrument_id = ?
                    """,
                    (day_s, int(instrument_id)),
                )
            return int(cur.rowcount)

    def upsert_custom_factor(self, entry: CustomFactorInput) -> CustomFactorRow:
        """Create or update a persistent custom factor expression."""
        cleaned_name = entry.name.strip()
        cleaned_expr = entry.expression.strip()
        if not cleaned_name:
            raise ValueError("custom factor name must be non-empty")
        if not cleaned_expr:
            raise ValueError("custom factor expression must be non-empty")
        now = _now_iso()
        factor_id = (
            entry.factor_id.strip()
            if entry.factor_id and entry.factor_id.strip()
            else f"cf_{uuid.uuid4().hex[:12]}"
        )
        tags_json = json.dumps([t.strip() for t in entry.tags if t.strip()])
        with self._write_transaction() as conn:
            has_explicit_id = bool(entry.factor_id and entry.factor_id.strip())
            if has_explicit_id:
                existing = conn.execute(
                    """
                    SELECT factor_id, created_at
                    FROM custom_factors
                    WHERE factor_id = ?
                    """,
                    (factor_id,),
                ).fetchone()
                name_conflict = conn.execute(
                    """
                    SELECT factor_id
                    FROM custom_factors
                    WHERE name = ? AND factor_id != ?
                    """,
                    (cleaned_name, factor_id),
                ).fetchone()
                if name_conflict is not None:
                    raise ValueError(
                        f"custom factor name already exists: {cleaned_name}"
                    )
            else:
                existing = conn.execute(
                    """
                    SELECT factor_id, created_at
                    FROM custom_factors
                    WHERE name = ?
                    """,
                    (cleaned_name,),
                ).fetchone()
            resolved_id = (
                str(existing["factor_id"]) if existing is not None else factor_id
            )
            created_at = str(existing["created_at"]) if existing is not None else now
            conn.execute(
                """
                INSERT INTO custom_factors (
                    factor_id, name, expression, asset_class, category,
                    description, tags_json, last_ic, last_icir, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(factor_id) DO UPDATE SET
                    name = excluded.name,
                    expression = excluded.expression,
                    asset_class = excluded.asset_class,
                    category = excluded.category,
                    description = excluded.description,
                    tags_json = excluded.tags_json,
                    last_ic = COALESCE(excluded.last_ic, custom_factors.last_ic),
                    last_icir = COALESCE(excluded.last_icir, custom_factors.last_icir),
                    updated_at = excluded.updated_at
                """,
                (
                    resolved_id,
                    cleaned_name,
                    cleaned_expr,
                    entry.asset_class,
                    entry.category.strip() or "custom",
                    entry.description.strip(),
                    tags_json,
                    entry.last_ic,
                    entry.last_icir,
                    created_at,
                    now,
                ),
            )
            row = conn.execute(
                """
                SELECT factor_id, name, expression, asset_class, category,
                       description, tags_json, last_ic, last_icir,
                       created_at, updated_at
                FROM custom_factors
                WHERE factor_id = ?
                """,
                (resolved_id,),
            ).fetchone()
        if row is None:
            raise RuntimeError(f"failed to read persisted custom factor {resolved_id}")
        return _row_to_custom_factor(row)

    def get_custom_factor(self, factor_id: str) -> CustomFactorRow | None:
        """Fetch one persisted custom factor by id."""
        with self._connection(readonly=True) as conn:
            row = conn.execute(
                """
                SELECT factor_id, name, expression, asset_class, category,
                       description, tags_json, last_ic, last_icir,
                       created_at, updated_at
                FROM custom_factors
                WHERE factor_id = ?
                """,
                (factor_id.strip(),),
            ).fetchone()
        return _row_to_custom_factor(row) if row is not None else None

    def list_custom_factors(
        self,
        *,
        asset_class: Literal["stock", "etf"] | None = None,
    ) -> list[CustomFactorRow]:
        """List persistent custom factors ordered newest-first."""
        with self._connection(readonly=True) as conn:
            rows = conn.execute(
                """
                SELECT factor_id, name, expression, asset_class, category,
                       description, tags_json, last_ic, last_icir,
                       created_at, updated_at
                FROM custom_factors
                WHERE (? IS NULL OR asset_class = ?)
                ORDER BY updated_at DESC, name ASC
                """,
                (asset_class, asset_class),
            ).fetchall()
        return [_row_to_custom_factor(row) for row in rows]

    def delete_custom_factor(self, factor_id: str) -> bool:
        """Delete one persisted custom factor by id."""
        with self._write_transaction() as conn:
            cursor = conn.execute(
                "DELETE FROM custom_factors WHERE factor_id = ?",
                (factor_id.strip(),),
            )
            return cursor.rowcount > 0

    def upsert_external_signal(
        self,
        entry: ExternalAlphaSignalInput,
    ) -> ExternalAlphaSignalRow:
        """Register or update a PIT-validated external alpha signal table."""
        cleaned_name = entry.signal_name.strip()
        cleaned_path = entry.storage_path.strip()
        if not cleaned_name:
            raise ValueError("external signal_name must be non-empty")
        if not cleaned_path:
            raise ValueError("external storage_path must be non-empty")
        now = _now_iso()
        with self._write_transaction() as conn:
            existing = conn.execute(
                """
                SELECT registered_at
                FROM external_alpha_signals
                WHERE signal_name = ?
                """,
                (cleaned_name,),
            ).fetchone()
            registered_at = (
                str(existing["registered_at"]) if existing is not None else now
            )
            conn.execute(
                """
                INSERT INTO external_alpha_signals (
                    signal_name, storage_path, file_format, asset_class, description,
                    row_count, instrument_count, min_trade_date, max_trade_date,
                    has_available_at, checksum_sha256, registered_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(signal_name) DO UPDATE SET
                    storage_path = excluded.storage_path,
                    file_format = excluded.file_format,
                    asset_class = excluded.asset_class,
                    description = excluded.description,
                    row_count = excluded.row_count,
                    instrument_count = excluded.instrument_count,
                    min_trade_date = excluded.min_trade_date,
                    max_trade_date = excluded.max_trade_date,
                    has_available_at = excluded.has_available_at,
                    checksum_sha256 = excluded.checksum_sha256,
                    updated_at = excluded.updated_at
                """,
                (
                    cleaned_name,
                    cleaned_path,
                    entry.file_format,
                    entry.asset_class,
                    entry.description.strip(),
                    max(0, int(entry.row_count)),
                    max(0, int(entry.instrument_count)),
                    entry.min_trade_date.isoformat()
                    if entry.min_trade_date is not None
                    else None,
                    entry.max_trade_date.isoformat()
                    if entry.max_trade_date is not None
                    else None,
                    1 if entry.has_available_at else 0,
                    entry.checksum_sha256.strip(),
                    registered_at,
                    now,
                ),
            )
            row = conn.execute(
                """
                SELECT signal_name, storage_path, file_format, asset_class, description,
                       row_count, instrument_count, min_trade_date, max_trade_date,
                       has_available_at, checksum_sha256, registered_at, updated_at
                FROM external_alpha_signals
                WHERE signal_name = ?
                """,
                (cleaned_name,),
            ).fetchone()
        if row is None:
            raise RuntimeError(
                f"failed to read persisted external signal {cleaned_name}"
            )
        return _row_to_external_signal(row)

    def get_external_signal(self, signal_name: str) -> ExternalAlphaSignalRow | None:
        """Fetch one registered external alpha signal by name."""
        with self._connection(readonly=True) as conn:
            row = conn.execute(
                """
                SELECT signal_name, storage_path, file_format, asset_class, description,
                       row_count, instrument_count, min_trade_date, max_trade_date,
                       has_available_at, checksum_sha256, registered_at, updated_at
                FROM external_alpha_signals
                WHERE signal_name = ?
                """,
                (signal_name.strip(),),
            ).fetchone()
        return _row_to_external_signal(row) if row is not None else None

    def list_external_signals(self) -> list[ExternalAlphaSignalRow]:
        """List all registered external alpha signals ordered by name."""
        with self._connection(readonly=True) as conn:
            rows = conn.execute(
                """
                SELECT signal_name, storage_path, file_format, asset_class, description,
                       row_count, instrument_count, min_trade_date, max_trade_date,
                       has_available_at, checksum_sha256, registered_at, updated_at
                FROM external_alpha_signals
                ORDER BY signal_name ASC
                """
            ).fetchall()
        return [_row_to_external_signal(row) for row in rows]

    def delete_external_signal(self, signal_name: str) -> bool:
        """Unregister an external alpha signal without deleting user files on disk."""
        with self._write_transaction() as conn:
            cursor = conn.execute(
                "DELETE FROM external_alpha_signals WHERE signal_name = ?",
                (signal_name.strip(),),
            )
            return cursor.rowcount > 0


def workstation_research_state_for_root(
    state_root: Path,
) -> SQLiteWorkstationResearchStateStore:
    """Open the RPO=0 research/veto store under ``workstation/workstation.sqlite``."""
    return SQLiteWorkstationResearchStateStore(
        state_root.expanduser() / "workstation" / "workstation.sqlite"
    )


class AlertPreferencesStorePort(Protocol):
    """Port for reading and persisting Q11 alert rule preferences."""

    def get_alert_preference(self, rule_key: str) -> AlertPreferenceRow | None:
        """Return effective preference for one alert rule key."""
        ...

    def list_alert_preferences(self) -> list[AlertPreferenceRow]:
        """Return all effective alert preferences in canonical order."""
        ...

    def upsert_alert_preferences(
        self,
        items: Sequence[AlertPreferenceInput],
    ) -> list[AlertPreferenceRow]:
        """Atomically persist one or more alert preference overrides."""
        ...


class SQLiteAlertPreferencesStore:
    """SQLitePool- or Path-backed alert preferences store on workstation.sqlite."""

    _DDL: Final[str] = """
    CREATE TABLE IF NOT EXISTS alert_preferences (
        rule_key TEXT PRIMARY KEY,
        enabled INTEGER NOT NULL CHECK (enabled IN (0, 1)),
        macos_enabled INTEGER NOT NULL CHECK (macos_enabled IN (0, 1)),
        email_enabled INTEGER NOT NULL CHECK (email_enabled IN (0, 1)),
        cooldown_minutes INTEGER NOT NULL CHECK (cooldown_minutes >= 0),
        updated_at TEXT NOT NULL
    );
    """

    def __init__(self, target: SQLitePool | Path) -> None:
        if isinstance(target, Path):
            self._pool: SQLitePool | None = None
            self._db_path: Path | None = target.expanduser()
            self._db_path.parent.mkdir(parents=True, exist_ok=True)
            self.init_schema()
        else:
            self._pool = target
            self._db_path = None

    @contextmanager
    def _connection(self, *, readonly: bool = False) -> Generator[sqlite3.Connection]:
        if self._pool is not None:
            yield self._pool.get_connection()
            return
        if self._db_path is None:
            msg = "SQLiteAlertPreferencesStore missing pool and db_path"
            raise RuntimeError(msg)
        with _open_sqlite_path(self._db_path, readonly=readonly) as conn:
            yield conn

    @contextmanager
    def _write_transaction(self) -> Generator[sqlite3.Connection]:
        """Acquire an immediate SQLite write lock and always roll back on error."""
        with self._connection(readonly=False) as conn:
            started = False
            if not conn.in_transaction:
                conn.execute("BEGIN IMMEDIATE")
                started = True
            try:
                yield conn
            except BaseException:
                if started and conn.in_transaction:
                    conn.rollback()
                raise
            else:
                if started and conn.in_transaction:
                    conn.commit()

    def init_schema(self) -> None:
        """Ensure ``alert_preferences`` table exists on the bound workstation DB."""
        if self._pool is not None:
            client = SQLiteClient(self._pool)
            client.executescript(self._DDL)
            client.commit()
            return
        if self._db_path is None:
            msg = "SQLiteAlertPreferencesStore missing pool and db_path"
            raise RuntimeError(msg)
        with _open_sqlite_path(self._db_path) as conn:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("PRAGMA synchronous = NORMAL")
            conn.executescript(self._DDL)
            conn.commit()

    def get_alert_preference(self, rule_key: str) -> AlertPreferenceRow | None:
        """Return effective alert preference (persisted override or Q11 default)."""
        cleaned_key = rule_key.strip()
        if not cleaned_key:
            return None
        with self._connection(readonly=True) as conn:
            row = conn.execute(
                """
                SELECT rule_key, enabled, macos_enabled, email_enabled,
                       cooldown_minutes, updated_at
                FROM alert_preferences
                WHERE rule_key = ?
                """,
                (cleaned_key,),
            ).fetchone()
        if row is not None:
            return _row_to_alert_preference(row)
        default = DEFAULT_ALERT_PREFERENCES.get(cleaned_key)
        if default is None:
            return None
        return AlertPreferenceRow(
            rule_key=default.rule_key,
            enabled=default.enabled,
            macos_enabled=default.macos_enabled,
            email_enabled=default.email_enabled,
            cooldown_minutes=default.cooldown_minutes,
            updated_at=None,
        )

    def list_alert_preferences(self) -> list[AlertPreferenceRow]:
        """Return all alert preferences overlaying persisted rows onto Q11 defaults."""
        with self._connection(readonly=True) as conn:
            rows = conn.execute(
                """
                SELECT rule_key, enabled, macos_enabled, email_enabled,
                       cooldown_minutes, updated_at
                FROM alert_preferences
                ORDER BY rule_key ASC
                """
            ).fetchall()
        persisted = {str(r["rule_key"]): _row_to_alert_preference(r) for r in rows}
        ordered: list[AlertPreferenceRow] = []
        for key, default in DEFAULT_ALERT_PREFERENCES.items():
            if key in persisted:
                ordered.append(persisted.pop(key))
            else:
                ordered.append(
                    AlertPreferenceRow(
                        rule_key=default.rule_key,
                        enabled=default.enabled,
                        macos_enabled=default.macos_enabled,
                        email_enabled=default.email_enabled,
                        cooldown_minutes=default.cooldown_minutes,
                        updated_at=None,
                    )
                )
        for extra_key in sorted(persisted):
            ordered.append(persisted[extra_key])
        return ordered

    def upsert_alert_preferences(
        self,
        items: Sequence[AlertPreferenceInput],
    ) -> list[AlertPreferenceRow]:
        """Atomically persist one or more alert rule preferences."""
        if not items:
            return []
        now = _now_iso()
        validated: list[tuple[str, int, int, int, int, str]] = []
        keys_in_order: list[str] = []
        for item in items:
            key = item.rule_key.strip()
            if not key:
                msg = "alert preference rule_key must be non-empty"
                raise ValueError(msg)
            if item.cooldown_minutes < 0:
                msg = (
                    f"cooldown_minutes must be >= 0 for {key!r}, "
                    f"got {item.cooldown_minutes}"
                )
                raise ValueError(msg)
            keys_in_order.append(key)
            validated.append(
                (
                    key,
                    1 if item.enabled else 0,
                    1 if item.macos_enabled else 0,
                    1 if item.email_enabled else 0,
                    int(item.cooldown_minutes),
                    now,
                )
            )
        with self._write_transaction() as conn:
            conn.executemany(
                """
                INSERT INTO alert_preferences (
                    rule_key, enabled, macos_enabled, email_enabled,
                    cooldown_minutes, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(rule_key) DO UPDATE SET
                    enabled = excluded.enabled,
                    macos_enabled = excluded.macos_enabled,
                    email_enabled = excluded.email_enabled,
                    cooldown_minutes = excluded.cooldown_minutes,
                    updated_at = excluded.updated_at
                """,
                validated,
            )
            fetched = conn.execute(
                """
                SELECT rule_key, enabled, macos_enabled, email_enabled,
                       cooldown_minutes, updated_at
                FROM alert_preferences
                WHERE rule_key IN (SELECT value FROM json_each(?))
                """,
                (json.dumps(list(dict.fromkeys(keys_in_order))),),
            ).fetchall()
        by_key = {str(r["rule_key"]): _row_to_alert_preference(r) for r in fetched}
        return [by_key[key] for key in dict.fromkeys(keys_in_order) if key in by_key]


def alert_preferences_for_root(state_root: Path) -> SQLiteAlertPreferencesStore:
    """Open the RPO=0 alert preferences store under ``workstation.sqlite``."""
    return SQLiteAlertPreferencesStore(
        state_root.expanduser() / "workstation" / "workstation.sqlite"
    )


def _row_to_alert_preference(
    row: sqlite3.Row | Mapping[str, Any],
) -> AlertPreferenceRow:
    return AlertPreferenceRow(
        rule_key=str(row["rule_key"]),
        enabled=bool(row["enabled"]),
        macos_enabled=bool(row["macos_enabled"]),
        email_enabled=bool(row["email_enabled"]),
        cooldown_minutes=int(row["cooldown_minutes"]),
        updated_at=str(row["updated_at"]) if row["updated_at"] is not None else None,
    )


def _row_to_alert_dispatch_log(row: sqlite3.Row) -> AlertDispatchLogRow:
    return AlertDispatchLogRow(
        dispatch_id=int(row["dispatch_id"]),
        rule_key=str(row["rule_key"]),
        subject_key=str(row["subject_key"]),
        trade_date=str(row["trade_date"]),
        channel=str(row["channel"]),
        severity=str(row["severity"]),
        status=str(row["status"]),
        title=str(row["title"]),
        body=str(row["body"]),
        dispatched_at=str(row["dispatched_at"]),
    )


def _row_to_signal_veto(row: sqlite3.Row) -> SignalVetoRow:
    raw_tags = json.loads(str(row["veto_tags_json"] or "[]"))
    return SignalVetoRow(
        veto_id=str(row["veto_id"]),
        signal_id=str(row["signal_id"]),
        strategy_id=str(row["strategy_id"]),
        signal_date=date.fromisoformat(str(row["signal_date"])),
        instrument_id=int(row["instrument_id"]),
        ts_code=str(row["ts_code"]),
        direction=cast(Literal["buy", "sell"], str(row["direction"])),
        signal_weight=float(row["signal_weight"]),
        reference_price=float(row["reference_price"]),
        veto_reason_code=str(row["veto_reason_code"]),
        veto_tags=tuple(str(t) for t in raw_tags),
        note=str(row["note"]),
        account_id=str(row["account_id"]) if row["account_id"] is not None else None,
        created_at=str(row["created_at"]),
    )


def _row_to_custom_factor(row: sqlite3.Row) -> CustomFactorRow:
    raw_tags = json.loads(str(row["tags_json"] or "[]"))
    return CustomFactorRow(
        factor_id=str(row["factor_id"]),
        name=str(row["name"]),
        expression=str(row["expression"]),
        asset_class=cast(Literal["stock", "etf"], str(row["asset_class"])),
        category=str(row["category"]),
        description=str(row["description"]),
        tags=tuple(str(t) for t in raw_tags),
        last_ic=float(row["last_ic"]) if row["last_ic"] is not None else None,
        last_icir=float(row["last_icir"]) if row["last_icir"] is not None else None,
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
    )


def _row_to_external_signal(row: sqlite3.Row) -> ExternalAlphaSignalRow:
    return ExternalAlphaSignalRow(
        signal_name=str(row["signal_name"]),
        storage_path=str(row["storage_path"]),
        file_format=cast(Literal["parquet", "csv"], str(row["file_format"])),
        asset_class=cast(Literal["stock", "etf"], str(row["asset_class"])),
        description=str(row["description"]),
        row_count=int(row["row_count"]),
        instrument_count=int(row["instrument_count"]),
        min_trade_date=_parse_optional_date(row["min_trade_date"]),
        max_trade_date=_parse_optional_date(row["max_trade_date"]),
        has_available_at=bool(row["has_available_at"]),
        checksum_sha256=str(row["checksum_sha256"]),
        registered_at=str(row["registered_at"]),
        updated_at=str(row["updated_at"]),
    )
