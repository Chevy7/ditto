"""Compose canonical maintenance against an explicit offline data root."""

from collections.abc import Generator
from contextlib import contextmanager
from functools import partial
from pathlib import Path

from ditto_data.catalog.provider_payload import FilesystemProviderPayloadStore
from ditto_data.catalog.source_observation import SourceObservationArchive
from ditto_data.catalog.source_snapshot_store import verify_recovery_payloads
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
    if not canonical.root.exists():
        return {}
    return canonical.inspect_current(
        verify_sources=partial(
            verify_recovery_payloads,
            database,
            FilesystemProviderPayloadStore(data_root),
        )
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
