"""Retained window evidence must contain rows for the requested session."""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import polars as pl
import pytest
from ditto_application.processes.ingestion.eod_readiness import EodReadinessVerifier
from ditto_data.catalog.contracts import DataAssetRef
from ditto_data.catalog.provider_payload import FilesystemProviderPayloadStore
from ditto_data.catalog.snapshot_reader import SnapshotReadService
from ditto_data.catalog.source_snapshot import ProviderSnapshot, ProviderSnapshotDraft
from ditto_data.catalog.source_snapshot_store import SQLiteProviderSnapshotStore
from ditto_data.ingestion.partition_state import (
    PartitionCheckpoint,
    PartitionLifecycleStatus,
)
from ditto_data.ingestion.partition_state_store import SQLitePartitionLifecycleStore
from ditto_platform.foundation import SQLiteClient, SQLitePool


@pytest.mark.pit
@pytest.mark.parametrize(
    ("row_day", "source", "dq", "complete", "retained", "delay", "reason"),
    [
        ("2026-11-19", "tushare", True, True, True, 0, "TARGET_ROWS_MISSING"),
        ("invalid", "tushare", True, True, True, 0, "TARGET_ROWS_MISSING"),
        ("2026-11-20", "akshare", True, True, True, 0, "SOURCE_MISMATCH"),
        ("2026-11-20", "tushare", False, True, True, 0, "DQ_EVIDENCE_MISSING"),
        ("2026-11-20", "tushare", True, False, True, 0, "COMPLETE_MISSING"),
        ("2026-11-20", "tushare", True, True, False, 0, "PAYLOAD_UNAVAILABLE"),
        ("2026-11-20", "tushare", True, True, True, 1, "AFTER_CUTOFF"),
        ("2026-11-20", "tushare", True, True, True, -1, None),
    ],
)
def test_wide_request_only_attests_actual_target_rows(
    tmp_path, row_day, source, dq, complete, retained, delay, reason
):
    cutoff = datetime(2026, 11, 20, 22, 45, tzinfo=ZoneInfo("Asia/Shanghai"))
    observed = cutoff + timedelta(seconds=delay)
    dataset = "stock_daily"
    pool = SQLitePool(str(tmp_path / "metadata.sqlite"))
    client = SQLiteClient(pool)
    snapshots = SQLiteProviderSnapshotStore(client, now=lambda: observed)
    lifecycle = SQLitePartitionLifecycleStore(client)
    payloads = FilesystemProviderPayloadStore(tmp_path)
    payload = payloads.retain_payload(
        dataset_id=dataset,
        source=source,
        payload=pl.DataFrame({"trade_date": [row_day], "close": [50.0]}),
    )
    snapshot = ProviderSnapshot.create(
        ProviderSnapshotDraft(
            dataset_id=dataset,
            source=source,
            request_start="2026-11-18",
            request_end="2026-11-21",
            schema_version="v1",
            checksum=payload.checksum,
            canonical_asset=DataAssetRef(dataset, "market"),
            request_parameters_hash="recorded",
            response_metadata=(
                (("canonical_checksum", "canonical"), ("canonical_row_count", "1"))
                if dq
                else ()
            ),
            row_count=1,
            payload_uri=payload.uri if retained else None,
            payload_retained=retained,
            created_at=observed,
            schema_fingerprint=payload.schema_fingerprint,
        )
    )
    snapshots.append_snapshot(snapshot)
    lifecycle.plan_partition(
        PartitionCheckpoint(
            "recorded",
            dataset,
            source,
            snapshot.request_start,
            snapshot.request_end,
            PartitionLifecycleStatus.PLANNED,
            None,
            None,
            None,
            observed,
        )
    )
    lifecycle.advance_partition(
        "recorded",
        PartitionLifecycleStatus.PAYLOAD_COMMITTED,
        occurred_at=observed,
        evidence_id=f"payload:{snapshot.checksum}:recorded:{snapshot.snapshot_id}",
    )
    if complete:
        lifecycle.advance_partition(
            "recorded",
            PartitionLifecycleStatus.COMPLETE,
            occurred_at=observed,
            evidence_id=snapshot.snapshot_id,
        )
    pool.close_all()
    reopened = SQLitePool(str(tmp_path / "metadata.sqlite"))
    try:
        client = SQLiteClient(reopened)
        snapshots = SQLiteProviderSnapshotStore(client)
        lifecycle = SQLitePartitionLifecycleStore(client)
        report = EodReadinessVerifier(
            snapshots,
            lifecycle,
            SnapshotReadService(snapshots, payloads, lifecycle),
            calendar=lambda day: "open",
            now=lambda: cutoff,
        ).verify(datasets=(dataset,), trade_date=cutoff.date(), retry=False)
        (item,) = report.datasets
        assert item.reason == reason
        assert report.missing == (() if reason is None else (dataset,))
        if reason is None:
            assert (item.valid_rows, item.snapshot_id, item.completed_at) == (
                1,
                snapshot.snapshot_id,
                observed,
            )
    finally:
        reopened.close_all()
