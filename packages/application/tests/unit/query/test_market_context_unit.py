"""Application aggregation tests for exact PIT market context (Lake v2)."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from ditto_application.exceptions import AppConflictError, AppQueryError
from ditto_application.queries.evidence_contracts import aggregate_source_snapshot_ids
from ditto_application.queries.market_context import (
    MarketContextFacade,
    MarketContextFacts,
    MarketContextMetric,
    MarketContextQueryService,
    MarketContextRequest,
    MarketSnapshotsUnavailableError,
    UnavailableMarketContextSource,
)
from ditto_data.query.contracts import DatasetSnapshot, PITQueryContext
from ditto_data.services.lake_market import LakeMarketReader
from ditto_features.market_context.contracts import MarketRegimeInput
from ditto_features.market_context.service import MarketRegimeService


def _snapshot(dataset_id: str, snapshot_id: str) -> DatasetSnapshot:
    return DatasetSnapshot(
        dataset_id=dataset_id,
        dataset_version="lake",
        source_snapshot_ids=(snapshot_id,),
        created_at=datetime(2026, 8, 31, 8, tzinfo=UTC),
    )


def _context() -> PITQueryContext:
    return PITQueryContext(
        as_of=datetime(2026, 8, 31, 9, tzinfo=UTC),
        knowledge_cutoff=datetime(2026, 8, 31, 9, tzinfo=UTC),
        publication_cutoff=datetime(2026, 8, 31, 8, 30, tzinfo=UTC),
        source_snapshots=(
            _snapshot("equity_daily", "lake:equity_daily:gen-1"),
            _snapshot("macro_us_fred", "lake:macro_us_fred:gen-1"),
        ),
    )


def _regime_input(context: PITQueryContext) -> MarketRegimeInput:
    return MarketRegimeInput(
        as_of=context.as_of,
        knowledge_cutoff=context.knowledge_cutoff,
        publication_cutoff=context.publication_cutoff,
        source_snapshot_ids=context.source_snapshot_ids,
        advancing_count=800,
        declining_count=200,
        universe_count=1_000,
        benchmark_return_20d=0.05,
        small_cap_return_20d=0.04,
        large_cap_return_20d=0.0,
        realized_volatility_20d=0.125,
        global_return_1d=0.015,
        macro_surprise_score=0.4,
        macro_trend_score=0.6,
    )


@dataclass
class _Source:
    facts: MarketContextFacts
    calls: list[PITQueryContext]

    def load(self, context: PITQueryContext) -> MarketContextFacts:
        self.calls.append(context)
        return self.facts


def _facts(context: PITQueryContext) -> MarketContextFacts:
    return MarketContextFacts(
        regime_input=_regime_input(context),
        metrics=(
            MarketContextMetric(
                name="csi300_return_20d",
                category="a_share",
                value=0.05,
                unit="ratio",
                trend="rising",
                freshness="fresh",
                evidence_ref="dataset://equity_daily/csi300@2026-08-31",
            ),
            MarketContextMetric(
                name="macro_surprise",
                category="macro",
                value=0.4,
                unit="score",
                trend="rising",
                freshness="fresh",
                evidence_ref="dataset://macro_us_fred/surprise@2026-08-31",
            ),
        ),
        data_conflicts=(),
        uncertainties=(),
    )


@pytest.mark.pit
def test_query_aggregates_exact_context_regime_metrics_and_impact_chain() -> None:
    context = _context()
    source = _Source(_facts(context), [])
    service = MarketContextQueryService(source, MarketRegimeService())

    view = service.get_context(context)

    assert source.calls == [context]
    assert view.as_of == context.as_of
    assert view.knowledge_cutoff == context.knowledge_cutoff
    assert view.publication_cutoff == context.publication_cutoff
    assert view.source_snapshot_ids == context.source_snapshot_ids
    assert view.source_snapshot_set_id == aggregate_source_snapshot_ids(
        context.source_snapshot_ids
    )
    assert view.status == "ready"
    assert view.regime_label == "risk_on"
    assert view.regime_score == pytest.approx(0.525)
    assert {metric.category for metric in view.metrics} == {"a_share", "macro"}
    assert {impact.target_domain for impact in view.impacts} == {
        "industry",
        "selection",
        "portfolio",
        "risk",
    }
    assert set(view.evidence_refs) == {
        "dataset://equity_daily/csi300@2026-08-31",
        "dataset://macro_us_fred/surprise@2026-08-31",
    }


@pytest.mark.pit
def test_query_rejects_source_context_or_snapshot_drift() -> None:
    context = _context()
    facts = _facts(context)
    drifted = replace(
        facts,
        regime_input=replace(
            facts.regime_input,
            source_snapshot_ids=("lake:equity_daily:other",),
        ),
    )

    with pytest.raises(AppQueryError, match="PIT context drift"):
        MarketContextQueryService(
            _Source(drifted, []),
            MarketRegimeService(),
        ).get_context(context)


def test_blocked_features_do_not_emit_regime_or_downstream_impacts() -> None:
    context = _context()
    facts = _facts(context)
    blocked = replace(
        facts,
        regime_input=replace(facts.regime_input, benchmark_return_20d=None),
    )

    view = MarketContextQueryService(
        _Source(blocked, []),
        MarketRegimeService(),
    ).get_context(context)

    assert view.status == "blocked"
    assert view.regime_label is None
    assert view.regime_score is None
    assert view.impacts == ()
    assert "benchmark_return_20d" in view.missing_inputs


def test_unavailable_runtime_source_returns_explicit_blocked_evidence() -> None:
    context = _context()

    facts = UnavailableMarketContextSource().load(context)
    view = MarketContextQueryService(
        UnavailableMarketContextSource(),
        MarketRegimeService(),
    ).get_context(context)

    assert facts.metrics == ()
    assert facts.uncertainties == ("market_context_source_unavailable",)
    assert view.status == "blocked"
    assert set(view.missing_inputs) >= {
        "advancing_count",
        "benchmark_return_20d",
        "realized_volatility_20d",
    }


@pytest.mark.pit
def test_facade_resolves_explicit_lake_snapshots_into_dataset_context() -> None:
    lake_market = MagicMock(spec=LakeMarketReader)
    lake_market.catalog_store = MagicMock()
    query = MagicMock()
    query.get_context.return_value = "market-context-view"
    facade = MarketContextFacade(lake_market=lake_market, query=query)
    request = MarketContextRequest(
        as_of=datetime(2026, 8, 31, 9, tzinfo=UTC),
        knowledge_cutoff=datetime(2026, 8, 31, 8, tzinfo=UTC),
        publication_cutoff=datetime(2026, 8, 31, 7, 30, tzinfo=UTC),
        source_snapshot_ids=(
            "lake:eq_bar_daily:gen-1",
            "lake:idx_bar_daily:gen-2",
        ),
    )

    for ids in (
        (
            "lake:equity_daily:gen-a",
            "lake:equity_daily:gen-b",
            "lake:macro_us_fred:gen-c",
        ),
        ("lake:eq_bar_daily:gen-1", "lake:eq_bar_daily:gen-2"),
    ):
        with pytest.raises(AppQueryError) as error:
            facade.get_context(replace(request, source_snapshot_ids=ids))
        assert error.value.field_errors[0].pointer == "/source_snapshot_id"
        query.get_context.assert_not_called()

    assert facade.get_context(request) == "market-context-view"
    context = query.get_context.call_args.args[0]
    assert context.source_snapshot_ids == request.source_snapshot_ids
    assert [item.dataset_id for item in context.source_snapshots] == [
        "eq_bar_daily",
        "idx_bar_daily",
    ]
    assert context.source_snapshots[0].source_snapshot_ids == (
        "lake:eq_bar_daily:gen-1",
    )
    assert context.source_snapshots[1].source_snapshot_ids == (
        "lake:idx_bar_daily:gen-2",
    )
    assert context.source_snapshots[0].dataset_version == "lake"


@pytest.mark.pit
def test_facade_auto_resolves_watermarked_lake_datasets() -> None:
    lake_market = MagicMock(spec=LakeMarketReader)
    lake_market.catalog_store = MagicMock()
    lake_market.catalog_store.get_watermark.side_effect = lambda key: (
        SimpleNamespace(
            status="ready", lake_generation_id=1, latest_business_date=date(2026, 8, 31)
        )
        if key in {"eq_bar_daily", "idx_bar_daily"}
        else None
    )
    query = MagicMock()
    query.get_context.return_value = "market-context-view"
    facade = MarketContextFacade(lake_market=lake_market, query=query)

    result = facade.get_context(
        MarketContextRequest(
            as_of=datetime(2026, 8, 31, 9, tzinfo=UTC),
            knowledge_cutoff=datetime(2026, 8, 31, 8, tzinfo=UTC),
            publication_cutoff=datetime(2026, 8, 31, 7, 30, tzinfo=UTC),
        )
    )

    assert result == "market-context-view"
    # A second lookup can label the selected frame with a newer publication.
    lake_market.version_id.assert_not_called()
    context = query.get_context.call_args.args[0]
    assert context.source_snapshot_ids == (
        "lake:eq_bar_daily:gen-1",
        "lake:idx_bar_daily:gen-1",
    )


def test_facade_fails_closed_for_duplicate_snapshot_ids() -> None:
    lake_market = MagicMock(spec=LakeMarketReader)
    facade = MarketContextFacade(lake_market=lake_market, query=MagicMock())

    with pytest.raises(AppQueryError, match="unique"):
        facade.get_context(
            MarketContextRequest(
                as_of=datetime(2026, 8, 31, 9, tzinfo=UTC),
                knowledge_cutoff=datetime(2026, 8, 31, 8, tzinfo=UTC),
                publication_cutoff=datetime(2026, 8, 31, 7, 30, tzinfo=UTC),
                source_snapshot_ids=(
                    "lake:equity_daily:gen-1",
                    "lake:equity_daily:gen-1",
                ),
            )
        )


@pytest.mark.pit
def test_facade_fails_closed_when_lake_has_no_watermarks() -> None:
    lake_market = MagicMock(spec=LakeMarketReader)
    lake_market.catalog_store = MagicMock()
    lake_market.catalog_store.get_watermark.return_value = None
    facade = MarketContextFacade(lake_market=lake_market, query=MagicMock())

    with pytest.raises(
        AppQueryError,
        match="market context requires unique explicit source snapshot IDs",
    ):
        facade.get_context(
            MarketContextRequest(
                as_of=datetime(2026, 8, 31, 9, tzinfo=UTC),
                knowledge_cutoff=datetime(2026, 8, 31, 8, tzinfo=UTC),
                publication_cutoff=datetime(2026, 8, 31, 7, 30, tzinfo=UTC),
            )
        )


@pytest.mark.pit
def test_facade_fails_closed_when_watermarks_do_not_overlap_context_window() -> None:
    lake_market = MagicMock(spec=LakeMarketReader)
    lake_market.catalog_store = MagicMock()
    lake_market.catalog_store.get_watermark.side_effect = lambda key: (
        SimpleNamespace(
            status="ready",
            lake_generation_id=1,
            latest_business_date=date(2026, 11, 10),
        )
        if key == "eq_bar_daily"
        else None
    )
    facade = MarketContextFacade(lake_market=lake_market, query=MagicMock())

    with pytest.raises(
        MarketSnapshotsUnavailableError,
        match="no market snapshots in observation window",
    ):
        facade.get_context(
            MarketContextRequest(
                as_of=datetime(2026, 12, 12, 9, tzinfo=UTC),
                knowledge_cutoff=datetime(2026, 12, 12, 9, tzinfo=UTC),
                publication_cutoff=datetime(2026, 12, 12, 9, tzinfo=UTC),
            )
        )


@pytest.mark.pit
def test_facade_handles_extreme_early_and_timezone_overflow_cutoffs() -> None:
    lake_market = MagicMock(spec=LakeMarketReader)
    lake_market.catalog_store = MagicMock()
    lake_market.catalog_store.get_watermark.side_effect = lambda key: (
        SimpleNamespace(
            status="ready",
            lake_generation_id=1,
            latest_business_date=date(2026, 3, 20),
        )
        if key in {"eq_bar_daily", "idx_bar_daily"}
        else None
    )
    query = MagicMock()
    query.get_context.return_value = "market-context-view"
    facade = MarketContextFacade(lake_market=lake_market, query=query)

    # Earliest representable UTC date must clamp lookback window without OverflowError.
    result = facade.get_context(
        MarketContextRequest(
            as_of=datetime(1, 1, 1, 0, 0, tzinfo=UTC),
            knowledge_cutoff=datetime(1, 1, 1, 0, 0, tzinfo=UTC),
            publication_cutoff=datetime(1, 1, 1, 0, 0, tzinfo=UTC),
        )
    )
    assert result == "market-context-view"

    # Timestamps overflowing Asia/Shanghai conversion fail closed as AppQueryError.
    for out_of_range in (
        datetime(9999, 12, 31, 20, 0, tzinfo=UTC),
        datetime(1, 1, 1, 0, 0, tzinfo=timezone(timedelta(hours=14))),
    ):
        with pytest.raises(AppQueryError, match="out of range"):
            facade.get_context(
                MarketContextRequest(
                    as_of=out_of_range,
                    knowledge_cutoff=out_of_range,
                    publication_cutoff=out_of_range,
                )
            )


def test_partial_inputs_do_not_produce_a_balanced_conclusion_or_guidance() -> None:
    context = _context()
    facts = _facts(context)
    balanced = replace(
        facts.regime_input,
        advancing_count=500,
        declining_count=500,
        benchmark_return_20d=0.0,
        small_cap_return_20d=0.0,
        large_cap_return_20d=0.0,
        realized_volatility_20d=0.20,
        global_return_1d=0.0,
        macro_surprise_score=0.0,
        macro_trend_score=0.0,
    )

    def read(inputs: MarketRegimeInput):
        return MarketContextQueryService(
            _Source(replace(facts, regime_input=inputs), []), MarketRegimeService()
        ).get_context(context)

    full = read(balanced)
    assert full.status == "ready"
    assert full.regime_label == "balanced"
    partial = read(replace(balanced, macro_surprise_score=None))
    assert partial.status == "degraded"
    assert partial.regime_label is None
    assert partial.impacts == ()
    assert "macro_surprise_score" in partial.missing_inputs


def test_drift_during_read_cannot_certify_a_market_context() -> None:
    lake_market = MagicMock(spec=LakeMarketReader)
    lake_market.lake_query.latest_generation_id.side_effect = [41, 42]
    lake_market.catalog_store.get_watermark.side_effect = lambda key: (
        SimpleNamespace(
            status="ready",
            lake_generation_id=41,
            latest_business_date=date(2026, 12, 25),
        )
        if key == "eq_bar_daily"
        else None
    )
    query = MagicMock()
    query.get_context.return_value = MarketContextQueryService(
        _Source(_facts(_context()), []), MarketRegimeService()
    ).get_context(_context())
    at = datetime(2026, 12, 26, 1, tzinfo=UTC)
    with pytest.raises(AppConflictError):
        MarketContextFacade(lake_market=lake_market, query=query).get_context(
            MarketContextRequest(as_of=at, knowledge_cutoff=at, publication_cutoff=at)
        )
