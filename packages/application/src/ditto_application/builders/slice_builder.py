"""Published strategy and canonical publication to a single-day market slice."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime

from ditto_backtest.data_feed import (
    FeedInputRequirements,
    ProviderBackedDataFeed,
    Slice,
    SnapshotProviders,
)
from ditto_backtest.participation import apply_market_participation, daily_participation
from ditto_data.provider import BarQuery
from ditto_data.services.canonical_data import CanonicalDataService
from ditto_kernel.identity import InstrumentId
from ditto_strategy.models import ArtifactKind, StrategyArtifactRecord
from ditto_strategy.storage.sqlite.services.strategy_artifact_service import (
    StrategyArtifactService,
)

from ditto_application.builders.runtime_builder import StrategyRuntimeBuilder
from ditto_application.catalog_maturity import assert_strategy_runtime_data_allowed
from ditto_application.exceptions import AppBuilderError
from ditto_application.processes.ingestion.frozen_history import (
    FrozenHistoryProvider,
    HistoryFreezeRequest,
)

__all__ = ["StrategySliceBuilder"]


class StrategySliceBuilder:
    """Read the same prepared execution facts used by ordinary backtests."""

    def __init__(
        self,
        *,
        strategy_runtime_builder: StrategyRuntimeBuilder,
        canonical_data: CanonicalDataService,
        artifact_service: StrategyArtifactService | None = None,
    ) -> None:
        self._strategy_runtime_builder = strategy_runtime_builder
        self._canonical_data = canonical_data
        self._artifacts = artifact_service

    def build_published_slice(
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
        """Bind once; missing coverage requires an explicit data preparation."""
        runtime = self._strategy_runtime_builder.build_published_runtime(
            strategy_id, version
        )
        assert_strategy_runtime_data_allowed(
            runtime.spec,
            allow_experimental_data=allow_experimental_data,
            context="catalog-backed strategy slice",
        )
        request_identity = {
            "trade_date": trade_date,
            "strategy_version": runtime.record.version,
            "scope_key": runtime.spec.universe,
            "source": source,
        }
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
            bound = self._canonical_data.bind(
                data_version_id, scope_key=runtime.spec.universe
            )
        except ValueError as exc:
            raise AppBuilderError(str(exc)) from exc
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
        # This entry point's signal is close/previous close; one proved prior
        # session is required. It does not run the multi-day factor pipeline.
        start = provider.prepare_calendar(
            start=trade_date, end=trade_date, warmup=1, lag=0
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
            )
        )
        participation = daily_participation(
            [
                row
                for row in provider.roster
                if int(str(row["instrument_id"])) in members
            ],
            provider.get_schedule(start, trade_date)["trade_date"].to_list(),
            warmup_days=1,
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
        )
        feed = ProviderBackedDataFeed(
            provider,
            tickers=tuple(id_map),
            start_date=start,
            end_date=trade_date,
            id_map=id_map,
            benchmark_id=benchmark_id,
            snapshot_providers=SnapshotProviders(
                require_source_snapshot_lineage=True,
                participation=participation,
                requirements=FeedInputRequirements(
                    start_date=trade_date,
                    warmup_days=1,
                    knowledge_lag_days=0,
                    benchmark_ticker=benchmark_ticker,
                ),
            ),
        )
        feed.validate_inputs()
        slice_ = feed.get_slice(trade_date)
        provider.assert_usable()
        if run_id and existing is None and self._artifacts is not None:
            self._artifacts.save_artifact(
                StrategyArtifactRecord(
                    artifact_id=f"{run_id}:published_inputs",
                    strategy_id=strategy_id,
                    run_id=run_id,
                    artifact_type=ArtifactKind.HISTORICAL_INPUTS,
                    file_path="",
                    metadata={**request_identity, "data_version_id": bound.version_id},
                    created_at=datetime.now(UTC).isoformat(),
                )
            )
        return replace(slice_, data_version_id=bound.version_id)
