"""Calendar eligibility and bounded close-readiness retries."""

from datetime import UTC, date, datetime
from types import SimpleNamespace
from unittest.mock import Mock, call

from ditto_application.processes.ingestion.eod_readiness import EodReadinessVerifier
from ditto_data.models.ingestion import IngestionStatus

_DAY = date(2026, 11, 20)


def test_missing_calendar_is_blocked_and_rechecked_once():
    calendar = Mock(side_effect=["missing", "missing"])
    refetch = Mock()
    report = EodReadinessVerifier(
        Mock(), Mock(), Mock(), calendar=calendar, reingest=refetch
    ).verify(("stock_daily",), trade_date=_DAY)
    assert report.status == "incomplete"
    assert report.datasets[0].reason == "CALENDAR_MISSING"
    assert report.refetched == ("calendar",)
    refetch.assert_called_once_with("calendar", _DAY.isoformat())


def test_proven_closure_skips_without_refetch():
    refetch = Mock()
    report = EodReadinessVerifier(
        Mock(), Mock(), Mock(), calendar=lambda _: "closed", reingest=refetch
    ).verify(("stock_daily",), trade_date=_DAY)
    assert report.status == "skipped"
    assert not report.datasets
    refetch.assert_not_called()


def test_snapshot_gaps_refetch_once_only_when_requested():
    snapshots = Mock()
    snapshots.list_snapshots.return_value = ()
    refetch = Mock()
    verifier = EodReadinessVerifier(
        snapshots, Mock(), Mock(), calendar=lambda _: "open", reingest=refetch
    )
    report = verifier.verify(
        ("stock_daily", "index_daily"), trade_date=_DAY, retry=False
    )
    assert report.missing == ("stock_daily", "index_daily")
    assert snapshots.list_snapshots.call_args_list == [
        call(dataset_ids=("stock_daily", "index_daily"), covering_date=_DAY),
        call(dataset_id="stock_daily"),
        call(dataset_id="index_daily"),
    ]
    refetch.assert_not_called()
    report = verifier.verify(("stock_daily",), trade_date=_DAY)
    assert report.missing == report.refetched == ("stock_daily",)
    refetch.assert_called_once_with("stock_daily", _DAY.isoformat())


def test_dividend_repair_covers_closed_announcement_days_after_release():
    snapshots = Mock()
    snapshots.list_snapshots.return_value = ()
    calendar = Mock(return_value="closed")
    logs = Mock(
        side_effect=lambda dataset, source, day: (
            SimpleNamespace(
                attempts=3, status=IngestionStatus.FAIL, error_code="NETWORK_ERROR"
            )
            if day == "2026-11-22"
            else None
        )
    )
    verifier = EodReadinessVerifier(
        snapshots,
        Mock(),
        Mock(),
        calendar=calendar,
        now=lambda: datetime(2026, 11, 23, 14, tzinfo=UTC),
    )
    saturday = date(2026, 11, 21)
    monday = date(2026, 11, 23)

    assert verifier.repairable_dividend_days(
        saturday, monday, latest_log=logs, max_attempts=3
    ) == (saturday, monday)
    calendar.assert_not_called()
