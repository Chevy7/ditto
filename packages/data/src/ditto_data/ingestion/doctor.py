"""Data Layer v2 health inspector (<30s doctor check)."""

from __future__ import annotations

import bisect
import time
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Literal

import polars as pl
from ditto_platform.foundation.db.sqlite_handle import (
    DEFAULT_STATE_SQLITE_BUDGET_BYTES,
    SQLiteSizeBudgetStatus,
)
from ditto_platform.foundation.storage.workstation_backup import (
    WorkstationBackupService,
)

from ditto_data.catalog.lake_catalog_store import LakeCatalogStore, LakeCommitRecord
from ditto_data.lake.intervals import validate_intervals_invariants
from ditto_data.lake.layout import (
    LAKE_DATASET_SPECS,
    CriticalityTier,
    LakeDatasetSpec,
)
from ditto_data.lake.reader import LakePartitionReader, PartitionPhysicalStats
from ditto_data.lake.schemas import LAKE_SCHEMAS
from ditto_data.lake.writer import (
    DEFAULT_WAVE_LOCK_TIMEOUT,
    acquire_partition_write_lock,
)
from ditto_data.quality.lake_dq_gate import (
    EXPECTED_NON_NULL_SLAS,
    evaluate_non_null_slas,
)
from ditto_data.reference.store import ReferenceStore

__all__ = [
    "CalendarHoleAuditEntry",
    "CatalogReconcileResult",
    "DataLakeDoctor",
    "DoctorCheckItem",
    "DoctorReport",
]

type CheckStatus = Literal["pass", "warn", "fail"]


@dataclass(frozen=True, slots=True)
class DoctorCheckItem:
    """Single check item produced by ``DataLakeDoctor``."""

    name: str
    status: CheckStatus
    detail: str
    duration_ms: float


@dataclass(frozen=True, slots=True)
class CalendarHoleAuditEntry:
    """Per-dataset trading-calendar completeness summary from ``DataLakeDoctor``."""

    dataset_key: str
    criticality_tier: CriticalityTier
    expected_sessions: int
    present_sessions: int
    missing_sessions: tuple[date, ...]
    coverage_ratio: float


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
    calendar_holes: tuple[CalendarHoleAuditEntry, ...] = ()


@dataclass(frozen=True, slots=True)
class CatalogReconcileResult:
    """Summary of physical Parquet -> ``lake_catalog.sqlite`` reconciliation."""

    scanned_partitions: int
    repaired_partitions: int
    repaired_datasets: tuple[str, ...]
    errors: tuple[str, ...]


class DataLakeDoctor:
    """Fast (<30s) Parquet + SQLite + Backup + Watermark health inspector."""

    def __init__(
        self,
        *,
        lake_reader: LakePartitionReader,
        catalog_store: LakeCatalogStore,
        reference_store: ReferenceStore | None = None,
        backup_service: WorkstationBackupService | None = None,
    ) -> None:
        self._reader = lake_reader
        self._store = catalog_store
        self._reference_store = reference_store
        self._backup = backup_service

    def _scan_partition_locked(
        self,
        dataset_key: str,
        part_key: str,
    ) -> PartitionPhysicalStats:
        with acquire_partition_write_lock(
            self._store.state_root,
            dataset_key=dataset_key,
            partition_key=part_key,
            timeout=DEFAULT_WAVE_LOCK_TIMEOUT,
        ):
            return self._reader.scan_partition_metadata(dataset_key, part_key)

    def _reconcile_dataset(
        self,
        dataset_key: str,
    ) -> tuple[int, int, bool, list[str]]:
        """Scan one dataset's Parquet partitions and repair catalog drift."""
        spec = LAKE_DATASET_SPECS[dataset_key]
        partitions = self._reader.list_partitions(dataset_key)
        if not partitions:
            return 0, 0, False, []
        expected_checksums = self._store.latest_partition_checksums(dataset_key)
        watermark = self._store.get_watermark(dataset_key)
        dataset_max_date: date | None = None
        part_stats: list[PartitionPhysicalStats] = []
        errors: list[str] = []

        for part_key in partitions:
            try:
                stats = self._scan_partition_locked(dataset_key, part_key)
            except (
                OSError,
                ValueError,
                TimeoutError,
                pl.exceptions.PolarsError,
            ) as exc:
                errors.append(f"{dataset_key}/{part_key}: {exc}")
                continue
            if stats.max_business_date is not None and (
                dataset_max_date is None or stats.max_business_date > dataset_max_date
            ):
                dataset_max_date = stats.max_business_date
            part_stats.append(stats)

        if not part_stats:
            return len(partitions), 0, False, errors

        total_physical_rows = sum(item.row_count for item in part_stats)
        wm_drifted = (
            watermark is None
            or watermark.row_count != total_physical_rows
            or (
                dataset_max_date is not None
                and watermark.latest_business_date != dataset_max_date
            )
        )
        repaired_parts = 0
        for idx, stats in enumerate(part_stats):
            is_last = idx == len(part_stats) - 1
            if expected_checksums.get(
                stats.partition_key
            ) == stats.checksum_sha256 and not (is_last and wm_drifted):
                continue
            with acquire_partition_write_lock(
                self._store.state_root,
                dataset_key=dataset_key,
                partition_key=stats.partition_key,
                timeout=DEFAULT_WAVE_LOCK_TIMEOUT,
            ):
                fresh = self._reader.scan_partition_metadata(
                    dataset_key, stats.partition_key
                )
                eff_max = dataset_max_date
                if is_last and fresh.max_business_date is not None:
                    eff_max = (
                        fresh.max_business_date
                        if eff_max is None or fresh.max_business_date > eff_max
                        else eff_max
                    )
                self._store.commit_lake_write(
                    LakeCommitRecord(
                        dataset_key=dataset_key,
                        partition_key=fresh.partition_key,
                        wave=spec.wave,
                        latest_business_date=(
                            eff_max if is_last else fresh.max_business_date
                        ),
                        row_count=fresh.row_count,
                        checksum_sha256=fresh.checksum_sha256,
                        status="ready",
                        source="doctor_reconcile",
                    )
                )
            repaired_parts += 1
        return len(partitions), repaired_parts, repaired_parts > 0, errors

    def reconcile_catalog(self) -> CatalogReconcileResult:
        """
        Scan physical Parquet files & repair drifted ``lake_catalog.sqlite`` metadata.

        Per ``local-214`` D2.5: computes SHA-256 checksums, physical row counts,
        and latest business dates from Parquet files on disk, committing fresh
        catalog generations/watermarks whenever a partition is missing from
        ``lake_generations``, its checksum drifted, or its dataset watermark lags
        behind the physical lake.
        """
        scanned = 0
        repaired_parts = 0
        repaired_datasets: list[str] = []
        errors: list[str] = []

        for dataset_key in LAKE_DATASET_SPECS:
            ds_scanned, ds_repaired, any_repaired, ds_errors = self._reconcile_dataset(
                dataset_key
            )
            scanned += ds_scanned
            repaired_parts += ds_repaired
            errors.extend(ds_errors)
            if any_repaired:
                repaired_datasets.append(dataset_key)

        return CatalogReconcileResult(
            scanned_partitions=scanned,
            repaired_partitions=repaired_parts,
            repaired_datasets=tuple(sorted(repaired_datasets)),
            errors=tuple(errors),
        )

    def _run_reconcile_check(self) -> DoctorCheckItem:
        t0 = time.monotonic()
        reconcile_res = self.reconcile_catalog()
        err_suffix = (
            f"; errors={len(reconcile_res.errors)}" if reconcile_res.errors else ""
        )
        return DoctorCheckItem(
            name="catalog_reconciliation",
            status="fail" if reconcile_res.errors else "pass",
            detail=(
                f"Scanned {reconcile_res.scanned_partitions} partition(s); "
                f"repaired {reconcile_res.repaired_partitions} across "
                f"{len(reconcile_res.repaired_datasets)} dataset(s){err_suffix}"
            ),
            duration_ms=(time.monotonic() - t0) * 1000.0,
        )

    def _run_backup_check(self) -> tuple[bool | None, DoctorCheckItem | None]:
        if self._backup is None:
            return None, None
        t0 = time.monotonic()
        receipt = self._backup.latest_receipt()
        archives = self._backup.list_archives()
        if receipt is not None and receipt.get("status") == "failed":
            err_msg = str(receipt.get("error") or "unknown error")
            return False, DoctorCheckItem(
                name="sqlite_latest_backup",
                status="fail",
                detail=f"Latest workstation hot backup failed: {err_msg}",
                duration_ms=(time.monotonic() - t0) * 1000.0,
            )
        if archives:
            latest_backup_valid = self._backup.verify_archive(archives[0])
            return latest_backup_valid, DoctorCheckItem(
                name="sqlite_latest_backup",
                status="pass" if latest_backup_valid else "fail",
                detail=f"Verified {archives[0].name}: valid={latest_backup_valid}",
                duration_ms=(time.monotonic() - t0) * 1000.0,
            )
        return None, DoctorCheckItem(
            name="sqlite_latest_backup",
            status="warn",
            detail="No workstation hot backups recorded yet",
            duration_ms=(time.monotonic() - t0) * 1000.0,
        )

    def _run_sqlite_integrity_check(self) -> tuple[str, DoctorCheckItem]:
        t0 = time.monotonic()
        cat_integrity = self._store.integrity_check()
        ref_integrity = (
            self._reference_store.integrity_check()
            if self._reference_store is not None
            else "ok"
        )
        if cat_integrity == "ok" and ref_integrity == "ok":
            integrity = "ok"
        else:
            parts: list[str] = []
            if ref_integrity != "ok":
                parts.append(f"reference.sqlite: {ref_integrity}")
            if cat_integrity != "ok":
                parts.append(f"lake_catalog.sqlite: {cat_integrity}")
            integrity = "; ".join(parts)
        return integrity, DoctorCheckItem(
            name="sqlite_integrity",
            status="pass" if integrity == "ok" else "fail",
            detail=f"PRAGMA integrity_check = {integrity}",
            duration_ms=(time.monotonic() - t0) * 1000.0,
        )

    def _run_sqlite_budget_check(
        self,
    ) -> tuple[SQLiteSizeBudgetStatus, DoctorCheckItem]:
        t0 = time.monotonic()
        cat_budget = self._store.check_size_budget()
        ref_bytes = (
            self._reference_store.check_size_budget().total_bytes
            if self._reference_store is not None
            else 0
        )
        total_bytes = cat_budget.total_bytes + ref_bytes
        budget = SQLiteSizeBudgetStatus(
            total_bytes=total_bytes,
            budget_bytes=DEFAULT_STATE_SQLITE_BUDGET_BYTES,
            within_budget=total_bytes < DEFAULT_STATE_SQLITE_BUDGET_BYTES,
        )
        return budget, DoctorCheckItem(
            name="sqlite_size_budget",
            status="pass" if budget.within_budget else "fail",
            detail=(
                f"{budget.total_bytes / (1024 * 1024):.2f} MB / "
                f"{budget.budget_bytes / (1024 * 1024):.0f} MB"
            ),
            duration_ms=(time.monotonic() - t0) * 1000.0,
        )

    def _run_intervals_invariants_check(self) -> tuple[list[str], DoctorCheckItem]:
        """Validate zero-overlap, 9999-12-31 sentinel & bounds on ``_intervals``."""
        t0 = time.monotonic()
        violations: list[str] = []
        checked = 0
        for dataset_key, spec in LAKE_DATASET_SPECS.items():
            if spec.visibility_rule != "intervals_half_open":
                continue
            partitions = self._reader.list_partitions(dataset_key)
            if not partitions:
                continue
            checked += 1
            for part_key in partitions:
                try:
                    frame = self._reader.read_partition(dataset_key, part_key)
                except (OSError, ValueError, pl.exceptions.PolarsError) as exc:
                    violations.append(f"{dataset_key}/{part_key}:read_error({exc})")
                    continue
                group_cols = (
                    tuple(
                        dict.fromkeys(
                            c
                            for c in (
                                *spec.required_partition_columns,
                                *spec.entity_columns,
                            )
                            if c in frame.columns
                        )
                    )
                    or spec.entity_columns
                )
                violations.extend(
                    validate_intervals_invariants(
                        dataset_key, frame, group_columns=group_cols
                    )
                )
        return violations, DoctorCheckItem(
            name="intervals_invariants",
            status="fail" if violations else "pass",
            detail=(
                f"Intervals invariant violations ({len(violations)}): "
                + "; ".join(violations[:10])
                if violations
                else (
                    f"Checked {checked} _intervals dataset(s); "
                    "zero overlap & valid sentinel"
                )
            ),
            duration_ms=(time.monotonic() - t0) * 1000.0,
        )

    def _check_partition_fk(
        self,
        dataset_key: str,
        part_key: str,
        fk_cols: list[str],
        known_ids: set[int],
    ) -> list[str]:
        try:
            frame = self._reader.read_partition(dataset_key, part_key)
        except (OSError, ValueError, pl.exceptions.PolarsError) as exc:
            return [f"{dataset_key}/{part_key}:read_error({exc})"]
        if frame.is_empty():
            return []
        found: list[str] = []
        for fk_col in fk_cols:
            if fk_col not in frame.columns:
                continue
            observed = {
                int(iid)
                for iid in frame.get_column(fk_col).drop_nulls().unique().to_list()
            }
            missing = sorted(observed - known_ids)
            if missing:
                sample = ", ".join(str(x) for x in missing[:5])
                found.append(
                    f"{dataset_key}/{part_key}.{fk_col} has {len(missing)} "
                    f"unknown id(s) (sample: {sample})"
                )
        return found

    def _run_reference_instrument_fk_check(self) -> tuple[list[str], DoctorCheckItem]:
        """Verify materialized instrument IDs exist in ``reference.instrument``."""
        t0 = time.monotonic()
        if self._reference_store is None:
            return [], DoctorCheckItem(
                name="reference_instrument_fk",
                status="pass",
                detail="ReferenceStore not attached; skipped FK check",
                duration_ms=(time.monotonic() - t0) * 1000.0,
            )
        known_ids = {
            row.instrument_id for row in self._reference_store.list_instruments()
        }
        violations: list[str] = []
        datasets_checked = 0
        for dataset_key in LAKE_DATASET_SPECS:
            schema = LAKE_SCHEMAS.get(dataset_key, {})
            fk_cols = [
                col for col in ("instrument_id", "index_instrument_id") if col in schema
            ]
            partitions = self._reader.list_partitions(dataset_key) if fk_cols else []
            if not partitions:
                continue
            datasets_checked += 1
            for part_key in partitions:
                violations.extend(
                    self._check_partition_fk(dataset_key, part_key, fk_cols, known_ids)
                )
        return violations, DoctorCheckItem(
            name="reference_instrument_fk",
            status="fail" if violations else "pass",
            detail=(
                f"Reference instrument FK violations ({len(violations)}): "
                + "; ".join(violations[:10])
                if violations
                else (
                    f"Checked {datasets_checked} dataset(s) against "
                    f"{len(known_ids)} master instrument(s)"
                )
            ),
            duration_ms=(time.monotonic() - t0) * 1000.0,
        )

    @staticmethod
    def _missing_weekly_sessions(
        expected_open_days: Sequence[date],
        present_dates: set[date],
    ) -> tuple[int, tuple[date, ...]]:
        weeks: dict[tuple[int, int], list[date]] = {}
        for d in expected_open_days:
            iso = d.isocalendar()
            weeks.setdefault((iso.year, iso.week), []).append(d)
        missing_weeks = [
            days[-1]
            for days in weeks.values()
            if not any(
                days[0] - timedelta(days=3) <= pd <= days[-1] + timedelta(days=2)
                for pd in present_dates
            )
        ]
        return len(weeks), tuple(sorted(missing_weeks))

    @staticmethod
    def _missing_monthly_sessions(
        expected_open_days: Sequence[date],
        present_dates: set[date],
    ) -> tuple[int, tuple[date, ...]]:
        months: dict[tuple[int, int], list[date]] = {}
        for d in expected_open_days:
            months.setdefault((d.year, d.month), []).append(d)
        present_months = {(pd.year, pd.month) for pd in present_dates}
        missing_months = [
            days[-1] for ym, days in months.items() if ym not in present_months
        ]
        return len(months), tuple(sorted(missing_months))

    @staticmethod
    def _missing_bounded_asof_sessions(
        spec: LakeDatasetSpec,
        expected_open_days: Sequence[date],
        present_dates: set[date],
    ) -> tuple[int, tuple[date, ...]]:
        sorted_present = sorted(present_dates)
        max_gap = spec.max_staleness or timedelta(days=15)
        missing_stale = [
            d
            for d in expected_open_days
            if (idx := bisect.bisect_right(sorted_present, d) - 1) < 0
            or (d - sorted_present[idx]) > max_gap
        ]
        return len(expected_open_days), tuple(missing_stale)

    @classmethod
    def _compute_dataset_missing_sessions(
        cls,
        spec: LakeDatasetSpec,
        *,
        expected_open_days: Sequence[date],
        present_dates: set[date],
    ) -> tuple[int, tuple[date, ...]]:
        """Compute expected session count and missing sessions by table cadence."""
        if not expected_open_days:
            return 0, ()
        if spec.wave == "weekly":
            return cls._missing_weekly_sessions(expected_open_days, present_dates)
        if spec.wave == "monthly":
            return cls._missing_monthly_sessions(expected_open_days, present_dates)
        if (
            spec.alignment_mode == "bounded_asof"
            and spec.dataset_key != "etf_nav_daily"
        ):
            return cls._missing_bounded_asof_sessions(
                spec, expected_open_days, present_dates
            )
        missing_daily = tuple(d for d in expected_open_days if d not in present_dates)
        return len(expected_open_days), missing_daily

    def _read_present_dates(self, dataset_key: str, date_col: str) -> set[date]:
        if not self._reader.list_partitions(dataset_key):
            return set()
        try:
            lf = self._reader.scan_dataset(dataset_key, columns=[date_col])
            raw_dates = (
                lf.select(pl.col(date_col).unique())
                .collect()
                .get_column(date_col)
                .drop_nulls()
                .to_list()
            )
        except (OSError, ValueError, pl.exceptions.PolarsError):
            return set()
        return {d for d in raw_dates if isinstance(d, date)}

    def _audit_single_grid_dataset(
        self,
        dataset_key: str,
        *,
        watermark_date: date | None,
        start_date: date | None,
        end_date: date | None,
    ) -> CalendarHoleAuditEntry | None:
        spec = LAKE_DATASET_SPECS.get(dataset_key)
        if self._reference_store is None or spec is None or spec.topology != "grid":
            return None
        present_dates = self._read_present_dates(dataset_key, spec.date_column)
        if not present_dates:
            return None

        min_present = min(present_dates)
        max_present = max(present_dates)
        eff_start = (
            max(min_present, spec.available_from)
            if spec.available_from is not None
            else min_present
        )
        if start_date is not None:
            eff_start = max(eff_start, start_date)
        eff_end = (
            max(max_present, watermark_date)
            if watermark_date is not None
            else max_present
        )
        if end_date is not None:
            eff_end = min(eff_end, end_date)
        open_days = (
            self._reference_store.list_trading_days(eff_start, eff_end)
            if eff_end >= eff_start
            else []
        )
        if not open_days:
            return None

        expected_count, missing = self._compute_dataset_missing_sessions(
            spec,
            expected_open_days=open_days,
            present_dates=present_dates,
        )
        present_count = max(0, expected_count - len(missing))
        coverage = present_count / float(expected_count) if expected_count > 0 else 1.0
        return CalendarHoleAuditEntry(
            dataset_key=dataset_key,
            criticality_tier=spec.criticality_tier,
            expected_sessions=expected_count,
            present_sessions=present_count,
            missing_sessions=missing,
            coverage_ratio=coverage,
        )

    def calendar_hole_audit(
        self,
        *,
        datasets: Sequence[str] | None = None,
        start_date: date | None = None,
        end_date: date | None = None,
    ) -> tuple[CalendarHoleAuditEntry, ...]:
        """Sub-second single-column scan detecting internal trading-day holes."""
        if self._reference_store is None:
            return ()
        target_keys = (
            tuple(dict.fromkeys(datasets))
            if datasets is not None
            else tuple(LAKE_DATASET_SPECS)
        )
        watermarks = {w.dataset_key: w for w in self._store.list_watermarks()}
        entries: list[CalendarHoleAuditEntry] = []
        for dataset_key in target_keys:
            wm = watermarks.get(dataset_key)
            entry = self._audit_single_grid_dataset(
                dataset_key,
                watermark_date=wm.latest_business_date if wm is not None else None,
                start_date=start_date,
                end_date=end_date,
            )
            if entry is not None:
                entries.append(entry)
        return tuple(entries)

    def _run_calendar_hole_audit_check(
        self,
    ) -> tuple[tuple[CalendarHoleAuditEntry, ...], bool, DoctorCheckItem]:
        """Run sub-second calendar hole scan across materialized grid datasets."""
        t0 = time.monotonic()
        if self._reference_store is None:
            return (
                (),
                False,
                DoctorCheckItem(
                    name="calendar_hole_audit",
                    status="pass",
                    detail="ReferenceStore not attached; skipped calendar hole audit",
                    duration_ms=(time.monotonic() - t0) * 1000.0,
                ),
            )
        entries = self.calendar_hole_audit()
        c01_holes = [
            e
            for e in entries
            if e.missing_sessions and e.criticality_tier in {"C0", "C1"}
        ]
        c23_holes = [
            e
            for e in entries
            if e.missing_sessions and e.criticality_tier in {"C2", "C3"}
        ]
        if c01_holes:
            summary = ", ".join(
                f"{e.dataset_key}({e.criticality_tier}:{len(e.missing_sessions)})"
                for e in c01_holes[:8]
            )
            return (
                entries,
                True,
                DoctorCheckItem(
                    name="calendar_hole_audit",
                    status="fail",
                    detail=f"C0/C1 calendar holes detected: {summary}",
                    duration_ms=(time.monotonic() - t0) * 1000.0,
                ),
            )
        if c23_holes:
            summary = ", ".join(
                f"{e.dataset_key}({e.criticality_tier}:{len(e.missing_sessions)})"
                for e in c23_holes[:8]
            )
            return (
                entries,
                False,
                DoctorCheckItem(
                    name="calendar_hole_audit",
                    status="warn",
                    detail=f"C2/C3 calendar holes detected: {summary}",
                    duration_ms=(time.monotonic() - t0) * 1000.0,
                ),
            )
        return (
            entries,
            False,
            DoctorCheckItem(
                name="calendar_hole_audit",
                status="pass",
                detail=f"Audited {len(entries)} grid dataset(s); 0 calendar holes",
                duration_ms=(time.monotonic() - t0) * 1000.0,
            ),
        )

    def run(self, *, reconcile_catalog: bool = False) -> DoctorReport:
        """Execute all Tier 1 Parquet and Tier 2 SQLite integrity checks."""
        started = time.monotonic()
        checks: list[DoctorCheckItem] = []

        if reconcile_catalog:
            checks.append(self._run_reconcile_check())

        # 1. SQLite integrity_check
        integrity, integrity_check = self._run_sqlite_integrity_check()
        checks.append(integrity_check)

        # 2. SQLite < 50MB size budget
        budget, budget_check = self._run_sqlite_budget_check()
        checks.append(budget_check)

        # 3. Latest workstation hot backup archive & receipt verification
        latest_backup_valid, backup_check = self._run_backup_check()
        if backup_check is not None:
            checks.append(backup_check)

        # 4. Tier 1 Parquet readability, schema & committed checksum validation
        t0 = time.monotonic()
        expected_checksums = {
            dataset_key: self._store.latest_partition_checksums(dataset_key)
            for dataset_key in LAKE_DATASET_SPECS
        }
        inspection = self._reader.inspect_lake_files(expected_checksums)
        parquet_checked = inspection.checked_files
        parquet_errors = (
            *inspection.schema_errors,
            *inspection.checksum_errors,
        )
        checks.append(
            DoctorCheckItem(
                name="parquet_golden_lake",
                status="pass" if not parquet_errors else "fail",
                detail=(
                    f"Checked {parquet_checked} Parquet files; "
                    f"errors={len(parquet_errors)}"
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
                    f"failed_or_suspect={len(failed_wm)}, "
                    f"open_anomalies={len(open_anomalies)}, "
                    f"recent_drifts={len(drifts)}"
                ),
                duration_ms=(time.monotonic() - t0) * 1000.0,
            )
        )

        # 6. Core column Non-Null SLA audit across materialized datasets
        t0 = time.monotonic()
        sla_breaches: list[str] = []
        for dataset_key in EXPECTED_NON_NULL_SLAS:
            partitions = self._reader.list_partitions(dataset_key)
            if not partitions:
                continue
            target_part = sorted(partitions)[-1]
            try:
                frame = self._reader.read_partition(dataset_key, target_part)
            except (OSError, ValueError, pl.exceptions.PolarsError) as exc:
                sla_breaches.append(f"{dataset_key}:read_error({exc})")
                continue
            for v in evaluate_non_null_slas(dataset_key, frame):
                sla_breaches.append(
                    f"{v.dataset_key}.{v.column}={v.observed_ratio:.1%}<{v.min_ratio:.0%}"
                )
        checks.append(
            DoctorCheckItem(
                name="non_null_sla",
                status="fail" if sla_breaches else "pass",
                detail=(
                    f"Non-Null SLA breaches ({len(sla_breaches)}): "
                    + "; ".join(sla_breaches[:10])
                    if sla_breaches
                    else "All present datasets satisfy EXPECTED_NON_NULL_SLAS"
                ),
                duration_ms=(time.monotonic() - t0) * 1000.0,
            )
        )

        # 7. SCD2 _intervals zero-overlap + non-null 9999-12-31 sentinel invariants
        interval_violations, interval_check = self._run_intervals_invariants_check()
        checks.append(interval_check)

        # 8. Lake-wide instrument_id FK existence against reference.instrument
        fk_violations, fk_check = self._run_reference_instrument_fk_check()
        checks.append(fk_check)

        # 9. Sub-second trading-calendar internal hole audit across grid tables
        hole_entries, has_critical_holes, hole_check = (
            self._run_calendar_hole_audit_check()
        )
        checks.append(hole_check)

        overall_ok = (
            integrity == "ok"
            and budget.within_budget
            and not parquet_errors
            and not sla_breaches
            and not interval_violations
            and not fk_violations
            and not has_critical_holes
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
            parquet_errors=parquet_errors,
            dataset_watermarks_count=len(watermarks),
            open_anomaly_count=len(open_anomalies),
            recent_drift_count=len(drifts),
            checks=tuple(checks),
            calendar_holes=hole_entries,
        )
