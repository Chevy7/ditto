"""Publish dated universe intervals from an exact set of completed receipts."""

from datetime import UTC, date, datetime, timedelta
from hashlib import sha256
from zoneinfo import ZoneInfo

import orjson
import polars as pl
from ditto_data.catalog.snapshot_reader import SnapshotContents, SnapshotReadService
from ditto_data.services.canonical_data import (
    BoundPublication,
    CanonicalDataService,
    CanonicalDataset,
    PublicationInputs,
)
from ditto_data.services.historical_universe import (
    project_basic_master_intervals,
    project_daily_status_intervals,
    validate_history,
)
from ditto_data.services.metadata_service import MetadataService
from ditto_platform.foundation.json_types import JsonValue

from ditto_application.exceptions import AppQueryError
from ditto_application.queries.historical_universe import (
    HistoricalUniverseSources,
    empty_published_history,
)
from ditto_application.queries.index_weights import (
    read_index_weight_observations,
    visible_index_weight_basket,
)
from ditto_application.settings import ResearchExecutionSettings

_SHANGHAI = ZoneInfo("Asia/Shanghai")
_RULES = sha256(b"historical-universe-completed-intervals/v1").hexdigest()


class PrepareHistoricalUniverse:
    """Build one reusable standard version for explicitly named source chains."""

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

    def run(self, sources: HistoricalUniverseSources) -> str:
        """Verify and publish the requested receipt set once."""
        try:
            return self._canonical.publish_from(lambda: self._prepare(sources))
        except (OSError, ValueError, pl.exceptions.PolarsError) as error:
            raise AppQueryError(str(error)) from error

    def _prepare(
        self, sources: HistoricalUniverseSources
    ) -> tuple[dict[str, CanonicalDataset], PublicationInputs] | BoundPublication:
        code = sha256(self._implementation.code_version.encode()).hexdigest()
        environment = self._implementation.environment_lock_hash
        existing = self._canonical.current_for_preparation(sources.publication_scope)
        if existing is not None:
            inputs = existing.manifest.inputs
            if (
                inputs.source_observations == sources.snapshot_ids
                and inputs.rules_hash == _RULES
                and inputs.code_hash == code
                and inputs.environment_hash == environment
            ):
                return existing
        now = datetime.now(UTC)
        datasets: dict[str, CanonicalDataset] = {}
        receipts: dict[str, datetime] = {}
        unmapped: dict[str, list[str]] = {}
        for slot, dataset, fields, ids in sources.slots():
            published, times, missing = self._prepare_slot(
                slot, dataset, fields, ids, sources.index_id, now
            )
            if published is not None:
                datasets[slot] = published
            receipts.update(times)
            unmapped.update(missing)
        if "master" not in datasets:
            raise AppQueryError("HISTORY_SCOPE_EMPTY")
        clock_metadata: dict[str, JsonValue] = {
            sid: stamp.isoformat() for sid, stamp in receipts.items()
        }
        missing_metadata: dict[str, JsonValue] = {
            sid: list(codes) for sid, codes in unmapped.items()
        }
        return datasets, PublicationInputs(
            scope_key=sources.publication_scope,
            source_observations=sources.snapshot_ids,
            source_cutoff=max(receipts.values()),
            mapping_hash=sha256(
                orjson.dumps(clock_metadata, option=orjson.OPT_SORT_KEYS)
            ).hexdigest(),
            rules_hash=_RULES,
            code_hash=code,
            environment_hash=environment,
            limitations=(
                "Unlinked source codes are retained in the receipt evidence.",
            ),
            context={
                "receipt_times": clock_metadata,
                "unmapped_tickers": missing_metadata,
            },
        )

    def _prepare_slot(
        self,
        slot: str,
        dataset: str,
        fields: tuple[str, ...],
        ids: tuple[str, ...],
        index_id: str | None,
        cutoff: datetime,
    ) -> tuple[CanonicalDataset | None, dict[str, datetime], dict[str, list[str]]]:
        candidates = tuple(
            row
            for row in self._snapshots.list_snapshots(dataset_id=dataset)
            if row.snapshot_id in ids
            and row.payload_retained
            and row.schema_fingerprint is not None
            and not row.research_withdrawn
            and not row.known_report_period_gaps
        )
        completed = self._snapshots.completion_times(candidates, cutoff)
        if set(completed) != set(ids):
            raise AppQueryError(f"HISTORY_DATA_INCOMPLETE: {dataset}")
        rows: list[pl.DataFrame] = []
        clocks: dict[str, datetime] = {}
        missing: dict[str, list[str]] = {}
        source_versions: set[str] = set()
        for item in candidates:
            sid = item.snapshot_id
            contents = self._snapshots.read(sid, completed_before=cutoff)
            observed = max(
                completed[sid], item.created_at, contents.observed_at or item.created_at
            ).astimezone(UTC)
            frame, source_version = self._normalize(
                slot, fields, contents, index_id, observed
            )
            if source_version is not None:
                source_versions.add(source_version)
            if slot != "membership" and "source_ticker" in contents.frame.columns:
                keys = (
                    ["source_ticker", "trade_date"]
                    if slot == "status"
                    else ["source_ticker"]
                )
                codes = (
                    (
                        contents.frame.join(
                            frame.select(keys).unique(), on=keys, how="anti"
                        )
                        .get_column("source_ticker")
                        .drop_nulls()
                        .unique()
                        .sort()
                        .to_list()
                    )
                    if set(keys).issubset(frame.columns)
                    else []
                )
                if codes:
                    missing[sid] = codes
            clocks[sid] = observed
            if frame.height:
                validate_history(frame, fields)
                rows.append(
                    frame.select(fields).with_columns(
                        pl.col("publication_at", "available_at").dt.convert_time_zone(
                            "UTC"
                        ),
                        pl.lit(sid).alias("source_snapshot_id"),
                    )
                )
        if len(source_versions) > 1:
            raise AppQueryError("HISTORY_INDEX_PUBLICATION_CONFLICT")
        prepared = (
            CanonicalDataset(
                pl.concat(rows, how="vertical_relaxed"),
                "effective_from",
                (
                    "instrument_id",
                    "effective_from",
                    "available_at",
                    "publication_at",
                    "source_snapshot_id",
                ),
                time_semantics="execution",
                source_publication_id=next(iter(source_versions), None),
            )
            if rows
            else None
        )
        return prepared, clocks, missing

    def _normalize(
        self,
        slot: str,
        fields: tuple[str, ...],
        contents: SnapshotContents,
        index_id: str | None,
        observed: datetime,
    ) -> tuple[pl.DataFrame, str | None]:
        frame = contents.frame
        if frame.is_empty():
            return empty_published_history(fields), None
        if set(fields).issubset(frame.columns):
            return frame, None
        if slot == "membership":
            if index_id is None:
                raise AppQueryError("MEMBERSHIP_SCOPE_MISSING")
            return self._published_membership(
                index_id, contents.snapshot.snapshot_id, observed
            )
        source = contents.snapshot.source

        def resolve(tickers: list[str], asof: str) -> dict[str, int]:
            return self._metadata.instrument.resolve_instrument_ids_batch(
                tickers, source, asof, cutoff=observed.isoformat()
            )

        if slot == "master":
            if "tracking_index" in fields and "tracking_index" not in frame.columns:
                frame = frame.with_columns(
                    pl.lit(None, dtype=pl.String).alias("tracking_index")
                )
            return project_basic_master_intervals(
                frame,
                observed_at=observed.astimezone(_SHANGHAI),
                resolve_instrument=resolve,
            ), None
        if (
            contents.snapshot.dataset_id == "etf_daily"
            and "is_suspended" not in frame.columns
        ):
            volume = pl.col("volume")
            frame = frame.with_columns(
                pl.when(volume.is_finite() & (volume > 0))
                .then(pl.lit(False))
                .alias("is_suspended")
            )
        return project_daily_status_intervals(
            frame, observed_at=observed, resolve_instrument=resolve
        ), None

    def _published_membership(
        self, index_id: str, snapshot_id: str, observed: datetime
    ) -> tuple[pl.DataFrame, str]:
        weights = read_index_weight_observations(
            self._canonical, index_id, observed.astimezone(_SHANGHAI).date()
        ).filter(pl.col("source_snapshot_id") == snapshot_id)
        if weights.is_empty():
            raise AppQueryError("HISTORY_INDEX_WEIGHT_SOURCE_MISSING")
        version_id: str = weights["data_version_id"][0]
        dates: list[date] = sorted(weights["trade_date"].unique())
        parts: list[pl.DataFrame] = []
        for first, last in zip(dates, [*dates[1:], None], strict=True):
            batch = weights.filter(pl.col("trade_date") == first)
            basket_available = batch["available_at"].max()
            if (
                not isinstance(basket_available, datetime)
                or basket_available.utcoffset() is None
            ):
                raise AppQueryError("HISTORY_TIME_EVIDENCE_MISSING")
            available = max(observed, basket_available)
            basket = visible_index_weight_basket(
                batch,
                first,
                before=available + timedelta(microseconds=1),
                allow_external_sse_members=index_id == "000001.SH",
            )
            parts.append(
                basket.drop_nulls("instrument_id").with_columns(
                    pl.lit(first).alias("effective_from"),
                    pl.lit(last, dtype=pl.Date).alias("effective_to"),
                    pl.lit(available).alias("publication_at"),
                    pl.lit(available).alias("available_at"),
                )
            )
        return pl.concat(parts), version_id
