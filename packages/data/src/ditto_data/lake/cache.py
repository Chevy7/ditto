"""
Process-local Arrow/Polars read-through hot cache anchored on ``lake_generation_id``.

Historical year partitions stay resident in memory up to a configurable byte
budget (default 512 MiB) using strict LRU eviction; when a new write increments
``lake_generation_id`` for one partition, only that partition is re-read from
Parquet. Assembled multi-partition views use zero-copy ``rechunk=False`` concat
so cached partitions are never duplicated in RAM.
"""

from __future__ import annotations

import os
import threading
from collections import OrderedDict
from collections.abc import Sequence
from dataclasses import dataclass

import polars as pl
from ditto_kernel.query_clock import QueryClock

from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.lake._partition_integrity import (
    PartitionRevision,
    partition_revision,
    require_unlock_revision,
    verify_unlock_partition,
)
from ditto_data.lake.layout import get_lake_dataset_spec
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.schemas import empty_lake_frame
from ditto_data.lake.unlock_review import UnlockReview

__all__ = [
    "DEFAULT_HOT_TAIL_YEARS",
    "DEFAULT_LAKE_CACHE_MAX_BYTES",
    "CachedPartition",
    "LakeHotCache",
]

DEFAULT_LAKE_CACHE_MAX_BYTES = 512 * 1024 * 1024  # 512 MiB
DEFAULT_HOT_TAIL_YEARS = 2


def _configured_max_cache_bytes() -> int:
    raw = os.getenv("DITTO_LAKE_CACHE_MAX_BYTES", "").strip()
    if not raw:
        return DEFAULT_LAKE_CACHE_MAX_BYTES
    try:
        parsed = int(raw)
    except ValueError:
        return DEFAULT_LAKE_CACHE_MAX_BYTES
    return max(1024 * 1024, parsed)


@dataclass(frozen=True, slots=True)
class CachedPartition:
    """In-memory snapshot of one Parquet partition bound to its committed generation."""

    partition_key: str
    generation_id: int
    frame: pl.DataFrame
    estimated_bytes: int = 0
    revision: PartitionRevision | None = None


class LakeHotCache:
    """Thread-safe generation-anchored LRU cache over :class:`LakePartitionReader`."""

    def __init__(
        self,
        *,
        reader: LakePartitionReader,
        catalog_store: LakeCatalogStore,
        max_memory_bytes: int | None = None,
        hot_tail_years: int = DEFAULT_HOT_TAIL_YEARS,
    ) -> None:
        self._reader = reader.for_catalog(catalog_store)
        self._catalog_store = catalog_store
        self._max_memory_bytes = (
            max(1, int(max_memory_bytes))
            if max_memory_bytes is not None
            else _configured_max_cache_bytes()
        )
        self._hot_tail_years = max(0, int(hot_tail_years))
        self._lock = threading.RLock()
        self._lru: OrderedDict[tuple[str, str], CachedPartition] = OrderedDict()
        self._resident_bytes = 0

    def latest_generation_id(self) -> int:
        """Return the committed watermark across all partitions read by the cache."""
        return self._catalog_store.latest_generation_id()

    def declared_partition_keys(self, dataset_key: str) -> frozenset[str]:
        """The catalog may include temporarily absent backing files."""
        return frozenset(self._catalog_store.partition_generations(dataset_key))

    def verified_partition_checksums(
        self, dataset_key: str, parts: Sequence[str]
    ) -> dict[str, str] | None:
        """Check the backing files without trusting the hot LRU or holding its lock."""
        if not parts or not set(parts).issubset(
            self._reader.list_partitions(dataset_key)
        ):
            return None
        wm = self._catalog_store.get_watermark(dataset_key)
        if wm is None or wm.status == "failed":
            return None
        verified: dict[str, str] = {}
        for part in parts:
            entry = self._catalog_store.latest_partition_generation(dataset_key, part)
            if entry is None:
                return None
            actual = self._reader.scan_partition_metadata(dataset_key, part)
            if (
                actual.checksum_sha256 != entry.checksum_sha256
                or actual.row_count != entry.row_count
            ):
                return None
            verified[part] = actual.checksum_sha256
        return verified

    @property
    def reader(self) -> LakePartitionReader:
        """Return underlying read-only Tier 1 Parquet partition reader."""
        return self._reader

    @property
    def hot_tail_years(self) -> int:
        """Return number of trailing year partitions kept resident in the hot LRU."""
        return self._hot_tail_years

    def hot_partition_keys(self, dataset_key: str) -> tuple[str, ...]:
        """Return partition keys eligible to stay resident in the hot LRU cache."""
        spec = get_lake_dataset_spec(dataset_key)
        disk_partitions = self._reader.list_partitions(dataset_key)
        if not spec.partitioned_by_year:
            return disk_partitions
        if self._hot_tail_years <= 0:
            return ()
        return disk_partitions[-self._hot_tail_years :]

    def _pop_entry(self, key: tuple[str, str]) -> None:
        removed = self._lru.pop(key, None)
        if removed is not None:
            self._resident_bytes = max(
                0, self._resident_bytes - removed.estimated_bytes
            )

    def _evict_over_budget(self, protected: set[tuple[str, str]]) -> None:
        if self._resident_bytes <= self._max_memory_bytes:
            return
        for key in list(self._lru):
            if self._resident_bytes <= self._max_memory_bytes:
                break
            if key in protected:
                continue
            self._pop_entry(key)

    def _sync_cached_partitions(
        self,
        dataset_key: str,
        disk_partitions: tuple[str, ...],
        target_partitions: tuple[str, ...],
        latest_gens: dict[str, int],
        *,
        partitioned_by_year: bool,
    ) -> list[pl.DataFrame]:
        hot_set = (
            set(disk_partitions[-self._hot_tail_years :])
            if partitioned_by_year and self._hot_tail_years > 0
            else (set() if partitioned_by_year else set(disk_partitions))
        )
        stale_keys = [
            key for key in self._lru if key[0] == dataset_key and key[1] not in hot_set
        ]
        for key in stale_keys:
            self._pop_entry(key)

        protected = {(dataset_key, pk) for pk in target_partitions if pk in hot_set}
        frames: list[pl.DataFrame] = []
        for part_key in target_partitions:
            if part_key not in hot_set:
                # Cold historical partition: stream directly from disk without
                # polluting or evicting the 2-year hot tail LRU.
                cold_frame = self._reader.read_partition(dataset_key, part_key)
                if cold_frame.height > 0:
                    frames.append(cold_frame)
                continue
            cache_key = (dataset_key, part_key)
            expected_gen = latest_gens.get(part_key, 0)
            existing = self._lru.get(cache_key)
            revision = self._reader.partition_revision(dataset_key, part_key)
            if (
                existing is None
                or existing.generation_id != expected_gen
                or revision is None
                or existing.revision != revision
            ):
                if existing is not None:
                    self._pop_entry(cache_key)
                loaded = self._reader.read_partition(dataset_key, part_key)
                est_bytes = int(loaded.estimated_size())
                existing = CachedPartition(
                    partition_key=part_key,
                    generation_id=expected_gen,
                    revision=revision,
                    frame=loaded,
                    estimated_bytes=est_bytes,
                )
                self._lru[cache_key] = existing
                self._resident_bytes += est_bytes
            else:
                self._lru.move_to_end(cache_key)
            if existing.frame.height > 0:
                frames.append(existing.frame)

        self._evict_over_budget(protected)
        return frames

    def get_dataset(
        self,
        dataset_key: str,
        *,
        years: tuple[int, ...] | None = None,
    ) -> pl.DataFrame:
        """Without a decision clock, withhold all disputed measures."""
        frame, review = self.read_snapshot(dataset_key, years=years, clock=None)
        return review.apply(frame) if review else frame

    def read_snapshot(
        self,
        dataset_key: str,
        *,
        years: tuple[int, ...] | None,
        clock: QueryClock | None,
    ) -> tuple[pl.DataFrame, UnlockReview | None]:
        """Pin rows and restrictions before selecting applicable events."""
        spec = get_lake_dataset_spec(dataset_key)
        with self._lock:
            latest_gens: dict[str, int] | None = None
            review = None
            unlock_file = None
            if dataset_key == "corp_share_unlock_events":
                entry = self._catalog_store.latest_partition_generation(
                    dataset_key, "all"
                )
                path = spec.partition_path(self._reader.lake_root, "all")
                unlock_file = (path, partition_revision(path))
                review = verify_unlock_partition(path, entry)
                if review is not None and clock is not None:
                    review = review.visible_at(clock)
                if entry is None:
                    return empty_lake_frame(dataset_key), None
                latest_gens = {"all": entry.lake_generation_id}
                disk_partitions = ("all",)
            else:
                disk_partitions = self._reader.list_partitions(dataset_key)
            if years is not None and spec.partitioned_by_year:
                allowed = {str(y) for y in years}
                target_partitions = tuple(p for p in disk_partitions if p in allowed)
            else:
                target_partitions = disk_partitions

            if not target_partitions:
                return empty_lake_frame(dataset_key), None

            if latest_gens is None:
                latest_gens = self._catalog_store.partition_generations(dataset_key)
            frames = self._sync_cached_partitions(
                dataset_key=dataset_key,
                disk_partitions=disk_partitions,
                target_partitions=target_partitions,
                latest_gens=latest_gens,
                partitioned_by_year=spec.partitioned_by_year,
            )
            if unlock_file is not None:
                require_unlock_revision(*unlock_file)
            if not frames:
                return empty_lake_frame(dataset_key), None
            if len(frames) == 1:
                return frames[0], review
            # Zero-copy chunked concat avoids doubling RAM for assembled views.
            return pl.concat(frames, rechunk=False), review

    def invalidate(self, dataset_key: str | None = None) -> None:
        """Clear cached frames for one dataset or all datasets."""
        with self._lock:
            if dataset_key is None:
                self._lru.clear()
                self._resident_bytes = 0
            else:
                to_drop = [key for key in self._lru if key[0] == dataset_key]
                for key in to_drop:
                    self._pop_entry(key)

    def cached_partition_count(self) -> int:
        """Return total number of currently resident Parquet partitions."""
        with self._lock:
            return len(self._lru)

    def resident_bytes(self) -> int:
        """Return estimated total resident Polars/Arrow bytes in the hot cache."""
        with self._lock:
            return self._resident_bytes
