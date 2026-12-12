"""Lake v2 generation-bound Agent technical-analysis evidence facade tests."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import cast
from unittest.mock import MagicMock

import pytest
from ditto_application.exceptions import AppQueryError
from ditto_application.lake_market import LakeMarketReader
from ditto_application.queries.evidence_contracts import (
    EvidenceTemporalContext,
    aggregate_source_snapshot_ids,
)
from ditto_application.queries.technical_analysis import (
    TechnicalAnalysisFacade,
    TechnicalAnalysisRequest,
)
from ditto_application.queries.technical_analysis_evidence import (
    InstrumentTechnicalEvidenceQuery,
    InstrumentTechnicalEvidenceQueryFacade,
)
from ditto_features.technical_analysis.contracts import TechnicalAnalysisSnapshot
from ditto_kernel.identity import InstrumentId

_DECISION = datetime(2026, 8, 31, 7, 0, tzinfo=UTC)
_KNOWLEDGE = datetime(2026, 8, 31, 7, 5, tzinfo=UTC)
_PUBLICATION = datetime(2026, 8, 31, 7, 0, tzinfo=UTC)
_VALID_ID = "technical-analysis:sha256:" + "a" * 64


class _StubTechnical:
    def __init__(
        self,
        *,
        override_ids: tuple[str, ...] | None = None,
        snapshot_id: str = _VALID_ID,
    ) -> None:
        self.requests: list[TechnicalAnalysisRequest] = []
        self._override_ids = override_ids
        self._snapshot_id = snapshot_id

    def get_snapshot(
        self, request: TechnicalAnalysisRequest
    ) -> TechnicalAnalysisSnapshot:
        self.requests.append(request)
        return TechnicalAnalysisSnapshot(
            snapshot_id=self._snapshot_id,
            input_hash="b" * 64,
            spec_hash="c" * 64,
            registry_version="technical-analysis.v1",
            instrument_id=request.instrument_id,
            instrument_name=request.instrument_name,
            as_of=request.as_of,
            knowledge_cutoff=request.knowledge_cutoff,
            publication_cutoff=request.publication_cutoff,
            source_snapshot_ids=(
                self._override_ids
                if self._override_ids is not None
                else request.source_snapshot_ids
            ),
            status="ready",
            last_visible_bar_at=request.as_of,
            last_computed_bar_at=request.as_of,
            readings=(),
            levels=(),
            timeframe_summaries=(),
            conflicts=(),
            missing_inputs=(),
            warnings=(),
            selection_run_id=request.selection_run_id,
            research_case_id=request.research_case_id,
            portfolio_snapshot_id=request.portfolio_snapshot_id,
        )


def _lake_market(
    *,
    asset_class: str = "stock",
    has_watermark: bool = True,
) -> LakeMarketReader:
    mock = MagicMock(spec=LakeMarketReader)
    mock.control_store = MagicMock()
    master = MagicMock()
    master.asset_class = asset_class
    mock.control_store.get_instrument.return_value = master
    mock.control_store.get_watermark.return_value = object() if has_watermark else None
    mock.version_id.side_effect = lambda key: f"lake-v2:{key}:gen-1"
    return cast(LakeMarketReader, mock)


def _query() -> InstrumentTechnicalEvidenceQuery:
    return InstrumentTechnicalEvidenceQuery(
        instrument_id=InstrumentId(600519),
        instrument_name="贵州茅台",
        instrument_code="600519.SH",
    )


def _context(snapshot_set_id: str) -> EvidenceTemporalContext:
    return EvidenceTemporalContext(
        decision_time=_DECISION,
        knowledge_cutoff=_KNOWLEDGE,
        publication_cutoff=_PUBLICATION,
        source_snapshot_id=snapshot_set_id,
    )


@pytest.mark.pit
def test_technical_evidence_binds_lake_v2_generation_for_stock_and_etf() -> None:
    snap_ids = ("lake-v2:equity_daily:gen-1",)
    set_id = aggregate_source_snapshot_ids(snap_ids)
    assert set_id is not None
    stub = _StubTechnical()
    facade = InstrumentTechnicalEvidenceQueryFacade(
        lake_market=_lake_market(asset_class="stock"),
        technical_analysis=cast(TechnicalAnalysisFacade, stub),
    )

    result = facade.get_evidence(query=_query(), context=_context(set_id))

    assert result.source_snapshot_ids == snap_ids
    assert stub.requests[0].source_snapshot_ids == snap_ids


def test_technical_evidence_fails_closed_without_lake_watermark() -> None:
    facade = InstrumentTechnicalEvidenceQueryFacade(
        lake_market=_lake_market(has_watermark=False),
        technical_analysis=cast(TechnicalAnalysisFacade, _StubTechnical()),
    )

    with pytest.raises(AppQueryError, match="lake_watermark_missing"):
        facade.get_evidence(query=_query(), context=_context("snapshot-set:any"))


def test_technical_evidence_fails_closed_on_host_snapshot_mismatch() -> None:
    facade = InstrumentTechnicalEvidenceQueryFacade(
        lake_market=_lake_market(),
        technical_analysis=cast(TechnicalAnalysisFacade, _StubTechnical()),
    )

    with pytest.raises(AppQueryError, match="host_snapshot_set_does_not_match"):
        facade.get_evidence(query=_query(), context=_context("snapshot-set:stale"))


def test_technical_evidence_fails_closed_on_provenance_or_hash_drift() -> None:
    set_id = aggregate_source_snapshot_ids(("lake-v2:equity_daily:gen-1",))
    assert set_id is not None
    drifted = InstrumentTechnicalEvidenceQueryFacade(
        lake_market=_lake_market(),
        technical_analysis=cast(
            TechnicalAnalysisFacade,
            _StubTechnical(override_ids=("lake-v2:equity_daily:other",)),
        ),
    )
    with pytest.raises(AppQueryError, match="source_snapshot_set"):
        drifted.get_evidence(query=_query(), context=_context(set_id))

    bad_hash = InstrumentTechnicalEvidenceQueryFacade(
        lake_market=_lake_market(),
        technical_analysis=cast(
            TechnicalAnalysisFacade,
            _StubTechnical(snapshot_id="technical-analysis:not-a-hash"),
        ),
    )
    with pytest.raises(AppQueryError, match="sha256"):
        bad_hash.get_evidence(query=_query(), context=_context(set_id))
