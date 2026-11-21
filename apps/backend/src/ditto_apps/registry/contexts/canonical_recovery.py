"""Compose canonical maintenance against an explicit offline data root."""

from __future__ import annotations

import re
from collections.abc import Generator
from contextlib import contextmanager
from datetime import UTC, date, datetime
from hashlib import sha256
from pathlib import Path

from dishka import AsyncContainer, Container
from ditto_application.processes.ingestion.historical_members import (
    FULL_A_SHARE_HISTORY,
)
from ditto_application.published_history import PublishedHistoryScope
from ditto_data.catalog.source_observation import SourceObservationArchive
from ditto_data.services.canonical_data import CanonicalDataService
from ditto_platform.foundation.util.io import atomic_bytes_write

from ditto_apps.models.close_session import CloseReleaseVerification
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
        proof = _verify_close_release(
            container.get(CanonicalDataService), version_id, scope_key
        )
        return proof.data_version_id, proof.trade_date
    finally:
        container.close()


def _verify_close_release(
    canonical: CanonicalDataService, version_id: str | None, scope_key: str
) -> CloseReleaseVerification:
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
    objects = canonical.verify_objects(bound)
    return CloseReleaseVerification(
        data_version_id=bound.version_id,
        scope_key=scope_key,
        trade_date=scope.end,
        verified_at=datetime.now(UTC),
        objects=objects,
    )


class CloseReleaseVerifications:
    """Persist full checks; project their timestamps after live presence checks."""

    def __init__(self, canonical: CanonicalDataService, close_root: Path) -> None:
        self._canonical = canonical
        self._directory = close_root / "verified-publications"

    @classmethod
    def from_container(
        cls, container: Container, close_root: Path
    ) -> CloseReleaseVerifications:
        """Build an offline writer using the job or CLI container."""
        return cls(container.get(CanonicalDataService), close_root)

    @classmethod
    async def from_app(
        cls, container: AsyncContainer, close_root: Path
    ) -> CloseReleaseVerifications:
        """Reuse the API's canonical reader."""
        return cls(await container.get(CanonicalDataService), close_root)

    def current_versions(self) -> dict[str, str]:
        """Read the currently registered version IDs for all scopes."""
        return self._canonical.current_version_ids()

    def _path(self, version_id: str) -> Path:
        if re.fullmatch(r"[a-f0-9]{64}", version_id) is None:
            raise ValueError("invalid close verification identity")
        return self._directory / f"{version_id}.json"

    def record(
        self,
        version_id: str,
        scope_key: str,
        day: date,
        *,
        archive_previous: bool = False,
    ) -> CloseReleaseVerification:
        """Verify the retained bytes before saving a publication witness."""
        proof = _verify_close_release(self._canonical, version_id, scope_key)
        if proof.trade_date != day:
            raise ValueError("canonical release target differs from the close receipt")
        path = self._path(version_id)
        if archive_previous:
            try:
                content = path.read_bytes()
            except FileNotFoundError:
                pass
            else:
                history = self._directory / "history" / version_id
                history_path = history / f"{sha256(content).hexdigest()}.json"
                if not history_path.exists():
                    atomic_bytes_write(content, history_path)
        atomic_bytes_write(proof.model_dump_json().encode(), path)
        return proof

    def read(self, version_id: str, scope_key: str) -> CloseReleaseVerification:
        """Return the exact witness after checking live revocation and presence."""
        try:
            proof = CloseReleaseVerification.model_validate_json(
                self._path(version_id).read_bytes()
            )
        except FileNotFoundError as exc:
            raise ValueError("close archive verification receipt missing") from exc
        if (
            proof.data_version_id != version_id
            or proof.scope_key != scope_key
            or proof.verified_at > datetime.now(UTC)
        ):
            raise ValueError("close archive verification receipt identity mismatch")
        self._canonical.assert_archive_present(version_id, proof.objects)
        return proof
