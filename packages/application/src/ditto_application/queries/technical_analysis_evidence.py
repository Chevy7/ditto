"""Lake v2 generation-bound adapter for Agent technical analysis evidence."""

from __future__ import annotations

from dataclasses import asdict

from ditto_application.exceptions import AppQueryError
from ditto_application.lake_market import LakeMarketReader
from ditto_application.queries.evidence_contracts import (
    EvidenceArtifactReference,
    EvidencePayloadReadModel,
    EvidenceTemporalContext,
    InstrumentTechnicalEvidenceQuery,
    InstrumentTechnicalEvidenceReadModel,
    aggregate_source_snapshot_ids,
)
from ditto_application.queries.technical_analysis import (
    TechnicalAnalysisFacade,
    TechnicalAnalysisRequest,
    TechnicalAnalysisSpecDraft,
)

__all__ = [
    "InstrumentTechnicalEvidenceQuery",
    "InstrumentTechnicalEvidenceQueryFacade",
]

_SHA256_HEX_LENGTH = 64


def _error(code: str, reason: str, **details: object) -> AppQueryError:
    return AppQueryError(
        f"technical analysis evidence failed closed: {reason}",
        details={"code": code, "reason": reason, **details},
    )


def _snapshot_hash(snapshot_id: str) -> str:
    digest = snapshot_id.removeprefix("technical-analysis:sha256:")
    if len(digest) != _SHA256_HEX_LENGTH or any(
        item not in "0123456789abcdef" for item in digest
    ):
        raise _error(
            "TECHNICAL_EVIDENCE_IDENTITY_INVALID",
            "technical_snapshot_identity_has_no_sha256",
            snapshot_id=snapshot_id,
        )
    return digest


class InstrumentTechnicalEvidenceQueryFacade:
    """Resolve Lake v2 generation provenance before computing Agent-visible evidence."""

    def __init__(
        self,
        *,
        lake_market: LakeMarketReader,
        technical_analysis: TechnicalAnalysisFacade,
    ) -> None:
        self._lake_market = lake_market
        self._technical_analysis = technical_analysis

    def get_evidence(
        self,
        *,
        query: InstrumentTechnicalEvidenceQuery,
        context: EvidenceTemporalContext,
    ) -> InstrumentTechnicalEvidenceReadModel:
        """Compute technical analysis evidence under Lake v2 generation provenance."""
        master = self._lake_market.control_store.get_instrument(
            int(query.instrument_id)
        )
        dataset_key = (
            "etf_daily"
            if master is not None and master.asset_class == "etf"
            else "equity_daily"
        )
        wm = self._lake_market.control_store.get_watermark(dataset_key)
        if wm is None:
            raise _error(
                "TECHNICAL_EVIDENCE_SNAPSHOT_REQUIRED",
                f"lake_watermark_missing_for_{dataset_key}",
            )
        source_snapshot_ids = (self._lake_market.version_id(dataset_key),)
        snapshot_set_id = aggregate_source_snapshot_ids(source_snapshot_ids)
        if snapshot_set_id is None:
            raise _error(
                "TECHNICAL_EVIDENCE_SNAPSHOT_REQUIRED",
                "completed_lake_snapshot_set_missing",
            )
        if snapshot_set_id != context.source_snapshot_id:
            raise _error(
                "TECHNICAL_EVIDENCE_SNAPSHOT_MISMATCH",
                "host_snapshot_set_does_not_match_lake_generation",
                expected_snapshot_set_id=snapshot_set_id,
                actual_snapshot_set_id=context.source_snapshot_id,
            )
        snapshot = self._technical_analysis.get_snapshot(
            TechnicalAnalysisRequest(
                instrument_id=query.instrument_id,
                instrument_name=query.instrument_name,
                instrument_code=query.instrument_code,
                as_of=context.decision_time,
                knowledge_cutoff=context.knowledge_cutoff,
                publication_cutoff=context.publication_cutoff,
                source_snapshot_ids=source_snapshot_ids,
                spec=TechnicalAnalysisSpecDraft(
                    spec_id="technical-core",
                    spec_version="1",
                    timeframes=("daily", "weekly"),
                ),
                selection_run_id=query.selection_run_id,
                research_case_id=query.research_case_id,
                portfolio_snapshot_id=query.portfolio_snapshot_id,
            )
        )
        if snapshot.source_snapshot_ids != source_snapshot_ids:
            raise _error(
                "TECHNICAL_EVIDENCE_PROVENANCE_MISMATCH",
                "technical_analysis_changed_source_snapshot_set",
            )
        payload = EvidencePayloadReadModel.seal(
            schema_version=1,
            value=asdict(snapshot),
        )
        return InstrumentTechnicalEvidenceReadModel(
            snapshot_id=snapshot.snapshot_id,
            instrument_id=snapshot.instrument_id,
            instrument_name=snapshot.instrument_name,
            status=snapshot.status,
            source_snapshot_ids=snapshot.source_snapshot_ids,
            temporal_context=context,
            payload=payload,
            artifact_refs=(
                EvidenceArtifactReference(
                    artifact_id=snapshot.snapshot_id,
                    artifact_kind="technical_analysis_snapshot",
                    content_hash=_snapshot_hash(snapshot.snapshot_id),
                ),
            ),
            lineage=tuple(
                dict.fromkeys(
                    (
                        snapshot.snapshot_id,
                        *(f"snapshot:{item}" for item in source_snapshot_ids),
                        *(
                            (snapshot.selection_run_id,)
                            if snapshot.selection_run_id is not None
                            else ()
                        ),
                        *(
                            (snapshot.research_case_id,)
                            if snapshot.research_case_id is not None
                            else ()
                        ),
                        *(
                            (snapshot.portfolio_snapshot_id,)
                            if snapshot.portfolio_snapshot_id is not None
                            else ()
                        ),
                    )
                )
            ),
        )
