"""Physical identity and committed receipts shared by lake readers and writers."""

from __future__ import annotations

import hashlib
import os
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass, field
from functools import lru_cache
from io import BufferedReader
from pathlib import Path

import polars as pl
from ditto_kernel.lake_alignment import LakeAlignmentContractError

from ditto_data.catalog.lake_catalog_store import LakeGenerationRow
from ditto_data.lake.contracts import validate_parquet_lineage_metadata

# A local change detector only. A replay still needs the committed checksum.
type PartitionRevision = tuple[int, int, int, int, int]


def partition_sha256(source: Path | BufferedReader) -> str:
    """Hash a fresh file or the pinned input, leaving the latter ready to read."""
    if isinstance(source, Path):
        with source.open("rb") as stream:
            return partition_sha256(stream)
    source.seek(0)
    digest = hashlib.file_digest(source, "sha256").hexdigest()
    source.seek(0)
    return digest


def _revision(info: os.stat_result) -> PartitionRevision:
    return (
        info.st_dev,
        info.st_ino,
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
    )


def source_revision(source: BufferedReader) -> PartitionRevision:
    return _revision(os.fstat(source.fileno()))


def partition_revision(path: Path) -> PartitionRevision | None:
    try:
        return _revision(path.stat())
    except FileNotFoundError:
        return None


def _unlock_mismatch() -> LakeAlignmentContractError:
    return LakeAlignmentContractError(
        "解禁分区与已提交代际不一致。请核验目录并从已核实的原件恢复。",
        dataset="corp_share_unlock_events",
    )


def require_unlock_revision(path: Path, expected: PartitionRevision | None) -> None:
    if partition_revision(path) != expected:
        raise _unlock_mismatch()


@contextmanager
def open_partition(path: Path) -> Generator[BufferedReader | None]:
    try:
        source = path.open("rb")
    except FileNotFoundError:
        yield None
        return
    with source:
        yield source


def unverified_unlock_shares(source: BufferedReader) -> bool:
    try:
        metadata = pl.read_parquet_metadata(source)
    except pl.exceptions.ComputeError as error:
        raise _unlock_mismatch() from error
    source.seek(0)
    return bool(validate_parquet_lineage_metadata("corp_share_unlock_events", metadata))


@dataclass(frozen=True, slots=True)
class _PinnedPartition:
    path: Path
    revision: PartitionRevision
    # The caller owns and closes this handle, even on a cache hit. Only the
    # physical revision and receipt identify reusable proof.
    source: BufferedReader = field(compare=False, repr=False)


@lru_cache(maxsize=8)
def _matches_unlock_receipt(file: _PinnedPartition, checksum: str, rows: int) -> bool:
    if partition_sha256(file.source) != checksum:
        return False
    physical_rows = pl.scan_parquet(file.source).select(pl.len()).collect().item()
    file.source.seek(0)
    return physical_rows == rows and source_revision(file.source) == file.revision


def verify_unlock_source(
    path: Path, source: BufferedReader | None, entry: LakeGenerationRow | None
) -> None:
    """Check the same open file whose footer and rows the caller will consume."""
    if source is None:
        if entry is not None:
            raise _unlock_mismatch()
        require_unlock_revision(path, None)
        return
    revision = source_revision(source)
    if entry is None or not _matches_unlock_receipt(
        _PinnedPartition(path, revision, source), entry.checksum_sha256, entry.row_count
    ):
        raise _unlock_mismatch()
    require_unlock_revision(path, revision)


def verify_unlock_partition(path: Path, entry: LakeGenerationRow | None) -> None:
    with open_partition(path) as source:
        verify_unlock_source(path, source, entry)
