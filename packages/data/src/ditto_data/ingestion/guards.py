"""
Data Layer v2 ingestion reliability guards.

Enforces the four non-negotiable ingestion invariants from the v2 architecture:
1. Full-page bisection guard: when a date-range response reaches the provider's
   per-call cap (e.g. 9000 / 6000 / 1000), recursively bisect the range until
   every sub-window is strictly below cap so rows are never silently truncated.
2. ``EMPTY_SUSPECT`` guard: on an open trading day, 0 rows or a >30% drop vs
   baseline retries 3x and then fails closed — recording ``empty_suspect`` in
   ``ingestion_runs`` and ``dq_anomalies`` while NEVER advancing watermarks or
   overwriting Parquet partitions.
3. Explicit data/state root validation: rejects relative paths or paths nested
   inside a development Git workspace.
4. ``fuyao`` emergency fallback toggle: persisted outside the workspace and
   stamps every fallback frame with ``source = 'fuyao_fallback'``.
"""

from __future__ import annotations

import os
import tempfile
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Final

import polars as pl
from ditto_kernel.exceptions import DataError
from ditto_platform.foundation import json_dumps_bytes, json_loads, logger

from ditto_data.catalog.lake_catalog_store import (
    DQAnomalyInput,
    IngestionRunInput,
    LakeCatalogStore,
)

__all__ = [
    "DEFAULT_EMPTY_SUSPECT_DROP_RATIO",
    "DEFAULT_PROVIDER_PAGE_CAPS",
    "EmptySuspectDecision",
    "EmptySuspectError",
    "EmptySuspectRetryConfig",
    "FallbackSourceState",
    "FuyaoEmergencyFallbackGuard",
    "evaluate_empty_suspect",
    "fetch_with_bisection_guard",
    "run_with_empty_suspect_retries",
    "validate_explicit_data_roots",
]

DEFAULT_EMPTY_SUSPECT_DROP_RATIO: Final[float] = 0.30
DEFAULT_PROVIDER_PAGE_CAPS: Final[dict[str, int]] = {
    "daily": 6000,
    "daily_basic": 6000,
    "fund_daily": 2000,
    "fund_div": 2000,
    "index_daily": 8000,
    "index_dailybasic": 6000,
    "index_weight": 6000,
    "moneyflow": 6000,
    "moneyflow_dc": 6000,
    "cyq_perf": 5000,
    "margin_detail": 6000,
    "stk_holdernumber": 3000,
    "stk_holdertrade": 3000,
    "share_float": 5000,
    "repurchase": 2000,
    "income_vip": 6000,
    "balancesheet_vip": 6000,
    "cashflow_vip": 6000,
    "fina_indicator": 1000,
    "fina_indicator_vip": 6000,
    "forecast_vip": 6000,
    "express_vip": 6000,
    "fx_daily": 6000,
    "fut_daily": 2000,
    "default": 6000,
}

_FALLBACK_STATE_FILENAME: Final[str] = "fallback_source_state.json"


class EmptySuspectError(DataError):
    """Raised when an open-day ingestion stays empty or truncated after retries."""

    def __init__(
        self,
        *,
        dataset_key: str,
        target_date: date | None,
        row_count: int,
        baseline_row_count: int | None,
        reason: str,
        source: str = "tushare",
        recorded_in_store: bool = False,
    ) -> None:
        super().__init__(
            f"EMPTY_SUSPECT for {dataset_key} on {target_date}: {reason} "
            + f"(rows={row_count}, baseline={baseline_row_count})"
        )
        self.dataset_key = dataset_key
        self.target_date = target_date
        self.row_count = row_count
        self.baseline_row_count = baseline_row_count
        self.reason = reason
        self.source = source
        self.recorded_in_store = recorded_in_store


@dataclass(frozen=True, slots=True)
class EmptySuspectDecision:
    """Evaluation output of the ``EMPTY_SUSPECT`` completeness gate."""

    is_suspect: bool
    reason: str
    row_count: int
    baseline_row_count: int | None
    drop_ratio: float | None = None


@dataclass(frozen=True, slots=True)
class FallbackSourceState:
    """Persisted state of the ``fuyao`` emergency fallback toggle."""

    enabled: bool
    source: str
    reason: str | None
    updated_at: str


def fetch_with_bisection_guard(
    fetcher: Callable[[date, date], pl.DataFrame],
    *,
    start_date: date,
    end_date: date,
    page_cap: int = 6000,
    dedup_subset: Sequence[str] | None = None,
    fail_on_single_day_cap: bool = False,
) -> pl.DataFrame:
    """Fetch ``[start_date, end_date]`` and bisect whenever ``height >= page_cap``."""
    if end_date < start_date:
        msg = f"end_date ({end_date}) must be >= start_date ({start_date})"
        raise ValueError(msg)
    if page_cap <= 0:
        msg = f"page_cap must be positive, got {page_cap}"
        raise ValueError(msg)

    frame = fetcher(start_date, end_date)
    if frame.height < page_cap:
        return frame

    if start_date == end_date:
        if fail_on_single_day_cap:
            msg = (
                f"Single-day fetch on {start_date.isoformat()} hit "
                + f"page_cap={page_cap}; cannot bisect further"
            )
            raise RuntimeError(msg)
        logger.warning(
            "Single-day fetch reached page_cap; returning full single-day payload",
            event="bisection_guard_single_day_cap",
            date=start_date.isoformat(),
            page_cap=page_cap,
            rows=frame.height,
        )
        return frame

    span_days = (end_date - start_date).days
    midpoint = start_date + timedelta(days=span_days // 2)
    left = fetch_with_bisection_guard(
        fetcher,
        start_date=start_date,
        end_date=midpoint,
        page_cap=page_cap,
        dedup_subset=dedup_subset,
        fail_on_single_day_cap=fail_on_single_day_cap,
    )
    right = fetch_with_bisection_guard(
        fetcher,
        start_date=midpoint + timedelta(days=1),
        end_date=end_date,
        page_cap=page_cap,
        dedup_subset=dedup_subset,
        fail_on_single_day_cap=fail_on_single_day_cap,
    )
    if left.is_empty():
        return right
    if right.is_empty():
        return left
    merged = pl.concat([left, right], how="vertical_relaxed")
    if dedup_subset:
        return merged.unique(
            subset=list(dedup_subset), keep="last", maintain_order=True
        )
    return merged.unique(maintain_order=True)


def evaluate_empty_suspect(
    *,
    row_count: int,
    baseline_row_count: int | None,
    is_open_trading_day: bool,
    high_cardinality_daily: bool = True,
    max_drop_ratio: float = DEFAULT_EMPTY_SUSPECT_DROP_RATIO,
) -> EmptySuspectDecision:
    """Determine whether an ingestion batch violates completeness expectations."""
    if not is_open_trading_day:
        return EmptySuspectDecision(
            is_suspect=False,
            reason="market_closed",
            row_count=row_count,
            baseline_row_count=baseline_row_count,
        )
    if row_count == 0 and high_cardinality_daily:
        return EmptySuspectDecision(
            is_suspect=True,
            reason="zero_rows_on_open_trading_day",
            row_count=0,
            baseline_row_count=baseline_row_count,
            drop_ratio=1.0 if baseline_row_count else None,
        )
    if (
        high_cardinality_daily
        and baseline_row_count is not None
        and baseline_row_count > 0
    ):
        drop_ratio = (baseline_row_count - row_count) / float(baseline_row_count)
        if drop_ratio > max_drop_ratio:
            return EmptySuspectDecision(
                is_suspect=True,
                reason=(
                    "row_count_drop_exceeded_threshold "
                    + f"({drop_ratio:.1%} > {max_drop_ratio:.0%})"
                ),
                row_count=row_count,
                baseline_row_count=baseline_row_count,
                drop_ratio=drop_ratio,
            )
        return EmptySuspectDecision(
            is_suspect=False,
            reason="ok",
            row_count=row_count,
            baseline_row_count=baseline_row_count,
            drop_ratio=max(0.0, drop_ratio),
        )
    return EmptySuspectDecision(
        is_suspect=False,
        reason="ok",
        row_count=row_count,
        baseline_row_count=baseline_row_count,
    )


@dataclass(frozen=True, slots=True)
class EmptySuspectRetryConfig:
    """Retry and watermark-guard parameters for suspect empty daily batches."""

    dataset_key: str
    wave: str
    target_date: date | None
    baseline_row_count: int | None
    is_open_trading_day: bool
    source: str = "tushare"
    high_cardinality_daily: bool = True
    max_drop_ratio: float = DEFAULT_EMPTY_SUSPECT_DROP_RATIO
    max_attempts: int = 3
    backoff_seconds: float = 1.0
    preserve_watermark_on_failure: bool = False


def run_with_empty_suspect_retries(
    fetcher: Callable[[], pl.DataFrame],
    *,
    config: EmptySuspectRetryConfig,
    catalog_store: LakeCatalogStore,
) -> pl.DataFrame:
    """Retry suspect empty/truncated fetches; fail closed without advancing."""
    attempts = max(1, config.max_attempts)
    last_decision: EmptySuspectDecision | None = None
    started = time.monotonic()

    for attempt in range(1, attempts + 1):
        frame = fetcher()
        decision = evaluate_empty_suspect(
            row_count=frame.height,
            baseline_row_count=config.baseline_row_count,
            is_open_trading_day=config.is_open_trading_day,
            high_cardinality_daily=config.high_cardinality_daily,
            max_drop_ratio=config.max_drop_ratio,
        )
        if not decision.is_suspect:
            return frame
        last_decision = decision
        logger.warning(
            "EMPTY_SUSPECT batch detected; refusing commit",
            event="ingestion_empty_suspect_attempt",
            dataset_key=config.dataset_key,
            attempt=attempt,
            max_attempts=attempts,
            row_count=decision.row_count,
            baseline_row_count=decision.baseline_row_count,
            reason=decision.reason,
        )
        if attempt < attempts and config.backoff_seconds > 0.0:
            time.sleep(config.backoff_seconds * attempt)

    if last_decision is None:
        msg = (
            "EMPTY_SUSPECT retry loop ended without evaluation for "
            f"{config.dataset_key}"
        )
        raise RuntimeError(msg)
    duration_ms = (time.monotonic() - started) * 1000.0
    error_detail = (
        f"EMPTY_SUSPECT after {attempts} attempts: {last_decision.reason} "
        f"(rows={last_decision.row_count}, "
        f"baseline={last_decision.baseline_row_count})"
    )
    catalog_store.record_ingestion_run(
        IngestionRunInput(
            wave=config.wave,
            dataset_key=config.dataset_key,
            target_date=config.target_date,
            status="empty_suspect",
            source=config.source,
            rows_fetched=last_decision.row_count,
            rows_written=0,
            duration_ms=duration_ms,
            error_message=error_detail,
            update_watermark_status=(
                None if config.preserve_watermark_on_failure else "empty_suspect"
            ),
        )
    )
    catalog_store.record_dq_anomaly(
        DQAnomalyInput(
            dataset_key=config.dataset_key,
            trade_date=config.target_date,
            severity="L1_REJECT_WRITE",
            rule_code="EMPTY_SUSPECT",
            reason=error_detail,
            disposition="open",
        )
    )
    raise EmptySuspectError(
        dataset_key=config.dataset_key,
        target_date=config.target_date,
        row_count=last_decision.row_count,
        baseline_row_count=last_decision.baseline_row_count,
        reason=last_decision.reason,
        source=config.source,
        recorded_in_store=True,
    )


def validate_explicit_data_roots(
    *,
    data_root: Path,
    state_root: Path,
    forbidden_workspace_root: Path | None = None,
) -> tuple[Path, Path]:
    """Validate explicit runtime data/state roots: absolute and outside workspace."""
    for label, candidate in (("data_root", data_root), ("state_root", state_root)):
        expanded = candidate.expanduser()
        if not expanded.is_absolute():
            msg = f"{label} must be an absolute path, got {candidate!r}"
            raise ValueError(msg)

    resolved_data = data_root.expanduser().resolve()
    resolved_state = state_root.expanduser().resolve()
    if forbidden_workspace_root is not None:
        resolved_ws = forbidden_workspace_root.expanduser().resolve()
        for label, resolved in (
            ("data_root", resolved_data),
            ("state_root", resolved_state),
        ):
            if resolved == resolved_ws or resolved_ws in resolved.parents:
                msg = (
                    f"{label} ({resolved}) must not reside inside "
                    + f"development workspace ({resolved_ws})"
                )
                raise ValueError(msg)
    return data_root.expanduser(), state_root.expanduser()


class FuyaoEmergencyFallbackGuard:
    """Persisted manual toggle for ``fuyao`` emergency fallback."""

    def __init__(self, *, state_root: Path) -> None:
        expanded = state_root.expanduser()
        if not expanded.is_absolute():
            msg = f"state_root must be an absolute path, got {state_root!r}"
            raise ValueError(msg)
        self._state_root = expanded
        self._state_root.mkdir(parents=True, exist_ok=True)
        self._state_path = self._state_root / _FALLBACK_STATE_FILENAME

    @property
    def state_path(self) -> Path:
        """Return persisted JSON path for the emergency fallback switch."""
        return self._state_path

    def get_state(self) -> FallbackSourceState:
        """Read current persisted emergency fallback state (defaults to disabled)."""
        if not self._state_path.exists():
            return FallbackSourceState(
                enabled=False,
                source="tushare",
                reason=None,
                updated_at="",
            )
        payload = json_loads(self._state_path.read_bytes())
        enabled = bool(payload.get("enabled", False))
        return FallbackSourceState(
            enabled=enabled,
            source="fuyao_fallback" if enabled else "tushare",
            reason=payload.get("reason"),
            updated_at=str(payload.get("updated_at") or ""),
        )

    def is_enabled(self) -> bool:
        """Return whether emergency ``fuyao_fallback`` mode is currently active."""
        return self.get_state().enabled

    def set_enabled(
        self,
        enabled: bool,
        *,
        reason: str | None = None,
    ) -> FallbackSourceState:
        """Persist fallback toggle atomically to ``state_root``."""
        now = datetime.now(UTC).isoformat()
        state = FallbackSourceState(
            enabled=enabled,
            source="fuyao_fallback" if enabled else "tushare",
            reason=reason,
            updated_at=now,
        )
        raw = json_dumps_bytes(
            {
                "enabled": state.enabled,
                "source": state.source,
                "reason": state.reason,
                "updated_at": state.updated_at,
            }
        )
        fd, tmp_name = tempfile.mkstemp(
            dir=self._state_root,
            prefix=f".{_FALLBACK_STATE_FILENAME}.",
            suffix=".tmp",
        )
        os.close(fd)
        tmp_path = Path(tmp_name)
        try:
            tmp_path.write_bytes(raw)
            tmp_path.replace(self._state_path)
        finally:
            tmp_path.unlink(missing_ok=True)
        return state

    def effective_source(self, *, primary_source: str = "tushare") -> str:
        """Return ``'fuyao_fallback'`` when enabled, else ``primary_source``."""
        return "fuyao_fallback" if self.is_enabled() else primary_source

    def tag_fallback_frame(self, frame: pl.DataFrame) -> pl.DataFrame:
        """Stamp ``source = 'fuyao_fallback'`` onto rows produced via fallback."""
        return frame.with_columns(
            pl.lit("fuyao_fallback", dtype=pl.String).alias("source")
        )
