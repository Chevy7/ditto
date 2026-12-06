"""Publish accepted ETF NAV disclosures with their own completed receipts."""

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
    CanonicalRead,
    PublicationInputs,
)
from ditto_data.services.market_service import MarketService
from ditto_data.services.metadata.instrument import SecurityQuery
from ditto_data.services.metadata_service import MetadataService

from ditto_application.exceptions import AppProcessError
from ditto_application.published_history import ETF_BASIC_DATASET, ETF_NAV_DATASET
from ditto_application.settings import ResearchExecutionSettings

_SHANGHAI = ZoneInfo("Asia/Shanghai")
_VALUE_KEY = (
    "source_ticker",
    "trade_date",
    "knowledge_date",
    "unit_nav",
    "acc_nav",
    "source",
)
_RULES = sha256(b"etf-nav-accepted-completed-disclosure/v1").hexdigest()


class PrepareEtfNav:
    """Bind the accepted disclosures to verified source values and ETF identities."""

    def __init__(
        self,
        snapshots: SnapshotReadService,
        canonical: CanonicalDataService,
        market: MarketService,
        metadata: MetadataService,
        implementation: ResearchExecutionSettings,
    ) -> None:
        self._snapshots = snapshots
        self._canonical = canonical
        self._market = market
        self._metadata = metadata
        self._implementation = implementation

    def run(self) -> str:
        """Build and atomically register the verified disclosures."""
        prepared = self._build()
        inputs = prepared[1]

        def check_current() -> (
            tuple[dict[str, CanonicalDataset], PublicationInputs] | BoundPublication
        ):
            current = self._canonical.current_for_preparation(ETF_NAV_DATASET)
            if (
                current is not None
                and current.manifest.inputs.source_cutoff > inputs.source_cutoff
            ):
                return current
            if (
                self._canonical.current_version_id(ETF_BASIC_DATASET)
                != inputs.context["listing_publication"]
            ):
                raise AppProcessError("ETF roster advanced during NAV preparation")
            return prepared

        return self._canonical.publish_from(check_current)

    def _build(self) -> tuple[dict[str, CanonicalDataset], PublicationInputs]:
        cutoff = datetime.now(UTC)
        roster = self._canonical.bind(scope_key=ETF_BASIC_DATASET)
        accepted = self._accepted_disclosures(roster.version_id)
        observations = self._receipt_observations(cutoff)
        rows = accepted.join(
            observations, on=_VALUE_KEY, how="left", nulls_equal=True, validate="m:1"
        )
        missing = rows["source_snapshot_id"].null_count()
        if missing:
            raise AppProcessError(
                f"{missing} ETF NAV disclosures lack completed evidence"
            )
        if rows.select(
            pl.any_horizontal(
                pl.col("unit_nav", "acc_nav").is_finite().not_().fill_null(False)
            ).any()
        ).item():
            raise AppProcessError("ETF NAV accepted values must be finite")
        rows = _visibility_times(rows)
        visible = rows.filter(
            (pl.col("available_at") <= cutoff) & pl.col("unit_nav").is_finite()
        )
        return {
            ETF_NAV_DATASET: CanonicalDataset(
                rows, "trade_date", ("instrument_id", "trade_date", "disclosure_key")
            )
        }, PublicationInputs(
            scope_key=ETF_NAV_DATASET,
            source_observations=tuple(sorted(rows["source_snapshot_id"].unique())),
            source_cutoff=cutoff,
            mapping_hash=sha256(
                orjson.dumps(
                    rows.select("source_ticker", "instrument_id")
                    .unique()
                    .sort("source_ticker", "instrument_id")
                    .rows()
                )
            ).hexdigest(),
            rules_hash=_RULES,
            code_hash=sha256(self._implementation.code_version.encode()).hexdigest(),
            environment_hash=self._implementation.environment_lock_hash,
            context={
                "listing_publication": roster.version_id,
                "measured_start": str(visible["trade_date"].min())
                if not visible.is_empty()
                else None,
                "measured_end": str(visible["trade_date"].max())
                if not visible.is_empty()
                else None,
                "unknown_disclosures": rows["disclosed_on"].null_count(),
                "missing_acc_nav": rows["acc_nav"].null_count(),
            },
            limitations=(
                "Undated observations qualify only for latest display after receipt.",
                "A later date-only disclosure qualifies after its local day.",
                "Observed ranges do not certify market-day coverage or execution use.",
            ),
        )

    def _accepted_disclosures(self, roster_id: str) -> pl.DataFrame:
        physical = self._market.get_etf_nav(include_revisions=True)
        if physical.is_empty():
            raise AppProcessError("ETF NAV ingestion storage has no rows")
        etfs = self._metadata.instrument.find_securities(
            SecurityQuery(asset_class="etf", is_active=None)
        )
        roster = self._canonical.bind(roster_id, scope_key=ETF_BASIC_DATASET)
        registered = self._canonical.read(
            roster, ETF_BASIC_DATASET, CanonicalRead(columns=("source_ticker",))
        ).unique()
        aliases = self._metadata.instrument.get_ticker_aliases(
            etfs["instrument_id"].to_list(), source="tushare"
        )
        pairs = (
            pl.DataFrame(
                [(ticker, iid) for ticker, iid, _ in aliases],
                schema={
                    "source_ticker": pl.String,
                    "instrument_id": etfs["instrument_id"].dtype,
                },
                orient="row",
            )
            .unique()
            .join(registered, on="source_ticker", how="semi")
        )
        accepted = physical.join(
            etfs.select("instrument_id"), on="instrument_id", how="semi"
        )
        if accepted.is_empty() or pairs["source_ticker"].is_duplicated().any():
            raise AppProcessError("no unambiguous registered ETF NAV market")
        if not accepted.join(
            pairs, on=("source_ticker", "instrument_id"), how="anti"
        ).is_empty():
            raise AppProcessError("ETF NAV has an unbound ETF identity")
        return accepted.select("instrument_id", *_VALUE_KEY)

    def _receipt_observations(self, cutoff: datetime) -> pl.DataFrame:
        receipts = tuple(
            snapshot
            for snapshot in self._snapshots.list_snapshots(dataset_id=ETF_NAV_DATASET)
            if snapshot.created_at <= cutoff
            and snapshot.row_count
            and snapshot.payload_retained
            and not snapshot.research_withdrawn
        )
        completed = self._snapshots.completion_times(receipts, cutoff)
        frames: list[pl.DataFrame] = []
        for snapshot in receipts:
            if snapshot.snapshot_id not in completed:
                continue
            contents = self._snapshots.read(
                snapshot.snapshot_id, completed_before=cutoff
            )
            observed = contents.observed_at or snapshot.created_at
            completion = completed[snapshot.snapshot_id]
            frames.append(
                contents.frame.with_columns(
                    pl.lit(snapshot.source).alias("source"),
                    pl.lit(snapshot.snapshot_id).alias("source_snapshot_id"),
                    pl.lit(observed.astimezone(UTC)).alias("observed_at"),
                    pl.lit(completion.astimezone(UTC)).alias("receipt_completed_at"),
                    pl.lit(
                        max(observed, snapshot.created_at, completion).astimezone(UTC)
                    ).alias("receipt_available_at"),
                ).select(
                    *_VALUE_KEY,
                    "source_snapshot_id",
                    "observed_at",
                    "receipt_completed_at",
                    "receipt_available_at",
                )
            )
        if not frames:
            raise AppProcessError("no completed ETF NAV source receipts")
        return (
            pl.concat(frames)
            .sort("receipt_available_at", "observed_at", "source_snapshot_id")
            .unique(_VALUE_KEY, keep="first")
        )


def _visibility_times(rows: pl.DataFrame) -> pl.DataFrame:
    disclosure = pl.col("disclosed_on")
    receipt = pl.col("receipt_available_at")
    day = receipt.dt.convert_time_zone(_SHANGHAI.key).dt.date()
    next_midnight = (
        disclosure.dt.offset_by("1d")
        .cast(pl.Datetime("us"))
        .dt.replace_time_zone(_SHANGHAI.key)
        .dt.convert_time_zone("UTC")
    )
    return (
        rows.rename({"knowledge_date": "disclosed_on"})
        .with_columns(
            pl.when(disclosure > day)
            .then(next_midnight)
            .otherwise(receipt)
            .alias("available_at"),
            disclosure.cast(pl.String).fill_null("").alias("disclosure_key"),
        )
        .with_columns(
            pl.col("available_at")
            .dt.convert_time_zone(_SHANGHAI.key)
            .dt.date()
            .alias("knowledge_date")
        )
    )
