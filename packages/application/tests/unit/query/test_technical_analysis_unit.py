"""Application tests for exact PIT technical-analysis queries (Lake v2)."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock

import pytest
from ditto_application.exceptions import AppQueryError
from ditto_application.lake_market import LakeMarketReader
from ditto_application.queries.selection_runs import SelectionRunQueryService
from ditto_application.queries.technical_analysis import (
    TechnicalAnalysisFacade,
    TechnicalAnalysisQueryService,
    TechnicalAnalysisRequest,
    TechnicalAnalysisSourcePort,
    TechnicalAnalysisSpecDraft,
)
from ditto_data.query.contracts import PITQueryContext
from ditto_features.technical_analysis.contracts import TechnicalBar
from ditto_features.technical_analysis.service import TechnicalAnalysisService
from ditto_kernel.identity import InstrumentId

_AS_OF = datetime(2026, 8, 31, 7, tzinfo=UTC)
_SNAP = "lake-v2:equity_daily:gen-1"


def _bar(day: int, close: float) -> TechnicalBar:
    occurred_at = datetime(2026, 8, day, 7, tzinfo=UTC)
    return TechnicalBar(
        occurred_at=occurred_at,
        knowledge_at=occurred_at + timedelta(minutes=5),
        publication_at=occurred_at,
        source_snapshot_id=_SNAP,
        open=close - 1,
        high=close + 2,
        low=close - 2,
        close=close,
        volume=1_000,
        turnover=100_000,
        adjustment_factor=1,
        suspended=False,
        benchmark_close=100 + day,
        industry_close=99 + day,
    )


def _request() -> TechnicalAnalysisRequest:
    return TechnicalAnalysisRequest(
        instrument_id=InstrumentId(600519),
        instrument_name="贵州茅台",
        instrument_code="600519.SH",
        as_of=_AS_OF,
        knowledge_cutoff=_AS_OF,
        publication_cutoff=_AS_OF,
        source_snapshot_ids=(_SNAP,),
        spec=TechnicalAnalysisSpecDraft(
            spec_id="technical-core",
            spec_version="1",
            timeframes=("daily",),
            return_window=3,
            trend_window=3,
            slope_window=3,
            rsi_window=3,
            macd_fast=2,
            macd_slow=3,
            macd_signal=2,
            atr_window=3,
            volatility_window=3,
            volume_window=3,
            donchian_window=3,
            support_resistance_window=5,
        ),
        selection_run_id="selection-run:sha256:a",
    )


@dataclass
class _Source:
    bars: tuple[TechnicalBar, ...]
    calls: list[tuple[PITQueryContext, InstrumentId, str]]

    def load(
        self,
        context: PITQueryContext,
        *,
        instrument_id: InstrumentId,
        instrument_code: str,
    ) -> tuple[TechnicalBar, ...]:
        self.calls.append((context, instrument_id, instrument_code))
        return self.bars


def _mock_lake_market() -> MagicMock:
    lake_market = MagicMock(spec=LakeMarketReader)
    lake_market.control_store = MagicMock()
    lake_market.control_store.get_instrument.return_value = None
    lake_market.version_id.return_value = _SNAP
    return lake_market


def _facade(source: TechnicalAnalysisSourcePort) -> TechnicalAnalysisFacade:
    query = TechnicalAnalysisQueryService(source, TechnicalAnalysisService())
    return TechnicalAnalysisFacade(lake_market=_mock_lake_market(), query=query)


@pytest.mark.pit
def test_query_resolves_exact_snapshots_and_computes_replayable_view() -> None:
    source = _Source(tuple(_bar(day, 100 + day) for day in range(1, 7)), [])

    snapshot = _facade(source).get_snapshot(_request())

    assert snapshot.instrument_id == InstrumentId(600519)
    assert snapshot.source_snapshot_ids == (_SNAP,)
    assert snapshot.selection_run_id == "selection-run:sha256:a"
    assert snapshot.status == "ready"
    assert source.calls[0][0].source_snapshot_ids == (_SNAP,)
    assert source.calls[0][1:] == (InstrumentId(600519), "600519.SH")


@pytest.mark.pit
def test_query_auto_resolves_lake_version_when_snapshot_ids_omitted() -> None:
    source = _Source(tuple(_bar(day, 100 + day) for day in range(1, 7)), [])

    snapshot = _facade(source).get_snapshot(replace(_request(), source_snapshot_ids=()))

    assert snapshot.source_snapshot_ids == (_SNAP,)
    assert snapshot.status == "ready"


def test_query_maps_source_lineage_drift_to_application_error() -> None:
    drifted = _Source(
        (replace(_bar(1, 100), source_snapshot_id="lake-v2:equity_daily:other"),),
        [],
    )

    with pytest.raises(AppQueryError, match="source snapshot"):
        _facade(drifted).get_snapshot(_request())


@pytest.mark.pit
def test_live_selection_keeps_its_observation_boundary() -> None:
    source = _Source(tuple(_bar(day, 100 + day) for day in range(1, 8)), [])
    query = TechnicalAnalysisQueryService(source, TechnicalAnalysisService())
    selection = MagicMock(spec=SelectionRunQueryService)
    request = replace(
        _request(),
        as_of=datetime(2026, 8, 6, 7, tzinfo=UTC),
        knowledge_cutoff=datetime(2026, 8, 8, 8, tzinfo=UTC),
        publication_cutoff=datetime(2026, 8, 8, 8, tzinfo=UTC),
    )
    selection.get.return_value = MagicMock(
        as_of=request.as_of,
        knowledge_cutoff=request.knowledge_cutoff,
        publication_cutoff=request.publication_cutoff,
        candidates=(MagicMock(instrument_id=request.instrument_id),),
        exclusions=(),
    )
    facade = TechnicalAnalysisFacade(
        lake_market=_mock_lake_market(), query=query, selection_runs=selection
    )

    result = facade.get_snapshot(request)

    assert result.as_of == request.knowledge_cutoff
    assert result.last_visible_bar_at == request.as_of
    with pytest.raises(AppQueryError, match="does not match"):
        facade.get_snapshot(replace(request, as_of=request.as_of - timedelta(days=1)))


def test_facade_fails_closed_for_duplicate_or_invalid_inputs() -> None:
    facade = TechnicalAnalysisFacade(lake_market=_mock_lake_market(), query=MagicMock())

    with pytest.raises(AppQueryError, match="unique"):
        facade.get_snapshot(replace(_request(), source_snapshot_ids=(_SNAP, _SNAP)))
    with pytest.raises(AppQueryError, match="instrument code"):
        facade.get_snapshot(replace(_request(), instrument_code=" 600519.SH "))
