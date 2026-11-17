"""Materialization inputs bound to one immutable canonical publication."""

from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path

import polars as pl
from ditto_data.services.canonical_data import (
    BoundPublication,
    CanonicalDataService,
    CanonicalRead,
)
from ditto_data.services.market_adjustment import adjust_retained_bars
from ditto_data.services.market_types import AdjType
from ditto_features.materialization.dependency_registry import dependency_contracts
from ditto_features.services.derived.artifact_reader import DerivedArtifactReader
from ditto_features.services.derived_catalog_service import DerivedCatalogService

from ditto_application.processes.ingestion.frozen_history import PublishedHistoryScope
from ditto_application.processes.materialization.dependencies import (
    classify_dependencies,
    join_frames,
    prepare_derived_frame,
    prepare_market_frame,
    resolve_adj_type,
)
from ditto_application.processes.materialization.source_snapshot_resolver import (
    SourceSnapshotProvenance,
)
from ditto_application.processes.materialization.types import DerivedInput, InputContext


class RuntimeDerivedInputProvider:
    """Return verified facts together with the identities actually read."""

    def __init__(
        self,
        *,
        canonical: CanonicalDataService,
        catalog_service: DerivedCatalogService,
        artifact_root: Path,
    ) -> None:
        self._canonical = canonical
        self._catalog = catalog_service
        self._artifact_reader = DerivedArtifactReader(
            catalog_service=catalog_service,
            artifact_root=artifact_root,
        )

    def load_input(self, context: InputContext) -> DerivedInput:
        """Bind once; never fall back to raw replay or mutable market partitions."""
        bound, scope = self._bind(context)
        end = date.fromisoformat(context.plan.compute_end)
        market, etf, derived = classify_dependencies(context.dependencies)
        if (market and scope.asset_class != "stock") or (
            etf and scope.asset_class != "etf"
        ):
            raise ValueError("dependency asset class differs from canonical scope")
        # ponytail: replay the complete published prefix for exact recursive state;
        # trim only after a measured checkpoint implementation proves equivalence.
        query = CanonicalRead(
            start=scope.start,
            end=end,
            instrument_ids=tuple(sorted(set(scope.ticker_ids.values()))),
        )
        keys = [*context.spec.entity_keys, *context.spec.effective_time_keys]
        frames: list[pl.DataFrame] = []
        identities = [f"canonical:{bound.version_id}"]
        for contract in dependency_contracts(context.dependencies):
            raw = _with_availability(
                self._canonical.read(bound, contract.catalog_dataset_id, query),
                bound.manifest.inputs.source_cutoff,
            )
            adj = AdjType(resolve_adj_type(context.spec))
            if (
                contract.catalog_dataset_id in {"stock_daily", "etf_daily"}
                and adj != AdjType.NONE
            ):
                factors = _with_availability(
                    self._canonical.read(
                        bound,
                        "adj_factor"
                        if scope.asset_class == "stock"
                        else "etf_adj_factor",
                        query,
                    ),
                    bound.manifest.inputs.source_cutoff,
                )
                raw = adjust_retained_bars(raw, factors, adj=adj, asof=None)
                # Adjustment anchors depend on the retained factor prefix too.
                availability = factors.group_by("instrument_id").agg(
                    pl.col("availability_time").max().alias("factor_available")
                )
                raw = raw.join(availability, on="instrument_id").with_columns(
                    pl.max_horizontal("availability_time", "factor_available").alias(
                        "availability_time"
                    )
                )
            frames.append(
                prepare_market_frame(
                    raw,
                    join_keys=keys,
                    value_columns=set(contract.required_columns),
                    availability_column="availability_time",
                    contract=contract,
                )
            )
        for derived_id in derived:
            upstream, used = self._load_derived(
                derived_id, bound.version_id, scope.start, end
            )
            identities.extend(used)
            frames.append(
                prepare_derived_frame(upstream, join_keys=keys, column_name=derived_id)
            )
        if not frames:
            raise ValueError("materialization has no published input dependencies")
        frame = join_frames(frames, join_keys=keys)
        if context.plan.requires_full_day:
            frame = _dated_members(frame, scope)
        provenance = SourceSnapshotProvenance.from_ids(identities)
        loaded = DerivedInput(
            frame=frame,
            source_snapshot_id=provenance.source_snapshot_id,
            source_snapshot_ids=provenance.source_snapshot_ids,
            data_version_id=bound.version_id,
            data_limitations=bound.manifest.inputs.limitations,
            knowledge_cutoff=bound.manifest.inputs.source_cutoff.isoformat(),
            history_start=scope.start.isoformat(),
            history_end=scope.end.isoformat(),
        )
        self.assert_usable(loaded)
        return loaded

    def _bind(
        self, context: InputContext
    ) -> tuple[BoundPublication, PublishedHistoryScope]:
        """Validate the requested identity and its semantic scope before any read."""
        identity = context.request.source_snapshot_id
        if identity is not None and not identity.startswith("canonical:"):
            raise ValueError("materialization requires a canonical data version")
        if identity is None and context.spec.universe_id is None:
            raise ValueError("select a canonical data version before materialization")
        bound = self._canonical.bind(
            identity.removeprefix("canonical:") if identity is not None else None,
            scope_key=context.spec.universe_id,
        )
        scope = PublishedHistoryScope.model_validate(bound.manifest.inputs.context)
        start, end = (
            date.fromisoformat(context.request.request_start),
            date.fromisoformat(context.plan.compute_end),
        )
        if start < scope.start or end > scope.end or start > end:
            raise ValueError("materialization window exceeds canonical history")
        if context.spec.entity_keys != (
            "instrument_id",
        ) or context.spec.effective_time_keys != ("trade_date",):
            raise ValueError(
                "canonical materialization requires daily instrument inputs"
            )
        return bound, scope

    def assert_usable(self, loaded: DerivedInput) -> None:
        """Refuse revoked inputs even when computation already completed."""
        if loaded.data_version_id is None:
            raise ValueError("materialization input lacks canonical identity")
        self._canonical.bind(loaded.data_version_id)

    def _load_derived(
        self, derived_id: str, data_version_id: str, start: date, end: date
    ) -> tuple[pl.DataFrame, list[str]]:
        version = self._artifact_reader.resolve_offline_version(derived_id)
        remaining = {str(year) for year in range(start.year, end.year + 1)}
        frames: list[pl.DataFrame] = []
        identities: list[str] = []
        for run in reversed(self._catalog.list_successful_runs(derived_id, version)):
            manifest = self._artifact_reader.read_run_manifest(
                derived_id, version, run.run_id
            )
            if manifest is None or manifest.get("data_version_id") != data_version_id:
                continue
            years = {
                item.partition_key
                for item in self._catalog.list_partitions(
                    derived_id, version, run.run_id
                )
            } & remaining
            if not years:
                continue
            for year in years:
                required_start = max(start, date(int(year), 1, 1)).isoformat()
                required_end = min(end, date(int(year), 12, 31)).isoformat()
                if run.request_start > required_start or run.request_end < required_end:
                    raise ValueError(
                        f"upstream {derived_id} lacks the required published prefix"
                    )
            frame = self._artifact_reader.read_run_frame(
                derived_id, version, run.run_id
            )
            frames.append(
                frame.filter(
                    pl.col("trade_date").cast(pl.String).str.slice(0, 4).is_in(years)
                )
            )
            identities.append(
                f"derived:{derived_id}:v{version}:{run.run_id}:{manifest['manifest_hash']}"
            )
            remaining -= years
            if not remaining:
                break
        if remaining:
            raise ValueError(
                f"upstream {derived_id} lacks this canonical version's history"
            )
        return pl.concat(frames, how="diagonal_relaxed").filter(
            pl.col("trade_date").is_between(start, end)
        ), identities


def _with_availability(frame: pl.DataFrame, cutoff: datetime) -> pl.DataFrame:
    """Daily facts are known no earlier than close and their publication anchors."""
    for column in ("knowledge_date", "source_snapshot_id"):
        if column not in frame.columns or frame[column].null_count():
            raise ValueError(f"canonical factor input lacks {column}")
    anchors = [
        pl.col("knowledge_date")
        .cast(pl.Date)
        .cast(pl.Datetime)
        .dt.replace_time_zone("Asia/Shanghai")
        .dt.convert_time_zone("UTC"),
        (pl.col("trade_date").cast(pl.Date).cast(pl.Datetime) + pl.duration(hours=15))
        .dt.replace_time_zone("Asia/Shanghai")
        .dt.convert_time_zone("UTC"),
    ]
    for column in ("published_at", "available_at"):
        if column not in frame.columns or frame[column].null_count() == frame.height:
            continue
        values = frame[column].cast(pl.String).drop_nulls()
        if not values.str.contains(r"(?:Z|[+-]\d{2}:\d{2})$").all():
            raise ValueError(f"{column} requires a timezone")
        anchors.append(pl.col(column).cast(pl.String).str.to_datetime(time_zone="UTC"))
    return frame.with_columns(
        pl.max_horizontal(anchors).alias("availability_time")
    ).filter(pl.col("availability_time") <= cutoff.astimezone(UTC))


def _dated_members(frame: pl.DataFrame, scope: PublishedHistoryScope) -> pl.DataFrame:
    """Select the frozen membership on each date before cross-section operators."""
    if not scope.membership_intervals:
        raise ValueError("cross-section materialization requires dated membership")
    intervals = pl.DataFrame(scope.membership_intervals).with_columns(
        pl.col("effective_from").cast(pl.Date),
        pl.col("effective_to").cast(pl.Date),
    )
    active = (
        frame.select("instrument_id", "trade_date")
        .join(intervals, on="instrument_id")
        .filter(
            (pl.col("trade_date") >= pl.col("effective_from"))
            & (
                pl.col("effective_to").is_null()
                | (pl.col("trade_date") < pl.col("effective_to"))
            )
        )
        .select("instrument_id", "trade_date")
        .unique()
        .with_columns(pl.lit(True).alias("__ditto_member"))
    )
    return frame.join(
        active, on=["instrument_id", "trade_date"], how="left"
    ).with_columns(pl.col("__ditto_member").fill_null(False))
