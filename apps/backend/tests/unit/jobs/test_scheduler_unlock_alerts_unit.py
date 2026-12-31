"""B13: replay holding unlock reminders across scheduler restarts."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from unittest.mock import DEFAULT, patch

import polars as pl
import pytest
from ditto_application.processes.alerts import (
    AlertDispatchOutcome,
    AlertManagerTransport,
    SchedulerAlertEvaluators,
    TieredAlertService,
    evaluate_upcoming_corporate_events_3d,
)
from ditto_apps.jobs.scheduler import EmbeddedWaveScheduler, SchedulerOptions
from ditto_data.catalog.lake_catalog_store import (
    AlertDispatchLogInput,
    LakeCatalogStore,
)
from ditto_data.ingestion.wave_catchup import SHANGHAI_TZ, WaveCatchupProbe
from ditto_data.lake.cache import LakeHotCache
from ditto_data.lake.corporate_events import enrich_event_lifecycle_columns
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.reference.store import ReferenceStore
from ditto_execution.storage.sqlite.account_journal import SqliteAccountEventJournal
from ditto_kernel.identity import InstrumentId
from ditto_kernel.reference import InstrumentMasterRow
from ditto_platform.services.notification import AlertManager
from ditto_portfolio.account_ledger import (
    AccountDefinition,
    AccountEventDraft,
    AccountEventSource,
    AccountEventType,
    AccountKind,
    create_account_event,
)


class _Inbox:
    channel_name = "macos"

    def __init__(self) -> None:
        self.messages: list[str] = []

    def send(self, rendered_content: str) -> bool:
        self.messages.append(rendered_content)
        return True


@pytest.fixture
def unlock_root(tmp_path: Path) -> Path:
    reference = ReferenceStore(tmp_path)
    reference.upsert_trading_calendar(
        "SSE", [(date(2026, 6, d), d not in (13, 14)) for d in range(10, 19)]
    )
    reference.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=1001,
                vendor_code="603501.SH",
                ticker="603501",
                name="测试持仓",
                asset_class="stock",
                exchange="SSE",
                board="MAIN",
                is_active=True,
            )
        ]
    )
    opened = datetime(2026, 6, 10, 9, 0, tzinfo=SHANGHAI_TZ)
    with SqliteAccountEventJournal(str(tmp_path / "manual.sqlite")) as journal:
        account = journal.create_account(
            AccountDefinition(
                account_id="manual",
                kind=AccountKind.MANUAL,
                name="测试账户",
                opened_at=opened,
            )
        )
        journal.append(
            create_account_event(
                account=account,
                draft=AccountEventDraft(
                    event_id="opening",
                    event_type=AccountEventType.OPENING_POSITION,
                    trade_date="2026-06-10",
                    settlement_date="2026-06-10",
                    recorded_at=opened,
                    idempotency_key="opening",
                    actor="user",
                    source=AccountEventSource.MANUAL_ENTRY,
                    instrument_id=InstrumentId(1001),
                    ticker="603501.SH",
                    quantity=Decimal("100"),
                    price=Decimal("10"),
                    gross_amount=Decimal("1000"),
                ),
            )
        )

    # Friday's cancellation and a different unlock first become visible on Monday.
    dataset = "corp_share_unlock_events"
    rows = pl.DataFrame(
        {
            "instrument_id": [1001] * 3,
            "unlock_date": [date(2026, 6, d) for d in (16, 16, 17)],
            "ann_date": [date(2026, 6, d) for d in (11, 12, 12)],
            "holder_name": ["甲"] * 3,
            "share_type": ["首发"] * 3,
            "unlock_shares": [500.0, 0.0, 300.0],
            "unlock_share_ratio": [0.05, 0.0, 0.03],
            "is_cancelled": [False, True, False],
        }
    )
    writer = LakePartitionWriter(
        lake_root=tmp_path / "lake", catalog_store=LakeCatalogStore(tmp_path)
    )
    writer.write_partition(
        dataset,
        enrich_event_lifecycle_columns(dataset, rows, reference_store=reference),
    )
    return tmp_path


async def _reopen_and_check(
    day: int, transport: AlertManagerTransport, catalog: LakeCatalogStore
) -> tuple[AlertDispatchOutcome, ...]:
    root = catalog.state_root
    reference = ReferenceStore(root)
    query = LakeQueryService(
        cache=LakeHotCache(
            reader=LakePartitionReader(lake_root=root / "lake"), catalog_store=catalog
        ),
        reference_store=reference,
    )
    with SqliteAccountEventJournal(str(root / "manual.sqlite")) as journal:
        scheduler = EmbeddedWaveScheduler(
            state_root=root,
            catchup_probe=WaveCatchupProbe(reference, catalog),
            clock=lambda: datetime(2026, 6, day, 8, 55, tzinfo=SHANGHAI_TZ),
            options=SchedulerOptions(
                auto_catchup=False,
                run_in_subprocess=False,
                alert_service=TieredAlertService(
                    catalog_store=catalog, transport=transport
                ),
                alert_evaluators=SchedulerAlertEvaluators(
                    corporate_events_3d=lambda d: evaluate_upcoming_corporate_events_3d(
                        reference_store=reference,
                        lake_query=query,
                        account_journal=journal,
                        trade_date=d,
                    )
                ),
            ),
        )
        return await scheduler.run_upcoming_corporate_events_check()


@pytest.mark.asyncio
@pytest.mark.pit
async def test_unlock_replay_after_restart_respects_withdrawal(
    unlock_root: Path,
) -> None:
    inbox = _Inbox()
    transport = AlertManagerTransport(AlertManager([inbox]))

    for day, subject in (
        (12, "603501.SH:share_unlock:2026-06-16"),
        (15, "603501.SH:share_unlock:2026-06-17"),
    ):
        [sent] = await _reopen_and_check(day, transport, LakeCatalogStore(unlock_root))
        assert sent.dispatched
        assert sent.subject_key == subject
        [replay] = await _reopen_and_check(
            day, transport, LakeCatalogStore(unlock_root)
        )
        assert replay.subject_key == subject
        assert not replay.dispatched
        assert replay.suppressed_reason == "deduped_daily"

    first, second = inbox.messages
    assert "限售解禁" in first
    assert "2026-06-16" in first
    assert "5.00%" in first
    assert "限售解禁" in second
    assert "2026-06-17" in second
    assert "3.00%" in second


@pytest.mark.asyncio
async def test_unlock_interrupted_receipt_retries_only_the_write(
    unlock_root: Path,
) -> None:
    inbox = _Inbox()
    transport = AlertManagerTransport(AlertManager([inbox]))
    catalog = LakeCatalogStore(unlock_root)
    with patch.object(
        catalog,
        "record_alert_dispatch",
        wraps=catalog.record_alert_dispatch,
        side_effect=[InterruptedError("before commit"), DEFAULT],
    ):
        [first] = await _reopen_and_check(12, transport, catalog)
    assert first.dispatched
    reopened = LakeCatalogStore(unlock_root)
    [replay] = await _reopen_and_check(12, transport, reopened)
    assert replay.suppressed_reason == "deduped_daily"
    assert len(inbox.messages) == 1
    [receipt] = reopened.list_alert_dispatch_log()
    assert receipt.subject_key == first.subject_key
    assert receipt.status == "sent"


@pytest.mark.asyncio
async def test_unlock_disabled_receipt_is_not_duplicated_after_commit(
    unlock_root: Path,
) -> None:
    catalog = LakeCatalogStore(unlock_root)
    commit = catalog.record_alert_dispatch

    def interrupted(entry: AlertDispatchLogInput) -> None:
        commit(entry)
        raise InterruptedError("after disabled receipt")

    with (
        patch.object(catalog, "record_alert_dispatch", side_effect=interrupted),
        pytest.raises(InterruptedError, match="after disabled receipt"),
    ):
        await _reopen_and_check(12, AlertManagerTransport(AlertManager([])), catalog)
    [receipt] = catalog.list_alert_dispatch_log()
    assert receipt.status == "disabled"


@pytest.mark.asyncio
async def test_unlock_retries_before_send_but_not_after_receipt_commit(
    unlock_root: Path,
) -> None:
    inbox = _Inbox()
    transport = AlertManagerTransport(AlertManager([inbox]))

    with (
        patch.object(
            transport, "send_direct", side_effect=InterruptedError("before send")
        ),
        pytest.raises(InterruptedError, match="before send"),
    ):
        await _reopen_and_check(12, transport, LakeCatalogStore(unlock_root))
    assert not inbox.messages
    catalog = LakeCatalogStore(unlock_root)
    assert not catalog.list_alert_dispatch_log()

    # The retry delivers the message and commits its receipt but loses the response.
    commit = catalog.record_alert_dispatch

    def interrupt_after_commit(entry: AlertDispatchLogInput) -> None:
        commit(entry)
        raise InterruptedError("after commit")

    with (
        patch.object(
            catalog, "record_alert_dispatch", side_effect=interrupt_after_commit
        ),
        pytest.raises(InterruptedError, match="after commit"),
    ):
        await _reopen_and_check(12, transport, catalog)

    [message] = inbox.messages
    assert "限售解禁" in message
    assert "2026-06-16" in message
    [receipt] = LakeCatalogStore(unlock_root).list_alert_dispatch_log()
    assert receipt.status == "sent"
    assert receipt.subject_key == "603501.SH:share_unlock:2026-06-16"
    assert receipt.trade_date == "2026-06-12"
    [retry] = await _reopen_and_check(12, transport, LakeCatalogStore(unlock_root))
    assert retry.subject_key == receipt.subject_key
    assert not retry.dispatched
    assert retry.suppressed_reason == "deduped_daily"
    assert inbox.messages == [message]
    assert LakeCatalogStore(unlock_root).list_alert_dispatch_log() == [receipt]
