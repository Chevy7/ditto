"""Unit tests for EmbeddedWaveScheduler Q11 tiered alert hooks and evaluators."""

from __future__ import annotations

import subprocess
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import ditto_platform.services.notification.channels.email as email_module
import pytest
from ditto_application.data_lake_waves import WaveName
from ditto_application.exceptions import IntradayQuotesUnavailableError
from ditto_application.processes.alerts import (
    AlertManagerTransport,
    IntradayStopBreachCandidate,
    PreopenAuctionAnomaly,
    SchedulerAlertEvaluators,
    TieredAlertService,
    UpcomingCorporateEvent,
    WatchlistBreakoutCandidate,
    Wave2SignalSummary,
)
from ditto_application.processes.ingestion.wave_catchup import (
    SHANGHAI_TZ,
    WaveCatchupProbe,
)
from ditto_apps.jobs.scheduler import (
    EmbeddedWaveScheduler,
    SchedulerOptions,
    WaveExecutionOutcome,
)
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.reference.store import ReferenceStore
from ditto_platform.services.notification import (
    AlertManager,
    EmailSender,
    MacOSNotificationSender,
    NotificationSettings,
    TemplateEngine,
)


def _seed_calendar(store: ReferenceStore) -> None:
    store.upsert_trading_calendar(
        "SSE",
        [
            (date(2026, 6, 12), True),  # Fri
            (date(2026, 6, 13), False),  # Sat
            (date(2026, 6, 14), False),  # Sun
            (date(2026, 6, 15), True),  # Mon
        ],
    )


def _make_alert_stack(
    tmp_path: Path,
    clock_box: list[datetime],
) -> tuple[
    TieredAlertService, AlertManager, ReferenceStore, LakeCatalogStore, list[list[str]]
]:
    state_root = tmp_path / "state"
    ref_store = ReferenceStore(state_root)
    cat_store = LakeCatalogStore(state_root)
    _seed_calendar(ref_store)
    macos_calls: list[list[str]] = []
    settings = NotificationSettings(
        macos_notification_enabled=True,
        email_smtp_host="smtp.invalid",
        email_smtp_port=2525,
        email_from="ditto@example.test",
        email_to="ops@example.test",
    )
    template_dir = (
        Path(__file__).resolve().parents[3]
        / "src"
        / "ditto_apps"
        / "registry"
        / "infra"
        / "notification_templates"
    )
    manager = AlertManager(
        TemplateEngine([template_dir]),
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
    service = TieredAlertService(
        catalog_store=cat_store,
        transport=AlertManagerTransport(manager),
        clock=lambda: clock_box[0],
    )
    return service, manager, ref_store, cat_store, macos_calls


@pytest.mark.asyncio
async def test_scheduler_routes_ops_alerts_through_tiered_service_with_cooldown(
    tmp_path: Path,
) -> None:
    clock = [datetime(2026, 6, 12, 18, 0, tzinfo=SHANGHAI_TZ)]
    service, manager, ref_store, cat_store, macos_calls = _make_alert_stack(
        tmp_path, clock
    )
    probe = WaveCatchupProbe(ref_store, cat_store)

    def _failing_runner(wave: WaveName, day: date) -> WaveExecutionOutcome:
        iso = clock[0].isoformat()
        return WaveExecutionOutcome(
            wave=wave,
            target_date=day.isoformat(),
            status="failed",
            started_at=iso,
            finished_at=iso,
            duration_ms=5.0,
            failed_datasets=("eq_bars_daily",),
            error_message="upstream 503",
        )

    scheduler = EmbeddedWaveScheduler(
        state_root=tmp_path,
        catchup_probe=probe,
        alert_manager=manager,
        clock=lambda: clock[0],
        wave_runner=_failing_runner,
        options=SchedulerOptions(
            auto_catchup=False,
            run_in_subprocess=False,
            max_auto_retries=0,
            alert_service=service,
        ),
    )

    with patch.object(email_module.smtplib, "SMTP") as smtp:
        server = smtp.return_value.__enter__.return_value
        server.send_message.return_value = {}

        await scheduler.trigger_wave("wave1", target_date=date(2026, 6, 12))
        assert len(macos_calls) == 1
        assert server.send_message.call_count == 1

        # Re-trigger 10m later -> P0 60m cooldown suppresses duplicate storm!
        clock[0] = clock[0] + timedelta(minutes=10)
        await scheduler.trigger_wave("wave1", target_date=date(2026, 6, 12))
        assert len(macos_calls) == 1
        assert server.send_message.call_count == 1


@pytest.mark.asyncio
async def test_scheduler_emits_wave2_signal_summary_and_registers_q11_cron_jobs(
    tmp_path: Path,
) -> None:
    clock = [datetime(2026, 6, 12, 20, 20, tzinfo=SHANGHAI_TZ)]
    service, manager, ref_store, cat_store, macos_calls = _make_alert_stack(
        tmp_path, clock
    )
    probe = WaveCatchupProbe(ref_store, cat_store)

    def _ok_runner(wave: WaveName, day: date) -> WaveExecutionOutcome:
        iso = clock[0].isoformat()
        return WaveExecutionOutcome(
            wave=wave,
            target_date=day.isoformat(),
            status="success",
            started_at=iso,
            finished_at=iso,
            duration_ms=10.0,
            triggered_downstream_signal=(wave == "wave2"),
        )

    scheduler = EmbeddedWaveScheduler(
        state_root=tmp_path,
        catchup_probe=probe,
        alert_manager=manager,
        clock=lambda: clock[0],
        wave_runner=_ok_runner,
        options=SchedulerOptions(
            auto_catchup=False,
            run_in_subprocess=False,
            alert_service=service,
            alert_evaluators=SchedulerAlertEvaluators(
                wave2_summary=lambda d: Wave2SignalSummary(
                    signal_date=d,
                    buy_count=4,
                    sell_count=1,
                    screened_count=2,
                    strategy_count=1,
                ),
                preopen_auction=lambda _d: (
                    PreopenAuctionAnomaly(
                        ts_code="600519.SH",
                        name="贵州茅台",
                        gap_atr=1.9,
                    ),
                ),
                corporate_events_3d=lambda _d: (
                    UpcomingCorporateEvent(
                        ts_code="000001.SZ",
                        name="平安银行",
                        event_type="dividend_ex_date",
                        event_date=date(2026, 6, 15),
                        detail="每股派息 0.50",
                    ),
                ),
                intraday_stop_breaches=lambda _d: (
                    IntradayStopBreachCandidate(
                        ts_code="600519.SH",
                        name="贵州茅台",
                        last_price=1490.0,
                        stop_price=1500.0,
                    ),
                ),
                watchlist_breakouts=lambda _d: (
                    WatchlistBreakoutCandidate(
                        ts_code="300750.SZ",
                        name="宁德时代",
                        last_price=215.0,
                        entry_price=210.0,
                    ),
                ),
            ),
        ),
    )

    scheduler.start()
    try:
        assert scheduler._scheduler is not None
        assert scheduler._scheduler.get_job("ditto_preopen_auction_check") is not None
        assert (
            scheduler._scheduler.get_job("ditto_corporate_events_3d_check") is not None
        )
        intraday_job = scheduler._scheduler.get_job("ditto_intraday_alert_check")
        assert intraday_job is not None
        assert intraday_job.trigger.interval == timedelta(minutes=5)

        with patch.object(email_module.smtplib, "SMTP") as smtp:
            server = smtp.return_value.__enter__.return_value
            server.send_message.return_value = {}

            # 1. Wave 2 completion emits P1 macOS-only signal summary
            await scheduler.trigger_wave("wave2", target_date=date(2026, 6, 12))
            assert len(macos_calls) == 1
            assert server.send_message.call_count == 0
            assert "买 4 / 卖 1" in macos_calls[0][4]

            # 2. 09:24 pre-open auction skips Saturday, fires on Friday
            clock[0] = datetime(2026, 6, 13, 9, 24, tzinfo=SHANGHAI_TZ)
            assert await scheduler.run_preopen_auction_check() is None
            assert len(macos_calls) == 1

            clock[0] = datetime(2026, 6, 12, 9, 24, tzinfo=SHANGHAI_TZ)
            preopen_res = await scheduler.run_preopen_auction_check()
            assert preopen_res is not None
            assert preopen_res.dispatched is True
            assert len(macos_calls) == 2

            # 3. Upcoming 3-trading-day corporate events reminder
            corp_res = await scheduler.run_upcoming_corporate_events_check()
            assert len(corp_res) == 1
            assert corp_res[0].dispatched is True
            assert len(macos_calls) == 3

            # 4. Intraday 1R stop breach + watchlist breakout (once per symbol per day!)
            intraday_first = await scheduler.run_intraday_alert_check()
            assert len(intraday_first) == 2
            assert all(item.dispatched for item in intraday_first)
            assert len(macos_calls) == 5

            intraday_second = await scheduler.run_intraday_alert_check()
            assert len(intraday_second) == 2
            assert all(not item.dispatched for item in intraday_second)
            assert len(macos_calls) == 5
    finally:
        scheduler.shutdown(wait=False)


@pytest.mark.asyncio
async def test_scheduled_intraday_alert_check_strictly_gated_to_a_share_session(
    tmp_path: Path,
) -> None:
    """Regression (Spec A1): scheduled 5m intraday job only runs 09:30-15:00 trading."""
    clock = [datetime(2026, 6, 12, 9, 0, tzinfo=SHANGHAI_TZ)]
    service, manager, ref_store, cat_store, _macos_calls = _make_alert_stack(
        tmp_path, clock
    )
    probe = WaveCatchupProbe(ref_store, cat_store)
    invocations: list[datetime] = []

    scheduler = EmbeddedWaveScheduler(
        state_root=tmp_path,
        catchup_probe=probe,
        alert_manager=manager,
        clock=lambda: clock[0],
        options=SchedulerOptions(
            auto_catchup=False,
            run_in_subprocess=False,
            alert_service=service,
            alert_evaluators=SchedulerAlertEvaluators(
                intraday_stop_breaches=lambda _d: invocations.append(clock[0]) or (),
                watchlist_breakouts=lambda _d: (),
            ),
        ),
    )

    # Off-hours on trading day (09:00 pre-open, 12:00 lunch, 15:30 post-close)
    # and weekend (Sat 10:00) MUST NOT call live evaluators!
    for off_dt in (
        datetime(2026, 6, 12, 9, 0, tzinfo=SHANGHAI_TZ),
        datetime(2026, 6, 12, 12, 0, tzinfo=SHANGHAI_TZ),
        datetime(2026, 6, 12, 15, 30, tzinfo=SHANGHAI_TZ),
        datetime(2026, 6, 13, 10, 0, tzinfo=SHANGHAI_TZ),
    ):
        clock[0] = off_dt
        assert await scheduler._run_scheduled_intraday_alert_check() == ()
    assert invocations == []

    # Live session hours on trading day (10:15 & 14:00) DO invoke evaluators!
    for live_dt in (
        datetime(2026, 6, 12, 10, 15, tzinfo=SHANGHAI_TZ),
        datetime(2026, 6, 12, 14, 0, tzinfo=SHANGHAI_TZ),
    ):
        clock[0] = live_dt
        await scheduler._run_scheduled_intraday_alert_check()
    assert len(invocations) == 2


@pytest.mark.asyncio
async def test_blind_intraday_quotes_fire_a_p0_alert_instead_of_a_quiet_empty_run(
    tmp_path: Path,
) -> None:
    clock = [datetime(2026, 6, 12, 10, 15, tzinfo=SHANGHAI_TZ)]
    service, manager, ref_store, cat_store, macos_calls = _make_alert_stack(
        tmp_path, clock
    )
    probe = WaveCatchupProbe(ref_store, cat_store)

    def blind(_trade_date: date) -> tuple[IntradayStopBreachCandidate, ...]:
        raise IntradayQuotesUnavailableError(
            "live quotes unavailable for intraday alerts: eltdx circuit open"
        )

    scheduler = EmbeddedWaveScheduler(
        state_root=tmp_path,
        catchup_probe=probe,
        alert_manager=manager,
        clock=lambda: clock[0],
        options=SchedulerOptions(
            auto_catchup=False,
            run_in_subprocess=False,
            alert_service=service,
            alert_evaluators=SchedulerAlertEvaluators(
                intraday_stop_breaches=blind,
                watchlist_breakouts=lambda _d: (),
            ),
        ),
    )

    # An empty result would read as "nothing breached" while nobody could see.
    with patch.object(email_module.smtplib, "SMTP") as smtp:
        server = smtp.return_value.__enter__.return_value
        server.send_message.return_value = {}
        assert await scheduler._run_scheduled_intraday_alert_check() == ()
    assert any(
        "盘中行情不可用: intraday_stop" in " ".join(call) for call in macos_calls
    )
    assert server.send_message.call_count == 1


@pytest.mark.asyncio
async def test_scheduler_disk_space_patrol_fires_p0_below_threshold_and_handles_edges(
    tmp_path: Path,
) -> None:
    """N4/D3: Disk space patrol walks parent dir, ignores OSError, fires P0 < 2 GiB."""
    import shutil
    from collections import namedtuple

    disk_usage_tuple = namedtuple("usage", ["total", "used", "free"])
    clock = [datetime(2026, 6, 12, 18, 0, tzinfo=SHANGHAI_TZ)]
    service, manager, ref_store, cat_store, macos_calls = _make_alert_stack(
        tmp_path, clock
    )
    probe = WaveCatchupProbe(ref_store, cat_store)

    # 1. Without alert_service -> short-circuits None
    sched_no_alert = EmbeddedWaveScheduler(
        state_root=tmp_path / "missing" / "nested",
        catchup_probe=probe,
        alert_manager=manager,
        clock=lambda: clock[0],
        options=SchedulerOptions(auto_catchup=False, run_in_subprocess=False),
    )
    assert await sched_no_alert.run_disk_space_patrol() is None

    # 2. With alert_service and non-existent nested state_root
    scheduler = EmbeddedWaveScheduler(
        state_root=tmp_path / "not_yet_created" / "state",
        catchup_probe=probe,
        alert_manager=manager,
        clock=lambda: clock[0],
        options=SchedulerOptions(
            auto_catchup=False,
            run_in_subprocess=False,
            alert_service=service,
        ),
    )

    with patch.object(shutil, "disk_usage", side_effect=OSError("statvfs failed")):
        assert await scheduler.run_disk_space_patrol() is None

    with patch.object(
        shutil,
        "disk_usage",
        return_value=disk_usage_tuple(100 * 1024**3, 90 * 1024**3, 10 * 1024**3),
    ):
        assert await scheduler.run_disk_space_patrol() is None

    with (
        patch.object(
            shutil,
            "disk_usage",
            return_value=disk_usage_tuple(100 * 1024**3, 99 * 1024**3, 1024**3),
        ),
        patch.object(email_module.smtplib, "SMTP") as smtp,
    ):
        server = smtp.return_value.__enter__.return_value
        server.send_message.return_value = {}
        outcome = await scheduler.run_disk_space_patrol(min_free_bytes=2 * 1024**3)
        assert outcome is not None
        assert outcome.dispatched is True
        assert len(macos_calls) == 1
        assert server.send_message.call_count == 1
        assert "low disk free space" in macos_calls[0][4]
