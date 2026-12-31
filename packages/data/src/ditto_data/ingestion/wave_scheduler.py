"""Decoupled 4-wave Data Layer v2 ingestion scheduler with fault isolation."""

from __future__ import annotations

import contextvars
import inspect
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor, wait
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Final, Literal, Protocol, Self

import polars as pl
from ditto_kernel.exceptions import DataError
from ditto_kernel.reference import ReferenceReaderPort
from ditto_platform.foundation import failure_detail, logger
from ditto_platform.foundation.storage.workstation_backup import (
    WorkstationBackupReceipt,
    WorkstationBackupService,
)

from ditto_data.catalog.lake_catalog_store import (
    DatasetWatermarkRow,
    DQAnomalyInput,
    IngestionRunInput,
    LakeCatalogStore,
)
from ditto_data.ingestion._bar_context import (
    all_bars_quarantined,
    incoming_instrument_ids,
    latest_prior_in_partition,
    load_companion_anchor_frame,
    load_dividend_ex_dates,
    load_prior_bar_frame,
    min_incoming_trade_date,
)
from ditto_data.ingestion.doctor import DataLakeDoctor
from ditto_data.ingestion.guards import (
    EmptySuspectError,
    EmptySuspectRetryConfig,
    run_with_empty_suspect_retries,
)
from ditto_data.ingestion.signal_gate import (
    PerStrategyGateDecision,
    StrategyDatasetRequirement,
    evaluate_cross_wave_signal_gate,
    evaluate_per_strategy_signal_gate,
)
from ditto_data.ingestion.waves import WAVE_DEFINITIONS, WaveName
from ditto_data.lake.layout import LAKE_DATASET_SPECS
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.schemas import LAKE_SCHEMAS
from ditto_data.lake.writer import (
    HistoricalTamperError,
    LakePartitionWriter,
    LakeWriteOptions,
    LakeWriteReceipt,
)
from ditto_data.quality.lake_dq_gate import (
    LakeDQEvaluationOptions,
    LakeDQGateError,
    LakeDQGateService,
    evaluate_companion_join_coverage,
)
from ditto_data.reference.store import ReferenceStore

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
    def ticker(self) -> str:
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
_UPSTREAM_RUN_SCAN_LIMIT: Final[int] = 200
_SUCCEEDED_OUTCOME_STATUSES: Final[frozenset[str]] = frozenset({"success", "degraded"})
_UPSTREAM_BLOCK_PREFIX: Final[str] = "BLOCKED_BY_UPSTREAM:"


@dataclass(slots=True)
class _WaveDagRunState:
    """Mutable execution state for one wave's topological DAG run."""

    wave: WaveName
    target_date: date
    target_set: set[str]
    ordering_deps_by_ds: dict[str, set[str]]
    downstream_counts: dict[str, int]
    pending: list[str]
    terminated: set[str]
    succeeded_or_degraded: set[str]
    outcomes_by_ds: dict[str, WaveTaskOutcome]
    in_flight: dict[Future[WaveTaskOutcome], str]
    allow_historical_rewrite: bool = False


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
    allow_historical_rewrite: bool = False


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
    strategy_gate_decisions: tuple[PerStrategyGateDecision, ...] = ()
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
    active_strategy_requirements_resolver: (
        Callable[[], Sequence[StrategyDatasetRequirement]] | None
    ) = None
    is_eod_signal_emitted: Callable[[date], bool] | None = None
    emitted_strategy_ids_resolver: Callable[[date], frozenset[str]] | None = None
    pending_portfolio_ids_resolver: (
        Callable[[frozenset[str], frozenset[str]], frozenset[str]] | None
    ) = None
    on_tier2_degraded_alert: Callable[[date, tuple[str, ...]], None] | None = None
    on_partial_hold_alert: (
        Callable[
            [date, tuple[str, ...], tuple[PerStrategyGateDecision, ...]],
            None,
        ]
        | None
    ) = None
    on_historical_tamper_blocked: Callable[[str, date, str], None] | None = None
    on_calendar_hole_detected: Callable[[date, int, str], None] | None = None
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
        self._active_strategy_requirements_resolver: (
            Callable[[], Sequence[StrategyDatasetRequirement]] | None
        ) = None
        self._is_eod_signal_emitted: Callable[[date], bool] | None = None
        self._emitted_strategy_ids_resolver: Callable[[date], frozenset[str]] | None = (
            None
        )
        self._pending_portfolio_ids_resolver: (
            Callable[[frozenset[str], frozenset[str]], frozenset[str]] | None
        ) = None
        self._on_tier2_degraded_alert: (
            Callable[[date, tuple[str, ...]], None] | None
        ) = None
        self._on_partial_hold_alert: (
            Callable[
                [date, tuple[str, ...], tuple[PerStrategyGateDecision, ...]],
                None,
            ]
            | None
        ) = None
        self._on_historical_tamper_blocked: Callable[[str, date, str], None] | None = (
            None
        )
        self._on_calendar_hole_detected: Callable[[date, int, str], None] | None = None
        self._emitted_signal_dates: set[date] = set()
        self._emitted_strategies_by_date: dict[date, set[str]] = {}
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
        self._active_strategy_requirements_resolver = (
            hooks.active_strategy_requirements_resolver
        )
        self._is_eod_signal_emitted = hooks.is_eod_signal_emitted
        self._emitted_strategy_ids_resolver = hooks.emitted_strategy_ids_resolver
        self._pending_portfolio_ids_resolver = hooks.pending_portfolio_ids_resolver
        self._on_tier2_degraded_alert = hooks.on_tier2_degraded_alert
        self._on_partial_hold_alert = hooks.on_partial_hold_alert
        self._on_historical_tamper_blocked = hooks.on_historical_tamper_blocked
        self._on_calendar_hole_detected = hooks.on_calendar_hole_detected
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

    def _invoke_wave4_multi_session_reread(
        self,
        dataset_key: str,
        *,
        sessions_count: int,
        handler: Callable[[date], WaveTaskPayload],
        target_date: date,
    ) -> WaveTaskPayload:
        """Re-read the previous ``sessions_count`` trading days during Wave 4."""
        override = self._wave_dataset_handlers.get(("wave4", dataset_key))
        if override is not None:
            return override(target_date)
        try:
            prev_day = self._reference_store.prev_trading_day(target_date)
            start_day = self._reference_store.offset_trading_days(
                prev_day, 1 - sessions_count
            )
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
        pk_cols = list(LAKE_DATASET_SPECS[dataset_key].primary_key_columns)
        combined = (
            non_empty[0]
            if len(non_empty) == 1
            else pl.concat(non_empty, how="diagonal_relaxed").unique(
                subset=pk_cols, keep="last"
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
            and spec.require_non_empty_on_open_day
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
        preserve_watermark_on_failure: bool = False,
    ) -> WaveTaskPayload:
        spec = LAKE_DATASET_SPECS[dataset_key]
        if effective_wave == "wave4" and spec.wave4_reread_sessions > 0:
            first = self._invoke_wave4_multi_session_reread(
                dataset_key,
                sessions_count=spec.wave4_reread_sessions,
                handler=handler,
                target_date=target_date,
            )
            if first.frame.is_empty():
                return WaveTaskPayload(
                    frame=first.frame,
                    partition_key=first.partition_key,
                    source=first.source,
                    degraded_reason=None,
                    optional_skip=True,
                )
            return self._enforce_companion_coverage_with_retries(
                dataset_key,
                initial_payload=first,
                handler=handler,
                fetch_date=target_date,
                target_date=target_date,
                effective_wave=effective_wave,
                preserve_watermark_on_failure=preserve_watermark_on_failure,
            )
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
                    baseline_row_count=(
                        None
                        if preserve_watermark_on_failure
                        else self._single_day_baseline_rows(dataset_key)
                    ),
                    is_open_trading_day=self._is_open_trading_day(target_date),
                    source=first.source,
                    high_cardinality_daily=True,
                    max_attempts=self._empty_suspect_max_attempts,
                    backoff_seconds=self._empty_suspect_backoff_seconds,
                    preserve_watermark_on_failure=preserve_watermark_on_failure,
                ),
                catalog_store=self._catalog_store,
            )
        except _OptionalSkipSignal as skip_sig:
            return skip_sig.payload

        payload = last_payload[0]
        if spec.companion_coverage_anchor is not None and not payload.optional_skip:
            payload = self._enforce_companion_coverage_with_retries(
                dataset_key,
                initial_payload=payload,
                handler=handler,
                fetch_date=fetch_date,
                target_date=target_date,
                effective_wave=effective_wave,
                preserve_watermark_on_failure=preserve_watermark_on_failure,
            )
        return payload

    def _enforce_companion_coverage_with_retries(
        self,
        dataset_key: str,
        *,
        initial_payload: WaveTaskPayload,
        handler: Callable[[date], WaveTaskPayload],
        fetch_date: date,
        target_date: date,
        effective_wave: str,
        preserve_watermark_on_failure: bool = False,
    ) -> WaveTaskPayload:
        """Retry companion fetch on coverage deficit; fail closed as empty_suspect."""
        reader = self._resolve_lake_reader()
        current = initial_payload
        attempts = max(1, self._empty_suspect_max_attempts)
        started = time.monotonic()
        last_reason = "COMPANION_COVERAGE_DEFICIT"
        last_trade_date = target_date
        last_anchor_count: int | None = None
        seen_anchor = False

        for attempt in range(1, attempts + 1):
            anchor_frame = load_companion_anchor_frame(
                reader, dataset_key, current.frame
            )
            if anchor_frame is not None:
                seen_anchor = True
            breaches = evaluate_companion_join_coverage(
                dataset_key,
                current.frame,
                anchor_frame,
                target_date=target_date,
            )
            empty_retry = seen_anchor and (
                current.frame.is_empty() or anchor_frame is None
            )
            if not breaches and not empty_retry:
                return current
            if breaches:
                breach = breaches[0]
                last_trade_date = breach.trade_date
                last_anchor_count = breach.anchor_count
                last_reason = (
                    f"COMPANION_COVERAGE_DEFICIT vs {breach.anchor_dataset_key} on "
                    f"{breach.trade_date.isoformat()}: "
                    f"{breach.matched_count}/{breach.anchor_count} "
                    f"({breach.observed_ratio:.2%} < {breach.min_ratio:.1%})"
                )
            else:
                last_reason = (
                    f"COMPANION_COVERAGE_DEFICIT on {target_date.isoformat()}: "
                    "retry returned empty or date-mismatched companion batch"
                )
            if attempt < attempts:
                if self._empty_suspect_backoff_seconds > 0:
                    time.sleep(self._empty_suspect_backoff_seconds * attempt)
                current = handler(fetch_date)
                if current.optional_skip:
                    return current
                continue

        elapsed_ms = (time.monotonic() - started) * 1000.0
        self._catalog_store.record_ingestion_run(
            IngestionRunInput(
                wave=effective_wave,
                dataset_key=dataset_key,
                target_date=target_date,
                status="empty_suspect",
                source=current.source,
                rows_fetched=current.frame.height,
                rows_written=0,
                duration_ms=elapsed_ms,
                error_message=last_reason,
                update_watermark_status=(
                    None if preserve_watermark_on_failure else "empty_suspect"
                ),
            )
        )
        self._catalog_store.record_dq_anomaly(
            DQAnomalyInput(
                dataset_key=dataset_key,
                trade_date=last_trade_date,
                severity="L1_REJECT_WRITE",
                rule_code="COMPANION_COVERAGE_DEFICIT",
                reason=last_reason,
                disposition="open",
            )
        )
        raise EmptySuspectError(
            dataset_key=dataset_key,
            target_date=target_date,
            row_count=current.frame.height,
            baseline_row_count=last_anchor_count,
            reason=last_reason,
            source=current.source,
            recorded_in_store=True,
        )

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
        return load_dividend_ex_dates(self._resolve_lake_reader(), dataset_key)

    def _commit_frame(
        self,
        dataset_key: str,
        frame: pl.DataFrame,
        *,
        partition_key: str,
        options: LakeWriteOptions,
    ) -> LakeWriteReceipt:
        spec = LAKE_DATASET_SPECS[dataset_key]
        if spec.wave3_retry_source_suffixes:
            # Manual weekend pulls can resolve to the preceding open. Both
            # changed and no-op writes must retire that session's placeholders.
            days = frame.get_column(spec.date_column).unique()
            business_day = days.item() if len(days) == 1 else None
            if (
                type(business_day) is not date
                or options.target_date is None
                or business_day > options.target_date
            ):
                raise ValueError(
                    "Expected one non-future session for a provisional daily batch"
                )
            options = replace(options, target_date=business_day)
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

    _min_incoming_trade_date = staticmethod(min_incoming_trade_date)
    _incoming_instrument_ids = staticmethod(incoming_instrument_ids)
    _latest_prior_in_partition = staticmethod(latest_prior_in_partition)

    def _load_prior_bar_frame(
        self,
        dataset_key: str,
        incoming: pl.DataFrame,
    ) -> pl.DataFrame | None:
        return load_prior_bar_frame(self._resolve_lake_reader(), dataset_key, incoming)

    @staticmethod
    def _is_upstream_blocked_status(status: str | None, error_msg: str | None) -> bool:
        return (
            status == "skipped"
            and isinstance(error_msg, str)
            and error_msg.startswith(_UPSTREAM_BLOCK_PREFIX)
        )

    def _append_retry_datasets(
        self,
        target_datasets: list[str],
        *,
        wave: WaveName,
        target_date: date | None,
        watermarks: Mapping[str, DatasetWatermarkRow],
    ) -> None:
        for ds_key, wm in watermarks.items():
            if ds_key not in self._handlers or ds_key in target_datasets:
                continue
            wm_date = wm.latest_business_date
            failed = wm.status in {"failed", "empty_suspect"} and (
                target_date is None or wm_date is None or wm_date < target_date
            )
            spec = LAKE_DATASET_SPECS.get(ds_key)
            if failed:
                target_datasets.append(ds_key)
                continue
            # A backfill can change the table's last source without changing
            # its maximum date. Only the target day's receipt can request a retry.
            if (
                wave == "wave3"
                and target_date is not None
                and spec is not None
                and spec.wave3_retry_source_suffixes
                and wm_date == target_date
            ):
                run = self._catalog_store.latest_day_write(ds_key, target_date)
                if (
                    run
                    and run.status == "degraded"
                    and run.source.endswith(spec.wave3_retry_source_suffixes)
                ):
                    target_datasets.append(ds_key)
        if target_date is not None:
            self._append_upstream_blocked_retry_datasets(
                target_datasets, wave=wave, target_date=target_date
            )

    def _append_upstream_blocked_retry_datasets(
        self,
        target_datasets: list[str],
        *,
        wave: WaveName,
        target_date: date,
    ) -> None:
        retry_check_dates = {target_date}
        if wave == "wave4":
            try:
                prev_day = self._reference_store.prev_trading_day(target_date)
            except LookupError:
                prev_day = None
            if prev_day is not None:
                retry_check_dates.add(prev_day)
        latest_any_by_ds: dict[str, tuple[str, str | None]] = {}
        for run in self._catalog_store.list_ingestion_runs(
            limit=_UPSTREAM_RUN_SCAN_LIMIT
        ):
            if run.target_date in retry_check_dates:
                latest_any_by_ds.setdefault(
                    run.dataset_key, (run.status, run.error_message)
                )
        for ds_key, (st, err_msg) in latest_any_by_ds.items():
            if (
                self._is_upstream_blocked_status(st, err_msg)
                and ds_key in self._handlers
                and ds_key not in target_datasets
            ):
                target_datasets.append(ds_key)

    def _filter_settled_on_retry(
        self,
        target_datasets: list[str],
        *,
        wave: WaveName,
        target_date: date,
        watermarks: Mapping[str, object],
    ) -> list[str]:
        runs = self._catalog_store.list_ingestion_runs(wave=wave, limit=200)
        latest_by_ds: dict[str, tuple[str, str | None]] = {}
        for run in runs:
            if run.target_date == target_date:
                latest_by_ds.setdefault(
                    run.dataset_key, (run.status, run.error_message)
                )
        has_prior_failure = any(
            st in {"failed", "empty_suspect"}
            or self._is_upstream_blocked_status(st, err_msg)
            for st, err_msg in latest_by_ds.values()
        )
        if not has_prior_failure:
            return target_datasets
        filtered: list[str] = []
        for ds in target_datasets:
            prev_st, prev_err = latest_by_ds.get(ds, (None, None))
            wm = watermarks.get(ds)
            wm_status = getattr(wm, "status", None) if wm is not None else None
            wm_date = (
                getattr(wm, "latest_business_date", None) if wm is not None else None
            )
            already_settled = (
                not self._is_upstream_blocked_status(prev_st, prev_err)
                and prev_st in {"success", "degraded", "skipped"}
                and wm_status in {"ready", "degraded", "optional_skip"}
                and wm_date is not None
                and wm_date >= target_date
            )
            if not already_settled:
                filtered.append(ds)
        return filtered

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
            self._append_retry_datasets(
                target_datasets,
                wave=wave,
                target_date=target_date,
                watermarks=watermarks,
            )
        # local-214 D2.5: On retry of a partially failed wave for target_date,
        # skip datasets already succeeded on target_date with watermark >= target_date.
        if only_datasets is None and target_date is not None and not force:
            target_datasets = self._filter_settled_on_retry(
                target_datasets,
                wave=wave,
                target_date=target_date,
                watermarks=watermarks,
            )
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

    def _emitted_strategy_ids_for_date(self, target_date: date) -> frozenset[str]:
        if self._emitted_strategy_ids_resolver is None:
            return frozenset(self._emitted_strategies_by_date.get(target_date, set()))
        try:
            return self._emitted_strategy_ids_resolver(target_date)
        except Exception as exc:
            logger.warning(
                "Persisted emitted-strategy check failed",
                event="eod_signal_emitted_strategies_check_error",
                error=str(exc),
            )
            raise

    def _has_alertable_degraded_datasets(
        self, degraded_datasets: tuple[str, ...]
    ) -> bool:
        """Return True if any non-C3 degraded dataset warrants a push alert."""
        for ds in degraded_datasets:
            spec = LAKE_DATASET_SPECS.get(ds)
            if spec is not None and spec.criticality_tier == "C3":
                continue
            return True
        return False

    def _trigger_eod_signal(
        self,
        target_date: date,
        *,
        degraded_datasets: tuple[str, ...] = (),
        only_strategy_ids: tuple[str, ...] | None = None,
        only_portfolio_ids: frozenset[str] | None = None,
    ) -> bool:
        if self._on_eod_signal_ready is None:
            return False
        try:
            sig = inspect.signature(self._on_eod_signal_ready)
            has_var_kw = any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
            )
            accepts_degraded = has_var_kw or "degraded_datasets" in sig.parameters
            accepts_only_ids = has_var_kw or "only_strategy_ids" in sig.parameters
            kwargs: dict[str, object] = {}
            if only_portfolio_ids is not None:
                if not accepts_only_ids:
                    raise DataError("Portfolio recovery requires a strategy filter")
                kwargs["only_portfolio_ids"] = only_portfolio_ids
            if accepts_degraded:
                kwargs["degraded_datasets"] = degraded_datasets
            if only_strategy_ids is not None and accepts_only_ids:
                kwargs["only_strategy_ids"] = only_strategy_ids
            self._on_eod_signal_ready(target_date, **kwargs)
            if only_strategy_ids is not None and accepts_only_ids:
                self._emitted_strategies_by_date.setdefault(target_date, set()).update(
                    only_strategy_ids
                )
            else:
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
                if (
                    self._on_tier2_degraded_alert is not None
                    and self._has_alertable_degraded_datasets(degraded_datasets)
                ):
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
            if only_strategy_ids is not None:
                # Individual packages commit before the callback finishes. Never
                # publish a successful wave report for an interrupted batch.
                raise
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
            detail = f"{type(exc).__name__}: {failure_detail(exc)}"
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

    def _dispatch_per_strategy_eod_signal(
        self,
        *,
        wave: WaveName,
        target_date: date,
        outcomes: list[WaveTaskOutcome],
        strategy_reqs: Sequence[StrategyDatasetRequirement],
    ) -> tuple[
        bool,
        tuple[str, ...],
        tuple[str, ...],
        tuple[PerStrategyGateDecision, ...],
    ]:
        spec = WAVE_DEFINITIONS[wave]
        decisions = evaluate_per_strategy_signal_gate(
            target_date=target_date,
            catalog_store=self._catalog_store,
            registered_datasets=frozenset(self._handlers),
            current_wave_statuses={item.dataset_key: item.status for item in outcomes},
            strategy_requirements=strategy_reqs,
        )
        already_emitted = self._emitted_strategy_ids_for_date(target_date)
        ready_decisions = [d for d in decisions if d.status == "emitted"]
        held_decisions = [d for d in decisions if d.status == "held_pending_recovery"]
        blocked_union = tuple(
            sorted({ds for d in decisions for ds in d.blocked_by_datasets})
        )
        degraded_union = tuple(
            sorted({ds for d in ready_decisions for ds in d.degraded_datasets})
        )
        to_emit = tuple(
            d.strategy_id
            for d in ready_decisions
            if d.strategy_id not in already_emitted
        )
        pending_portfolios = (
            self._pending_portfolio_ids_resolver(
                already_emitted, frozenset(d.strategy_id for d in ready_decisions)
            )
            if self._pending_portfolio_ids_resolver is not None
            else None
        )
        triggered_signal = False
        if to_emit or pending_portfolios:
            # An empty selection skips Paper and strategy writes, but still nets
            # complete portfolios from same-day packages left by an earlier run.
            triggered_signal = self._trigger_eod_signal(
                target_date,
                degraded_datasets=degraded_union,
                only_strategy_ids=to_emit,
                only_portfolio_ids=pending_portfolios,
            )
        if spec.triggers_eod_signal:
            if (
                triggered_signal
                and to_emit
                and held_decisions
                and self._on_partial_hold_alert is not None
            ):
                try:
                    self._on_partial_hold_alert(
                        target_date, to_emit, tuple(held_decisions)
                    )
                except Exception as alert_exc:
                    logger.warning(
                        "Partial strategy hold alert dispatch failed",
                        event="eod_signal_partial_hold_alert_error",
                        error=str(alert_exc),
                    )
            if held_decisions or any(d.status == "blocked_c0" for d in decisions):
                logger.warning(
                    "Wave2 per-strategy signal gate held/blocked strategies",
                    event="wave2_eod_signal_per_strategy_hold",
                    target_date=target_date.isoformat(),
                    emitted=[d.strategy_id for d in ready_decisions],
                    held=[d.strategy_id for d in held_decisions],
                    blocked_datasets=list(blocked_union),
                )
        elif spec.can_recover_eod_signal and triggered_signal:
            logger.info(
                "Wave3 recovered pending EOD signals idempotently",
                event="wave3_eod_signal_recovered",
                target_date=target_date.isoformat(),
                recovered_strategies=list(to_emit),
                degraded_tier2=list(degraded_union),
            )
        return triggered_signal, degraded_union, blocked_union, decisions

    def _evaluate_and_dispatch_eod_signal(
        self,
        *,
        wave: WaveName,
        target_date: date,
        outcomes: list[WaveTaskOutcome],
    ) -> tuple[
        bool,
        tuple[str, ...],
        tuple[str, ...],
        tuple[PerStrategyGateDecision, ...],
    ]:
        """Evaluate cross-wave or per-strategy gate and dispatch Wave 2/3 signals."""
        spec = WAVE_DEFINITIONS[wave]
        if not (spec.triggers_eod_signal or spec.can_recover_eod_signal):
            return False, (), (), ()
        if self._active_strategy_requirements_resolver is not None:
            strategy_reqs = tuple(self._active_strategy_requirements_resolver())
            if strategy_reqs:
                return self._dispatch_per_strategy_eod_signal(
                    wave=wave,
                    target_date=target_date,
                    outcomes=outcomes,
                    strategy_reqs=strategy_reqs,
                )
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
            (),
        )

    def _maybe_audit_calendar_holes_after_wave3(
        self,
        *,
        wave: WaveName,
        target_date: date,
        only_datasets: tuple[str, ...] | None,
    ) -> None:
        if (
            wave != "wave3"
            or only_datasets is not None
            or self._on_calendar_hole_detected is None
        ):
            return
        reader = self._resolve_lake_reader()
        if reader is None:
            return
        try:
            doctor = DataLakeDoctor(
                lake_reader=reader,
                catalog_store=self._catalog_store,
                reference_store=(
                    self._reference_store
                    if isinstance(self._reference_store, ReferenceStore)
                    else None
                ),
            )
            entries = doctor.calendar_hole_audit()
        except Exception as exc:
            logger.warning(
                "Post-Wave3 calendar hole audit failed",
                event="wave3_calendar_hole_audit_error",
                error=str(exc),
            )
            return
        critical_holes = [
            e
            for e in entries
            if e.criticality_tier in {"C0", "C1"} and len(e.missing_sessions) > 0
        ]
        if not critical_holes:
            return
        total_missing = sum(len(e.missing_sessions) for e in critical_holes)
        summary = ", ".join(
            f"{e.dataset_key}({e.criticality_tier}:{len(e.missing_sessions)})"
            for e in critical_holes
        )
        try:
            self._on_calendar_hole_detected(target_date, total_missing, summary)
        except Exception as alert_exc:
            logger.warning(
                "Calendar hole alert dispatch failed",
                event="calendar_hole_alert_error",
                error=str(alert_exc),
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
                    error=f"{type(exc).__name__}: {failure_detail(exc)}",
                )
        if self._on_weekly_dual_source_audit is not None:
            try:
                self._on_weekly_dual_source_audit(target_date)
            except Exception as exc:
                logger.warning(
                    "Weekly eltdx dual-source audit failed (isolated)",
                    event="weekly_dual_source_audit_error",
                    target_date=target_date.isoformat(),
                    error=f"{type(exc).__name__}: {failure_detail(exc)}",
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
                error=f"{type(exc).__name__}: {failure_detail(exc)}",
            )

    def _has_physical_date_for_dataset(
        self,
        dep: str,
        target_date: date,
    ) -> bool:
        dep_spec = LAKE_DATASET_SPECS.get(dep)
        reader = self._resolve_lake_reader()
        if dep_spec is None or dep_spec.topology != "grid" or reader is None:
            return True
        part_key = str(target_date.year) if dep_spec.partitioned_by_year else "all"
        if part_key not in reader.list_partitions(dep):
            return False
        try:
            lf = reader.scan_dataset(
                dep,
                partition_keys=[part_key],
                columns=[dep_spec.date_column],
            )
            found = (
                lf.filter(pl.col(dep_spec.date_column) == target_date)
                .limit(1)
                .collect()
            )
            return found.height > 0
        except (OSError, ValueError, pl.exceptions.PolarsError):
            return False

    def _is_cross_wave_hard_dep_ready(
        self,
        dep: str,
        *,
        target_date: date,
    ) -> bool:
        """Check cross-wave hard dependency readiness without failing unseeded mocks."""
        dep_spec = LAKE_DATASET_SPECS.get(dep)
        wm = self._catalog_store.get_watermark(dep)
        recent_runs = self._catalog_store.list_ingestion_runs(
            dataset_key=dep, limit=_UPSTREAM_RUN_SCAN_LIMIT
        )
        # If upstream is neither registered in this scheduler nor tracked in
        # catalog_store at all, treat as isolated single-dataset unit fixture.
        if dep not in self._handlers and wm is None and not recent_runs:
            return True

        is_post_close_dep = dep_spec is not None and dep_spec.wave != "wave4"
        for run in recent_runs:
            if run.target_date != target_date:
                continue
            if is_post_close_dep and run.wave == "wave4":
                continue
            return run.status in _SUCCEEDED_OUTCOME_STATUSES

        if (
            wm is None
            or wm.status not in {"ready", "degraded"}
            or wm.optional_skip
            or wm.latest_business_date is None
            or wm.latest_business_date < target_date
        ):
            return False

        if wm.latest_business_date > target_date:
            return self._has_physical_date_for_dataset(dep, target_date)
        return True

    def _find_blocking_hard_dependency(
        self,
        ds: str,
        *,
        target_set: set[str],
        succeeded_or_degraded: set[str],
        target_date: date,
    ) -> str | None:
        spec = LAKE_DATASET_SPECS.get(ds)
        if spec is None or not spec.hard_dependencies:
            return None
        for dep in spec.hard_dependencies:
            if dep == ds:
                continue
            if dep in target_set:
                if dep not in succeeded_or_degraded:
                    return dep
            elif not self._is_cross_wave_hard_dep_ready(dep, target_date=target_date):
                return dep
        return None

    def _collect_degraded_soft_dependencies(
        self,
        ds: str,
        *,
        target_set: set[str],
        outcomes_by_ds: Mapping[str, WaveTaskOutcome],
    ) -> tuple[str, ...]:
        spec = LAKE_DATASET_SPECS.get(ds)
        if spec is None or not spec.soft_ordering_dependencies:
            return ()
        degraded: list[str] = []
        for dep in spec.soft_ordering_dependencies:
            if dep == ds or dep not in target_set:
                continue
            dep_outcome = outcomes_by_ds.get(dep)
            if dep_outcome is not None and dep_outcome.status in {
                "failed",
                "empty_suspect",
            }:
                degraded.append(dep)
        return tuple(degraded)

    def _record_upstream_blocked_skip(
        self,
        dataset_key: str,
        *,
        blocking_dep: str,
        target_date: date,
        wave: WaveName,
    ) -> WaveTaskOutcome:
        reason = f"BLOCKED_BY_UPSTREAM:{blocking_dep}"
        self._catalog_store.record_ingestion_run(
            IngestionRunInput(
                wave=wave,
                dataset_key=dataset_key,
                target_date=target_date,
                status="skipped",
                rows_fetched=0,
                rows_written=0,
                duration_ms=0.0,
                error_message=reason,
                update_watermark_status=None,
            )
        )
        logger.warning(
            "Short-circuiting downstream dataset because hard upstream failed",
            event="wave_dataset_blocked_by_upstream",
            wave=wave,
            dataset_key=dataset_key,
            blocking_dependency=blocking_dep,
            target_date=target_date.isoformat(),
        )
        return WaveTaskOutcome(
            dataset_key=dataset_key,
            status="skipped",
            rows_fetched=0,
            rows_written=0,
            duration_ms=0.0,
            error_message=reason,
        )

    @staticmethod
    def _build_wave_dag_topology(
        target_datasets: Sequence[str],
    ) -> tuple[dict[str, set[str]], dict[str, int]]:
        target_set = set(target_datasets)
        ordering_deps_by_ds: dict[str, set[str]] = {}
        downstream_counts: dict[str, int] = dict.fromkeys(target_datasets, 0)
        for ds in target_datasets:
            spec = LAKE_DATASET_SPECS.get(ds)
            all_declared = (
                (*spec.hard_dependencies, *spec.soft_ordering_dependencies)
                if spec is not None
                else ()
            )
            intra_deps = {
                dep for dep in all_declared if dep in target_set and dep != ds
            }
            ordering_deps_by_ds[ds] = intra_deps
            for dep in intra_deps:
                downstream_counts[dep] = downstream_counts.get(dep, 0) + 1
        return ordering_deps_by_ds, downstream_counts

    @staticmethod
    def _dag_priority_key(
        ds: str, downstream_counts: Mapping[str, int]
    ) -> tuple[int, int, str]:
        spec = LAKE_DATASET_SPECS.get(ds)
        tier_rank = spec.criticality_tier_rank if spec is not None else 99
        return (tier_rank, -downstream_counts.get(ds, 0), ds)

    def _submit_or_block_dag_node(
        self,
        ds: str,
        *,
        state: _WaveDagRunState,
        pool: ThreadPoolExecutor | None,
    ) -> bool:
        """Execute/submit one ready node or short-circuit if hard upstream failed."""
        dep_target_date, _ = self._resolve_fetch_date(
            ds, target_date=state.target_date, effective_wave=state.wave
        )
        blocking_dep = self._find_blocking_hard_dependency(
            ds,
            target_set=state.target_set,
            succeeded_or_degraded=state.succeeded_or_degraded,
            target_date=dep_target_date,
        )
        if blocking_dep is not None:
            state.outcomes_by_ds[ds] = self._record_upstream_blocked_skip(
                ds,
                blocking_dep=blocking_dep,
                target_date=state.target_date,
                wave=state.wave,
            )
            state.terminated.add(ds)
            return True

        degraded_soft = self._collect_degraded_soft_dependencies(
            ds,
            target_set=state.target_set,
            outcomes_by_ds=state.outcomes_by_ds,
        )
        if pool is not None:
            ctx = contextvars.copy_context()
            fut = pool.submit(
                ctx.run,
                self.run_single_dataset,
                ds,
                target_date=state.target_date,
                wave=state.wave,
                degraded_soft_dependencies=degraded_soft,
                allow_historical_rewrite=state.allow_historical_rewrite,
            )
            state.in_flight[fut] = ds
            return False

        outcome = self.run_single_dataset(
            ds,
            target_date=state.target_date,
            wave=state.wave,
            degraded_soft_dependencies=degraded_soft,
            allow_historical_rewrite=state.allow_historical_rewrite,
        )
        state.outcomes_by_ds[ds] = outcome
        state.terminated.add(ds)
        if outcome.status in _SUCCEEDED_OUTCOME_STATUSES:
            state.succeeded_or_degraded.add(ds)
        return True

    def _dispatch_ready_dag_nodes(
        self,
        state: _WaveDagRunState,
        pool: ThreadPoolExecutor | None,
        *,
        max_workers: int = 1,
    ) -> None:
        while True:
            ready = sorted(
                (
                    ds
                    for ds in state.pending
                    if state.ordering_deps_by_ds[ds].issubset(state.terminated)
                ),
                key=lambda ds: self._dag_priority_key(ds, state.downstream_counts),
            )
            if not ready and not state.in_flight and state.pending:
                ready = [
                    min(
                        state.pending,
                        key=lambda ds: self._dag_priority_key(
                            ds, state.downstream_counts
                        ),
                    )
                ]
            if not ready:
                return
            progressed_sync = False
            for ds in ready:
                if pool is not None and len(state.in_flight) >= max_workers:
                    # Only synchronously drain blocked nodes while workers are full
                    # so newly unblocked C0/C1 nodes stay ahead of queued C2/C3 nodes.
                    dep_target_date, _ = self._resolve_fetch_date(
                        ds, target_date=state.target_date, effective_wave=state.wave
                    )
                    if (
                        self._find_blocking_hard_dependency(
                            ds,
                            target_set=state.target_set,
                            succeeded_or_degraded=state.succeeded_or_degraded,
                            target_date=dep_target_date,
                        )
                        is None
                    ):
                        continue
                state.pending.remove(ds)
                if self._submit_or_block_dag_node(ds, state=state, pool=pool):
                    progressed_sync = True
            if not progressed_sync:
                return

    def _execute_wave_datasets_dag(
        self,
        target_datasets: Sequence[str],
        *,
        target_date: date,
        wave: WaveName,
        allow_historical_rewrite: bool = False,
    ) -> list[WaveTaskOutcome]:
        """Execute wave datasets via explicit hard/soft DAG in C0->C3 priority order."""
        if not target_datasets:
            return []

        ordering_deps_by_ds, downstream_counts = self._build_wave_dag_topology(
            target_datasets
        )
        state = _WaveDagRunState(
            wave=wave,
            target_date=target_date,
            target_set=set(target_datasets),
            ordering_deps_by_ds=ordering_deps_by_ds,
            downstream_counts=downstream_counts,
            pending=list(target_datasets),
            terminated=set(),
            succeeded_or_degraded=set(),
            outcomes_by_ds={},
            in_flight={},
            allow_historical_rewrite=allow_historical_rewrite,
        )
        use_pool = self._max_workers > 1 and len(target_datasets) > 1
        if not use_pool:
            self._dispatch_ready_dag_nodes(state, None)
            return [state.outcomes_by_ds[ds] for ds in target_datasets]

        max_workers = min(self._max_workers, len(target_datasets))
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            while state.pending or state.in_flight:
                self._dispatch_ready_dag_nodes(state, pool, max_workers=max_workers)
                if not state.in_flight:
                    continue
                done, _ = wait(state.in_flight.keys(), return_when="FIRST_COMPLETED")
                for fut in done:
                    ds_done = state.in_flight.pop(fut)
                    outcome = fut.result()
                    state.outcomes_by_ds[ds_done] = outcome
                    state.terminated.add(ds_done)
                    if outcome.status in _SUCCEEDED_OUTCOME_STATUSES:
                        state.succeeded_or_degraded.add(ds_done)

        return [state.outcomes_by_ds[ds] for ds in target_datasets]

    def run_wave(
        self,
        wave: WaveName,
        *,
        target_date: date,
        only_datasets: tuple[str, ...] | None = None,
        force: bool = False,
        allow_historical_rewrite: bool = False,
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
                allow_historical_rewrite=allow_historical_rewrite,
            )
            failed = [
                o.dataset_key
                for o in outcomes
                if o.status in {"failed", "empty_suspect"}
            ]
            skipped = [o.dataset_key for o in outcomes if o.status == "skipped"]

            try:
                (
                    triggered_signal,
                    degraded_signal_datasets,
                    blocked_tier1_datasets,
                    strategy_gate_decisions,
                ) = self._evaluate_and_dispatch_eod_signal(
                    wave=wave, target_date=target_date, outcomes=outcomes
                )
            finally:
                backup_created, backup_path, backup_status, backup_error = (
                    self._run_wave_backup()
                    if spec.runs_sqlite_backup
                    else (False, None, None, None)
                )
                self._maybe_run_weekly_reconcile(
                    wave=wave, target_date=target_date, only_datasets=only_datasets
                )
                self._maybe_audit_calendar_holes_after_wave3(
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
            strategy_gate_decisions=strategy_gate_decisions,
            backup_created=backup_created,
            backup_path=backup_path,
            backup_status=backup_status,
            backup_error=backup_error,
        )

    def _record_dq_or_tamper_failure(
        self,
        *,
        dataset_key: str,
        target_date: date,
        effective_wave: str,
        started: float,
        keep_wm: bool,
        exc: HistoricalTamperError | LakeDQGateError,
    ) -> WaveTaskOutcome:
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
                update_watermark_status=None if keep_wm else "failed",
            )
        )
        if (
            isinstance(exc, HistoricalTamperError)
            and self._on_historical_tamper_blocked is not None
        ):
            try:
                self._on_historical_tamper_blocked(dataset_key, target_date, detail)
            except Exception as alert_exc:
                logger.warning(
                    "Historical tamper alert dispatch failed",
                    event="historical_tamper_alert_error",
                    error=str(alert_exc),
                )
        return WaveTaskOutcome(
            dataset_key=dataset_key,
            status="failed",
            rows_fetched=0,
            rows_written=0,
            duration_ms=elapsed_ms,
            error_message=detail,
        )

    def run_single_dataset(
        self,
        dataset_key: str,
        *,
        target_date: date,
        wave: str | None = None,
        degraded_soft_dependencies: tuple[str, ...] = (),
        allow_historical_rewrite: bool = False,
        preserve_watermark_on_failure: bool = False,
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
        keep_wm = False
        if preserve_watermark_on_failure:
            existing_wm = self._catalog_store.get_watermark(dataset_key)
            keep_wm = (
                existing_wm is not None
                and existing_wm.status in {"ready", "degraded"}
                and existing_wm.latest_business_date is not None
                and existing_wm.latest_business_date > target_date
            )
        outcome: WaveTaskOutcome
        try:
            payload = self._invoke_handler_guarded(
                dataset_key,
                handler=handler,
                target_date=target_date,
                effective_wave=effective_wave,
                preserve_watermark_on_failure=keep_wm,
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
                companion_anchor = load_companion_anchor_frame(
                    self._resolve_lake_reader(), dataset_key, payload.frame
                )
                soft_reason = (
                    f"soft_upstream_degraded:{','.join(degraded_soft_dependencies)}"
                    if degraded_soft_dependencies
                    else None
                )
                effective_source_degraded = (
                    "; ".join(
                        part for part in (payload.degraded_reason, soft_reason) if part
                    )
                    or None
                )
                if degraded_soft_dependencies:
                    self._catalog_store.record_dq_anomaly(
                        DQAnomalyInput(
                            dataset_key=dataset_key,
                            trade_date=target_date,
                            severity="L3_DEGRADE_WITH_BADGE",
                            rule_code="SOFT_UPSTREAM_DEGRADED",
                            reason=(
                                "Proceeded using local snapshot after soft "
                                "upstream failure: "
                                + ", ".join(degraded_soft_dependencies)
                            ),
                            disposition="open",
                        )
                    )
                gate_outcome = self._dq_gate.evaluate(
                    dataset_key,
                    payload.frame,
                    prior_frame=prior_frame,
                    dividend_ex_dates=div_ex_dates,
                    target_date=target_date,
                    options=LakeDQEvaluationOptions(
                        source=payload.source,
                        source_degraded_reason=effective_source_degraded,
                        incremental_merge=payload.merge_existing,
                        companion_anchor_frame=companion_anchor,
                    ),
                )
                if all_bars_quarantined(dataset_key, gate_outcome.frame):
                    raise EmptySuspectError(
                        dataset_key=dataset_key,
                        target_date=target_date,
                        row_count=payload.frame.height,
                        baseline_row_count=None,
                        reason="all_bars_quarantined",
                        source=payload.source,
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
                        allow_historical_rewrite=(
                            allow_historical_rewrite or payload.allow_historical_rewrite
                        ),
                    ),
                )
                outcome = WaveTaskOutcome(
                    dataset_key=dataset_key,
                    status="degraded" if commit.status == "degraded" else "success",
                    rows_fetched=payload.frame.height,
                    rows_written=gate_outcome.frame.height,
                    duration_ms=(time.monotonic() - started) * 1000.0,
                    generation_id=commit.lake_generation_id,
                    error_message=commit.degraded_reason,
                )
        except (HistoricalTamperError, LakeDQGateError) as exc:
            outcome = self._record_dq_or_tamper_failure(
                dataset_key=dataset_key,
                target_date=target_date,
                effective_wave=effective_wave,
                started=started,
                keep_wm=keep_wm,
                exc=exc,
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
                        update_watermark_status=None if keep_wm else "empty_suspect",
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
            detail = f"{type(exc).__name__}: {failure_detail(exc)}"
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
                    update_watermark_status=None if keep_wm else "failed",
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
