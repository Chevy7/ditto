"""Exercise publication wakeups and immutable cutoff evidence in an isolated store."""

from contextlib import nullcontext
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import ANY, Mock, call

import pytest
from ditto_application.exceptions import AppBuilderError
from ditto_application.processes.ingestion.advance_history import CLOSE_ETF_HISTORY
from ditto_application.processes.ingestion.eod_readiness import (
    EodDatasetReadiness,
    EodReadinessReport,
)
from ditto_application.processes.ingestion.historical_members import (
    FULL_A_SHARE_HISTORY,
)
from ditto_apps.jobs import close_session
from ditto_apps.jobs.close_session import CloseSessionEvidence, run_close_session
from ditto_apps.jobs.flows import history_publication
from ditto_apps.models.close_session import (
    CloseAdjustmentReceipt,
    ClosePublicationReceipt,
    CloseReleaseVerification,
)
from ditto_apps.registry.contexts import ingestion
from ditto_platform.services.notification.config import NotificationSettings


@pytest.fixture(autouse=True)
def empty_release_registrations(monkeypatch):
    monkeypatch.setattr(
        close_session.CloseReleaseVerifications, "registrations", lambda *_: {}
    )
    monkeypatch.setattr(
        close_session.CloseReleaseVerifications, "registered_days", lambda *_: ()
    )
    monkeypatch.setattr(
        close_session.CloseReleaseVerifications, "baseline_status", lambda _: None
    )
    monkeypatch.setattr(
        close_session.CloseReleaseVerifications, "has_active_baseline", lambda _: False
    )


@pytest.mark.parametrize(
    "first_line",
    [
        "concat inputs should all have the same schema",
        'missing prior suspension valuation: [{"instrument_id":1000001}]',
        "got {} rows",
        "{outcome}",
        "unmatched { brace",
    ],
)
def test_failed_close_session_keeps_the_exception_text(
    tmp_path, monkeypatch, first_line
):
    """A failure logged without its message costs a full reproduction (local-157).

    Fail-closed errors in this codebase put braces on their first line.
    """
    day = date(2026, 11, 20)
    column = "valuation_prior_native_factor"
    error = ValueError(first_line + "\n" + "x" * 600 + f" {column} from ?token=secret")
    monkeypatch.setattr(close_session, "make_app_container", Mock(return_value=Mock()))
    monkeypatch.setattr(close_session, "close_operations_root", lambda _: tmp_path)
    monkeypatch.setattr(close_session, "_run_close_session", Mock(side_effect=error))
    logged: list[tuple[str, dict[str, object]]] = []
    sink_id = close_session.logger.add(
        lambda message: logged.append(
            (str(message.record["message"]), dict(message.record["extra"]))
        )
    )
    try:
        with pytest.raises(ValueError) as caught:
            run_close_session(day)
    finally:
        close_session.logger.remove(sink_id)
    assert caught.value is error
    outcomes = [
        (text, extra)
        for text, extra in logged
        if extra.get("event") == "close_publication_outcome"
    ]
    assert [text for text, _ in outcomes] == [f"Close publication failed: {first_line}"]
    detail = str(outcomes[0][1]["failure_detail"])
    assert column in detail
    assert "?token=secret" not in detail


@pytest.mark.parametrize(
    ("sunday_known", "monday_open", "due"),
    [
        (True, True, "2026-11-30"),
        (True, False, "2026-12-01"),
        (False, True, None),
    ],
)
def test_close_margin_follows_the_next_proven_open_session(
    tmp_path, sunday_known, monday_open, due
):
    sql = Mock()
    sql.fetchall.return_value = [
        {"trade_date": "2026-11-27", "is_open": True},
        {"trade_date": "2026-11-28", "is_open": False},
        {"trade_date": "2026-11-30", "is_open": monday_open},
        {"trade_date": "2026-12-01", "is_open": True},
    ]
    if sunday_known:
        sql.fetchall.return_value.append({"trade_date": "2026-11-29", "is_open": False})
    margin = Mock()
    margin.read.return_value = {"status": "pending_publication"}
    receipts = ingestion.CloseReceiptContext(
        tmp_path, Mock(), Mock(), ingestion.CalendarSessionQuery(sql), margin
    )
    result = receipts.margin(date(2026, 11, 27))
    if due is None:
        assert result == {
            "status": "calendar_missing",
            "trade_date": date(2026, 11, 27),
        }
        margin.read.assert_not_called()
    else:
        assert result["trade_date"] == date(2026, 11, 27)
        release = datetime.fromisoformat(f"{due}T08:30:00+08:00")
        deadline = datetime.fromisoformat(f"{due}T09:15:00+08:00")
        assert result["deadline"] == deadline
        margin.read.assert_called_once_with("2026-11-27", release, deadline, cutoff=ANY)


@pytest.fixture
def close_verified_archive(monkeypatch):
    """Adapt the job's proof store to the unit fixtures' archive behavior."""

    first = {}

    def record(version, scope, day, **_):
        _, target = close_session.latest_close_release(version, scope_key=scope)
        if target != day:
            raise ValueError("wrong target day")
        proof = CloseReleaseVerification(
            data_version_id=version,
            scope_key=scope,
            trade_date=day,
            verified_at=datetime.now(UTC),
            objects={"b" * 64: 1},
        )
        first.setdefault((version, scope), proof)
        return proof

    archive = Mock()
    archive.registrations.return_value = {}
    archive.baseline_status.return_value = None
    archive.has_active_baseline.return_value = False

    def read(version, scope):
        if (version, scope) not in first:
            raise ValueError("fixture has no pre-existing proof")
        return first[version, scope]

    archive.read.side_effect = read
    archive.record.side_effect = record
    archive.read_first.side_effect = lambda *args: first[args]
    monkeypatch.setattr(
        close_session.CloseReleaseVerifications, "from_container", lambda *_: archive
    )
    return archive


def test_pending_markets_can_bind_independent_financial_observations(
    tmp_path, monkeypatch, time_machine, close_verified_archive
):
    day = date(2026, 11, 20)
    checked = datetime(2026, 11, 20, 14, tzinfo=UTC)
    time_machine.move_to(checked, tick=False)
    container = Mock()
    close_verified_archive.has_active_baseline.return_value = True
    monkeypatch.setattr(close_session, "make_app_container", lambda: container)
    monkeypatch.setattr(close_session, "close_operations_root", lambda _: tmp_path)
    verifier = Mock()
    verifier.verify.return_value = EodReadinessReport(day, "open", checked, (), ())
    monkeypatch.setattr(
        close_session, "build_eod_readiness_verifier", lambda _: verifier
    )
    waiting = ClosePublicationReceipt(
        trade_date=day, checked_at=checked, status="waiting"
    )
    monkeypatch.setattr(close_session, "_advance_session", Mock(return_value=waiting))

    assert run_close_session(day) == waiting
    container.get.return_value.advance.assert_called_once_with(
        {}, day=day, invalidated=frozenset()
    )


@pytest.mark.parametrize("repaired_inline", [True, False])
def test_open_cutoff_remains_after_original_day_is_published(
    tmp_path, monkeypatch, time_machine, repaired_inline, close_verified_archive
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

    def publish(_, *, scope_key):
        version = ("a" if scope_key == FULL_A_SHARE_HISTORY else "e") * 64
        close_verified_archive.registrations.return_value[scope_key] = SimpleNamespace(
            version_id=version, registered_at=datetime.now(UTC)
        )
        return {scope_key: version}

    advance = Mock(side_effect=publish)
    monkeypatch.setattr(close_session, "publish_close_history", advance)
    monkeypatch.setattr(
        close_session,
        "latest_close_release",
        lambda version=None, **_: (version or "b" * 64, day),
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
    initial_adjustment = CloseAdjustmentReceipt(
        trade_date=day,
        status="pending",
        rule_version="fixture",
        primary_window_start=day - timedelta(days=40),
        primary_cutoff=deadline,
        fuyao_sha256="c" * 64,
        fuyao_observed_at=deadline,
        completed_at=deadline,
    )
    store.record_adjustment(initial_adjustment)
    last_release = day - timedelta(days=1)
    monkeypatch.setattr(
        close_session,
        "latest_close_release",
        lambda version=None, **_: (
            version or "b" * 64,
            day if version else last_release,
        ),
    )
    repair = Mock(return_value=repaired_inline)
    monkeypatch.setattr(close_session, "repair_missing_close_inputs", repair)
    repaired_adjustment = initial_adjustment.model_copy(
        update={
            "status": "consistent",
            "primary_cutoff": repaired_at,
            "completed_at": repaired_at,
        }
    )
    recheck = Mock(return_value=repaired_adjustment)
    monkeypatch.setattr(close_session, "reconcile_close_adjustment", recheck)

    published = run_close_session(day, repair_attempts=1)
    repair.assert_called_once_with(
        container,
        verifier.verify.return_value,
        1,
        last_release,
        etf_limits_pending=True,
    )
    recheck.assert_called_once_with(
        container,
        day,
        {
            "status": "success",
            "sha256": "c" * 64,
            "observed_at": deadline.isoformat(),
        },
    )
    assert store.adjustments(day) == [initial_adjustment, repaired_adjustment]
    assert (published.data_version_id, published.etf_data_version_id) == (
        "a" * 64,
        "e" * 64,
    )
    assert published.published_at == published.etf_published_at == repaired_at
    assert published.factor_status == "not_configured"
    assert run_close_session(day, scheduled_cutoff=deadline) == published
    assert advance.call_args_list == [
        call(day.isoformat(), scope_key=FULL_A_SHARE_HISTORY),
        call(day.isoformat(), scope_key=CLOSE_ETF_HISTORY),
    ]
    finish.assert_called_once()
    assert store.open_days(date(2026, 11, 23)) == ()
    (cutoff,) = store.read_cutoffs(day)
    assert cutoff.status == "open_at_check"
    assert cutoff.missing == ("stock_daily",)


def test_manual_close_reconciles_a_legacy_receipt_without_inventing_release_time(
    tmp_path, monkeypatch, time_machine, close_verified_archive
):
    day = date(2026, 11, 19)
    cutoff = datetime(2026, 11, 19, 14, 45, tzinfo=UTC)
    later = cutoff + timedelta(hours=1)
    container = Mock()
    monkeypatch.setattr(close_session, "make_app_container", lambda: container)
    monkeypatch.setattr(close_session, "close_operations_root", lambda _: tmp_path)
    monkeypatch.setattr(close_session, "_notify", Mock())
    verifier = Mock()
    verifier.verify.return_value = EodReadinessReport(day, "open", later, (), ())
    monkeypatch.setattr(
        close_session, "build_eod_readiness_verifier", lambda _: verifier
    )
    monkeypatch.setattr(
        close_session, "latest_close_release", lambda version, **_: (version, day)
    )
    monkeypatch.setattr(
        close_session,
        "_finish_factors",
        lambda receipt: receipt.model_copy(update={"factor_status": "not_configured"}),
    )

    def register_etf(_, *, scope_key):
        assert scope_key == CLOSE_ETF_HISTORY
        version = "e" * 64
        close_verified_archive.registrations.return_value[scope_key] = SimpleNamespace(
            version_id=version, registered_at=None
        )
        return {scope_key: version}

    publish = Mock(side_effect=register_etf)
    monkeypatch.setattr(close_session, "publish_close_history", publish)
    store = CloseSessionEvidence(tmp_path)
    legacy = ClosePublicationReceipt(
        trade_date=day,
        checked_at=cutoff,
        status="published",
        data_version_id="a" * 64,
        published_at=cutoff,
        factor_status="not_configured",
    )
    store.write(legacy)
    time_machine.move_to(later, tick=False)
    initial = run_close_session(day, scheduled_cutoff=cutoff)
    assert initial.status == "blocked"
    assert initial.scope_issues == {CLOSE_ETF_HISTORY: "SCOPE_RECEIPT_MISSING"}
    publish.assert_not_called()

    reconciled = run_close_session(day, reconcile_publication=True)
    assert reconciled.status == "published"
    assert reconciled.published_at == cutoff
    assert reconciled.etf_data_version_id == "e" * 64
    assert reconciled.etf_published_at is None
    publish.assert_called_once()
    assert store.publications(day) == [legacy, initial]
    (original_cutoff,) = store.read_cutoffs(day)
    assert original_cutoff.publication == initial
    later_cutoff = later + timedelta(hours=1)
    time_machine.move_to(later_cutoff, tick=False)
    run_close_session(day, scheduled_cutoff=later_cutoff)
    assert store.read_cutoffs(day)[1].status == "unknown_at_deadline"


@pytest.mark.parametrize("failure", ["revoked", "file missing", "digest mismatch"])
def test_repair_carries_invalidated_scope_across_trading_days(
    tmp_path, monkeypatch, time_machine, failure, close_verified_archive
):
    day = date(2026, 11, 20)
    first = datetime(2026, 11, 20, 14, 40, tzinfo=UTC)
    retry = datetime(2026, 11, 23, 18, 0, tzinfo=UTC)
    container = Mock(
        get=Mock(return_value=Mock(etf_native_limits_pending=Mock(return_value=False)))
    )
    monkeypatch.setattr(close_session, "make_app_container", lambda: container)
    monkeypatch.setattr(close_session, "close_operations_root", lambda _: tmp_path)
    verifier = Mock()
    verifier.verify.return_value = EodReadinessReport(day, "open", first, (), ())
    monkeypatch.setattr(
        close_session, "build_eod_readiness_verifier", lambda _: verifier
    )
    monkeypatch.setattr(
        close_session, "read_close_margin", lambda *_: {"status": "missing"}
    )
    fail = True

    def release(version=None, *, scope_key=FULL_A_SHARE_HISTORY):
        if scope_key == CLOSE_ETF_HISTORY and fail:
            raise ValueError(failure)
        return version or ("a" if scope_key == FULL_A_SHARE_HISTORY else "e") * 64, day

    monkeypatch.setattr(close_session, "latest_close_release", release)
    publish = Mock()
    monkeypatch.setattr(close_session, "publish_close_history", publish)
    store = CloseSessionEvidence(tmp_path)
    original = ClosePublicationReceipt(
        trade_date=day,
        checked_at=first,
        status="published",
        data_version_id="a" * 64,
        etf_data_version_id="e" * 64,
        published_at=first,
        etf_published_at=first,
        factor_status="not_configured",
    )
    store.write(original)
    store.record_cutoff(original, first + timedelta(minutes=5), first, ())
    time_machine.move_to(retry, tick=False)
    visible = close_session.read_close_session(day)
    assert visible.publication is not None
    assert visible.publication.scope_issues == {
        CLOSE_ETF_HISTORY: "VERSION_UNAVAILABLE"
    }
    assert store.read(day) == original
    for _ in range(2):
        CloseSessionEvidence(tmp_path).recheck_publications_before(date(2026, 11, 23))
        blocked = run_close_session(day, repair_attempts=1)
        assert blocked.scope_issues == {CLOSE_ETF_HISTORY: "VERSION_UNAVAILABLE"}
        assert blocked.invalidated_at == retry

    restarted = CloseSessionEvidence(tmp_path)
    assert restarted.open_days(date(2026, 11, 23)) == (day,)
    assert restarted.read(day) == blocked
    current = close_session.read_close_session(day)
    assert current.last_available_release is not None
    assert current.last_available_release.data_version_id == original.data_version_id
    assert [item.status for item in current.publication_history] == ["published"]
    assert current.publication is not None
    assert current.publication.status == "blocked"
    assert current.deadlines[0].publication == original

    fail = False
    recovered_at = retry + timedelta(hours=1)
    time_machine.move_to(recovered_at, tick=False)
    recovered = run_close_session(day, repair_attempts=1)
    assert recovered.status == "published"
    assert recovered.recovered_at == recovered_at
    assert recovered.etf_published_at == first
    assert restarted.open_days(date(2026, 11, 23)) == ()
    assert restarted.read_cutoffs(day)[0].publication == original
    publish.assert_not_called()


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
        (outcome,) = close_session.resume_close_sessions(
            "2026-11-20", max_attempts=3, required_start=day
        )

    assert outcome["trade_date"] == day.isoformat()
    assert outcome["reason"] == "CLOSE_ALREADY_RUNNING"
    publish.assert_not_called()


def test_unexpected_error_from_deadline_cannot_complete_the_flow(
    tmp_path, monkeypatch, time_machine
):
    time_machine.move_to("2026-11-20T22:46:00+08:00", tick=False)
    monkeypatch.setattr(close_session, "make_app_container", Mock())
    monkeypatch.setattr(close_session, "close_operations_root", lambda _: tmp_path)
    monkeypatch.setattr(
        close_session,
        "run_close_session",
        Mock(side_effect=RuntimeError("verifier unavailable")),
    )

    with pytest.raises(RuntimeError, match="verifier unavailable"):
        close_session.run_close_deadline("2026-11-20", morning=False)


@pytest.mark.pit
@pytest.mark.parametrize(
    ("due", "morning"),
    [("2026-12-03T22:45:00+08:00", False), ("2026-12-04T07:30:00+08:00", True)],
)
def test_prefect_deadline_uses_actual_clock_after_scheduled_start(
    due, morning, tmp_path, monkeypatch, time_machine
):
    planned = datetime.fromisoformat(due)
    time_machine.move_to(planned - timedelta(microseconds=431181), tick=False)
    day = date(2026, 12, 3)
    monkeypatch.setattr("prefect.runtime.flow_run.scheduled_start_time", planned)
    monkeypatch.setenv("DITTO_PUBLISH_A_SHARE_HISTORY", "true")
    monkeypatch.setattr(close_session, "make_app_container", Mock())
    monkeypatch.setattr(close_session, "close_operations_root", lambda _: tmp_path)
    monkeypatch.setattr(close_session, "resolve_previous_close", lambda *_: day)
    monkeypatch.setattr(close_session, "_close_recovery_days", lambda *_: [day])

    def close(trade_date, *, scheduled_cutoff):
        return ClosePublicationReceipt(
            trade_date=trade_date,
            status="skipped",
            checked_at=datetime.now(UTC),
        )

    publish = Mock(side_effect=close)
    monkeypatch.setattr(close_session, "run_close_session", publish)
    chart = Mock()
    monkeypatch.setattr(history_publication, "_publish_previous_chart", chart)

    def wait(seconds):
        assert seconds == pytest.approx(0.431181)
        publish.assert_not_called()
        time_machine.move_to(planned, tick=False)

    monkeypatch.setattr(history_publication, "sleep", wait)

    flow = history_publication.close_session_deadline_flow
    (outcome,) = getattr(flow, "fn", flow)(morning=morning)

    publish.assert_called_once_with(day, scheduled_cutoff=planned)
    checked_at = outcome["checked_at"]
    assert isinstance(checked_at, str)
    assert datetime.fromisoformat(checked_at) == planned
    # Only the morning check, dated by its scheduled day, finishes the chart an
    # incomplete evening receipt left behind.
    assert chart.call_args_list == ([call(date(2026, 12, 4))] if morning else [])


_MORNING, _CLOSE = date(2026, 12, 4), date(2026, 12, 3)
# The deployment's 07:30 in Shanghai, on the morning after the close.
_MORNING_START = datetime(2026, 12, 3, 23, 30, tzinfo=UTC)


def _morning_chart(monkeypatch, *, covered, error=None):
    """Wire the morning deadline to a chart covering ``covered``; return its state."""
    state = SimpleNamespace(covered=covered, published=[], closed=False)
    monkeypatch.setattr("prefect.runtime.flow_run.scheduled_start_time", _MORNING_START)
    monkeypatch.setenv("DITTO_PUBLISH_A_SHARE_HISTORY", "true")

    def run(through):
        if error is not None:
            raise error
        state.published.append(through)
        state.covered = through
        return "c" * 64

    def previous_close(_container, scheduled_day):
        state.scheduled = scheduled_day
        return _CLOSE

    chart = SimpleNamespace(published_through=lambda: state.covered, run=run)
    container = SimpleNamespace(
        get=lambda _service: chart,
        close=lambda: setattr(state, "closed", True),
    )
    monkeypatch.setattr(
        history_publication, "make_app_container", lambda **_: container
    )
    monkeypatch.setattr(history_publication, "resolve_previous_close", previous_close)
    monkeypatch.setattr(history_publication, "run_close_deadline", lambda *_, **__: [])
    return state


def _morning_deadline():
    flow = history_publication.close_session_deadline_flow
    getattr(flow, "fn", flow)(morning=True)


@pytest.mark.parametrize("covered", [None, date(2026, 12, 2)])
def test_morning_deadline_publishes_a_chart_that_is_behind(monkeypatch, covered):
    state = _morning_chart(monkeypatch, covered=covered)

    _morning_deadline()

    assert state.published == [_CLOSE]
    assert state.covered == _CLOSE
    assert state.scheduled == _MORNING
    assert state.closed


@pytest.mark.parametrize("covered", [_CLOSE, _MORNING])
def test_morning_deadline_leaves_a_chart_that_covers_the_close(monkeypatch, covered):
    state = _morning_chart(monkeypatch, covered=covered)

    _morning_deadline()

    assert state.published == []
    assert state.covered == covered
    assert state.closed


def test_failed_morning_chart_still_closes_its_container(monkeypatch):
    state = _morning_chart(
        monkeypatch, covered=None, error=RuntimeError("receipt incomplete")
    )

    with pytest.raises(RuntimeError, match="receipt incomplete"):
        _morning_deadline()
    assert state.closed


def test_morning_deadline_leaves_the_chart_where_close_publication_is_off(monkeypatch):
    state = _morning_chart(monkeypatch, covered=None)
    monkeypatch.setenv("DITTO_PUBLISH_A_SHARE_HISTORY", "false")

    _morning_deadline()

    assert state.published == []
    assert not state.closed


def test_readiness_reads_release_time_only_for_the_matching_version(
    tmp_path, monkeypatch
):
    day = date(2026, 11, 19)
    today = date(2026, 11, 20)
    published_at = datetime(2026, 11, 20, 7, 53, 50, 692000, tzinfo=UTC)
    monkeypatch.setattr(close_session, "make_app_container", Mock())
    monkeypatch.setattr(close_session, "close_operations_root", lambda _: tmp_path)
    monkeypatch.setattr(
        close_session, "read_close_margin", lambda *_: {"status": "calendar_missing"}
    )
    verifier = Mock()
    verifier.verify.return_value = EodReadinessReport(
        today, "open", published_at, (), ()
    )
    monkeypatch.setattr(
        close_session, "build_eod_readiness_verifier", lambda _: verifier
    )
    release = Mock(return_value=("a" * 64, day))
    monkeypatch.setattr(close_session, "latest_close_release", release)
    CloseSessionEvidence(tmp_path).write(
        ClosePublicationReceipt(
            trade_date=day,
            checked_at=published_at,
            status="published",
            data_version_id="a" * 64,
            published_at=published_at,
        )
    )

    report = close_session.read_close_session(today)
    assert report.last_available_release is not None
    assert report.last_available_release.published_at == published_at
    release.return_value = ("b" * 64, day)
    corrected = close_session.read_close_session(today)
    assert corrected.last_available_release is not None
    assert corrected.last_available_release.published_at is None

    def stock_revoked(version=None, **_):
        if version == "a" * 64:
            raise ValueError("revoked version")
        return "b" * 64, day

    release.side_effect = stock_revoked
    archived = close_session.read_close_session(day)
    assert archived.publication is not None
    assert archived.publication.status == "blocked"
    assert archived.publication.data_version_id == "a" * 64
    assert archived.publication.scope_issues == {
        FULL_A_SHARE_HISTORY: "VERSION_UNAVAILABLE",
        CLOSE_ETF_HISTORY: "SCOPE_RECEIPT_MISSING",
    }
    assert archived.last_available_release is not None
    assert archived.last_available_release.data_version_id == "b" * 64


def test_home_receipts_check_exact_versions_and_preserve_missing_scope(tmp_path):
    day = date(2026, 11, 19)
    now = datetime(2026, 11, 21, tzinfo=UTC)
    version = "a" * 64
    store = CloseSessionEvidence(tmp_path)
    receipt = ClosePublicationReceipt(
        trade_date=day,
        checked_at=now,
        status="published",
        data_version_id=version,
    )
    store.write(receipt)
    verifications = Mock()
    verifications.current_versions.return_value = {FULL_A_SHARE_HISTORY: version}
    verifications.read.return_value = CloseReleaseVerification(
        data_version_id=version,
        trade_date=day,
        scope_key=FULL_A_SHARE_HISTORY,
        verified_at=now,
        objects={"b" * 64: 1},
    )

    publication, stock, etf, verified_at = close_session._read_verified_releases(
        store, verifications, receipt
    )
    assert publication is not None
    assert publication.scope_issues == {CLOSE_ETF_HISTORY: "SCOPE_RECEIPT_MISSING"}
    assert verified_at == {FULL_A_SHARE_HISTORY: now}
    assert stock is not None
    assert stock.data_version_id == version
    assert stock.verified_at == now
    assert etf is None
    verifications.read.assert_called_once_with(version, FULL_A_SHARE_HISTORY)

    verifications.read.side_effect = ValueError("version revoked")
    publication, stock, _, verified_at = close_session._read_verified_releases(
        store, verifications, receipt
    )
    assert publication is not None
    assert publication.scope_issues == {
        FULL_A_SHARE_HISTORY: "VERSION_UNAVAILABLE",
        CLOSE_ETF_HISTORY: "SCOPE_RECEIPT_MISSING",
    }
    assert stock is None
    assert not verified_at


def test_new_observation_of_same_bytes_recovers_after_failed_refresh(tmp_path):
    store = CloseSessionEvidence(tmp_path)
    day = date(2026, 11, 19)
    first = datetime(2026, 11, 19, 14, tzinfo=UTC)
    original = CloseAdjustmentReceipt(
        trade_date=day,
        status="consistent",
        rule_version="fixture",
        primary_window_start=day - timedelta(days=40),
        primary_cutoff=first,
        fuyao_sha256="a" * 64,
        fuyao_observed_at=first,
        completed_at=first,
    )
    failed_at = first + timedelta(minutes=1)
    failed = original.model_copy(
        update={
            "status": "secondary_unavailable",
            "fuyao_sha256": None,
            "fuyao_observed_at": None,
            "primary_cutoff": failed_at,
            "completed_at": failed_at,
        }
    )
    later = first + timedelta(minutes=2)
    recovered = original.model_copy(
        update={
            "fuyao_observed_at": later,
            "primary_cutoff": later,
            "completed_at": later,
        }
    )

    assert store.record_adjustment(original) == original
    assert store.record_adjustment(failed, attempt_id="second-attempt") == failed
    assert store.record_adjustment(recovered) == recovered
    assert store.record_adjustment(recovered) == recovered
    assert CloseSessionEvidence(tmp_path).adjustments(day) == [
        original,
        failed,
        recovered,
    ]


@pytest.mark.parametrize("should_repair", [True, False])
def test_close_repair_handles_dividend_when_core_is_ready(monkeypatch, should_repair):
    day = date(2026, 11, 23)
    friday = date(2026, 11, 20)
    saturday = date(2026, 11, 21)
    checked = datetime(2026, 11, 23, 14, tzinfo=UTC)
    core = EodReadinessReport(
        day, "open", checked, (EodDatasetReadiness("stock_daily", ready=True),), ()
    )
    verifier = Mock()
    verifier.repairable_dividend_days.return_value = (
        (saturday, day) if should_repair else ()
    )
    monkeypatch.setattr(ingestion, "build_eod_readiness_verifier", lambda _: verifier)
    container = Mock()
    log = container.get.return_value.get_log
    log.return_value = None
    coordinator = Mock()
    monkeypatch.setattr(
        ingestion,
        "create_ingestion_bundle",
        lambda **_: nullcontext(SimpleNamespace(coordinator=coordinator)),
    )

    assert core.status == "ready"
    repaired = ingestion.repair_missing_close_inputs(container, core, 3, friday)
    verifier.repairable_dividend_days.assert_called_once_with(
        saturday, day, latest_log=log, max_attempts=3
    )
    assert repaired == (("dividend",) if should_repair else ())
    assert coordinator.ingest_date.call_args_list == (
        [
            call("dividend", "2026-11-21", force=True),
            call("dividend", "2026-11-23", force=True),
        ]
        if should_repair
        else []
    )


@pytest.mark.parametrize("etf_limits_pending", [True, False])
def test_close_repairs_etf_limits_separately_from_qualified_stock(
    monkeypatch, etf_limits_pending
):
    day = date(2026, 11, 23)
    checked = datetime(2026, 11, 23, 14, tzinfo=UTC)
    report = EodReadinessReport(
        day, "open", checked, (EodDatasetReadiness("stock_daily", ready=True),), ()
    )
    container = Mock()
    container.get.return_value.get_log.return_value = None
    coordinator = Mock()
    monkeypatch.setattr(
        ingestion,
        "create_ingestion_bundle",
        lambda **_: nullcontext(SimpleNamespace(coordinator=coordinator)),
    )
    repaired = ingestion.repair_missing_close_inputs(
        container, report, 3, stock_current=True, etf_limits_pending=etf_limits_pending
    )
    assert repaired == (("etf_limit",) if etf_limits_pending else ())
    if etf_limits_pending:
        coordinator.ingest_date.assert_called_once_with(
            "etf_limit", str(day), force=True
        )
    else:
        coordinator.ingest_date.assert_not_called()


@pytest.mark.parametrize(
    ("provider_code", "pending"),
    [("EMPTY_DATA_UNEXPECTED", True), ("SOURCE_PERMISSION_DENIED", False)],
)
def test_close_reports_permanent_etf_limit_failure(provider_code, pending):
    trade_date = "2026-12-02"
    publisher = Mock()
    publisher.run_scope.side_effect = AppBuilderError(
        "ETF limits missing",
        details={"missing_etf_limit_day": trade_date, "close_inputs_pending": True},
    )
    container = Mock()
    log = container.get.return_value.get_log
    log.return_value = SimpleNamespace(error_code=provider_code)
    with pytest.raises(AppBuilderError) as raised:
        ingestion._publish_close_scope(
            container, publisher, trade_date, CLOSE_ETF_HISTORY, Mock()
        )
    assert raised.value.details["close_inputs_pending"] is pending
    assert (provider_code in str(raised.value)) is not pending
    log.assert_called_once_with("etf_limit", "tushare", trade_date)
