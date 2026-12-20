"""Published strategy and Lake v2 market reader to a single-day market slice."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, time, timedelta
from typing import Literal
from zoneinfo import ZoneInfo

from ditto_backtest.data_feed import (
    FeedInputRequirements,
    ProviderBackedDataFeed,
    Slice,
    SnapshotProviders,
)
from ditto_backtest.errors import BacktestError
from ditto_backtest.lake_provider import (
    FULL_MARKET_UNIVERSES,
    LakeBacktestDataProvider,
    assert_lake_version_usable,
    resolve_lake_benchmark,
    resolve_lake_roster,
)
from ditto_backtest.participation import apply_market_participation, daily_participation
from ditto_backtest.steps.types import StepContext
from ditto_data.provider import BarQuery
from ditto_data.services.lake_market import LakeMarketReader
from ditto_data.services.metadata_service import MetadataService
from ditto_kernel.exceptions import DataError
from ditto_kernel.identity import InstrumentId
from ditto_kernel.query_clock import QueryClock
from ditto_kernel.time_context import TimeContext
from ditto_strategy.alpha.pipeline import StrategyInputBundle
from ditto_strategy.models import ArtifactKind, StrategyArtifactRecord
from ditto_strategy.services.strategy_artifact_service import (
    StrategyArtifactService,
)

from ditto_application.contracts.catalog_maturity import (
    assert_strategy_runtime_data_allowed,
)
from ditto_application.contracts.core import BACKTEST_DATA_BASELINE
from ditto_application.exceptions import AppBuilderError, AppError
from ditto_application.processes.execution.factor_bridge import (
    build_backtest_input_bundle_builder,
    compiled_expressions_actual_max_lookback,
)
from ditto_application.processes.execution.strategy_runtime import (
    PublishedStrategyRuntime,
    financial_dependencies,
    requires_classification,
)

__all__ = [
    "EodPublishedInputs",
    "PrepareStrategyInputs",
    "PreparedStrategyDay",
]

_SHANGHAI = ZoneInfo("Asia/Shanghai")


@dataclass(frozen=True)
class EodPublishedInputs:
    """One Data Layer v2 dataset version and its committed watermark identities."""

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
    """Assemble single-day market slice and factor inputs via Lake v2 QueryClock."""

    def __init__(
        self,
        *,
        resolve_runtime: Callable[[str, int | None], PublishedStrategyRuntime],
        lake_market: LakeMarketReader,
        artifact_service: StrategyArtifactService | None = None,
        metadata_service: MetadataService | None = None,
    ) -> None:
        self._resolve_runtime = resolve_runtime
        self._lake_market = lake_market
        self._artifacts = artifact_service
        self._metadata = metadata_service

    def _resolve_universe_ids(
        self,
        runtime: PublishedStrategyRuntime,
        *,
        as_of: date,
    ) -> list[int] | None:
        universe_id = runtime.spec.universe
        if not universe_id or universe_id in FULL_MARKET_UNIVERSES:
            return None
        if self._metadata is None:
            raise AppBuilderError(
                f"custom universe {universe_id!r} requires MetadataService"
            )
        try:
            member_ids = self._metadata.universe.get_constituent_instrument_ids(
                universe_id, asof=as_of.isoformat()
            )
        except (RuntimeError, ValueError, LookupError) as exc:
            raise AppBuilderError(
                f"failed to resolve custom universe {universe_id!r} as of "
                + f"{as_of.isoformat()}: {exc}"
            ) from exc
        if not member_ids:
            raise AppBuilderError(
                f"custom universe {universe_id!r} has no constituents as of "
                + f"{as_of.isoformat()}"
            )
        return sorted({int(iid) for iid in member_ids})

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
        """Read one QueryClock-bounded market slice."""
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
        """Bind once and prepare strategy factors at ``POST_CLOSE(trade_date)``."""
        runtime = self._resolve_runtime(strategy_id, version)
        assert_strategy_runtime_data_allowed(
            runtime.spec,
            allow_experimental_data=allow_experimental_data,
            context="lake-v2 strategy slice",
        )
        asset_class: Literal["stock", "etf"] = (
            "etf" if runtime.spec.asset_class == "etf" else "stock"
        )
        primary_dataset = (
            "etf_bars_nav_daily" if asset_class == "etf" else "eq_bars_daily"
        )
        request_identity = self._request_identity(runtime, trade_date, source)
        resolved_version, existing = self._bind(
            strategy_id,
            request_identity,
            run_id,
            data_version_id,
            primary_dataset=primary_dataset,
        )

        day = date.fromisoformat(trade_date)
        clock = QueryClock.post_close(day)
        scoped_ids = self._resolve_universe_ids(runtime, as_of=day)
        roster_rows = resolve_lake_roster(
            self._lake_market,
            asset_class=asset_class,
            start=day,
            end=day,
            instrument_ids=scoped_ids,
        )
        id_map = {row.ts_code: InstrumentId(row.instrument_id) for row in roster_rows}
        members = {row.instrument_id for row in roster_rows}
        benchmark_id, benchmark_ticker = resolve_lake_benchmark(
            self._lake_market, runtime.spec.benchmark, None
        )
        compiled = runtime.compiled_expressions
        warmup = max(1, compiled_expressions_actual_max_lookback(compiled))
        financials = financial_dependencies(compiled)
        include_classification = requires_classification(runtime)
        try:
            start_day = self._lake_market.reference_store.offset_trading_days(
                day, -warmup
            )
        except LookupError:
            start_day = day - timedelta(days=warmup * 2 + 31)
        start = max(start_day.isoformat(), BACKTEST_DATA_BASELINE)

        provider = LakeBacktestDataProvider(
            lake_market=self._lake_market,
            asset_class=asset_class,
            clock=clock,
            id_map=id_map,
            benchmark_ticker=benchmark_ticker,
            benchmark_id=benchmark_id,
        )
        try:
            trading_days = provider.get_schedule(start, trade_date)[
                "trade_date"
            ].to_list()
        except DataError as exc:
            raise AppBuilderError(str(exc)) from exc
        roster_dicts: list[dict[str, object]] = [
            {
                "instrument_id": row.instrument_id,
                "source_ticker": row.ts_code,
                "ticker": row.ticker,
                "exchange": row.exchange,
                "asset_class": row.asset_class,
                "list_date": row.list_date.isoformat()
                if row.list_date
                else BACKTEST_DATA_BASELINE,
                "delist_date": row.delist_date.isoformat() if row.delist_date else None,
                "effective_from": row.list_date.isoformat()
                if row.list_date
                else BACKTEST_DATA_BASELINE,
                "effective_to": row.delist_date.isoformat()
                if row.delist_date
                else None,
            }
            for row in roster_rows
        ]
        participation = daily_participation(
            roster_dicts,
            trading_days,
            warmup_days=warmup,
            knowledge_lag_days=0,
            ipo_covered_ids=frozenset(members),
        )
        bars_exec = provider.get_bars(
            BarQuery(
                instruments=tuple(id_map),
                start=start,
                end=trade_date,
                with_execution_state=True,
            )
        )
        participation = apply_market_participation(
            participation,
            bars_exec,
            provider.get_bars(
                BarQuery(instruments=tuple(id_map), start=start, end=trade_date)
            ),
            knowledge_lag_days=0,
            announced_halts=None,
        )
        feed = ProviderBackedDataFeed(
            provider,
            tickers=tuple(id_map),
            start_date=start,
            end_date=trade_date,
            id_map=id_map,
            benchmark_id=benchmark_id,
            snapshot_providers=SnapshotProviders(
                fundamental=provider.fundamental_snapshot if financials else None,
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
        slice_ = replace(feed.get_slice(trade_date), data_version_id=resolved_version)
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
                        decision_time=datetime.combine(day, time(15), _SHANGHAI),
                        knowledge_date=day,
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
        try:
            assert_lake_version_usable(self._lake_market, resolved_version)
        except (AppError, BacktestError) as exc:
            raise AppBuilderError(str(exc)) from exc
        if run_id and existing is None:
            self._save_binding(strategy_id, request_identity, run_id, resolved_version)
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
        """Select a Lake v2 version for EOD execution and bind it if admitted."""
        runtime = self._resolve_runtime(strategy_id, version)
        primary_dataset = (
            "etf_bars_nav_daily"
            if runtime.spec.asset_class == "etf"
            else "eq_bars_daily"
        )
        request_identity = self._request_identity(runtime, trade_date, source)
        resolved_version, existing = self._bind(
            strategy_id,
            request_identity,
            run_id,
            data_version_id,
            primary_dataset=primary_dataset,
        )
        day = date.fromisoformat(trade_date)
        now = datetime.now(UTC)
        if now < datetime.combine(day, time(15), _SHANGHAI):
            raise AppBuilderError(f"A-share session has not closed: {trade_date}")

        wm = self._lake_market.catalog_store.get_watermark(primary_dataset)
        if (
            wm is None
            or wm.latest_business_date is None
            or wm.latest_business_date < day
        ):
            raise AppBuilderError(f"no Lake v2 execution coverage for {trade_date}")
        checksums = self._lake_market.catalog_store.latest_partition_checksums(
            primary_dataset
        )
        publication = EodPublishedInputs(
            version_id=resolved_version,
            scope_key=runtime.spec.universe,
            dataset_sources={primary_dataset: resolved_version},
            session_snapshot_ids={primary_dataset: frozenset({resolved_version})},
            session_write_checksums={primary_dataset: frozenset(checksums.values())},
            observed_relevant_snapshot_ids={
                primary_dataset: frozenset({resolved_version})
            },
        )
        if admit is not None and admit(publication) and existing is None:
            self._save_binding(
                strategy_id,
                request_identity,
                run_id,
                resolved_version,
                observed=now,
            )
        return publication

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
        *,
        primary_dataset: str,
    ) -> tuple[str, StrategyArtifactRecord | None]:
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
        resolved = data_version_id or self._lake_market.version_id(primary_dataset)
        try:
            assert_lake_version_usable(self._lake_market, resolved)
        except (AppError, BacktestError) as exc:
            raise AppBuilderError(str(exc)) from exc
        return resolved, existing
