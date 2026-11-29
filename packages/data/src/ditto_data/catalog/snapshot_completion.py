"""Bind durable ingestion evidence to exact provider content."""

import re
from collections.abc import Iterable
from datetime import datetime

from ditto_data.catalog.dataset_spec import expects_rows_for_market_request
from ditto_data.catalog.metadata import has_equivalent_quality_constraints
from ditto_data.catalog.source_snapshot import (
    EQUIVALENT_QUALITY_BASIS,
    MARGIN_VERIFIED_MARKET_ROWS,
    SNAPSHOT_WRITE_QUALITY_BASIS,
    ProviderSnapshot,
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
    """Refute old zero-row market receipts for margin trading."""
    return (
        snapshot.dataset_id == "margin_trading"
        and snapshot.row_count == 0
        and expects_rows_for_market_request(snapshot.dataset_id, snapshot.request_end)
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
) -> bool:
    """The COMPLETE row itself pins the exact snapshot identity it attests."""
    return any(
        is_completed_checkpoint(checkpoint, snapshot, completed_before)
        for checkpoint in lifecycle.list_complete(
            dataset_id=snapshot.dataset_id,
            source=snapshot.source,
            complete_evidence_id=snapshot.snapshot_id,
        )
    )


def completed_snapshots(
    snapshots: Iterable[ProviderSnapshot],
    lifecycle: PartitionLifecycleReader,
    *,
    completed_before: datetime | None = None,
) -> tuple[ProviderSnapshot, ...]:
    """Bind a batch with one completion read per dataset, without caching state."""
    candidates = tuple(snapshots)
    by_id = {snapshot.snapshot_id: snapshot for snapshot in candidates}
    completed = {
        checkpoint.complete_evidence_id
        for dataset_id in {snapshot.dataset_id for snapshot in candidates}
        for checkpoint in lifecycle.list_complete(dataset_id=dataset_id)
        if checkpoint.complete_evidence_id in by_id
        and is_completed_checkpoint(
            checkpoint, by_id[checkpoint.complete_evidence_id], completed_before
        )
    }
    return tuple(item for item in candidates if item.snapshot_id in completed)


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
