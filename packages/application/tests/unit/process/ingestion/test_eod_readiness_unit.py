"""Calendar eligibility and bounded close-readiness retries."""

from datetime import date
from unittest.mock import Mock

from ditto_application.processes.ingestion.eod_readiness import EodReadinessVerifier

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
    report = verifier.verify(("stock_daily",), trade_date=_DAY, retry=False)
    assert report.missing == ("stock_daily",)
    refetch.assert_not_called()
    report = verifier.verify(("stock_daily",), trade_date=_DAY)
    assert report.missing == report.refetched == ("stock_daily",)
    refetch.assert_called_once_with("stock_daily", _DAY.isoformat())
