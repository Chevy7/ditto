"""Publish complete index weight observations with their actual receipt clocks."""

from datetime import UTC, datetime
from hashlib import sha256
from zoneinfo import ZoneInfo

import orjson
import polars as pl
from ditto_data.catalog.snapshot_reader import SnapshotReadService
from ditto_data.services.canonical_data import (
    BoundPublication,
    CanonicalDataService,
    CanonicalDataset,
    PublicationInputs,
)
from ditto_data.services.metadata_service import MetadataService

from ditto_application.exceptions import AppProcessError
from ditto_application.processes.ingestion.data_writer import (
    normalize_index_weight_rows,
    settle_same_issuer_dual_code,
)
from ditto_application.published_history import INDEX_WEIGHT_DATASET
from ditto_application.settings import ResearchExecutionSettings


class PrepareIndexWeights:
    """Build the standard index weight table from completed provider evidence."""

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
        """Publish a whole observation per index, date and receipt."""
        code_hash = sha256(self._implementation.code_version.encode()).hexdigest()
        environment_hash = self._implementation.environment_lock_hash

        def build() -> (
            tuple[dict[str, CanonicalDataset], PublicationInputs] | BoundPublication
        ):
            cutoff = datetime.now(UTC)
            snapshots = tuple(
                row
                for row in self._snapshots.list_snapshots(
                    dataset_id=INDEX_WEIGHT_DATASET, source="tushare"
                )
                if row.created_at <= cutoff
                and row.payload_retained
                and row.row_count
                and not row.research_withdrawn
            )
            completed = self._snapshots.completion_times(snapshots, cutoff)
            sources = tuple(sorted(completed))
            if not sources:
                raise AppProcessError("no completed index-weight observations")
            current = self._canonical.current_for_preparation(INDEX_WEIGHT_DATASET)
            if current is not None:
                inputs = current.manifest.inputs
                if (
                    inputs.source_observations == sources
                    and inputs.code_hash == code_hash
                    and inputs.environment_hash == environment_hash
                ):
                    return current
            rows: list[pl.DataFrame] = []
            for snapshot in snapshots:
                sid = snapshot.snapshot_id
                if sid not in completed:
                    continue
                frame = normalize_index_weight_rows(
                    self._snapshots.read(sid, completed_before=cutoff).frame
                )
                visible = max(completed[sid], snapshot.created_at)
                mapped = self._map_observation(frame, visible)
                rows.append(
                    mapped.select(
                        "index_id",
                        "trade_date",
                        "instrument_id",
                        "source_ticker",
                        "weight",
                    ).with_columns(
                        pl.lit(snapshot.source).alias("source"),
                        pl.lit(sid).alias("source_snapshot_id"),
                        pl.lit(snapshot.created_at.astimezone(UTC)).alias(
                            "observed_at"
                        ),
                        pl.lit(visible.astimezone(UTC)).alias("available_at"),
                        pl.lit(
                            visible.astimezone(ZoneInfo("Asia/Shanghai")).date()
                        ).alias("knowledge_date"),
                    )
                )
            frame = pl.concat(rows)
            mapping = (
                frame.select("source_ticker", "instrument_id")
                .unique()
                .sort("source_ticker", "instrument_id")
            )
            dataset = CanonicalDataset(
                frame,
                "trade_date",
                ("index_id", "trade_date", "source_snapshot_id", "source_ticker"),
            )
            return {INDEX_WEIGHT_DATASET: dataset}, PublicationInputs(
                scope_key=INDEX_WEIGHT_DATASET,
                source_observations=sources,
                source_cutoff=cutoff,
                mapping_hash=sha256(orjson.dumps(mapping.rows())).hexdigest(),
                rules_hash=sha256(b"index-weight-complete-observation/v1").hexdigest(),
                code_hash=code_hash,
                environment_hash=environment_hash,
                limitations=(
                    "Weight dates are observation dates. "
                    + "Only verified receipt and completion make a weight visible. "
                    + "Unknown identities remain in the original basket denominator.",
                ),
            )

        return self._canonical.publish_from(build)

    def _map_observation(
        self, frame: pl.DataFrame, available: datetime
    ) -> pl.DataFrame:
        parts: list[pl.DataFrame] = []
        for part in frame.partition_by("trade_date"):
            ids = self._metadata.instrument.resolve_instrument_ids_batch(
                part["source_ticker"].unique().to_list(),
                source="tushare",
                asof=str(part["trade_date"][0]),
                cutoff=available.isoformat(),
            )
            parts.append(
                part.with_columns(
                    pl.col("source_ticker")
                    .replace_strict(ids, default=None, return_dtype=pl.Int64)
                    .alias("instrument_id")
                )
            )
        linked = pl.concat(parts)
        return pl.concat(
            [
                settle_same_issuer_dual_code(
                    linked.filter(pl.col("instrument_id").is_not_null()),
                    "source_ticker",
                ),
                linked.filter(pl.col("instrument_id").is_null()),
            ]
        )
