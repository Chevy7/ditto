"""Contracts, mappings, shared helpers, and report types for offline migration."""

from __future__ import annotations

import hashlib
import os
import shutil
import sqlite3
import uuid
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, Final, Literal

from ditto_data.lake.layout import LAKE_DATASET_SPECS

from ditto_application.exceptions import AppProcessError

__all__ = [
    "ALL_LEGACY_PRIMARY_MAP",
    "DEFAULT_MIN_FREE_BYTES",
    "G5_MAINTENANCE_MARKER_KEY",
    "LEGACY_27_DATASETS",
    "LEGACY_27_TO_CANONICAL_34",
    "RETIRED_PRE_G1_KEYS",
    "DataArchitectureDatasetSummary",
    "DataArchitectureMigrationError",
    "DataArchitectureMigrationLockError",
    "DataArchitectureMigrationReport",
    "DataArchitectureMigrationSpaceError",
    "DiscoveredPartition",
    "DomainPaths",
    "FaultInjector",
    "Legacy27DatasetDef",
    "MigrationStatus",
    "SQLiteUpgradeSummary",
    "SqliteBackupReceipt",
    "StagedPartition",
    "SwapState",
    "WorkstationMigrationHooks",
    "atomic_copy_file",
    "cleanup_sqlite_sidecars",
    "fsync_file",
    "is_orphan_partition_key",
    "read_sqlite_user_version_opt",
    "sha256_file",
    "verify_sqlite_integrity_and_checkpoint",
]

DEFAULT_MIN_FREE_BYTES: Final[int] = 2 * 1024 * 1024 * 1024  # 2 GiB
G5_MAINTENANCE_MARKER_KEY: Final[str] = "g5_data_architecture_v1"
YEAR_PARTITION_LEN: Final[int] = 4
_HASH_CHUNK_BYTES: Final[int] = 1024 * 1024

type MigrationStatus = Literal["DRY_RUN", "NOOP_ALREADY_MIGRATED", "MIGRATED"]
type FaultInjector = Callable[[str], None]


class DataArchitectureMigrationError(AppProcessError):
    """Base error for offline ``migrate-data-architecture`` failures."""

    def __init__(
        self,
        message: str,
        *,
        reason_code: str = "DATA_ARCHITECTURE_MIGRATION_FAILED",
    ) -> None:
        super().__init__(message, details={"reason_code": reason_code})
        self.reason_code = reason_code


class DataArchitectureMigrationLockError(DataArchitectureMigrationError):
    """Raised fail-closed when server, writer, backup, or SQLite locks are held."""

    def __init__(self, message: str) -> None:
        super().__init__(
            message,
            reason_code="DATA_ARCHITECTURE_MIGRATION_ACTIVE_LOCK",
        )


class DataArchitectureMigrationSpaceError(DataArchitectureMigrationError):
    """Raised fail-closed when free disk space is below the safety floor."""

    def __init__(self, message: str) -> None:
        super().__init__(
            message,
            reason_code="DATA_ARCHITECTURE_MIGRATION_INSUFFICIENT_SPACE",
        )


@dataclass(frozen=True, slots=True)
class Legacy27DatasetDef:
    """Physical location and target mapping for one pre-G5 27-table lake dataset."""

    old_key: str
    relative_template: str
    partitioned_by_year: bool
    target_keys: tuple[str, ...]
    same_path_as_target: bool = False


@dataclass(frozen=True, slots=True)
class DiscoveredPartition:
    """One discovered pre-G5 Parquet partition on disk."""

    entry: Legacy27DatasetDef
    partition_key: str
    path: Path


@dataclass(frozen=True, slots=True)
class SqliteBackupReceipt:
    """Verified SQLite Online Backup receipt created in Stage 2."""

    db_name: str
    path: Path
    sha256: str


@dataclass(frozen=True, slots=True)
class DomainPaths:
    """Explicit resolved filesystem paths for all 5 workstation domains."""

    state_root: Path
    lake_root: Path
    reference_db: Path
    catalog_dir: Path
    catalog_db: Path
    checkpoint_path: Path
    workstation_db: Path
    runtime_dir: Path
    locks_dir: Path
    backups_dir: Path
    journal_path: Path
    staging_lake_dir: Path
    backup_lake_dir: Path
    staging_db_dir: Path
    state_backup_dir: Path


@dataclass(slots=True)
class SwapState:
    """Mutable rollback tracker populated as Stage 6 performs atomic swaps."""

    moved_old_lake_entries: list[str] = field(default_factory=list)
    moved_new_lake_entries: list[str] = field(default_factory=list)
    replaced_sqlite_dbs: list[str] = field(default_factory=list)
    checkpoint_replaced: bool = False
    checkpoint_existed: bool = False
    archived_lock_names: list[str] = field(default_factory=list)


LEGACY_27_DATASETS: Final[tuple[Legacy27DatasetDef, ...]] = (
    # --- Equity (7 -> 7 + 2 SCD2 interval tables) ---
    Legacy27DatasetDef(
        "eq_bars_daily",
        "eq/bars_daily/{year}.parquet",
        True,
        ("eq_bar_daily", "ref_security_status_intervals"),
    ),
    Legacy27DatasetDef(
        "eq_valuation_daily",
        "eq/valuation_daily/{year}.parquet",
        True,
        ("eq_valuation_daily",),
        same_path_as_target=True,
    ),
    Legacy27DatasetDef(
        "eq_moneyflow_daily",
        "eq/moneyflow_daily/{year}.parquet",
        True,
        ("eq_moneyflow_daily",),
        same_path_as_target=True,
    ),
    Legacy27DatasetDef(
        "eq_chip_dist_daily",
        "eq/chip_dist_daily/{year}.parquet",
        True,
        ("eq_chip_distribution_daily",),
    ),
    Legacy27DatasetDef(
        "eq_limit_hit_daily",
        "eq/limit_hit_daily/{year}.parquet",
        True,
        ("eq_limit_hit_daily",),
        same_path_as_target=True,
    ),
    Legacy27DatasetDef(
        "eq_dragon_tiger_inst_daily",
        "eq/dragon_tiger_inst_daily/{year}.parquet",
        True,
        ("eq_dragon_tiger_seat_daily",),
    ),
    Legacy27DatasetDef(
        "eq_margin_daily",
        "eq/margin_daily/{year}.parquet",
        True,
        ("eq_margin_daily", "ref_margin_eligibility_intervals"),
        same_path_as_target=True,
    ),
    # --- ETF (2 -> 3) ---
    Legacy27DatasetDef(
        "etf_bars_nav_daily",
        "etf/bars_nav_daily/{year}.parquet",
        True,
        ("etf_bar_daily", "etf_nav_daily"),
    ),
    Legacy27DatasetDef(
        "etf_dividend_events",
        "etf/dividend_events.parquet",
        False,
        ("etf_dividend_events",),
        same_path_as_target=True,
    ),
    # --- Index & Sector Flow (4 -> 5) ---
    Legacy27DatasetDef(
        "idx_bars_daily",
        "idx/bars_daily/{year}.parquet",
        True,
        ("idx_bar_daily", "idx_global_bar_daily"),
    ),
    Legacy27DatasetDef(
        "idx_valuation_daily",
        "idx/valuation_daily/{year}.parquet",
        True,
        ("idx_valuation_daily",),
        same_path_as_target=True,
    ),
    Legacy27DatasetDef(
        "idx_constituent_weights_monthly",
        "idx/constituent_weights_monthly/{year}.parquet",
        True,
        ("idx_constituent_weight_monthly",),
    ),
    Legacy27DatasetDef(
        "idx_ths_sector_moneyflow_daily",
        "idx/ths_sector_moneyflow_daily/{year}.parquet",
        True,
        ("idx_sector_moneyflow_daily",),
    ),
    # --- Futures (1 -> 1) ---
    Legacy27DatasetDef(
        "fut_index_basis_daily",
        "fut/index_basis_daily.parquet",
        False,
        ("fut_index_basis_daily",),
        same_path_as_target=True,
    ),
    # --- Macro & Rate (2 -> 4) ---
    Legacy27DatasetDef(
        "macro_cn_indicators_pit",
        "macro/cn_indicators_pit.parquet",
        False,
        ("macro_cn_indicator_vintages", "rate_cn_yield_daily"),
    ),
    Legacy27DatasetDef(
        "macro_us_indicators_pit",
        "macro/us_indicators_pit.parquet",
        False,
        ("macro_us_indicator_vintages", "rate_us_yield_daily"),
    ),
    # --- FX & Commodity (1 -> 2, zero cross tables) ---
    Legacy27DatasetDef(
        "mkt_fx_commodity_bars_daily",
        "mkt/fx_commodity_bars_daily/{year}.parquet",
        True,
        ("fx_bar_daily", "commodity_spot_bar_daily"),
    ),
    # --- Financial (3 -> 3) ---
    Legacy27DatasetDef(
        "fin_statements_pit",
        "fin/statements_pit/{year}.parquet",
        True,
        ("fin_statement_vintages",),
    ),
    Legacy27DatasetDef(
        "fin_metrics_ttm",
        "fin/metrics_ttm.parquet",
        False,
        ("fin_metric_vintages",),
    ),
    Legacy27DatasetDef(
        "fin_earnings_events",
        "fin/earnings_events.parquet",
        False,
        ("fin_earnings_events",),
        same_path_as_target=True,
    ),
    # --- Corporate Events & Pledge (6 -> 6) ---
    Legacy27DatasetDef(
        "corp_dividend_events",
        "corp/dividend_events.parquet",
        False,
        ("corp_dividend_events",),
        same_path_as_target=True,
    ),
    Legacy27DatasetDef(
        "corp_repurchase_events",
        "corp/repurchase_events.parquet",
        False,
        ("corp_repurchase_events",),
        same_path_as_target=True,
    ),
    Legacy27DatasetDef(
        "corp_share_unlock_events",
        "corp/share_unlock_events.parquet",
        False,
        ("corp_share_unlock_events",),
        same_path_as_target=True,
    ),
    Legacy27DatasetDef(
        "corp_insider_trade_events",
        "corp/insider_trade_events.parquet",
        False,
        ("corp_insider_trade_events",),
        same_path_as_target=True,
    ),
    Legacy27DatasetDef(
        "corp_holder_count_events",
        "corp/holder_count_events.parquet",
        False,
        ("corp_holder_count_events",),
        same_path_as_target=True,
    ),
    Legacy27DatasetDef(
        "corp_equity_pledge_weekly",
        "corp/equity_pledge_weekly/{year}.parquet",
        True,
        ("corp_equity_pledge_weekly",),
        same_path_as_target=True,
    ),
    # --- Reference Intervals (1 -> 1) ---
    Legacy27DatasetDef(
        "ref_industry_membership_intervals",
        "ref/industry_membership_intervals.parquet",
        False,
        ("ref_industry_intervals",),
    ),
)

LEGACY_27_TO_CANONICAL_34: Final[dict[str, tuple[str, ...]]] = {
    entry.old_key: entry.target_keys for entry in LEGACY_27_DATASETS
}

RETIRED_PRE_G1_KEYS: Final[dict[str, str]] = {
    "equity_daily": "eq_bar_daily",
    "equity_valuation": "eq_valuation_daily",
    "equity_moneyflow": "eq_moneyflow_daily",
    "equity_cyq": "eq_chip_distribution_daily",
    "etf_daily": "etf_bar_daily",
    "etf_dividends": "etf_dividend_events",
    "index_daily": "idx_bar_daily",
    "index_valuation": "idx_valuation_daily",
    "index_weights": "idx_constituent_weight_monthly",
    "index_futures_basis": "fut_index_basis_daily",
    "macro_cn": "macro_cn_indicator_vintages",
    "macro_us": "macro_us_indicator_vintages",
    "fx_commodity_daily": "fx_bar_daily",
    "financial_pit": "fin_statement_vintages",
    "financial_ttm": "fin_metric_vintages",
    "earnings_events": "fin_earnings_events",
    "corporate_dividends": "corp_dividend_events",
    "corporate_repurchases": "corp_repurchase_events",
    "corporate_unlocks": "corp_share_unlock_events",
    "corporate_holder_trades": "corp_insider_trade_events",
    "corporate_holder_counts": "corp_holder_count_events",
    "industry_membership": "ref_industry_intervals",
    "smart_limit_hits": "eq_limit_hit_daily",
    "smart_dragon_tiger": "eq_dragon_tiger_seat_daily",
    "smart_ths_moneyflow": "idx_sector_moneyflow_daily",
    "smart_pledge_margin": "eq_margin_daily",
}

ALL_LEGACY_PRIMARY_MAP: Final[dict[str, str]] = {
    **RETIRED_PRE_G1_KEYS,
    **{
        old: targets[0]
        for old, targets in LEGACY_27_TO_CANONICAL_34.items()
        if old != targets[0]
    },
}


@dataclass(frozen=True, slots=True)
class WorkstationMigrationHooks:
    """Injected composition-root hooks for ``workstation.sqlite`` v7 upgrade."""

    migrate_to_v7: Callable[[Path], int]
    record_marker: Callable[[Path, str], None]


@dataclass(frozen=True, slots=True)
class StagedPartition:
    """One canonical Parquet partition written into staging during Stage 4."""

    dataset_key: str
    source_dataset_key: str
    partition_key: str
    staged_path: Path
    final_path: Path
    row_count: int
    checksum_sha256: str
    latest_business_date: date | None


@dataclass(frozen=True, slots=True)
class DataArchitectureDatasetSummary:
    """Per-dataset conversion summary in ``DataArchitectureMigrationReport``."""

    dataset_key: str
    source_dataset_key: str
    partitions_migrated: tuple[str, ...]
    rows_written: int
    checksums: dict[str, str]


@dataclass(frozen=True, slots=True)
class SQLiteUpgradeSummary:
    """Version and backup receipt for one of the three SQLite databases."""

    db_name: Literal["reference", "lake_catalog", "workstation"]
    present: bool
    version_before: int | None
    version_after: int | None
    table_count_after: int | None = None
    backup_path: str | None = None
    backup_sha256: str | None = None


@dataclass(frozen=True, slots=True)
class DataArchitectureMigrationReport:
    """Structured JSON-serializable report for dry-run and live execution."""

    status: MigrationStatus
    state_root: str
    lake_root: str
    free_bytes: int
    required_free_bytes: int
    source_files_found: int
    target_files_written: int
    total_rows_source: int
    total_rows_target: int
    datasets: tuple[DataArchitectureDatasetSummary, ...]
    sqlite_upgrades: tuple[SQLiteUpgradeSummary, ...]
    reference_enrichment: dict[str, int]
    catalog_rows_updated: dict[str, int]
    checkpoint_updated: bool
    stale_locks_removed: int
    doctor_ok: bool | None
    doctor_errors: tuple[str, ...]
    backup_dir: str | None
    duration_ms: float

    def to_dict(self) -> dict[str, Any]:
        """Serialize report into a plain JSON-compatible dictionary."""
        return {
            "status": self.status,
            "state_root": self.state_root,
            "lake_root": self.lake_root,
            "free_bytes": self.free_bytes,
            "required_free_bytes": self.required_free_bytes,
            "source_files_found": self.source_files_found,
            "target_files_written": self.target_files_written,
            "total_rows_source": self.total_rows_source,
            "total_rows_target": self.total_rows_target,
            "datasets": [
                {
                    "dataset_key": ds.dataset_key,
                    "source_dataset_key": ds.source_dataset_key,
                    "partitions_migrated": list(ds.partitions_migrated),
                    "rows_written": ds.rows_written,
                    "checksums": dict(ds.checksums),
                }
                for ds in self.datasets
            ],
            "sqlite_upgrades": [
                {
                    "db_name": db.db_name,
                    "present": db.present,
                    "version_before": db.version_before,
                    "version_after": db.version_after,
                    "table_count_after": db.table_count_after,
                    "backup_path": db.backup_path,
                    "backup_sha256": db.backup_sha256,
                }
                for db in self.sqlite_upgrades
            ],
            "reference_enrichment": dict(self.reference_enrichment),
            "catalog_rows_updated": dict(self.catalog_rows_updated),
            "checkpoint_updated": self.checkpoint_updated,
            "stale_locks_removed": self.stale_locks_removed,
            "doctor_ok": self.doctor_ok,
            "doctor_errors": list(self.doctor_errors),
            "backup_dir": self.backup_dir,
            "duration_ms": self.duration_ms,
        }


def sha256_file(path: Path) -> str:
    """Stream-compute SHA-256 hex digest of ``path``."""
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(_HASH_CHUNK_BYTES):
            digest.update(chunk)
    return digest.hexdigest()


def fsync_file(path: Path) -> None:
    """Flush OS page cache for ``path``."""
    with path.open("rb") as fh:
        os.fsync(fh.fileno())


def atomic_copy_file(src: Path, dst: Path) -> None:
    """Copy ``src`` to a sibling temp file, fsync, and atomically replace ``dst``."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = dst.parent / f".{dst.name}.mig.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"
    try:
        shutil.copyfile(src, tmp_path)
        fsync_file(tmp_path)
        tmp_path.replace(dst)
    finally:
        tmp_path.unlink(missing_ok=True)


def cleanup_sqlite_sidecars(db_path: Path) -> None:
    """Remove ``-wal`` and ``-shm`` sidecar files next to ``db_path``."""
    for suffix in ("-wal", "-shm"):
        Path(f"{db_path}{suffix}").unlink(missing_ok=True)


def read_sqlite_user_version_opt(db_path: Path) -> int | None:
    """Read ``PRAGMA user_version`` without creating or leaking WAL sidecars."""
    if not db_path.is_file():
        return None
    with closing(sqlite3.connect(str(db_path), timeout=30.0)) as conn:
        conn.execute("PRAGMA query_only = ON")
        row = conn.execute("PRAGMA user_version").fetchone()
        return int(row[0]) if row is not None else 0


def verify_sqlite_integrity_and_checkpoint(
    db_path: Path,
    *,
    label: str,
    check_foreign_keys: bool = True,
) -> None:
    """Run ``integrity_check``, optional ``foreign_key_check``, and WAL truncate."""
    with closing(sqlite3.connect(str(db_path), timeout=30.0)) as conn:
        integrity = [
            str(r[0]) for r in conn.execute("PRAGMA integrity_check").fetchall()
        ]
        if integrity != ["ok"]:
            msg = f"{label} integrity_check failed: {integrity}"
            raise DataArchitectureMigrationError(msg)
        if check_foreign_keys:
            fk_errors = conn.execute("PRAGMA foreign_key_check").fetchall()
            if fk_errors:
                msg = f"{label} foreign_key_check failed: {len(fk_errors)} violation(s)"
                raise DataArchitectureMigrationError(msg)
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")


def is_orphan_partition_key(dataset_key: str, partition_key: str) -> bool:
    """Return True when ``partition_key`` violates ``dataset_key``'s layout spec."""
    spec = LAKE_DATASET_SPECS.get(dataset_key)
    if spec is None:
        return True
    if spec.partitioned_by_year and partition_key == "all":
        return True
    return (
        not spec.partitioned_by_year
        and len(partition_key) == YEAR_PARTITION_LEN
        and partition_key.isdigit()
    )
