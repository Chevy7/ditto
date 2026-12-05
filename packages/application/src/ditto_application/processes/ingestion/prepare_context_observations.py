"""Publish the dated index and macro observations used by market context."""

from datetime import UTC, datetime
from hashlib import sha256

import polars as pl
from ditto_data.catalog.snapshot_reader import SnapshotReadService
from ditto_data.catalog.source_snapshot import ProviderSnapshot
from ditto_data.services.canonical_data import (
    BoundPublication,
    CanonicalDataService,
    CanonicalDataset,
    PublicationInputs,
)

from ditto_application.exceptions import AppProcessError
from ditto_application.market_context_observations import (
    CONTEXT_OBSERVATION_KEYS,
    CONTEXT_OBSERVATION_SCOPE,
    normalize_context_observation,
)
from ditto_application.settings import ResearchExecutionSettings

_RULES_HASH = sha256(b"market-context-receipt-observations/v1").hexdigest()


class PrepareContextObservations:
    """Publish exact versions with separate event, receipt and completion clocks."""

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
        """Install the qualified normalized observations in one immutable scope."""
        return self._canonical.publish_from(self._build)

    def _build(
        self,
    ) -> tuple[dict[str, CanonicalDataset], PublicationInputs] | BoundPublication:
        cutoff = datetime.now(UTC)
        candidates = tuple(
            snapshot
            for dataset in CONTEXT_OBSERVATION_KEYS
            for snapshot in self._snapshots.list_snapshots(dataset_id=dataset)
            if snapshot.row_count
            and snapshot.payload_retained
            and snapshot.created_at <= cutoff
            and not snapshot.research_withdrawn
        )
        completed = self._snapshots.completion_times(candidates, cutoff)
        sources = tuple(sorted(completed))
        code = sha256(self._implementation.code_version.encode()).hexdigest()
        environment = self._implementation.environment_lock_hash
        current = self._canonical.current_for_preparation(CONTEXT_OBSERVATION_SCOPE)
        if current is not None:
            previous = current.manifest.inputs
            if (
                previous.source_observations == sources
                and previous.code_hash == code
                and previous.environment_hash == environment
            ):
                return current
        frames: dict[str, list[pl.DataFrame]] = {}
        for snapshot in candidates:
            if snapshot.snapshot_id in completed:
                observation = self._observation(
                    snapshot, completed[snapshot.snapshot_id], cutoff
                )
                frames.setdefault(snapshot.dataset_id, []).append(observation)
        datasets = {
            name: CanonicalDataset(
                pl.concat(parts, how="diagonal_relaxed"),
                "observation_date",
                (
                    CONTEXT_OBSERVATION_KEYS[name],
                    "event_time",
                    "available_at",
                    "source_snapshot_id",
                ),
            )
            for name, parts in frames.items()
        }
        if "index_daily" not in datasets:
            raise AppProcessError("market context has no completed index quotes")
        return datasets, PublicationInputs(
            scope_key=CONTEXT_OBSERVATION_SCOPE,
            source_observations=sources,
            source_cutoff=cutoff,
            mapping_hash=_RULES_HASH,
            rules_hash=_RULES_HASH,
            code_hash=code,
            environment_hash=environment,
            limitations=(
                "Observation versions require their original source receipt and "
                + "recorded COMPLETE time. Global indexes remain display-only.",
            ),
        )

    def _observation(
        self, snapshot: ProviderSnapshot, completed_at: datetime, cutoff: datetime
    ) -> pl.DataFrame:
        frame = normalize_context_observation(
            snapshot,
            self._snapshots.read(snapshot.snapshot_id, completed_before=cutoff).frame,
        ).with_columns(pl.lit(snapshot.source).alias("source"))
        receipt = pl.lit(snapshot.created_at.astimezone(UTC))
        return frame.with_columns(
            pl.col("event_time")
            .dt.convert_time_zone("Asia/Shanghai")
            .dt.date()
            .alias("observation_date"),
            pl.max_horizontal("published_at", receipt).alias("published_at"),
            pl.max_horizontal(
                "available_at",
                "published_at",
                receipt,
                pl.lit(completed_at.astimezone(UTC)),
            ).alias("available_at"),
        ).unique()
