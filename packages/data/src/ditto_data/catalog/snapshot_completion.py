"""Bind durable ingestion evidence to exact provider content."""

import re
from collections.abc import Iterable, Sequence
from datetime import datetime

from ditto_data.catalog.dataset_spec import REQUIRED_REFERENCE_MARKET_DATASETS
from ditto_data.catalog.metadata import has_equivalent_quality_constraints
from ditto_data.catalog.source_snapshot import (
    EQUIVALENT_QUALITY_BASIS,
    MARGIN_VERIFIED_MARKET_ROWS,
    SNAPSHOT_WRITE_QUALITY_BASIS,
    ProviderSnapshot,
    ProviderSnapshotReader,
    request_parameters_hash,
)
from ditto_data.ingestion.partition_state import (
    PartitionCheckpoint,
    PartitionLifecycleReader,
    PartitionLifecycleStatus,
)

SNAPSHOT_WRITE_QUALITY_LEVELS = "write_quality_levels"
MARGIN_REQUIRED_EXCHANGES = frozenset({"SH", "SZ"})


def checkpoint_matches_snapshot(
    checkpoint: PartitionCheckpoint, snapshot: ProviderSnapshot
) -> bool:
    """
    An interval alone cannot attest another revision's payload.

    Committed payload evidence carries the exact snapshot identity; an intent
    only proves byte-level intent and stays deliberately conservative.
    """
    return (
        checkpoint.dataset_id == snapshot.dataset_id
        and checkpoint.source == snapshot.source
        and checkpoint.request_start == snapshot.request_start
        and checkpoint.request_end == snapshot.request_end
        and checkpoint.payload_id is not None
        and (
            (
                checkpoint.status is not PartitionLifecycleStatus.COMPLETE
                and checkpoint.payload_id == f"intent:{snapshot.checksum}"
            )
            or (
                checkpoint.payload_id.startswith(f"payload:{snapshot.checksum}:")
                and checkpoint.payload_id.endswith(f":{snapshot.snapshot_id}")
            )
        )
    )


def is_completed_checkpoint(
    checkpoint: PartitionCheckpoint,
    snapshot: ProviderSnapshot,
    completed_before: datetime | None,
) -> bool:
    """Verify the exact completed input visible by the publication cutoff."""
    return (
        checkpoint.status is PartitionLifecycleStatus.COMPLETE
        and checkpoint.complete_evidence_id == snapshot.snapshot_id
        and (completed_before is None or checkpoint.updated_at <= completed_before)
        and checkpoint_matches_snapshot(checkpoint, snapshot)
        and not market_response_missing_required_rows(snapshot)
    )


def market_response_missing_required_rows(snapshot: ProviderSnapshot) -> bool:
    """Refute zero-row margin and required reference receipts."""
    return (
        snapshot.dataset_id in REQUIRED_REFERENCE_MARKET_DATASETS | {"margin_trading"}
        and snapshot.row_count == 0
        and snapshot.market_wide
    )


def margin_market_covers_date(snapshot: ProviderSnapshot, trade_date: str) -> bool:
    """A market session needs written rows and verified exchange coverage."""
    return margin_market_row_count(snapshot, trade_date) is not None


def margin_market_row_count(snapshot: ProviderSnapshot, trade_date: str) -> int | None:
    """Read the date count bound to an exact, verified market write."""
    coverage = dict(snapshot.response_metadata).get(MARGIN_VERIFIED_MARKET_ROWS)
    if not coverage:
        return None
    write = canonical_write_identity(snapshot)
    if not (
        snapshot.dataset_id == "margin_trading"
        and snapshot.source == "tushare"
        and snapshot.market_wide
        and snapshot.payload_retained
        and write is not None
        and write[1] == snapshot.row_count > 0
        and snapshot.request_parameters_hash
        == request_parameters_hash(
            snapshot.dataset_id,
            snapshot.source,
            snapshot.request_start,
            snapshot.request_end,
            None,
        )
        and snapshot.request_start <= trade_date <= snapshot.request_end
        and snapshot.snapshot_id == snapshot.expected_snapshot_id()
    ):
        return None
    counts: dict[str, int] = {}
    for item in coverage.split(","):
        day, _, rows = item.partition(":")
        if (
            not snapshot.request_start <= day <= snapshot.request_end
            or day in counts
            or not rows.isdecimal()
            or int(rows) < len(MARGIN_REQUIRED_EXCHANGES)
        ):
            return None
        counts[day] = int(rows)
    return (
        counts.get(trade_date) if sum(counts.values()) == snapshot.row_count else None
    )


def snapshot_completed(
    snapshot: ProviderSnapshot,
    lifecycle: PartitionLifecycleReader,
    *,
    completed_before: datetime | None = None,
    snapshot_reader: ProviderSnapshotReader | None = None,
) -> bool:
    """The COMPLETE row itself pins the exact snapshot identity it attests."""
    candidates = (snapshot,)
    if snapshot.dataset_id == "margin_trading" and (
        origin := snapshot.margin_requalified_from
    ):
        parent = snapshot_reader.get_snapshot(origin) if snapshot_reader else None
        if parent is None:
            return False
        candidates = (snapshot, parent)
    checkpoints = (
        checkpoint
        for item in candidates
        for checkpoint in lifecycle.list_complete(
            dataset_id=item.dataset_id,
            source=item.source,
            complete_evidence_id=item.snapshot_id,
        )
    )
    return snapshot.snapshot_id in snapshot_completion_times(
        candidates, checkpoints, completed_before=completed_before
    )


def completed_snapshots(
    snapshots: Iterable[ProviderSnapshot],
    lifecycle: PartitionLifecycleReader,
    *,
    completed_before: datetime | None = None,
) -> tuple[ProviderSnapshot, ...]:
    """Bind a batch with one completion read per dataset, without caching state."""
    candidates = tuple(snapshots)
    completed = retained_completion_times(candidates, lifecycle, completed_before)
    return tuple(item for item in candidates if item.snapshot_id in completed)


def retained_completion_times(
    snapshots: Sequence[ProviderSnapshot],
    lifecycle: PartitionLifecycleReader,
    completed_before: datetime | None,
) -> dict[str, datetime]:
    """Read the earliest exact COMPLETE receipt for each retained candidate."""
    checkpoints = (
        checkpoint
        for dataset_id in {snapshot.dataset_id for snapshot in snapshots}
        for checkpoint in lifecycle.list_complete(dataset_id=dataset_id)
    )
    return snapshot_completion_times(
        snapshots, checkpoints, completed_before=completed_before
    )


def snapshot_completion_times(
    snapshots: Iterable[ProviderSnapshot],
    checkpoints: Iterable[PartitionCheckpoint],
    *,
    completed_before: datetime | None = None,
) -> dict[str, datetime]:
    """Find the first exact completion, including the origin of derived receipts."""
    by_id = {snapshot.snapshot_id: snapshot for snapshot in snapshots}
    completed: dict[str, datetime] = {}
    for checkpoint in checkpoints:
        evidence_id = checkpoint.complete_evidence_id
        if evidence_id is None or (snapshot := by_id.get(evidence_id)) is None:
            continue
        if is_completed_checkpoint(checkpoint, snapshot, completed_before):
            completed[evidence_id] = min(
                completed.get(evidence_id, checkpoint.updated_at), checkpoint.updated_at
            )
    for snapshot in by_id.values():
        if snapshot.dataset_id != "margin_trading" or not (
            origin := snapshot.margin_requalified_from
        ):
            continue
        if (
            (parent := by_id.get(origin)) is None
            or (parent_completed := completed.get(origin)) is None
            or max(parent_completed, parent.created_at) > snapshot.created_at
            or not _matches_margin_origin(snapshot, parent)
        ):
            completed.pop(snapshot.snapshot_id, None)
    return completed


def _matches_margin_origin(
    snapshot: ProviderSnapshot, parent: ProviderSnapshot
) -> bool:
    return (
        parent.margin_requalified_from is None
        and parent.snapshot_id == parent.expected_snapshot_id()
        and parent.market_wide
        and parent.payload_retained
        and parent.dataset_id == snapshot.dataset_id
        and parent.source == snapshot.source
        and parent.request_start == snapshot.request_start == snapshot.request_end
        and parent.request_end == snapshot.request_end
        and parent.request_parameters_hash == snapshot.request_parameters_hash
        and parent.checksum == snapshot.checksum
        and parent.row_count == snapshot.row_count
        and parent.payload_uri == snapshot.payload_uri
        and canonical_write_identity(parent) == canonical_write_identity(snapshot)
        and margin_market_covers_date(snapshot, snapshot.request_end)
    )


def canonical_write_identity(snapshot: ProviderSnapshot) -> tuple[str, int] | None:
    """Canonical output attested by the same completed ingestion as the payload."""
    metadata = dict(snapshot.response_metadata)
    checksum = metadata.get("canonical_checksum")
    rows = metadata.get("canonical_row_count", "")
    if not checksum or not rows.isdecimal():
        return None
    return checksum, int(rows)


def attests_equivalent_quality(snapshot: ProviderSnapshot) -> bool:
    """Verify an explicit substitute receipt for the audited ingestion path."""
    write = canonical_write_identity(snapshot)
    metadata = dict(snapshot.response_metadata)
    return (
        has_equivalent_quality_constraints(snapshot.dataset_id, snapshot.source)
        and snapshot.payload_retained
        and metadata.get(SNAPSHOT_WRITE_QUALITY_BASIS) == EQUIVALENT_QUALITY_BASIS
        and SNAPSHOT_WRITE_QUALITY_LEVELS not in metadata
        and snapshot.snapshot_id == snapshot.expected_snapshot_id()
        and write is not None
        and (
            write[1] > 0
            or (snapshot.dataset_id == "etf_dividend" and snapshot.row_count == 0)
        )
    )


def attests_empty_ticker_response(snapshot: ProviderSnapshot) -> bool:
    """Recognize an ingestion-issued negative response for its precise request."""
    metadata = dict(snapshot.response_metadata)
    ticker = metadata.get("source_ticker")
    return (
        ticker is not None
        and bool(ticker.strip())
        and snapshot.source_ticker_scope == frozenset((ticker,))
        and attests_empty_provider_response(snapshot)
    )


def attests_empty_provider_response(snapshot: ProviderSnapshot) -> bool:
    """Prove a recorded zero-row response without inventing a retained payload."""
    metadata = dict(snapshot.response_metadata)
    return (
        snapshot.row_count == 0
        and not snapshot.payload_retained
        and snapshot.payload_uri is None
        and metadata.get("snapshot_layer") == "verified_empty_provider_observation"
        and re.fullmatch(r"empty:sha256:[0-9a-f]{64}", snapshot.checksum) is not None
        and canonical_write_identity(snapshot) == (snapshot.checksum, 0)
        and snapshot.snapshot_id == snapshot.expected_snapshot_id()
        and snapshot.request_parameters_hash
        == request_parameters_hash(
            snapshot.dataset_id,
            snapshot.source,
            snapshot.request_start,
            snapshot.request_end,
            metadata.get("source_ticker"),
        )
    )
