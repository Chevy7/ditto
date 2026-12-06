"""Published strategy and canonical publication to a single-day market slice."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, time
from zoneinfo import ZoneInfo

import polars as pl
from ditto_backtest.data_feed import (
    FeedInputRequirements,
    ProviderBackedDataFeed,
    Slice,
    SnapshotProviders,
)
from ditto_backtest.participation import apply_market_participation, daily_participation
from ditto_backtest.steps.types import StepContext
from ditto_data.catalog.source_snapshot import ProviderSnapshotReader
from ditto_data.provider import BarQuery
from ditto_data.services.canonical_data import BoundPublication, CanonicalDataService
from ditto_kernel.identity import InstrumentId
from ditto_kernel.time_context import TimeContext
from ditto_strategy.alpha.pipeline import StrategyInputBundle
from ditto_strategy.models import ArtifactKind, StrategyArtifactRecord
from ditto_strategy.storage.sqlite.services.strategy_artifact_service import (
    StrategyArtifactService,
)

from ditto_application.catalog_freshness import (
    aggregate_source_snapshot_ids,
    snapshot_request_scope,
)
from ditto_application.catalog_maturity import assert_strategy_runtime_data_allowed
from ditto_application.exceptions import AppBuilderError
from ditto_application.processes.execution.factor_bridge import (
    build_backtest_input_bundle_builder,
    compiled_expressions_actual_max_lookback,
)
from ditto_application.processes.execution.strategy_runtime import (
    PublishedStrategyRuntime,
    financial_dependencies,
    requires_classification,
)
from ditto_application.processes.ingestion.frozen_history import (
    FrozenHistoryProvider,
    HistoryFreezeRequest,
)
from ditto_application.processes.ingestion.sparse_pit import is_sparse_pit_dataset
from ditto_application.published_history import (
    PublishedHistoryScope,
    publication_dataset_sources,
)

__all__ = ["PrepareStrategyInputs"]


@dataclass(frozen=True)
class EodPublishedInputs:
    """One complete release and its fixed source sets for the requested day."""

    version_id: str
    scope_key: str
    dataset_sources: dict[str, str]
    session_snapshot_ids: dict[str, frozenset[str]]
    session_write_checksums: dict[str, frozenset[str]]
    observed_relevant_snapshot_ids: dict[str, frozenset[str]] = field(
        default_factory=dict
    )


@dataclass(frozen=True)
class PreparedStrategyDay:
    """One day's market slice and the strategy-specific PIT input bundle."""

    slice_: Slice
    factor_inputs: StrategyInputBundle | None


class PrepareStrategyInputs:
    """Read the same prepared execution facts used by ordinary backtests."""

    def __init__(
        self,
        *,
        resolve_runtime: Callable[[str, int | None], PublishedStrategyRuntime],
        canonical_data: CanonicalDataService,
        artifact_service: StrategyArtifactService | None = None,
        snapshots: ProviderSnapshotReader | None = None,
    ) -> None:
        self._resolve_runtime = resolve_runtime
        self._canonical_data = canonical_data
        self._artifacts = artifact_service
        self._snapshots = snapshots

    def prepare(
        self,
        strategy_id: str,
        *,
        trade_date: str,
        version: int | None = None,
        source: str = "tushare",
        allow_experimental_data: bool = False,
        data_version_id: str | None = None,
        run_id: str = "",
    ) -> Slice:
        """Read one published market slice."""
        return self.prepare_run(
            strategy_id,
            trade_date=trade_date,
            version=version,
            source=source,
            allow_experimental_data=allow_experimental_data,
            data_version_id=data_version_id,
            run_id=run_id,
        ).slice_

    def prepare_run(
        self,
        strategy_id: str,
        *,
        trade_date: str,
        version: int | None = None,
        source: str = "tushare",
        allow_experimental_data: bool = False,
        data_version_id: str | None = None,
        run_id: str = "",
    ) -> PreparedStrategyDay:
        """Bind once and prepare the factors declared by the strategy."""
        runtime = self._resolve_runtime(strategy_id, version)
        assert_strategy_runtime_data_allowed(
            runtime.spec,
            allow_experimental_data=allow_experimental_data,
            context="catalog-backed strategy slice",
        )
        request_identity = self._request_identity(runtime, trade_date, source)
        bound, existing = self._bind(
            strategy_id, request_identity, run_id, data_version_id
        )
        provider = FrozenHistoryProvider.from_publication(self._canonical_data, bound)
        if provider.source != source:
            raise AppBuilderError("requested source differs from canonical publication")
        members = {
            int(str(row["instrument_id"]))
            for row in provider.membership_intervals
            if str(row["effective_from"]) <= trade_date
            and (
                row.get("effective_to") is None or trade_date < str(row["effective_to"])
            )
        }
        if not members:
            raise AppBuilderError(f"published universe has 0 members on {trade_date}")
        id_map = {
            str(row["source_ticker"]): InstrumentId(int(str(row["instrument_id"])))
            for row in provider.roster
            if int(str(row["instrument_id"])) in members
        }
        if set(id_map.values()) != members:
            raise AppBuilderError("published member identities are incomplete")
        benchmark_id, benchmark_ticker = provider.resolve_benchmark(
            runtime.spec.benchmark, None
        )
        compiled = runtime.compiled_expressions
        warmup = max(1, compiled_expressions_actual_max_lookback(compiled))
        financials = financial_dependencies(compiled)
        include_classification = requires_classification(runtime)
        start = provider.prepare_calendar(
            start=trade_date, end=trade_date, warmup=warmup, lag=0
        )
        provider.execution_required_from = trade_date
        provider.freeze(
            HistoryFreezeRequest(
                ticker_ids=id_map,
                asset_class=runtime.spec.asset_class,
                start=start,
                end=trade_date,
                benchmark={benchmark_ticker: benchmark_id}
                if benchmark_ticker is not None and benchmark_id is not None
                else None,
                financial_datasets=financials,
                include_classification=include_classification,
            )
        )
        participation = daily_participation(
            [
                row
                for row in provider.roster
                if int(str(row["instrument_id"])) in members
            ],
            provider.get_schedule(start, trade_date)["trade_date"].to_list(),
            warmup_days=warmup,
            knowledge_lag_days=0,
            ipo_covered_ids=frozenset(members),
        )
        participation = apply_market_participation(
            participation,
            provider.get_bars(
                BarQuery(
                    instruments=tuple(id_map),
                    start=start,
                    end=trade_date,
                    with_execution_state=True,
                )
            ),
            provider.get_bars(
                BarQuery(instruments=tuple(id_map), start=start, end=trade_date)
            ),
            knowledge_lag_days=0,
            announced_halts=provider.announced_halts(),
        )
        if (gaps := provider.execution_gaps()) is not None:
            participation = _exclude_unavailable_at_close(
                participation, gaps, trade_date
            )
        feed = ProviderBackedDataFeed(
            provider,
            tickers=tuple(id_map),
            start_date=start,
            end_date=trade_date,
            id_map=id_map,
            benchmark_id=benchmark_id,
            snapshot_providers=SnapshotProviders(
                fundamental=provider.financial_snapshot if financials else None,
                classification=provider.classification_snapshot
                if include_classification
                else None,
                require_source_snapshot_lineage=True,
                participation=participation,
                requirements=FeedInputRequirements(
                    start_date=trade_date,
                    warmup_days=warmup,
                    knowledge_lag_days=0,
                    benchmark_ticker=benchmark_ticker,
                    rank_available=compiled is not None,
                ),
            ),
        )
        feed.validate_inputs()
        slice_ = replace(feed.get_slice(trade_date), data_version_id=bound.version_id)
        builder = build_backtest_input_bundle_builder(
            compiled=compiled,
            pipeline=runtime.pipeline,
            data_feed=feed,
            strategy_id=strategy_id,
            run_id=run_id,
        )
        factor_inputs = (
            builder(
                StepContext(
                    time_context=TimeContext(
                        decision_time=datetime.combine(
                            date.fromisoformat(trade_date),
                            time(15),
                            ZoneInfo("Asia/Shanghai"),
                        ),
                        knowledge_date=date.fromisoformat(trade_date),
                        trade_date=trade_date,
                    ),
                    is_rebalance_day=True,
                    bars=slice_.bars,
                    source_snapshot_ids=slice_.source_snapshot_ids,
                    slice_=slice_,
                )
            )
            if builder is not None
            else None
        )
        if factor_inputs is not None:
            factor_inputs = replace(factor_inputs, parameters=dict(runtime.spec.params))
        provider.assert_usable()
        if run_id and existing is None:
            self._save_binding(strategy_id, request_identity, run_id, bound.version_id)
        return PreparedStrategyDay(slice_, factor_inputs)

    def publication_for_eod(
        self,
        strategy_id: str,
        *,
        version: int,
        trade_date: str,
        run_id: str,
        source: str,
        data_version_id: str | None = None,
        admit: Callable[[EodPublishedInputs], bool] | None = None,
    ) -> EodPublishedInputs:
        """Select an EOD version and bind it after the caller qualifies its sources."""
        runtime = self._resolve_runtime(strategy_id, version)
        request_identity = self._request_identity(runtime, trade_date, source)
        bound, existing = self._bind(
            strategy_id, request_identity, run_id, data_version_id
        )
        inputs = bound.manifest.inputs
        scope = PublishedHistoryScope.model_validate(inputs.context)
        day = date.fromisoformat(trade_date)
        shanghai = ZoneInfo("Asia/Shanghai")
        deadline = datetime.combine(day, time.max, shanghai)
        now = datetime.now(UTC)
        if now < datetime.combine(day, time(15), shanghai):
            raise AppBuilderError(f"A-share session has not closed: {trade_date}")
        if scope.source != source or not scope.execution_start <= day <= scope.end:
            raise AppBuilderError(f"no canonical execution coverage for {trade_date}")
        observed = datetime.fromisoformat(existing.created_at) if existing else now
        if observed.tzinfo is None or not inputs.source_cutoff <= observed <= min(
            now, deadline
        ):
            raise AppBuilderError(
                f"canonical data was unavailable by close of {trade_date}"
            )
        datasets = {
            name: identity
            for name, ids in publication_dataset_sources(scope.sources).items()
            if name in bound.manifest.datasets
            and (identity := aggregate_source_snapshot_ids(tuple(sorted(ids))))
            is not None
        }
        session_facts = [
            row
            for row in scope.sources
            if row.get("source") == source
            and row.get("verified") is True
            and str(row.get("request_end")) == trade_date
        ]
        snapshots = publication_dataset_sources(session_facts)
        observed_sources = self._check_sparse_sources(scope, trade_date, snapshots)
        writes: dict[str, set[str]] = {}
        for row in session_facts:
            name, checksum = row.get("dataset"), row.get("canonical_checksum")
            if isinstance(name, str) and isinstance(checksum, str):
                writes.setdefault(name, set()).add(checksum)
        publication = EodPublishedInputs(
            bound.version_id,
            inputs.scope_key,
            datasets,
            {name: frozenset(ids) for name, ids in snapshots.items()},
            {name: frozenset(ids) for name, ids in writes.items()},
            observed_sources,
        )
        if admit is not None and admit(publication) and existing is None:
            self._save_binding(
                strategy_id,
                request_identity,
                run_id,
                bound.version_id,
                observed=observed,
            )
        return publication

    def _check_sparse_sources(
        self,
        scope: PublishedHistoryScope,
        trade_date: str,
        expected: dict[str, set[str]],
    ) -> dict[str, frozenset[str]]:
        """Compare DQ's revisions of the cumulative requests used by this release."""
        if self._snapshots is None:
            return {}
        groups = publication_dataset_sources(scope.sources)
        moments = {
            str(row["snapshot_id"]): str(row.get("observed_at", ""))
            for row in scope.sources
            if "snapshot_id" in row
        }
        observed: dict[str, frozenset[str]] = {}
        for name, released in groups.items():
            if not is_sparse_pit_dataset(name):
                continue
            current_day = expected.get(name)
            inventory = self._snapshots.list_snapshots(
                dataset_id=name, source=scope.source
            )
            by_request: dict[tuple[str, str, str], str] = {}
            for item in inventory:
                if item.snapshot_id not in released or item.request_end > trade_date:
                    continue
                key = snapshot_request_scope(item)
                previous = by_request.get(key)
                if previous is None or moments[item.snapshot_id] >= moments[previous]:
                    by_request[key] = item.snapshot_id
            observed[name] = frozenset(
                item.snapshot_id
                for item in inventory
                if not item.source_ticker_scope
                or item.source_ticker_scope.intersection(scope.ticker_ids)
                or snapshot_request_scope(item) in by_request
            )
            if current_day:
                expected[name] = set(by_request.values())
        return observed

    def _save_binding(
        self,
        strategy_id: str,
        request: dict[str, int | str],
        run_id: str,
        version_id: str,
        *,
        observed: datetime | None = None,
    ) -> None:
        if not run_id or self._artifacts is None:
            raise AppBuilderError("daily run requires durable input evidence")
        self._artifacts.save_artifact(
            StrategyArtifactRecord(
                artifact_id=f"{run_id}:published_inputs",
                strategy_id=strategy_id,
                run_id=run_id,
                artifact_type=ArtifactKind.HISTORICAL_INPUTS,
                file_path="",
                metadata={**request, "data_version_id": version_id},
                created_at=(observed or datetime.now(UTC)).isoformat(),
            )
        )

    @staticmethod
    def _request_identity(
        runtime: PublishedStrategyRuntime, trade_date: str, source: str
    ) -> dict[str, int | str]:
        return {
            "trade_date": trade_date,
            "strategy_version": runtime.record.version,
            "scope_key": runtime.spec.universe,
            "source": source,
        }

    def _bind(
        self,
        strategy_id: str,
        request_identity: dict[str, int | str],
        run_id: str,
        data_version_id: str | None,
    ) -> tuple[BoundPublication, StrategyArtifactRecord | None]:
        existing = None
        if run_id:
            if self._artifacts is None:
                raise AppBuilderError("daily run requires durable input evidence")
            existing = self._artifacts.get_artifact(f"{run_id}:published_inputs")
            if existing is not None:
                original = existing.metadata.get("data_version_id")
                if (
                    existing.strategy_id != strategy_id
                    or any(
                        existing.metadata.get(key) != value
                        for key, value in request_identity.items()
                    )
                    or not isinstance(original, str)
                    or (data_version_id is not None and original != data_version_id)
                ):
                    raise AppBuilderError(
                        "daily run input identity conflicts with original"
                    )
                data_version_id = original
        try:
            scope = str(request_identity["scope_key"])
            bound = (
                self._canonical_data.bind_workstation(scope_key=scope)
                if data_version_id is None
                else self._canonical_data.bind(data_version_id, scope_key=scope)
            )
        except ValueError as exc:
            raise AppBuilderError(str(exc)) from exc
        return bound, existing


def _exclude_unavailable_at_close(
    participation: pl.DataFrame, gaps: pl.DataFrame, trade_date: str
) -> pl.DataFrame:
    """Exclude evidence-backed close gaps already known to the after-close decision."""
    joined = participation.join(
        gaps.select(
            "instrument_id", pl.col("trade_date").cast(pl.String), "execution_gap"
        ),
        on=["instrument_id", "trade_date"],
        how="left",
        validate="1:1",
    )
    usable = (
        (pl.col("trade_date") != trade_date)
        | pl.col("execution_gap").is_null()
        | (pl.col("execution_gap") == "unverified_price_limit")
    )
    return joined.with_columns(
        (pl.col("factor_candidate") & usable).alias("factor_candidate"),
        (pl.col("execution_available") & usable).alias("execution_available"),
        (pl.col("requires_quote") & usable).alias("requires_quote"),
    )
