"""Decoupled 4-wave Data Layer v2 ingestion scheduler with fault isolation."""

from __future__ import annotations

import contextvars
import inspect
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor, wait
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Final, Literal, Protocol, Self

import polars as pl
from ditto_kernel.exceptions import DataError
from ditto_kernel.reference import ReferenceReaderPort
from ditto_platform.foundation import logger
from ditto_platform.foundation.storage.workstation_backup import (
    WorkstationBackupReceipt,
    WorkstationBackupService,
)

from ditto_data.catalog.lake_catalog_store import (
    DQAnomalyInput,
    IngestionRunInput,
    LakeCatalogStore,
)
from ditto_data.ingestion.guards import (
    EmptySuspectError,
    EmptySuspectRetryConfig,
    run_with_empty_suspect_retries,
)
from ditto_data.ingestion.signal_gate import (
    evaluate_cross_wave_signal_gate,
)
from ditto_data.ingestion.waves import WAVE_DEFINITIONS, WaveName
from ditto_data.lake.corporate_events import filter_implemented_etf_dividends
from ditto_data.lake.layout import LAKE_DATASET_SPECS
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.schemas import LAKE_SCHEMAS
from ditto_data.lake.writer import (
    LakePartitionWriter,
    LakeWriteOptions,
    LakeWriteReceipt,
)
from ditto_data.quality.lake_dq_gate import (
    LakeDQEvaluationOptions,
    LakeDQGateError,
    LakeDQGateService,
)

__all__ = [
    "CapitalChangeFetcherPort",
    "CapitalChangeRecordPort",
    "DataLakeWaveScheduler",
    "WaveRunReport",
    "WaveSchedulerHooks",
    "WaveTaskOutcome",
    "WaveTaskPayload",
]


class CapitalChangeRecordPort(Protocol):
    """Application-layer structural port for one category-1 dividend record."""

    @property
    def ts_code(self) -> str:
        """Canonical Tushare symbol code."""
        ...

    @property
    def ex_date(self) -> date:
        """Ex-dividend date."""
        ...

    @property
    def cash_per_10_shares(self) -> float:
        """Cash dividend per 10 shares (pre-tax)."""
        ...


class CapitalChangeFetcherPort(Protocol):
    """Application-layer port for weekly cross-source dividend reconciliation."""

    def fetch_capital_changes(
        self,
        symbols: Sequence[str],
    ) -> Sequence[CapitalChangeRecordPort]:
        """Fetch category-1 capital change records for ``symbols``."""
        ...


type TaskOutcomeStatus = Literal[
    "success", "degraded", "empty_suspect", "failed", "skipped"
]

_WEEKDAY_SATURDAY: Final[int] = 5
_DEFAULT_EMPTY_SUSPECT_MAX_ATTEMPTS: Final[int] = 3
_DEFAULT_EMPTY_SUSPECT_BACKOFF_SECONDS: Final[float] = 1.0
_BASELINE_RUN_SCAN_LIMIT: Final[int] = 20
_DEFAULT_MAX_WAVE_WORKERS: Final[int] = 3

# Explicit intra-wave topological edges (dataset -> upstream datasets in same wave).
_INTRA_WAVE_DEPENDENCIES: Final[dict[str, tuple[str, ...]]] = {
    "eq_bar_daily": ("corp_dividend_events",),
    "eq_valuation_daily": ("eq_bar_daily",),
    "etf_bar_daily": ("etf_dividend_events",),
    "fin_metric_vintages": ("fin_statement_vintages",),
    "fut_index_basis_daily": ("idx_bar_daily",),
    "idx_valuation_daily": ("idx_bar_daily",),
}

# local-206 B20: daily-published datasets that must never record 0 rows as
# ``success`` on an open trading day.
_DAILY_NON_EMPTY_DATASETS: Final[frozenset[str]] = frozenset(
    {
        "eq_bar_daily",
        "eq_valuation_daily",
        "eq_moneyflow_daily",
        "eq_chip_distribution_daily",
        "etf_bar_daily",
        "idx_bar_daily",
        "idx_valuation_daily",
        "rate_cn_yield_daily",
        "fut_index_basis_daily",
        "eq_limit_hit_daily",
        "eq_dragon_tiger_seat_daily",
        "idx_sector_moneyflow_daily",
        "eq_margin_daily",
    }
)


class _OptionalSkipSignal(DataError):
    """Internal control-flow signal when a retry attempt degrades to optional_skip."""

    def __init__(self, payload: WaveTaskPayload) -> None:
        super().__init__("optional_skip")
        self.payload = payload


@dataclass(frozen=True, slots=True)
class WaveTaskPayload:
    """Data batch returned by one injected dataset fetch handler."""

    frame: pl.DataFrame
    partition_key: str
    source: str = "tushare"
    degraded_reason: str | None = None
    optional_skip: bool = False
    replace_window: tuple[str, date, date] | None = None
    merge_existing: bool = True
    coalesce_columns: tuple[str, ...] | None = None


@dataclass(frozen=True, slots=True)
class WaveTaskOutcome:
    """Execution receipt for a single dataset within a wave run."""

    dataset_key: str
    status: TaskOutcomeStatus
    rows_fetched: int
    rows_written: int
    duration_ms: float
    generation_id: int | None = None
    error_message: str | None = None


@dataclass(frozen=True, slots=True)
class WaveRunReport:
    """Complete structured outcome of one decoupled wave run."""

    wave: WaveName
    target_date: date
    started_at: str
    finished_at: str
    duration_ms: float
    outcomes: tuple[WaveTaskOutcome, ...]
    failed_datasets: tuple[str, ...]
    skipped_datasets: tuple[str, ...]
    triggered_downstream_signal: bool = False
    degraded_signal_datasets: tuple[str, ...] = ()
    blocked_tier1_datasets: tuple[str, ...] = ()
    backup_created: bool = False
    backup_path: str | None = None
    backup_status: str | None = None
    backup_error: str | None = None


@dataclass(frozen=True, slots=True)
class WaveSchedulerHooks:
    """Optional PR-2/Batch-C lifecycle hooks and signal-gate callbacks."""

    wave_dataset_handlers: (
        Mapping[tuple[str, str], Callable[[date], WaveTaskPayload]] | None
    ) = None
    on_refresh_master: Callable[[date], tuple[int, int]] | None = None
    on_weekly_dividend_reconcile: Callable[[date], object] | None = None
    on_weekly_dual_source_audit: Callable[[date], object] | None = None
    on_monthly_calendar_refresh: Callable[[date], object] | None = None
    active_strategy_datasets_resolver: Callable[[], frozenset[str]] | None = None
    is_eod_signal_emitted: Callable[[date], bool] | None = None
    on_tier2_degraded_alert: Callable[[date, tuple[str, ...]], None] | None = None
    refetch_instrument: Callable[[str], pl.DataFrame] | None = None
    etf_refetch_instrument: Callable[[str], pl.DataFrame] | None = None
    wave_context_factory: Callable[[], AbstractContextManager[object]] | None = None
    dq_gate: LakeDQGateService | None = None
    max_workers: int = _DEFAULT_MAX_WAVE_WORKERS


class DataLakeWaveScheduler:
    """Orchestrates Wave 4/1/2/3/weekly/monthly with per-dataset fault isolation."""

    def __init__(
        self,
        *,
        reference_store: ReferenceReaderPort,
        catalog_store: LakeCatalogStore,
        lake_writer: LakePartitionWriter,
        task_handlers: Mapping[str, Callable[[date], WaveTaskPayload]],
        lake_reader: LakePartitionReader | None = None,
        backup_service: WorkstationBackupService
        | Callable[[], WorkstationBackupReceipt]
        | None = None,
        on_eod_signal_ready: Callable[..., object] | None = None,
    ) -> None:
        self._reference_store = reference_store
        self._catalog_store = catalog_store
        self._writer = lake_writer
        self._reader = lake_reader
        self._handlers = dict(task_handlers)
        self._wave_dataset_handlers: dict[
            tuple[str, str], Callable[[date], WaveTaskPayload]
        ] = {}
        self._backup = backup_service
        self._on_eod_signal_ready = on_eod_signal_ready
        self._custom_dq_gate = False
        self._dq_gate = LakeDQGateService(
            catalog_store=catalog_store,
            reference_store=reference_store,
        )
        self._on_refresh_master: Callable[[date], tuple[int, int]] | None = None
        self._on_weekly_dividend_reconcile: Callable[[date], object] | None = None
        self._on_weekly_dual_source_audit: Callable[[date], object] | None = None
        self._on_monthly_calendar_refresh: Callable[[date], object] | None = None
        self._wave_context_factory: (
            Callable[[], AbstractContextManager[object]] | None
        ) = None
        self._max_workers: int = _DEFAULT_MAX_WAVE_WORKERS
        self._active_strategy_datasets_resolver: Callable[[], frozenset[str]] | None = (
            None
        )
        self._is_eod_signal_emitted: Callable[[date], bool] | None = None
        self._on_tier2_degraded_alert: (
            Callable[[date, tuple[str, ...]], None] | None
        ) = None
        self._emitted_signal_dates: set[date] = set()
        self._empty_suspect_max_attempts = _DEFAULT_EMPTY_SUSPECT_MAX_ATTEMPTS
        self._empty_suspect_backoff_seconds = _DEFAULT_EMPTY_SUSPECT_BACKOFF_SECONDS

    def with_hooks(self, hooks: WaveSchedulerHooks) -> Self:
        """Attach optional master-refresh, wave-override, reconcile, and gate hooks."""
        self._wave_dataset_handlers = dict(hooks.wave_dataset_handlers or {})
        self._on_refresh_master = hooks.on_refresh_master
        self._on_weekly_dividend_reconcile = hooks.on_weekly_dividend_reconcile
        self._on_weekly_dual_source_audit = hooks.on_weekly_dual_source_audit
        self._on_monthly_calendar_refresh = hooks.on_monthly_calendar_refresh
        self._wave_context_factory = hooks.wave_context_factory
        if hooks.dq_gate is not None:
            self._custom_dq_gate = True
            self._dq_gate = hooks.dq_gate
        self._max_workers = max(1, int(hooks.max_workers))
        self._active_strategy_datasets_resolver = (
            hooks.active_strategy_datasets_resolver
        )
        self._is_eod_signal_emitted = hooks.is_eod_signal_emitted
        self._on_tier2_degraded_alert = hooks.on_tier2_degraded_alert
        if (
            hooks.refetch_instrument is not None
            or hooks.etf_refetch_instrument is not None
        ) and not self._custom_dq_gate:
            self._dq_gate = LakeDQGateService(
                catalog_store=self._catalog_store,
                reference_store=self._reference_store,
                refetch_instrument=hooks.refetch_instrument,
                etf_refetch_instrument=hooks.etf_refetch_instrument,
            )
        return self

    def with_empty_suspect_policy(
        self,
        *,
        max_attempts: int = _DEFAULT_EMPTY_SUSPECT_MAX_ATTEMPTS,
        backoff_seconds: float = _DEFAULT_EMPTY_SUSPECT_BACKOFF_SECONDS,
    ) -> Self:
        """Configure ``EMPTY_SUSPECT`` retry attempts and backoff seconds."""
        self._empty_suspect_max_attempts = max(1, max_attempts)
        self._empty_suspect_backoff_seconds = max(0.0, backoff_seconds)
        return self

    def _is_open_trading_day(self, target_date: date) -> bool:
        try:
            return self._reference_store.is_trading_day(target_date)
        except LookupError:
            return target_date.weekday() < _WEEKDAY_SATURDAY

    def _single_day_baseline_rows(self, dataset_key: str) -> int | None:
        for run in self._catalog_store.list_ingestion_runs(
            dataset_key=dataset_key, limit=_BASELINE_RUN_SCAN_LIMIT
        ):
            if run.status in {"success", "degraded"} and run.rows_fetched > 0:
                return run.rows_fetched
        return None

    def _resolve_fetch_date(
        self,
        dataset_key: str,
        *,
        target_date: date,
        effective_wave: str,
    ) -> tuple[date, bool]:
        """Resolve fetch date and whether pre-open wave skips EMPTY_SUSPECT."""
        spec = LAKE_DATASET_SPECS[dataset_key]
        is_pre_open_post_close_refresh = (
            effective_wave == "wave4" and spec.wave != "wave4"
        )
        if is_pre_open_post_close_refresh and spec.high_cardinality_daily:
            try:
                prev_day = self._reference_store.prev_trading_day(target_date)
            except LookupError:
                return target_date, True
            return prev_day, True
        return target_date, is_pre_open_post_close_refresh

    def _invoke_wave4_etf_reread(
        self,
        *,
        handler: Callable[[date], WaveTaskPayload],
        target_date: date,
    ) -> WaveTaskPayload:
        """Re-read the previous 3 trading days for ``etf_nav_daily`` in Wave 4."""
        if ("wave4", "etf_nav_daily") in self._wave_dataset_handlers:
            return self._wave_dataset_handlers[("wave4", "etf_nav_daily")](target_date)
        try:
            prev_day = self._reference_store.prev_trading_day(target_date)
            start_day = self._reference_store.offset_trading_days(prev_day, -2)
            sessions = self._reference_store.list_trading_days(start_day, prev_day)
        except LookupError:
            try:
                sessions = [self._reference_store.prev_trading_day(target_date)]
            except LookupError:
                sessions = [target_date]
        if not sessions:
            sessions = [target_date]
        payloads = [handler(day) for day in sessions]
        non_empty = [p.frame for p in payloads if not p.frame.is_empty()]
        last = payloads[-1]
        if not non_empty:
            return WaveTaskPayload(
                frame=last.frame,
                partition_key=last.partition_key,
                source=last.source,
                degraded_reason=None,
                optional_skip=True,
            )
        combined = (
            non_empty[0]
            if len(non_empty) == 1
            else pl.concat(non_empty, how="diagonal_relaxed").unique(
                subset=["instrument_id", "trade_date"], keep="last"
            )
        )
        return WaveTaskPayload(
            frame=combined,
            partition_key=str(sessions[-1].year),
            source=last.source,
            degraded_reason=last.degraded_reason,
            optional_skip=False,
        )

    def _enforce_empty_result_guard(
        self,
        dataset_key: str,
        *,
        payload: WaveTaskPayload,
        target_date: date,
        is_pre_open_refresh: bool,
    ) -> None:
        """Fail closed on empty fetches when master is empty or open-day daily table."""
        if not payload.frame.is_empty() or payload.optional_skip:
            return
        spec = LAKE_DATASET_SPECS[dataset_key]
        schema = LAKE_SCHEMAS.get(dataset_key, {})
        if "instrument_id" in schema and not self._reference_store.list_instruments():
            raise EmptySuspectError(
                dataset_key=dataset_key,
                target_date=target_date,
                row_count=0,
                baseline_row_count=None,
                reason="empty_instrument_master",
                source=payload.source,
            )
        if (
            not spec.high_cardinality_daily
            and not is_pre_open_refresh
            and dataset_key in _DAILY_NON_EMPTY_DATASETS
            and self._is_open_trading_day(target_date)
        ):
            raise EmptySuspectError(
                dataset_key=dataset_key,
                target_date=target_date,
                row_count=0,
                baseline_row_count=self._single_day_baseline_rows(dataset_key),
                reason="zero_rows_not_published_on_open_trading_day",
                source=payload.source,
            )

    def _invoke_handler_guarded(
        self,
        dataset_key: str,
        *,
        handler: Callable[[date], WaveTaskPayload],
        target_date: date,
        effective_wave: str,
    ) -> WaveTaskPayload:
        spec = LAKE_DATASET_SPECS[dataset_key]
        if effective_wave == "wave4" and dataset_key == "etf_nav_daily":
            first = self._invoke_wave4_etf_reread(
                handler=handler, target_date=target_date
            )
            if first.frame.is_empty():
                return WaveTaskPayload(
                    frame=first.frame,
                    partition_key=first.partition_key,
                    source=first.source,
                    degraded_reason=None,
                    optional_skip=True,
                )
            return first
        fetch_date, is_pre_open_refresh = self._resolve_fetch_date(
            dataset_key, target_date=target_date, effective_wave=effective_wave
        )
        first = handler(fetch_date)
        if is_pre_open_refresh and first.frame.is_empty():
            return WaveTaskPayload(
                frame=first.frame,
                partition_key=first.partition_key,
                source=first.source,
                degraded_reason=None,
                optional_skip=True,
            )
        if (
            not spec.high_cardinality_daily
            or first.optional_skip
            or is_pre_open_refresh
        ):
            self._enforce_empty_result_guard(
                dataset_key,
                payload=first,
                target_date=target_date,
                is_pre_open_refresh=is_pre_open_refresh,
            )
            return first

        last_payload: list[WaveTaskPayload] = [first]
        used_first = False

        def _attempt_fetch() -> pl.DataFrame:
            nonlocal used_first
            if not used_first:
                used_first = True
                return first.frame
            batch = handler(fetch_date)
            if batch.optional_skip:
                raise _OptionalSkipSignal(batch)
            last_payload[0] = batch
            return batch.frame

        try:
            run_with_empty_suspect_retries(
                _attempt_fetch,
                config=EmptySuspectRetryConfig(
                    dataset_key=dataset_key,
                    wave=effective_wave,
                    target_date=target_date,
                    baseline_row_count=self._single_day_baseline_rows(dataset_key),
                    is_open_trading_day=self._is_open_trading_day(target_date),
                    source=first.source,
                    high_cardinality_daily=True,
                    max_attempts=self._empty_suspect_max_attempts,
                    backoff_seconds=self._empty_suspect_backoff_seconds,
                ),
                catalog_store=self._catalog_store,
            )
        except _OptionalSkipSignal as skip_sig:
            return skip_sig.payload
        return last_payload[0]

    def _record_optional_skip(
        self,
        dataset_key: str,
        *,
        payload: WaveTaskPayload,
        target_date: date,
        effective_wave: str,
        elapsed_ms: float,
    ) -> WaveTaskOutcome:
        is_pre_open_noop = (
            effective_wave == "wave4"
            and LAKE_DATASET_SPECS[dataset_key].wave != "wave4"
            and payload.degraded_reason is None
        )
        reason = payload.degraded_reason or (
            "pre_open_refresh_noop" if is_pre_open_noop else "optional_skip"
        )
        self._catalog_store.record_ingestion_run(
            IngestionRunInput(
                wave=effective_wave,
                dataset_key=dataset_key,
                target_date=target_date,
                status="skipped",
                source=payload.source,
                rows_fetched=0,
                rows_written=0,
                duration_ms=elapsed_ms,
                error_message=reason,
                update_watermark_status=None if is_pre_open_noop else "optional_skip",
                optional_skip=not is_pre_open_noop,
            )
        )
        if payload.degraded_reason:
            self._catalog_store.record_dq_anomaly(
                DQAnomalyInput(
                    dataset_key=dataset_key,
                    trade_date=target_date,
                    severity="L3_DEGRADE_WITH_BADGE",
                    rule_code="OPTIONAL_SKIP_DEGRADED",
                    reason=payload.degraded_reason,
                    disposition="open",
                )
            )
        return WaveTaskOutcome(
            dataset_key=dataset_key,
            status="skipped",
            rows_fetched=0,
            rows_written=0,
            duration_ms=elapsed_ms,
            error_message=reason,
        )

    def _load_dividend_ex_dates_for_gate(self, dataset_key: str) -> pl.DataFrame | None:
        div_key = (
            "corp_dividend_events"
            if dataset_key == "eq_bar_daily"
            else ("etf_dividend_events" if dataset_key == "etf_bar_daily" else None)
        )
        if div_key is None:
            return None
        reader = self._resolve_lake_reader()
        if reader is None or "all" not in reader.list_partitions(div_key):
            return None
        part = reader.read_partition(div_key, "all")
        if part.is_empty() or not {"instrument_id", "ex_date"}.issubset(part.columns):
            return None
        if div_key == "etf_dividend_events" and (
            "stage" in part.columns or "div_proc" in part.columns
        ):
            part = filter_implemented_etf_dividends(part)
        return part.select("instrument_id", "ex_date").drop_nulls()

    def _commit_frame(
        self,
        dataset_key: str,
        frame: pl.DataFrame,
        *,
        partition_key: str,
        options: LakeWriteOptions,
    ) -> LakeWriteReceipt:
        return self._writer.write_dataset_frame(
            dataset_key,
            frame,
            partition_key=partition_key,
            merge_existing=options.merge_existing,
            options=options,
        )

    def _resolve_lake_reader(self) -> LakePartitionReader | None:
        if self._reader is not None:
            return self._reader
        raw_root = getattr(self._writer, "lake_root", None) or getattr(
            self._writer, "_lake_root", None
        )
        if isinstance(raw_root, Path):
            return LakePartitionReader(raw_root)
        return None

    @staticmethod
    def _min_incoming_trade_date(incoming: pl.DataFrame) -> date | None:
        if incoming.is_empty() or "trade_date" not in incoming.columns:
            return None
        dates_series = incoming.get_column("trade_date")
        if dates_series.dtype == pl.String:
            dates_series = dates_series.str.to_date(strict=False)
        non_null = dates_series.drop_nulls()
        if non_null.len() == 0:
            return None
        min_raw = non_null.min()
        return min_raw if isinstance(min_raw, date) else None

    @staticmethod
    def _incoming_instrument_ids(incoming: pl.DataFrame) -> set[int] | None:
        if "instrument_id" not in incoming.columns:
            return None
        return {
            int(iid)
            for iid in incoming.get_column("instrument_id")
            .drop_nulls()
            .unique()
            .to_list()
        }

    @staticmethod
    def _latest_prior_in_partition(
        part_df: pl.DataFrame,
        *,
        cutoff_date: date,
        target_ids: set[int] | None,
    ) -> pl.DataFrame | None:
        if part_df.is_empty() or "trade_date" not in part_df.columns:
            return None
        filtered = part_df.filter(pl.col("trade_date") < cutoff_date)
        if target_ids is not None and "instrument_id" in filtered.columns:
            filtered = filtered.filter(pl.col("instrument_id").is_in(list(target_ids)))
        if "close" in filtered.columns:
            filtered = filtered.filter(
                pl.col("close").is_not_null() & (pl.col("close") > 0.0)
            )
        adj_col = "adj_factor" if "adj_factor" in filtered.columns else None
        if adj_col is not None:
            filtered = filtered.filter(
                pl.col(adj_col).is_not_null() & (pl.col(adj_col) > 0.0)
            )
        if filtered.is_empty():
            return None
        return (
            filtered.sort(["instrument_id", "trade_date"])
            .group_by("instrument_id", maintain_order=True)
            .tail(1)
        )

    def _load_prior_bar_frame(
        self,
        dataset_key: str,
        incoming: pl.DataFrame,
    ) -> pl.DataFrame | None:
        if dataset_key not in {"eq_bar_daily", "etf_bar_daily"}:
            return None
        min_date = self._min_incoming_trade_date(incoming)
        reader = self._resolve_lake_reader()
        if min_date is None or reader is None:
            return None

        candidate_parts = [
            part
            for part in reversed(reader.list_partitions(dataset_key))
            if part.isdigit() and int(part) <= min_date.year
        ]
        remaining_ids = self._incoming_instrument_ids(incoming)
        prior_frames: list[pl.DataFrame] = []
        for part_key in candidate_parts[:2]:
            latest_part = self._latest_prior_in_partition(
                reader.read_partition(dataset_key, part_key),
                cutoff_date=min_date,
                target_ids=remaining_ids,
            )
            if latest_part is None:
                continue
            prior_frames.append(latest_part)
            if remaining_ids is None:
                break
            remaining_ids -= {
                int(iid) for iid in latest_part.get_column("instrument_id").to_list()
            }
            if not remaining_ids:
                break

        if not prior_frames:
            return None
        combined = (
            prior_frames[0] if len(prior_frames) == 1 else pl.concat(prior_frames)
        )
        return (
            combined.sort(["instrument_id", "trade_date"])
            .group_by("instrument_id", maintain_order=True)
            .tail(1)
        )

    def _resolve_wave_datasets(
        self,
        wave: WaveName,
        only_datasets: tuple[str, ...] | None,
        *,
        target_date: date | None = None,
        force: bool = False,
    ) -> list[str]:
        spec = WAVE_DEFINITIONS[wave]
        target_datasets = (
            list(spec.datasets) if only_datasets is None else list(only_datasets)
        )
        watermarks = {
            wm.dataset_key: wm for wm in self._catalog_store.list_watermarks()
        }
        if spec.retries_failed_daily and only_datasets is None:
            for wm in watermarks.values():
                if (
                    wm.status in {"failed", "empty_suspect"}
                    and wm.dataset_key in self._handlers
                    and wm.dataset_key not in target_datasets
                    and (
                        target_date is None
                        or wm.latest_business_date is None
                        or wm.latest_business_date < target_date
                    )
                ):
                    target_datasets.append(wm.dataset_key)
        # local-214 D2.5: On retry of a partially failed wave for target_date,
        # skip datasets already succeeded on target_date with watermark >= target_date.
        if only_datasets is None and target_date is not None and not force:
            runs = self._catalog_store.list_ingestion_runs(wave=wave, limit=200)
            latest_by_ds: dict[str, str] = {}
            for run in runs:
                if run.target_date != target_date:
                    continue
                latest_by_ds.setdefault(run.dataset_key, run.status)
            has_prior_failure = any(
                st in {"failed", "empty_suspect"} for st in latest_by_ds.values()
            )
            if has_prior_failure:
                filtered: list[str] = []
                for ds in target_datasets:
                    prev_st = latest_by_ds.get(ds)
                    wm = watermarks.get(ds)
                    already_settled = (
                        prev_st in {"success", "degraded", "skipped"}
                        and wm is not None
                        and wm.status in {"ready", "degraded", "optional_skip"}
                        and wm.latest_business_date is not None
                        and wm.latest_business_date >= target_date
                    )
                    if not already_settled:
                        filtered.append(ds)
                target_datasets = filtered
        return target_datasets

    def _has_eod_signal_been_emitted(self, target_date: date) -> bool:
        if target_date in self._emitted_signal_dates:
            return True
        if self._is_eod_signal_emitted is not None:
            try:
                return bool(self._is_eod_signal_emitted(target_date))
            except Exception:
                return False
        return False

    def _trigger_eod_signal(
        self,
        target_date: date,
        *,
        degraded_datasets: tuple[str, ...] = (),
    ) -> bool:
        if self._on_eod_signal_ready is None:
            return False
        try:
            sig = inspect.signature(self._on_eod_signal_ready)
            if "degraded_datasets" in sig.parameters:
                self._on_eod_signal_ready(
                    target_date, degraded_datasets=degraded_datasets
                )
            else:
                self._on_eod_signal_ready(target_date)
            self._emitted_signal_dates.add(target_date)
            if degraded_datasets:
                self._catalog_store.record_dq_anomaly(
                    DQAnomalyInput(
                        dataset_key="eod_signal",
                        trade_date=target_date,
                        severity="L3_DEGRADE_WITH_BADGE",
                        rule_code="EOD_SIGNAL_TIER2_DEGRADED",
                        reason=(
                            "EOD signal emitted with degraded Tier 2 datasets: "
                            + ", ".join(degraded_datasets)
                        ),
                        disposition="open",
                    )
                )
                if self._on_tier2_degraded_alert is not None:
                    try:
                        self._on_tier2_degraded_alert(target_date, degraded_datasets)
                    except Exception as alert_exc:
                        logger.warning(
                            "Tier 2 degraded signal alert dispatch failed",
                            event="eod_signal_tier2_alert_error",
                            error=str(alert_exc),
                        )
            return True
        except Exception as exc:
            logger.warning(
                "Wave2/3 EOD signal callback failed",
                event="wave2_eod_signal_error",
                error=str(exc),
            )
            return False

    def _run_wave_backup(
        self,
    ) -> tuple[bool, str | None, str | None, str | None]:
        backup = self._backup
        if backup is None:
            return False, None, None, None
        try:
            ws_receipt = (
                backup.backup(profile="core")
                if isinstance(backup, WorkstationBackupService)
                else backup()
            )
            return (
                ws_receipt.succeeded,
                str(ws_receipt.archive_path) if ws_receipt.archive_path else None,
                ws_receipt.status,
                ws_receipt.error,
            )
        except Exception as exc:
            logger.warning(
                "Wave3 tiered workstation hot backup failed",
                event="wave3_backup_error",
                error=str(exc),
            )
            return False, None, "failed", str(exc)

    def _maybe_refresh_master(
        self,
        *,
        wave: WaveName,
        target_date: date,
        only_datasets: tuple[str, ...] | None,
    ) -> bool:
        """Run daily Wave 1 master/alias refresh; return False on empty-master abort."""
        if (
            wave != "wave1"
            or only_datasets is not None
            or self._on_refresh_master is None
        ):
            return True
        try:
            self._on_refresh_master(target_date)
        except Exception as exc:
            detail = f"{type(exc).__name__}: {exc}"
            logger.warning(
                "Wave1 daily master & alias refresh failed",
                event="wave1_master_refresh_failed",
                target_date=target_date.isoformat(),
                error=detail,
            )
            self._catalog_store.record_dq_anomaly(
                DQAnomalyInput(
                    dataset_key="instrument_master",
                    trade_date=target_date,
                    severity="L3_DEGRADE_WITH_BADGE",
                    rule_code="MASTER_REFRESH_FAILED",
                    reason=detail,
                    disposition="open",
                )
            )
            if not self._reference_store.list_instruments():
                return False
        return True

    def _evaluate_and_dispatch_eod_signal(
        self,
        *,
        wave: WaveName,
        target_date: date,
        outcomes: list[WaveTaskOutcome],
    ) -> tuple[bool, tuple[str, ...], tuple[str, ...]]:
        """Evaluate cross-wave Tier 1/2 gate and dispatch Wave 2 or Wave 3 recovery."""
        spec = WAVE_DEFINITIONS[wave]
        if not (spec.triggers_eod_signal or spec.can_recover_eod_signal):
            return False, (), ()
        active_strategy_deps = (
            self._active_strategy_datasets_resolver()
            if self._active_strategy_datasets_resolver is not None
            else frozenset()
        )
        gate = evaluate_cross_wave_signal_gate(
            target_date=target_date,
            catalog_store=self._catalog_store,
            registered_datasets=frozenset(self._handlers),
            current_wave_statuses={item.dataset_key: item.status for item in outcomes},
            active_strategy_datasets=active_strategy_deps,
        )
        triggered_signal = False
        if spec.triggers_eod_signal:
            if gate.can_trigger:
                triggered_signal = self._trigger_eod_signal(
                    target_date, degraded_datasets=gate.degraded_tier2_datasets
                )
            else:
                logger.warning(
                    "Wave2 EOD signal blocked by Tier 1 datasets",
                    event="wave2_eod_signal_blocked_tier1",
                    target_date=target_date.isoformat(),
                    blocked_tier1=list(gate.blocked_tier1_datasets),
                )
        elif (
            spec.can_recover_eod_signal
            and gate.can_trigger
            and not self._has_eod_signal_been_emitted(target_date)
        ):
            triggered_signal = self._trigger_eod_signal(
                target_date, degraded_datasets=gate.degraded_tier2_datasets
            )
            if triggered_signal:
                logger.info(
                    "Wave3 recovered blocked EOD signal idempotently",
                    event="wave3_eod_signal_recovered",
                    target_date=target_date.isoformat(),
                    degraded_tier2=list(gate.degraded_tier2_datasets),
                )
        return (
            triggered_signal,
            gate.degraded_tier2_datasets,
            gate.blocked_tier1_datasets,
        )

    def _maybe_run_weekly_reconcile(
        self,
        *,
        wave: WaveName,
        target_date: date,
        only_datasets: tuple[str, ...] | None,
    ) -> None:
        if wave != "weekly" or only_datasets is not None:
            return
        if self._on_weekly_dividend_reconcile is not None:
            try:
                self._on_weekly_dividend_reconcile(target_date)
            except Exception as exc:
                logger.warning(
                    "Weekly eltdx dividend reconciliation failed (isolated)",
                    event="weekly_dividend_reconcile_error",
                    target_date=target_date.isoformat(),
                    error=f"{type(exc).__name__}: {exc}",
                )
        if self._on_weekly_dual_source_audit is not None:
            try:
                self._on_weekly_dual_source_audit(target_date)
            except Exception as exc:
                logger.warning(
                    "Weekly eltdx dual-source audit failed (isolated)",
                    event="weekly_dual_source_audit_error",
                    target_date=target_date.isoformat(),
                    error=f"{type(exc).__name__}: {exc}",
                )

    def _maybe_run_monthly_calendar_refresh(
        self,
        *,
        wave: WaveName,
        target_date: date,
        only_datasets: tuple[str, ...] | None,
    ) -> None:
        if (
            wave != "monthly"
            or only_datasets is not None
            or self._on_monthly_calendar_refresh is None
        ):
            return
        try:
            self._on_monthly_calendar_refresh(target_date)
        except Exception as exc:
            logger.warning(
                "Monthly trading calendar refresh failed (isolated)",
                event="monthly_calendar_refresh_error",
                target_date=target_date.isoformat(),
                error=f"{type(exc).__name__}: {exc}",
            )

    def _execute_wave_datasets_dag(
        self,
        target_datasets: Sequence[str],
        *,
        target_date: date,
        wave: WaveName,
    ) -> list[WaveTaskOutcome]:
        """Execute wave datasets with bounded 3-worker topological concurrency."""
        if len(target_datasets) <= 1 or self._max_workers <= 1:
            return [
                self.run_single_dataset(ds, target_date=target_date, wave=wave)
                for ds in target_datasets
            ]

        target_set = set(target_datasets)
        deps_by_ds: dict[str, set[str]] = {
            ds: {
                dep
                for dep in _INTRA_WAVE_DEPENDENCIES.get(ds, ())
                if dep in target_set and dep != ds
            }
            for ds in target_datasets
        }
        pending = list(target_datasets)
        completed: set[str] = set()
        outcomes_by_ds: dict[str, WaveTaskOutcome] = {}
        in_flight: dict[Future[WaveTaskOutcome], str] = {}
        max_workers = min(self._max_workers, len(target_datasets))

        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            while pending or in_flight:
                ready = [ds for ds in pending if deps_by_ds[ds].issubset(completed)]
                if not ready and not in_flight:
                    # Fallback cycle breaker (defensive): dispatch next remaining item.
                    ready = [pending[0]]
                for ds in ready:
                    pending.remove(ds)
                    ctx = contextvars.copy_context()
                    fut = pool.submit(
                        ctx.run,
                        self.run_single_dataset,
                        ds,
                        target_date=target_date,
                        wave=wave,
                    )
                    in_flight[fut] = ds
                if in_flight:
                    done, _ = wait(in_flight.keys(), return_when="FIRST_COMPLETED")
                    for fut in done:
                        ds_done = in_flight.pop(fut)
                        outcomes_by_ds[ds_done] = fut.result()
                        completed.add(ds_done)

        return [outcomes_by_ds[ds] for ds in target_datasets]

    def run_wave(
        self,
        wave: WaveName,
        *,
        target_date: date,
        only_datasets: tuple[str, ...] | None = None,
        force: bool = False,
    ) -> WaveRunReport:
        """Run one wave; individual dataset failures never block sibling tables."""
        spec = WAVE_DEFINITIONS[wave]
        started_iso = datetime.now(UTC).isoformat()
        started = time.monotonic()

        target_datasets = self._resolve_wave_datasets(
            wave,
            only_datasets,
            target_date=target_date,
            force=force,
        )
        wave_ctx = (
            self._wave_context_factory()
            if self._wave_context_factory is not None
            else nullcontext()
        )
        with wave_ctx:
            if not self._maybe_refresh_master(
                wave=wave, target_date=target_date, only_datasets=only_datasets
            ):
                return WaveRunReport(
                    wave=wave,
                    target_date=target_date,
                    started_at=started_iso,
                    finished_at=datetime.now(UTC).isoformat(),
                    duration_ms=(time.monotonic() - started) * 1000.0,
                    outcomes=(),
                    failed_datasets=("instrument_master",),
                    skipped_datasets=tuple(target_datasets),
                    triggered_downstream_signal=False,
                )
            self._maybe_run_monthly_calendar_refresh(
                wave=wave, target_date=target_date, only_datasets=only_datasets
            )

            outcomes = self._execute_wave_datasets_dag(
                target_datasets,
                target_date=target_date,
                wave=wave,
            )
            failed = [
                o.dataset_key
                for o in outcomes
                if o.status in {"failed", "empty_suspect"}
            ]
            skipped = [o.dataset_key for o in outcomes if o.status == "skipped"]

            (
                triggered_signal,
                degraded_signal_datasets,
                blocked_tier1_datasets,
            ) = self._evaluate_and_dispatch_eod_signal(
                wave=wave, target_date=target_date, outcomes=outcomes
            )
            backup_created, backup_path, backup_status, backup_error = (
                self._run_wave_backup()
                if spec.runs_sqlite_backup
                else (False, None, None, None)
            )
            self._maybe_run_weekly_reconcile(
                wave=wave, target_date=target_date, only_datasets=only_datasets
            )

        return WaveRunReport(
            wave=wave,
            target_date=target_date,
            started_at=started_iso,
            finished_at=datetime.now(UTC).isoformat(),
            duration_ms=(time.monotonic() - started) * 1000.0,
            outcomes=tuple(outcomes),
            failed_datasets=tuple(failed),
            skipped_datasets=tuple(skipped),
            triggered_downstream_signal=triggered_signal,
            degraded_signal_datasets=degraded_signal_datasets,
            blocked_tier1_datasets=blocked_tier1_datasets,
            backup_created=backup_created,
            backup_path=backup_path,
            backup_status=backup_status,
            backup_error=backup_error,
        )

    def run_single_dataset(
        self,
        dataset_key: str,
        *,
        target_date: date,
        wave: str | None = None,
    ) -> WaveTaskOutcome:
        """Execute a single dataset fetch + atomic Parquet write with isolation."""
        if dataset_key not in LAKE_DATASET_SPECS:
            return WaveTaskOutcome(
                dataset_key=dataset_key,
                status="failed",
                rows_fetched=0,
                rows_written=0,
                duration_ms=0.0,
                error_message=f"Unknown lake dataset_key: {dataset_key!r}",
            )

        effective_wave = wave or LAKE_DATASET_SPECS[dataset_key].wave
        handler = self._wave_dataset_handlers.get(
            (effective_wave, dataset_key)
        ) or self._handlers.get(dataset_key)
        if handler is None:
            return WaveTaskOutcome(
                dataset_key=dataset_key,
                status="skipped",
                rows_fetched=0,
                rows_written=0,
                duration_ms=0.0,
                error_message="No fetch handler registered for dataset",
            )

        started = time.monotonic()
        outcome: WaveTaskOutcome
        try:
            payload = self._invoke_handler_guarded(
                dataset_key,
                handler=handler,
                target_date=target_date,
                effective_wave=effective_wave,
            )
            elapsed_ms = (time.monotonic() - started) * 1000.0
            if payload.optional_skip:
                outcome = self._record_optional_skip(
                    dataset_key,
                    payload=payload,
                    target_date=target_date,
                    effective_wave=effective_wave,
                    elapsed_ms=elapsed_ms,
                )
            else:
                prior_frame = self._load_prior_bar_frame(dataset_key, payload.frame)
                div_ex_dates = self._load_dividend_ex_dates_for_gate(dataset_key)
                gate_outcome = self._dq_gate.evaluate(
                    dataset_key,
                    payload.frame,
                    prior_frame=prior_frame,
                    dividend_ex_dates=div_ex_dates,
                    target_date=target_date,
                    options=LakeDQEvaluationOptions(
                        source=payload.source,
                        source_degraded_reason=payload.degraded_reason,
                        incremental_merge=payload.merge_existing,
                    ),
                )
                wm_status: Literal["ready", "degraded"] = (
                    "degraded" if gate_outcome.status == "degraded" else "ready"
                )
                commit = self._commit_frame(
                    dataset_key,
                    gate_outcome.frame,
                    partition_key=payload.partition_key,
                    options=LakeWriteOptions(
                        source=payload.source,
                        status=wm_status,
                        degraded_reason=gate_outcome.degraded_reason,
                        merge_existing=payload.merge_existing,
                        run_id=uuid.uuid4().hex,
                        target_date=target_date,
                        duration_ms=(time.monotonic() - started) * 1000.0,
                        wave=effective_wave,
                        replace_window=payload.replace_window,
                        coalesce_columns=payload.coalesce_columns,
                    ),
                )
                outcome = WaveTaskOutcome(
                    dataset_key=dataset_key,
                    status="degraded" if gate_outcome.degraded_reason else "success",
                    rows_fetched=payload.frame.height,
                    rows_written=gate_outcome.frame.height,
                    duration_ms=(time.monotonic() - started) * 1000.0,
                    generation_id=commit.lake_generation_id,
                    error_message=gate_outcome.degraded_reason,
                )
        except LakeDQGateError as exc:
            elapsed_ms = (time.monotonic() - started) * 1000.0
            detail = str(exc)
            self._catalog_store.record_ingestion_run(
                IngestionRunInput(
                    wave=effective_wave,
                    dataset_key=dataset_key,
                    target_date=target_date,
                    status="failed",
                    rows_fetched=0,
                    rows_written=0,
                    duration_ms=elapsed_ms,
                    error_message=detail,
                    update_watermark_status="failed",
                )
            )
            outcome = WaveTaskOutcome(
                dataset_key=dataset_key,
                status="failed",
                rows_fetched=0,
                rows_written=0,
                duration_ms=elapsed_ms,
                error_message=detail,
            )
        except EmptySuspectError as exc:
            elapsed_ms = (time.monotonic() - started) * 1000.0
            if not exc.recorded_in_store:
                self._catalog_store.record_ingestion_run(
                    IngestionRunInput(
                        wave=effective_wave,
                        dataset_key=dataset_key,
                        target_date=target_date,
                        status="empty_suspect",
                        source=exc.source,
                        rows_fetched=exc.row_count,
                        rows_written=0,
                        duration_ms=elapsed_ms,
                        error_message=str(exc),
                        update_watermark_status="empty_suspect",
                    )
                )
                self._catalog_store.record_dq_anomaly(
                    DQAnomalyInput(
                        dataset_key=dataset_key,
                        trade_date=target_date,
                        severity="L1_REJECT_WRITE",
                        rule_code="EMPTY_SUSPECT",
                        reason=str(exc),
                        disposition="open",
                    )
                )
            outcome = WaveTaskOutcome(
                dataset_key=dataset_key,
                status="empty_suspect",
                rows_fetched=exc.row_count,
                rows_written=0,
                duration_ms=elapsed_ms,
                error_message=str(exc),
            )
        except Exception as exc:
            elapsed_ms = (time.monotonic() - started) * 1000.0
            detail = f"{type(exc).__name__}: {exc}"
            self._catalog_store.record_ingestion_run(
                IngestionRunInput(
                    wave=effective_wave,
                    dataset_key=dataset_key,
                    target_date=target_date,
                    status="failed",
                    rows_fetched=0,
                    rows_written=0,
                    duration_ms=elapsed_ms,
                    error_message=detail,
                    update_watermark_status="failed",
                )
            )
            logger.warning(
                "Dataset wave ingestion failed (isolated)",
                event="wave_dataset_failed",
                wave=effective_wave,
                dataset_key=dataset_key,
                error=detail,
            )
            outcome = WaveTaskOutcome(
                dataset_key=dataset_key,
                status="failed",
                rows_fetched=0,
                rows_written=0,
                duration_ms=elapsed_ms,
                error_message=detail,
            )
        return outcome

    def _is_open_or_unseeded_day(self, day: date) -> bool:
        """Return False only when the trading calendar explicitly marks day closed."""
        is_open = self._reference_store.is_trading_day(day)
        if is_open:
            return True
        # When trading_calendar is completely unseeded, fall back to weekday check
        # so weekends are still skipped without dropping weekday runs.
        open_days = self._reference_store.list_trading_days(
            day - timedelta(days=30),
            day + timedelta(days=30),
        )
        if not open_days:
            return day.weekday() < _WEEKDAY_SATURDAY
        return False

    @staticmethod
    def _merge_range_status(
        worst_status: TaskOutcomeStatus,
        day_status: TaskOutcomeStatus,
    ) -> TaskOutcomeStatus:
        if day_status in {"failed", "empty_suspect"}:
            return day_status
        if day_status == "degraded" and worst_status in {"success", "skipped"}:
            return "degraded"
        if day_status == "skipped" and worst_status == "success":
            return "skipped"
        return worst_status

    def run_date_range(
        self,
        dataset_key: str,
        *,
        start_date: date,
        end_date: date,
        wave: str | None = None,
    ) -> WaveTaskOutcome:
        """Execute targeted refetch for ``dataset_key`` over ``[start, end]``."""
        if start_date == end_date:
            return self.run_single_dataset(
                dataset_key, target_date=start_date, wave=wave
            )
        started = time.monotonic()
        total_fetched = 0
        total_written = 0
        last_gen: int | None = None
        last_error: str | None = None
        worst_status: TaskOutcomeStatus = "success"
        executed_days = 0
        calendar_skipped_days = 0
        current = start_date
        while current <= end_date:
            # Skip known market holidays/weekends so multi-year range backfills
            # do not waste thousands of upstream calls or latch status='skipped'.
            if not self._is_open_or_unseeded_day(current):
                calendar_skipped_days += 1
                current += timedelta(days=1)
                continue
            outcome = self.run_single_dataset(
                dataset_key, target_date=current, wave=wave
            )
            executed_days += 1
            total_fetched += outcome.rows_fetched
            total_written += outcome.rows_written
            last_gen = outcome.generation_id or last_gen
            last_error = outcome.error_message or last_error
            worst_status = self._merge_range_status(worst_status, outcome.status)
            current += timedelta(days=1)
        if (
            worst_status == "success"
            and executed_days == 0
            and calendar_skipped_days > 0
        ):
            worst_status = "skipped"
        return WaveTaskOutcome(
            dataset_key=dataset_key,
            status=worst_status,
            rows_fetched=total_fetched,
            rows_written=total_written,
            duration_ms=(time.monotonic() - started) * 1000.0,
            generation_id=last_gen,
            error_message=last_error,
        )
