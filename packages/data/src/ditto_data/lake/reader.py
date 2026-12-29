"""Read-only Tier 1 Parquet partition reader."""

from __future__ import annotations

import hashlib
import os
from collections.abc import Mapping, Sequence
from contextlib import ExitStack
from copy import copy
from dataclasses import dataclass
from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import BinaryIO, Final

import polars as pl
from ditto_kernel.lake_alignment import LakeAlignmentContractError

from ditto_data.catalog.lake_catalog_store import LakeCatalogStore, LakeGenerationRow
from ditto_data.lake.contracts import validate_parquet_lineage_metadata
from ditto_data.lake.layout import (
    LAKE_DATASET_SPECS,
    get_lake_dataset_spec,
    validate_lake_root,
)
from ditto_data.lake.schemas import empty_lake_frame, get_lake_schema

__all__ = [
    "LakeFileInspection",
    "LakePartitionReader",
    "PartitionPhysicalStats",
    "PartitionRevision",
    "partition_sha256",
    "verify_unlock_partition",
]

_YEAR_PARTITION_LEN: Final[int] = 4

# A local change detector only. A replay still needs the committed checksum.
type PartitionRevision = tuple[int, int, int, int, int]


@dataclass(frozen=True, slots=True)
class PartitionPhysicalStats:
    """Physical metadata computed from one Parquet partition on disk."""

    partition_key: str
    row_count: int
    checksum_sha256: str
    max_business_date: date | None


@dataclass(frozen=True, slots=True)
class LakeFileInspection:
    """Result of physical Parquet schema and checksum verification."""

    checked_files: int
    schema_errors: tuple[str, ...]
    checksum_errors: tuple[str, ...]


def _unverified_unlock_shares(source: BinaryIO) -> bool:
    # Pin the same file for its footer and its values, even when a restore
    # replaces the pathname between planning a lazy scan and collecting it.
    metadata = pl.read_parquet_metadata(source)
    source.seek(0)
    return bool(validate_parquet_lineage_metadata("corp_share_unlock_events", metadata))


def partition_sha256(path: Path) -> str:
    """Stream one Parquet file for both write receipts and physical checks."""
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def _revision(info: os.stat_result) -> PartitionRevision:
    return (
        info.st_dev,
        info.st_ino,
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
    )


def _unlock_mismatch() -> LakeAlignmentContractError:
    return LakeAlignmentContractError(
        "解禁分区与已提交代际不一致。请核验目录并从已核实的原件恢复。",
        dataset="corp_share_unlock_events",
    )


@lru_cache(maxsize=8)
def _matches_unlock_receipt(
    path: Path, revision: PartitionRevision, checksum: str, rows: int
) -> bool:
    # A single multi-million-row file. Only reuse proof for the same physical
    # revision AND catalog receipt, never for a generation number alone.
    return (
        partition_sha256(path) == checksum
        and pl.scan_parquet(path).select(pl.len()).collect().item() == rows
        and _revision(path.stat()) == revision
    )


def verify_unlock_partition(
    path: Path, entry: LakeGenerationRow | None
) -> PartitionRevision | None:
    """Reject either half of a torn swap before reading or reusing a receipt."""
    try:
        revision = _revision(path.stat())
        if entry is None or not _matches_unlock_receipt(
            path, revision, entry.checksum_sha256, entry.row_count
        ):
            raise _unlock_mismatch()
        return revision
    except FileNotFoundError:
        if entry is None:
            return None
        raise _unlock_mismatch() from None


class LakePartitionReader:
    """Reads single or year-partitioned Zstd Parquet files from ``data/lake/``."""

    def __init__(self, lake_root: Path) -> None:
        self._lake_root = validate_lake_root(lake_root)
        self._catalog_store: LakeCatalogStore | None = None

    def for_catalog(self, catalog_store: LakeCatalogStore) -> LakePartitionReader:
        """Bind query reads without changing the physical reader used by diagnostics."""
        reader = copy(self)
        reader._catalog_store = catalog_store
        return reader

    def _check_unlock(self, path: Path, source: BinaryIO | None) -> None:
        if self._catalog_store is None:
            return
        entry = self._catalog_store.latest_partition_generation(
            "corp_share_unlock_events", "all"
        )
        revision = verify_unlock_partition(path, entry)
        if revision != (
            _revision(os.fstat(source.fileno())) if source is not None else None
        ):
            raise _unlock_mismatch()

    @property
    def lake_root(self) -> Path:
        """Return validated Tier 1 Parquet root directory."""
        return self._lake_root

    def list_partitions(self, dataset_key: str) -> tuple[str, ...]:
        """List available partition keys on disk sorted ascending."""
        spec = get_lake_dataset_spec(dataset_key)
        if not spec.partitioned_by_year:
            path = spec.partition_path(self._lake_root, "all")
            return ("all",) if path.is_file() else ()
        directory = spec.dataset_dir(self._lake_root)
        if not directory.is_dir():
            return ()
        keys = [
            item.stem
            for item in directory.iterdir()
            if item.is_file()
            and item.suffix == ".parquet"
            and item.stem.isdigit()
            and len(item.stem) == _YEAR_PARTITION_LEN
        ]
        return tuple(sorted(keys))

    def partition_revision(
        self, dataset_key: str, partition_key: str
    ) -> PartitionRevision | None:
        """Track in-place edits and replacements without reading Parquet contents."""
        path = get_lake_dataset_spec(dataset_key).partition_path(
            self._lake_root, partition_key
        )
        try:
            info = path.stat()
        except FileNotFoundError:
            return None
        return _revision(info)

    def read_partition(
        self,
        dataset_key: str,
        partition_key: str = "all",
        *,
        columns: Sequence[str] | None = None,
    ) -> pl.DataFrame:
        """Read one physical Parquet partition or return an empty typed frame."""
        spec = get_lake_dataset_spec(dataset_key)
        path = spec.partition_path(self._lake_root, partition_key)
        if not path.is_file():
            if dataset_key == "corp_share_unlock_events":
                self._check_unlock(path, None)
            empty = empty_lake_frame(dataset_key)
            return empty.select(list(columns)) if columns is not None else empty
        projection = list(columns) if columns is not None else None
        if dataset_key != "corp_share_unlock_events":
            return pl.read_parquet(path, columns=projection)
        with path.open("rb") as source:
            self._check_unlock(path, source)
            mask = _unverified_unlock_shares(source)
            frame = pl.read_parquet(source, columns=projection)
        if mask and "unlock_shares" in frame.columns:
            return frame.with_columns(
                pl.lit(None, dtype=pl.Float64).alias("unlock_shares")
            )
        return frame

    def read_dataset(
        self,
        dataset_key: str,
        *,
        partition_keys: Sequence[str] | None = None,
        columns: Sequence[str] | None = None,
    ) -> pl.DataFrame:
        """Read all (or selected) partitions of ``dataset_key``."""
        keys = (
            tuple(partition_keys)
            if partition_keys is not None
            else self.list_partitions(dataset_key)
        )
        if not keys:
            if dataset_key == "corp_share_unlock_events" and partition_keys is None:
                return self.read_partition(dataset_key, columns=columns)
            empty = empty_lake_frame(dataset_key)
            return empty.select(list(columns)) if columns is not None else empty
        frames = [
            self.read_partition(dataset_key, key, columns=columns) for key in keys
        ]
        non_empty = [frame for frame in frames if frame.height > 0]
        if not non_empty:
            return frames[0]
        return non_empty[0] if len(non_empty) == 1 else pl.concat(non_empty)

    def scan_dataset(
        self,
        dataset_key: str,
        *,
        partition_keys: Sequence[str] | None = None,
        columns: Sequence[str] | None = None,
    ) -> pl.LazyFrame:
        """
        Lazily scan Parquet partitions with projection and row-group predicate pushdown.

        Uses ``missing_columns="insert"`` and ``extra_columns="ignore"`` against the
        canonical lake schema so multi-year scans remain resilient across historical
        schema evolutions without reading unneeded columns from disk.
        """
        spec = get_lake_dataset_spec(dataset_key)
        keys = (
            tuple(partition_keys)
            if partition_keys is not None
            else self.list_partitions(dataset_key)
        )
        paths = [
            spec.partition_path(self._lake_root, key)
            for key in keys
            if spec.partition_path(self._lake_root, key).is_file()
        ]
        schema = get_lake_schema(dataset_key)
        if not paths:
            if dataset_key == "corp_share_unlock_events" and (
                partition_keys is None or keys
            ):
                self._check_unlock(spec.partition_path(self._lake_root, "all"), None)
            empty = empty_lake_frame(dataset_key)
            if columns is not None:
                valid = [col for col in columns if col in empty.columns]
                return empty.select(valid).lazy()
            return empty.lazy()
        with ExitStack() as stack:
            source: list[Path] | BinaryIO = paths
            mask = False
            if dataset_key == "corp_share_unlock_events":
                # Single-file dataset. Polars keeps the open file for deferred IO.
                source = stack.enter_context(paths[0].open("rb"))
                self._check_unlock(paths[0], source)
                mask = _unverified_unlock_shares(source)
            lf = pl.scan_parquet(
                source,
                schema=schema,
                missing_columns="insert",
                extra_columns="ignore",
                use_statistics=True,
                rechunk=False,
            )
        if mask:
            lf = lf.with_columns(pl.lit(None, dtype=pl.Float64).alias("unlock_shares"))
        if columns is not None:
            valid = [col for col in dict.fromkeys(columns) if col in schema]
            if valid:
                lf = lf.select(valid)
        return lf

    def scan_partition_metadata(
        self,
        dataset_key: str,
        partition_key: str,
    ) -> PartitionPhysicalStats:
        """Scan one Parquet partition for SHA-256, row count, and max business date."""
        spec = get_lake_dataset_spec(dataset_key)
        path = spec.partition_path(self._lake_root, partition_key)
        sha = partition_sha256(path)
        lf = pl.scan_parquet(path)
        schema = lf.collect_schema()
        row_count = int(lf.select(pl.len()).collect().item())
        max_bdate: date | None = None
        if row_count > 0 and spec.date_column in schema:
            raw_max = lf.select(pl.col(spec.date_column).max()).collect().item()
            if isinstance(raw_max, date):
                max_bdate = raw_max
        return PartitionPhysicalStats(
            partition_key=partition_key,
            row_count=row_count,
            checksum_sha256=sha,
            max_business_date=max_bdate,
        )

    def inspect_lake_files(
        self,
        expected_checksums_by_dataset: Mapping[str, Mapping[str, str]] | None = None,
    ) -> LakeFileInspection:
        """Inspect physical Parquet files for schema and committed checksum parity."""
        checked = 0
        schema_errors: list[str] = []
        checksum_errors: list[str] = []
        checksum_map = expected_checksums_by_dataset or {}

        for dataset_key, spec in LAKE_DATASET_SPECS.items():
            expected_schema = get_lake_schema(dataset_key)
            expected_cols = set(expected_schema)
            expected_hashes = checksum_map.get(dataset_key, {})
            for part_key in self.list_partitions(dataset_key):
                pq_path = spec.partition_path(self._lake_root, part_key)
                checked += 1
                try:
                    actual_schema = pl.read_parquet_schema(pq_path)
                    actual_cols = set(actual_schema)
                    raw_meta = pl.read_parquet_metadata(pq_path)
                except Exception as exc:
                    schema_errors.append(
                        f"{dataset_key}/{part_key}: unreadable ({exc})"
                    )
                    continue
                missing = sorted(expected_cols - actual_cols)
                if missing:
                    schema_errors.append(
                        f"{dataset_key}/{part_key}: missing columns {missing}"
                    )
                dtype_mismatches = [
                    f"{col}({actual_schema[col]}!={expected_dtype})"
                    for col, expected_dtype in expected_schema.items()
                    if col in actual_schema and actual_schema[col] != expected_dtype
                ]
                if dtype_mismatches:
                    schema_errors.append(
                        f"{dataset_key}/{part_key}: dtype mismatch {dtype_mismatches}"
                    )
                meta_errors = validate_parquet_lineage_metadata(dataset_key, raw_meta)
                if meta_errors:
                    schema_errors.append(f"{dataset_key}/{part_key}: {meta_errors[0]}")
                expected_sha = expected_hashes.get(part_key)
                if expected_sha and partition_sha256(pq_path) != expected_sha:
                    checksum_errors.append(
                        f"{dataset_key}/{part_key}: checksum mismatch vs generations"
                    )

        return LakeFileInspection(
            checked_files=checked,
            schema_errors=tuple(schema_errors),
            checksum_errors=tuple(checksum_errors),
        )
