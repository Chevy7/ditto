"""Exact PIT market-context aggregation and consumer-facing read models (Lake v2)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import Literal, Protocol, runtime_checkable

from ditto_data.catalog.lake_catalog_store import DatasetWatermarkRow
from ditto_data.query.contracts import DatasetSnapshot, PITQueryContext
from ditto_data.services.lake_market import (
    LakeMarketReader,
    clock_from_cutoff,
    lake_version_token,
    parse_lake_version_id,
)
from ditto_features.market_context.contracts import (
    MarketRegimeFeatureSet,
    MarketRegimeInput,
)
from ditto_kernel.query_clock import QueryClock

from ditto_application.contracts.lake_generation import require_lake_generation
from ditto_application.exceptions import AppConflictError, AppFieldError, AppQueryError
from ditto_application.queries._lake_frames import shift_date_clamped
from ditto_application.queries.evidence_contracts import aggregate_source_snapshot_ids

__all__ = [
    "MarketContextDriverView",
    "MarketContextFacade",
    "MarketContextFacts",
    "MarketContextImpact",
    "MarketContextMetric",
    "MarketContextQueryPort",
    "MarketContextQueryService",
    "MarketContextRequest",
    "MarketContextSourcePort",
    "MarketContextView",
    "MarketRegimeEvaluator",
    "MarketSnapshotsUnavailableError",
    "UnavailableMarketContextSource",
    "market_observation_start",
    "verified_market_sources",
]

type ContextStatus = Literal["ready", "degraded", "blocked"]
type ImpactDirection = Literal["supportive", "pressuring", "neutral"]

_LAKE_CONTEXT_DATASETS: tuple[str, ...] = (
    "eq_bar_daily",
    "idx_bar_daily",
    "idx_global_bar_daily",
    "macro_cn_indicator_vintages",
    "macro_us_indicator_vintages",
)
_LAKE_CONTEXT_WINDOW_DAYS: dict[str, int] = {
    "eq_bar_daily": 14,
    "idx_bar_daily": 60,
    "idx_global_bar_daily": 60,
}


@dataclass(frozen=True, slots=True)
class MarketContextRequest:
    """API-facing exact PIT identity before Lake v2 datasets are queried."""

    as_of: datetime
    knowledge_cutoff: datetime
    publication_cutoff: datetime
    source_snapshot_ids: tuple[str, ...] = ()
    clock: QueryClock | None = None


@dataclass(frozen=True, slots=True)
class MarketContextMetric:
    """One observed market or macro fact with direct evidence lineage."""

    name: str
    category: Literal["a_share", "style", "global", "rates", "fx", "commodity", "macro"]
    value: float
    unit: str
    trend: Literal["rising", "falling", "flat", "mixed", "unknown"]
    freshness: Literal["fresh", "stale", "missing"]
    evidence_ref: str
    observed_on: date | None = None
    observation_count: int | None = None


@dataclass(frozen=True, slots=True)
class MarketContextFacts:
    """PIT-bound facts loaded by a Lake v2 data-backed adapter."""

    regime_input: MarketRegimeInput
    metrics: tuple[MarketContextMetric, ...]
    data_conflicts: tuple[str, ...]
    uncertainties: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class MarketContextImpact:
    """One deterministic downstream implication of the regime conclusion."""

    target_domain: Literal["industry", "selection", "portfolio", "risk"]
    target: str
    direction: ImpactDirection
    rationale_driver: str


@dataclass(frozen=True, slots=True)
class MarketContextDriverView:
    """Application projection of one feature-owned driver attribution."""

    name: str
    category: str
    contribution: float
    direction: ImpactDirection


@dataclass(frozen=True, slots=True)
class MarketContextView:
    """Shared Markets, Today, Selection, Portfolio, and Agent read model."""

    as_of: datetime
    knowledge_cutoff: datetime
    publication_cutoff: datetime
    source_snapshot_ids: tuple[str, ...]
    source_snapshot_set_id: str
    status: ContextStatus
    feature_set_id: str
    feature_version: str
    regime_label: Literal["risk_on", "balanced", "risk_off"] | None
    regime_score: float | None
    drivers: tuple[MarketContextDriverView, ...]
    metrics: tuple[MarketContextMetric, ...]
    impacts: tuple[MarketContextImpact, ...]
    missing_inputs: tuple[str, ...]
    data_conflicts: tuple[str, ...]
    uncertainties: tuple[str, ...]
    evidence_refs: tuple[str, ...]


@runtime_checkable
class MarketContextSourcePort(Protocol):
    """Load normalized facts from the exact data PIT context."""

    def load(self, context: PITQueryContext) -> MarketContextFacts:
        """Return facts whose time and source identities exactly match context."""
        ...


@runtime_checkable
class MarketRegimeEvaluator(Protocol):
    """Evaluate feature-owned deterministic market-regime formulas."""

    def evaluate(self, value: MarketRegimeInput) -> MarketRegimeFeatureSet:
        """Return one versioned deterministic feature set."""
        ...


@runtime_checkable
class MarketContextQueryPort(Protocol):
    """Read a shared market context for one exact PIT identity."""

    def get_context(self, context: PITQueryContext) -> MarketContextView:
        """Return a ready, degraded, or blocked context without latest fallback."""
        ...


class UnavailableMarketContextSource:
    """Safe default until a Lake v2 adapter is configured."""

    def load(self, context: PITQueryContext) -> MarketContextFacts:
        """Preserve PIT identity while refusing to synthesize unavailable facts."""
        return MarketContextFacts(
            regime_input=MarketRegimeInput(
                as_of=context.as_of,
                knowledge_cutoff=context.knowledge_cutoff,
                publication_cutoff=context.publication_cutoff,
                source_snapshot_ids=context.source_snapshot_ids,
                advancing_count=None,
                declining_count=None,
                universe_count=None,
                benchmark_return_20d=None,
                small_cap_return_20d=None,
                large_cap_return_20d=None,
                realized_volatility_20d=None,
                global_return_1d=None,
                macro_surprise_score=None,
                macro_trend_score=None,
            ),
            metrics=(),
            data_conflicts=(),
            uncertainties=("market_context_source_unavailable",),
        )


class MarketSnapshotsUnavailableError(AppQueryError):
    """No observed source overlaps the requested window. Do not evaluate."""


def market_observation_start(dataset_key: str, through: date) -> date | None:
    """Use the same window to qualify the snapshot and bound the data read."""
    days = _LAKE_CONTEXT_WINDOW_DAYS.get(dataset_key)
    return shift_date_clamped(through, -days) if days is not None else None


def _watermark_usable_for_window(
    wm: DatasetWatermarkRow,
    *,
    dataset_key: str,
    through: date,
) -> bool:
    start = market_observation_start(dataset_key, through)
    return (
        start is None
        or wm.latest_business_date is None
        or wm.latest_business_date >= start
    )


def _invalid_snapshot(message: str) -> AppQueryError:
    code = "MARKET_CONTEXT_INVALID"
    return AppQueryError(
        message,
        error_code=code,
        field_errors=(
            AppFieldError(pointer="/source_snapshot_id", code=code, detail=message),
        ),
    )


def _lake_dataset_snapshots(
    lake_market: LakeMarketReader,
    request: MarketContextRequest,
) -> tuple[DatasetSnapshot, ...]:
    if request.source_snapshot_ids:
        if len(set(request.source_snapshot_ids)) != len(request.source_snapshot_ids):
            raise _invalid_snapshot(
                "market context requires unique explicit source snapshot IDs"
            )
        by_dataset: dict[str, str] = {}
        for token in request.source_snapshot_ids:
            dataset_key, _ = _validated_lake_identity(token)
            if dataset_key in by_dataset:
                raise _invalid_snapshot(
                    "market context requires one Lake snapshot per known source"
                )
            by_dataset[dataset_key] = token
        return tuple(
            DatasetSnapshot(
                dataset_id=dataset_key,
                dataset_version="lake",
                source_snapshot_ids=(token,),
                created_at=request.publication_cutoff,
            )
            for dataset_key, token in by_dataset.items()
        )

    if request.as_of.utcoffset() is None:
        raise AppQueryError("market context requires timezone-aware cutoffs")
    try:
        through = clock_from_cutoff(request.publication_cutoff).as_of_date
    except ValueError as exc:
        raise AppQueryError(str(exc)) from exc
    # An uninitialised store has no implicit scope at all. Keep the explicit-ID
    # requirement separate from a valid scope whose quotes have aged out.
    published = {
        key: wm
        for key in _LAKE_CONTEXT_DATASETS
        if (wm := lake_market.catalog_store.get_watermark(key)) is not None
        and wm.lake_generation_id > 0
    }
    if not published:
        raise _invalid_snapshot(
            "market context requires unique explicit source snapshot IDs"
        )
    snapshots = [
        DatasetSnapshot(
            dataset_id=dataset_key,
            dataset_version="lake",
            source_snapshot_ids=(
                lake_version_token(dataset_key, marker.lake_generation_id),
            ),
            created_at=request.publication_cutoff,
        )
        for dataset_key, marker in published.items()
        if marker.status in {"ready", "degraded"}
        and _watermark_usable_for_window(
            marker,
            dataset_key=dataset_key,
            through=through,
        )
    ]
    return tuple(snapshots)


def _validated_lake_identity(token: str) -> tuple[str, int]:
    """Accept canonical, positive SQLite generations before building a snapshot."""
    parsed = parse_lake_version_id(token)
    if (
        parsed is None
        or parsed[0] not in _LAKE_CONTEXT_DATASETS
        or not 0 < parsed[1] < (1 << 63)
        or token != lake_version_token(*parsed)
    ):
        raise _invalid_snapshot("invalid market source snapshot ID")
    return parsed


def verified_market_sources(
    market: LakeMarketReader,
    context: PITQueryContext,
) -> dict[str, DatasetWatermarkRow]:
    """Verify publication identities on either side of a data read."""
    sources: dict[str, DatasetWatermarkRow] = {}
    for snapshot in context.source_snapshots:
        dataset = snapshot.dataset_id
        if len(snapshot.source_snapshot_ids) != 1:
            raise _invalid_snapshot(
                "market context requires one Lake snapshot per known source"
            )
        source, generation = _validated_lake_identity(snapshot.source_snapshot_ids[0])
        if source != dataset:
            raise _invalid_snapshot("invalid market source snapshot ID")
        marker = market.catalog_store.get_watermark(dataset)
        if (
            marker is None
            or marker.status not in {"ready", "degraded"}
            or marker.lake_generation_id != generation
        ):
            raise AppConflictError(
                "市场来源版本已不可用。请重新读取", code="MARKET_SNAPSHOT_CHANGED"
            )
        sources[dataset] = marker
    return sources


class MarketContextFacade:
    """Resolve Lake v2 generation identities and delegate market-context evaluation."""

    def __init__(
        self,
        *,
        lake_market: LakeMarketReader,
        query: MarketContextQueryPort,
    ) -> None:
        self._lake_market = lake_market
        self._query = query

    def get_context(self, request: MarketContextRequest) -> MarketContextView:
        """Evaluate market context strictly bounded by PIT cutoffs / QueryClock."""
        try:
            generation = self._lake_market.lake_query.latest_generation_id()
            snapshots = _lake_dataset_snapshots(self._lake_market, request)
            if not snapshots:
                require_lake_generation(
                    self._lake_market.lake_query.latest_generation_id(), generation
                )
                raise MarketSnapshotsUnavailableError(
                    "no market snapshots in observation window"
                )
            context = PITQueryContext(
                as_of=request.as_of,
                knowledge_cutoff=request.knowledge_cutoff,
                publication_cutoff=request.publication_cutoff,
                source_snapshots=snapshots,
            )
        except ValueError as error:
            raise AppQueryError(str(error)) from error
        result = self._query.get_context(context)
        require_lake_generation(
            self._lake_market.lake_query.latest_generation_id(), generation
        )
        return result


def _impacts(result: MarketRegimeFeatureSet) -> tuple[MarketContextImpact, ...]:
    if result.status == "blocked" or result.label is None:
        return ()
    if result.label == "risk_on":
        return (
            MarketContextImpact("industry", "cyclical", "supportive", "breadth"),
            MarketContextImpact("selection", "momentum", "supportive", "trend"),
            MarketContextImpact("portfolio", "equity_beta", "supportive", "trend"),
            MarketContextImpact(
                "risk",
                "volatility_budget",
                "supportive",
                "volatility",
            ),
        )
    if result.label == "risk_off":
        return (
            MarketContextImpact("industry", "defensive", "supportive", "volatility"),
            MarketContextImpact("selection", "high_beta", "pressuring", "trend"),
            MarketContextImpact("portfolio", "equity_beta", "pressuring", "trend"),
            MarketContextImpact("risk", "drawdown_guard", "pressuring", "volatility"),
        )
    return (
        MarketContextImpact("industry", "broad_market", "neutral", "breadth"),
        MarketContextImpact("selection", "factor_mix", "neutral", "trend"),
        MarketContextImpact("portfolio", "equity_beta", "neutral", "trend"),
        MarketContextImpact("risk", "volatility_budget", "neutral", "volatility"),
    )


class MarketContextQueryService:
    """Aggregate Lake v2 facts and feature-owned regime conclusions."""

    def __init__(
        self,
        source: MarketContextSourcePort,
        evaluator: MarketRegimeEvaluator,
    ) -> None:
        self._source = source
        self._evaluator = evaluator

    def get_context(self, context: PITQueryContext) -> MarketContextView:
        """Return a context only when source facts preserve the exact PIT identity."""
        facts = self._source.load(context)
        regime_input = facts.regime_input
        if (
            regime_input.as_of != context.as_of
            or regime_input.knowledge_cutoff != context.knowledge_cutoff
            or regime_input.publication_cutoff != context.publication_cutoff
            or regime_input.source_snapshot_ids != context.source_snapshot_ids
        ):
            raise AppQueryError("market context source PIT context drift")
        result = self._evaluator.evaluate(regime_input)
        evidence_refs = tuple(
            dict.fromkeys(metric.evidence_ref for metric in facts.metrics)
        )
        status: ContextStatus = result.status
        if status == "ready" and (facts.data_conflicts or facts.uncertainties):
            status = "degraded"
        # Missing drivers may remove offsetting contributions. A near-zero
        # residual is not evidence that the full model is balanced.
        withheld = status != "ready" and result.label == "balanced"
        snapshot_set_id = aggregate_source_snapshot_ids(context.source_snapshot_ids)
        if snapshot_set_id is None:
            raise AppQueryError("market context source snapshot set is empty")
        return MarketContextView(
            as_of=context.as_of,
            knowledge_cutoff=context.knowledge_cutoff,
            publication_cutoff=context.publication_cutoff,
            source_snapshot_ids=context.source_snapshot_ids,
            source_snapshot_set_id=snapshot_set_id,
            status=status,
            feature_set_id=result.feature_set_id,
            feature_version=result.feature_version,
            regime_label=None if withheld else result.label,
            regime_score=None if withheld else result.score,
            drivers=tuple(
                MarketContextDriverView(
                    name=driver.name,
                    category=driver.category,
                    contribution=driver.contribution,
                    direction=driver.direction,
                )
                for driver in result.drivers
            ),
            metrics=facts.metrics,
            impacts=_impacts(result) if status == "ready" else (),
            missing_inputs=result.missing_inputs,
            data_conflicts=facts.data_conflicts,
            uncertainties=facts.uncertainties,
            evidence_refs=evidence_refs,
        )
