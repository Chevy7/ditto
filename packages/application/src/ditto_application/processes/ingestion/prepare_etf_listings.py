"""Publish complete ETF listing receipts with their actual visibility times."""

from datetime import UTC, datetime
from hashlib import sha256
from zoneinfo import ZoneInfo

import polars as pl
from ditto_data.catalog.snapshot_reader import SnapshotReadService
from ditto_data.services.canonical_data import (
    BoundPublication,
    CanonicalDataService,
    CanonicalDataset,
    PublicationInputs,
)
from pydantic import JsonValue

from ditto_application.exceptions import AppProcessError
from ditto_application.published_history import ETF_BASIC_DATASET
from ditto_application.settings import ResearchExecutionSettings

_LISTING = ("exchange", "ticker", "list_date")
_SHANGHAI = ZoneInfo("Asia/Shanghai")


class PrepareETFListings:
    """Retain each market roster for point-in-time listing and retirement reads."""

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
        """Publish the verified listing history and return its complete version."""
        return self._canonical.publish_from(self._build)

    def _build(
        self,
    ) -> tuple[dict[str, CanonicalDataset], PublicationInputs] | BoundPublication:
        cutoff = datetime.now(UTC)
        candidates = tuple(
            snapshot
            for snapshot in self._snapshots.list_snapshots(
                dataset_id=ETF_BASIC_DATASET, source="tushare"
            )
            if snapshot.created_at <= cutoff
            and snapshot.market_wide
            and snapshot.payload_retained
            and snapshot.row_count
            and not snapshot.research_withdrawn
            and '"list_status"' in (snapshot.schema_fingerprint or "")
        )
        completed = self._snapshots.completion_times(candidates, cutoff)
        receipts = sorted(
            (snapshot for snapshot in candidates if snapshot.snapshot_id in completed),
            key=lambda snapshot: (snapshot.created_at, snapshot.snapshot_id),
        )
        if not receipts:
            raise AppProcessError("no completed ETF listing receipts")
        source_ids = tuple(snapshot.snapshot_id for snapshot in receipts)
        availability = {
            snapshot.snapshot_id: max(
                snapshot.created_at, completed[snapshot.snapshot_id]
            ).astimezone(UTC)
            for snapshot in receipts
        }
        times: list[JsonValue] = [availability[key].isoformat() for key in source_ids]
        code_hash = sha256(self._implementation.code_version.encode()).hexdigest()
        environment = self._implementation.environment_lock_hash
        current = self._canonical.current_for_preparation(ETF_BASIC_DATASET)
        if current is not None:
            prior = current.manifest.inputs
            if (
                prior.source_observations == source_ids
                and prior.context.get("receipt_availability") == times
                and prior.code_hash == code_hash
                and prior.environment_hash == environment
            ):
                return current

        frames: list[pl.DataFrame] = []
        for snapshot in receipts:
            frame = self._snapshots.read(
                snapshot.snapshot_id, completed_before=cutoff
            ).frame
            available = availability[snapshot.snapshot_id]
            observed = snapshot.created_at.astimezone(UTC)
            frames.append(
                self._listings(frame).with_columns(
                    pl.lit(snapshot.snapshot_id).alias("source_snapshot_id"),
                    pl.lit(observed).alias("observed_at"),
                    pl.lit(available).alias("available_at"),
                    pl.lit(available.astimezone(_SHANGHAI).date()).alias(
                        "knowledge_date"
                    ),
                )
            )
        return {
            ETF_BASIC_DATASET: CanonicalDataset(
                pl.concat(frames), "knowledge_date", (*_LISTING, "source_snapshot_id")
            )
        }, PublicationInputs(
            scope_key=ETF_BASIC_DATASET,
            source_observations=source_ids,
            source_cutoff=cutoff,
            mapping_hash=sha256(b"etf-exchange-ticker-and-listing-date/v1").hexdigest(),
            rules_hash=sha256(b"completed-market-etf-listing-receipt/v1").hexdigest(),
            code_hash=code_hash,
            environment_hash=environment,
            context={"receipt_availability": times},
            limitations=(
                "Legacy receipts without listing status cannot certify that status.",
                "Missing delisting dates remain unknown.",
            ),
        )

    @staticmethod
    def _listings(frame: pl.DataFrame) -> pl.DataFrame:
        exit_date = (
            pl.col("delist_date").cast(pl.Date)
            if "delist_date" in frame.columns
            else pl.lit(None, dtype=pl.Date)
        )
        rows = (
            frame.with_columns(pl.col("list_date").cast(pl.Date))
            .filter(pl.col("list_status").is_in(("L", "D")))
            .select(
                *_LISTING,
                "source_ticker",
                "list_status",
                pl.when(
                    (pl.col("list_status") == "D") & (exit_date > pl.col("list_date"))
                )
                .then(exit_date)
                .alias("delist_date"),
            )
            .drop_nulls(subset=[*_LISTING, "source_ticker"])
            .unique()
        )
        if (
            rows.is_empty()
            or rows.select(pl.struct(_LISTING).is_duplicated().any()).item()
        ):
            raise AppProcessError(
                "ETF listing receipt has no unambiguous market roster"
            )
        return rows
