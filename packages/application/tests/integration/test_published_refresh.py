"""固定交易日历与真实来源证据验证发布后刷新及截止归属。"""

from datetime import date, datetime
from pathlib import Path
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import orjson
import polars as pl
import pytest
from ditto_application.exceptions import AppProcessError
from ditto_application.processes.ingestion import published_refresh
from ditto_application.processes.ingestion.published_refresh import (
    PublishedRefreshProcess,
)
from ditto_application.queries.provider_snapshot import ProviderSnapshotQuery
from ditto_data.catalog.contracts import DataAssetRef
from ditto_data.catalog.provider_payload import FilesystemProviderPayloadStore
from ditto_data.catalog.snapshot_reader import SnapshotReadService
from ditto_data.catalog.source_snapshot import (
    MARGIN_VERIFIED_MARKET_ROWS,
    ProviderSnapshot,
    ProviderSnapshotDraft,
    request_parameters_hash,
)
from ditto_data.catalog.source_snapshot_store import SQLiteProviderSnapshotStore
from ditto_data.ingestion.partition_state import (
    PartitionCheckpoint,
    PartitionLifecycleStatus,
)
from ditto_data.ingestion.partition_state_store import SQLitePartitionLifecycleStore
from ditto_data.ingestion.published_refresh_evidence import (
    PublishedRefreshEvidenceStore,
)
from ditto_platform.foundation import SQLiteClient, SQLitePool
from time_machine import TimeMachineFixture

SHANGHAI = ZoneInfo("Asia/Shanghai")


@pytest.mark.pit
def test_first_margin_fetch_uses_original_session_and_retains_partial_result(
    tmp_path: Path, time_machine: TimeMachineFixture
) -> None:
    calendar = MagicMock()
    calendar.calendar_status.return_value = "open"
    calendar.previous_session_or_gap.return_value = (date(2026, 11, 27), True)
    coordinator = MagicMock()
    coordinator.ingest_date.return_value.status = "failed"
    coordinator.ingest_date.return_value.error = "MARGIN_COVERAGE_PENDING"
    snapshots = MagicMock()
    snapshots.list_snapshots.return_value = []
    process = PublishedRefreshProcess(
        coordinator=coordinator,
        calendar=calendar,
        snapshots=snapshots,
        lifecycle=MagicMock(),
        audit=MagicMock(),
        fred_series=(),
        evidence=PublishedRefreshEvidenceStore(tmp_path),
    )
    time_machine.move_to("2026-11-30T09:15:00+08:00", tick=False)
    assert (
        process.margin(
            scheduled_day="2026-11-30", first_fetch_on=date(2026, 11, 30), finalize=True
        )["status"]
        == "not_due"
    )
    coordinator.ingest_date.assert_not_called()
    time_machine.move_to("2026-11-30T09:50:00+08:00", tick=False)
    first = process.margin(
        scheduled_day="2026-11-30", first_fetch_on=date(2026, 11, 30), finalize=False
    )
    assert first["status"] == "incomplete_market"
    assert first["trade_date"] == "2026-11-27"
    assert (
        process.margin(
            scheduled_day="2026-11-30",
            first_fetch_on=date(2026, 11, 30),
            finalize=False,
        )
        == first
    )
    coordinator.ingest_date.assert_called_once_with(
        "margin_trading", "2026-11-27", force=True
    )

    time_machine.move_to("2026-11-30T21:55:00+08:00", tick=False)
    assert (
        process.margin(
            scheduled_day="2026-11-30",
            first_fetch_on=date(2026, 11, 30),
            finalize=False,
        )["attempted"]
        is True
    )
    assert coordinator.ingest_date.call_count == 2


@pytest.mark.parametrize(
    ("target", "session"), [("2026-11-06", "2026-11-09"), ("2024-09-30", "2024-10-08")]
)
@pytest.mark.parametrize("late", [False, True])
@pytest.mark.parametrize("cutover", [False, True])
@pytest.mark.pit
def test_completed_source_is_on_time_only_before_deadline(
    tmp_path: Path,
    target: str,
    session: str,
    late: bool,
    cutover: bool,
    time_machine: TimeMachineFixture,
) -> None:
    observed_time = (
        ("T09:55:00" if late else "T09:44:00")
        if cutover
        else ("T09:16:00" if late else "T08:40:00")
    )
    observed = datetime.fromisoformat(session + observed_time).replace(tzinfo=SHANGHAI)
    client = SQLiteClient(SQLitePool(str(tmp_path / "metadata.sqlite")))
    snapshots = SQLiteProviderSnapshotStore(client, now=lambda: observed)
    lifecycle = SQLitePartitionLifecycleStore(client)
    payloads = FilesystemProviderPayloadStore(tmp_path)
    payload = payloads.retain_payload(
        dataset_id="margin_trading",
        source="tushare",
        payload=pl.DataFrame(
            {
                "source_ticker": ["600000.SH", "000001.SZ"],
                "trade_date": [date.fromisoformat(target)] * 2,
                "margin_buy_balance": [100.0, 200.0],
            }
        ),
    )
    snapshot = ProviderSnapshot.create(
        ProviderSnapshotDraft(
            dataset_id="margin_trading",
            source="tushare",
            schema_version="v1",
            request_parameters_hash=request_parameters_hash(
                "margin_trading", "tushare", target, target, None
            ),
            checksum=payload.checksum,
            row_count=2,
            request_start=target,
            request_end=target,
            response_metadata=(
                (MARGIN_VERIFIED_MARKET_ROWS, f"{target}:2"),
                ("canonical_checksum", "stored"),
                ("canonical_row_count", "2"),
            ),
            canonical_asset=DataAssetRef("margin_trading", "capital"),
            payload_uri=payload.uri,
            payload_retained=True,
            created_at=observed,
            schema_fingerprint=payload.schema_fingerprint,
        )
    )
    snapshots.append_snapshot(snapshot)
    lifecycle.plan_partition(
        PartitionCheckpoint(
            chunk_id=snapshot.snapshot_id,
            dataset_id="margin_trading",
            source="tushare",
            request_start=target,
            request_end=target,
            status=PartitionLifecycleStatus.PLANNED,
            payload_id=None,
            complete_evidence_id=None,
            error_code=None,
            updated_at=observed,
        )
    )
    lifecycle.advance_partition(
        snapshot.snapshot_id,
        PartitionLifecycleStatus.PAYLOAD_COMMITTED,
        occurred_at=observed,
        evidence_id=f"payload:{snapshot.checksum}:recorded:{snapshot.snapshot_id}",
    )
    lifecycle.advance_partition(
        snapshot.snapshot_id,
        PartitionLifecycleStatus.COMPLETE,
        occurred_at=observed,
        evidence_id=snapshot.snapshot_id,
    )
    calendar = MagicMock()
    calendar.calendar_status.return_value = "open"
    calendar.previous_session_or_gap.return_value = (date.fromisoformat(target), True)
    coordinator = MagicMock()
    time_machine.move_to(observed, tick=False)
    process = PublishedRefreshProcess(
        coordinator=coordinator,
        calendar=calendar,
        snapshots=snapshots,
        lifecycle=lifecycle,
        audit=ProviderSnapshotQuery(
            SnapshotReadService(snapshots, payloads, lifecycle), MagicMock()
        ),
        fred_series=(),
        evidence=PublishedRefreshEvidenceStore(tmp_path / "evidence"),
    )
    if cutover:
        time_machine.move_to(session + "T09:50:00+08:00", tick=False)
        coordinator.ingest_date.return_value.status = "success"
        first = process.margin(
            scheduled_day=session,
            finalize=False,
            first_fetch_on=date.fromisoformat(session),
        )
        assert first["status"] == ("pending_publication" if late else "complete")
        assert first["attempted"] is late
        time_machine.move_to(session + "T21:55:00+08:00", tick=False)
        evening = process.margin(
            scheduled_day=session,
            finalize=False,
            first_fetch_on=date.fromisoformat(session),
        )
        assert evening["status"] == "complete"
        assert evening["attempted"] is False
        assert (
            PublishedRefreshEvidenceStore(tmp_path / "evidence").read_margin(
                date.fromisoformat(session), "first_fetch"
            )
            == first
        )
        return
    if late:
        with pytest.raises(AppProcessError, match="not ready by"):
            process.margin(scheduled_day=session, finalize=True)
    else:
        assert process.margin(scheduled_day=session, finalize=False)["ready"] is True
    coordinator.ingest_date.assert_not_called()
    report = orjson.loads(
        next((tmp_path / "evidence" / "margin").glob("*.json")).read_bytes()
    )
    assert report["trade_date"] == target
    assert report["on_time"] is not late
    assert report["latest_ready"] is True
    assert report["latest_status"] == ("late_complete" if late else "complete")
    assert report["latest"]["rows"] == 2
    assert (report["morning"] is None) is late
    if not late:
        lifecycle.plan_partition(
            PartitionCheckpoint(
                chunk_id="new-revision",
                dataset_id="margin_trading",
                source="tushare",
                request_start=target,
                request_end=target,
                status=PartitionLifecycleStatus.PLANNED,
                payload_id=None,
                complete_evidence_id=None,
                error_code=None,
                updated_at=observed,
            )
        )
        assert process.margin(scheduled_day=session, finalize=False)["ready"] is True
    client.conn.close()


def test_pending_refresh_is_one_attempt_and_final_never_fetches(
    tmp_path: Path,
    time_machine: TimeMachineFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calendar = MagicMock()
    calendar.calendar_status.return_value = "open"
    calendar.previous_session_or_gap.return_value = (date(2026, 11, 6), True)
    snapshots = MagicMock()
    snapshots.list_snapshots.return_value = ()
    lifecycle = MagicMock()
    lifecycle.list_complete.return_value = ()
    coordinator = MagicMock()
    coordinator.ingest_date.return_value.status = "failed"
    coordinator.ingest_date.return_value.error = "recorded fetch failure"
    time_machine.move_to(datetime(2026, 11, 9, 8, 35, tzinfo=SHANGHAI), tick=False)
    process = PublishedRefreshProcess(
        coordinator=coordinator,
        calendar=calendar,
        snapshots=snapshots,
        lifecycle=lifecycle,
        audit=MagicMock(),
        fred_series=(),
        evidence=PublishedRefreshEvidenceStore(tmp_path),
    )
    report = process.margin(scheduled_day="2026-11-09", finalize=False)
    assert report["attempted"] is True
    assert report["ready"] is False
    coordinator.ingest_date.assert_called_once_with(
        "margin_trading", "2026-11-06", force=True
    )
    time_machine.move_to("2026-11-09T09:14:59+08:00", tick=False)

    def wait_for_deadline(seconds: float) -> None:
        assert seconds == 1.0
        receipts = [
            orjson.loads(path.read_bytes())
            for path in (tmp_path / "margin").glob("*.json")
        ]
        (early,) = [item for item in receipts if item["status"] == "waiting_for_cutoff"]
        assert early["recorded_at"] == "2026-11-09T09:14:59+08:00"
        assert early["trade_date"] == "2026-11-06"
        assert early["final"] is False
        time_machine.move_to("2026-11-09T09:15:00+08:00", tick=False)

    monkeypatch.setattr(published_refresh, "sleep", wait_for_deadline)
    with pytest.raises(AppProcessError, match="not ready by"):
        process.margin(scheduled_day="2026-11-09", finalize=True)
    assert coordinator.ingest_date.call_count == 1
    receipts = [
        orjson.loads(path.read_bytes()) for path in (tmp_path / "margin").glob("*.json")
    ]
    assert len(receipts) == 3
    (final,) = [item for item in receipts if item["final"]]
    assert final["recorded_at"] == "2026-11-09T09:15:00+08:00"
    assert final["status"] == "pending_or_late"
    calendar.calendar_status.return_value = "closed"
    assert (
        process.margin(scheduled_day="2026-11-09", finalize=False)["status"]
        == "not_trading_day"
    )
    assert coordinator.ingest_date.call_count == 1


def test_evening_tick_attempts_after_morning_deadline(
    tmp_path: Path,
    time_machine: TimeMachineFixture,
) -> None:
    """票 local-020：晨窗失败后晚间拍（21:55）对上一交易日再补取一次."""
    calendar = MagicMock()
    calendar.calendar_status.return_value = "open"
    calendar.previous_session_or_gap.return_value = (date(2026, 11, 12), True)
    snapshots = MagicMock()
    snapshots.list_snapshots.return_value = ()
    lifecycle = MagicMock()
    lifecycle.list_complete.return_value = ()
    coordinator = MagicMock()
    coordinator.ingest_date.return_value.status = "failed"
    coordinator.ingest_date.return_value.error = "still unpublished"
    evidence = PublishedRefreshEvidenceStore(tmp_path)
    process = PublishedRefreshProcess(
        coordinator=coordinator,
        calendar=calendar,
        snapshots=snapshots,
        lifecycle=lifecycle,
        audit=MagicMock(),
        fred_series=(),
        evidence=evidence,
    )
    # 晨窗过后、晚间拍之前的间隙（午后）不发起请求——仅留证。
    time_machine.move_to(datetime(2026, 11, 13, 14, 0, tzinfo=SHANGHAI), tick=False)
    midday = process.margin(scheduled_day="2026-11-13", finalize=False)
    assert midday["attempted"] is False
    assert midday["phase"] == "outside"
    coordinator.ingest_date.assert_not_called()

    # 晚间拍窗口内：对上一交易日 force 补取一次。
    time_machine.move_to(datetime(2026, 11, 13, 21, 55, tzinfo=SHANGHAI), tick=False)
    evening = process.margin(scheduled_day="2026-11-13", finalize=False)
    assert evening["attempted"] is True
    assert evening["phase"] == "evening"
    coordinator.ingest_date.assert_called_once_with(
        "margin_trading", "2026-11-12", force=True
    )

    # 晚间拍不发 finalize：09:15 截止语义留给晨窗，且窗口外不请求。
    time_machine.move_to(datetime(2026, 11, 13, 23, 5, tzinfo=SHANGHAI), tick=False)
    late = process.margin(scheduled_day="2026-11-13", finalize=False)
    assert late["attempted"] is False
    assert late["phase"] == "outside"
    assert coordinator.ingest_date.call_count == 1
    # 三次观察全部落档，晨/晚相位可区分。
    records = sorted(
        (tmp_path / "margin").glob("*.json"), key=lambda p: p.stat().st_mtime
    )
    assert len(records) == 3
