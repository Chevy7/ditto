"""Rebuildable Data Lake Catalog & Ops SQLite store (``lake_catalog.sqlite``)."""

from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import uuid
from collections.abc import Generator, Iterable, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from importlib.resources import files
from pathlib import Path
from typing import Final, Literal, cast

from ditto_platform.foundation.db.sqlite_handle import (
    DEFAULT_STATE_SQLITE_BUDGET_BYTES,
    SQLiteDbHandle,
    SQLiteSizeBudgetStatus,
    open_sqlite_path,
)
from ditto_platform.foundation.db.sqlite_migrator import (
    SQLiteMigration,
    run_sqlite_migrations,
    validate_sqlite_schema_version_for_open,
    verify_sqlite_schema_version,
)
from ditto_platform.foundation.storage.sqlite_client import is_sqlite_int64

__all__ = [
    "CATALOG_BASELINE_VERSION",
    "CATALOG_SCHEMA_VERSION",
    "CATALOG_TABLE_NAMES",
    "AlertDispatchLogInput",
    "AlertDispatchLogRow",
    "DQAnomalyInput",
    "DQAnomalyRow",
    "DQDisposition",
    "DQSeverity",
    "DatasetWatermarkRow",
    "HistoricalDriftRow",
    "IngestionRunInput",
    "IngestionRunRow",
    "LakeCatalogStore",
    "LakeCommitRecord",
    "LakeGenerationRow",
    "RunStatus",
    "WatermarkStatus",
    "lake_catalog_migrations",
]

CATALOG_BASELINE_VERSION: Final[int] = 2
CATALOG_SCHEMA_VERSION: Final[int] = 2

CATALOG_TABLE_NAMES: Final[tuple[str, ...]] = (
    "lake_generation",
    "dataset_watermark",
    "ingestion_run",
    "dq_anomaly",
    "historical_drift_log",
    "alert_dispatch_log",
)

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

_BOOTSTRAP_CHECKPOINT_FILENAME: Final[str] = "bootstrap_checkpoint.json"
_DELIVERED_ALERT_STATUSES: Final[tuple[str, ...]] = (
    "sent",
    "smtp_accepted",
    "pending_confirmation",
)


@dataclass(frozen=True, slots=True)
class LakeGenerationRow:
    """Committed generation entry in ``lake_generation``."""

    lake_generation_id: int
    dataset_key: str
    partition_key: str
    row_count: int
    checksum_sha256: str
    source: str
    committed_at: str


@dataclass(frozen=True, slots=True)
class DatasetWatermarkRow:
    """Authoritative dataset freshness watermark in ``dataset_watermark``."""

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
    """Single wave/dataset execution log entry in ``ingestion_run``."""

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
    """Quarantined or degraded data-quality finding in ``dq_anomaly``."""

    anomaly_id: int
    dataset_key: str
    trade_date: date | None
    instrument_id: int | None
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
    disposition: DQDisposition = "quarantined"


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


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _parse_optional_date(raw: object) -> date | None:
    if raw is None or raw == "":
        return None
    return date.fromisoformat(str(raw))


def _parse_utc_datetime(raw: str | datetime) -> datetime | None:
    if isinstance(raw, datetime):
        dt = raw
    else:
        try:
            dt = datetime.fromisoformat(str(raw))
        except ValueError:
            return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _load_catalog_sql(filename: str) -> str:
    return files("ditto_data.catalog").joinpath(filename).read_text(encoding="utf-8")


def lake_catalog_migrations() -> tuple[SQLiteMigration, ...]:
    """Return single-step STRICT baseline migration for ``lake_catalog.sqlite`` (v2)."""
    return (
        SQLiteMigration(
            version=CATALOG_BASELINE_VERSION,
            name="lake_catalog_strict_baseline_v2",
            sql=_load_catalog_sql("catalog_schema.sql"),
        ),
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


class LakeCatalogStore:
    """
    Focused rebuildable store for ``<state_root>/catalog/lake_catalog.sqlite``.

    Owns ``lake_generation``, ``dataset_watermark``, ``ingestion_run``,
    ``dq_anomaly``, ``historical_drift_log``, ``alert_dispatch_log``, and
    the resumable ``bootstrap_checkpoint.json`` marker.
    """

    def __init__(
        self,
        state_root: Path,
        *,
        db_path: Path | None = None,
        read_only: bool = False,
    ) -> None:
        resolved = state_root.expanduser()
        if not resolved.is_absolute():
            msg = f"state_root must be an absolute path, got {state_root!r}"
            raise ValueError(msg)
        self._state_root = resolved
        self._read_only = read_only
        self._db_path = (
            db_path.expanduser()
            if db_path is not None
            else self._state_root / "catalog" / "lake_catalog.sqlite"
        )
        if read_only:
            if not self._db_path.is_file():
                msg = f"lake_catalog.sqlite not found at {self._db_path}"
                raise FileNotFoundError(msg)
        else:
            self._state_root.mkdir(parents=True, exist_ok=True)
            self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._checkpoint_path = self._db_path.parent / _BOOTSTRAP_CHECKPOINT_FILENAME
        self._db = SQLiteDbHandle(self._db_path)
        if read_only:
            verify_sqlite_schema_version(self._db_path, lake_catalog_migrations())
        else:
            self._ensure_initialized()

    @property
    def state_root(self) -> Path:
        """Return the workstation root directory (``DITTO_STATE_ROOT``)."""
        return self._state_root

    @property
    def db_path(self) -> Path:
        """Return the rebuildable ``catalog/lake_catalog.sqlite`` path."""
        return self._db_path

    @property
    def checkpoint_path(self) -> Path:
        """Return the resumable ``catalog/bootstrap_checkpoint.json`` path."""
        return self._checkpoint_path

    @property
    def db(self) -> SQLiteDbHandle:
        """Return read-only probe handle for ``lake_catalog.sqlite``."""
        return self._db

    @contextmanager
    def _connect(self, *, readonly: bool = False) -> Generator[sqlite3.Connection]:
        if not readonly and self._read_only:
            raise PermissionError("LakeCatalogStore is open in read-only mode")
        with open_sqlite_path(self._db_path, readonly=readonly) as conn:
            yield conn

    def _ensure_initialized(self) -> None:
        migrations = lake_catalog_migrations()
        if self._db_path.is_file():
            validate_sqlite_schema_version_for_open(self._db_path, migrations)
        with self._connect() as conn:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("PRAGMA synchronous = NORMAL")
            run_sqlite_migrations(conn, migrations)

    def ping(self) -> bool:
        """Return whether ``lake_catalog.sqlite`` is reachable."""
        return self._db.ping()

    def user_version(self) -> int:
        """Return active ``PRAGMA user_version`` of ``lake_catalog.sqlite``."""
        return self._db.user_version()

    def journal_mode(self) -> str:
        """Return active SQLite journal mode of ``lake_catalog.sqlite``."""
        return self._db.journal_mode()

    def table_names(self) -> frozenset[str]:
        """Return user table names in ``lake_catalog.sqlite``."""
        return self._db.table_names()

    def integrity_check(self) -> str:
        """Execute read-only SQLite ``PRAGMA integrity_check``."""
        return self._db.integrity_check()

    def check_size_budget(
        self,
        *,
        budget_bytes: int = DEFAULT_STATE_SQLITE_BUDGET_BYTES,
    ) -> SQLiteSizeBudgetStatus:
        """Verify ``lake_catalog.sqlite`` + WAL/SHM stay under ``budget_bytes``."""
        return self._db.check_size_budget(budget_bytes=budget_bytes)

    # ------------------------------------------------------------------
    # Atomic Lake Generation + Watermark + Drift + Run Commit
    # ------------------------------------------------------------------

    def commit_lake_write(self, record: LakeCommitRecord) -> int:
        """Atomically record a Parquet commit: increment generation + watermark."""
        now = _now_iso()
        with self._connect() as conn, conn:
            cursor = conn.execute(
                """
                INSERT INTO lake_generation (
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
                FROM dataset_watermark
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
                FROM lake_generation AS g
                INNER JOIN (
                    SELECT partition_key, MAX(lake_generation_id) AS max_gen
                    FROM lake_generation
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
                INSERT INTO dataset_watermark (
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
                    INSERT INTO ingestion_run (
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
        with self._connect() as conn, conn:
            conn.execute(
                """
                INSERT INTO ingestion_run (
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
                    FROM dataset_watermark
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
                    INSERT INTO dataset_watermark (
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
        with self._connect(readonly=True) as conn:
            row = conn.execute(
                """
                SELECT COALESCE(MAX(lake_generation_id), 0) AS max_gen
                FROM lake_generation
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
        with self._connect(readonly=True) as conn:
            row = conn.execute(
                """
                SELECT lake_generation_id, dataset_key, partition_key,
                       row_count, checksum_sha256, source, committed_at
                FROM lake_generation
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

    def has_generation_committed_after(
        self,
        dataset_key: str,
        *,
        committed_after: str | datetime,
    ) -> bool:
        """Return whether ``dataset_key`` has any generation committed after cutoff."""
        cutoff_dt = _parse_utc_datetime(committed_after)
        if cutoff_dt is None:
            return False
        with self._connect(readonly=True) as conn:
            rows = conn.execute(
                """
                SELECT committed_at
                FROM lake_generation
                WHERE dataset_key = ?
                ORDER BY lake_generation_id DESC
                LIMIT 20
                """,
                (dataset_key,),
            ).fetchall()
        for row in rows:
            ts = _parse_utc_datetime(str(row["committed_at"]))
            if ts is not None and ts > cutoff_dt:
                return True
        return False

    def partition_generations(self, dataset_key: str) -> dict[str, int]:
        """Return ``{partition_key: max_lake_generation_id}`` for cache refresh."""
        with self._connect(readonly=True) as conn:
            rows = conn.execute(
                """
                SELECT partition_key, MAX(lake_generation_id) AS max_gen
                FROM lake_generation
                WHERE dataset_key = ?
                GROUP BY partition_key
                """,
                (dataset_key,),
            ).fetchall()
        return {str(row["partition_key"]): int(row["max_gen"]) for row in rows}

    def latest_partition_checksums(self, dataset_key: str) -> dict[str, str]:
        """Return latest committed SHA-256 checksum per partition for a dataset."""
        with self._connect(readonly=True) as conn:
            rows = conn.execute(
                """
                SELECT g.partition_key, g.checksum_sha256
                FROM lake_generation AS g
                INNER JOIN (
                    SELECT partition_key, MAX(lake_generation_id) AS max_gen
                    FROM lake_generation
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
        raw_obj: object = json.loads(checkpoint_path.read_bytes())
        if not isinstance(raw_obj, dict):
            return set()
        raw_dict = cast(dict[str, object], raw_obj)
        items = raw_dict.get("completed")
        if not isinstance(items, list):
            return set()
        return {str(item) for item in cast(list[object], items)}

    def save_bootstrap_checkpoint(self, completed: Iterable[str]) -> None:
        """Atomically persist completed bootstrap partition tokens in ``catalog/``."""
        if self._read_only:
            raise PermissionError("LakeCatalogStore is open in read-only mode")
        checkpoint_path = self._checkpoint_path
        checkpoint_path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(
            {"completed": sorted(set(completed))},
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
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
        if self._read_only:
            raise PermissionError("LakeCatalogStore is open in read-only mode")
        self._checkpoint_path.unlink(missing_ok=True)

    def get_watermark(self, dataset_key: str) -> DatasetWatermarkRow | None:
        """Read one dataset watermark row."""
        with self._connect(readonly=True) as conn:
            row = conn.execute(
                "SELECT * FROM dataset_watermark WHERE dataset_key = ?",
                (dataset_key,),
            ).fetchone()
        if row is None:
            return None
        return self._row_to_watermark(row)

    def list_watermarks(self) -> list[DatasetWatermarkRow]:
        """Return all dataset watermarks ordered by wave and dataset key."""
        with self._connect(readonly=True) as conn:
            rows = conn.execute(
                "SELECT * FROM dataset_watermark ORDER BY wave ASC, dataset_key ASC"
            ).fetchall()
        return [self._row_to_watermark(row) for row in rows]

    def get_aligned_business_date(self, dataset_keys: Sequence[str]) -> date | None:
        """Return cross-table aligned business date ``min(latest_business_date)``."""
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

    def last_success_by_wave(self) -> dict[str, str]:
        """Last successful dataset completion per wave, across the retained log."""
        with self._connect(readonly=True) as conn:
            # All completion stamps are UTC ISO strings produced by _now_iso.
            rows = conn.execute(
                """
                SELECT wave, MAX(finished_at) AS last_success
                FROM ingestion_run
                WHERE status = 'success' AND finished_at IS NOT NULL
                GROUP BY wave
                """
            ).fetchall()
        return {str(row["wave"]): str(row["last_success"]) for row in rows}

    def list_ingestion_runs(
        self,
        *,
        wave: str | None = None,
        dataset_key: str | None = None,
        limit: int = 50,
    ) -> list[IngestionRunRow]:
        """List recent ingestion runs ordered newest first."""
        with self._connect(readonly=True) as conn:
            rows = conn.execute(
                """
                SELECT * FROM ingestion_run
                WHERE (? IS NULL OR wave = ?)
                  AND (? IS NULL OR dataset_key = ?)
                ORDER BY started_at DESC
                LIMIT ?
                """,
                (wave, wave, dataset_key, dataset_key, limit),
            ).fetchall()
        return self._ingestion_runs(rows)

    def latest_day_write(self, dataset_key: str, day: date) -> IngestionRunRow | None:
        """Latest completed receipt for this exact day, including unchanged pulls."""
        with self._connect(readonly=True) as conn:
            rows = conn.execute(
                """SELECT * FROM ingestion_run
                WHERE dataset_key=? AND target_date=? AND finished_at IS NOT NULL
                  AND status IN ('success','degraded') AND rows_fetched > 0
                ORDER BY finished_at DESC, started_at DESC LIMIT 1""",
                (dataset_key, day.isoformat()),
            ).fetchall()
        return self._ingestion_runs(rows)[0] if rows else None

    def signal_day_runs(self, day: date) -> list[IngestionRunRow]:
        """Read all dispatch evidence for a single day, outside the recent-run page."""
        with self._connect(readonly=True) as conn:
            rows = conn.execute(
                """SELECT * FROM ingestion_run WHERE target_date=?
                AND wave IN ('wave1', 'wave2', 'wave3') AND finished_at IS NOT NULL""",
                (day.isoformat(),),
            ).fetchall()
        return self._ingestion_runs(rows)

    @staticmethod
    def _ingestion_runs(rows: list[sqlite3.Row]) -> list[IngestionRunRow]:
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
        """Insert a structured DQ anomaly into ``dq_anomaly``."""
        now = _now_iso()
        with self._connect() as conn, conn:
            cursor = conn.execute(
                """
                INSERT INTO dq_anomaly (
                    dataset_key, trade_date, instrument_id, severity,
                    rule_code, reason, disposition, detected_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record.dataset_key,
                    record.trade_date.isoformat() if record.trade_date else None,
                    record.instrument_id,
                    record.severity,
                    record.rule_code,
                    record.reason,
                    record.disposition,
                    now,
                ),
            )
            return int(cursor.lastrowid or 0)

    def count_dq_anomalies(
        self,
        *,
        dataset_key: str | None = None,
    ) -> tuple[int, int]:
        """Return ``(blocking_unresolved_count, total_unresolved_count)``."""
        with self._connect(readonly=True) as conn:
            row = conn.execute(
                """
                SELECT
                    SUM(
                        CASE
                            WHEN resolved_at IS NULL
                             AND disposition IN ('open', 'quarantined')
                             AND severity IN ('L1_REJECT_WRITE', 'L2_QUARANTINE_ROW')
                            THEN 1 ELSE 0
                        END
                    ) AS blocking_unresolved,
                    SUM(
                        CASE
                            WHEN resolved_at IS NULL
                             AND disposition IN ('open', 'quarantined')
                            THEN 1 ELSE 0
                        END
                    ) AS total_unresolved
                FROM dq_anomaly
                WHERE (? IS NULL OR dataset_key = ?)
                """,
                (dataset_key, dataset_key),
            ).fetchone()
        if row is None:
            return (0, 0)
        blocking = int(row["blocking_unresolved"] or 0)
        total = int(row["total_unresolved"] or 0)
        return (blocking, total)

    def list_dq_anomalies(
        self,
        *,
        dataset_key: str | None = None,
        disposition: DQDisposition | None = None,
        limit: int = 200,
    ) -> list[DQAnomalyRow]:
        """List DQ anomalies ordered newest first."""
        with self._connect(readonly=True) as conn:
            rows = conn.execute(
                """
                SELECT * FROM dq_anomaly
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
                severity=row["severity"],
                rule_code=str(row["rule_code"]),
                reason=str(row["reason"]),
                disposition=row["disposition"],
                detected_at=str(row["detected_at"]),
                resolved_at=row["resolved_at"],
            )
            for row in rows
        ]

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
        with self._connect(readonly=True) as conn:
            rows = conn.execute(
                """
                SELECT anomaly_id, dataset_key, trade_date, instrument_id,
                       severity, rule_code, reason, disposition, detected_at,
                       resolved_at
                FROM dq_anomaly
                WHERE instrument_id = ?
                  AND (? IS NULL OR disposition = ?)
                ORDER BY detected_at DESC, anomaly_id DESC
                LIMIT ?
                """,
                (iid, disposition, disposition, limit_val),
            ).fetchall()
        return [dict(row) for row in rows]

    def list_drift_logs(
        self,
        *,
        dataset_key: str | None = None,
        limit: int = 100,
    ) -> list[HistoricalDriftRow]:
        """List historical drift log records ordered newest first."""
        with self._connect(readonly=True) as conn:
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
        with self._connect(readonly=True) as conn:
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
        with self._connect(readonly=True) as conn:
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
        with self._connect() as conn, conn:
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
        with self._connect(readonly=True) as conn:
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
