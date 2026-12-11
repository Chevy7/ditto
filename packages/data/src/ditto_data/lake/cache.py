"""
Process-local Arrow/Polars read-through hot cache anchored on ``lake_generation_id``.

Historical year partitions stay resident in memory; when a new write increments
``lake_generation_id`` for one partition (typically the current year), only
that partition is re-read from Parquet.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass

import polars as pl

from ditto_data.lake.layout import get_lake_dataset_spec
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.schemas import empty_lake_frame
from ditto_data.state.control_store import StateControlStore

__all__ = [
    "CachedPartition",
    "LakeHotCache",
]


@dataclass(frozen=True, slots=True)
class CachedPartition:
    """In-memory snapshot of one Parquet partition bound to its committed generation."""

    partition_key: str
    generation_id: int
    frame: pl.DataFrame


class LakeHotCache:
    """Thread-safe generation-anchored hot cache over :class:`LakePartitionReader`."""

    def __init__(
        self,
        *,
        reader: LakePartitionReader,
        control_store: StateControlStore,
    ) -> None:
        self._reader = reader
        self._control_store = control_store
        self._lock = threading.RLock()
        self._partitions: dict[str, dict[str, CachedPartition]] = {}
        self._assembled: dict[
            str, tuple[tuple[tuple[str, int], ...], pl.DataFrame]
        ] = {}

    def _sync_cached_partitions(
        self,
        dataset_key: str,
        disk_partitions: tuple[str, ...],
        target_partitions: tuple[str, ...],
        latest_gens: dict[str, int],
    ) -> tuple[tuple[tuple[str, int], ...], list[pl.DataFrame]]:
        cached_map = self._partitions.setdefault(dataset_key, {})
        stale_keys = set(cached_map) - set(disk_partitions)
        for key in stale_keys:
            cached_map.pop(key, None)

        signature_items: list[tuple[str, int]] = []
        frames: list[pl.DataFrame] = []
        for part_key in target_partitions:
            expected_gen = latest_gens.get(part_key, 0)
            existing = cached_map.get(part_key)
            if existing is None or existing.generation_id != expected_gen:
                loaded = self._reader.read_partition(dataset_key, part_key)
                existing = CachedPartition(
                    partition_key=part_key,
                    generation_id=expected_gen,
                    frame=loaded,
                )
                cached_map[part_key] = existing
            signature_items.append((part_key, existing.generation_id))
            if existing.frame.height > 0:
                frames.append(existing.frame)
        return tuple(signature_items), frames

    def get_dataset(
        self,
        dataset_key: str,
        *,
        years: tuple[int, ...] | None = None,
    ) -> pl.DataFrame:
        """Return dataset DataFrame, incrementally reloading only changed partitions."""
        spec = get_lake_dataset_spec(dataset_key)
        with self._lock:
            disk_partitions = self._reader.list_partitions(dataset_key)
            if years is not None and spec.partitioned_by_year:
                allowed = {str(y) for y in years}
                target_partitions = tuple(p for p in disk_partitions if p in allowed)
            else:
                target_partitions = disk_partitions

            if not target_partitions:
                return empty_lake_frame(dataset_key)

            latest_gens = self._control_store.partition_generations(dataset_key)
            signature, frames = self._sync_cached_partitions(
                dataset_key=dataset_key,
                disk_partitions=disk_partitions,
                target_partitions=target_partitions,
                latest_gens=latest_gens,
            )
            cached_assembled = self._assembled.get(dataset_key)
            if (
                years is None
                and cached_assembled is not None
                and cached_assembled[0] == signature
            ):
                return cached_assembled[1]

            if not frames:
                combined = empty_lake_frame(dataset_key)
            elif len(frames) == 1:
                combined = frames[0]
            else:
                combined = pl.concat(frames)

            if years is None:
                self._assembled[dataset_key] = (signature, combined)
            return combined

    def invalidate(self, dataset_key: str | None = None) -> None:
        """Clear cached frames for one dataset or all datasets."""
        with self._lock:
            if dataset_key is None:
                self._partitions.clear()
                self._assembled.clear()
            else:
                self._partitions.pop(dataset_key, None)
                self._assembled.pop(dataset_key, None)

    def cached_partition_count(self) -> int:
        """Return total number of currently resident Parquet partitions."""
        with self._lock:
            return sum(len(parts) for parts in self._partitions.values())
