"""
Offline atomic, idempotent, rollback-safe Lake v2 schema migrator (local-217).

Migrates a Data Lake v2 five-domain state root from the legacy 26-table layout
to the canonical 27-table ``<domain>_<entity>_<grain>`` layout with full column
normalization, ``smart_pledge_margin`` split (``eq_margin_daily`` +
``corp_equity_pledge_weekly``), yearly ``mkt_fx_commodity_bars_daily``
partitioning, ``LakeFieldContract`` Parquet footer metadata stamping, single-TX
``lake_catalog.sqlite`` rewrite, and inline ``DataLakeDoctor`` verification.

Zero network calls. Enforces exclusive ``.server.lock`` / ``.writer.lock``
checks and automatic journal-driven rollback on any Stage 3/4 failure.
"""

from __future__ import annotations

import contextlib
import errno
import fcntl
import hashlib
import os
import shutil
import sqlite3
import time
from collections.abc import Callable, Generator
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, Final, Literal

import orjson
import polars as pl
from ditto_kernel.exceptions import DataError
from ditto_kernel.reference import MarketRegion, ReferenceAssetClass
from ditto_platform.foundation.db.sqlite_migrator import run_sqlite_migrations

from ditto_data.catalog.lake_catalog_store import (
    LakeCatalogStore,
    lake_catalog_migrations,
)
from ditto_data.ingestion.doctor import DataLakeDoctor
from ditto_data.ingestion.fetchers.cn_macro import (
    CN_BOND_CODE_TO_RATE_VENDOR_CODE,
    shape_cn_bond_yield_to_rate_daily,
    split_us_macro_and_rate_yields,
)
from ditto_data.lake.contracts import (
    build_parquet_lineage_metadata,
    validate_parquet_lineage_metadata,
)
from ditto_data.lake.corporate_events import enrich_event_lifecycle_columns
from ditto_data.lake.intervals import (
    build_margin_eligibility_intervals,
    build_security_status_intervals,
    project_and_seal_intervals,
)
from ditto_data.lake.layout import (
    LAKE_DATASET_SPECS,
    LAKE_PARQUET_COMPRESSION,
    LAKE_PARQUET_COMPRESSION_LEVEL,
    LAKE_PARQUET_ROW_GROUP_SIZE,
    get_lake_dataset_spec,
)
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.schemas import (
    empty_lake_frame,
    get_lake_schema,
    validate_and_align_frame,
)
from ditto_data.reference.store import InstrumentRegistrationSpec, ReferenceStore

__all__ = [
    "DEFAULT_MIN_FREE_BYTES",
    "LEGACY_TO_CANONICAL_DATASET",
    "LakeSchemaMigrationError",
    "LakeSchemaMigrationLockError",
    "LakeSchemaMigrationReport",
    "LakeSchemaMigrationSpaceError",
    "MigrationDatasetSummary",
    "dry_run_lake_schema_migration",
    "execute_lake_schema_migration",
]

DEFAULT_MIN_FREE_BYTES: Final[int] = 1024 * 1024 * 1024  # 1 GiB
_JOURNAL_FILENAME: Final[str] = "migrate_lake_schema_journal.json"
_STAGING_DIRNAME: Final[str] = ".migration_staging"
_BACKUP_DIRNAME: Final[str] = ".migration_backup"
_BOOTSTRAP_CHECKPOINT_FILENAME: Final[str] = "bootstrap_v2_checkpoint.json"
_HASH_CHUNK_BYTES: Final[int] = 1024 * 1024

type MigrationStatus = Literal["DRY_RUN", "NOOP_ALREADY_MIGRATED", "MIGRATED"]
type FaultInjector = Callable[[str], None]


class LakeSchemaMigrationError(DataError):
    """Base error for offline ``migrate-lake-schema`` failures."""


class LakeSchemaMigrationLockError(LakeSchemaMigrationError):
    """Raised fail-closed when server, writer, or backup locks are held."""


class LakeSchemaMigrationSpaceError(LakeSchemaMigrationError):
    """Raised fail-closed when free disk space is below the safety floor."""


@dataclass(frozen=True, slots=True)
class _LegacyDatasetDef:
    old_key: str
    relative_template: str
    partitioned_by_year: bool
    target_keys: tuple[str, ...]


_LEGACY_DATASETS: Final[tuple[_LegacyDatasetDef, ...]] = (
    _LegacyDatasetDef(
        "equity_daily",
        "equity/daily/{year}.parquet",
        True,
        ("eq_bar_daily", "ref_security_status_intervals"),
    ),
    _LegacyDatasetDef(
        "equity_daily_basic",
        "equity/daily_basic/{year}.parquet",
        True,
        ("eq_valuation_daily",),
    ),
    _LegacyDatasetDef(
        "equity_moneyflow",
        "equity/moneyflow/{year}.parquet",
        True,
        ("eq_moneyflow_daily",),
    ),
    _LegacyDatasetDef(
        "equity_cyq_perf",
        "equity/cyq_perf/{year}.parquet",
        True,
        ("eq_chip_distribution_daily",),
    ),
    _LegacyDatasetDef(
        "equity_financial_raw",
        "equity/financial_raw/{year}.parquet",
        True,
        ("fin_statement_vintages",),
    ),
    _LegacyDatasetDef(
        "equity_financial_ttm",
        "equity/financial_ttm.parquet",
        False,
        ("fin_metric_vintages",),
    ),
    _LegacyDatasetDef(
        "equity_earnings_events",
        "equity/earnings_events.parquet",
        False,
        ("fin_earnings_events",),
    ),
    _LegacyDatasetDef(
        "smart_limit_list",
        "smart_money_events/limit_list/{year}.parquet",
        True,
        ("eq_limit_hit_daily",),
    ),
    _LegacyDatasetDef(
        "smart_top_list_inst",
        "smart_money_events/top_list_inst/{year}.parquet",
        True,
        ("eq_dragon_tiger_seat_daily",),
    ),
    _LegacyDatasetDef(
        "smart_industry_flow",
        "smart_money_events/industry_flow/{year}.parquet",
        True,
        ("idx_sector_moneyflow_daily",),
    ),
    _LegacyDatasetDef(
        "smart_pledge_margin",
        "smart_money_events/pledge_margin/{year}.parquet",
        True,
        (
            "eq_margin_daily",
            "ref_margin_eligibility_intervals",
            "corp_equity_pledge_weekly",
        ),
    ),
    _LegacyDatasetDef(
        "smart_share_float",
        "smart_money_events/share_float.parquet",
        False,
        ("corp_share_unlock_events",),
    ),
    _LegacyDatasetDef(
        "smart_repurchase",
        "smart_money_events/repurchase.parquet",
        False,
        ("corp_repurchase_events",),
    ),
    _LegacyDatasetDef(
        "smart_holder_number",
        "smart_money_events/holder_number.parquet",
        False,
        ("corp_holder_count_events",),
    ),
    _LegacyDatasetDef(
        "smart_holder_trade",
        "smart_money_events/holder_trade.parquet",
        False,
        ("corp_insider_trade_events",),
    ),
    _LegacyDatasetDef(
        "etf_daily",
        "etf/daily/{year}.parquet",
        True,
        ("etf_bar_daily", "etf_nav_daily"),
    ),
    _LegacyDatasetDef(
        "etf_dividend", "etf/dividend.parquet", False, ("etf_dividend_events",)
    ),
    _LegacyDatasetDef(
        "index_daily",
        "index/daily/{year}.parquet",
        True,
        ("idx_bar_daily", "idx_global_bar_daily"),
    ),
    _LegacyDatasetDef(
        "index_weights",
        "index/weights/{year}.parquet",
        True,
        ("idx_constituent_weight_monthly",),
    ),
    _LegacyDatasetDef(
        "index_valuation",
        "index/valuation/{year}.parquet",
        True,
        ("idx_valuation_daily",),
    ),
    _LegacyDatasetDef(
        "index_futures_basis",
        "index/futures_basis.parquet",
        False,
        ("fut_index_basis_daily",),
    ),
    _LegacyDatasetDef(
        "macro_us_fred",
        "macro/us_fred.parquet",
        False,
        ("macro_us_indicator_vintages", "rate_us_yield_daily"),
    ),
    _LegacyDatasetDef(
        "macro_cn_macro",
        "macro/cn_macro.parquet",
        False,
        ("macro_cn_indicator_vintages", "rate_cn_yield_daily"),
    ),
    _LegacyDatasetDef(
        "macro_fx_commodity",
        "macro/fx_commodity.parquet",
        False,
        ("fx_bar_daily", "commodity_spot_bar_daily"),
    ),
    _LegacyDatasetDef(
        "ref_dividend", "reference/dividend.parquet", False, ("corp_dividend_events",)
    ),
    _LegacyDatasetDef(
        "ref_industry_member",
        "reference/industry_member.parquet",
        False,
        ("ref_industry_intervals",),
    ),
)

LEGACY_TO_CANONICAL_DATASET: Final[dict[str, tuple[str, ...]]] = {
    entry.old_key: entry.target_keys for entry in _LEGACY_DATASETS
}

_LEGACY_PARENT_DIRS_TO_PRUNE: Final[tuple[str, ...]] = (
    "equity",
    "smart_money_events",
    "index",
    "reference",
)

_EVENT_TARGET_KEYS: Final[frozenset[str]] = frozenset(
    {
        "fin_earnings_events",
        "etf_dividend_events",
        "corp_dividend_events",
        "corp_repurchase_events",
        "corp_share_unlock_events",
        "corp_insider_trade_events",
        "corp_holder_count_events",
    }
)

_COLUMN_RENAMES: Final[dict[str, dict[str, str]]] = {
    "eq_bar_daily": {},
    "eq_valuation_daily": {
        "dv_ratio": "dividend_yield",
        "dv_ttm": "dividend_yield_ttm",
        "total_mv": "total_market_cap",
        "circ_mv": "float_market_cap",
        "free_share": "free_float_shares",
        "turnover_rate_f": "free_float_turnover_rate",
    },
    "eq_moneyflow_daily": {},
    "eq_chip_distribution_daily": {
        "his_low": "hist_low_price",
        "his_high": "hist_high_price",
        "cost_5pct": "chip_cost_p05",
        "cost_15pct": "chip_cost_p15",
        "cost_50pct": "chip_cost_p50",
        "cost_85pct": "chip_cost_p85",
        "cost_95pct": "chip_cost_p95",
        "weight_avg": "weighted_avg_cost",
    },
    "fin_statement_vintages": {
        "end_date": "period_end_date",
        "f_ann_date": "first_ann_date",
        "comp_type": "company_type",
        "end_type": "period_type",
        "oper_cost": "operating_cost",
        "operate_profit": "operating_profit",
        "n_income": "net_profit_parent",
        "rd_exp": "rd_expense",
        "total_liab": "total_liabilities",
        "total_hldr_eqy_exc_min_int": "parent_equity",
        "n_cashflow_act": "operating_cash_flow",
    },
    "fin_metric_vintages": {
        "end_date": "period_end_date",
        "f_ann_date": "first_ann_date",
        "profit_dedt_ttm": "deducted_net_profit_ttm",
        "profit_dedt_q": "deducted_net_profit_q",
        "profit_dedt_yoy_q": "deducted_net_profit_yoy_q",
        "total_liab": "total_liabilities",
        "total_equity": "parent_equity",
        "ocfps": "ocf_per_share",
    },
    "fin_earnings_events": {
        "end_date": "period_end_date",
        "p_change_min": "net_profit_yoy_min",
        "p_change_max": "net_profit_yoy_max",
        "last_parent_net": "prior_year_net_profit_parent",
        "revenue": "total_revenue",
        "n_income": "net_profit_parent",
    },
    "eq_limit_hit_daily": {
        "pct_change": "change_rate",
        "limit_amount": "limit_turnover_amount",
        "fd_amount": "seal_order_amount",
        "first_time": "first_seal_time",
        "last_time": "last_seal_time",
        "up_stat": "limit_streak_stat",
    },
    "eq_dragon_tiger_seat_daily": {
        "exalter": "seat_name",
    },
    "idx_sector_moneyflow_daily": {
        "ts_code": "sector_code",
        "pct_change": "change_rate",
        "company_num": "constituent_count",
    },
    "corp_share_unlock_events": {
        "float_date": "unlock_date",
        "float_share": "unlock_shares",
        "float_ratio": "unlock_share_ratio",
    },
    "corp_repurchase_events": {
        "end_date": "cutoff_date",
        "exp_date": "expiration_date",
        "proc": "stage",
        "vol": "repurchased_shares",
        "high_limit": "max_price_limit",
        "low_limit": "min_price_limit",
    },
    "corp_holder_count_events": {
        "end_date": "record_date",
        "holder_num": "holder_count",
    },
    "corp_insider_trade_events": {
        "in_de": "trade_direction",
        "change_vol": "change_shares",
        "after_share": "post_trade_shares",
        "after_ratio": "post_trade_holding_ratio",
        "total_share": "total_shares",
        "cur_stage": "disclosure_stage",
    },
    "etf_bar_daily": {
        "fund_adj": "adj_factor",
    },
    "etf_nav_daily": {
        "fund_share": "fund_shares",
        "nav_available_date": "available_date",
    },
    "etf_dividend_events": {
        "div_proc": "stage",
        "earpay_date": "earnings_pay_date",
        "div_cash": "cash_div_per_unit",
        "ear_distr": "distributable_earnings",
        "ear_amount": "distributed_amount",
    },
    "idx_bar_daily": {"pct_change": "change_rate"},
    "idx_global_bar_daily": {"pct_change": "change_rate"},
    "idx_constituent_weight_monthly": {},
    "idx_valuation_daily": {
        "total_mv": "total_market_cap",
        "float_mv": "float_market_cap",
        "turnover_rate_f": "free_float_turnover_rate",
    },
    "fut_index_basis_daily": {},
    "macro_us_indicator_vintages": {"need_pit": "is_pit_revised"},
    "macro_cn_indicator_vintages": {"period_end": "period_end_date"},
    "fx_bar_daily": {"pct_change": "change_rate"},
    "commodity_spot_bar_daily": {"pct_change": "change_rate"},
    "corp_dividend_events": {
        "end_date": "period_end_date",
        "cash_div_tax": "cash_div_per_share_pretax",
        "stk_div": "stock_div_per_share",
        "stk_bo_rate": "bonus_share_ratio",
        "stk_co_rate": "transfer_share_ratio",
        "base_share": "base_shares",
        "div_proc": "stage",
    },
    "ref_industry_intervals": {},
}

_TRADE_DIRECTION_MAP: Final[dict[str, str]] = {
    "IN": "increase",
    "DE": "decrease",
    "INCREASE": "increase",
    "DECREASE": "decrease",
}


@dataclass(frozen=True, slots=True)
class MigrationDatasetSummary:
    """Per-target-dataset migration accounting."""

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
class LakeSchemaMigrationReport:
    """Structured receipt emitted by ``ditto ops migrate-lake-schema``."""

    status: MigrationStatus
    state_root: str
    lake_root: str
    free_bytes: int
    legacy_files_found: int
    canonical_files_written: int
    total_rows_source: int
    total_rows_target: int
    datasets: tuple[MigrationDatasetSummary, ...]
    catalog_rows_updated: dict[str, int]
    checkpoint_updated: bool
    doctor_ok: bool | None
    doctor_errors: tuple[str, ...]
    duration_ms: float

    def to_dict(self) -> dict[str, Any]:
        """Serialize migration report into a JSON-compatible dictionary."""
        return {
            "status": self.status,
            "state_root": self.state_root,
            "lake_root": self.lake_root,
            "free_bytes": self.free_bytes,
            "legacy_files_found": self.legacy_files_found,
            "canonical_files_written": self.canonical_files_written,
            "total_rows_source": self.total_rows_source,
            "total_rows_target": self.total_rows_target,
            "datasets": [entry.to_dict() for entry in self.datasets],
            "catalog_rows_updated": dict(self.catalog_rows_updated),
            "checkpoint_updated": self.checkpoint_updated,
            "doctor_ok": self.doctor_ok,
            "doctor_errors": list(self.doctor_errors),
            "duration_ms": self.duration_ms,
        }


@dataclass(frozen=True, slots=True)
class _StagedPartition:
    dataset_key: str
    source_dataset_key: str
    partition_key: str
    staged_path: Path
    target_path: Path
    row_count: int
    checksum_sha256: str
    max_business_date: date | None


@dataclass(frozen=True, slots=True)
class _StateDomainPaths:
    state_root: Path
    lake_dir: Path
    catalog_dir: Path
    catalog_db: Path
    reference_db: Path
    runtime_dir: Path


def _resolve_domain_paths(state_root: Path) -> _StateDomainPaths:
    root = state_root.expanduser().resolve()
    catalog_dir = root / "catalog"
    return _StateDomainPaths(
        state_root=root,
        lake_dir=root / "lake",
        catalog_dir=catalog_dir,
        catalog_db=catalog_dir / "lake_catalog.sqlite",
        reference_db=root / "reference" / "reference.sqlite",
        runtime_dir=root / "runtime",
    )


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(_HASH_CHUNK_BYTES):
            digest.update(chunk)
    return digest.hexdigest()


@contextlib.contextmanager
def _acquire_exclusive_locks(state_root: Path) -> Generator[None]:
    """Fail-closed non-blocking lock on ``.server.lock`` and ``.writer.lock``."""
    paths = _resolve_domain_paths(state_root)
    lock_paths = [
        paths.runtime_dir / ".server.lock",
        paths.lake_dir / ".writer.lock",
    ]
    opened: list[Any] = []
    try:
        for lock_path in lock_paths:
            lock_path.parent.mkdir(parents=True, exist_ok=True)
            fh = lock_path.open("a+", encoding="utf-8")
            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                fh.close()
                if exc.errno in (errno.EAGAIN, errno.EACCES, errno.EWOULDBLOCK):
                    msg = (
                        f"Active lock held on {lock_path}; stop the Ditto server "
                        "and any running ingestion/backup before running "
                        "migrate-lake-schema"
                    )
                    raise LakeSchemaMigrationLockError(msg) from exc
                raise
            opened.append(fh)
        yield
    finally:
        for fh in reversed(opened):
            with contextlib.suppress(OSError):
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            with contextlib.suppress(OSError):
                fh.close()


def _check_free_space(path: Path, min_free_bytes: int) -> int:
    probe = path
    while not probe.exists() and probe.parent != probe:
        probe = probe.parent
    free_bytes = shutil.disk_usage(probe).free
    if free_bytes < min_free_bytes:
        msg = (
            f"Insufficient free disk space at {probe}: "
            f"{free_bytes} bytes < required {min_free_bytes} bytes"
        )
        raise LakeSchemaMigrationSpaceError(msg)
    return free_bytes


_YEAR_PARTITION_LEN = 4

_CATALOG_SELECT_DISTINCT_SQL: dict[str, str] = {
    "lake_generation": "SELECT DISTINCT dataset_key FROM lake_generation",
    "dataset_watermark": "SELECT DISTINCT dataset_key FROM dataset_watermark",
    "ingestion_run": "SELECT DISTINCT dataset_key FROM ingestion_run",
    "dq_anomaly": "SELECT DISTINCT dataset_key FROM dq_anomaly",
    "historical_drift_log": "SELECT DISTINCT dataset_key FROM historical_drift_log",
    # Pre-G5A v1 plural table names (read-only detection during --dry-run)
    "lake_generations": "SELECT DISTINCT dataset_key FROM lake_generations",
    "dataset_watermarks": "SELECT DISTINCT dataset_key FROM dataset_watermarks",
    "ingestion_runs": "SELECT DISTINCT dataset_key FROM ingestion_runs",
    "dq_anomalies": "SELECT DISTINCT dataset_key FROM dq_anomalies",
}

_CATALOG_HISTORY_UPDATE_SQL: dict[str, str] = {
    "ingestion_run": ("UPDATE ingestion_run SET dataset_key = ? WHERE dataset_key = ?"),
    "dq_anomaly": ("UPDATE dq_anomaly SET dataset_key = ? WHERE dataset_key = ?"),
    "historical_drift_log": (
        "UPDATE historical_drift_log SET dataset_key = ? WHERE dataset_key = ?"
    ),
}


def _discover_legacy_partitions(
    lake_root: Path,
) -> list[tuple[_LegacyDatasetDef, str, Path]]:
    found: list[tuple[_LegacyDatasetDef, str, Path]] = []
    for entry in _LEGACY_DATASETS:
        if entry.partitioned_by_year:
            ds_dir = (lake_root / entry.relative_template.format(year="0000")).parent
            if not ds_dir.is_dir():
                continue
            for file_path in sorted(ds_dir.glob("*.parquet")):
                stem = file_path.stem
                if len(stem) == _YEAR_PARTITION_LEN and stem.isdigit():
                    found.append((entry, stem, file_path))
        else:
            file_path = lake_root / entry.relative_template
            if file_path.is_file():
                found.append((entry, "all", file_path))
    return found


def _catalog_has_legacy_keys(catalog_db: Path) -> bool:
    if not catalog_db.is_file():
        return False
    legacy_keys = set(LEGACY_TO_CANONICAL_DATASET)
    conn = sqlite3.connect(catalog_db, timeout=30.0)
    try:
        for table, select_sql in _CATALOG_SELECT_DISTINCT_SQL.items():
            cur = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name=?",
                (table,),
            )
            if cur.fetchone() is None:
                continue
            rows = conn.execute(select_sql).fetchall()
            if any(str(row[0]) in legacy_keys for row in rows):
                return True
        return False
    finally:
        conn.close()


def _checkpoint_has_legacy_keys(checkpoint_path: Path) -> bool:
    if not checkpoint_path.is_file():
        return False
    try:
        payload = orjson.loads(checkpoint_path.read_bytes())
    except orjson.JSONDecodeError:
        return False
    completed = payload.get("completed_partitions")
    if not isinstance(completed, list):
        return False
    legacy_keys = set(LEGACY_TO_CANONICAL_DATASET)
    for token in completed:
        if isinstance(token, str):
            ds = token.split(":", 1)[0]
            if ds in legacy_keys:
                return True
    return False


def _canonical_files_valid(lake_root: Path) -> tuple[bool, int]:
    """Return ``(all_valid, count)`` for any already-present canonical files."""
    checked = 0
    for dataset_key, spec in LAKE_DATASET_SPECS.items():
        if spec.partitioned_by_year:
            ds_dir = spec.dataset_dir(lake_root)
            if not ds_dir.is_dir():
                continue
            files = sorted(
                p
                for p in ds_dir.glob("*.parquet")
                if len(p.stem) == _YEAR_PARTITION_LEN and p.stem.isdigit()
            )
        else:
            p = spec.partition_path(lake_root, "all")
            files = [p] if p.is_file() else []
        expected_schema = get_lake_schema(dataset_key)
        for path in files:
            checked += 1
            actual_schema = pl.read_parquet_schema(path)
            if dict(actual_schema) != dict(expected_schema):
                return False, checked
            raw_meta = pl.read_parquet_metadata(path)
            if validate_parquet_lineage_metadata(dataset_key, raw_meta):
                return False, checked
    return True, checked


def _check_incomplete_prior_migration(backup_root: Path, journal_path: Path) -> None:
    """Fail closed if a prior crashed migration left an in-progress journal/backup."""
    if journal_path.is_file():
        try:
            journal = orjson.loads(journal_path.read_bytes())
        except orjson.JSONDecodeError as exc:
            msg = f"Unreadable migration journal at {journal_path}: {exc}"
            raise LakeSchemaMigrationError(msg) from exc
        if isinstance(journal, dict) and journal.get("status") == "in_progress":
            msg = (
                "Incomplete prior Lake schema migration detected "
                f"(journal={journal_path}, backup={backup_root}). "
                "Inspect and recover from .migration_backup before retrying."
            )
            raise LakeSchemaMigrationError(msg)
    for sub in ("parquet", "catalog"):
        sub_dir = backup_root / sub
        if sub_dir.is_dir() and any(sub_dir.rglob("*")):
            msg = (
                f"Existing migration backup files found under {sub_dir}. "
                "Refusing to overwrite or delete backup data."
            )
            raise LakeSchemaMigrationError(msg)


def _is_already_migrated(
    state_root: Path,
    lake_root: Path,
    legacy_files: list[tuple[_LegacyDatasetDef, str, Path]],
) -> bool:
    if legacy_files:
        return False
    paths = _resolve_domain_paths(state_root)
    if _catalog_has_legacy_keys(paths.catalog_db):
        return False
    if _checkpoint_has_legacy_keys(paths.catalog_dir / _BOOTSTRAP_CHECKPOINT_FILENAME):
        return False
    all_valid, _ = _canonical_files_valid(lake_root)
    return all_valid


def _extract_max_business_date(dataset_key: str, frame: pl.DataFrame) -> date | None:
    if frame.is_empty():
        return None
    date_col = get_lake_dataset_spec(dataset_key).date_column
    if date_col not in frame.columns:
        return None
    non_null = frame.get_column(date_col).drop_nulls()
    if non_null.len() == 0:
        return None
    val = non_null.max()
    if isinstance(val, datetime):
        return val.date()
    if isinstance(val, date):
        return val
    return None


def _cast_float_to_int64(col_name: str) -> pl.Expr:
    """Fail-closed conversion of legacy float count columns to ``Int64``."""
    return (
        pl.col(col_name)
        .cast(pl.Float64, strict=True)
        .round(0)
        .cast(pl.Int64, strict=True)
        .alias(col_name)
    )


_WEEKEND_WEEKDAY = 5


def _next_open_day(day: date, ref_store: ReferenceStore) -> date:
    try:
        return ref_store.first_trading_day_strictly_after(day, exchange="SSE")
    except LookupError:
        cur = date.fromordinal(day.toordinal() + 1)
        while cur.weekday() >= _WEEKEND_WEEKDAY:
            cur = date.fromordinal(cur.toordinal() + 1)
        return cur


def _attach_available_date(
    frame: pl.DataFrame,
    date_col: str,
    ref_store: ReferenceStore,
    *,
    target_col: str = "available_date",
) -> pl.DataFrame:
    if frame.is_empty():
        return frame.with_columns(pl.lit(None, dtype=pl.Date).alias(target_col))
    if target_col in frame.columns and frame.get_column(target_col).null_count() == 0:
        return frame.with_columns(pl.col(target_col).cast(pl.Date))
    anchor_series = frame.get_column(date_col).cast(pl.Date)
    unique_days = [
        d for d in anchor_series.drop_nulls().unique().to_list() if isinstance(d, date)
    ]
    day_map = {d: _next_open_day(d, ref_store) for d in unique_days}
    derived = pl.Series(
        "_derived_avail",
        [
            day_map.get(d) if isinstance(d, date) else None
            for d in anchor_series.to_list()
        ],
        dtype=pl.Date,
    )
    if target_col in frame.columns:
        return frame.with_columns(
            pl.coalesce(pl.col(target_col).cast(pl.Date), derived).alias(target_col)
        )
    return frame.with_columns(derived.alias(target_col))


def _resolve_or_register_codes(
    ref_store: ReferenceStore,
    codes: list[str],
    *,
    asset_class: ReferenceAssetClass,
    exchange: str,
    market_region: MarketRegion = "CN",
    currency: str = "CNY",
) -> dict[str, int]:
    resolved: dict[str, int] = {}
    missing: list[InstrumentRegistrationSpec] = []
    for raw_code in dict.fromkeys(c.strip().upper() for c in codes if c and c.strip()):
        existing = ref_store.resolve_instrument_id(raw_code)
        if existing is not None:
            resolved[raw_code] = existing
        else:
            missing.append(
                InstrumentRegistrationSpec(
                    asset_class=asset_class,
                    vendor_code=raw_code,
                    exchange=exchange,
                    ticker=raw_code.split(".", 1)[0],
                    name=raw_code,
                    market_region=market_region,
                    currency=currency,
                )
            )
    if missing:
        resolved.update(ref_store.register_instruments(missing))
    return resolved


def _map_code_to_id_column(
    frame: pl.DataFrame,
    code_col: str,
    id_map: dict[str, int],
    *,
    target_col: str = "instrument_id",
) -> pl.DataFrame:
    if not id_map:
        return frame.head(0).with_columns(
            pl.lit(None, dtype=pl.Int64).alias(target_col)
        )
    return frame.with_columns(
        pl.col(code_col)
        .cast(pl.String)
        .str.strip_chars()
        .str.to_uppercase()
        .replace_strict(id_map, default=None, return_dtype=pl.Int64)
        .alias(target_col)
    ).filter(pl.col(target_col).is_not_null())


def _transform_index_linked_frame(
    target_key: str,
    frame: pl.DataFrame,
    ref_store: ReferenceStore,
) -> pl.DataFrame:
    if target_key == "idx_constituent_weight_monthly":
        if "index_instrument_id" not in frame.columns and "index_code" in frame.columns:
            codes = [
                str(c) for c in frame["index_code"].drop_nulls().unique().to_list()
            ]
            id_map = _resolve_or_register_codes(
                ref_store, codes, asset_class="index", exchange="INDEX"
            )
            frame = _map_code_to_id_column(
                frame, "index_code", id_map, target_col="index_instrument_id"
            )
        return _attach_available_date(frame, "obs_date", ref_store)
    if target_key == "idx_valuation_daily":
        if "instrument_id" not in frame.columns and "index_code" in frame.columns:
            codes = [
                str(c) for c in frame["index_code"].drop_nulls().unique().to_list()
            ]
            id_map = _resolve_or_register_codes(
                ref_store, codes, asset_class="index", exchange="INDEX"
            )
            frame = _map_code_to_id_column(frame, "index_code", id_map)
        return _attach_available_date(frame, "trade_date", ref_store)
    if target_key == "fut_index_basis_daily":
        if "instrument_id" not in frame.columns:
            code_col = "product" if "product" in frame.columns else "ts_code"
            codes = [str(c) for c in frame[code_col].drop_nulls().unique().to_list()]
            id_map = _resolve_or_register_codes(
                ref_store, codes, asset_class="futures", exchange="CFFEX"
            )
            frame = _map_code_to_id_column(frame, code_col, id_map)
        return frame
    return frame


def _apply_simple_target_fixups(
    target_key: str,
    frame: pl.DataFrame,
    ref_store: ReferenceStore,
) -> pl.DataFrame:
    if target_key == "corp_holder_count_events" and "holder_count" in frame.columns:
        return frame.with_columns(_cast_float_to_int64("holder_count"))
    if target_key == "corp_insider_trade_events" and "trade_direction" in frame.columns:
        return frame.with_columns(
            pl.col("trade_direction")
            .cast(pl.String)
            .str.strip_chars()
            .str.to_uppercase()
            .replace_strict(_TRADE_DIRECTION_MAP, default=None)
            .alias("trade_direction")
        )
    if target_key == "idx_sector_moneyflow_daily":
        if "constituent_count" in frame.columns:
            frame = frame.with_columns(_cast_float_to_int64("constituent_count"))
        if "taxonomy" not in frame.columns:
            frame = frame.with_columns(pl.lit("ths", dtype=pl.String).alias("taxonomy"))
        return frame
    if target_key == "fin_statement_vintages":
        anchor = "first_ann_date" if "first_ann_date" in frame.columns else "ann_date"
        return _attach_available_date(frame, anchor, ref_store)
    if target_key == "ref_industry_intervals":
        if "taxonomy" not in frame.columns:
            frame = frame.with_columns(
                pl.lit("sw_pit", dtype=pl.String).alias("taxonomy")
            )
        return project_and_seal_intervals(
            frame,
            group_columns=("taxonomy", "instrument_id"),
            payload_columns=("l1_code", "l2_code", "l3_code"),
        )
    return _transform_index_linked_frame(target_key, frame, ref_store)


def _transform_simple_frame(
    target_key: str,
    raw: pl.DataFrame,
    ref_store: ReferenceStore,
) -> pl.DataFrame:
    rename_map = {
        old: new
        for old, new in _COLUMN_RENAMES.get(target_key, {}).items()
        if old in raw.columns and new not in raw.columns
    }
    frame = raw.rename(rename_map) if rename_map else raw
    frame = _apply_simple_target_fixups(target_key, frame, ref_store)
    if target_key in _EVENT_TARGET_KEYS:
        frame = enrich_event_lifecycle_columns(
            target_key, frame, reference_store=ref_store
        )
    return validate_and_align_frame(target_key, frame)


def _split_pledge_margin_frame(
    raw: pl.DataFrame,
    ref_store: ReferenceStore,
) -> tuple[pl.DataFrame, pl.DataFrame, pl.DataFrame]:
    """Split ``smart_pledge_margin`` into margin, eligibility, and pledge frames."""
    if raw.is_empty():
        return (
            empty_lake_frame("eq_margin_daily"),
            pl.DataFrame(),
            empty_lake_frame("corp_equity_pledge_weekly"),
        )
    if "record_type" not in raw.columns:
        msg = "smart_pledge_margin missing required 'record_type' discriminator column"
        raise LakeSchemaMigrationError(msg)

    rt = pl.col("record_type").cast(pl.String).str.strip_chars().str.to_lowercase()
    known_types = ("margin", "margin_eligible", "pledge")
    unknown_df = raw.filter(
        ~rt.is_in(list(known_types)) | pl.col("record_type").is_null()
    )
    if unknown_df.height > 0:
        samples = sorted({str(v) for v in unknown_df["record_type"].head(5).to_list()})
        msg = f"smart_pledge_margin contains unknown record_type values: {samples}"
        raise LakeSchemaMigrationError(msg)

    pledge_raw = raw.filter(rt == "pledge")
    margin_raw = raw.filter(rt == "margin")
    eligible_raw = raw.filter(rt == "margin_eligible")
    if pledge_raw.height + margin_raw.height + eligible_raw.height != raw.height:
        msg = "smart_pledge_margin split row conservation check failed"
        raise LakeSchemaMigrationError(msg)

    pledge_aligned = (
        validate_and_align_frame(
            "corp_equity_pledge_weekly",
            _attach_available_date(
                pledge_raw.drop("record_type"), "trade_date", ref_store
            ),
        )
        if not pledge_raw.is_empty()
        else empty_lake_frame("corp_equity_pledge_weekly")
    )
    margin_aligned = (
        validate_and_align_frame(
            "eq_margin_daily",
            _attach_available_date(
                margin_raw.drop("record_type"), "trade_date", ref_store
            ),
        )
        if not margin_raw.is_empty()
        else empty_lake_frame("eq_margin_daily")
    )
    elig_rows = (
        eligible_raw.select(
            pl.col("instrument_id").cast(pl.Int64),
            pl.col("trade_date").cast(pl.Date),
            pl.lit(True, dtype=pl.Boolean).alias("is_margin_buy_eligible"),
            pl.lit(True, dtype=pl.Boolean).alias("is_short_sell_eligible"),
        )
        if not eligible_raw.is_empty()
        else pl.DataFrame()
    )
    return margin_aligned, elig_rows, pledge_aligned


def _split_etf_daily_frame(
    raw: pl.DataFrame,
    ref_store: ReferenceStore,
) -> tuple[pl.DataFrame, pl.DataFrame]:
    bar_renamed = raw.rename(
        {
            old: new
            for old, new in _COLUMN_RENAMES["etf_bar_daily"].items()
            if old in raw.columns and new not in raw.columns
        }
    )
    bar_df = validate_and_align_frame("etf_bar_daily", bar_renamed)
    if not any(
        c in raw.columns for c in ("unit_nav", "accum_nav", "fund_share", "fund_shares")
    ):
        return bar_df, empty_lake_frame("etf_nav_daily")
    nav_renamed = raw.rename(
        {
            old: new
            for old, new in _COLUMN_RENAMES["etf_nav_daily"].items()
            if old in raw.columns and new not in raw.columns
        }
    )
    nav_with_avail = _attach_available_date(nav_renamed, "trade_date", ref_store)
    nav_with_avail = _attach_available_date(
        nav_with_avail, "trade_date", ref_store, target_col="share_available_date"
    )
    nav_df = validate_and_align_frame("etf_nav_daily", nav_with_avail)
    return bar_df, nav_df


def _split_index_daily_frame(
    raw: pl.DataFrame,
    ref_store: ReferenceStore,
) -> tuple[pl.DataFrame, pl.DataFrame]:
    renamed = raw.rename(
        {
            old: new
            for old, new in _COLUMN_RENAMES["idx_bar_daily"].items()
            if old in raw.columns and new not in raw.columns
        }
    )
    is_global = (
        pl.col("market").cast(pl.String).str.to_uppercase() != "CN"
        if "market" in renamed.columns
        else pl.lit(False)
    )
    cn_raw = renamed.filter(~is_global)
    gl_raw = renamed.filter(is_global)
    cn_df = empty_lake_frame("idx_bar_daily")
    if not cn_raw.is_empty():
        if "instrument_id" not in cn_raw.columns and "index_code" in cn_raw.columns:
            codes = [
                str(c) for c in cn_raw["index_code"].drop_nulls().unique().to_list()
            ]
            id_map = _resolve_or_register_codes(
                ref_store, codes, asset_class="index", exchange="INDEX"
            )
            cn_raw = _map_code_to_id_column(cn_raw, "index_code", id_map)
        cn_df = validate_and_align_frame("idx_bar_daily", cn_raw)
    gl_df = empty_lake_frame("idx_global_bar_daily")
    if not gl_raw.is_empty():
        if "instrument_id" not in gl_raw.columns and "index_code" in gl_raw.columns:
            codes = [
                str(c) for c in gl_raw["index_code"].drop_nulls().unique().to_list()
            ]
            id_map = _resolve_or_register_codes(
                ref_store,
                codes,
                asset_class="index",
                exchange="GLOBAL",
                market_region="GLOBAL",
                currency="USD",
            )
            gl_raw = _map_code_to_id_column(gl_raw, "index_code", id_map)
        gl_df = validate_and_align_frame(
            "idx_global_bar_daily",
            _attach_available_date(gl_raw, "trade_date", ref_store),
        )
    return cn_df, gl_df


def _split_cn_macro_frame(
    raw: pl.DataFrame,
    ref_store: ReferenceStore,
) -> tuple[pl.DataFrame, pl.DataFrame]:
    bond_codes = list(CN_BOND_CODE_TO_RATE_VENDOR_CODE)
    is_bond = pl.col("indicator_code").cast(pl.String).is_in(bond_codes)
    bond_raw = raw.filter(is_bond)
    macro_raw = raw.filter(~is_bond)
    rate_df = (
        validate_and_align_frame(
            "rate_cn_yield_daily",
            shape_cn_bond_yield_to_rate_daily(bond_raw, reference_store=ref_store),
        )
        if not bond_raw.is_empty()
        else empty_lake_frame("rate_cn_yield_daily")
    )
    macro_df = empty_lake_frame("macro_cn_indicator_vintages")
    if not macro_raw.is_empty():
        renamed = macro_raw.rename(
            {
                old: new
                for old, new in _COLUMN_RENAMES["macro_cn_indicator_vintages"].items()
                if old in macro_raw.columns and new not in macro_raw.columns
            }
        )
        macro_df = validate_and_align_frame(
            "macro_cn_indicator_vintages",
            _attach_available_date(renamed, "obs_date", ref_store),
        )
    return macro_df, rate_df


def _split_fx_commodity_frame(
    raw: pl.DataFrame,
    ref_store: ReferenceStore,
) -> tuple[pl.DataFrame, pl.DataFrame]:
    renamed = raw.rename(
        {
            old: new
            for old, new in _COLUMN_RENAMES["fx_bar_daily"].items()
            if old in raw.columns and new not in raw.columns
        }
    )
    cat_expr = (
        pl.col("category").cast(pl.String).str.to_lowercase()
        if "category" in renamed.columns
        else pl.lit("fx")
    )
    fx_raw = renamed.filter(cat_expr != "commodity")
    cmd_raw = renamed.filter(cat_expr == "commodity")
    fx_df = empty_lake_frame("fx_bar_daily")
    if not fx_raw.is_empty():
        if "instrument_id" not in fx_raw.columns and "symbol" in fx_raw.columns:
            syms = [str(c) for c in fx_raw["symbol"].drop_nulls().unique().to_list()]
            id_map = _resolve_or_register_codes(
                ref_store,
                syms,
                asset_class="fx",
                exchange="FXCM",
                market_region="GLOBAL",
                currency="USD",
            )
            fx_raw = _map_code_to_id_column(fx_raw, "symbol", id_map)
        fx_df = validate_and_align_frame(
            "fx_bar_daily", _attach_available_date(fx_raw, "trade_date", ref_store)
        )
    cmd_df = empty_lake_frame("commodity_spot_bar_daily")
    if not cmd_raw.is_empty():
        if "instrument_id" not in cmd_raw.columns and "symbol" in cmd_raw.columns:
            syms = [str(c) for c in cmd_raw["symbol"].drop_nulls().unique().to_list()]
            id_map = _resolve_or_register_codes(
                ref_store,
                syms,
                asset_class="commodity",
                exchange="FXCM",
                market_region="GLOBAL",
                currency="USD",
            )
            cmd_raw = _map_code_to_id_column(cmd_raw, "symbol", id_map)
        cmd_df = validate_and_align_frame(
            "commodity_spot_bar_daily",
            _attach_available_date(cmd_raw, "trade_date", ref_store),
        )
    return fx_df, cmd_df


def _write_staged_parquet(
    dataset_key: str,
    source_dataset_key: str,
    partition_key: str,
    frame: pl.DataFrame,
    *,
    staging_root: Path,
    lake_root: Path,
) -> _StagedPartition:
    spec = get_lake_dataset_spec(dataset_key)
    target_path = spec.partition_path(lake_root, partition_key)
    rel_path = target_path.relative_to(lake_root)
    staged_path = staging_root / rel_path
    staged_path.parent.mkdir(parents=True, exist_ok=True)
    metadata = build_parquet_lineage_metadata(dataset_key)
    frame.write_parquet(
        staged_path,
        compression=LAKE_PARQUET_COMPRESSION,
        compression_level=LAKE_PARQUET_COMPRESSION_LEVEL,
        statistics=True,
        row_group_size=LAKE_PARQUET_ROW_GROUP_SIZE,
        metadata=metadata,
    )
    checksum = _sha256_file(staged_path)
    return _StagedPartition(
        dataset_key=dataset_key,
        source_dataset_key=source_dataset_key,
        partition_key=partition_key,
        staged_path=staged_path,
        target_path=target_path,
        row_count=frame.height,
        checksum_sha256=checksum,
        max_business_date=_extract_max_business_date(dataset_key, frame),
    )


def _stage_yearly_split(
    target_key: str,
    source_key: str,
    frame: pl.DataFrame,
    *,
    staging_root: Path,
    lake_root: Path,
) -> list[_StagedPartition]:
    if frame.is_empty():
        return []
    with_year = frame.with_columns(pl.col("trade_date").dt.year().alias("_mig_year"))
    years = sorted(
        int(y) for y in with_year["_mig_year"].drop_nulls().unique().to_list()
    )
    out: list[_StagedPartition] = []
    for year in years:
        sub = with_year.filter(pl.col("_mig_year") == year).drop("_mig_year")
        out.append(
            _write_staged_parquet(
                target_key,
                source_key,
                str(year),
                sub,
                staging_root=staging_root,
                lake_root=lake_root,
            )
        )
    return out


@dataclass(frozen=True, slots=True)
class _StageContext:
    ref_store: ReferenceStore
    staging_root: Path
    lake_root: Path
    acc_status_rows: list[pl.DataFrame]
    acc_margin_elig_rows: list[pl.DataFrame]


def _emit_staged(
    out: list[_StagedPartition],
    *,
    ctx: _StageContext,
    dataset_key: str,
    source_key: str,
    part_key: str,
    frame: pl.DataFrame,
) -> None:
    if not frame.is_empty():
        out.append(
            _write_staged_parquet(
                dataset_key,
                source_key,
                part_key,
                frame,
                staging_root=ctx.staging_root,
                lake_root=ctx.lake_root,
            )
        )


def _stage_macro_composite(
    entry: _LegacyDatasetDef,
    raw: pl.DataFrame,
    ctx: _StageContext,
) -> list[_StagedPartition]:
    out: list[_StagedPartition] = []
    if entry.old_key == "macro_us_fred":
        macro_df, rate_df = split_us_macro_and_rate_yields(
            raw, reference_store=ctx.ref_store
        )
        if not macro_df.is_empty():
            _emit_staged(
                out,
                ctx=ctx,
                dataset_key="macro_us_indicator_vintages",
                source_key=entry.old_key,
                part_key="all",
                frame=validate_and_align_frame("macro_us_indicator_vintages", macro_df),
            )
        if not rate_df.is_empty():
            _emit_staged(
                out,
                ctx=ctx,
                dataset_key="rate_us_yield_daily",
                source_key=entry.old_key,
                part_key="all",
                frame=validate_and_align_frame("rate_us_yield_daily", rate_df),
            )
    elif entry.old_key == "macro_cn_macro":
        macro_df, rate_df = _split_cn_macro_frame(raw, ctx.ref_store)
        _emit_staged(
            out,
            ctx=ctx,
            dataset_key="macro_cn_indicator_vintages",
            source_key=entry.old_key,
            part_key="all",
            frame=macro_df,
        )
        _emit_staged(
            out,
            ctx=ctx,
            dataset_key="rate_cn_yield_daily",
            source_key=entry.old_key,
            part_key="all",
            frame=rate_df,
        )
    elif entry.old_key == "macro_fx_commodity":
        fx_df, cmd_df = _split_fx_commodity_frame(raw, ctx.ref_store)
        out.extend(
            _stage_yearly_split(
                "fx_bar_daily",
                entry.old_key,
                fx_df,
                staging_root=ctx.staging_root,
                lake_root=ctx.lake_root,
            )
        )
        out.extend(
            _stage_yearly_split(
                "commodity_spot_bar_daily",
                entry.old_key,
                cmd_df,
                staging_root=ctx.staging_root,
                lake_root=ctx.lake_root,
            )
        )
    return out


def _stage_composite_entry(
    entry: _LegacyDatasetDef,
    part_key: str,
    raw: pl.DataFrame,
    ctx: _StageContext,
) -> list[_StagedPartition]:
    if entry.old_key in {"macro_us_fred", "macro_cn_macro", "macro_fx_commodity"}:
        return _stage_macro_composite(entry, raw, ctx)
    out: list[_StagedPartition] = []
    if entry.old_key == "equity_daily":
        bar_df = _transform_simple_frame("eq_bar_daily", raw, ctx.ref_store)
        _emit_staged(
            out,
            ctx=ctx,
            dataset_key="eq_bar_daily",
            source_key=entry.old_key,
            part_key=part_key,
            frame=bar_df,
        )
        if {"instrument_id", "trade_date", "is_st"}.issubset(raw.columns):
            ctx.acc_status_rows.append(
                raw.select("instrument_id", "trade_date", "is_st")
            )
    elif entry.old_key == "smart_pledge_margin":
        margin_df, elig_rows, pledge_df = _split_pledge_margin_frame(raw, ctx.ref_store)
        _emit_staged(
            out,
            ctx=ctx,
            dataset_key="eq_margin_daily",
            source_key=entry.old_key,
            part_key=part_key,
            frame=margin_df,
        )
        _emit_staged(
            out,
            ctx=ctx,
            dataset_key="corp_equity_pledge_weekly",
            source_key=entry.old_key,
            part_key=part_key,
            frame=pledge_df,
        )
        if not elig_rows.is_empty():
            ctx.acc_margin_elig_rows.append(elig_rows)
    elif entry.old_key == "etf_daily":
        bar_df, nav_df = _split_etf_daily_frame(raw, ctx.ref_store)
        _emit_staged(
            out,
            ctx=ctx,
            dataset_key="etf_bar_daily",
            source_key=entry.old_key,
            part_key=part_key,
            frame=bar_df,
        )
        _emit_staged(
            out,
            ctx=ctx,
            dataset_key="etf_nav_daily",
            source_key=entry.old_key,
            part_key=part_key,
            frame=nav_df,
        )
    elif entry.old_key == "index_daily":
        cn_df, gl_df = _split_index_daily_frame(raw, ctx.ref_store)
        _emit_staged(
            out,
            ctx=ctx,
            dataset_key="idx_bar_daily",
            source_key=entry.old_key,
            part_key=part_key,
            frame=cn_df,
        )
        _emit_staged(
            out,
            ctx=ctx,
            dataset_key="idx_global_bar_daily",
            source_key=entry.old_key,
            part_key=part_key,
            frame=gl_df,
        )
    return out


_COMPOSITE_LEGACY_KEYS: Final[frozenset[str]] = frozenset(
    {
        "equity_daily",
        "smart_pledge_margin",
        "etf_daily",
        "index_daily",
        "macro_us_fred",
        "macro_cn_macro",
        "macro_fx_commodity",
    }
)


def _stage_all_transforms(
    legacy_files: list[tuple[_LegacyDatasetDef, str, Path]],
    *,
    ref_store: ReferenceStore,
    staging_root: Path,
    lake_root: Path,
) -> tuple[list[_StagedPartition], int, int]:
    staged: list[_StagedPartition] = []
    total_source_rows = 0
    total_target_rows = 0
    acc_status_rows: list[pl.DataFrame] = []
    acc_margin_elig_rows: list[pl.DataFrame] = []
    stage_ctx = _StageContext(
        ref_store=ref_store,
        staging_root=staging_root,
        lake_root=lake_root,
        acc_status_rows=acc_status_rows,
        acc_margin_elig_rows=acc_margin_elig_rows,
    )

    for entry, part_key, src_path in legacy_files:
        raw = pl.read_parquet(src_path)
        total_source_rows += raw.height

        if entry.old_key in _COMPOSITE_LEGACY_KEYS:
            emitted = _stage_composite_entry(entry, part_key, raw, stage_ctx)
            staged.extend(emitted)
            total_target_rows += sum(sp.row_count for sp in emitted)
        else:
            target_key = entry.target_keys[0]
            aligned = _transform_simple_frame(target_key, raw, ref_store)
            if aligned.height != raw.height:
                msg = (
                    f"{entry.old_key} -> {target_key} row count mismatch: "
                    f"source={raw.height}, target={aligned.height}"
                )
                raise LakeSchemaMigrationError(msg)
            sp = _write_staged_parquet(
                target_key,
                entry.old_key,
                part_key,
                aligned,
                staging_root=staging_root,
                lake_root=lake_root,
            )
            staged.append(sp)
            total_target_rows += sp.row_count

    if acc_status_rows:
        status_intervals = validate_and_align_frame(
            "ref_security_status_intervals",
            build_security_status_intervals(
                pl.concat(acc_status_rows, how="vertical"),
                reference_store=ref_store,
            ),
        )
        if not status_intervals.is_empty():
            sp = _write_staged_parquet(
                "ref_security_status_intervals",
                "equity_daily",
                "all",
                status_intervals,
                staging_root=staging_root,
                lake_root=lake_root,
            )
            staged.append(sp)
            total_target_rows += sp.row_count

    if acc_margin_elig_rows:
        elig_intervals = validate_and_align_frame(
            "ref_margin_eligibility_intervals",
            build_margin_eligibility_intervals(
                pl.concat(acc_margin_elig_rows, how="vertical"),
                reference_store=ref_store,
            ),
        )
        if not elig_intervals.is_empty():
            sp = _write_staged_parquet(
                "ref_margin_eligibility_intervals",
                "smart_pledge_margin",
                "all",
                elig_intervals,
                staging_root=staging_root,
                lake_root=lake_root,
            )
            staged.append(sp)
            total_target_rows += sp.row_count

    return staged, total_source_rows, total_target_rows


def _copy_sqlite_bundle(db_path: Path, backup_dir: Path) -> list[str]:
    """Capture a self-contained SQLite snapshot via online ``Connection.backup``."""
    copied: list[str] = []
    if not db_path.is_file():
        return copied
    backup_dir.mkdir(parents=True, exist_ok=True)
    dst_path = backup_dir / db_path.name
    src_conn = sqlite3.connect(db_path, timeout=30.0)
    dst_conn = sqlite3.connect(dst_path, timeout=30.0)
    try:
        src_conn.backup(dst_conn)
    finally:
        dst_conn.close()
        src_conn.close()
    copied.append(db_path.name)
    return copied


def _restore_sqlite_bundle(db_path: Path, backup_dir: Path) -> None:
    if not backup_dir.is_dir():
        return
    for suffix in ("-wal", "-shm"):
        sidecar = Path(f"{db_path}{suffix}")
        if sidecar.exists():
            sidecar.unlink()
    backup_db = backup_dir / db_path.name
    if backup_db.is_file():
        tmp_restore = db_path.with_suffix(".sqlite.restore")
        shutil.copy2(backup_db, tmp_restore)
        tmp_restore.replace(db_path)


def _update_catalog_history_and_generations(
    conn: sqlite3.Connection,
    simple_map: dict[str, str],
    staged_by_ds: dict[str, list[_StagedPartition]],
    now_iso: str,
    counts: dict[str, int],
) -> dict[str, int]:
    """Rewrite history tables and insert authoritative migrated generations."""
    primary_map = {
        old: targets[0] for old, targets in LEGACY_TO_CANONICAL_DATASET.items()
    }
    for table, update_sql in _CATALOG_HISTORY_UPDATE_SQL.items():
        for old_key, new_key in primary_map.items():
            cur = conn.execute(update_sql, (new_key, old_key))
            counts[table] += max(0, cur.rowcount)

    for old_key, new_key in simple_map.items():
        cur = conn.execute(
            "UPDATE lake_generation SET dataset_key = ? WHERE dataset_key = ?",
            (new_key, old_key),
        )
        counts["lake_generation"] += max(0, cur.rowcount)
    # Remove composite legacy generation rows; fresh authoritative generation
    # rows are inserted below for each actually staged split target.
    for comp_key in _COMPOSITE_LEGACY_KEYS:
        cur = conn.execute(
            "DELETE FROM lake_generation WHERE dataset_key = ?",
            (comp_key,),
        )
        counts["lake_generation"] += max(0, cur.rowcount)
    for yearly_ds in ("fx_bar_daily", "commodity_spot_bar_daily"):
        conn.execute(
            "DELETE FROM lake_generation "
            "WHERE dataset_key = ? AND partition_key = 'all'",
            (yearly_ds,),
        )

    latest_gen_by_ds: dict[str, int] = {}
    for ds_key, parts in staged_by_ds.items():
        for sp in parts:
            cur = conn.execute(
                """
                INSERT INTO lake_generation (
                    dataset_key, partition_key, row_count, checksum_sha256,
                    source, committed_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    ds_key,
                    sp.partition_key,
                    sp.row_count,
                    sp.checksum_sha256,
                    "migrate_lake_schema",
                    now_iso,
                ),
            )
            if cur.lastrowid is not None:
                latest_gen_by_ds[ds_key] = int(cur.lastrowid)
            counts["lake_generation"] += 1
    return latest_gen_by_ds


def _migrate_catalog_watermarks(
    conn: sqlite3.Connection,
    staged_by_ds: dict[str, list[_StagedPartition]],
    latest_gen_by_ds: dict[str, int],
    now_iso: str,
) -> int:
    """Rewrite ``dataset_watermark`` rows including the pledge/margin split."""
    existing_wm_rows = conn.execute("SELECT * FROM dataset_watermark").fetchall()
    existing_wm_by_key = {str(r["dataset_key"]): dict(r) for r in existing_wm_rows}
    updated = 0

    for old_key, targets in LEGACY_TO_CANONICAL_DATASET.items():
        old_wm = existing_wm_by_key.get(old_key)
        if old_wm is not None:
            conn.execute(
                "DELETE FROM dataset_watermark WHERE dataset_key = ?",
                (old_key,),
            )
        requires_staged = len(targets) > 1 or old_key == "macro_fx_commodity"
        for target_key in targets:
            parts = staged_by_ds.get(target_key, [])
            if requires_staged and not parts:
                continue
            if old_wm is None and not parts:
                continue
            spec = get_lake_dataset_spec(target_key)
            part_rows = sum(p.row_count for p in parts)
            part_dates = [
                p.max_business_date for p in parts if p.max_business_date is not None
            ]
            fallback_biz = (
                old_wm["latest_business_date"] if old_wm is not None else None
            )
            biz_date = max(part_dates).isoformat() if part_dates else fallback_biz
            fallback_rows = int(old_wm["row_count"]) if old_wm is not None else 0
            row_count = part_rows if parts else fallback_rows
            fallback_gen = (
                int(old_wm["lake_generation_id"]) if old_wm is not None else 0
            )
            gen_id = latest_gen_by_ds.get(target_key, fallback_gen)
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
                    target_key,
                    spec.wave,
                    biz_date,
                    row_count,
                    gen_id,
                    str(old_wm["status"]) if old_wm is not None else "ready",
                    str(old_wm["source"]) if old_wm is not None else "tushare",
                    old_wm["degraded_reason"] if old_wm is not None else None,
                    int(old_wm["optional_skip"]) if old_wm is not None else 0,
                    now_iso,
                ),
            )
            updated += 1
    return updated


def _rewrite_catalog_sqlite(
    catalog_db: Path,
    staged: list[_StagedPartition],
    *,
    fault_injector: FaultInjector | None = None,
) -> dict[str, int]:
    """Rewrite all 5 dataset-keyed tables in ``lake_catalog.sqlite`` in one TX."""
    counts: dict[str, int] = {
        "lake_generation": 0,
        "dataset_watermark": 0,
        "ingestion_run": 0,
        "dq_anomaly": 0,
        "historical_drift_log": 0,
    }
    if not catalog_db.is_file():
        return counts

    simple_map: dict[str, str] = {
        old: targets[0]
        for old, targets in LEGACY_TO_CANONICAL_DATASET.items()
        if len(targets) == 1
    }
    now_iso = datetime.now(UTC).isoformat()

    staged_by_ds: dict[str, list[_StagedPartition]] = {}
    for sp in staged:
        staged_by_ds.setdefault(sp.dataset_key, []).append(sp)

    conn = sqlite3.connect(catalog_db, timeout=30.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    try:
        # Ensure pre-G5A v1 lake_catalog.sqlite is migrated to v2 singular tables
        # before rewriting dataset_key rows (backup already taken in Stage 2).
        run_sqlite_migrations(conn, lake_catalog_migrations())
        conn.execute("BEGIN IMMEDIATE")
        try:
            latest_gen_by_ds = _update_catalog_history_and_generations(
                conn, simple_map, staged_by_ds, now_iso, counts
            )
            counts["dataset_watermark"] = _migrate_catalog_watermarks(
                conn, staged_by_ds, latest_gen_by_ds, now_iso
            )
            if fault_injector is not None:
                fault_injector("before_sqlite_commit")
            conn.execute("COMMIT")
        except Exception:
            with contextlib.suppress(sqlite3.Error):
                conn.execute("ROLLBACK")
            raise
    finally:
        conn.close()
    return counts


def _translate_checkpoint_token(
    token: str,
    staged_parts_by_ds: dict[str, set[str]],
) -> tuple[bool, list[str]]:
    parts = token.split(":", 1)
    ds = parts[0]
    rest = parts[1] if len(parts) > 1 else ""
    mapped = LEGACY_TO_CANONICAL_DATASET.get(ds)
    if mapped is None:
        return False, [token]
    if ds == "macro_fx_commodity":
        out_fx: list[str] = []
        for new_ds in ("fx_bar_daily", "commodity_spot_bar_daily"):
            years = sorted(staged_parts_by_ds.get(new_ds, set()))
            out_fx.extend(f"{new_ds}:{yr}" for yr in years)
        return True, out_fx
    if len(mapped) > 1:
        part_key = rest.split(":", 1)[0] if rest else ""
        out: list[str] = []
        for new_ds in mapped:
            ds_parts = staged_parts_by_ds.get(new_ds, set())
            if part_key and part_key in ds_parts:
                out.append(f"{new_ds}:{rest}")
            elif (
                "all" in ds_parts
                and not get_lake_dataset_spec(new_ds).partitioned_by_year
            ):
                out.append(f"{new_ds}:all")
            elif not part_key and ds_parts:
                out.append(new_ds)
        return True, out
    new_ds = mapped[0]
    return True, [f"{new_ds}:{rest}" if rest else new_ds]


def _rewrite_bootstrap_checkpoint(
    checkpoint_path: Path,
    staged: list[_StagedPartition],
) -> bool:
    if not checkpoint_path.is_file():
        return False
    payload = orjson.loads(checkpoint_path.read_bytes())
    completed = payload.get("completed_partitions")
    if not isinstance(completed, list):
        return False
    staged_parts_by_ds: dict[str, set[str]] = {}
    for sp in staged:
        staged_parts_by_ds.setdefault(sp.dataset_key, set()).add(sp.partition_key)
    changed = False
    translated: list[str] = []
    for token in completed:
        if not isinstance(token, str):
            continue
        token_changed, emitted = _translate_checkpoint_token(token, staged_parts_by_ds)
        changed = changed or token_changed
        translated.extend(emitted)
    if not changed:
        return False
    payload["completed_partitions"] = sorted(dict.fromkeys(translated))
    payload["updated_at"] = datetime.now(UTC).isoformat()
    tmp_path = checkpoint_path.with_suffix(".json.tmp")
    tmp_path.write_bytes(orjson.dumps(payload, option=orjson.OPT_INDENT_2))
    tmp_path.replace(checkpoint_path)
    return True


def _write_journal(journal_path: Path, payload: dict[str, Any]) -> None:
    journal_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = journal_path.with_suffix(".json.tmp")
    tmp_path.write_bytes(orjson.dumps(payload, option=orjson.OPT_INDENT_2))
    tmp_path.replace(journal_path)


@dataclass(frozen=True, slots=True)
class _Stage3RollbackContext:
    lake_root: Path
    backup_root: Path
    staging_root: Path
    catalog_db: Path
    reference_db: Path
    reference_db_existed: bool
    checkpoint_path: Path
    journal_path: Path


def _restore_reference_db(
    reference_db: Path, backup_dir: Path, *, existed_before: bool
) -> None:
    if existed_before:
        _restore_sqlite_bundle(reference_db, backup_dir)
        return
    for suffix in ("", "-wal", "-shm"):
        p = Path(f"{reference_db}{suffix}")
        if p.exists():
            with contextlib.suppress(OSError):
                p.unlink()


def _rollback_stage3(
    ctx: _Stage3RollbackContext,
    *,
    moved_sources: list[tuple[str, str]],
    moved_targets: list[str],
    error_detail: str,
) -> None:
    """Restore backed-up legacy Parquet files, SQLite catalog, and checkpoint."""
    for rel_target in reversed(moved_targets):
        dst = ctx.lake_root / rel_target
        if dst.is_file():
            with contextlib.suppress(OSError):
                dst.unlink()

    for orig_rel, backup_rel in reversed(moved_sources):
        src_bak = ctx.backup_root / backup_rel
        orig_path = ctx.lake_root / orig_rel
        if src_bak.is_file():
            orig_path.parent.mkdir(parents=True, exist_ok=True)
            src_bak.replace(orig_path)

    _restore_sqlite_bundle(ctx.catalog_db, ctx.backup_root / "catalog")
    _restore_reference_db(
        ctx.reference_db,
        ctx.backup_root / "reference",
        existed_before=ctx.reference_db_existed,
    )
    ckpt_bak = ctx.backup_root / "catalog" / _BOOTSTRAP_CHECKPOINT_FILENAME
    if ckpt_bak.is_file():
        ctx.checkpoint_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ckpt_bak, ctx.checkpoint_path)

    if ctx.staging_root.exists():
        shutil.rmtree(ctx.staging_root, ignore_errors=True)
    if ctx.backup_root.exists():
        shutil.rmtree(ctx.backup_root, ignore_errors=True)

    _write_journal(
        ctx.journal_path,
        {
            "status": "rolled_back",
            "rolled_back_at": datetime.now(UTC).isoformat(),
            "error": error_detail,
            "restored_legacy_files": len(moved_sources),
            "removed_canonical_files": len(moved_targets),
        },
    )


def _prune_empty_legacy_dirs(lake_root: Path) -> None:
    for top in _LEGACY_PARENT_DIRS_TO_PRUNE:
        root_dir = lake_root / top
        if not root_dir.is_dir():
            continue
        for cur, _dirs, _files in os.walk(root_dir, topdown=False):
            cur_path = Path(cur)
            with contextlib.suppress(OSError):
                if not any(cur_path.iterdir()):
                    cur_path.rmdir()
    # Also prune legacy leaf subdirs inside shared parents (etf/daily, etc.)
    for rel_leaf in ("etf/daily",):
        leaf_path = lake_root / rel_leaf
        if leaf_path.is_dir():
            with contextlib.suppress(OSError):
                if not any(leaf_path.iterdir()):
                    leaf_path.rmdir()


def _summarize_staged(
    staged: list[_StagedPartition],
) -> tuple[MigrationDatasetSummary, ...]:
    grouped: dict[str, list[_StagedPartition]] = {}
    for sp in staged:
        grouped.setdefault(sp.dataset_key, []).append(sp)
    summaries: list[MigrationDatasetSummary] = []
    for ds_key in sorted(grouped):
        parts = sorted(grouped[ds_key], key=lambda item: item.partition_key)
        summaries.append(
            MigrationDatasetSummary(
                dataset_key=ds_key,
                source_dataset_key=parts[0].source_dataset_key,
                partitions_migrated=tuple(p.partition_key for p in parts),
                rows_written=sum(p.row_count for p in parts),
                checksums={p.partition_key: p.checksum_sha256 for p in parts},
            )
        )
    return tuple(summaries)


def _build_noop_report(
    *,
    resolved_root: Path,
    lake_root: Path,
    free_bytes: int,
    doctor_ok: bool | None,
    started: float,
) -> LakeSchemaMigrationReport:
    return LakeSchemaMigrationReport(
        status="NOOP_ALREADY_MIGRATED",
        state_root=str(resolved_root),
        lake_root=str(lake_root),
        free_bytes=free_bytes,
        legacy_files_found=0,
        canonical_files_written=0,
        total_rows_source=0,
        total_rows_target=0,
        datasets=(),
        catalog_rows_updated={},
        checkpoint_updated=False,
        doctor_ok=doctor_ok,
        doctor_errors=(),
        duration_ms=round((time.perf_counter() - started) * 1000.0, 2),
    )


def dry_run_lake_schema_migration(
    state_root: Path,
    *,
    min_free_bytes: int = DEFAULT_MIN_FREE_BYTES,
) -> LakeSchemaMigrationReport:
    """Inspect legacy Lake v2 files and check locks/space without mutating disk."""
    started = time.perf_counter()
    resolved_root = state_root.expanduser().resolve()
    paths = _resolve_domain_paths(resolved_root)
    lake_root = paths.lake_dir

    with _acquire_exclusive_locks(resolved_root):
        _check_incomplete_prior_migration(
            lake_root / _BACKUP_DIRNAME, paths.runtime_dir / _JOURNAL_FILENAME
        )
        free_bytes = _check_free_space(resolved_root, min_free_bytes)
        legacy_files = _discover_legacy_partitions(lake_root)
        if _is_already_migrated(resolved_root, lake_root, legacy_files):
            return _build_noop_report(
                resolved_root=resolved_root,
                lake_root=lake_root,
                free_bytes=free_bytes,
                doctor_ok=None,
                started=started,
            )

        total_rows = 0
        grouped: dict[str, list[tuple[str, str, int]]] = {}
        for entry, part_key, src_path in legacy_files:
            row_count = pl.scan_parquet(src_path).select(pl.len()).collect().item()
            total_rows += int(row_count)
            for target_key in entry.target_keys:
                grouped.setdefault(target_key, []).append(
                    (entry.old_key, part_key, int(row_count))
                )
        summaries = tuple(
            MigrationDatasetSummary(
                dataset_key=ds_key,
                source_dataset_key=items[0][0],
                partitions_migrated=tuple(sorted(p for _, p, _ in items)),
                rows_written=sum(cnt for _, _, cnt in items),
                checksums={},
            )
            for ds_key, items in sorted(grouped.items())
        )
        return LakeSchemaMigrationReport(
            status="DRY_RUN",
            state_root=str(resolved_root),
            lake_root=str(lake_root),
            free_bytes=free_bytes,
            legacy_files_found=len(legacy_files),
            canonical_files_written=0,
            total_rows_source=total_rows,
            total_rows_target=total_rows,
            datasets=summaries,
            catalog_rows_updated={},
            checkpoint_updated=_checkpoint_has_legacy_keys(
                paths.catalog_dir / _BOOTSTRAP_CHECKPOINT_FILENAME
            ),
            doctor_ok=None,
            doctor_errors=(),
            duration_ms=round((time.perf_counter() - started) * 1000.0, 2),
        )


def _run_inline_doctor(
    resolved_root: Path, lake_root: Path
) -> tuple[bool, tuple[str, ...]]:
    """Run ``DataLakeDoctor`` inline and raise if any Parquet errors exist."""
    doctor_report = DataLakeDoctor(
        lake_reader=LakePartitionReader(lake_root),
        catalog_store=LakeCatalogStore(resolved_root),
        reference_store=ReferenceStore(resolved_root),
    ).run()
    if not doctor_report.ok or doctor_report.parquet_errors:
        msg = (
            "Inline DataLakeDoctor verification failed after migration: "
            f"errors={list(doctor_report.parquet_errors)}"
        )
        raise LakeSchemaMigrationError(msg)
    return doctor_report.ok, doctor_report.parquet_errors


def _maybe_inject_fault(fault_injector: FaultInjector | None, stage: str) -> None:
    if fault_injector is not None:
        fault_injector(stage)


def _execute_stage3_and_verify(
    *,
    resolved_root: Path,
    ctx: _Stage3RollbackContext,
    legacy_files: list[tuple[_LegacyDatasetDef, str, Path]],
    staged: list[_StagedPartition],
    fault_injector: FaultInjector | None,
) -> tuple[dict[str, int], bool, bool, tuple[str, ...]]:
    """Run Stage 3 atomic swap/catalog TX + Stage 4 Doctor with full rollback."""
    moved_sources: list[tuple[str, str]] = []
    moved_targets: list[str] = []
    try:
        catalog_backup_dir = ctx.backup_root / "catalog"
        _copy_sqlite_bundle(ctx.catalog_db, catalog_backup_dir)
        if ctx.checkpoint_path.is_file():
            catalog_backup_dir.mkdir(parents=True, exist_ok=True)
            shutil.copy2(
                ctx.checkpoint_path, catalog_backup_dir / _BOOTSTRAP_CHECKPOINT_FILENAME
            )

        _write_journal(
            ctx.journal_path,
            {
                "status": "in_progress",
                "started_at": datetime.now(UTC).isoformat(),
                "state_root": str(resolved_root),
                "lake_root": str(ctx.lake_root),
                "legacy_files": [
                    str(src.relative_to(ctx.lake_root)) for _, _, src in legacy_files
                ],
                "target_files": [
                    str(sp.target_path.relative_to(ctx.lake_root)) for sp in staged
                ],
            },
        )

        for _, _, src_path in legacy_files:
            rel_src = str(src_path.relative_to(ctx.lake_root))
            rel_bak = f"parquet/{rel_src}"
            bak_path = ctx.backup_root / rel_bak
            bak_path.parent.mkdir(parents=True, exist_ok=True)
            src_path.replace(bak_path)
            moved_sources.append((rel_src, rel_bak))

        _maybe_inject_fault(fault_injector, "after_backup")

        for sp in staged:
            sp.target_path.parent.mkdir(parents=True, exist_ok=True)
            sp.staged_path.replace(sp.target_path)
            moved_targets.append(str(sp.target_path.relative_to(ctx.lake_root)))

        _maybe_inject_fault(fault_injector, "after_swap")

        catalog_counts = _rewrite_catalog_sqlite(
            ctx.catalog_db,
            staged,
            fault_injector=fault_injector,
        )
        _maybe_inject_fault(fault_injector, "after_sqlite_commit")

        checkpoint_updated = _rewrite_bootstrap_checkpoint(ctx.checkpoint_path, staged)
        _maybe_inject_fault(fault_injector, "before_doctor")

        doctor_ok, doctor_errors = _run_inline_doctor(resolved_root, ctx.lake_root)
        return catalog_counts, checkpoint_updated, doctor_ok, doctor_errors
    except Exception as exc:
        _rollback_stage3(
            ctx,
            moved_sources=moved_sources,
            moved_targets=moved_targets,
            error_detail=f"{type(exc).__name__}: {exc}",
        )
        if isinstance(exc, LakeSchemaMigrationError):
            raise
        msg = f"Lake schema migration failed and rolled back cleanly: {exc}"
        raise LakeSchemaMigrationError(msg) from exc


def execute_lake_schema_migration(
    state_root: Path,
    *,
    min_free_bytes: int = DEFAULT_MIN_FREE_BYTES,
    fault_injector: FaultInjector | None = None,
) -> LakeSchemaMigrationReport:
    """Execute the 4-stage offline atomic Lake v2 schema migration."""
    started = time.perf_counter()
    resolved_root = state_root.expanduser().resolve()
    paths = _resolve_domain_paths(resolved_root)
    lake_root = paths.lake_dir
    ctx = _Stage3RollbackContext(
        lake_root=lake_root,
        backup_root=lake_root / _BACKUP_DIRNAME,
        staging_root=lake_root / _STAGING_DIRNAME,
        catalog_db=paths.catalog_db,
        reference_db=paths.reference_db,
        reference_db_existed=paths.reference_db.is_file(),
        checkpoint_path=paths.catalog_dir / _BOOTSTRAP_CHECKPOINT_FILENAME,
        journal_path=paths.runtime_dir / _JOURNAL_FILENAME,
    )

    with _acquire_exclusive_locks(resolved_root):
        _check_incomplete_prior_migration(ctx.backup_root, ctx.journal_path)
        free_bytes = _check_free_space(resolved_root, min_free_bytes)
        legacy_files = _discover_legacy_partitions(lake_root)
        if _is_already_migrated(resolved_root, lake_root, legacy_files):
            return _build_noop_report(
                resolved_root=resolved_root,
                lake_root=lake_root,
                free_bytes=free_bytes,
                doctor_ok=True,
                started=started,
            )

        if ctx.staging_root.exists():
            shutil.rmtree(ctx.staging_root)
        ctx.staging_root.mkdir(parents=True, exist_ok=True)
        ctx.backup_root.mkdir(parents=True, exist_ok=True)

        try:
            if ctx.reference_db_existed:
                _copy_sqlite_bundle(ctx.reference_db, ctx.backup_root / "reference")
            ref_store = ReferenceStore(resolved_root)
            staged, total_source_rows, total_target_rows = _stage_all_transforms(
                legacy_files,
                ref_store=ref_store,
                staging_root=ctx.staging_root,
                lake_root=lake_root,
            )
            existing_targets = [
                str(sp.target_path.relative_to(lake_root))
                for sp in staged
                if sp.target_path.exists()
            ]
            if existing_targets:
                msg = (
                    "Refusing to overwrite pre-existing canonical Parquet files: "
                    f"{existing_targets[:5]}"
                )
                raise LakeSchemaMigrationError(msg)
        except Exception:
            _restore_reference_db(
                ctx.reference_db,
                ctx.backup_root / "reference",
                existed_before=ctx.reference_db_existed,
            )
            shutil.rmtree(ctx.staging_root, ignore_errors=True)
            shutil.rmtree(ctx.backup_root, ignore_errors=True)
            raise

        (
            catalog_counts,
            checkpoint_updated,
            doctor_ok,
            doctor_errors,
        ) = _execute_stage3_and_verify(
            resolved_root=resolved_root,
            ctx=ctx,
            legacy_files=legacy_files,
            staged=staged,
            fault_injector=fault_injector,
        )

        _prune_empty_legacy_dirs(lake_root)
        shutil.rmtree(ctx.staging_root, ignore_errors=True)
        shutil.rmtree(ctx.backup_root, ignore_errors=True)
        _write_journal(
            ctx.journal_path,
            {
                "status": "completed",
                "completed_at": datetime.now(UTC).isoformat(),
                "legacy_files_migrated": len(legacy_files),
                "canonical_files_written": len(staged),
                "doctor_ok": True,
            },
        )

        return LakeSchemaMigrationReport(
            status="MIGRATED",
            state_root=str(resolved_root),
            lake_root=str(lake_root),
            free_bytes=free_bytes,
            legacy_files_found=len(legacy_files),
            canonical_files_written=len(staged),
            total_rows_source=total_source_rows,
            total_rows_target=total_target_rows,
            datasets=_summarize_staged(staged),
            catalog_rows_updated=catalog_counts,
            checkpoint_updated=checkpoint_updated,
            doctor_ok=doctor_ok,
            doctor_errors=doctor_errors,
            duration_ms=round((time.perf_counter() - started) * 1000.0, 2),
        )
