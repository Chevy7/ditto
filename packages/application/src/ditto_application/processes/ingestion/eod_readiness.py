"""Prove closed-session readiness from retained provider rows and receipts."""

from collections import defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Literal
from zoneinfo import ZoneInfo

import polars as pl
from ditto_data.catalog.dataset_spec import expects_rows_for_market_request
from ditto_data.catalog.provider_payload import ProviderPayloadReader
from ditto_data.catalog.snapshot_completion import (
    attests_empty_provider_response,
    canonical_write_identity,
    is_completed_checkpoint,
)
from ditto_data.catalog.snapshot_reader import SnapshotReadService
from ditto_data.catalog.source_snapshot import ProviderSnapshot, ProviderSnapshotReader
from ditto_data.catalog.statement_coverage import (
    STATEMENT_DATASETS,
    missing_statement_periods,
)
from ditto_data.ingestion.partition_state import PartitionLifecycleReader
from ditto_data.models.ingestion import (
    IngestionLog,
    IngestionStatus,
    is_retryable_ingestion_failure,
)

from ditto_application.processes.ingestion.sparse_pit import (
    ANNOUNCEMENT_PAYLOAD_DATASETS,
    is_sparse_pit_dataset,
    validate_sparse_pit_cutoff,
)

DEFAULT_EOD_VERIFICATION_DATASETS = (
    "stock_daily",
    "adj_factor",
    "stock_status",
    "stock_limit",
    "index_daily",
)

_REPAIRABLE_CLOSE_GAPS = frozenset(
    {
        "SNAPSHOT_MISSING",
        "OUTSIDE_REQUEST_RANGE",
        "TARGET_ROWS_MISSING",
        "COMPLETE_MISSING",
    }
)
_REPAIRABLE_DIVIDEND_GAPS = _REPAIRABLE_CLOSE_GAPS | {
    "DQ_EVIDENCE_MISSING",
    "PAYLOAD_UNAVAILABLE",
    "REPORT_PERIOD_GAP",
    "REQUEST_SCOPE_MISMATCH",
    "SOURCE_MISMATCH",
}

type CalendarStatus = Literal["open", "closed", "missing"]


@dataclass(frozen=True, slots=True)
class EodDatasetReadiness:
    """Exact source evidence for one dataset at the verification cutoff."""

    dataset: str
    ready: bool = False
    reason: str | None = None
    snapshot_id: str | None = None
    completed_at: datetime | None = None
    observed_at: datetime | None = None
    valid_rows: int | None = None
    request_start: str | None = None
    request_end: str | None = None


@dataclass(frozen=True, slots=True)
class EodReadinessReport:
    """A read-only evidence projection for one closed-session use."""

    trade_date: date
    calendar_status: CalendarStatus
    checked_at: datetime
    datasets: tuple[EodDatasetReadiness, ...]
    refetched: tuple[str, ...]
    purpose: str = "close_core"
    source: str = "tushare"

    @property
    def missing(self) -> tuple[str, ...]:
        """Datasets without qualified evidence."""
        return tuple(item.dataset for item in self.datasets if not item.ready)

    @property
    def status(self) -> Literal["ready", "incomplete", "skipped"]:
        """A proven holiday is a skip; missing calendar evidence blocks."""
        if self.calendar_status == "closed":
            return "skipped"
        return (
            "incomplete"
            if self.missing or self.calendar_status == "missing"
            else "ready"
        )


def target_session_rows(frame: pl.DataFrame, target: date) -> pl.DataFrame:
    """Read the payload's session axis, independent of its request dates."""
    if "trade_date" not in frame.columns:
        return frame.clear()
    return frame.filter(pl.col("trade_date").cast(pl.Date, strict=False) == target)


def repairable_close_inputs(
    report: EodReadinessReport,
    *,
    latest_log: Callable[[str, str, str], IngestionLog | None],
    max_attempts: int,
    etf_limits_pending: bool = False,
) -> tuple[str, ...]:
    """Select missing receipts without retrying known permanent failures."""
    missing = (
        ("calendar",)
        if report.calendar_status == "missing"
        else tuple(
            item.dataset
            for item in report.datasets
            if item.reason in _REPAIRABLE_CLOSE_GAPS
        )
    )
    if (
        etf_limits_pending
        and report.calendar_status == "open"
        and expects_rows_for_market_request("etf_limit", report.trade_date.isoformat())
    ):
        missing += ("etf_limit",)
    return tuple(
        dataset
        for dataset in missing
        if _can_retry(
            latest_log(dataset, report.source, report.trade_date.isoformat()),
            max_attempts,
        )
    )


def _can_retry(log: IngestionLog | None, max_attempts: int) -> bool:
    return log is None or (
        log.attempts < max_attempts
        and (
            log.status == IngestionStatus.SUCCESS
            or is_retryable_ingestion_failure(log.error_code)
        )
    )


def close_source_input_pending(error_code: str | None) -> bool:
    """Identify a known availability gap for a required close input."""
    return error_code == "EMPTY_DATA" or is_retryable_ingestion_failure(error_code)


class EodReadinessVerifier:
    """Verify one session, optionally refetching gaps once."""

    def __init__(
        self,
        snapshots: ProviderSnapshotReader,
        lifecycle: PartitionLifecycleReader,
        payloads: ProviderPayloadReader,
        *,
        calendar: Callable[[str], CalendarStatus],
        reingest: Callable[[str, str], object] | None = None,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        self._snapshots = snapshots
        self._lifecycle = lifecycle
        self._reader = SnapshotReadService(snapshots, payloads, lifecycle)
        self._calendar = calendar
        self._reingest = reingest
        self._now = now or (lambda: datetime.now(UTC))

    def verify(
        self,
        datasets: Sequence[str] = DEFAULT_EOD_VERIFICATION_DATASETS,
        *,
        trade_date: date,
        retry: bool = True,
    ) -> EodReadinessReport:
        """Check actual arrival now; historical deadlines use their saved reports."""
        report = self._report(datasets, trade_date, self._now(), ())
        if not retry or self._reingest is None:
            return report
        if report.calendar_status == "missing":
            self._reingest("calendar", trade_date.isoformat())
            report = self._report(datasets, trade_date, self._now(), ("calendar",))
        if report.calendar_status != "open" or not report.missing:
            return report
        for dataset in report.missing:
            self._reingest(dataset, trade_date.isoformat())
        return self._report(
            datasets, trade_date, self._now(), (*report.refetched, *report.missing)
        )

    def repairable_dividend_days(
        self,
        start: date,
        end: date,
        *,
        latest_log: Callable[[str, str, str], IngestionLog | None],
        max_attempts: int,
    ) -> tuple[date, ...]:
        """Check every natural announcement day in the unpublished window."""
        cutoff = self._now()
        if end > cutoff.astimezone(ZoneInfo("Asia/Shanghai")).date():
            return ()
        missing: list[date] = []
        for offset in range((end - start).days + 1):
            day = start + timedelta(days=offset)
            snapshots = self._snapshots.list_snapshots(
                dataset_id="dividend", covering_date=day
            )
            evidence = self._dataset("dividend", day, cutoff, snapshots)
            if evidence.reason in _REPAIRABLE_DIVIDEND_GAPS and _can_retry(
                latest_log("dividend", "tushare", day.isoformat()), max_attempts
            ):
                missing.append(day)
        return tuple(missing)

    def _report(
        self,
        datasets: Sequence[str],
        target: date,
        cutoff: datetime,
        refetched: tuple[str, ...],
    ) -> EodReadinessReport:
        calendar = self._calendar(target.isoformat())
        if not datasets or calendar == "closed":
            items = ()
        elif calendar == "open":
            by_dataset: dict[str, list[ProviderSnapshot]] = defaultdict(list)
            for snapshot in self._snapshots.list_snapshots(
                dataset_ids=tuple(datasets), covering_date=target
            ):
                by_dataset[snapshot.dataset_id].append(snapshot)
            items = tuple(
                self._dataset(dataset, target, cutoff, by_dataset[dataset])
                for dataset in datasets
            )
        else:
            items = tuple(
                EodDatasetReadiness(dataset, reason="CALENDAR_MISSING")
                for dataset in datasets
            )
        return EodReadinessReport(target, calendar, cutoff, items, refetched)

    def _dataset(
        self,
        dataset: str,
        target: date,
        cutoff: datetime,
        snapshots: Sequence[ProviderSnapshot],
    ) -> EodDatasetReadiness:
        day = target.isoformat()
        covering = tuple(
            item for item in snapshots if item.request_start <= day <= item.request_end
        )
        if not covering:
            return EodDatasetReadiness(
                dataset,
                reason="OUTSIDE_REQUEST_RANGE"
                if snapshots or self._snapshots.list_snapshots(dataset_id=dataset)
                else "SNAPSHOT_MISSING",
            )
        allowed = tuple(item for item in covering if item.source == "tushare")
        if not allowed:
            return EodDatasetReadiness(dataset, reason="SOURCE_MISMATCH")
        market = tuple(item for item in allowed if item.market_wide)
        if not market:
            return EodDatasetReadiness(dataset, reason="REQUEST_SCOPE_MISMATCH")

        visible = _latest_observation(market, cutoff)
        if visible is None:
            return EodDatasetReadiness(dataset, reason="AFTER_CUTOFF")
        latest = tuple(
            item
            for item in market
            if item.created_at <= cutoff
            and visible in (item.observations or (item.created_at,))
        )
        if len(latest) != 1:
            return EodDatasetReadiness(dataset, reason="CONFLICTING_OBSERVATIONS")
        return self._receipt(latest[0], target, cutoff, visible)

    def _receipt(
        self,
        snapshot: ProviderSnapshot,
        target: date,
        cutoff: datetime,
        observed: datetime,
    ) -> EodDatasetReadiness:
        checkpoints = self._lifecycle.list_complete(
            dataset_id=snapshot.dataset_id,
            source=snapshot.source,
            complete_evidence_id=snapshot.snapshot_id,
        )
        completed = min(
            (
                checkpoint.updated_at
                for checkpoint in checkpoints
                if is_completed_checkpoint(checkpoint, snapshot, None)
            ),
            default=None,
        )
        reason, rows = self._qualify(snapshot, completed, target, cutoff)
        return EodDatasetReadiness(
            dataset=snapshot.dataset_id,
            ready=reason is None,
            reason=reason,
            snapshot_id=snapshot.snapshot_id,
            completed_at=completed
            if completed is not None and completed <= cutoff
            else None,
            observed_at=observed,
            valid_rows=rows,
            request_start=snapshot.request_start,
            request_end=snapshot.request_end,
        )

    def _qualify(
        self,
        snapshot: ProviderSnapshot,
        completed: datetime | None,
        target: date,
        cutoff: datetime,
    ) -> tuple[str | None, int | None]:
        if completed is None:
            return "COMPLETE_MISSING", None
        if completed > cutoff:
            return "AFTER_CUTOFF", None
        return self._qualify_payload(snapshot, target, cutoff)

    def _qualify_payload(
        self, snapshot: ProviderSnapshot, target: date, cutoff: datetime
    ) -> tuple[str | None, int | None]:
        if (
            snapshot.ambiguous_dividend_day
            or snapshot.known_report_period_gaps
            or (snapshot.dataset_id in STATEMENT_DATASETS and not snapshot.row_count)
        ):
            return "REPORT_PERIOD_GAP", None
        write = canonical_write_identity(snapshot)
        if write is None:
            return "DQ_EVIDENCE_MISSING", None
        retained_announcement = snapshot.dataset_id in ANNOUNCEMENT_PAYLOAD_DATASETS
        if write[1] == 0 and (not retained_announcement or snapshot.row_count != 0):
            valid_empty = (
                not retained_announcement
                and is_sparse_pit_dataset(snapshot.dataset_id)
                and attests_empty_provider_response(snapshot)
            )
            return (None if valid_empty else "TARGET_ROWS_MISSING"), 0
        try:
            contents = self._reader.read(snapshot.snapshot_id, completed_before=cutoff)
        except (OSError, ValueError, pl.exceptions.PolarsError):
            return "PAYLOAD_UNAVAILABLE", None
        if snapshot.dataset_id in STATEMENT_DATASETS and _statement_gap(
            self._reader, snapshot, contents.frame
        ):
            return "REPORT_PERIOD_GAP", None
        return _qualified_rows(contents.frame, snapshot.dataset_id, target)


def _latest_observation(
    snapshots: Sequence[ProviderSnapshot], cutoff: datetime
) -> datetime | None:
    """Ignore observations that were not yet available at the actual check."""
    return max(
        (
            moment
            for item in snapshots
            if item.created_at <= cutoff
            for moment in item.observations or (item.created_at,)
            if moment <= cutoff
        ),
        default=None,
    )


def _statement_gap(
    reader: SnapshotReadService, snapshot: ProviderSnapshot, frame: pl.DataFrame
) -> bool:
    return (
        "report_date" not in frame.columns
        or missing_statement_periods(
            frame,
            dataset=snapshot.dataset_id,
            source=snapshot.source,
            end=snapshot.request_end,
            start=None
            if snapshot.request_start == snapshot.request_end
            else snapshot.request_start,
            reader=reader,
        )
        is not None
    )


def _qualified_rows(
    frame: pl.DataFrame, dataset: str, target: date
) -> tuple[str | None, int]:
    if is_sparse_pit_dataset(dataset):
        return (
            validate_sparse_pit_cutoff(
                frame, dataset=dataset, trade_date=target.isoformat()
            ),
            frame.height,
        )
    session = target_session_rows(frame, target)
    required_numeric = {
        "stock_daily": ("close",),
        "index_daily": ("close",),
        "adj_factor": ("adj_factor",),
        "stock_limit": ("up_limit", "down_limit"),
    }.get(dataset, ())
    if not {"source_ticker", *required_numeric}.issubset(session.columns):
        return "TARGET_ROWS_MISSING", 0
    valid = pl.col("source_ticker").str.strip_chars().ne("")
    for field in required_numeric:
        value = pl.col(field).cast(pl.Float64, strict=False)
        valid = valid & value.is_finite() & (value > 0)
    if dataset == "stock_status":
        if "is_suspended" not in session.columns:
            return "TARGET_ROWS_MISSING", 0
        valid = valid & pl.col("is_suspended").is_not_null()
    count = session.filter(valid).height
    return (None if count else "TARGET_ROWS_MISSING"), count
