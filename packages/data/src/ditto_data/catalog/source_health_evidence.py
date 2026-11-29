"""Scoped catalog and lifecycle facts for a source health request."""

from dataclasses import dataclass
from typing import Protocol

from ditto_data.catalog.source_snapshot import ProviderSnapshot
from ditto_data.ingestion.partition_state import PartitionCheckpoint
from ditto_data.models.ingestion import IngestionLog


@dataclass(frozen=True, slots=True)
class SourceHealthFacts:
    """One read snapshot of immutable observations and current recovery state."""

    snapshots: tuple[ProviderSnapshot, ...]
    pending: tuple[PartitionCheckpoint, ...]
    completions: tuple[PartitionCheckpoint, ...]
    logs: tuple[IngestionLog, ...] = ()


class SourceHealthEvidenceReader(Protocol):
    """Read source health facts under a shared storage snapshot."""

    def __call__(
        self, keys: tuple[tuple[str, str], ...], trade_dates: tuple[str, ...]
    ) -> SourceHealthFacts:
        """Read requested dataset/source keys and business dates."""
        ...
