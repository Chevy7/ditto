"""Lazy 512 MiB LRU eviction and mtime throttling with zero hot-write index file."""

from __future__ import annotations

import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from ditto_platform.foundation.concurrency import FileLockManager, LockAcquisitionError

from ditto_data.intraday_cache.protocols import CachePruneReport, IntradayCacheStats

__all__ = [
    "collect_cache_stats",
    "prune_intraday_cache",
    "touch_mtime_throttled",
]

_SECONDS_PER_DAY: Final = 86_400.0
_PRUNE_LOCK_NAME: Final = "prune"


@dataclass(frozen=True, slots=True)
class _CacheFileEntry:
    path: Path
    instrument_id: int | None
    kind: str  # "bars" or "ticks"
    size_bytes: int
    mtime: float
    is_protected: bool
    is_expired: bool


def touch_mtime_throttled(
    path: Path,
    *,
    now_epoch: float | None = None,
    min_interval_seconds: float = 3600.0,
) -> bool:
    """Update file ``mtime`` on read hit at most once per ``min_interval_seconds``."""
    try:
        st = path.stat()
    except OSError:
        return False
    now = time.time() if now_epoch is None else now_epoch
    if min_interval_seconds > 0.0 and (now - st.st_mtime) < min_interval_seconds:
        return False
    try:
        os.utime(path, (now, now))
    except OSError:
        return False
    return True


def _parse_int_or_none(token: str) -> int | None:
    try:
        return int(token)
    except ValueError:
        return None


def _scan_cache_entries(
    cache_dir: Path,
    *,
    protected_instrument_ids: frozenset[int],
    bars_ttl_days: int | None,
    ticks_ttl_days: int | None,
    now_epoch: float,
) -> list[_CacheFileEntry]:
    entries: list[_CacheFileEntry] = []
    bars_dir = cache_dir / "bars_5m"
    if bars_dir.is_dir():
        for entry in _iter_parquet_entries(bars_dir):
            iid = _parse_int_or_none(entry.stem)
            st = _safe_stat(entry)
            if st is None:
                continue
            expired = (
                bars_ttl_days is not None
                and (now_epoch - st.st_mtime) > bars_ttl_days * _SECONDS_PER_DAY
            )
            entries.append(
                _CacheFileEntry(
                    path=entry,
                    instrument_id=iid,
                    kind="bars",
                    size_bytes=st.st_size,
                    mtime=st.st_mtime,
                    is_protected=(iid in protected_instrument_ids),
                    is_expired=expired,
                )
            )
    ticks_dir = cache_dir / "ticks"
    if ticks_dir.is_dir():
        for sym_dir in _iter_subdirs(ticks_dir):
            iid = _parse_int_or_none(sym_dir.name)
            for entry in _iter_parquet_entries(sym_dir):
                st = _safe_stat(entry)
                if st is None:
                    continue
                expired = (
                    ticks_ttl_days is not None
                    and (now_epoch - st.st_mtime) > ticks_ttl_days * _SECONDS_PER_DAY
                )
                entries.append(
                    _CacheFileEntry(
                        path=entry,
                        instrument_id=iid,
                        kind="ticks",
                        size_bytes=st.st_size,
                        mtime=st.st_mtime,
                        is_protected=(iid in protected_instrument_ids),
                        is_expired=expired,
                    )
                )
    return entries


def _iter_parquet_entries(directory: Path) -> list[Path]:
    out: list[Path] = []
    try:
        with os.scandir(directory) as it:
            for item in it:
                if (
                    item.is_file()
                    and item.name.endswith(".parquet")
                    and not item.name.startswith(".")
                ):
                    out.append(Path(item.path))
    except OSError:
        return []
    return out


def _iter_subdirs(directory: Path) -> list[Path]:
    out: list[Path] = []
    try:
        with os.scandir(directory) as it:
            for item in it:
                if item.is_dir():
                    out.append(Path(item.path))
    except OSError:
        return []
    return out


def _safe_stat(path: Path) -> os.stat_result | None:
    try:
        return path.stat()
    except OSError:
        return None


def _cleanup_empty_tick_dirs(cache_dir: Path) -> None:
    ticks_dir = cache_dir / "ticks"
    if not ticks_dir.is_dir():
        return
    for sym_dir in _iter_subdirs(ticks_dir):
        try:
            with os.scandir(sym_dir) as it:
                if next(it, None) is None:
                    sym_dir.rmdir()
        except OSError:
            continue


def prune_intraday_cache(
    cache_dir: Path,
    *,
    max_total_bytes: int,
    lock_manager: FileLockManager,
    protected_instrument_ids: frozenset[int] = frozenset(),
    ttl_days: tuple[int | None, int | None] = (None, None),
    now_epoch: float | None = None,
    blocking: bool = False,
) -> CachePruneReport:
    """
    Prune expired & over-budget intraday Parquet files under non-blocking lock.

    Prioritizes evicting least-recently-used non-held / non-traded symbols first
    using filesystem ``stat()`` ``mtime`` with zero hot-write index file.
    """
    bars_ttl_days, ticks_ttl_days = ttl_days
    timeout = 5.0 if blocking else 0.0
    try:
        lock_ctx = lock_manager.acquire(_PRUNE_LOCK_NAME, timeout=timeout)
        with lock_ctx:
            now = time.time() if now_epoch is None else now_epoch
            entries = _scan_cache_entries(
                cache_dir,
                protected_instrument_ids=protected_instrument_ids,
                bars_ttl_days=bars_ttl_days,
                ticks_ttl_days=ticks_ttl_days,
                now_epoch=now,
            )
            total_before = sum(item.size_bytes for item in entries)
            remaining = total_before
            evicted: list[str] = []
            survivors: list[_CacheFileEntry] = []

            for item in entries:
                if item.is_expired:
                    if _unlink_entry_with_lock(item, lock_manager):
                        remaining -= item.size_bytes
                        evicted.append(item.path.relative_to(cache_dir).as_posix())
                else:
                    survivors.append(item)

            if remaining > max_total_bytes:
                survivors.sort(
                    key=lambda e: (e.is_protected, e.mtime, e.path.as_posix())
                )
                for item in survivors:
                    if remaining <= max_total_bytes:
                        break
                    if _unlink_entry_with_lock(item, lock_manager):
                        remaining -= item.size_bytes
                        evicted.append(item.path.relative_to(cache_dir).as_posix())

            if evicted:
                _cleanup_empty_tick_dirs(cache_dir)

            return CachePruneReport(
                scanned_files=len(entries),
                total_bytes_before=total_before,
                total_bytes_after=max(0, remaining),
                evicted_files=tuple(evicted),
                skipped_due_to_lock=False,
            )
    except LockAcquisitionError:
        return CachePruneReport(
            scanned_files=0,
            total_bytes_before=0,
            total_bytes_after=0,
            evicted_files=(),
            skipped_due_to_lock=True,
        )


def _item_lock_name(item: _CacheFileEntry) -> str | None:
    if item.instrument_id is None:
        return None
    if item.kind == "bars":
        return f"bars_{item.instrument_id}"
    if item.kind == "ticks":
        return f"ticks_{item.instrument_id}_{item.path.stem}"
    return None


def _unlink_entry_with_lock(
    item: _CacheFileEntry,
    lock_manager: FileLockManager,
) -> bool:
    lock_name = _item_lock_name(item)
    if lock_name is None:
        return _unlink_quietly(item.path)
    try:
        with lock_manager.acquire(lock_name, timeout=0.0):
            return _unlink_quietly(item.path)
    except LockAcquisitionError:
        return False


def _unlink_quietly(path: Path) -> bool:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        return False
    return True


def collect_cache_stats(
    cache_dir: Path,
    *,
    max_total_bytes: int,
    cache_hits: int,
    cache_misses: int,
) -> IntradayCacheStats:
    """Compute current disk footprint via directory ``stat()`` scan."""
    entries = _scan_cache_entries(
        cache_dir,
        protected_instrument_ids=frozenset(),
        bars_ttl_days=None,
        ticks_ttl_days=None,
        now_epoch=time.time(),
    )
    bars_count = sum(1 for item in entries if item.kind == "bars")
    ticks_count = sum(1 for item in entries if item.kind == "ticks")
    total_bytes = sum(item.size_bytes for item in entries)
    return IntradayCacheStats(
        total_bytes=total_bytes,
        max_total_bytes=max_total_bytes,
        bars_file_count=bars_count,
        ticks_file_count=ticks_count,
        cache_hits=cache_hits,
        cache_misses=cache_misses,
    )
