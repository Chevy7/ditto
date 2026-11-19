"""Coverage checks for market-wide Tushare statements before ingestion writes."""

from datetime import date, datetime, time
from zoneinfo import ZoneInfo

import polars as pl

from ditto_data.catalog.snapshot_reader import SnapshotReadService
from ditto_data.catalog.source_observation import source_observation_ids
from ditto_data.ingestion.disclosure_windows import (
    DISCLOSURE_PERIOD_WINDOW,
    max_quarters_in_range,
    recent_quarter_ends,
)

STATEMENT_DATASETS = frozenset({"balance_sheet", "income_statement", "cash_flow"})
_SHANGHAI = ZoneInfo("Asia/Shanghai")


def missing_statement_periods(
    frame: pl.DataFrame,
    *,
    dataset: str,
    source: str,
    end: str,
    start: str | None,
    reader: SnapshotReadService,
) -> str | None:
    """Identify missing periods that have complete, earlier market evidence."""
    window = DISCLOSURE_PERIOD_WINDOW
    if start is not None:
        window += max_quarters_in_range(start, end)
    requested = {
        date.fromisoformat(day) for day in recent_quarter_ends(end, count=window)
    }
    missing = requested.difference(frame.get_column("report_date").to_list())
    if not missing:
        return None

    end_day = date.fromisoformat(end)
    cutoff = min(
        datetime.now(_SHANGHAI), datetime.combine(end_day, time.max, _SHANGHAI)
    )
    earliest = max(min(missing).isoformat(), start or "")
    candidates = [
        snapshot
        for snapshot in reader.list_snapshots(dataset_id=dataset, source=source)
        if earliest <= snapshot.request_end <= end
        and snapshot.created_at <= cutoff
        and any(observed <= cutoff for observed in snapshot.observations)
        and snapshot.payload_retained
        and snapshot.row_count > 0
        and snapshot.market_wide
    ]
    completed = reader.completed_ids(candidates, cutoff)
    evidence: dict[date, str] = {}
    checked_payloads: set[tuple[str, str | None]] = set()
    knowledge = pl.col("knowledge_date").cast(pl.Date)
    visible = knowledge <= end_day
    if start is not None:
        visible &= knowledge >= date.fromisoformat(start)
    for baseline in sorted(
        candidates,
        key=lambda item: (item.request_end, item.created_at, item.snapshot_id),
        reverse=True,
    ):
        if baseline.request_end < min(missing).isoformat():
            break
        payload = (baseline.checksum, baseline.schema_fingerprint)
        if baseline.snapshot_id not in completed or payload in checked_payloads:
            continue
        # Compare each immutable payload once even when daily observations
        # repeat it across distinct request dates.
        prior = reader.read(baseline.snapshot_id, completed_before=cutoff).frame
        checked_payloads.add(payload)
        periods = set(
            prior.filter(visible).get_column("report_date").cast(pl.Date).to_list()
        )
        found = missing & periods
        for period in found:
            evidence[period] = baseline.snapshot_id
        missing -= found
        if not missing:
            break

    if not evidence:
        return None
    details = ", ".join(
        f"{day.isoformat()} ({evidence[day]})" for day in sorted(evidence)
    )
    observations = ", ".join(source_observation_ids()) or "none"
    return (
        f"Previously covered statement periods returned no rows: {details}. "
        f"Source observations: {observations}"
    )
