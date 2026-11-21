"""Compose canonical maintenance against an explicit offline data root."""

from collections.abc import Generator
from contextlib import contextmanager
from datetime import date
from pathlib import Path

from ditto_application.processes.ingestion.historical_members import (
    FULL_A_SHARE_HISTORY,
)
from ditto_application.published_history import PublishedHistoryScope
from ditto_data.catalog.source_observation import SourceObservationArchive
from ditto_data.services.canonical_data import CanonicalDataService

from ditto_apps.registry.container import make_app_container


@contextmanager
def canonical_backup_window(data_root: Path) -> Generator[None]:
    """Exclude publishers when the offline source already has canonical state."""
    canonical = CanonicalDataService(data_root / "canonical")
    if canonical.root.exists():
        with canonical.maintenance():
            yield
    else:
        yield


def inspect_canonical_recovery(data_root: Path) -> dict[str, str]:
    """Verify published inputs and their retained original source evidence."""
    database = data_root / "metadata/metadata.sqlite"
    SourceObservationArchive(data_root / "source_observations").verify(
        metadata_database=database
    )
    canonical = CanonicalDataService(data_root / "canonical")
    return (
        canonical.inspect_current(evidence_root=data_root)
        if canonical.root.exists()
        else {}
    )


def prune_canonical_orphans(*, apply: bool) -> dict[str, object]:
    """Use the configured data root for the explicit maintenance command."""
    container = make_app_container()
    try:
        canonical = container.get(CanonicalDataService)
        paths = canonical.prune_orphans(apply=apply)
        return {"root": str(canonical.root), "removed": apply, "paths": list(paths)}
    finally:
        container.close()


def latest_close_release(
    version_id: str | None = None, *, scope_key: str = FULL_A_SHARE_HISTORY
) -> tuple[str, date]:
    """Validate the exact scope's registered version and retained publication bytes."""
    container = make_app_container()
    try:
        canonical = container.get(CanonicalDataService)
        bound = canonical.bind(version_id, scope_key=scope_key)
        scope = PublishedHistoryScope.model_validate(bound.manifest.inputs.context)
        if not scope.execution_start <= scope.end:
            raise ValueError("canonical release has no executed session")
        datasets = bound.manifest.datasets
        required = {
            "calendar",
            f"{scope.asset_class}_daily",
            f"{scope.asset_class}_execution",
            "fund_adj" if scope.asset_class == "etf" else "adj_factor",
        }
        if any(
            name not in datasets
            or not datasets[name].files_for_window(scope.end, scope.end)
            for name in required
        ):
            raise ValueError("canonical release does not cover its target session")
        canonical.verify_objects(bound)
        return bound.version_id, scope.end
    finally:
        container.close()
