"""Publish weekly pledge statistics with their verified receipt times."""

from datetime import UTC, date, datetime
from hashlib import sha256
from zoneinfo import ZoneInfo

import polars as pl
from ditto_data.catalog.snapshot_reader import SnapshotReadService
from ditto_data.catalog.source_snapshot import ProviderSnapshot
from ditto_data.services.canonical_data import (
    BoundPublication,
    CanonicalDataService,
    CanonicalDataset,
    PublicationInputs,
)
from pydantic import JsonValue

from ditto_application.exceptions import AppProcessError
from ditto_application.published_history import PLEDGE_RATIO_DATASET
from ditto_application.settings import ResearchExecutionSettings

_KEY = ("source_ticker", "report_date")
_VALUES = ("pledge_ratio", "pledge_shares", "total_shares")
_CLOCK = (*_KEY, "available_at", "observed_at")
_SHANGHAI = ZoneInfo("Asia/Shanghai")


class PreparePledgeHistory:
    """Materialize the actual revisions from completed provider receipts."""

    def __init__(
        self,
        snapshots: SnapshotReadService,
        canonical: CanonicalDataService,
        implementation: ResearchExecutionSettings,
    ) -> None:
        self._snapshots = snapshots
        self._canonical = canonical
        self._implementation = implementation

    def run(self) -> str:
        """Publish a fixed history independently of daily market data."""
        return self._canonical.publish_from(self._build)

    def _build(
        self,
    ) -> tuple[dict[str, CanonicalDataset], PublicationInputs] | BoundPublication:
        cutoff = datetime.now(UTC)
        candidates = tuple(
            snapshot
            for snapshot in self._snapshots.list_snapshots(
                dataset_id=PLEDGE_RATIO_DATASET, source="tushare"
            )
            if snapshot.created_at <= cutoff
            and snapshot.payload_retained
            and snapshot.row_count
            and not snapshot.research_withdrawn
            and (snapshot.market_wide or snapshot.source_ticker_scope)
        )
        completed = self._snapshots.completion_times(candidates, cutoff)
        receipts = sorted(
            (
                (max(completed[row.snapshot_id], row.created_at), row)
                for row in candidates
                if row.snapshot_id in completed
            ),
            key=lambda item: (item[0], item[1].created_at, item[1].snapshot_id),
        )
        if not receipts:
            raise AppProcessError("no completed pledge ratio observations")
        sources = tuple(snapshot.snapshot_id for _, snapshot in receipts)
        availability: list[JsonValue] = [stamp.isoformat() for stamp, _ in receipts]
        code_hash = sha256(self._implementation.code_version.encode()).hexdigest()
        environment = self._implementation.environment_lock_hash
        current = self._canonical.current_for_preparation(PLEDGE_RATIO_DATASET)
        if current is not None:
            prior = current.manifest.inputs
            if (
                prior.source_observations == sources
                and prior.context.get("receipt_availability") == availability
                and prior.code_hash == code_hash
                and prior.environment_hash == environment
            ):
                return current

        rows = pl.concat(
            [self._rows(snapshot, cutoff, stamp) for stamp, snapshot in receipts]
        ).sort(*_CLOCK, "source_snapshot_id")
        observations = rows.unique(
            subset=(*_CLOCK, *_VALUES), keep="first", maintain_order=True
        )
        if observations.select(pl.struct(_CLOCK).is_duplicated().any()).item():
            raise AppProcessError(
                "pledge ratio receipts have conflicting values at one time"
            )
        values = pl.struct(_VALUES)
        versions = observations.filter(values.ne_missing(values.shift(1).over(_KEY)))
        if versions.is_empty():
            raise AppProcessError(
                "pledge ratio receipts contain no usable observations"
            )
        return {
            PLEDGE_RATIO_DATASET: CanonicalDataset(
                versions,
                "report_date",
                (*_KEY, "source_snapshot_id"),
            )
        }, PublicationInputs(
            scope_key=PLEDGE_RATIO_DATASET,
            source_observations=sources,
            source_cutoff=cutoff,
            mapping_hash=sha256(b"native-pledge-ticker/v1").hexdigest(),
            rules_hash=sha256(b"verified-pledge-receipt/v1").hexdigest(),
            code_hash=code_hash,
            environment_hash=environment,
            context={"receipt_availability": availability},
            limitations=(
                "Pledge statistics become visible at completed receipt time.",
            ),
        )

    def _rows(
        self, snapshot: ProviderSnapshot, cutoff: datetime, available: datetime
    ) -> pl.DataFrame:
        frame = self._snapshots.read(
            snapshot.snapshot_id, completed_before=cutoff
        ).frame
        day = available.astimezone(_SHANGHAI).date()
        latest_period = min(day, date.fromisoformat(snapshot.request_end))
        frame = frame.filter(
            pl.col("report_date") <= latest_period,
            pl.col("source_ticker").is_not_null(),
        )
        if scope := snapshot.source_ticker_scope:
            frame = frame.filter(pl.col("source_ticker").is_in(scope))
        return frame.select(
            *_KEY,
            *(
                pl.col(field).cast(pl.Float64)
                if field in frame.columns
                else pl.lit(None, dtype=pl.Float64).alias(field)
                for field in _VALUES
            ),
            pl.lit(snapshot.snapshot_id).alias("source_snapshot_id"),
            pl.lit(snapshot.created_at.astimezone(UTC)).alias("observed_at"),
            pl.lit(available.astimezone(UTC)).alias("available_at"),
            pl.lit(day).alias("knowledge_date"),
        )
