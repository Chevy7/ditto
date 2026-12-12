"""Read saved research dataset identities and reports without writes."""

from __future__ import annotations

from dataclasses import asdict

from ditto_analysis.research.artifact_service import ResearchArtifactService
from ditto_analysis.research.catalog_service import ResearchCatalogService
from ditto_analysis.research.specs import DatasetSnapshot, KnownAtPolicy
from ditto_features.errors import DerivedNotFoundError

from ditto_application.lake_market import LakeMarketReader
from ditto_application.research_dataset_inputs import validate_research_input_versions

__all__ = ["ResearchDatasetQuery"]


class ResearchDatasetQuery:
    """Only completed catalog snapshots are visible to readers."""

    def __init__(
        self,
        *,
        research_catalog_service: ResearchCatalogService,
        research_artifact_service: ResearchArtifactService,
        lake_market: LakeMarketReader,
    ) -> None:
        self._catalog = research_catalog_service
        self._artifacts = research_artifact_service
        self._lake_market = lake_market

    def get_snapshot(self, snapshot_id: str) -> DatasetSnapshot:
        """Read one exact completed snapshot; never rebuild or choose latest."""
        record = self._catalog.get_dataset_snapshot(snapshot_id)
        if record is None:
            raise DerivedNotFoundError(derived_id=snapshot_id)
        validate_research_input_versions(record.resolved_inputs, self._lake_market)
        fields = asdict(record)
        fields["start"] = fields.pop("snapshot_start")
        fields["end"] = fields.pop("snapshot_end")
        fields["known_at_policy"] = KnownAtPolicy(record.known_at_policy)
        return DatasetSnapshot(**fields)

    def load_build_report(self, snapshot: DatasetSnapshot) -> dict[str, object]:
        """Load the report via its catalog-owned path."""
        saved = self.get_snapshot(snapshot.snapshot_id)
        report = self._artifacts.read_verified_report(saved)
        validate_research_input_versions(saved.resolved_inputs, self._lake_market)
        return report
