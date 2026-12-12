"""Lake v2 generation-bound Agent MarketContext evidence facade tests."""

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
from ditto_application.queries.market_context import (
    MarketContextFacade,
    MarketContextMetric,
    MarketContextRequest,
    MarketContextView,
)
from ditto_application.queries.market_context_evidence import (
    MarketContextEvidenceQueryFacade,
)

_DECISION = datetime(2026, 8, 31, 7, 0, tzinfo=UTC)
_KNOWLEDGE = datetime(2026, 8, 31, 7, 5, tzinfo=UTC)
_PUBLICATION = datetime(2026, 8, 31, 7, 0, tzinfo=UTC)


class _StubMarketContext:
    def __init__(self, *, override_ids: tuple[str, ...] | None = None) -> None:
        self.requests: list[MarketContextRequest] = []
        self._override_ids = override_ids

    def get_context(self, request: MarketContextRequest) -> MarketContextView:
        self.requests.append(request)
        ids = (
            self._override_ids
            if self._override_ids is not None
            else request.source_snapshot_ids
        )
        snapshot_set = aggregate_source_snapshot_ids(ids) or ""
        return MarketContextView(
            as_of=request.as_of,
            knowledge_cutoff=request.knowledge_cutoff,
            publication_cutoff=request.publication_cutoff,
            source_snapshot_ids=ids,
            source_snapshot_set_id=snapshot_set,
            status="ready",
            feature_set_id="market-regime.v1",
            feature_version="1",
            regime_label="risk_on",
            regime_score=0.5,
            drivers=(),
            metrics=(
                MarketContextMetric(
                    name="csi300_return_20d",
                    category="a_share",
                    value=0.05,
                    unit="ratio",
                    trend="rising",
                    freshness="fresh",
                    evidence_ref="lake://index_daily/000300.SH",
                ),
            ),
            impacts=(),
            missing_inputs=(),
            data_conflicts=(),
            uncertainties=(),
            evidence_refs=("lake://index_daily/000300.SH",),
        )


def _lake_market(present: set[str]) -> LakeMarketReader:
    mock = MagicMock(spec=LakeMarketReader)
    mock.control_store = MagicMock()
    mock.control_store.get_watermark.side_effect = lambda key: (
        object() if key in present else None
    )
    mock.version_id.side_effect = lambda key: f"lake-v2:{key}:gen-1"
    return cast(LakeMarketReader, mock)


def _context(source_snapshot_id: str) -> EvidenceTemporalContext:
    return EvidenceTemporalContext(
        decision_time=_DECISION,
        knowledge_cutoff=_KNOWLEDGE,
        publication_cutoff=_PUBLICATION,
        source_snapshot_id=source_snapshot_id,
    )


@pytest.mark.pit
def test_market_context_evidence_binds_exact_lake_v2_generations() -> None:
    present = {"equity_daily", "index_daily", "macro_cn_macro"}
    ids = (
        "lake-v2:equity_daily:gen-1",
        "lake-v2:index_daily:gen-1",
        "lake-v2:macro_cn_macro:gen-1",
    )
    expected_set = aggregate_source_snapshot_ids(ids)
    assert expected_set is not None
    market = _StubMarketContext()
    facade = MarketContextEvidenceQueryFacade(
        lake_market=_lake_market(present),
        market_context=cast(MarketContextFacade, market),
    )

    evidence = facade.get_evidence(context=_context(expected_set))

    assert evidence.source_snapshot_set_id == expected_set
    assert evidence.source_snapshot_ids == ids
    assert market.requests[0].source_snapshot_ids == ids


def test_market_context_evidence_fails_closed_when_core_watermark_missing() -> None:
    facade = MarketContextEvidenceQueryFacade(
        lake_market=_lake_market({"equity_daily"}),
        market_context=cast(MarketContextFacade, _StubMarketContext()),
    )

    with pytest.raises(AppQueryError, match="core_dataset_watermark_missing"):
        facade.get_evidence(context=_context("snapshot-set:any"))


def test_market_context_evidence_fails_closed_on_host_snapshot_mismatch() -> None:
    facade = MarketContextEvidenceQueryFacade(
        lake_market=_lake_market({"equity_daily", "index_daily"}),
        market_context=cast(MarketContextFacade, _StubMarketContext()),
    )

    with pytest.raises(AppQueryError, match="host_snapshot_set_does_not_match"):
        facade.get_evidence(context=_context("snapshot-set:stale"))


def test_market_context_evidence_fails_closed_when_downstream_changes_provenance() -> (
    None
):
    ids = ("lake-v2:equity_daily:gen-1", "lake-v2:index_daily:gen-1")
    expected_set = aggregate_source_snapshot_ids(ids)
    assert expected_set is not None
    facade = MarketContextEvidenceQueryFacade(
        lake_market=_lake_market({"equity_daily", "index_daily"}),
        market_context=cast(
            MarketContextFacade,
            _StubMarketContext(override_ids=("lake-v2:equity_daily:other",)),
        ),
    )

    with pytest.raises(AppQueryError, match="source_snapshot"):
        facade.get_evidence(context=_context(expected_set))
