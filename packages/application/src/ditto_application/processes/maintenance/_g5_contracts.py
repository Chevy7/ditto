"""Contracts, mappings, and report types for Phase G5D offline migration."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, Final, Literal

from ditto_application.exceptions import AppProcessError

__all__ = [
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
    "FaultInjector",
    "Legacy27DatasetDef",
    "MigrationStatus",
    "SQLiteUpgradeSummary",
    "StagedPartition",
    "WorkstationMigrationHooks",
]

DEFAULT_MIN_FREE_BYTES: Final[int] = 2 * 1024 * 1024 * 1024  # 2 GiB
G5_MAINTENANCE_MARKER_KEY: Final[str] = "g5_data_architecture_v1"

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
    # --- Reference SCD2 (1 -> 1) ---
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

# Pre-G1 26-table tokens that may still linger in historical checkpoints or catalog
# logs; these are stripped from checkpoints and normalized in catalog history tables.
RETIRED_PRE_G1_KEYS: Final[dict[str, str]] = {
    "equity_daily": "eq_bar_daily",
    "equity_daily_basic": "eq_valuation_daily",
    "equity_moneyflow": "eq_moneyflow_daily",
    "equity_cyq_perf": "eq_chip_distribution_daily",
    "equity_financial_raw": "fin_statement_vintages",
    "equity_financial_ttm": "fin_metric_vintages",
    "equity_earnings_events": "fin_earnings_events",
    "smart_limit_list": "eq_limit_hit_daily",
    "smart_top_list_inst": "eq_dragon_tiger_seat_daily",
    "smart_industry_flow": "idx_sector_moneyflow_daily",
    "smart_pledge_margin": "eq_margin_daily",
    "smart_share_float": "corp_share_unlock_events",
    "smart_repurchase": "corp_repurchase_events",
    "smart_holder_number": "corp_holder_count_events",
    "smart_holder_trade": "corp_insider_trade_events",
    "etf_daily": "etf_bar_daily",
    "etf_dividend": "etf_dividend_events",
    "index_daily": "idx_bar_daily",
    "index_weights": "idx_constituent_weight_monthly",
    "index_valuation": "idx_valuation_daily",
    "index_futures_basis": "fut_index_basis_daily",
    "macro_us_fred": "macro_us_indicator_vintages",
    "macro_cn_macro": "macro_cn_indicator_vintages",
    "macro_fx_commodity": "fx_bar_daily",
    "ref_dividend": "corp_dividend_events",
    "ref_industry_member": "ref_industry_intervals",
}


@dataclass(frozen=True, slots=True)
class WorkstationMigrationHooks:
    """
    Composition-root callbacks for migrating ``workstation.sqlite`` to v7.

    ``ditto_application`` does not import ``ditto_apps`` (enforced by ``tach.toml``).
    The CLI / composition root injects these hooks so the 8-stage state machine
    can upgrade ``workstation.sqlite`` on a staging copy and record the completion
    maintenance marker after inline verification succeeds.
    """

    migrate_to_v7: Callable[[Path], int]
    record_marker: Callable[[Path, str], None]


@dataclass(frozen=True, slots=True)
class StagedPartition:
    """Metadata for one staged 34-table Parquet partition."""

    dataset_key: str
    source_dataset_key: str
    partition_key: str
    staged_path: Path
    relative_path: str
    row_count: int
    checksum_sha256: str
    max_business_date: date | None


@dataclass(frozen=True, slots=True)
class DataArchitectureDatasetSummary:
    """Per-target-dataset accounting in the migration report."""

    dataset_key: str
    source_dataset_key: str
    partitions_migrated: tuple[str, ...]
    rows_written: int
    checksums: dict[str, str]

    def to_dict(self) -> dict[str, Any]:
        """Serialize dataset summary into a JSON-compatible dictionary."""
        return {
            "dataset_key": self.dataset_key,
            "source_dataset_key": self.source_dataset_key,
            "partitions_migrated": list(self.partitions_migrated),
            "rows_written": self.rows_written,
            "checksums": dict(self.checksums),
        }


@dataclass(frozen=True, slots=True)
class SQLiteUpgradeSummary:
    """Before/after version & table count summary for one SQLite database."""

    db_name: str
    present: bool
    version_before: int | None
    version_after: int | None
    table_count_after: int | None
    backup_path: str | None = None
    backup_sha256: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serialize SQLite upgrade summary to a JSON-compatible dict."""
        return {
            "db_name": self.db_name,
            "present": self.present,
            "version_before": self.version_before,
            "version_after": self.version_after,
            "table_count_after": self.table_count_after,
            "backup_path": self.backup_path,
            "backup_sha256": self.backup_sha256,
        }


@dataclass(frozen=True, slots=True)
class DataArchitectureMigrationReport:
    """Structured receipt emitted by ``ditto ops migrate-data-architecture``."""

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
        """Serialize migration report into a JSON-compatible dictionary."""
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
            "datasets": [entry.to_dict() for entry in self.datasets],
            "sqlite_upgrades": [entry.to_dict() for entry in self.sqlite_upgrades],
            "reference_enrichment": dict(self.reference_enrichment),
            "catalog_rows_updated": dict(self.catalog_rows_updated),
            "checkpoint_updated": self.checkpoint_updated,
            "stale_locks_removed": self.stale_locks_removed,
            "doctor_ok": self.doctor_ok,
            "doctor_errors": list(self.doctor_errors),
            "backup_dir": self.backup_dir,
            "duration_ms": self.duration_ms,
        }
