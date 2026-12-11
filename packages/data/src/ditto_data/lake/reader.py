"""Read-only Tier 1 Parquet partition reader."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Final

import polars as pl

from ditto_data.lake.layout import get_lake_dataset_spec, validate_lake_root
from ditto_data.lake.schemas import empty_lake_frame

__all__ = ["LakePartitionReader"]

_YEAR_PARTITION_LEN: Final[int] = 4


class LakePartitionReader:
    """Reads single or year-partitioned Zstd Parquet files from ``data/lake/``."""

    def __init__(self, lake_root: Path) -> None:
        self._lake_root = validate_lake_root(lake_root)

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
            empty = empty_lake_frame(dataset_key)
            return empty.select(list(columns)) if columns is not None else empty
        if columns is not None:
            return pl.read_parquet(path, columns=list(columns))
        return pl.read_parquet(path)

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
            empty = empty_lake_frame(dataset_key)
            return empty.select(list(columns)) if columns is not None else empty
        frames = [
            self.read_partition(dataset_key, key, columns=columns) for key in keys
        ]
        non_empty = [frame for frame in frames if frame.height > 0]
        if not non_empty:
            return frames[0]
        return non_empty[0] if len(non_empty) == 1 else pl.concat(non_empty)
