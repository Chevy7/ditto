"""Exercise publication wakeups and immutable cutoff evidence in an isolated store."""

from datetime import UTC, date, datetime
from unittest.mock import Mock

from ditto_application.processes.ingestion.eod_readiness import (
    EodDatasetReadiness,
    EodReadinessReport,
)
from ditto_apps.jobs import close_session
from ditto_apps.jobs.close_session import CloseSessionEvidence, run_close_session
from ditto_platform.services.notification.config import NotificationSettings


def test_open_cutoff_remains_after_original_day_is_published(
    tmp_path, monkeypatch, time_machine
):
    day = date(2026, 11, 19)
    deadline = datetime(2026, 11, 19, 14, 45, tzinfo=UTC)
    container = Mock()
    container.get.side_effect = lambda cls: (
        NotificationSettings() if cls is NotificationSettings else Mock()
    )
    monkeypatch.setattr(close_session, "make_app_container", lambda: container)
    monkeypatch.setattr(close_session, "close_operations_root", lambda _: tmp_path)
    verifier = Mock()
    verifier.verify.return_value = EodReadinessReport(
        day,
        "open",
        deadline,
        (EodDatasetReadiness("stock_daily", reason="TARGET_ROWS_MISSING"),),
        (),
    )
    monkeypatch.setattr(
        close_session, "build_eod_readiness_verifier", lambda _: verifier
    )
    advance = Mock(return_value="a" * 64)
    monkeypatch.setattr(close_session, "advance_closed_a_share_history", advance)
    monkeypatch.setattr(
        close_session,
        "latest_close_release",
        lambda version=None: (version or "b" * 64, day),
    )
    finish = Mock(
        side_effect=lambda receipt: receipt.model_copy(
            update={
                "factor_status": "not_configured",
                "expected_factors": 0,
                "completed_factors": 0,
            }
        )
    )
    monkeypatch.setattr(close_session, "_finish_factors", finish)

    time_machine.move_to(deadline, tick=False)
    assert run_close_session(day, scheduled_cutoff=deadline).status == "waiting"
    advance.assert_not_called()
    store = CloseSessionEvidence(tmp_path)
    assert store.read(day) is None
    assert store.open_days(date(2026, 11, 23)) == (day,)

    repaired_at = datetime(2026, 11, 19, 18, tzinfo=UTC)
    time_machine.move_to(repaired_at, tick=False)
    verifier.verify.return_value = EodReadinessReport(
        day,
        "open",
        repaired_at,
        (EodDatasetReadiness("stock_daily", ready=True),),
        (),
    )
    assert run_close_session(day, scheduled_cutoff=deadline).status == "waiting"
    advance.assert_not_called()
    published = run_close_session(day)
    assert published.data_version_id == "a" * 64
    assert published.factor_status == "not_configured"
    assert run_close_session(day, scheduled_cutoff=deadline) == published
    advance.assert_called_once_with(day.isoformat(), collect_missing=False)
    finish.assert_called_once()
    assert store.open_days(date(2026, 11, 23)) == ()
    (cutoff,) = store.read_cutoffs(day)
    assert cutoff.status == "open_at_check"
    assert cutoff.missing == ("stock_daily",)


def test_overnight_fallback_leaves_active_close_to_its_owner(tmp_path, monkeypatch):
    day = date(2026, 11, 19)
    container = Mock()
    monkeypatch.setattr(close_session, "make_app_container", lambda: container)
    monkeypatch.setattr(close_session, "close_operations_root", lambda _: tmp_path)
    monkeypatch.setattr(close_session, "resolve_previous_close", lambda *args: day)
    publish = Mock()
    monkeypatch.setattr(close_session, "run_close_session", publish)

    with close_session.nightly_close_guard(day) as acquired:
        assert acquired
        (outcome,) = close_session.resume_close_sessions("2026-11-20", max_attempts=3)

    assert outcome["trade_date"] == day.isoformat()
    assert outcome["reason"] == "CLOSE_ALREADY_RUNNING"
    publish.assert_not_called()
