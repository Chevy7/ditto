"""Canonical source-set identity for derived publication and consumption."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from hashlib import sha256

from ditto_platform.foundation import json_dumps_bytes


@dataclass(frozen=True)
class SourceSnapshotProvenance:
    """Resolved source snapshot aggregate plus exact selected source snapshots."""

    source_snapshot_id: str | None
    source_snapshot_ids: tuple[str, ...] = ()

    @classmethod
    def from_ids(cls, snapshot_ids: Iterable[str | None]) -> SourceSnapshotProvenance:
        """Build stable aggregate provenance from exact source snapshot IDs."""
        normalized = _normalize_snapshot_ids(snapshot_ids)
        return cls(
            source_snapshot_id=_aggregate_snapshot_id(normalized),
            source_snapshot_ids=normalized,
        )


def _normalize_snapshot_ids(snapshot_ids: Iterable[str | None]) -> tuple[str, ...]:
    return tuple(sorted({snapshot_id for snapshot_id in snapshot_ids if snapshot_id}))


def _aggregate_snapshot_id(snapshot_ids: tuple[str, ...]) -> str | None:
    if len(snapshot_ids) == 0:
        return None
    if len(snapshot_ids) == 1:
        return snapshot_ids[0]
    digest = sha256(json_dumps_bytes(snapshot_ids)).hexdigest()
    return f"snapshot-set:sha256:{digest}"
