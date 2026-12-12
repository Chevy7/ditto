"""Exact PIT orchestration for deterministic technical analysis (Lake v2)."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
from typing import Literal, Protocol, runtime_checkable

from ditto_data.query.contracts import DatasetSnapshot, PITQueryContext
from ditto_features.technical_analysis.contracts import (
    TechnicalAnalysisInput,
    TechnicalAnalysisSnapshot,
    TechnicalAnalysisSpec,
    TechnicalBar,
    TechnicalTimeframe,
)
from ditto_kernel.identity import InstrumentId
from ditto_kernel.query_clock import QueryClock

from ditto_application.exceptions import AppQueryError
from ditto_application.lake_market import LakeMarketReader
from ditto_application.queries.selection_runs import SelectionRunQueryService

__all__ = [
    "TechnicalAnalysisEvaluator",
    "TechnicalAnalysisFacade",
    "TechnicalAnalysisQueryPort",
    "TechnicalAnalysisQueryService",
    "TechnicalAnalysisRequest",
    "TechnicalAnalysisSourcePort",
    "TechnicalAnalysisSpecDraft",
    "UnavailableTechnicalAnalysisSource",
]

type TechnicalTimeframeDraft = Literal["daily", "weekly"]


@dataclass(frozen=True, slots=True)
class TechnicalAnalysisSpecDraft:
    """Application-facing parameter set before feature validation."""

    spec_id: str
    spec_version: str
    timeframes: tuple[TechnicalTimeframeDraft, ...]
    return_window: int = 20
    trend_window: int = 20
    slope_window: int = 5
    rsi_window: int = 14
    macd_fast: int = 12
    macd_slow: int = 26
    macd_signal: int = 9
    atr_window: int = 14
    volatility_window: int = 20
    volume_window: int = 20
    donchian_window: int = 20
    support_resistance_window: int = 60
    algorithm_version: str = "technical-analysis.v1"


@dataclass(frozen=True, slots=True)
class TechnicalAnalysisRequest:
    """Public PIT technical-analysis request for one instrument."""

    instrument_id: InstrumentId
    instrument_name: str
    instrument_code: str
    as_of: datetime
    knowledge_cutoff: datetime
    publication_cutoff: datetime
    source_snapshot_ids: tuple[str, ...]
    spec: TechnicalAnalysisSpecDraft
    selection_run_id: str | None = None
    research_case_id: str | None = None
    portfolio_snapshot_id: str | None = None
    observation_cutoff: datetime | None = None
    clock: QueryClock | None = None


@runtime_checkable
class TechnicalAnalysisSourcePort(Protocol):
    """Load PIT-visible bars for one exact query context."""

    def load(
        self,
        context: PITQueryContext,
        *,
        instrument_id: InstrumentId,
        instrument_code: str,
    ) -> tuple[TechnicalBar, ...]:
        """Return PIT bars bounded by ``context``."""
        ...


@runtime_checkable
class TechnicalAnalysisEvaluator(Protocol):
    """Evaluate the feature-owned deterministic formulas."""

    def analyze(self, value: TechnicalAnalysisInput) -> TechnicalAnalysisSnapshot:
        """Return one content-addressed technical snapshot."""
        ...


@runtime_checkable
class TechnicalAnalysisQueryPort(Protocol):
    """Compute one technical snapshot from a resolved PIT context."""

    def get_snapshot(
        self,
        context: PITQueryContext,
        request: TechnicalAnalysisRequest,
    ) -> TechnicalAnalysisSnapshot:
        """Return results derived from the exact PIT context."""
        ...


class UnavailableTechnicalAnalysisSource:
    """Fail-closed source used when no Lake v2 adapter is configured."""

    def load(
        self,
        context: PITQueryContext,
        *,
        instrument_id: InstrumentId,
        instrument_code: str,
    ) -> tuple[TechnicalBar, ...]:
        """Return no bars; the feature service exposes explicit warm-up states."""
        del context, instrument_id, instrument_code
        return ()


def _spec(value: TechnicalAnalysisSpecDraft) -> TechnicalAnalysisSpec:
    return TechnicalAnalysisSpec(
        spec_id=value.spec_id,
        spec_version=value.spec_version,
        algorithm_version=value.algorithm_version,
        timeframes=tuple(TechnicalTimeframe(item) for item in value.timeframes),
        return_window=value.return_window,
        trend_window=value.trend_window,
        slope_window=value.slope_window,
        rsi_window=value.rsi_window,
        macd_fast=value.macd_fast,
        macd_slow=value.macd_slow,
        macd_signal=value.macd_signal,
        atr_window=value.atr_window,
        volatility_window=value.volatility_window,
        volume_window=value.volume_window,
        donchian_window=value.donchian_window,
        support_resistance_window=value.support_resistance_window,
    )


class TechnicalAnalysisQueryService:
    """Coordinate a Lake v2 bar adapter with the feature-owned evaluator."""

    def __init__(
        self,
        source: TechnicalAnalysisSourcePort,
        evaluator: TechnicalAnalysisEvaluator,
    ) -> None:
        self._source = source
        self._evaluator = evaluator

    def get_snapshot(
        self,
        context: PITQueryContext,
        request: TechnicalAnalysisRequest,
    ) -> TechnicalAnalysisSnapshot:
        """Build the feature input from PIT Lake bars and evaluate it."""
        if (
            request.as_of != context.as_of
            or request.knowledge_cutoff != context.knowledge_cutoff
            or request.publication_cutoff != context.publication_cutoff
            or request.source_snapshot_ids != context.source_snapshot_ids
        ):
            raise AppQueryError("technical analysis PIT context drift")
        try:
            bars = self._source.load(
                context,
                instrument_id=request.instrument_id,
                instrument_code=request.instrument_code,
            )
            observation_cutoff = request.observation_cutoff
            if observation_cutoff is not None:
                bars = tuple(
                    bar for bar in bars if bar.occurred_at <= observation_cutoff
                )
            return self._evaluator.analyze(
                TechnicalAnalysisInput(
                    instrument_id=request.instrument_id,
                    instrument_name=request.instrument_name,
                    as_of=context.as_of,
                    knowledge_cutoff=context.knowledge_cutoff,
                    publication_cutoff=context.publication_cutoff,
                    source_snapshot_ids=context.source_snapshot_ids,
                    spec=_spec(request.spec),
                    bars=bars,
                    selection_run_id=request.selection_run_id,
                    research_case_id=request.research_case_id,
                    portfolio_snapshot_id=request.portfolio_snapshot_id,
                )
            )
        except ValueError as error:
            raise AppQueryError(str(error)) from error


class TechnicalAnalysisFacade:
    """Resolve Lake v2 generation provenance before evaluating technical indicators."""

    def __init__(
        self,
        *,
        lake_market: LakeMarketReader,
        query: TechnicalAnalysisQueryPort,
        selection_runs: SelectionRunQueryService | None = None,
    ) -> None:
        self._lake_market = lake_market
        self._query = query
        self._selection_runs = selection_runs

    def _selection_decision(
        self, request: TechnicalAnalysisRequest
    ) -> TechnicalAnalysisRequest:
        if request.selection_run_id is None or self._selection_runs is None:
            return request
        if (
            request.as_of.utcoffset() is None
            or request.knowledge_cutoff.utcoffset() is None
        ):
            raise AppQueryError("technical analysis selection clocks require timezones")
        if request.as_of >= request.knowledge_cutoff:
            return request
        run = self._selection_runs.get(request.selection_run_id)
        if (run.as_of, run.knowledge_cutoff, run.publication_cutoff) != (
            request.as_of,
            request.knowledge_cutoff,
            request.publication_cutoff,
        ) or not any(
            item.instrument_id == request.instrument_id
            for item in (*run.candidates, *run.exclusions)
        ):
            raise AppQueryError("technical analysis does not match the saved selection")
        return replace(
            request,
            as_of=run.knowledge_cutoff,
            observation_cutoff=run.as_of,
        )

    def get_snapshot(
        self,
        request: TechnicalAnalysisRequest,
    ) -> TechnicalAnalysisSnapshot:
        """Evaluate technical analysis bounded by explicit PIT cutoffs / QueryClock."""
        if not request.instrument_code or request.instrument_code.strip() != (
            request.instrument_code
        ):
            raise AppQueryError("technical analysis instrument code is invalid")
        master = self._lake_market.control_store.get_instrument(
            int(request.instrument_id)
        )
        dataset_key = (
            "etf_daily"
            if master is not None and master.asset_class == "etf"
            else "equity_daily"
        )
        if request.source_snapshot_ids:
            if len(set(request.source_snapshot_ids)) != len(
                request.source_snapshot_ids
            ):
                raise AppQueryError(
                    "technical analysis requires unique explicit source snapshot IDs"
                )
            snapshot_ids = request.source_snapshot_ids
        else:
            snapshot_ids = (self._lake_market.version_id(dataset_key),)
            request = replace(request, source_snapshot_ids=snapshot_ids)

        try:
            request = self._selection_decision(request)
            context = PITQueryContext(
                as_of=request.as_of,
                knowledge_cutoff=request.knowledge_cutoff,
                publication_cutoff=request.publication_cutoff,
                source_snapshots=(
                    DatasetSnapshot(
                        dataset_id=dataset_key,
                        dataset_version="lake-v2",
                        source_snapshot_ids=snapshot_ids,
                        created_at=request.publication_cutoff,
                    ),
                ),
            )
        except ValueError as error:
            raise AppQueryError(str(error)) from error
        return self._query.get_snapshot(context, request)
