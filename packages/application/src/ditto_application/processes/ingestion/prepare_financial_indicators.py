"""Publish each financial indicator disclosure once, with the value fetched last."""

from datetime import UTC, datetime
from hashlib import sha256
from zoneinfo import ZoneInfo

import orjson
import polars as pl
from ditto_data.catalog.snapshot_reader import SnapshotReadService
from ditto_data.catalog.source_snapshot import ProviderSnapshot
from ditto_data.services.canonical_data import (
    BoundPublication,
    CanonicalDataService,
    CanonicalDataset,
    CanonicalRead,
    PublicationInputs,
)
from ditto_data.services.metadata_service import MetadataService
from ditto_platform.foundation.storage import CORRECTION_FLAG_COLUMN
from pydantic import JsonValue

from ditto_application.exceptions import AppProcessError
from ditto_application.published_history import FINANCIAL_INDICATOR_DATASET
from ditto_application.settings import ResearchExecutionSettings

_IDENTITY = ("source_ticker", "report_date", "knowledge_date")
_CORRECTION = "provider_correction"
_SHANGHAI = ZoneInfo("Asia/Shanghai")
type _Receipt = tuple[datetime, ProviderSnapshot]


class PrepareFinancialIndicators:
    """Keep one row per disclosure; the value observed last covers earlier ones."""

    def __init__(
        self,
        snapshots: SnapshotReadService,
        metadata: MetadataService,
        canonical: CanonicalDataService,
        implementation: ResearchExecutionSettings,
    ) -> None:
        self._snapshots = snapshots
        self._metadata = metadata
        self._canonical = canonical
        self._implementation = implementation

    def run(self) -> str:
        """Use the existing publication lock to prevent a stale cutoff winning."""
        return self._canonical.publish_from(self._build)

    def _receipts(self, cutoff: datetime) -> list[_Receipt]:
        candidates = tuple(
            snapshot
            for snapshot in self._snapshots.list_snapshots(
                dataset_id=FINANCIAL_INDICATOR_DATASET, source="tushare"
            )
            if snapshot.created_at <= cutoff
            and snapshot.payload_retained
            and snapshot.row_count
            and not snapshot.research_withdrawn
        )
        completed = self._snapshots.completion_times(candidates, cutoff)
        return sorted(
            (
                (max(completed[row.snapshot_id], row.created_at), row)
                for row in candidates
                if row.snapshot_id in completed
            ),
            key=lambda item: (item[0], item[1].created_at, item[1].snapshot_id),
        )

    def _build(
        self,
    ) -> tuple[dict[str, CanonicalDataset], PublicationInputs] | BoundPublication:
        cutoff = datetime.now(UTC)
        receipts = self._receipts(cutoff)
        if not receipts:
            raise AppProcessError("no completed financial indicator observations")
        sources = tuple(snapshot.snapshot_id for _, snapshot in receipts)
        code_hash = sha256(self._implementation.code_version.encode()).hexdigest()
        environment_hash = self._implementation.environment_lock_hash
        current = self._canonical.current_for_preparation(FINANCIAL_INDICATOR_DATASET)
        received_at: list[JsonValue] = [
            available.isoformat() for available, _ in receipts
        ]
        frames: list[pl.LazyFrame] = []
        new_receipts = receipts
        if current is not None:
            inputs = current.manifest.inputs
            prior = len(inputs.source_observations)
            if (
                inputs.code_hash == code_hash
                and inputs.environment_hash == environment_hash
                and inputs.source_observations == sources[:prior]
                and inputs.context.get("receipt_availability") == received_at[:prior]
            ):
                new_receipts = receipts[prior:]
                if not new_receipts:
                    return current
                frames.append(
                    self._canonical.scan_verified(
                        current, FINANCIAL_INDICATOR_DATASET, CanonicalRead()
                    )
                )
        for available, snapshot in new_receipts:
            observed = self._snapshots.read(
                snapshot.snapshot_id, completed_before=cutoff
            ).frame
            batch = self._disclosure_rows(observed, available)
            if batch.height:
                frames.append(
                    batch.lazy().with_columns(
                        pl.lit(snapshot.source).alias("source"),
                        pl.lit(snapshot.snapshot_id).alias("source_snapshot_id"),
                    )
                )
        if not frames:
            raise AppProcessError(
                "financial indicator receipts contain no usable values"
            )
        # Frames follow receipt order, so the last row of a disclosure was fetched
        # last. A vendor correction still wins over a later plain re-fetch: proxy
        # backends that lag behind would otherwise bring the old value back.
        frame = (
            pl.concat(frames, how="diagonal_relaxed")
            .sort(_CORRECTION, maintain_order=True, nulls_last=False)
            .unique(_IDENTITY, keep="last", maintain_order=True)
        )
        mapping = (
            frame.select("source_ticker", "instrument_id")
            .unique()
            .sort("source_ticker", "instrument_id")
            .collect()
        )
        dataset = CanonicalDataset(
            frame,
            "report_date",
            (*_IDENTITY, "source_snapshot_id"),
        )
        return {FINANCIAL_INDICATOR_DATASET: dataset}, PublicationInputs(
            scope_key=FINANCIAL_INDICATOR_DATASET,
            source_observations=sources,
            source_cutoff=cutoff,
            mapping_hash=sha256(orjson.dumps(mapping.rows())).hexdigest(),
            rules_hash=sha256(b"financial-indicator-latest-disclosure/v2").hexdigest(),
            code_hash=code_hash,
            environment_hash=environment_hash,
            limitations=(),
            context={"receipt_availability": received_at},
        )

    def _disclosure_rows(
        self, observed: pl.DataFrame, available: datetime
    ) -> pl.DataFrame:
        usable = observed.with_columns(
            pl.col("report_date", "knowledge_date").cast(pl.Date)
        ).filter(
            pl.col("knowledge_date") >= pl.col("report_date"),
            pl.col("knowledge_date") <= available.astimezone(_SHANGHAI).date(),
        )
        if usable.is_empty():
            return usable
        metrics = sorted(set(usable.columns) - {*_IDENTITY, CORRECTION_FLAG_COLUMN})
        correction = (
            pl.col(CORRECTION_FLAG_COLUMN).cast(pl.Boolean)
            if CORRECTION_FLAG_COLUMN in usable.columns
            else pl.lit(None, dtype=pl.Boolean)
        )
        parts: list[pl.DataFrame] = []
        for dated in usable.partition_by("knowledge_date"):
            ids = self._metadata.instrument.resolve_instrument_ids_batch(
                dated["source_ticker"].unique().to_list(),
                source="tushare",
                asof=str(dated["knowledge_date"][0]),
                cutoff=available.isoformat(),
            )
            parts.append(
                dated.select(
                    *_IDENTITY,
                    correction.alias(_CORRECTION),
                    pl.col("source_ticker")
                    .replace_strict(ids, default=None, return_dtype=pl.Int64)
                    .alias("instrument_id"),
                    *(
                        pl.when(pl.col(name).cast(pl.Float64).is_finite())
                        .then(pl.col(name))
                        .otherwise(None)
                        .cast(pl.Float64)
                        .alias(name)
                        for name in metrics
                    ),
                )
            )
        return pl.concat(parts)
