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
from ditto_features.expression.compiler import compile_historical_section_clock
from ditto_features.materialization.dependency_registry import dependency_contracts
from ditto_features.materialization.provenance import (
    SourceSnapshotProvenance,
)
from ditto_features.materialization.time_evidence import (
    MEMBERSHIP_EXPIRES_AT,
    REFUSED_MEMBERSHIP_INPUT,
    section_availability,
    section_membership_refused,
)
from ditto_features.services.derived.artifact_reader import DerivedArtifactReader
from ditto_features.services.derived_catalog_service import DerivedCatalogService

from ditto_application.exceptions import AppProcessError, AppQueryError
from ditto_application.processes.materialization.dependencies import (
    classify_dependencies,
    join_frames,
    prepare_derived_frame,
    prepare_market_frame,
    resolve_adj_type,
)
from ditto_application.processes.materialization.types import DerivedInput, InputContext
from ditto_application.published_history import (
    PublishedHistoryScope,
    open_trading_schedule,
    visible_daily_facts,
)
from ditto_application.published_membership import (
    active_member_keys,
    decision_close,
    membership_changes,
    membership_expiry,
    membership_timeline,
    uses_decision_membership,
)

LAST_SECTION_DECISION = "__ditto_last_section_decision"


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

    def close_members(
        self,
        data_version_id: str,
        scope_key: str,
        trade_date: str,
    ) -> tuple[pl.DataFrame, datetime]:
        """Return the fixed, decision-time denominator for the exact close."""
        bound = self._canonical.bind(data_version_id, scope_key=scope_key)
        scope = PublishedHistoryScope.model_validate(bound.manifest.inputs.context)
        day = date.fromisoformat(trade_date)
        if not scope.start <= day <= scope.end:
            raise AppProcessError("close factor date is outside canonical coverage")
        cutoff = bound.manifest.inputs.source_cutoff
        calendar = self._canonical.read(
            bound, "calendar", CanonicalRead(start=day, end=day)
        )
        sessions = (
            open_trading_schedule(calendar, trade_date, trade_date)
            .with_columns(pl.col("trade_date").str.to_date())
            .filter(decision_close() <= cutoff)
        )
        keys = active_member_keys(membership_timeline(scope), sessions=sessions)
        self._canonical.assert_usable(data_version_id)
        return keys, cutoff

    def load_input(self, context: InputContext) -> DerivedInput:
        """Bind once; never fall back to raw replay or mutable market partitions."""
        bound, scope = self._bind(context)
        end = date.fromisoformat(context.plan.compute_end)
        market, etf, derived = classify_dependencies(context.dependencies)
        if (market and scope.asset_class != "stock") or (
            etf and scope.asset_class != "etf"
        ):
            raise AppProcessError("dependency asset class differs from canonical scope")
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
            raw = visible_daily_facts(
                self._canonical.read(bound, contract.catalog_dataset_id, query),
                bound.manifest.inputs.source_cutoff,
            )
            if contract.catalog_dataset_id == "valuation_metrics":
                calendar = self._canonical.read(
                    bound,
                    "calendar",
                    CanonicalRead(start=scope.start, end=end),
                )
                raw = _previous_session_free_float(raw, calendar)
            adj = AdjType(resolve_adj_type(context.spec))
            if (
                contract.catalog_dataset_id in {"stock_daily", "etf_daily"}
                and adj != AdjType.NONE
            ):
                factors = visible_daily_facts(
                    self._canonical.read(
                        bound,
                        "adj_factor" if scope.asset_class == "stock" else "fund_adj",
                        query,
                    ),
                    bound.manifest.inputs.source_cutoff,
                )
                raw = adjust_retained_bars(raw, factors, adj=adj, asof=None)
                anchors = ["availability_time", "adjustment_availability_time"]
                if adj == AdjType.QFQ:
                    anchors.append("adjustment_baseline_availability_time")
                raw = raw.with_columns(
                    pl.max_horizontal(anchors).alias("availability_time")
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
        cross_section = False
        for derived_id in derived:
            upstream, used, ranked = self._load_derived(derived_id, bound, scope, end)
            cross_section |= ranked
            identities.extend(used)
            frames.append(
                prepare_derived_frame(upstream, join_keys=keys, column_name=derived_id)
            )
        if not frames:
            raise AppProcessError("materialization has no published input dependencies")
        frame = join_frames(frames, join_keys=keys)
        clock_steps: tuple[pl.Expr, ...] = ()
        if context.plan.requires_full_day or cross_section:
            frame, clock_steps = self._attach_membership_evidence(
                frame, bound, scope, context
            )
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
            cross_section=cross_section,
            membership_clock_steps=clock_steps,
        )
        self.assert_usable(loaded)
        return loaded

    def _bind(
        self, context: InputContext
    ) -> tuple[BoundPublication, PublishedHistoryScope]:
        """Validate the requested identity and its semantic scope before any read."""
        identity = context.request.source_snapshot_id
        if identity is not None and not identity.startswith("canonical:"):
            raise AppProcessError("materialization requires a canonical data version")
        if identity is None and context.spec.universe_id is None:
            raise AppProcessError(
                "select a canonical data version before materialization"
            )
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
            raise AppProcessError("materialization window exceeds canonical history")
        if context.spec.entity_keys != (
            "instrument_id",
        ) or context.spec.effective_time_keys != ("trade_date",):
            raise AppProcessError(
                "canonical materialization requires daily instrument inputs"
            )
        return bound, scope

    def assert_usable(self, loaded: DerivedInput) -> None:
        """Refuse revoked inputs even when computation already completed."""
        if loaded.data_version_id is None:
            raise AppProcessError("materialization input lacks canonical identity")
        self._canonical.bind(loaded.data_version_id)

    def _load_derived(
        self,
        derived_id: str,
        bound: BoundPublication,
        scope: PublishedHistoryScope,
        end: date,
    ) -> tuple[pl.DataFrame, list[str], bool]:
        start = scope.start
        version = self._artifact_reader.resolve_offline_version(derived_id)
        remaining = {str(year) for year in range(start.year, end.year + 1)}
        frames: list[pl.DataFrame] = []
        identities: list[str] = []
        cross_section = False
        for run in reversed(self._catalog.list_successful_runs(derived_id, version)):
            manifest = self._artifact_reader.read_run_manifest(
                derived_id, version, run.run_id
            )
            if manifest is None or manifest.get("data_version_id") != bound.version_id:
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
                    raise AppProcessError(
                        f"upstream {derived_id} lacks the required published prefix"
                    )
            frame = self._artifact_reader.read_run_frame(
                derived_id, version, run.run_id
            )
            frame = frame.filter(
                pl.col("trade_date").cast(pl.String).str.slice(0, 4).is_in(years)
                & pl.col("trade_date").is_between(start, end)
            )
            try:
                if uses_decision_membership(manifest):
                    cross_section = True
                    frame = self._qualify_upstream_sections(
                        frame, bound, scope, end=end, years=years
                    )
            except AppQueryError as exc:
                raise AppProcessError(str(exc), details=exc.details) from exc
            frames.append(frame)
            identities.append(
                f"derived:{derived_id}:v{version}:{run.run_id}:{manifest['manifest_hash']}"
            )
            remaining -= years
            if not remaining:
                break
        if remaining:
            raise AppProcessError(
                f"upstream {derived_id} lacks this canonical version's history"
            )
        return pl.concat(frames, how="diagonal_relaxed"), identities, cross_section

    def _qualify_upstream_sections(
        self,
        frame: pl.DataFrame,
        bound: BoundPublication,
        scope: PublishedHistoryScope,
        *,
        end: date,
        years: set[str],
    ) -> pl.DataFrame:
        """Carry failed and missing origin sessions into dependent windows."""
        sessions = self._decision_sessions(bound, scope)
        expected = sessions.select(
            pl.col("decision_time")
            .dt.convert_time_zone("Asia/Shanghai")
            .dt.date()
            .alias("trade_date")
        ).filter(
            (pl.col("trade_date") <= end)
            & pl.col("trade_date").cast(pl.String).str.slice(0, 4).is_in(years)
        )
        timeline = membership_timeline(scope)
        missing = expected.join(frame.select("trade_date"), on="trade_date", how="anti")
        if not missing.is_empty():
            # A gap must occupy each active member's window. A date-only
            # placeholder would be skipped by per-instrument lag and rolling.
            members = active_member_keys(timeline, sessions=missing)
            placeholders = missing.join(members, on="trade_date", how="left")
            frame = pl.concat([frame, placeholders], how="diagonal")
        mapping = (
            frame.group_by("trade_date")
            .agg(section_availability(pl.col("availability_time")).alias("ready"))
            .sort("ready")
            .join_asof(
                sessions,
                left_on="ready",
                right_on="decision_time",
                strategy="forward",
                allow_exact_matches=False,
            )
            .with_columns(
                pl.max_horizontal("decision_time", "ready").alias("decision_time")
            )
        )
        refused = pl.concat(
            [
                membership_changes(timeline, mapping),
                mapping.filter(pl.col("ready").is_null()).select("trade_date"),
            ]
        )
        return frame.with_columns(
            (
                section_membership_refused(frame.columns).over("trade_date")
                | pl.col("trade_date").is_in(refused["trade_date"].implode())
            ).alias(REFUSED_MEMBERSHIP_INPUT)
        )

    def _decision_sessions(
        self, bound: BoundPublication, scope: PublishedHistoryScope
    ) -> pl.DataFrame:
        calendar = self._canonical.read(bound, "calendar")
        return (
            open_trading_schedule(
                calendar, scope.start.isoformat(), scope.end.isoformat()
            )
            .with_columns(pl.col("trade_date").str.to_date())
            .select(decision_close().alias("decision_time"))
            .filter(pl.col("decision_time") <= bound.manifest.inputs.source_cutoff)
            .sort("decision_time")
        )

    def _attach_membership_evidence(
        self,
        frame: pl.DataFrame,
        bound: BoundPublication,
        scope: PublishedHistoryScope,
        context: InputContext,
    ) -> tuple[pl.DataFrame, tuple[pl.Expr, ...]]:
        """Keep the actual cohort and mark nested sections unavailable before expiry."""
        try:
            timeline = membership_timeline(scope)
        except AppQueryError as exc:
            raise AppProcessError(str(exc), details=exc.details) from exc
        expiry = membership_expiry(timeline, frame)
        # Warm-up rows may precede an entry, but only origin-session members
        # can appear in a published cross-section, including downstream wrappers.
        frame = _dated_members(frame, timeline)
        if not context.plan.requires_full_day:
            return frame.join(expiry, on="trade_date", how="left"), ()
        steps = compile_historical_section_clock(
            context.spec,
            membership_column="__ditto_member",
            availability_column="availability_time",
            section_deadline_column=LAST_SECTION_DECISION,
        )
        if steps:
            expiry = (
                expiry.sort(MEMBERSHIP_EXPIRES_AT)
                .join_asof(
                    self._decision_sessions(bound, scope),
                    left_on=MEMBERSHIP_EXPIRES_AT,
                    right_on="decision_time",
                    allow_exact_matches=False,
                )
                .rename({"decision_time": LAST_SECTION_DECISION})
                .with_columns(
                    pl.when(
                        pl.col(MEMBERSHIP_EXPIRES_AT).is_not_null()
                        & (
                            pl.col(LAST_SECTION_DECISION).is_null()
                            | (pl.col(LAST_SECTION_DECISION) <= decision_close())
                        )
                    )
                    .then(pl.lit(datetime.min.replace(tzinfo=UTC)))
                    .otherwise(pl.col(LAST_SECTION_DECISION))
                    .alias(LAST_SECTION_DECISION)
                )
            )
        return frame.join(expiry, on="trade_date", how="left"), steps


def _previous_session_free_float(
    valuation: pl.DataFrame, calendar: pl.DataFrame
) -> pl.DataFrame:
    """Use only the previous open session's shares visible at each signal close."""
    sessions = (
        calendar.filter(pl.col("is_open") == 1)
        .select("trade_date")
        .sort("trade_date")
        .with_columns(pl.col("trade_date").shift(1).alias("valuation_date"))
    )
    decision_close = (
        (pl.col("trade_date").cast(pl.Datetime) + pl.duration(hours=15))
        .dt.replace_time_zone("Asia/Shanghai")
        .dt.convert_time_zone("UTC")
    )
    keys = ["instrument_id", "trade_date"]
    eligible = (
        valuation.rename({"trade_date": "valuation_date"})
        .join(sessions, on="valuation_date")
        .filter(
            (pl.col("availability_time") <= decision_close)
            & (pl.col("effective_from") <= pl.col("trade_date"))
            & (
                pl.col("effective_to").is_null()
                | (pl.col("effective_to") > pl.col("trade_date"))
            )
        )
        .filter(
            pl.col("availability_time") == pl.col("availability_time").max().over(keys)
        )
        .unique(subset=[*keys, "free_float_shares"], maintain_order=True)
    )
    if eligible.select(keys).is_duplicated().any():
        raise AppProcessError("ambiguous free-float valuation at the decision cutoff")
    return eligible


def _dated_members(frame: pl.DataFrame, timeline: pl.DataFrame) -> pl.DataFrame:
    """Select the frozen membership on each date before cross-section operators."""
    active = active_member_keys(timeline, frame).with_columns(
        pl.lit(True).alias("__ditto_member")
    )
    return frame.join(
        active, on=["instrument_id", "trade_date"], how="left"
    ).with_columns(pl.col("__ditto_member").fill_null(False))
