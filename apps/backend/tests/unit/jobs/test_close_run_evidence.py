"""Run evidence folds wall-clock overlaps independently of the caller."""

from datetime import UTC, date, datetime, timedelta
from uuid import uuid4

from ditto_apps.jobs.close_run_evidence import (
    _local_sessions,
    project_flow_run,
    summarize_request_intervals,
)
from ditto_apps.models.close_session import CloseMailReceipt
from prefect.client.schemas.objects import FlowRun


def test_provider_overlap_and_missing_end_remain_separate():
    start = datetime(2026, 11, 19, 13, 55, tzinfo=UTC)

    def attempt(identifier, entrypoint, began, finished=None, outcome=None):
        return {
            "request_id": identifier,
            "entrypoint": entrypoint,
            "source": "tushare",
            "event": "provider_request_start"
            if finished is None
            else "provider_request_end",
            "started_at": (start + timedelta(seconds=began)).isoformat(),
            "ended_at": None
            if finished is None
            else (start + timedelta(seconds=finished)).isoformat(),
            "outcome": outcome,
        }

    result = summarize_request_intervals(
        [
            attempt("a", "cli", 0),
            attempt("a", "cli", 0, 3, "response"),
            attempt("b", "prefect", 1, 4, "timeout"),
            attempt("c", "prefect", 3, 5, "http_error"),
            attempt("d", "cli", 0),
        ],
        start=start,
        end=start + timedelta(seconds=5),
    )
    assert result == {
        "tushare": {
            "attempts": 4,
            "measured": 3,
            "failed": 2,
            "peak_observed": 2,
            "timeouts": 1,
            "rate_limited": 0,
            "unknown_ends": 1,
        }
    }


def test_close_log_export_retains_correlation_without_sensitive_extras(tmp_path):
    from ditto_apps.close_events import close_event_scope
    from ditto_apps.jobs.close_run_evidence import load_close_events
    from ditto_platform.foundation import logger

    other = tmp_path / "other"
    with close_event_scope(other):
        pass
    with (
        close_event_scope(tmp_path),
        logger.contextualize(entrypoint="cli", ingestion_attempt_id="attempt"),
    ):
        logger.info(
            "Test request",
            event="provider_request_end",
            source="tushare",
            request_id="one",
            endpoint="daily",
            authorization="private",
        )
    (event,) = load_close_events(tuple(tmp_path.glob("*.jsonl")))
    recorded_at = event.pop("recorded_at")
    assert isinstance(recorded_at, str)
    assert datetime.fromisoformat(recorded_at).tzinfo is not None
    assert event == {
        "event": "provider_request_end",
        "source": "tushare",
        "request_id": "one",
        "endpoint": "daily",
        "entrypoint": "cli",
        "ingestion_attempt_id": "attempt",
    }


def test_flow_projection_separates_configured_version_and_observed_worker() -> None:
    deployment = uuid4()
    run = FlowRun(
        flow_id=uuid4(),
        deployment_id=deployment,
        deployment_version="queued-plan",
        flow_version="prefect-flow",
    )
    pending = project_flow_run(run, [], [])
    assert pending["deployment_id"] == deployment
    assert pending["prefect_flow_version"] == "prefect-flow"
    assert pending["queued_deployment_version"] == "queued-plan"
    assert pending["observed_code_revisions"] == []
    sample = {
        "event": "canonical_publication_batch_committed",
        "code_revision": "a" * 40,
        "trade_date": "2026-11-23",
        "commit_seconds": 0.04,
    }
    observed = project_flow_run(run, [], [sample])
    assert observed["observed_code_revisions"] == ["a" * 40]
    assert observed["observed_trade_dates"] == ["2026-11-23"]
    assert observed["stages"] == [sample]

    # local-095 T1：修补汇总是夜链留证的一部分，阻断夜也靠它读到隔离与预算
    summary = {
        "event": "repair_nightly_summary",
        "history_debt": 2,
        "isolated_count": 3,
        "isolated_skipped": 1,
        "pending_beyond_budget": 0,
        "max_nights_since_first_attempt": 5,
    }
    assert project_flow_run(run, [], [summary])["stages"] == [summary]


def test_local_session_bad_publication_does_not_hide_notification_evidence(tmp_path):
    day = date(2026, 11, 23)
    root = tmp_path / "operations" / "close-session"
    mail_root = root / "mail" / day.isoformat()
    mail_root.mkdir(parents=True)
    receipt = CloseMailReceipt(
        event="overdue",
        message_id="example",
        checked_at=datetime.now(UTC),
        status="not_configured",
    )
    (mail_root / "overdue.json").write_text(receipt.model_dump_json())
    (root / f"{day}.json").write_text("corrupt")
    (session,) = _local_sessions(tmp_path, day, day)
    assert session["unreadable"] == ["publication"]
    assert session["mail_overdue"] == receipt.model_dump(mode="json")
    assert session["deadlines"] == []
