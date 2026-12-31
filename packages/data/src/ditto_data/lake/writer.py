"""
Single-writer atomic Tier 1 Parquet partition writer.

Protocol (ADR 0021):
1. Acquire bounded-timeout OS file lock via :class:`FileLockManager`
   (``data/lake/.writer.lock``).
2. Validate L1 schema and primary-key uniqueness, align types, and sort.
3. Diff against existing partition to compute ``historical_drift_log`` counts.
4. Write temporary Zstd level 3 Parquet file (``row_group_size = 131_072``),
   ``fsync`` file, verify readback, then atomically swap via POSIX ``os.replace``
   plus parent directory ``fsync`` (preserving open reader inodes with zero error).
5. Commit watermark + monotonic ``lake_generation_id`` + drift counts in one
   atomic SQLite WAL transaction on :class:`LakeCatalogStore`.
"""

from __future__ import annotations

import os
import tempfile
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import date, timedelta
from pathlib import Path

import polars as pl
from ditto_kernel import DittoError
from ditto_kernel.reference import ReferenceReaderPort
from ditto_platform.foundation.concurrency.filelock import FileLockManager

from ditto_data.catalog.lake_catalog_store import (
    DQAnomalyInput,
    IngestionRunInput,
    LakeCatalogStore,
    LakeCommitRecord,
    WatermarkStatus,
)
from ditto_data.lake._partition_integrity import (
    PartitionRevision,
    open_partition,
    partition_sha256,
    require_unlock_revision,
    source_revision,
    unverified_unlock_shares,
    verify_unlock_partition,
    verify_unlock_source,
)
from ditto_data.lake.contracts import (
    build_parquet_lineage_metadata,
    validate_parquet_lineage_metadata,
)
from ditto_data.lake.corporate_events import enrich_event_lifecycle_columns
from ditto_data.lake.intervals import project_and_seal_intervals
from ditto_data.lake.layout import (
    LAKE_PARQUET_COMPRESSION,
    LAKE_PARQUET_COMPRESSION_LEVEL,
    LAKE_PARQUET_DATA_PAGE_SIZE,
    LAKE_PARQUET_ROW_GROUP_SIZE,
    LAKE_PARQUET_STATISTICS,
    LakeDatasetSpec,
    get_lake_dataset_spec,
    validate_lake_root,
)
from ditto_data.lake.schemas import validate_and_align_frame
from ditto_data.lake.unlock_review import UNLOCK_REVIEW_KEY, UnlockReview

__all__ = [
    "DEFAULT_BOOTSTRAP_LOCK_TIMEOUT",
    "DEFAULT_WAVE_LOCK_TIMEOUT",
    "HistoricalTamperError",
    "LakePartitionWriter",
    "LakeWriteOptions",
    "LakeWriteReceipt",
    "UnverifiedSourceUnitError",
    "acquire_partition_write_lock",
]

DEFAULT_WAVE_LOCK_TIMEOUT: float = 30.0
DEFAULT_BOOTSTRAP_LOCK_TIMEOUT: float = 300.0
_SEALED_TRADING_DAYS_THRESHOLD: int = 3
_SEALED_CALENDAR_FALLBACK_DAYS: int = 5
_TAMPER_MIN_MODIFIED_ROWS: int = 5
_TAMPER_MODIFIED_RATIO: float = 0.001
_NON_CORE_DRIFT_COLUMNS: frozenset[str] = frozenset(
    {"adj_status", "limit_source", "source", "is_suspended"}
)


class UnverifiedSourceUnitError(DittoError):
    """The old partition cannot be merged under the incoming source unit."""


class HistoricalTamperError(DittoError):
    """Raised when sealed historical rows in a grid table are removed or rewritten."""

    def __init__(
        self,
        *,
        dataset_key: str,
        partition_key: str,
        sealed_cutoff: date,
        rows_removed: int,
        rows_modified: int,
        partition_rows: int,
    ) -> None:
        self.dataset_key = dataset_key
        self.partition_key = partition_key
        self.sealed_cutoff = sealed_cutoff
        self.rows_removed = rows_removed
        self.rows_modified = rows_modified
        self.partition_rows = partition_rows
        super().__init__(
            f"L1_HISTORICAL_TAMPER_SUSPECT for {dataset_key}/{partition_key} "
            f"(sealed<={sealed_cutoff.isoformat()}): "
            f"removed={rows_removed}, core_modified={rows_modified}, "
            f"partition_rows={partition_rows}"
        )


@dataclass(frozen=True, slots=True)
class LakeWriteOptions:
    """Optional commit and audit metadata for a Parquet partition write."""

    source: str = "tushare"
    status: WatermarkStatus = "ready"
    degraded_reason: str | None = None
    merge_existing: bool = False
    run_id: str | None = None
    target_date: date | None = None
    duration_ms: float = 0.0
    wave: str | None = None
    replace_window: tuple[str, date, date] | None = None
    coalesce_columns: tuple[str, ...] | None = None
    lock_timeout: float | None = None
    allow_historical_rewrite: bool = False
    unlock_review: UnlockReview | None = None

    def resolve_unlock_review(
        self, dataset_key: str, merge: bool, prior: UnlockReview | None
    ) -> LakeWriteOptions:
        """Only an explicit full review can replace prior holds."""
        if self.unlock_review is not None and (
            dataset_key != "corp_share_unlock_events" or merge
        ):
            raise ValueError("Unlock review requires a full unlock partition")
        review = self.unlock_review if self.unlock_review is not None else prior
        if review is None:
            return self
        if not review.holds or self.status not in ("ready", "degraded"):
            return replace(self, unlock_review=review)

        # The gate evaluates this batch. Carry the footer's unresolved holds
        # forward without inheriting previous source failures.
        pending = "部分解禁股数或占比待核。"
        reason = self.degraded_reason or pending
        if pending not in reason:
            reason = f"{reason}; {pending}"
        return replace(
            self, unlock_review=review, status="degraded", degraded_reason=reason
        )


@dataclass(frozen=True, slots=True)
class LakeWriteReceipt:
    """Generation and effective watermark of a committed or reused partition."""

    dataset_key: str
    partition_key: str
    path: Path
    row_count: int
    checksum_sha256: str
    lake_generation_id: int
    latest_business_date: date | None
    rows_added: int
    rows_removed: int
    rows_modified: int
    source: str
    status: WatermarkStatus
    degraded_reason: str | None


@dataclass(frozen=True, slots=True)
class _UnlockBase:
    frame: pl.DataFrame
    revision: PartitionRevision
    verified_units: bool
    review: UnlockReview | None


def _fsync_dir(directory: Path) -> None:
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
    fd = os.open(directory, flags)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _extract_date_bounds(
    frame: pl.DataFrame, date_col: str
) -> tuple[date | None, date | None]:
    if frame.height == 0 or date_col not in frame.columns:
        return None, None
    non_null_dates = frame.get_column(date_col).drop_nulls()
    if non_null_dates.len() == 0:
        return None, None
    min_raw = non_null_dates.min()
    max_raw = non_null_dates.max()
    min_d = min_raw if isinstance(min_raw, date) else None
    max_d = max_raw if isinstance(max_raw, date) else None
    return min_d, max_d


def _compute_modified_rows(
    existing: pl.DataFrame,
    incoming: pl.DataFrame,
    pk_cols: list[str],
    value_cols: list[str],
    date_col: str,
) -> tuple[int, tuple[str, ...], tuple[date | None, date | None]]:
    if not value_cols:
        return 0, (), (None, None)
    joined = existing.join(
        incoming, on=pk_cols, how="inner", suffix="__new", nulls_equal=True
    )
    if joined.height == 0:
        return 0, (), (None, None)
    diff_expr = pl.any_horizontal(
        [pl.col(col).ne_missing(pl.col(f"{col}__new")) for col in value_cols]
    )
    changed = joined.filter(diff_expr)
    if changed.height == 0:
        return 0, (), (None, None)
    sample_keys = tuple(
        "|".join(str(part) for part in row)
        for row in changed.select(pk_cols).head(5).iter_rows()
    )
    changed_bounds = _extract_date_bounds(changed, date_col)
    return changed.height, sample_keys, changed_bounds


def _coalesce_overlap_columns(
    validated_incoming: pl.DataFrame,
    merged_existing: pl.DataFrame,
    *,
    pk_cols: list[str],
    coalesce_columns: tuple[str, ...] | None,
) -> pl.DataFrame:
    """Coalesce columns from overlapping existing rows when incoming is null."""
    if not coalesce_columns:
        return validated_incoming
    coalesce_set = frozenset(coalesce_columns)
    overlap_existing = merged_existing.join(
        validated_incoming.select(pk_cols),
        on=pk_cols,
        how="semi",
        nulls_equal=True,
    )
    if overlap_existing.height == 0:
        return validated_incoming
    joined_overlap = validated_incoming.join(
        overlap_existing,
        on=pk_cols,
        how="left",
        suffix="__old",
        nulls_equal=True,
    )
    exprs = [
        pl.coalesce([pl.col(col), pl.col(f"{col}__old")]).alias(col)
        if col in coalesce_set and f"{col}__old" in joined_overlap.columns
        else pl.col(col)
        for col in validated_incoming.columns
    ]
    return joined_overlap.select(exprs)


def _merge_date_bounds(
    *bounds: tuple[date | None, date | None],
) -> tuple[date | None, date | None]:
    mins = [b[0] for b in bounds if b[0] is not None]
    maxs = [b[1] for b in bounds if b[1] is not None]
    return (min(mins) if mins else None), (max(maxs) if maxs else None)


def _drift_windows(
    spec: LakeDatasetSpec,
    existing: pl.DataFrame,
    incoming: pl.DataFrame,
) -> Generator[tuple[pl.DataFrame, pl.DataFrame]]:
    # Both aligned sides are sorted by instrument first, which is also part of
    # every unlock PK. Cut only *after* the whole instrument, never within a
    # revision chain. This bounds hash joins by a batch plus one instrument.
    if spec.dataset_key == "corp_share_unlock_events":
        block = LAKE_PARQUET_ROW_GROUP_SIZE
        while max(existing.height, incoming.height) > block:
            edge = min(
                side.item(block - 1, "instrument_id")
                for side in (existing, incoming)
                if side.height > block
            )
            old_end = existing["instrument_id"].search_sorted(edge, side="right")
            new_end = incoming["instrument_id"].search_sorted(edge, side="right")
            yield existing.head(old_end), incoming.head(new_end)
            existing, incoming = existing.slice(old_end), incoming.slice(new_end)
    yield existing, incoming


def _compute_drift(
    spec: LakeDatasetSpec,
    existing: pl.DataFrame | None,
    incoming: pl.DataFrame,
) -> tuple[
    int,
    int,
    int,
    date | None,
    tuple[date | None, date | None],
    tuple[str, ...],
]:
    full_bounds = _extract_date_bounds(incoming, spec.date_column)
    latest_date = full_bounds[1]
    if existing is None or existing.height == 0:
        return incoming.height, 0, 0, latest_date, full_bounds, ()

    pk_cols = list(spec.primary_key_columns)
    value_cols = [col for col in incoming.columns if col not in pk_cols]

    added = removed = modified = 0
    samples: tuple[str, ...] = ()
    changed_bounds: tuple[date | None, date | None] = (None, None)
    added_bounds: tuple[date | None, date | None] = (None, None)
    for old, new in _drift_windows(spec, existing, incoming):
        added_rows = new.join(
            old.select(pk_cols), on=pk_cols, how="anti", nulls_equal=True
        )
        removed_rows = old.join(
            new.select(pk_cols), on=pk_cols, how="anti", nulls_equal=True
        )
        count, keys, bounds = _compute_modified_rows(
            old, new, pk_cols, value_cols, spec.date_column
        )
        added += added_rows.height
        removed += removed_rows.height
        modified += count
        samples = (samples + keys)[:5]
        changed_bounds = _merge_date_bounds(
            changed_bounds, bounds, _extract_date_bounds(removed_rows, spec.date_column)
        )
        if not (removed or modified):
            added_bounds = _merge_date_bounds(
                added_bounds, _extract_date_bounds(added_rows, spec.date_column)
            )
    drift_bounds = changed_bounds if removed or modified else added_bounds
    return added, removed, modified, latest_date, drift_bounds, samples


@contextmanager
def acquire_partition_write_lock(
    state_root: Path,
    *,
    dataset_key: str,
    partition_key: str,
    timeout: float = DEFAULT_WAVE_LOCK_TIMEOUT,
) -> Generator[None]:
    """Acquire the canonical cross-process partition write lock under ``state_root``."""
    lock_dir = state_root / "runtime" / "locks"
    lock_name = f"lake_write_{dataset_key}_{partition_key}"
    with FileLockManager(lock_dir).acquire(lock_name, timeout=timeout):
        yield


class LakePartitionWriter:
    """Single-writer atomic Parquet partition writer bound to Tier 2 control state."""

    def __init__(
        self,
        *,
        lake_root: Path,
        catalog_store: LakeCatalogStore,
        reference_store: ReferenceReaderPort | None = None,
        lock_timeout: float = DEFAULT_WAVE_LOCK_TIMEOUT,
    ) -> None:
        self._lake_root = validate_lake_root(lake_root)
        self._lake_root.mkdir(parents=True, exist_ok=True)
        self._catalog_store = catalog_store
        self._reference_store = reference_store
        self._lock_timeout = lock_timeout
        self._lock_manager = FileLockManager(self._lake_root)
        self._lock_path = self._lake_root / ".writer.lock"
        self._partition_locks_dir = self._catalog_store.state_root / "runtime" / "locks"
        self._partition_lock_manager = FileLockManager(self._partition_locks_dir)

    @property
    def lake_root(self) -> Path:
        """Return validated Tier 1 Parquet root directory."""
        return self._lake_root

    def _resolve_sealed_cutoff(
        self,
        spec: LakeDatasetSpec,
        existing_aligned: pl.DataFrame,
        final_frame: pl.DataFrame,
        *,
        target_date: date | None,
    ) -> date | None:
        date_col = spec.date_column
        if date_col not in existing_aligned.columns:
            return None
        existing_dates = {
            d
            for d in existing_aligned.get_column(date_col)
            .drop_nulls()
            .unique()
            .to_list()
            if isinstance(d, date)
        }
        if not existing_dates:
            return None
        incoming_dates = (
            {
                d
                for d in final_frame.get_column(date_col)
                .drop_nulls()
                .unique()
                .to_list()
                if isinstance(d, date)
            }
            if date_col in final_frame.columns
            else set()
        )
        all_dates = sorted(existing_dates | incoming_dates)
        head_date = max(all_dates)
        if target_date is not None and target_date > head_date:
            head_date = target_date

        # If ReferenceStore has seeded trading days covering the span, use exact
        # exchange session count (> 3 open trading days strictly after d) and
        # NEVER fall through to calendar-day heuristic (which falsely seals 1-day
        # data across multi-day market holidays like Spring Festival).
        if self._reference_store is not None:
            min_existing = min(existing_dates)
            open_days = self._reference_store.list_trading_days(min_existing, head_date)
            if open_days:
                if len(open_days) > _SEALED_TRADING_DAYS_THRESHOLD + 1:
                    return open_days[-(_SEALED_TRADING_DAYS_THRESHOLD + 2)]
                return None

        # Unseeded fallback: infer sealed sessions from distinct partition dates
        # (> 3 distinct sessions strictly newer than d) or explicit target_date gap.
        cutoff_from_sessions: date | None = (
            all_dates[-(_SEALED_TRADING_DAYS_THRESHOLD + 2)]
            if len(all_dates) > _SEALED_TRADING_DAYS_THRESHOLD + 1
            else None
        )
        cutoff_from_target: date | None = (
            target_date - timedelta(days=_SEALED_CALENDAR_FALLBACK_DAYS)
            if target_date is not None
            else None
        )
        candidates = [
            c for c in (cutoff_from_sessions, cutoff_from_target) if c is not None
        ]
        return max(candidates) if candidates else None

    @staticmethod
    def _count_sealed_non_null_modifications(
        sealed_existing: pl.DataFrame,
        sealed_incoming: pl.DataFrame,
        pk_cols: list[str],
        check_cols: list[str],
    ) -> int:
        """Count rows where a non-null core value changed (ignoring NULL fills)."""
        if not check_cols or sealed_incoming.is_empty():
            return 0
        joined = sealed_existing.join(
            sealed_incoming,
            on=pk_cols,
            how="inner",
            suffix="__new",
            nulls_equal=True,
        )
        if joined.height == 0:
            return 0
        tamper_expr = pl.any_horizontal(
            [
                pl.col(col).is_not_null()
                & pl.col(col).ne_missing(pl.col(f"{col}__new"))
                for col in check_cols
            ]
        )
        return joined.filter(tamper_expr).height

    def _enforce_historical_tamper_breaker(
        self,
        *,
        spec: LakeDatasetSpec,
        partition_key: str,
        existing_aligned: pl.DataFrame | None,
        final_frame: pl.DataFrame,
        opts: LakeWriteOptions,
    ) -> None:
        if (
            opts.allow_historical_rewrite
            or spec.topology != "grid"
            or existing_aligned is None
            or existing_aligned.height == 0
        ):
            return
        sealed_cutoff = self._resolve_sealed_cutoff(
            spec,
            existing_aligned,
            final_frame,
            target_date=opts.target_date,
        )
        if sealed_cutoff is None:
            return
        # Weekly/monthly grid tables publish with multi-day cadence lag; apply
        # their cadence staleness window before considering a period sealed.
        if spec.wave in {"weekly", "monthly"}:
            cadence_pad = spec.max_staleness or timedelta(days=21)
            ref_head = opts.target_date or sealed_cutoff
            cadence_cutoff = ref_head - cadence_pad
            sealed_cutoff = min(sealed_cutoff, cadence_cutoff)
        date_col = spec.date_column
        sealed_existing = existing_aligned.filter(pl.col(date_col) <= sealed_cutoff)
        if sealed_existing.is_empty():
            return
        sealed_incoming = (
            final_frame.filter(pl.col(date_col) <= sealed_cutoff)
            if date_col in final_frame.columns
            else final_frame.head(0)
        )
        pk_cols = list(spec.primary_key_columns)
        sealed_removed = sealed_existing.join(
            sealed_incoming.select(pk_cols),
            on=pk_cols,
            how="anti",
            nulls_equal=True,
        ).height

        numeric_core_cols = [
            col
            for col in sealed_existing.columns
            if col not in pk_cols
            and col not in _NON_CORE_DRIFT_COLUMNS
            and sealed_existing.schema[col].is_numeric()
        ]
        check_cols = numeric_core_cols or [
            col
            for col in sealed_existing.columns
            if col not in pk_cols and col not in _NON_CORE_DRIFT_COLUMNS
        ]
        sealed_modified = self._count_sealed_non_null_modifications(
            sealed_existing,
            sealed_incoming,
            pk_cols,
            check_cols,
        )
        mod_limit = max(
            float(_TAMPER_MIN_MODIFIED_ROWS),
            _TAMPER_MODIFIED_RATIO * float(existing_aligned.height),
        )
        if sealed_removed > 0 or float(sealed_modified) > mod_limit:
            err = HistoricalTamperError(
                dataset_key=spec.dataset_key,
                partition_key=partition_key,
                sealed_cutoff=sealed_cutoff,
                rows_removed=sealed_removed,
                rows_modified=sealed_modified,
                partition_rows=existing_aligned.height,
            )
            self._catalog_store.record_dq_anomaly(
                DQAnomalyInput(
                    dataset_key=spec.dataset_key,
                    trade_date=opts.target_date or sealed_cutoff,
                    severity="L1_REJECT_WRITE",
                    rule_code="L1_HISTORICAL_TAMPER_SUSPECT",
                    reason=str(err),
                    disposition="open",
                )
            )
            raise err

    @property
    def partition_locks_dir(self) -> Path:
        """Directory holding cross-process ``lake_write_*.lock`` files."""
        return self._partition_locks_dir

    @contextmanager
    def _single_writer_lock(
        self,
        *,
        dataset_key: str,
        partition_key: str,
        timeout: float | None = None,
    ) -> Generator[None]:
        effective_timeout = self._lock_timeout if timeout is None else timeout
        self._lake_root.mkdir(parents=True, exist_ok=True)
        self._partition_locks_dir.mkdir(parents=True, exist_ok=True)
        lock_name = f"lake_write_{dataset_key}_{partition_key}"
        with (
            self._partition_lock_manager.acquire(lock_name, timeout=effective_timeout),
            self._lock_manager.acquire(".writer", timeout=effective_timeout),
        ):
            yield

    def _read_unlock_base(
        self, path: Path, partition_key: str, *, merge: bool
    ) -> _UnlockBase | None:
        # Pin the same file for units, receipt and rows. Only a full rebuild
        # may replace unreceipted legacy data without dropping review decisions.
        with open_partition(path) as source:
            committed = self._catalog_store.latest_partition_generation(
                "corp_share_unlock_events", partition_key
            )
            if source is None:
                verify_unlock_source(path, None, committed)
                return None
            revision = source_revision(source)
            verified_units = not unverified_unlock_shares(source)
            if merge and not verified_units:
                raise UnverifiedSourceUnitError(
                    "Unverified unlock_shares units: rebuild the partition "
                    "from source before merging"
                )
            review = None
            if merge or committed is not None or verified_units:
                review = verify_unlock_source(path, source, committed)
            frame = pl.read_parquet(source)
        require_unlock_revision(path, revision)
        return _UnlockBase(frame, revision, verified_units, review)

    def _try_zero_change_short_circuit(
        self,
        *,
        spec: LakeDatasetSpec,
        partition_key: str,
        final_frame: pl.DataFrame,
        latest_date: date | None,
        eff_source: str,
        rows_fetched: int,
        opts: LakeWriteOptions,
        starting_revision: PartitionRevision | None,
    ) -> LakeWriteReceipt | None:
        wm = self._catalog_store.get_watermark(spec.dataset_key)
        latest_gen = self._catalog_store.latest_partition_generation(
            spec.dataset_key, partition_key
        )
        if (
            wm is None
            or latest_gen is None
            or wm.optional_skip
            or latest_gen.row_count != final_frame.height
            or latest_gen.source != eff_source
            or wm.status != opts.status
            or wm.degraded_reason != opts.degraded_reason
            or (
                latest_date is not None
                and (
                    wm.latest_business_date is None
                    or wm.latest_business_date < latest_date
                )
            )
        ):
            return None
        if spec.dataset_key == "corp_share_unlock_events":
            # An external restore can race the merge. Check the exact receipt
            # again before recording a successful zero-row run.
            path = spec.partition_path(self._lake_root, partition_key)
            verify_unlock_partition(path, latest_gen)
            require_unlock_revision(path, starting_revision)
        if opts.run_id is not None:
            self._catalog_store.record_ingestion_run(
                IngestionRunInput(
                    run_id=opts.run_id,
                    wave=opts.wave or spec.wave,
                    dataset_key=spec.dataset_key,
                    target_date=opts.target_date,
                    status="degraded" if opts.status == "degraded" else "success",
                    source=eff_source,
                    rows_fetched=rows_fetched,
                    rows_written=0,
                    duration_ms=opts.duration_ms,
                    error_message=opts.degraded_reason,
                    update_watermark_status=None,
                )
            )
        return LakeWriteReceipt(
            dataset_key=spec.dataset_key,
            partition_key=partition_key,
            path=spec.partition_path(self._lake_root, partition_key),
            row_count=final_frame.height,
            checksum_sha256=latest_gen.checksum_sha256,
            lake_generation_id=latest_gen.lake_generation_id,
            latest_business_date=latest_date,
            rows_added=0,
            rows_removed=0,
            rows_modified=0,
            source=eff_source,
            status=wm.status,
            degraded_reason=wm.degraded_reason,
        )

    @staticmethod
    def _write_and_verify_parquet_atomic(
        *,
        dataset_key: str,
        partition_key: str,
        final_frame: pl.DataFrame,
        target_path: Path,
        starting_revision: PartitionRevision | None,
        review: UnlockReview | None,
    ) -> str:
        fd, tmp_name = tempfile.mkstemp(
            dir=target_path.parent,
            prefix=f".{target_path.name}.",
            suffix=".tmp",
        )
        os.close(fd)
        tmp_path = Path(tmp_name)
        try:
            lineage_metadata = build_parquet_lineage_metadata(dataset_key)
            if review is not None:
                lineage_metadata[UNLOCK_REVIEW_KEY] = review.encode()
            final_frame.write_parquet(
                tmp_path,
                compression=LAKE_PARQUET_COMPRESSION,
                compression_level=LAKE_PARQUET_COMPRESSION_LEVEL,
                row_group_size=LAKE_PARQUET_ROW_GROUP_SIZE,
                data_page_size=LAKE_PARQUET_DATA_PAGE_SIZE,
                statistics=LAKE_PARQUET_STATISTICS,
                metadata=lineage_metadata,
            )
            with tmp_path.open("rb") as fh:
                os.fsync(fh.fileno())
            verified_schema = pl.read_parquet_schema(tmp_path)
            if dict(verified_schema) != dict(final_frame.schema):
                msg = (
                    f"Parquet footer schema mismatch for "
                    f"{dataset_key}/{partition_key}: "
                    f"expected {dict(final_frame.schema)}, "
                    f"got {dict(verified_schema)}"
                )
                raise RuntimeError(msg)
            metadata = pl.read_parquet_metadata(tmp_path)
            meta_errors = validate_parquet_lineage_metadata(dataset_key, metadata)
            if metadata.get(UNLOCK_REVIEW_KEY) != lineage_metadata.get(
                UNLOCK_REVIEW_KEY
            ):
                meta_errors.append("unlock review mismatch")
            if meta_errors:
                msg = (
                    f"Parquet footer lineage metadata verification failed for "
                    f"{dataset_key}/{partition_key}: {'; '.join(meta_errors)}"
                )
                raise RuntimeError(msg)
            verified_rows = int(
                pl.scan_parquet(tmp_path).select(pl.len()).collect().item()
            )
            if verified_rows != final_frame.height:
                msg = (
                    f"Parquet footer row mismatch for "
                    f"{dataset_key}/{partition_key}: "
                    f"expected {final_frame.height}, got {verified_rows}"
                )
                raise RuntimeError(msg)
            checksum = partition_sha256(tmp_path)
            if dataset_key == "corp_share_unlock_events":
                # A concurrent restore may have installed a file even if this
                # was a first write. Never overwrite it with a stale merge.
                require_unlock_revision(target_path, starting_revision)
            tmp_path.replace(target_path)
            _fsync_dir(target_path.parent)
            return checksum
        finally:
            tmp_path.unlink(missing_ok=True)

    def write_partition(
        self,
        dataset_key: str,
        frame: pl.DataFrame,
        *,
        partition_key: str = "all",
        source: str | None = None,
        merge_existing: bool | None = None,
        options: LakeWriteOptions | None = None,
    ) -> LakeWriteReceipt:
        """Atomically write (or upsert-merge) one Parquet partition and commit state."""
        opts = options or LakeWriteOptions()
        eff_source = source if source is not None else opts.source
        eff_merge = (
            merge_existing
            if merge_existing is not None
            else (opts.merge_existing or opts.replace_window is not None)
        )
        spec = get_lake_dataset_spec(dataset_key)
        validated_incoming = validate_and_align_frame(dataset_key, frame)
        target_path = spec.partition_path(self._lake_root, partition_key)
        target_path.parent.mkdir(parents=True, exist_ok=True)

        with self._single_writer_lock(
            dataset_key=dataset_key,
            partition_key=partition_key,
            timeout=opts.lock_timeout,
        ):
            starting_revision = None
            unlock_verified = None
            prior_review = None
            if dataset_key == "corp_share_unlock_events":
                unlock_base = self._read_unlock_base(
                    target_path, partition_key, merge=eff_merge
                )
                if unlock_base is None:
                    existing = None
                else:
                    existing = unlock_base.frame
                    starting_revision = unlock_base.revision
                    unlock_verified = unlock_base.verified_units
                    prior_review = unlock_base.review
                del unlock_base
            else:
                existing = (
                    pl.read_parquet(target_path) if target_path.is_file() else None
                )
            opts = opts.resolve_unlock_review(dataset_key, eff_merge, prior_review)
            existing_aligned: pl.DataFrame | None = (
                validate_and_align_frame(dataset_key, existing)
                if existing is not None and existing.height > 0
                else existing
            )
            # Keep only the aligned base and final rows alive during drift checks.
            original_schema = existing.schema if existing is not None else None
            del existing
            if (
                eff_merge
                and existing_aligned is not None
                and existing_aligned.height > 0
            ):
                pk_cols = list(spec.primary_key_columns)
                merged_existing = existing_aligned
                if opts.replace_window is not None:
                    win_col, win_start, win_end = opts.replace_window
                    if win_col in merged_existing.columns:
                        merged_existing = merged_existing.filter(
                            ~(
                                pl.col(win_col).is_not_null()
                                & pl.col(win_col).is_between(win_start, win_end)
                            )
                        )
                kept_existing = merged_existing.join(
                    validated_incoming.select(pk_cols),
                    on=pk_cols,
                    how="anti",
                    nulls_equal=True,
                )
                effective_incoming = _coalesce_overlap_columns(
                    validated_incoming,
                    merged_existing,
                    pk_cols=pk_cols,
                    coalesce_columns=opts.coalesce_columns,
                )
                combined = pl.concat([kept_existing, effective_incoming])
                if spec.visibility_rule == "intervals_half_open":
                    group_cols = tuple(
                        dict.fromkeys(
                            c
                            for c in (
                                *spec.required_partition_columns,
                                *spec.entity_columns,
                            )
                            if c in combined.columns
                        )
                    )
                    interval_meta = {
                        *group_cols,
                        "raw_effective_from",
                        "effective_from",
                        "effective_to",
                        "available_date",
                    }
                    payload_cols = tuple(
                        c for c in combined.columns if c not in interval_meta
                    )
                    combined = project_and_seal_intervals(
                        combined,
                        group_columns=group_cols,
                        payload_columns=payload_cols,
                    )
                elif spec.visibility_rule == "event_available_date":
                    combined = enrich_event_lifecycle_columns(dataset_key, combined)
                final_frame = validate_and_align_frame(dataset_key, combined)
                del kept_existing, combined, effective_incoming, merged_existing
            else:
                final_frame = validated_incoming

            (
                added,
                removed,
                modified,
                latest_date,
                drift_date_range,
                sample_keys,
            ) = _compute_drift(spec, existing_aligned, final_frame)

            self._enforce_historical_tamper_breaker(
                spec=spec,
                partition_key=partition_key,
                existing_aligned=existing_aligned,
                final_frame=final_frame,
                opts=opts,
            )

            if (
                target_path.is_file()
                and existing_aligned is not None
                and opts.unlock_review == prior_review
                and added == 0
                and removed == 0
                and modified == 0
                and existing_aligned.height == final_frame.height
                and original_schema == final_frame.schema
                and (
                    unlock_verified
                    if unlock_verified is not None
                    else not validate_parquet_lineage_metadata(
                        dataset_key, pl.read_parquet_metadata(target_path)
                    )
                )
            ):
                receipt = self._try_zero_change_short_circuit(
                    spec=spec,
                    partition_key=partition_key,
                    final_frame=final_frame,
                    latest_date=latest_date,
                    eff_source=eff_source,
                    rows_fetched=frame.height,
                    opts=opts,
                    starting_revision=starting_revision,
                )
                if receipt is not None:
                    return receipt

            checksum = self._write_and_verify_parquet_atomic(
                dataset_key=dataset_key,
                partition_key=partition_key,
                final_frame=final_frame,
                review=opts.unlock_review,
                target_path=target_path,
                starting_revision=starting_revision,
            )

            generation_id = self._catalog_store.commit_lake_write(
                LakeCommitRecord(
                    dataset_key=dataset_key,
                    partition_key=partition_key,
                    wave=opts.wave or spec.wave,
                    latest_business_date=latest_date,
                    row_count=final_frame.height,
                    checksum_sha256=checksum,
                    source=eff_source,
                    status=opts.status,
                    degraded_reason=opts.degraded_reason,
                    drift_counts=(added, removed, modified),
                    drift_date_range=drift_date_range,
                    drift_sample_keys=sample_keys,
                    run_id=opts.run_id,
                    target_date=opts.target_date,
                    rows_fetched=frame.height,
                    duration_ms=opts.duration_ms,
                )
            )

        return LakeWriteReceipt(
            dataset_key=dataset_key,
            partition_key=partition_key,
            path=target_path,
            row_count=final_frame.height,
            checksum_sha256=checksum,
            lake_generation_id=generation_id,
            latest_business_date=latest_date,
            rows_added=added,
            rows_removed=removed,
            rows_modified=modified,
            source=eff_source,
            status=opts.status,
            degraded_reason=opts.degraded_reason,
        )

    def write_yearly_frame(
        self,
        dataset_key: str,
        frame: pl.DataFrame,
        *,
        source: str | None = None,
        merge_existing: bool = True,
        options: LakeWriteOptions | None = None,
    ) -> list[LakeWriteReceipt]:
        """Split a multi-year DataFrame by year and atomically commit each partition."""
        spec = get_lake_dataset_spec(dataset_key)
        if not spec.partitioned_by_year:
            return [
                self.write_partition(
                    dataset_key,
                    frame,
                    partition_key="all",
                    source=source,
                    merge_existing=merge_existing,
                    options=options,
                )
            ]
        validated = validate_and_align_frame(dataset_key, frame)
        if validated.height == 0:
            return []
        year_expr = pl.col(spec.date_column).dt.year()
        with_year = validated.with_columns(year_expr.alias("_partition_year"))
        years = sorted(
            int(y)
            for y in with_year.get_column("_partition_year")
            .drop_nulls()
            .unique()
            .to_list()
        )
        receipts: list[LakeWriteReceipt] = []
        multi_year = len(years) > 1
        for year in years:
            part = with_year.filter(pl.col("_partition_year") == year).drop(
                "_partition_year"
            )
            part_options = (
                replace(options, run_id=f"{options.run_id}:{year}")
                if multi_year and options is not None and options.run_id is not None
                else options
            )
            receipts.append(
                self.write_partition(
                    dataset_key,
                    part,
                    partition_key=str(year),
                    source=source,
                    merge_existing=merge_existing,
                    options=part_options,
                )
            )
        return receipts

    def write_dataset_frame(
        self,
        dataset_key: str,
        frame: pl.DataFrame,
        *,
        partition_key: str = "auto",
        source: str | None = None,
        merge_existing: bool | None = None,
        options: LakeWriteOptions | None = None,
    ) -> LakeWriteReceipt:
        """Route a frame to single-file or year-partitioned commits automatically."""
        eff_merge = (
            merge_existing
            if merge_existing is not None
            else (options.merge_existing if options is not None else True)
        )
        spec = get_lake_dataset_spec(dataset_key)
        if spec.partitioned_by_year and not frame.is_empty():
            receipts = self.write_yearly_frame(
                dataset_key,
                frame,
                source=source,
                merge_existing=eff_merge,
                options=options,
            )
            if receipts:
                return receipts[-1]
        resolved_key = partition_key if spec.partitioned_by_year else "all"
        return self.write_partition(
            dataset_key,
            frame,
            partition_key=resolved_key,
            source=source,
            merge_existing=eff_merge,
            options=options,
        )
