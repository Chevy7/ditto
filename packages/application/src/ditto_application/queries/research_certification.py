"""Read-only adapter from Tier 2 Lake v2 watermarks to R3 certification probes."""

from __future__ import annotations

from datetime import date

from ditto_analysis.research.catalog_service import ResearchCatalogService
from ditto_data.lake.layout import LAKE_DATASET_SPECS

from ditto_application.lake_market import LakeMarketReader
from ditto_application.research_certification_contracts import (
    ResearchCertificationRequest,
    ResearchCertificationResult,
    ResearchSnapshotEvidence,
)

__all__ = ["DataReadinessCertificationProbe"]

_LEGACY_TO_LAKE_KEY: dict[str, str] = {
    "stock_daily": "equity_daily",
    "adj_factor": "equity_daily",
    "stock_limit": "equity_daily",
    "stock_status": "equity_daily",
    "valuation_metrics": "equity_daily_basic",
    "moneyflow": "equity_moneyflow",
    "cyq_perf": "equity_cyq_perf",
    "balance_sheet": "equity_financial_raw",
    "income_statement": "equity_financial_raw",
    "cash_flow": "equity_financial_raw",
    "fina_indicator": "equity_financial_ttm",
    "limit_list": "smart_limit_list",
    "margin_trading": "smart_pledge_margin",
    "pledge_ratio": "smart_pledge_margin",
    "etf_daily": "etf_daily",
    "fund_share": "etf_daily",
    "fund_adj": "etf_daily",
    "index_daily": "index_daily",
    "index_weight": "index_weights",
    "index_valuation": "index_valuation",
    "macro_indicators": "macro_cn_macro",
}


class DataReadinessCertificationProbe:
    """Assess Lake v2 watermark readiness for the R3 certification profile."""

    def __init__(
        self,
        lake_market: LakeMarketReader,
        research_catalog: ResearchCatalogService,
    ) -> None:
        self._lake_market = lake_market
        self._research_catalog = research_catalog

    def assess(
        self,
        request: ResearchCertificationRequest,
    ) -> ResearchCertificationResult:
        """Assess Lake v2 dataset watermarks without mutating control store state."""
        requirements = request.requirements
        reasons: set[str] = set()
        report_ids: list[str] = []

        if not requirements:
            reasons.add("SNAPSHOT_REQUIREMENT_MISSING")
        else:
            store = self._lake_market.control_store
            for item in requirements:
                lake_key = (
                    item.dataset_id
                    if item.dataset_id in LAKE_DATASET_SPECS
                    else _LEGACY_TO_LAKE_KEY.get(item.dataset_id, item.dataset_id)
                )
                wm = store.get_watermark(lake_key)
                if wm is None:
                    reasons.add(f"WATERMARK_MISSING:{item.dataset_id}")
                    continue
                if wm.status == "failed":
                    reasons.add(f"WATERMARK_FAILED:{item.dataset_id}")
                    continue
                if (
                    wm.latest_business_date is None
                    or wm.latest_business_date < request.required_to
                ):
                    reasons.add(f"WATERMARK_INCOMPLETE:{item.dataset_id}")
                    continue
                report_ids.append(self._lake_market.version_id(lake_key))

        snapshot_record = self._research_catalog.get_dataset_snapshot(
            request.snapshot_identity.snapshot_id
        )
        snapshot_evidence: ResearchSnapshotEvidence | None = None
        if snapshot_record is None:
            reasons.add("RESEARCH_SNAPSHOT_MISSING")
        else:
            try:
                snapshot_evidence = ResearchSnapshotEvidence(
                    snapshot_id=snapshot_record.snapshot_id,
                    dataset_id=snapshot_record.dataset_id,
                    manifest_hash=snapshot_record.manifest_hash,
                    source_snapshot_ids=snapshot_record.source_snapshot_ids,
                    snapshot_start=date.fromisoformat(snapshot_record.snapshot_start),
                    snapshot_end=date.fromisoformat(snapshot_record.snapshot_end),
                    known_at_policy=snapshot_record.known_at_policy,
                    builder_version=snapshot_record.builder_version,
                )
            except ValueError:
                reasons.add("RESEARCH_SNAPSHOT_INVALID")

        return ResearchCertificationResult(
            ready=(not reasons and snapshot_evidence is not None),
            profile=request.profile,
            dataset_ids=tuple(item.dataset_id for item in requirements),
            report_ids=tuple(report_ids),
            reason_codes=tuple(sorted(reasons)),
            snapshot_evidence=snapshot_evidence,
        )
