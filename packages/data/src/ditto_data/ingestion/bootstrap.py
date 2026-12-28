"""Resumable cold-start bootstrap for Data Layer v2 (quarterly staging & heal)."""

from __future__ import annotations

import calendar
import os
import tempfile
import threading
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Final, Literal
from zoneinfo import ZoneInfo

import polars as pl
from ditto_kernel.exceptions import DataError
from ditto_kernel.reference import InstrumentMasterRow
from ditto_platform.foundation import failure_detail, logger

from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.ingestion._bar_context import (
    all_bars_quarantined,
    load_dividend_ex_dates,
    load_prior_bar_frame,
)
from ditto_data.ingestion.descriptors.types import clamped_dataset_range
from ditto_data.ingestion.doctor import (
    DataLakeDoctor,
    DoctorReport,
)
from ditto_data.lake.layout import LAKE_DATASET_SPECS
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.writer import (
    LakePartitionWriter,
    LakeWriteOptions,
    LakeWriteReceipt,
)
from ditto_data.quality.lake_dq_gate import LakeDQGateService
from ditto_data.reference.store import ReferenceStore
from ditto_data.sources.tushare.proxy_probe import is_permission_denied_error
from ditto_data.sources.tushare.transport.aimd_limiter import (
    is_fatal_source_error,
    tushare_lane_cap,
)

__all__ = [
    "BootstrapFailedPartition",
    "BootstrapProgressEvent",
    "BootstrapReport",
    "BootstrapSources",
    "DataLakeBootstrap",
]

_QUARTERLY_STAGED_DATASETS: Final[frozenset[str]] = frozenset(
    {"eq_bar_daily", "etf_bar_daily"}
)
_HEAL_PASS_LANE_CAP: Final[int] = 3
_SHANGHAI_TZ: Final = ZoneInfo("Asia/Shanghai")


@dataclass(frozen=True, slots=True)
class BootstrapFailedPartition:
    """Single dataset/year partition that failed during bootstrap."""

    dataset_key: str
    year: int | None
    error: str


@dataclass(frozen=True, slots=True)
class BootstrapProgressEvent:
    """Thread-safe progress update emitted during ``DataLakeBootstrap.run()``."""

    phase: Literal[
        "calendar",
        "instruments",
        "aliases",
        "dataset",
        "heal_pass",
        "doctor",
        "done",
    ]
    dataset_key: str | None = None
    year: int | None = None
    status: Literal["running", "succeeded", "skipped", "degraded", "failed"] = "running"
    rows_written: int = 0
    detail: str | None = None


@dataclass(frozen=True, slots=True)
class BootstrapReport:
    """Summary of one Data Layer v2 resumable bootstrap execution."""

    ok: bool
    calendar_days_synced: int
    instruments_synced: int
    completed_partitions: int
    skipped_from_checkpoint: int
    duration_ms: float
    doctor_report: DoctorReport
    failed_partitions: tuple[BootstrapFailedPartition, ...] = ()
    healed_partitions: int = 0
    degraded_datasets: tuple[str, ...] = ()
    is_cancelled: bool = False


@dataclass(frozen=True, slots=True)
class BootstrapSources:
    """Injected source fetchers and target datasets for cold-start bootstrap."""

    calendar_fetcher: Callable[[], Iterable[tuple[date, bool]]]
    instrument_fetcher: Callable[[], Iterable[InstrumentMasterRow]]
    yearly_dataset_fetcher: Callable[[str, int], pl.DataFrame]
    dataset_keys: Sequence[str]
    exchange: str = "SSE"
    alias_syncer: Callable[[], int] | None = None
    quarterly_dataset_fetcher: Callable[[str, int, int], pl.DataFrame] | None = None
    full_end: date | None = None


@dataclass(frozen=True, slots=True)
class _PartitionResult:
    written_row_count: int = 0
    is_degraded: bool = False
    missing: BootstrapFailedPartition | None = None


@dataclass(slots=True)
class _BackfillRunState:
    """Mutable coordinator state shared across Pass 1 and Pass 2."""

    start_year: int
    end_year: int
    completed: set[str]
    continue_on_error: bool
    on_progress: Callable[[BootstrapProgressEvent], None] | None
    cancel_event: threading.Event | None
    failed_pass1: list[BootstrapFailedPartition] = field(default_factory=list)
    unpublished: list[BootstrapFailedPartition] = field(default_factory=list)
    degraded_datasets: set[str] = field(default_factory=set)

    def is_cancelled(self) -> bool:
        return bool(self.cancel_event is not None and self.cancel_event.is_set())


_BOOTSTRAP_COALESCE_COLUMNS: dict[str, tuple[str, ...]] = {
    "eq_margin_daily": (
        "margin_buy_balance",
        "margin_buy_amount",
        "margin_repay_amount",
        "short_sell_balance",
        "short_sell_volume",
        "short_sell_balance_shares",
        "total_margin_short_balance",
    ),
    "etf_nav_daily": (
        "unit_nav",
        "accum_nav",
        "fund_shares",
        "share_available_date",
    ),
}


def _order_partitions_for_heal(
    items: Sequence[BootstrapFailedPartition],
) -> list[BootstrapFailedPartition]:
    """Order failed partitions by criticality rank and upstream dependency order."""
    by_dataset: dict[str, list[BootstrapFailedPartition]] = {}
    for item in items:
        by_dataset.setdefault(item.dataset_key, []).append(item)

    pending = set(by_dataset.keys())
    ordered_datasets: list[str] = []
    while pending:
        ready = [
            ds
            for ds in pending
            if all(
                dep not in pending for dep in LAKE_DATASET_SPECS[ds].hard_dependencies
            )
        ]
        if not ready:
            ready = list(pending)
        ready.sort(key=lambda ds: (LAKE_DATASET_SPECS[ds].criticality_tier_rank, ds))
        chosen = ready[0]
        ordered_datasets.append(chosen)
        pending.remove(chosen)

    ordered: list[BootstrapFailedPartition] = []
    for ds in ordered_datasets:
        ordered.extend(
            sorted(
                by_dataset[ds],
                key=lambda item: -1 if item.year is None else item.year,
            )
        )
    return ordered


def _quarter_bounds(year: int, quarter: int) -> tuple[date, date]:
    start_month = (quarter - 1) * 3 + 1
    end_month = quarter * 3
    last_day = calendar.monthrange(year, end_month)[1]
    return date(year, start_month, 1), date(year, end_month, last_day)


def _atomic_write_parquet(frame: pl.DataFrame, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=target.parent,
        prefix=f".{target.name}.",
        suffix=".tmp",
    )
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        frame.write_parquet(tmp_path)
        with tmp_path.open("rb") as handle:
            os.fsync(handle.fileno())
        tmp_path.replace(target)
    finally:
        tmp_path.unlink(missing_ok=True)


class DataLakeBootstrap:
    """Resumable cold-start orchestrator persisting ``(dataset, year)`` checkpoints."""

    def __init__(
        self,
        *,
        reference_store: ReferenceStore,
        catalog_store: LakeCatalogStore,
        lake_writer: LakePartitionWriter,
        doctor: DataLakeDoctor,
        sources: BootstrapSources,
        dq_gate: LakeDQGateService | None = None,
        staging_dir: Path | None = None,
    ) -> None:
        self._reference_store = reference_store
        self._catalog_store = catalog_store
        self._writer = lake_writer
        self._doctor = doctor
        self._dq_gate = dq_gate
        self._calendar_fetcher = sources.calendar_fetcher
        self._instrument_fetcher = sources.instrument_fetcher
        self._alias_syncer = sources.alias_syncer
        self._yearly_fetcher = sources.yearly_dataset_fetcher
        self._quarterly_fetcher = sources.quarterly_dataset_fetcher
        self._dataset_keys = tuple(sources.dataset_keys)
        self._exchange = sources.exchange
        self._full_end = sources.full_end or datetime.now(_SHANGHAI_TZ).date()
        if staging_dir is not None:
            self._staging_dir: Path | None = staging_dir.expanduser()
        elif catalog_store.db_path.name != ":memory:":
            self._staging_dir = (
                catalog_store.db_path.parent.parent / "runtime" / "bootstrap_staging"
            )
        else:
            self._staging_dir = None

    def _stage_path(self, dataset_key: str, year: int, quarter: int) -> Path | None:
        if self._staging_dir is None:
            return None
        return self._staging_dir / f"{dataset_key}_{year}_Q{quarter}.parquet"

    def _clear_year_staging(self, dataset_key: str, year: int) -> None:
        for quarter in (1, 2, 3, 4):
            path = self._stage_path(dataset_key, year, quarter)
            if path is not None:
                path.unlink(missing_ok=True)

    def _clear_all_staging(self) -> None:
        if self._staging_dir is None or not self._staging_dir.is_dir():
            return
        for path in self._staging_dir.glob("*.parquet"):
            path.unlink(missing_ok=True)

    def _read_valid_staged_quarter(
        self,
        dataset_key: str,
        year: int,
        quarter: int,
        stage_file: Path,
    ) -> pl.DataFrame | None:
        """Load staged quarter iff readable and covers all expected open sessions."""
        try:
            cached = pl.read_parquet(stage_file)
        except Exception as exc:
            logger.warning(
                "Discarding corrupt bootstrap staging file and re-fetching quarter",
                event="bootstrap_staging_corrupt_discarded",
                dataset_key=dataset_key,
                year=year,
                quarter=quarter,
                path=str(stage_file),
                error=failure_detail(exc, limit=160),
            )
            stage_file.unlink(missing_ok=True)
            return None

        date_col = LAKE_DATASET_SPECS[dataset_key].date_column
        if cached.is_empty() or date_col not in cached.columns:
            stage_file.unlink(missing_ok=True)
            return None

        q_start, q_end = _quarter_bounds(year, quarter)
        effective_end = min(q_end, self._full_end)
        if effective_end >= q_start:
            expected_days = self._reference_store.list_trading_days(
                q_start, effective_end, exchange=self._exchange
            )
            if expected_days:
                present_days = set(cached.get_column(date_col).drop_nulls().to_list())
                if not set(expected_days).issubset(present_days):
                    logger.info(
                        "Discarding partial quarter staging file with missing sessions",
                        event="bootstrap_staging_partial_discarded",
                        dataset_key=dataset_key,
                        year=year,
                        quarter=quarter,
                        expected_sessions=len(expected_days),
                        present_sessions=len(present_days),
                    )
                    stage_file.unlink(missing_ok=True)
                    return None
        return cached

    def _fetch_one_quarter(
        self,
        dataset_key: str,
        year: int,
        quarter: int,
        *,
        quarterly_fetcher: Callable[[str, int, int], pl.DataFrame],
        cancel_event: threading.Event | None,
    ) -> pl.DataFrame | None:
        stage_file = self._stage_path(dataset_key, year, quarter)
        if stage_file is not None and stage_file.is_file():
            cached = self._read_valid_staged_quarter(
                dataset_key, year, quarter, stage_file
            )
            if cached is not None:
                return cached
        q_frame = quarterly_fetcher(dataset_key, year, quarter)
        if cancel_event is not None and cancel_event.is_set():
            return None
        if q_frame.is_empty():
            return None
        if stage_file is not None:
            _atomic_write_parquet(q_frame, stage_file)
        return q_frame

    def _fetch_yearly_with_quarterly_staging(
        self,
        dataset_key: str,
        year: int,
        *,
        cancel_event: threading.Event | None = None,
    ) -> pl.DataFrame:
        if (
            dataset_key not in _QUARTERLY_STAGED_DATASETS
            or self._quarterly_fetcher is None
            or self._staging_dir is None
        ):
            return self._yearly_fetcher(dataset_key, year)

        quarter_frames: list[pl.DataFrame] = []
        for quarter in (1, 2, 3, 4):
            if cancel_event is not None and cancel_event.is_set():
                return pl.DataFrame()
            q_frame = self._fetch_one_quarter(
                dataset_key,
                year,
                quarter,
                quarterly_fetcher=self._quarterly_fetcher,
                cancel_event=cancel_event,
            )
            if q_frame is not None:
                quarter_frames.append(q_frame)

        if not quarter_frames:
            return pl.DataFrame()
        if len(quarter_frames) == 1:
            return quarter_frames[0]
        return pl.concat(quarter_frames, how="vertical_relaxed")

    def _commit_frame(
        self,
        dataset_key: str,
        frame: pl.DataFrame,
        *,
        yearly: bool,
    ) -> tuple[list[LakeWriteReceipt], bool]:
        target_frame = frame
        degraded = False
        coalesce_cols = _BOOTSTRAP_COALESCE_COLUMNS.get(dataset_key)
        options: LakeWriteOptions | None = (
            LakeWriteOptions(merge_existing=True, coalesce_columns=coalesce_cols)
            if coalesce_cols is not None
            else None
        )
        if self._dq_gate is not None:
            reader = LakePartitionReader(self._writer.lake_root)
            prior_frame = load_prior_bar_frame(reader, dataset_key, frame)
            div_ex_dates = load_dividend_ex_dates(reader, dataset_key)
            gate_outcome = self._dq_gate.evaluate(
                dataset_key,
                frame,
                prior_frame=prior_frame,
                dividend_ex_dates=div_ex_dates,
            )
            target_frame = gate_outcome.frame
            if target_frame.is_empty() or all_bars_quarantined(
                dataset_key, target_frame
            ):
                return [], False
            degraded = gate_outcome.status == "degraded"
            wm_status: Literal["ready", "degraded"] = (
                "degraded" if degraded else "ready"
            )
            options = LakeWriteOptions(
                status=wm_status,
                degraded_reason=gate_outcome.degraded_reason,
                merge_existing=True,
                coalesce_columns=coalesce_cols,
            )
        if yearly:
            receipts = self._writer.write_yearly_frame(
                dataset_key,
                target_frame,
                merge_existing=True,
                options=options,
            )
            return receipts, degraded
        receipts = [
            self._writer.write_partition(
                dataset_key,
                target_frame,
                partition_key="all",
                merge_existing=True,
                options=options,
            )
        ]
        return receipts, degraded

    @staticmethod
    def _emit_progress(
        callback: Callable[[BootstrapProgressEvent], None] | None,
        event: BootstrapProgressEvent,
    ) -> None:
        if callback is None:
            return
        try:
            callback(event)
        except Exception as exc:  # pragma: no cover - defensive observer guard
            logger.warning(
                "Bootstrap progress callback raised an error",
                event="bootstrap_progress_callback_error",
                error=failure_detail(exc),
            )

    def _empty_partition(
        self, dataset_key: str, year: int | None, state: _BackfillRunState
    ) -> _PartitionResult:
        """Require positive evidence for a closed window when rows are mandatory."""
        if (
            state.is_cancelled()
            or not LAKE_DATASET_SPECS[dataset_key].require_non_empty_on_open_day
        ):
            return _PartitionResult()
        window = clamped_dataset_range(
            dataset_key,
            date(year if year is not None else state.start_year, 1, 1),
            min(
                date(year if year is not None else state.end_year, 12, 31),
                self._full_end,
            ),
        )
        if window is None:
            return _PartitionResult()
        start, end = window
        if self._reference_store.list_trading_days(start, end, exchange=self._exchange):
            error = "no published rows for open trading days"
        else:
            calendar_rows = self._reference_store.list_calendar_range(
                start, end, exchange=self._exchange
            )
            if len(calendar_rows) == (end - start).days + 1 and not any(
                row["is_open"] for row in calendar_rows
            ):
                return _PartitionResult()
            error = "trading calendar cannot confirm a closed window"
        return _PartitionResult(
            missing=BootstrapFailedPartition(
                dataset_key=dataset_key,
                year=year,
                error=error,
            )
        )

    def _execute_single_partition(
        self,
        dataset_key: str,
        *,
        year: int | None,
        state: _BackfillRunState,
    ) -> _PartitionResult:
        spec = LAKE_DATASET_SPECS[dataset_key]
        is_yearly = spec.partitioned_by_year and year is not None
        if is_yearly and year is not None:
            token = f"{dataset_key}:{year}"
            frame = self._fetch_yearly_with_quarterly_staging(
                dataset_key, year, cancel_event=state.cancel_event
            )
        else:
            token = f"{dataset_key}:all:{state.start_year}-{state.end_year}"
            frame = self._yearly_fetcher(dataset_key, state.end_year)

        if state.is_cancelled() or frame.is_empty():
            return self._empty_partition(dataset_key, year, state)

        receipts, degraded = self._commit_frame(dataset_key, frame, yearly=is_yearly)
        rows = sum(r.row_count for r in receipts)
        if not rows:
            # A staged quarter with no usable output must be fetched again.
            if year is not None and dataset_key in _QUARTERLY_STAGED_DATASETS:
                self._clear_year_staging(dataset_key, year)
            return self._empty_partition(dataset_key, year, state)
        state.completed.add(token)
        self._catalog_store.save_bootstrap_checkpoint(state.completed)
        if is_yearly and year is not None and dataset_key in _QUARTERLY_STAGED_DATASETS:
            self._clear_year_staging(dataset_key, year)
        return _PartitionResult(written_row_count=rows, is_degraded=degraded)

    def _handle_partition_error(
        self,
        dataset_key: str,
        *,
        year: int | None,
        exc: Exception,
        rows_so_far: int,
        state: _BackfillRunState,
    ) -> tuple[Literal["degraded", "deferred"], str]:
        spec = LAKE_DATASET_SPECS[dataset_key]
        if spec.auxiliary_permission_degradable and is_permission_denied_error(exc):
            detail = f"permission_denied: {failure_detail(exc)}"
            state.degraded_datasets.add(dataset_key)
            self._emit_progress(
                state.on_progress,
                BootstrapProgressEvent(
                    phase="dataset",
                    dataset_key=dataset_key,
                    year=year,
                    status="degraded",
                    rows_written=rows_so_far,
                    detail=detail,
                ),
            )
            return "degraded", detail

        can_isolate = state.continue_on_error and spec.criticality_tier in {"C2", "C3"}
        if not can_isolate or is_fatal_source_error(exc):
            self._emit_progress(
                state.on_progress,
                BootstrapProgressEvent(
                    phase="dataset",
                    dataset_key=dataset_key,
                    year=year,
                    status="failed",
                    rows_written=rows_so_far,
                    detail=failure_detail(exc),
                ),
            )
            raise exc

        state.failed_pass1.append(
            BootstrapFailedPartition(
                dataset_key=dataset_key,
                year=year,
                error=failure_detail(exc),
            )
        )
        logger.warning(
            "Isolating C2/C3 bootstrap partition failure for pass-2 healing",
            event="bootstrap_partition_deferred_to_heal",
            dataset_key=dataset_key,
            year=year,
            tier=spec.criticality_tier,
            error=failure_detail(exc, limit=200),
        )
        return "deferred", f"deferred_to_heal_pass: {failure_detail(exc)}"

    def _backfill_single_file_dataset(
        self,
        dataset_key: str,
        *,
        state: _BackfillRunState,
    ) -> int:
        token = f"{dataset_key}:all:{state.start_year}-{state.end_year}"
        if token in state.completed:
            self._emit_progress(
                state.on_progress,
                BootstrapProgressEvent(
                    phase="dataset",
                    dataset_key=dataset_key,
                    status="skipped",
                    detail="checkpoint_hit",
                ),
            )
            return 1
        try:
            result = self._execute_single_partition(dataset_key, year=None, state=state)
        except Exception as exc:
            outcome, detail = self._handle_partition_error(
                dataset_key, year=None, exc=exc, rows_so_far=0, state=state
            )
            if outcome == "deferred":
                self._emit_progress(
                    state.on_progress,
                    BootstrapProgressEvent(
                        phase="dataset",
                        dataset_key=dataset_key,
                        status="failed",
                        detail=detail,
                    ),
                )
            return 0
        detail = None
        status: Literal["failed", "degraded", "succeeded"]
        if state.is_cancelled():
            status, detail = "failed", "cancelled"
        elif result.missing is not None:
            state.unpublished.append(result.missing)
            status, detail = "failed", result.missing.error
        elif result.is_degraded:
            state.degraded_datasets.add(dataset_key)
            status = "degraded"
        else:
            status = "succeeded"
        self._emit_progress(
            state.on_progress,
            BootstrapProgressEvent(
                phase="dataset",
                dataset_key=dataset_key,
                status=status,
                rows_written=result.written_row_count,
                detail=detail,
            ),
        )
        return 0

    def _backfill_yearly_dataset(
        self,
        dataset_key: str,
        *,
        state: _BackfillRunState,
    ) -> int:
        spec = LAKE_DATASET_SPECS[dataset_key]
        skipped = 0
        total_rows = 0
        any_failed = False
        any_degraded = False
        progress_detail: str | None = None
        eff_start_year = (
            max(2007, state.start_year - 2)
            if dataset_key == "fin_statement_vintages"
            else state.start_year
        )
        for year in range(eff_start_year, state.end_year + 1):
            if state.is_cancelled():
                break
            if spec.available_from is not None and year < spec.available_from.year:
                continue
            if f"{dataset_key}:{year}" in state.completed:
                skipped += 1
                continue
            self._emit_progress(
                state.on_progress,
                BootstrapProgressEvent(
                    phase="dataset",
                    dataset_key=dataset_key,
                    year=year,
                    status="running",
                    rows_written=total_rows,
                ),
            )
            try:
                result = self._execute_single_partition(
                    dataset_key, year=year, state=state
                )
                if state.is_cancelled():
                    break
                # Empty reads remain resumable, without an extra request or a
                # checkpoint. Record gaps separately from retryable exceptions.
                if result.missing is not None:
                    state.unpublished.append(result.missing)
                    any_failed = True
                    progress_detail = result.missing.error
                total_rows += result.written_row_count
                any_degraded = any_degraded or result.is_degraded
            except Exception as exc:
                outcome, detail = self._handle_partition_error(
                    dataset_key,
                    year=year,
                    exc=exc,
                    rows_so_far=total_rows,
                    state=state,
                )
                if outcome == "degraded":
                    any_degraded = True
                    progress_detail = detail
                    break
                any_failed = True

        if state.is_cancelled():
            self._emit_progress(
                state.on_progress,
                BootstrapProgressEvent(
                    phase="dataset",
                    dataset_key=dataset_key,
                    status="failed",
                    rows_written=total_rows,
                    detail="cancelled",
                ),
            )
            return skipped

        if any_degraded:
            state.degraded_datasets.add(dataset_key)
        status: Literal["succeeded", "skipped", "degraded", "failed"] = (
            "failed"
            if any_failed
            else "degraded"
            if any_degraded
            else "skipped"
            if (total_rows == 0 and skipped > 0)
            else "succeeded"
        )
        self._emit_progress(
            state.on_progress,
            BootstrapProgressEvent(
                phase="dataset",
                dataset_key=dataset_key,
                status=status,
                rows_written=total_rows,
                detail=progress_detail,
            ),
        )
        return skipped

    def _backfill_dataset(self, dataset_key: str, *, state: _BackfillRunState) -> int:
        self._emit_progress(
            state.on_progress,
            BootstrapProgressEvent(
                phase="dataset",
                dataset_key=dataset_key,
                status="running",
            ),
        )
        if not LAKE_DATASET_SPECS[dataset_key].partitioned_by_year:
            return self._backfill_single_file_dataset(dataset_key, state=state)
        return self._backfill_yearly_dataset(dataset_key, state=state)

    def _run_heal_pass(
        self,
        state: _BackfillRunState,
    ) -> tuple[int, list[BootstrapFailedPartition]]:
        ordered = _order_partitions_for_heal(state.failed_pass1)
        healed = 0
        unresolved: list[BootstrapFailedPartition] = []
        with tushare_lane_cap(_HEAL_PASS_LANE_CAP):
            for item in ordered:
                dataset_key, year = item.dataset_key, item.year
                if state.is_cancelled():
                    unresolved.append(
                        BootstrapFailedPartition(
                            dataset_key=dataset_key,
                            year=year,
                            error="cancelled",
                        )
                    )
                    continue
                self._emit_progress(
                    state.on_progress,
                    BootstrapProgressEvent(
                        phase="heal_pass",
                        dataset_key=dataset_key,
                        year=year,
                        status="running",
                        detail="pass2_lowered_concurrency_heal",
                    ),
                )
                try:
                    result = self._execute_single_partition(
                        dataset_key, year=year, state=state
                    )
                    if state.is_cancelled():
                        unresolved.append(
                            BootstrapFailedPartition(
                                dataset_key=dataset_key,
                                year=year,
                                error="cancelled",
                            )
                        )
                        self._emit_progress(
                            state.on_progress,
                            BootstrapProgressEvent(
                                phase="heal_pass",
                                dataset_key=dataset_key,
                                year=year,
                                status="failed",
                                detail="cancelled",
                            ),
                        )
                        continue
                    if result.missing is not None:
                        raise DataError(result.missing.error)
                    healed += 1
                    if result.is_degraded:
                        state.degraded_datasets.add(dataset_key)
                    self._emit_progress(
                        state.on_progress,
                        BootstrapProgressEvent(
                            phase="heal_pass",
                            dataset_key=dataset_key,
                            year=year,
                            status="degraded" if result.is_degraded else "succeeded",
                            rows_written=result.written_row_count,
                            detail="healed_on_pass2",
                        ),
                    )
                except Exception as exc:
                    unresolved.append(
                        BootstrapFailedPartition(
                            dataset_key=dataset_key,
                            year=year,
                            error=failure_detail(exc),
                        )
                    )
                    self._emit_progress(
                        state.on_progress,
                        BootstrapProgressEvent(
                            phase="heal_pass",
                            dataset_key=dataset_key,
                            year=year,
                            status="failed",
                            detail=failure_detail(exc),
                        ),
                    )
        return healed, unresolved

    def run(
        self,
        *,
        start_year: int,
        end_year: int,
        reset_checkpoint: bool = False,
        continue_on_error: bool = True,
        raise_on_unresolved: bool = True,
        on_progress: Callable[[BootstrapProgressEvent], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> BootstrapReport:
        """Execute resumable 4-phase cold-start bootstrap with 2-pass healing."""
        if end_year < start_year:
            msg = f"end_year ({end_year}) must be >= start_year ({start_year})"
            raise DataError(msg)
        started = time.monotonic()

        if reset_checkpoint:
            self._catalog_store.clear_bootstrap_checkpoint()
            self._clear_all_staging()
            completed: set[str] = set()
        else:
            completed = self._catalog_store.load_bootstrap_checkpoint()

        state = _BackfillRunState(
            start_year=start_year,
            end_year=end_year,
            completed=completed,
            continue_on_error=continue_on_error,
            on_progress=on_progress,
            cancel_event=cancel_event,
        )

        # Phase 1: Trading calendar
        self._emit_progress(
            on_progress, BootstrapProgressEvent(phase="calendar", status="running")
        )
        cal_count = self._reference_store.upsert_trading_calendar(
            self._exchange, self._calendar_fetcher()
        )
        self._emit_progress(
            on_progress,
            BootstrapProgressEvent(
                phase="calendar", status="succeeded", rows_written=cal_count
            ),
        )

        # Phase 2: Instrument master & BSE code aliases
        self._emit_progress(
            on_progress, BootstrapProgressEvent(phase="instruments", status="running")
        )
        inst_count = self._reference_store.upsert_instruments(
            self._instrument_fetcher()
        )
        self._emit_progress(
            on_progress,
            BootstrapProgressEvent(
                phase="instruments", status="succeeded", rows_written=inst_count
            ),
        )
        if self._alias_syncer is not None:
            self._emit_progress(
                on_progress, BootstrapProgressEvent(phase="aliases", status="running")
            )
            alias_count = self._alias_syncer()
            self._emit_progress(
                on_progress,
                BootstrapProgressEvent(
                    phase="aliases", status="succeeded", rows_written=alias_count
                ),
            )

        # Phase 3: Resumable yearly backfill (Pass 1)
        skipped_count = 0
        for dataset_key in self._dataset_keys:
            if state.is_cancelled():
                break
            skipped_count += self._backfill_dataset(dataset_key, state=state)

        # Phase 3b: Pass 2 lowered-concurrency healing for isolated C2/C3 failures
        healed_partitions = 0
        unresolved_failures: list[BootstrapFailedPartition] = []
        if state.failed_pass1 and not state.is_cancelled():
            healed_partitions, unresolved_failures = self._run_heal_pass(state)
        is_cancelled = state.is_cancelled()

        # A first-pass empty read alone remains resumable. If healing failed,
        # the exception needs to identify every gap, including initial empties.
        heal_failed = bool(unresolved_failures)
        unresolved_failures.extend(state.unpublished)
        if heal_failed and raise_on_unresolved and not is_cancelled:
            summary = ", ".join(
                f"{item.dataset_key}:{item.year or 'all'} ({item.error})"
                for item in unresolved_failures
            )
            msg = (
                f"Bootstrap finished with {len(unresolved_failures)} unresolved "
                f"failed partition(s) after pass-2 healing: {summary}"
            )
            raise DataError(msg)

        # Phase 4: Run doctor verification
        self._emit_progress(
            on_progress, BootstrapProgressEvent(phase="doctor", status="running")
        )
        doctor_report = self._doctor.run()
        self._emit_progress(
            on_progress,
            BootstrapProgressEvent(
                phase="done",
                status="succeeded"
                if (doctor_report.ok and not unresolved_failures and not is_cancelled)
                else "failed",
            ),
        )
        return BootstrapReport(
            ok=doctor_report.ok and not unresolved_failures and not is_cancelled,
            calendar_days_synced=cal_count,
            instruments_synced=inst_count,
            completed_partitions=len(state.completed),
            skipped_from_checkpoint=skipped_count,
            duration_ms=(time.monotonic() - started) * 1000.0,
            doctor_report=doctor_report,
            failed_partitions=tuple(unresolved_failures),
            healed_partitions=healed_partitions,
            degraded_datasets=tuple(sorted(state.degraded_datasets)),
            is_cancelled=is_cancelled,
        )
