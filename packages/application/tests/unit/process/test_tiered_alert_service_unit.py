"""Tests for Q11 TieredAlertService, evaluators, and backup DI wiring."""

from __future__ import annotations

import sqlite3
import subprocess
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from threading import Event
from typing import NamedTuple
from unittest.mock import DEFAULT, patch

import ditto_platform.services.notification.channels.email as email_module
import polars as pl
import pytest
from ditto_application.exceptions import AppProcessError
from ditto_application.processes.alerts import (
    ALERT_RULE_CATALOG,
    AlertDispatchOutcome,
    AlertManagerTransport,
    AlertPreferenceUpdateItem,
    IntradayStopBreachCandidate,
    PreopenAuctionAnomaly,
    TieredAlertService,
    UpcomingCorporateEvent,
    WatchlistBreakoutCandidate,
    Wave2SignalSummary,
    evaluate_upcoming_corporate_events_3d,
)
from ditto_application.providers.lake import AppLakeProvider
from ditto_application.providers.process import AppProcessProvider
from ditto_data.catalog.lake_catalog_store import (
    AlertDispatchLogInput,
    AlertDispatchLogRow,
    LakeCatalogStore,
)
from ditto_data.config import DataStoreSettings
from ditto_data.lake.cache import LakeHotCache
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.reference.store import ReferenceStore
from ditto_execution.storage.sqlite.account_journal import SqliteAccountEventJournal
from ditto_execution.storage.sqlite.schema import EXECUTION_DDL
from ditto_kernel import InstrumentId
from ditto_kernel.reference import InstrumentMasterRow
from ditto_platform.foundation.storage.sqlite_client import SQLiteClient
from ditto_platform.foundation.storage.workstation_backup import (
    WorkstationBackupSpaceError,
)
from ditto_platform.services.notification import (
    AlertManager,
    EmailSender,
    MacOSNotificationSender,
    NotificationSettings,
)
from ditto_portfolio.account_ledger import (
    AccountDefinition,
    AccountEventDraft,
    AccountEventSource,
    AccountEventType,
    AccountKind,
    FlowPosition,
    create_account_event,
)


def _make_service(
    tmp_path: Path,
    *,
    clock_box: list[datetime] | None = None,
    email_to: str = "ops@example.test",
    macos_enabled: bool = True,
) -> tuple[TieredAlertService, LakeCatalogStore, list[list[str]], list[dict[str, str]]]:
    store = LakeCatalogStore(tmp_path / "state")
    macos_calls: list[list[str]] = []
    email_calls: list[dict[str, str]] = []

    settings = NotificationSettings(
        macos_notification_enabled=macos_enabled,
        email_smtp_host="smtp.invalid",
        email_smtp_port=2525,
        email_from="ditto@example.test",
        email_to=email_to,
    )
    senders = []
    if macos_enabled:
        senders.append(
            MacOSNotificationSender(
                settings,
                platform_name="darwin",
                runner=lambda args: (
                    macos_calls.append(list(args))
                    or subprocess.CompletedProcess(args, 0, "", "")
                ),
            )
        )
    if email_to:
        senders.append(EmailSender(settings))

    manager = AlertManager(senders)
    transport = AlertManagerTransport(manager)
    clock_fn = (
        (lambda: clock_box[0])
        if clock_box is not None
        else (lambda: datetime(2026, 6, 12, 10, 0, tzinfo=UTC))
    )
    service = TieredAlertService(
        catalog_store=store,
        transport=transport,
        clock=clock_fn,
    )
    return service, store, macos_calls, email_calls


def _dual_channel_unlock(service: TieredAlertService) -> UpcomingCorporateEvent:
    service.update_preferences(
        [
            AlertPreferenceUpdateItem(
                rule_key="decision_upcoming_corporate_events_3d",
                enabled=True,
                macos_enabled=True,
                email_enabled=True,
                cooldown_minutes=0,
            )
        ]
    )
    return UpcomingCorporateEvent(
        "600519.SH", "贵州茅台", "share_unlock", date(2026, 6, 16)
    )


def test_unlock_dedup_read_failure_does_not_strand_the_first_channel(
    tmp_path: Path,
) -> None:
    service, store, calls, _ = _make_service(tmp_path)
    event = _dual_channel_unlock(service)
    day = date(2026, 6, 12)
    with patch.object(
        store, "has_alert_dispatched_for_day", side_effect=[False, OSError("read")]
    ):
        with pytest.raises(OSError, match="read"):
            service.notify_upcoming_corporate_events_3d(day, [event])
    assert not calls
    with patch.object(email_module.smtplib, "SMTP"):
        (retry,) = service.notify_upcoming_corporate_events_3d(day, [event])
    assert len(calls) == 1
    assert set(retry.channel_results) == {"macos", "email"}


def test_unlock_read_failure_does_not_block_an_independent_holding(
    tmp_path: Path,
) -> None:
    service, store, calls, _ = _make_service(tmp_path)
    day = date(2026, 6, 12)
    unlock = date(2026, 6, 16)
    events = [
        UpcomingCorporateEvent("600519.SH", "贵州茅台", "share_unlock", unlock),
        UpcomingCorporateEvent("603501.SH", "韦尔股份", "share_unlock", unlock),
    ]
    with (
        patch.object(
            store,
            "has_alert_dispatched_for_day",
            wraps=store.has_alert_dispatched_for_day,
            side_effect=[sqlite3.OperationalError("read failed"), DEFAULT],
        ),
        pytest.raises(sqlite3.OperationalError, match="read failed"),
    ):
        service.notify_upcoming_corporate_events_3d(day, events)
    assert len(calls) == 1
    [receipt] = store.list_alert_dispatch_log()
    assert receipt.subject_key == "603501.SH:share_unlock:2026-06-16"
    reopened, _, repeated, _ = _make_service(tmp_path)
    first, second = reopened.notify_upcoming_corporate_events_3d(day, events)
    assert first.subject_key == "600519.SH:share_unlock:2026-06-16"
    assert first.dispatched
    assert second.suppressed_reason == "deduped_daily"
    assert len(repeated) == 1


def test_unlock_multiple_read_errors_are_reported_without_sending(
    tmp_path: Path,
) -> None:
    service, store, calls, _ = _make_service(tmp_path)
    day = date(2026, 6, 12)
    events = [
        UpcomingCorporateEvent("600519.SH", "贵州茅台", "share_unlock", day),
        UpcomingCorporateEvent("603501.SH", "韦尔股份", "share_unlock", day),
    ]
    errors = (sqlite3.OperationalError("read failed"), OSError("unavailable"))
    with (
        patch.object(store, "has_alert_dispatched_for_day", side_effect=errors),
        pytest.raises(ExceptionGroup, match="Corporate event") as raised,
    ):
        service.notify_upcoming_corporate_events_3d(day, events)
    assert raised.value.exceptions == errors
    assert not calls
    assert not store.list_alert_dispatch_log()


def test_unlock_inflight_receipt_only_blocks_its_own_event(tmp_path: Path) -> None:
    service, store, calls, _ = _make_service(tmp_path)
    day = date(2026, 6, 12)
    pending = UpcomingCorporateEvent("600519.SH", "贵州茅台", "share_unlock", day)
    other = UpcomingCorporateEvent("603501.SH", "韦尔股份", "share_unlock", day)
    writing, release = Event(), Event()
    commit = store.record_alert_dispatch

    def hold_first(entry: AlertDispatchLogInput) -> AlertDispatchLogRow:
        if entry.subject_key.startswith("600519.SH:"):
            writing.set()
            assert release.wait(timeout=5)
        return commit(entry)

    notify = service.notify_upcoming_corporate_events_3d
    with (
        patch.object(store, "record_alert_dispatch", side_effect=hold_first),
        ThreadPoolExecutor(max_workers=1) as pool,
    ):
        first = pool.submit(notify, day, [pending])
        try:
            assert writing.wait(timeout=5)
            duplicate, independent = notify(day, [pending, other])
            assert duplicate.suppressed_reason == "inflight_duplicate"
            assert independent.dispatched
        finally:
            release.set()
        assert first.result(timeout=5)[0].dispatched
    assert len(calls) == 2
    assert len(store.list_alert_dispatch_log()) == 2


def test_unlock_restart_before_email_does_not_repeat_recorded_desktop_notice(
    tmp_path: Path,
) -> None:
    service, _, calls, _ = _make_service(tmp_path)
    event = _dual_channel_unlock(service)
    day = date(2026, 6, 12)
    with patch.object(
        email_module.smtplib, "SMTP", side_effect=SystemExit("interrupted")
    ):
        with pytest.raises(SystemExit, match="interrupted"):
            service.notify_upcoming_corporate_events_3d(day, [event])
    assert len(calls) == 1
    reopened, _, repeated, _ = _make_service(tmp_path)
    with patch.object(email_module.smtplib, "SMTP") as smtp:
        (retry,) = reopened.notify_upcoming_corporate_events_3d(day, [event])
        smtp.return_value.__enter__.return_value.send_message.assert_called_once()
    assert not repeated
    assert set(retry.channel_results) == {"email"}


@pytest.mark.parametrize("failure", [OSError, sqlite3.OperationalError])
def test_unlock_log_failure_keeps_the_other_channel_independent(
    tmp_path: Path, failure: type[OSError | sqlite3.OperationalError]
) -> None:
    service, store, calls, _ = _make_service(tmp_path)
    event = _dual_channel_unlock(service)
    day = date(2026, 6, 12)
    with patch.object(email_module.smtplib, "SMTP") as smtp:
        with patch.object(
            store, "record_alert_dispatch", side_effect=[failure("write"), None]
        ):
            with pytest.raises(failure, match="write"):
                service.notify_upcoming_corporate_events_3d(day, [event])
        smtp.return_value.__enter__.return_value.send_message.assert_called_once()
    assert len(calls) == 1


def test_unlock_pending_smtp_receipt_survives_sqlite_interrupt_and_restart(
    tmp_path: Path,
) -> None:
    service, store, calls, _ = _make_service(tmp_path)
    event = _dual_channel_unlock(service)
    day = date(2026, 6, 12)
    with closing(sqlite3.connect(":memory:")) as connection:
        connection.set_progress_handler(lambda: 1, 1)
        with pytest.raises(sqlite3.OperationalError) as interrupted:
            connection.execute("SELECT 1")
    assert interrupted.value.sqlite_errorcode == sqlite3.SQLITE_INTERRUPT

    with patch.object(email_module.smtplib, "SMTP") as smtp:
        submit = smtp.return_value.__enter__.return_value.send_message
        submit.side_effect = TimeoutError("response lost after submission")
        with patch.object(
            store,
            "record_alert_dispatch",
            wraps=store.record_alert_dispatch,
            side_effect=[DEFAULT, interrupted.value, DEFAULT],
        ):
            (first,) = service.notify_upcoming_corporate_events_3d(day, [event])
        assert first.channel_results["email"].status == "pending_confirmation"
        assert not first.channel_results["email"].ok
        reopened, catalog, repeated, _ = _make_service(tmp_path)
        (retry,) = reopened.notify_upcoming_corporate_events_3d(day, [event])
        submit.assert_called_once()
    assert len(calls) == 1
    assert not repeated
    assert retry.suppressed_reason == "deduped_daily"
    assert [(row.channel, row.status) for row in catalog.list_alert_dispatch_log()] == [
        ("email", "pending_confirmation"),
        ("macos", "sent"),
    ]


def test_p0_ops_rules_default_to_dual_channel_with_cooldown_anti_storm(
    tmp_path: Path,
) -> None:
    clock = [datetime(2026, 6, 12, 9, 0, tzinfo=UTC)]
    service, _store, macos_calls, _ = _make_service(tmp_path, clock_box=clock)

    assert len(ALERT_RULE_CATALOG) == 14

    with patch.object(email_module.smtplib, "SMTP") as smtp:
        server = smtp.return_value.__enter__.return_value
        server.send_message.return_value = {}

        first = service.notify_wave_failure(
            wave="wave1",
            target_date="2026-06-12",
            detail="Tushare 503",
        )
        assert first.dispatched is True
        assert first.tier == "P0"
        assert first.channel_results["macos"].ok is True
        assert first.channel_results["email"].ok is True
        assert len(macos_calls) == 1
        assert server.send_message.call_count == 1

        # Repeat 15 minutes later (within 60m cooldown) -> suppressed!
        clock[0] = clock[0] + timedelta(minutes=15)
        suppressed = service.notify_wave_failure(
            wave="wave1",
            target_date="2026-06-12",
            detail="Tushare 503 again",
        )
        assert suppressed.dispatched is False
        assert suppressed.suppressed_reason == "cooldown_active"
        assert len(macos_calls) == 1
        assert server.send_message.call_count == 1

        # Different subject (wave2) IS NOT suppressed by wave1 cooldown.
        other_wave = service.notify_wave_failure(
            wave="wave2",
            target_date="2026-06-12",
            detail="Moneyflow missing",
        )
        assert other_wave.dispatched is True
        assert len(macos_calls) == 2
        assert server.send_message.call_count == 2

        # After 60 minutes from wave1's first dispatch -> fires again!
        clock[0] = datetime(2026, 6, 12, 10, 1, tzinfo=UTC)
        after_cooldown = service.notify_wave_failure(
            wave="wave1",
            target_date="2026-06-12",
            detail="Still failing",
        )
        assert after_cooldown.dispatched is True
        assert len(macos_calls) == 3
        assert server.send_message.call_count == 3


def test_p1_decision_rules_default_macos_only_and_honor_preference_overrides(
    tmp_path: Path,
) -> None:
    clock = [datetime(2026, 6, 12, 12, 20, tzinfo=UTC)]
    service, _store, macos_calls, _ = _make_service(tmp_path, clock_box=clock)

    with patch.object(email_module.smtplib, "SMTP") as smtp:
        server = smtp.return_value.__enter__.return_value
        server.send_message.return_value = {}

        # Default P1 Wave 2 summary -> macOS only, zero email!
        res = service.notify_wave2_signals_ready(
            Wave2SignalSummary(
                signal_date=date(2026, 6, 12),
                buy_count=3,
                sell_count=2,
                screened_count=1,
                strategy_count=2,
            )
        )
        assert res.dispatched is True
        assert res.tier == "P1"
        assert list(res.channel_results.keys()) == ["macos"]
        assert len(macos_calls) == 1
        assert server.send_message.call_count == 0
        # macOS body includes buy/sell/screened counts.
        assert "3" in macos_calls[0][4]
        assert "2" in macos_calls[0][4]
        assert "1" in macos_calls[0][4]

        # Enable email on Wave 2 summary and dispatch for next day -> dual push!
        service.update_preferences(
            [
                AlertPreferenceUpdateItem(
                    rule_key="decision_wave2_signals_ready",
                    enabled=True,
                    macos_enabled=True,
                    email_enabled=True,
                    cooldown_minutes=0,
                )
            ]
        )
        res_next = service.notify_wave2_signals_ready(
            Wave2SignalSummary(
                signal_date=date(2026, 6, 15),
                buy_count=1,
                sell_count=0,
                screened_count=0,
                strategy_count=1,
            )
        )
        assert res_next.dispatched is True
        assert set(res_next.channel_results.keys()) == {"macos", "email"}
        assert server.send_message.call_count == 1

        # Disabling a rule suppresses all channels.
        service.update_preferences(
            [
                AlertPreferenceUpdateItem(
                    rule_key="decision_watchlist_entry_breakout",
                    enabled=False,
                    macos_enabled=True,
                    email_enabled=False,
                    cooldown_minutes=0,
                )
            ]
        )
        suppressed = service.notify_watchlist_entry_breakout(
            date(2026, 6, 15),
            WatchlistBreakoutCandidate(
                ticker="600519.SH",
                name="贵州茅台",
                last_price=1610.0,
                entry_price=1600.0,
            ),
        )
        assert suppressed is not None
        assert suppressed.dispatched is False
        assert suppressed.suppressed_reason == "rule_disabled"

    # Unknown rule key fails closed with AppProcessError.
    with pytest.raises(AppProcessError):
        service.update_preferences(
            [
                AlertPreferenceUpdateItem(
                    rule_key="unknown_rule",
                    enabled=True,
                    macos_enabled=True,
                    email_enabled=False,
                    cooldown_minutes=0,
                )
            ]
        )


def test_intraday_alerts_mark_quotes_served_by_the_fallback(tmp_path: Path) -> None:
    service, _store, macos_calls, _ = _make_service(tmp_path)

    stop = service.notify_intraday_1r_stop_breach(
        date(2026, 12, 18),
        IntradayStopBreachCandidate(
            ticker="600519.SH",
            name="贵州茅台",
            last_price=1495.0,
            stop_price=1500.0,
            degraded_source="degraded_tencent_fallback",
            degraded_reason="circuit open",
        ),
    )
    breakout = service.notify_watchlist_entry_breakout(
        date(2026, 12, 18),
        WatchlistBreakoutCandidate(
            ticker="000001.SZ",
            name="平安银行",
            last_price=11.0,
            entry_price=10.8,
            degraded_source="degraded_tencent_fallback",
            degraded_reason="circuit open",
        ),
    )
    plain = service.notify_watchlist_entry_breakout(
        date(2026, 12, 18),
        WatchlistBreakoutCandidate(
            ticker="000002.SZ",
            name="万科A",
            last_price=11.0,
            entry_price=10.8,
        ),
    )
    preopen = service.notify_preopen_auction_anomalies(
        date(2026, 12, 18),
        (
            PreopenAuctionAnomaly(
                ticker="600519.SH",
                name="贵州茅台",
                is_one_word_limit=True,
                degraded_source="degraded_tencent_fallback",
                degraded_reason="circuit open",
            ),
        ),
    )

    assert stop is not None
    assert stop.dispatched is True
    assert breakout is not None
    assert breakout.dispatched is True
    assert plain is not None
    assert plain.dispatched is True
    assert preopen is not None
    assert preopen.dispatched is True
    assert len(macos_calls) == 4
    degraded_text = " ".join(macos_calls[0]) + " ".join(macos_calls[1])
    assert degraded_text.count("降级行情(腾讯兜底)") == 2
    assert degraded_text.count("价格来自腾讯 HTTP 兜底, 请复核 (circuit open)。") == 2
    assert "降级" not in " ".join(macos_calls[2])
    preopen_text = " ".join(macos_calls[3])
    assert "降级行情(腾讯兜底)" in preopen_text
    assert "价格来自腾讯 HTTP 兜底, 请复核 (circuit open)。" in preopen_text


def test_blind_intraday_check_raises_a_p0_alert_per_check_under_cooldown(
    tmp_path: Path,
) -> None:
    clock = [datetime(2026, 12, 18, 10, 0, tzinfo=UTC)]
    service, _store, macos_calls, _ = _make_service(tmp_path, clock_box=clock)

    def notify(check: str) -> AlertDispatchOutcome:
        return service.notify_intraday_quotes_unavailable(
            check=check,
            detail="eltdx circuit open; fallback timeout",
            target_date="2026-12-18",
        )

    with patch.object(email_module.smtplib, "SMTP") as smtp:
        server = smtp.return_value.__enter__.return_value
        server.send_message.return_value = {}

        first = notify("intraday_stop")
        # The 5-minute tick would otherwise repeat the same alert twelve times
        # an hour, while another blind check still gets its own alert.
        again = notify("intraday_stop")
        other = notify("watchlist_breakout")

        assert first.tier == "P0"
        assert first.dispatched is True
        assert again.dispatched is False
        assert again.suppressed_reason == "cooldown_active"
        assert other.dispatched is True
        assert server.send_message.call_count == 2

    assert any(
        "盘中行情不可用: intraday_stop (2026-12-18)" in " ".join(call)
        for call in macos_calls
    )


def test_intraday_1r_stop_breach_and_watchlist_dedup_once_per_symbol_per_trade_date(
    tmp_path: Path,
) -> None:
    service, _store, macos_calls, _ = _make_service(tmp_path)

    # Price above stop -> no breach, returns None
    no_breach = service.notify_intraday_1r_stop_breach(
        date(2026, 6, 12),
        IntradayStopBreachCandidate(
            ticker="600519.SH",
            name="贵州茅台",
            last_price=1550.0,
            stop_price=1500.0,
        ),
    )
    assert no_breach is None

    # First breach on 2026-06-12 -> fires
    first = service.notify_intraday_1r_stop_breach(
        date(2026, 6, 12),
        IntradayStopBreachCandidate(
            ticker="600519.SH",
            name="贵州茅台",
            last_price=1495.0,
            stop_price=1500.0,
        ),
    )
    assert first is not None
    assert first.dispatched is True
    assert len(macos_calls) == 1

    # Second tick same symbol same trade_date -> suppressed!
    second = service.notify_intraday_1r_stop_breach(
        date(2026, 6, 12),
        IntradayStopBreachCandidate(
            ticker="600519.SH",
            name="贵州茅台",
            last_price=1480.0,
            stop_price=1500.0,
        ),
    )
    assert second is not None
    assert second.dispatched is False
    assert second.suppressed_reason == "deduped_daily"
    assert len(macos_calls) == 1

    # Different symbol same day -> fires!
    other_sym = service.notify_intraday_1r_stop_breach(
        date(2026, 6, 12),
        IntradayStopBreachCandidate(
            ticker="000001.SZ",
            name="平安银行",
            last_price=10.5,
            stop_price=10.8,
        ),
    )
    assert other_sym is not None
    assert other_sym.dispatched is True
    assert len(macos_calls) == 2

    # Same symbol next trade_date -> fires again!
    next_day = service.notify_intraday_1r_stop_breach(
        date(2026, 6, 15),
        IntradayStopBreachCandidate(
            ticker="600519.SH",
            name="贵州茅台",
            last_price=1470.0,
            stop_price=1500.0,
        ),
    )
    assert next_day is not None
    assert next_day.dispatched is True
    assert len(macos_calls) == 3


def test_preopen_auction_only_triggers_on_one_word_suspended_or_gap_atr_over_1_5(
    tmp_path: Path,
) -> None:
    service, _store, macos_calls, _ = _make_service(tmp_path)

    # Normal auction gap (Gap_ATR <= 1.5, not suspended, not one-word) -> zero noise!
    quiet = service.notify_preopen_auction_anomalies(
        date(2026, 6, 12),
        [
            PreopenAuctionAnomaly(
                ticker="000001.SZ",
                name="平安银行",
                is_one_word_limit=False,
                is_suspended=False,
                gap_atr=1.5,
            )
        ],
    )
    assert quiet is None
    assert macos_calls == []

    # Qualifying anomalies (Gap_ATR > 1.5 and one-word limit) -> triggers!
    alerted = service.notify_preopen_auction_anomalies(
        date(2026, 6, 12),
        [
            PreopenAuctionAnomaly(
                ticker="600519.SH",
                name="贵州茅台",
                gap_atr=2.1,
            ),
            PreopenAuctionAnomaly(
                ticker="300750.SZ",
                name="宁德时代",
                is_one_word_limit=True,
            ),
        ],
    )
    assert alerted is not None
    assert alerted.dispatched is True
    assert len(macos_calls) == 1
    assert "600519.SH" in macos_calls[0][4]
    assert "300750.SZ" in macos_calls[0][4]


def test_upcoming_corporate_events_3d_evaluator_respects_trading_days_and_pit(
    tmp_path: Path,
) -> None:
    ref_store = ReferenceStore(tmp_path / "state")
    cat_store = LakeCatalogStore(tmp_path / "state")
    # Fri 2026-06-12 -> next 3 trading days are Mon 15, Tue 16, Wed 17 (Thu 18 is +4).
    ref_store.upsert_trading_calendar(
        "SSE",
        [
            (date(2026, 6, 10), True),
            (date(2026, 6, 11), True),
            (date(2026, 6, 12), True),
            (date(2026, 6, 13), False),
            (date(2026, 6, 14), False),
            (date(2026, 6, 15), True),
            (date(2026, 6, 16), True),
            (date(2026, 6, 17), True),
            (date(2026, 6, 18), True),
        ],
    )
    ref_store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=1001,
                vendor_code="600519.SH",
                ticker="600519",
                name="贵州茅台",
                asset_class="stock",
                exchange="SSE",
                board="MAIN",
                is_active=True,
            ),
        ]
    )

    lake_root = tmp_path / "data" / "lake"
    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=cat_store)
    reader = LakePartitionReader(lake_root=lake_root)
    cache = LakeHotCache(reader=reader, catalog_store=cat_store)
    lake_query = LakeQueryService(cache=cache, reference_store=ref_store)

    # Seed share unlocks:
    # - 2026-06-16 (within 3 trading days, ann_date=2026-06-10)
    # - 2026-06-18 (beyond 3 trading days)
    # - 2026-06-17 (withdrawn before the clock)
    # - 2026-06-17 (future-announced PIT sentinel, ann_date=2026-06-15)
    writer.write_partition(
        dataset_key="corp_share_unlock_events",
        partition_key="all",
        frame=pl.DataFrame(
            {
                "instrument_id": [1001] * 4,
                "ann_date": [date(2026, 6, 10)] * 3 + [date(2026, 6, 15)],
                "available_date": [date(2026, 6, 11)] * 3 + [date(2026, 6, 16)],
                "event_key": ["unlock-1", "unlock-2", "unlock-4", "unlock-3"],
                "is_cancelled": [False, False, True, False],
                "superseded_date": [date.max] * 4,
                "unlock_date": [
                    date(2026, 6, 16),
                    date(2026, 6, 18),
                    date(2026, 6, 17),
                    date(2026, 6, 17),
                ],
                "unlock_shares": [1000.0, 2000.0, 4000.0, 3000.0],
                "unlock_share_ratio": [0.06, 0.02, 0.04, 0.03],
                "holder_name": ["HolderA", "HolderFar", "Withdrawn", "HolderFutureAnn"],
                "share_type": [
                    "首发原股东限售股份",
                    "定向增发机构配售股份",
                    "首发",
                    "股权激励限售股份",
                ],
            }
        ),
    )
    # Seed dividend ex_date inside 3 trading days (2026-06-15).
    writer.write_partition(
        dataset_key="corp_dividend_events",
        partition_key="all",
        frame=pl.DataFrame(
            {
                "instrument_id": [1001],
                "ann_date": [date(2026, 6, 10)],
                "available_date": [date(2026, 6, 10)],
                "event_key": ["div-1"],
                "is_cancelled": [False],
                "superseded_date": [date(9999, 12, 31)],
                "imp_ann_date": [date(2026, 6, 10)],
                "ex_date": [date(2026, 6, 15)],
                "record_date": [date(2026, 6, 12)],
                "pay_date": [date(2026, 6, 16)],
                "cash_div_per_share_pretax": [25.0],
                "stock_div_per_share": [0.0],
                "stage": ["实施"],
            }
        ),
    )

    # Seed Manual account holding 1001 on 2026-06-12.
    (tmp_path / "trading").mkdir(parents=True, exist_ok=True)
    from ditto_platform.foundation.db.sqlite_pool import SQLitePool

    trading_pool = SQLitePool(str(tmp_path / "trading" / "trading.sqlite"))
    trading_client = SQLiteClient(trading_pool)
    trading_client.executescript(EXECUTION_DDL)
    trading_client.commit()
    journal = SqliteAccountEventJournal(trading_client)
    acct = journal.create_account(
        AccountDefinition(
            account_id="manual-primary",
            kind=AccountKind.MANUAL,
            name="Primary Manual",
            opened_at=datetime(2026, 6, 1, 0, 0, tzinfo=UTC),
            currency="CNY",
        )
    )
    dep = create_account_event(
        account=acct,
        draft=AccountEventDraft(
            event_id="evt-dep",
            event_type=AccountEventType.DEPOSIT,
            trade_date="2026-06-01",
            settlement_date="2026-06-01",
            recorded_at=datetime(2026, 6, 1, 9, 0, tzinfo=UTC),
            idempotency_key="dep-1",
            actor="user",
            source=AccountEventSource.MANUAL_ENTRY,
            gross_amount=Decimal("500000"),
            net_cash=Decimal("500000"),
            flow_position=FlowPosition.START_OF_DAY,
        ),
    )
    journal.append(dep)
    buy = create_account_event(
        account=acct,
        draft=AccountEventDraft(
            event_id="evt-buy",
            event_type=AccountEventType.BUY,
            trade_date="2026-06-10",
            settlement_date="2026-06-10",
            recorded_at=datetime(2026, 6, 10, 10, 0, tzinfo=UTC),
            idempotency_key="buy-1",
            actor="user",
            source=AccountEventSource.MANUAL_ENTRY,
            instrument_id=InstrumentId(1001),
            quantity=Decimal("100"),
            price=Decimal("1500"),
            gross_amount=Decimal("150000"),
            net_cash=Decimal("-150000"),
        ),
    )
    journal.append(buy)

    events = evaluate_upcoming_corporate_events_3d(
        reference_store=ref_store,
        lake_query=lake_query,
        account_journal=journal,
        trade_date=date(2026, 6, 12),
    )
    types_and_dates = {(ev.event_type, ev.event_date) for ev in events}
    assert types_and_dates == {
        ("share_unlock", date(2026, 6, 16)),
        ("dividend_ex_date", date(2026, 6, 15)),
    }


def test_workstation_backup_di_wiring_triggers_p0_space_breaker_alert(
    tmp_path: Path,
) -> None:
    """AppLakeProvider wires on_failure_alert so low-disk backup triggers P0 alert."""

    class _LowDisk(NamedTuple):
        total: int
        used: int
        free: int

    from ditto_platform.foundation import SQLitePool, WorkstationDatabase

    data_root = tmp_path / "workstation_root"
    ref_store = ReferenceStore(data_root)
    cat_store = LakeCatalogStore(data_root)
    ws_pool = SQLitePool(str(data_root / "workstation.sqlite"))
    ws_db = WorkstationDatabase(ws_pool)
    macos_calls: list[list[str]] = []
    settings = NotificationSettings(
        macos_notification_enabled=True,
        email_smtp_host="smtp.invalid",
        email_smtp_port=2525,
        email_from="ditto@example.test",
        email_to="ops@example.test",
    )
    manager = AlertManager(
        [
            MacOSNotificationSender(
                settings,
                platform_name="darwin",
                runner=lambda args: (
                    macos_calls.append(list(args))
                    or subprocess.CompletedProcess(args, 0, "", "")
                ),
            ),
            EmailSender(settings),
        ],
    )
    process_provider = AppProcessProvider()
    lake_provider = AppLakeProvider()
    transport = process_provider.alert_channel_transport(manager)
    prefs_store = lake_provider.alert_preferences_store(ws_db)
    alert_service = lake_provider.tiered_alert_service(
        cat_store, prefs_store, transport
    )
    backup_service = lake_provider.workstation_backup_service(
        ref_store,
        cat_store,
        DataStoreSettings(data_root=data_root),
        alert_service=alert_service,
    )
    # Inject low-disk usage to trip the 2 GiB free-space circuit breaker.
    backup_service._disk_usage_fn = lambda _p: _LowDisk(
        100 * 1024**3, 99 * 1024**3, 512 * 1024**2
    )

    with patch.object(email_module.smtplib, "SMTP") as smtp:
        server = smtp.return_value.__enter__.return_value
        server.send_message.return_value = {}
        with pytest.raises(WorkstationBackupSpaceError):
            backup_service.backup(profile="core", dbs=("reference",))

    assert len(macos_calls) == 1
    assert server.send_message.call_count == 1
    logs = cat_store.list_alert_dispatch_log(rule_key="ops_disk_low_circuit_breaker")
    ws_pool.close_all()
    assert len(logs) == 2
    assert {row.channel for row in logs} == {"macos", "email"}


def test_alert_evaluators_wave2_preopen_and_corporate_event_edge_cases(
    tmp_path: Path,
) -> None:
    """Exercise Wave 2 summary, preopen anomalies, and corporate event helpers."""
    from ditto_application.processes.alerts.evaluators import (
        _extract_dividend_rows,
        _extract_earnings_rows,
        _extract_share_float_rows,
        _parse_date_value,
        evaluate_lake_preopen_signal_anomalies,
        summarize_wave2_signals,
    )
    from ditto_platform.foundation.db import SQLitePool
    from ditto_strategy.specs.store import (
        EodSignalItem,
        EodSignalPackage,
        SQLiteEodSignalStore,
    )

    pool = SQLitePool(str(tmp_path / "alerts.sqlite"))
    sig_store = SQLiteEodSignalStore(pool)
    sig_store.init_schema()
    journal = SqliteAccountEventJournal(SQLiteClient(pool))
    ref_store = ReferenceStore(tmp_path / "state")
    cat_store = LakeCatalogStore(tmp_path / "state")
    reader = LakePartitionReader(lake_root=tmp_path / "lake")
    lake_query = LakeQueryService(
        cache=LakeHotCache(reader=reader, catalog_store=cat_store),
        reference_store=ref_store,
    )
    try:
        # 1. summarize_wave2_signals: empty -> None, populated -> counts
        assert (
            summarize_wave2_signals(
                signal_store=sig_store, signal_date=date(2026, 6, 11)
            )
            is None
        )
        sig_store.save_package(
            EodSignalPackage(
                package_id="pkg-w2",
                strategy_id="strat-1",
                strategy_version=1,
                strategy_name="Mom",
                signal_date=date(2026, 6, 11),
                intended_trade_date=date(2026, 6, 12),
                spec_hash="h1",
                created_at=datetime(2026, 6, 11, 16, 0, tzinfo=UTC),
                items=(
                    EodSignalItem(
                        signal_id="s1",
                        instrument_id=1001,
                        ticker="600519.SH",
                        name="茅台",
                        direction="buy",
                        target_weight=0.5,
                        score=1.0,
                        rank=1,
                        reference_price=1500.0,
                        is_one_word_limit=True,
                    ),
                    EodSignalItem(
                        signal_id="s2",
                        instrument_id=1002,
                        ticker="000001.SZ",
                        name="平安",
                        direction="sell",
                        target_weight=0.0,
                        score=-0.5,
                        rank=2,
                        reference_price=12.0,
                        is_suspended=True,
                    ),
                ),
            )
        )
        # Second package targets another trade_date (skipped by preopen check)
        sig_store.save_package(
            EodSignalPackage(
                package_id="pkg-other",
                strategy_id="strat-2",
                strategy_version=1,
                strategy_name="Other",
                signal_date=date(2026, 6, 11),
                intended_trade_date=date(2026, 6, 15),
                spec_hash="h2",
                created_at=datetime(2026, 6, 11, 16, 5, tzinfo=UTC),
                items=(),
            )
        )
        summary = summarize_wave2_signals(
            signal_store=sig_store, signal_date=date(2026, 6, 11)
        )
        assert summary is not None
        assert (
            summary.buy_count,
            summary.sell_count,
            summary.screened_count,
            summary.strategy_count,
        ) == (1, 1, 2, 2)

        # 2. Preopen signal anomalies (calendar LookupError -> -1 day fallback)
        anomalies = evaluate_lake_preopen_signal_anomalies(
            signal_store=sig_store,
            reference_store=ref_store,
            trade_date=date(2026, 6, 12),
        )
        assert len(anomalies) == 2
        assert {a.ticker for a in anomalies} == {"600519.SH", "000001.SZ"}

        # 3. Corporate event evaluators: non-manual & empty accounts -> empty
        journal.create_account(
            AccountDefinition(
                account_id="paper-skip",
                name="Paper",
                kind=AccountKind.PAPER,
                opened_at=datetime(2026, 6, 1, tzinfo=UTC),
                currency="CNY",
            )
        )
        manual_acct = journal.create_account(
            AccountDefinition(
                account_id="manual-empty",
                name="Empty Manual",
                kind=AccountKind.MANUAL,
                opened_at=datetime(2026, 6, 1, tzinfo=UTC),
                currency="CNY",
            )
        )
        assert (
            evaluate_upcoming_corporate_events_3d(
                reference_store=ref_store,
                lake_query=lake_query,
                account_journal=journal,
                trade_date=date(2026, 6, 12),
            )
            == ()
        )

        # 4. Date parsing & row extractor edge cases (missing cols, bad dates)
        assert _parse_date_value("2026-06-15") == date(2026, 6, 15)
        assert _parse_date_value("bad-date") is None
        assert _parse_date_value(None) is None

        assert _extract_share_float_rows(pl.DataFrame()) == []
        assert (
            _extract_share_float_rows(
                pl.DataFrame({"instrument_id": [1], "unlock_date": ["bad"]})
            )
            == []
        )
        assert _extract_dividend_rows(pl.DataFrame()) == []
        div_rows = _extract_dividend_rows(
            pl.DataFrame(
                {
                    "instrument_id": [1, 2],
                    "ex_date": ["bad", "2026-06-15"],
                    "cash_div_per_share_pretax": [None, 0.5],
                }
            )
        )
        assert len(div_rows) == 1
        assert "0.50" in div_rows[0][3]

        assert _extract_earnings_rows(pl.DataFrame({"instrument_id": [1]})) == []
        earn_rows = _extract_earnings_rows(
            pl.DataFrame(
                {
                    "instrument_id": [1, 2],
                    "period_end_date": ["bad", "2026-06-15"],
                    "event_type": ["q2", "q2_report"],
                }
            )
        )
        assert len(earn_rows) == 1
        assert earn_rows[0][3] == "q2_report"

        # Active holding without calendar/lake exercises missing dataset fallbacks
        journal.append(
            create_account_event(
                account=manual_acct,
                draft=AccountEventDraft(
                    event_id="m-open",
                    event_type=AccountEventType.OPENING_CASH,
                    trade_date="2026-06-09",
                    settlement_date="2026-06-09",
                    recorded_at=datetime(2026, 6, 9, tzinfo=UTC),
                    idempotency_key="m-open-1",
                    actor="user",
                    source=AccountEventSource.MANUAL_ENTRY,
                    gross_amount=Decimal("50000"),
                    net_cash=Decimal("50000"),
                ),
            )
        )
        journal.append(
            create_account_event(
                account=manual_acct,
                draft=AccountEventDraft(
                    event_id="m-buy",
                    event_type=AccountEventType.BUY,
                    trade_date="2026-06-10",
                    settlement_date="2026-06-10",
                    recorded_at=datetime(2026, 6, 10, tzinfo=UTC),
                    idempotency_key="m-buy-1",
                    actor="user",
                    source=AccountEventSource.MANUAL_ENTRY,
                    instrument_id=InstrumentId(1001),
                    quantity=Decimal("100"),
                    price=Decimal("10"),
                    gross_amount=Decimal("1000"),
                    net_cash=Decimal("-1000"),
                ),
            )
        )
        assert (
            evaluate_upcoming_corporate_events_3d(
                reference_store=ref_store,
                lake_query=lake_query,
                account_journal=journal,
                trade_date=date(2026, 6, 12),
            )
            == ()
        )
    finally:
        pool.close_all()
