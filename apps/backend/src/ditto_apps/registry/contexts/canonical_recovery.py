"""Compose canonical maintenance against an explicit offline data root."""

from __future__ import annotations

import re
from collections.abc import Generator
from contextlib import contextmanager
from datetime import UTC, date, datetime
from functools import partial
from hashlib import sha256
from pathlib import Path

from dishka import AsyncContainer, Container
from ditto_application.processes.ingestion.advance_history import CLOSE_ETF_HISTORY
from ditto_application.processes.ingestion.historical_members import (
    FULL_A_SHARE_HISTORY,
)
from ditto_application.processes.ingestion.workstation_baseline import (
    WorkstationBaselineService,
)
from ditto_application.published_history import PublishedHistoryScope
from ditto_data.catalog.source_observation import SourceObservationArchive
from ditto_data.services.canonical_data import (
    CanonicalDataService,
    PublicationManifest,
    PublicationRegistration,
)
from ditto_platform.foundation.util.io import atomic_bytes_write

from ditto_apps.models.close_session import (
    CloseReleaseVerification,
    WorkstationBaselineStatus,
)
from ditto_apps.registry.container import make_app_container
from ditto_apps.registry.infra.retained_fuyao import verify_retained_adjustment_snapshot


def stage_current_workstation_baseline(
    container: Container, close_root: Path
) -> dict[str, object]:
    """Require the exact, verified close receipts before staging the combination."""
    verifications = CloseReleaseVerifications.from_container(container, close_root)
    current = verifications.current_versions()
    versions = {}
    for scope in (FULL_A_SHARE_HISTORY, CLOSE_ETF_HISTORY):
        version = current.get(scope)
        if version is None:
            raise ValueError(f"missing current close scope: {scope}")
        proof = verifications.read(version, scope)
        registration = verifications.registrations(proof.trade_date).get(scope)
        if registration is None or registration.version_id != version:
            raise ValueError(f"missing exact close registration: {scope}")
        versions[scope] = version
    baseline = container.get(WorkstationBaselineService).stage(versions)
    return {"baseline_id": baseline.baseline_id, **baseline.model_dump(mode="json")}


def activate_restored_workstation_baseline(
    container: Container, restored_root: Path, baseline_id: str, previous: str | None
) -> None:
    """Activate the exact candidate contained in the independently verified restore."""
    canonical = container.get(CanonicalDataService)
    restored = CanonicalDataService(restored_root / "canonical")
    if restored.root == canonical.root:
        raise ValueError("workstation activation requires a separate restored root")
    candidate = canonical.workstation_baseline(baseline_id)
    if candidate is None or restored.workstation_baseline(baseline_id) != candidate:
        raise ValueError("restored workstation baseline differs from the candidate")
    restored.verify_baseline_observations(restored_root, candidate)
    canonical.verify_baseline_observations(canonical.root.parent, candidate)
    versions = {item.scope_key: item.version_id for item in candidate.publications}
    if any(
        restored.current_version_ids().get(scope) != version
        for scope, version in versions.items()
    ):
        raise ValueError("restored scopes differ from the candidate")
    canonical.activate_workstation_baseline(
        baseline_id, previous=previous, expected_versions=versions
    )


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
        canonical.inspect_current(
            evidence_root=data_root,
            verify_retained_adjustments=partial(
                verify_retained_adjustment_snapshot, data_root
            ),
        )
        if canonical.root.exists()
        else {}
    )


def verify_close_recovery_bindings(
    data_root: Path,
    claims: set[tuple[date, str, str]],
    proofs: list[CloseReleaseVerification],
) -> int:
    """Match retained claims to the registered archive inspected by the recipe."""
    canonical = CanonicalDataService(data_root / "canonical")
    claims = claims | {
        (proof.trade_date, proof.scope_key, proof.data_version_id) for proof in proofs
    }
    manifests = canonical.recovery_manifests({identity for _, _, identity in claims})
    for day, scope, identity in sorted(claims):
        if _close_manifest_target(manifests[identity], scope) != day:
            raise ValueError(
                f"close canonical version {identity} is for a different day"
            )
    for proof in proofs:
        objects = {
            part.sha256: part.size
            for dataset in manifests[proof.data_version_id].datasets.values()
            for part in dataset.files
        }
        if objects != proof.objects:
            raise ValueError(
                f"close witness objects differ from manifest {proof.data_version_id}"
            )
    return len(manifests)


def unavailable_close_recovery_witnesses(
    data_root: Path, close_root: Path, claims: set[tuple[date, str, str]]
) -> list[dict[str, str]]:
    """Apply the live receipt qualification to the reported current claims."""
    reader = CloseReleaseVerifications(
        CanonicalDataService(data_root / "canonical"), close_root
    )
    unavailable: list[dict[str, str]] = []
    for day, scope, version in sorted(claims):
        try:
            if reader.read(version, scope).trade_date != day:
                raise ValueError("close archive verification receipt target mismatch")
        except (OSError, ValueError) as error:
            unavailable.append(
                {
                    "trade_date": day.isoformat(),
                    "scope_key": scope,
                    "data_version_id": version,
                    "reason": str(error),
                }
            )
    return unavailable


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
    target = _close_manifest_target(bound.manifest, scope_key)
    objects = canonical.verify_objects(bound)
    return CloseReleaseVerification(
        data_version_id=bound.version_id,
        scope_key=scope_key,
        trade_date=target,
        verified_at=datetime.now(UTC),
        objects=objects,
    )


def _close_manifest_target(manifest: PublicationManifest, scope_key: str) -> date:
    if manifest.inputs.scope_key != scope_key:
        raise ValueError("canonical release belongs to a different close scope")
    scope = PublishedHistoryScope.model_validate(manifest.inputs.context)
    if not scope.execution_start <= scope.end:
        raise ValueError("canonical release has no executed session")
    required = {
        "calendar",
        f"{scope.asset_class}_daily",
        f"{scope.asset_class}_execution",
        "fund_adj" if scope.asset_class == "etf" else "adj_factor",
    }
    if any(
        name not in manifest.datasets
        or not manifest.datasets[name].files_for_window(scope.end, scope.end)
        for name in required
    ):
        raise ValueError("canonical release does not cover its target session")
    return scope.end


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

    def has_active_baseline(self) -> bool:
        """Tell close processing whether an initial activation has occurred."""
        return self._canonical.workstation_baseline() is not None

    def baseline_status(self) -> WorkstationBaselineStatus | None:
        """Report one fixed combination and dates of the available scope bindings."""
        baseline = self._canonical.workstation_baseline()
        if baseline is None:
            return None
        unavailable = self._canonical.unusable_versions(
            {item.version_id for item in baseline.publications}
        )
        return WorkstationBaselineStatus(
            baseline_id=baseline.baseline_id,
            scope_through={
                item.scope_key: item.through
                for item in baseline.publications
                if item.version_id not in unavailable
            },
            listed_share_through=max(
                (
                    item.through
                    for item in baseline.observations
                    if item.dataset == "fund_share"
                ),
                default=None,
            ),
        )

    def registrations(self, day: date) -> dict[str, PublicationRegistration]:
        """Read the close pair's original durable catalog facts."""
        return self._canonical.release_registrations(day)

    def registered_days(self, through: date) -> tuple[date, ...]:
        """Discover interrupted releases with no filesystem receipt."""
        return self._canonical.registered_release_days(through)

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
        first_path = self._first_path(version_id)
        if not first_path.exists():
            try:
                previous = self._read_proof(path, version_id, scope_key)
            except (ValueError, OSError):
                previous = None
            first = (
                previous
                if previous
                and previous.trade_date == day
                and previous.objects == proof.objects
                else proof
            )
            atomic_bytes_write(first.model_dump_json().encode(), first_path)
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

    def _first_path(self, version_id: str) -> Path:
        return self._directory / "first" / self._path(version_id).name

    def read_first(self, version_id: str, scope_key: str) -> CloseReleaseVerification:
        """Read the first retained witness without rewriting its observation time."""
        first = self._first_path(version_id)
        path = first if first.exists() else self._path(version_id)
        return self._read_proof(path, version_id, scope_key)

    def read(self, version_id: str, scope_key: str) -> CloseReleaseVerification:
        """Return the exact witness after checking live revocation and presence."""
        proof = self._read_proof(self._path(version_id), version_id, scope_key)
        self._canonical.assert_archive_present(version_id, proof.objects)
        return proof

    @staticmethod
    def _read_proof(
        path: Path, version_id: str, scope_key: str
    ) -> CloseReleaseVerification:
        try:
            proof = CloseReleaseVerification.model_validate_json(path.read_bytes())
        except FileNotFoundError as exc:
            raise ValueError("close archive verification receipt missing") from exc
        if (
            proof.data_version_id != version_id
            or proof.scope_key != scope_key
            or proof.verified_at > datetime.now(UTC)
        ):
            raise ValueError("close archive verification receipt identity mismatch")
        return proof
