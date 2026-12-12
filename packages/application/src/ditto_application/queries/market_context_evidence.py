"""Lake v2 generation-bound adapter for Agent MarketContext evidence."""

from __future__ import annotations

from collections.abc import Mapping

from ditto_application.exceptions import AppQueryError
from ditto_application.lake_market import LakeMarketReader
from ditto_application.queries.evidence_contracts import (
    EvidencePayloadReadModel,
    EvidenceTemporalContext,
    MarketContextEvidenceReadModel,
    aggregate_source_snapshot_ids,
)
from ditto_application.queries.market_context import (
    MarketContextFacade,
    MarketContextRequest,
    MarketContextView,
)

__all__ = ["MARKET_CONTEXT_DATASETS", "MarketContextEvidenceQueryFacade"]

MARKET_CONTEXT_DATASETS: tuple[str, ...] = (
    "equity_daily",
    "index_daily",
    "macro_cn_macro",
    "macro_us_fred",
)
_REQUIRED_DATASETS = frozenset({"equity_daily", "index_daily"})


def _error(code: str, reason: str, **details: object) -> AppQueryError:
    return AppQueryError(
        f"market context evidence failed closed: {reason}",
        details={"code": code, "reason": reason, **details},
    )


def _payload(view: MarketContextView) -> Mapping[str, object]:
    return {
        "as_of": view.as_of,
        "knowledge_cutoff": view.knowledge_cutoff,
        "publication_cutoff": view.publication_cutoff,
        "source_snapshot_set_id": view.source_snapshot_set_id,
        "source_snapshot_ids": view.source_snapshot_ids,
        "status": view.status,
        "feature_set_id": view.feature_set_id,
        "feature_version": view.feature_version,
        "regime_label": view.regime_label,
        "regime_score": view.regime_score,
        "drivers": view.drivers,
        "metrics": view.metrics,
        "impacts": view.impacts,
        "missing_inputs": view.missing_inputs,
        "data_conflicts": view.data_conflicts,
        "uncertainties": view.uncertainties,
        "evidence_refs": view.evidence_refs,
    }


class MarketContextEvidenceQueryFacade:
    """Resolve Lake v2 dataset generations before reading MarketContext evidence."""

    def __init__(
        self,
        *,
        lake_market: LakeMarketReader,
        market_context: MarketContextFacade,
    ) -> None:
        self._lake_market = lake_market
        self._market_context = market_context

    def get_evidence(
        self,
        *,
        context: EvidenceTemporalContext,
    ) -> MarketContextEvidenceReadModel:
        """Read a context only when Lake v2 generations match the host context."""
        present_datasets: list[str] = []
        for dataset_key in MARKET_CONTEXT_DATASETS:
            if self._lake_market.control_store.get_watermark(dataset_key) is not None:
                present_datasets.append(dataset_key)

        missing_core = tuple(sorted(_REQUIRED_DATASETS - set(present_datasets)))
        if missing_core:
            raise _error(
                "MARKET_CONTEXT_SNAPSHOT_REQUIRED",
                "core_dataset_watermark_missing",
                missing_datasets=missing_core,
            )

        snapshot_ids = tuple(
            self._lake_market.version_id(key) for key in present_datasets
        )
        snapshot_set_id = aggregate_source_snapshot_ids(snapshot_ids)
        if snapshot_set_id is None:
            raise _error(
                "MARKET_CONTEXT_SNAPSHOT_REQUIRED",
                "observed_snapshot_set_empty",
            )
        if snapshot_set_id != context.source_snapshot_id:
            raise _error(
                "MARKET_CONTEXT_SNAPSHOT_MISMATCH",
                "host_snapshot_set_does_not_match_lake_generations",
                expected_snapshot_set_id=snapshot_set_id,
                actual_snapshot_set_id=context.source_snapshot_id,
            )

        view = self._market_context.get_context(
            MarketContextRequest(
                as_of=context.decision_time,
                knowledge_cutoff=context.knowledge_cutoff,
                publication_cutoff=context.publication_cutoff,
                source_snapshot_ids=snapshot_ids,
            )
        )
        if (
            view.source_snapshot_ids != snapshot_ids
            or view.source_snapshot_set_id != snapshot_set_id
        ):
            raise _error(
                "MARKET_CONTEXT_PROVENANCE_MISMATCH",
                "market_context_changed_source_snapshot_set",
            )
        payload = EvidencePayloadReadModel.seal(
            schema_version=1,
            value=_payload(view),
        )
        lineage = tuple(
            dict.fromkeys(
                (
                    f"market-context:{view.feature_set_id}",
                    *(f"snapshot:{snapshot_id}" for snapshot_id in snapshot_ids),
                    *view.evidence_refs,
                )
            )
        )
        return MarketContextEvidenceReadModel(
            status=view.status,
            source_snapshot_set_id=snapshot_set_id,
            source_snapshot_ids=snapshot_ids,
            temporal_context=context,
            payload=payload,
            artifact_refs=(),
            lineage=lineage,
        )
