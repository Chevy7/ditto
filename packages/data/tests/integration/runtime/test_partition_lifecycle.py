"""Real SQLite revision precedence for unfinished ingestion requests."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from ditto_data.ingestion.partition_state import (
    PartitionCheckpoint,
    PartitionLifecycleStatus,
)
from ditto_data.ingestion.partition_state_store import SQLitePartitionLifecycleStore
from ditto_platform.foundation import SQLiteClient, SQLitePool


def _client(db_path: Path) -> tuple[SQLiteClient, SQLitePool]:
    pool = SQLitePool(str(db_path))
    return SQLiteClient(pool), pool


def _planned() -> PartitionCheckpoint:
    return PartitionCheckpoint(
        chunk_id="chunk:tushare:stock_daily:2026-06",
        dataset_id="stock_daily",
        source="tushare",
        request_start="2026-06-01",
        request_end="2026-06-30",
        status=PartitionLifecycleStatus.PLANNED,
        payload_id=None,
        complete_evidence_id=None,
        error_code=None,
        updated_at=datetime(2026, 7, 1, 8, 0, tzinfo=UTC),
    )


@pytest.mark.integration
def test_incomplete_uses_latest_event_not_clock_or_revision_name(
    tmp_path: Path,
) -> None:
    client, pool = _client(tmp_path / "runtime.sqlite")
    store = SQLitePartitionLifecycleStore(client)
    base = _planned()
    revision = replace(
        base,
        chunk_id=base.chunk_id + ":revision:retry",
        updated_at=base.updated_at - timedelta(days=1),
    )
    try:
        store.plan_partition(base)
        store.plan_partition(revision)
        assert store.list_incomplete(dataset_id="stock_daily", source="tushare") == (
            revision,
        )
        assert store.list_incomplete(source="fred") == ()
        # Event order wins over wall-clock and revision-name order.
        payload = store.advance_partition(
            base.chunk_id,
            PartitionLifecycleStatus.PAYLOAD_COMMITTED,
            occurred_at=base.updated_at - timedelta(days=2),
            evidence_id="payload:old",
        )
        assert store.get_latest_checkpoint(base.chunk_id) == payload
        assert store.list_incomplete() == (payload,)
        store.advance_partition(
            base.chunk_id,
            PartitionLifecycleStatus.COMPLETE,
            occurred_at=base.updated_at - timedelta(days=2),
            evidence_id="snapshot:old",
        )
        assert store.list_incomplete() == ()
    finally:
        pool.close()


@pytest.mark.integration
def test_scoped_incomplete_keeps_revision_precedence_across_dates(
    tmp_path: Path,
) -> None:
    client, pool = _client(tmp_path / "runtime.sqlite")
    store = SQLitePartitionLifecycleStore(client)
    base = _planned()
    revision = replace(
        base,
        chunk_id=base.chunk_id + ":revision:july",
        request_start="2026-07-01",
        request_end="2026-07-03",
    )
    legacy = replace(
        base,
        chunk_id="chunk:tushare:stock_daily:legacy",
        request_start="20260601",
        request_end="20260630",
    )
    try:
        store.plan_partition(base)
        store.plan_partition(legacy)
        keys = (("stock_daily", "tushare"), ("stock_daily", "tushare"))
        june = ("2026-06-30",)
        july = ("2026-07-02",)
        assert store.list_incomplete(scoped_keys=keys, trade_dates=june) == (base,)

        # The latest revision is entirely outside the first requested window.
        store.plan_partition(revision)
        assert store.list_incomplete(scoped_keys=keys, trade_dates=june) == ()
        assert store.list_incomplete(scoped_keys=keys, trade_dates=june + july) == (
            revision,
        )
        assert (
            store.list_incomplete(
                scoped_keys=keys, trade_dates=("2026-06-30", "2026-07-04")
            )
            == ()
        )
        assert store.list_incomplete(scoped_keys=keys, trade_dates=("20260602",)) == (
            legacy,
        )

        for stage, evidence in (
            (PartitionLifecycleStatus.PAYLOAD_COMMITTED, "payload:july"),
            (PartitionLifecycleStatus.COMPLETE, "snapshot:july"),
        ):
            store.advance_partition(
                revision.chunk_id,
                stage,
                occurred_at=revision.updated_at,
                evidence_id=evidence,
            )
        assert store.list_incomplete(scoped_keys=keys, trade_dates=june + july) == ()
        # A later durable event reopens the same chain through the original chunk.
        retry = store.advance_partition(
            base.chunk_id,
            PartitionLifecycleStatus.PAYLOAD_COMMITTED,
            occurred_at=base.updated_at - timedelta(minutes=1),
            evidence_id="payload:june",
        )
        assert store.list_incomplete(scoped_keys=keys, trade_dates=june + july) == (
            retry,
        )
        assert len(store.list_events(revision.chunk_id)) == 3
        (receipt,) = store.list_complete_for_snapshots(("snapshot:july",))
        assert receipt.chunk_id == revision.chunk_id
    finally:
        pool.close()
