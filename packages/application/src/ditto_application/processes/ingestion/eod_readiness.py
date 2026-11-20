"""Prove closed-session readiness from retained provider rows and receipts."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Literal

import polars as pl
from ditto_data.catalog.snapshot_completion import (
    canonical_write_identity,
    is_completed_checkpoint,
)
from ditto_data.catalog.snapshot_reader import SnapshotReadService
from ditto_data.catalog.source_snapshot import ProviderSnapshot, ProviderSnapshotReader
from ditto_data.ingestion.partition_state import PartitionLifecycleReader

from ditto_application.catalog_freshness import snapshot_request_scope

DEFAULT_EOD_VERIFICATION_DATASETS = (
    "stock_daily",
    "adj_factor",
    "stock_status",
    "stock_limit",
    "index_daily",
)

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


class EodReadinessVerifier:
    """Verify one session, optionally refetching gaps once."""

    def __init__(
        self,
        snapshots: ProviderSnapshotReader,
        lifecycle: PartitionLifecycleReader,
        reader: SnapshotReadService,
        *,
        calendar: Callable[[str], CalendarStatus],
        reingest: Callable[[str, str], object] | None = None,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        self._snapshots = snapshots
        self._lifecycle = lifecycle
        self._reader = reader
        self._calendar = calendar
        self._reingest = reingest
        self._now = now or (lambda: datetime.now(UTC))

    def verify(
        self,
        datasets: Sequence[str] = DEFAULT_EOD_VERIFICATION_DATASETS,
        *,
        trade_date: date,
        retry: bool = True,
        cutoff: datetime | None = None,
    ) -> EodReadinessReport:
        """A fixed cutoff supports historical inspection without fresh I/O."""
        if cutoff is not None and (retry or cutoff.tzinfo is None):
            raise ValueError("fixed readiness cutoff must be aware and read-only")
        report = self._report(datasets, trade_date, cutoff or self._now(), ())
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

    def _report(
        self,
        datasets: Sequence[str],
        target: date,
        cutoff: datetime,
        refetched: tuple[str, ...],
    ) -> EodReadinessReport:
        calendar = self._calendar(target.isoformat())
        if calendar == "open":
            items = tuple(
                self._dataset(dataset, target, cutoff) for dataset in datasets
            )
        elif calendar == "closed":
            items = ()
        else:
            items = tuple(
                EodDatasetReadiness(dataset, reason="CALENDAR_MISSING")
                for dataset in datasets
            )
        return EodReadinessReport(target, calendar, cutoff, items, refetched)

    def _dataset(
        self, dataset: str, target: date, cutoff: datetime
    ) -> EodDatasetReadiness:
        day = target.isoformat()
        snapshots = self._snapshots.list_snapshots(dataset_id=dataset)
        covering = tuple(
            item for item in snapshots if item.request_start <= day <= item.request_end
        )
        if not covering:
            return EodDatasetReadiness(
                dataset,
                reason="OUTSIDE_REQUEST_RANGE" if snapshots else "SNAPSHOT_MISSING",
            )
        allowed = tuple(item for item in covering if item.source == "tushare")
        if not allowed:
            return EodDatasetReadiness(dataset, reason="SOURCE_MISMATCH")
        market = tuple(item for item in allowed if item.market_wide)
        if not market:
            return EodDatasetReadiness(dataset, reason="REQUEST_SCOPE_MISMATCH")

        visible = _visible_revisions(market, cutoff)
        if not visible:
            return EodDatasetReadiness(dataset, reason="AFTER_CUTOFF")
        first_failure = EodDatasetReadiness(dataset, reason="SNAPSHOT_MISSING")
        for snapshot, observed in visible:
            result = self._receipt(snapshot, target, cutoff, observed)
            if result.ready:
                return result
            if first_failure.snapshot_id is None:
                first_failure = result
        return first_failure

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
        if snapshot.known_report_period_gaps:
            return "REPORT_PERIOD_GAP", None
        if canonical_write_identity(snapshot) is None:
            return "DQ_EVIDENCE_MISSING", None
        try:
            contents = self._reader.read(snapshot.snapshot_id, completed_before=cutoff)
        except (OSError, ValueError, pl.exceptions.PolarsError):
            return "PAYLOAD_UNAVAILABLE", None
        count = target_session_rows(contents.frame, target).height
        return (None if count else "TARGET_ROWS_MISSING"), count


def _visible_revisions(
    snapshots: Sequence[ProviderSnapshot], cutoff: datetime
) -> list[tuple[ProviderSnapshot, datetime]]:
    """Select the latest observation per request scope with no future revision."""
    active: dict[tuple[str, str, str], tuple[ProviderSnapshot, datetime]] = {}
    for item in snapshots:
        observed = max(
            (
                moment
                for moment in item.observations or (item.created_at,)
                if moment <= cutoff
            ),
            default=None,
        )
        if observed is None or item.created_at > cutoff:
            continue
        key = snapshot_request_scope(item)
        previous = active.get(key)
        if previous is None or (observed, item.snapshot_id) > (
            previous[1],
            previous[0].snapshot_id,
        ):
            active[key] = item, observed
    return sorted(
        active.values(), key=lambda pair: (pair[1], pair[0].snapshot_id), reverse=True
    )
