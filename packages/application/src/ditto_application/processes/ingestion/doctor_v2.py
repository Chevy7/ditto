"""Data Layer v2 health inspector (<30s doctor check)."""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

import polars as pl
from ditto_data.lake.layout import LAKE_DATASET_SPECS
from ditto_data.lake.schemas import LAKE_SCHEMAS
from ditto_data.state.backup import SQLiteBackupService
from ditto_data.state.control_store import StateControlStore

__all__ = [
    "DataLakeDoctorV2",
    "DoctorCheckItem",
    "DoctorReport",
]

type CheckStatus = Literal["pass", "warn", "fail"]


@dataclass(frozen=True, slots=True)
class DoctorCheckItem:
    """Single check item produced by ``DataLakeDoctorV2``."""

    name: str
    status: CheckStatus
    detail: str
    duration_ms: float


@dataclass(frozen=True, slots=True)
class DoctorReport:
    """Structured health report returned by ``ditto data doctor`` and System v2 API."""

    ok: bool
    checked_at: str
    duration_ms: float
    sqlite_integrity: str
    sqlite_size_bytes: int
    sqlite_budget_bytes: int
    sqlite_within_budget: bool
    latest_backup_valid: bool | None
    parquet_files_checked: int
    parquet_errors: tuple[str, ...]
    dataset_watermarks_count: int
    open_anomaly_count: int
    recent_drift_count: int
    checks: tuple[DoctorCheckItem, ...]


class DataLakeDoctorV2:
    """Fast (<30s) Parquet + SQLite + Backup + Watermark health inspector."""

    def __init__(
        self,
        *,
        lake_root: Path,
        control_store: StateControlStore,
        backup_service: SQLiteBackupService | None = None,
    ) -> None:
        self._lake_root = lake_root.expanduser()
        self._store = control_store
        self._backup = backup_service

    def run(self) -> DoctorReport:
        """Execute all Tier 1 Parquet and Tier 2 SQLite integrity checks."""
        started = time.monotonic()
        checks: list[DoctorCheckItem] = []

        # 1. SQLite integrity_check
        t0 = time.monotonic()
        integrity = self._store.integrity_check()
        checks.append(
            DoctorCheckItem(
                name="sqlite_integrity",
                status="pass" if integrity == "ok" else "fail",
                detail=f"PRAGMA integrity_check = {integrity}",
                duration_ms=(time.monotonic() - t0) * 1000.0,
            )
        )

        # 2. SQLite < 50MB size budget
        t0 = time.monotonic()
        budget = self._store.check_size_budget()
        checks.append(
            DoctorCheckItem(
                name="sqlite_size_budget",
                status="pass" if budget.within_budget else "fail",
                detail=(
                    f"{budget.total_bytes / (1024 * 1024):.2f} MB / "
                    + f"{budget.budget_bytes / (1024 * 1024):.0f} MB"
                ),
                duration_ms=(time.monotonic() - t0) * 1000.0,
            )
        )

        # 3. Latest compressed SQLite backup verification
        t0 = time.monotonic()
        latest_backup_valid: bool | None = None
        if self._backup is not None:
            backups = self._backup.list_backups()
            if backups:
                latest_backup_valid = self._backup.verify_backup(backups[0])
                checks.append(
                    DoctorCheckItem(
                        name="sqlite_latest_backup",
                        status="pass" if latest_backup_valid else "fail",
                        detail=(
                            f"Verified {backups[0].name}: valid={latest_backup_valid}"
                        ),
                        duration_ms=(time.monotonic() - t0) * 1000.0,
                    )
                )
            else:
                checks.append(
                    DoctorCheckItem(
                        name="sqlite_latest_backup",
                        status="warn",
                        detail="No SQLite hot backups recorded yet",
                        duration_ms=(time.monotonic() - t0) * 1000.0,
                    )
                )

        # 4. Tier 1 Parquet readability & schema validation
        t0 = time.monotonic()
        parquet_checked = 0
        parquet_errors: list[str] = []
        if self._lake_root.exists():
            for dataset_key, spec in LAKE_DATASET_SPECS.items():
                if spec.partitioned_by_year:
                    ds_dir = spec.dataset_dir(self._lake_root)
                    pq_paths = (
                        sorted(ds_dir.glob("*.parquet")) if ds_dir.exists() else []
                    )
                else:
                    single = spec.partition_path(self._lake_root)
                    pq_paths = [single] if single.is_file() else []
                expected_cols = set(LAKE_SCHEMAS[dataset_key])
                for pq_path in pq_paths:
                    parquet_checked += 1
                    try:
                        actual_schema = pl.read_parquet_schema(pq_path)
                        missing = expected_cols - set(actual_schema)
                        if missing:
                            parquet_errors.append(
                                f"{dataset_key}/{pq_path.name}: "
                                + f"missing columns {sorted(missing)}"
                            )
                    except Exception as exc:
                        parquet_errors.append(
                            f"{dataset_key}/{pq_path.name}: unreadable ({exc})"
                        )
        checks.append(
            DoctorCheckItem(
                name="parquet_golden_lake",
                status="pass" if not parquet_errors else "fail",
                detail=(
                    f"Checked {parquet_checked} Parquet files; "
                    + f"errors={len(parquet_errors)}"
                ),
                duration_ms=(time.monotonic() - t0) * 1000.0,
            )
        )

        # 5. Watermarks, DQ anomalies, historical drift
        t0 = time.monotonic()
        watermarks = self._store.list_watermarks()
        failed_wm = [
            w.dataset_key for w in watermarks if w.status in {"failed", "empty_suspect"}
        ]
        open_anomalies = self._store.list_dq_anomalies(disposition="open", limit=500)
        drifts = self._store.list_drift_logs(limit=100)
        checks.append(
            DoctorCheckItem(
                name="watermarks_and_dq",
                status="warn" if (failed_wm or open_anomalies) else "pass",
                detail=(
                    f"watermarks={len(watermarks)}/{len(LAKE_DATASET_SPECS)}, "
                    + f"failed_or_suspect={len(failed_wm)}, "
                    + f"open_anomalies={len(open_anomalies)}, "
                    + f"recent_drifts={len(drifts)}"
                ),
                duration_ms=(time.monotonic() - t0) * 1000.0,
            )
        )

        overall_ok = (
            integrity == "ok"
            and budget.within_budget
            and not parquet_errors
            and latest_backup_valid is not False
        )
        return DoctorReport(
            ok=overall_ok,
            checked_at=datetime.now(UTC).isoformat(),
            duration_ms=(time.monotonic() - started) * 1000.0,
            sqlite_integrity=integrity,
            sqlite_size_bytes=budget.total_bytes,
            sqlite_budget_bytes=budget.budget_bytes,
            sqlite_within_budget=budget.within_budget,
            latest_backup_valid=latest_backup_valid,
            parquet_files_checked=parquet_checked,
            parquet_errors=tuple(parquet_errors),
            dataset_watermarks_count=len(watermarks),
            open_anomaly_count=len(open_anomalies),
            recent_drift_count=len(drifts),
            checks=tuple(checks),
        )
