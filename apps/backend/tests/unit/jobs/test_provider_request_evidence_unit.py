"""A failed provider request leaves its cause in the exported close evidence.

The 2026-11-23 outage took a day to diagnose because close events recorded only
``request_error``: the exception text existed in memory and nowhere else.
"""

from pathlib import Path

import httpx
import pytest
from ditto_apps.close_events import close_event_scope
from ditto_apps.jobs.close_run_evidence import load_close_events
from ditto_data.sources.http_evidence import observe_provider_request
from ditto_platform.foundation import logger


def _end_event(log_root: Path) -> dict[str, object]:
    (event,) = [
        event
        for event in load_close_events(tuple(log_root.glob("*.jsonl")))
        if event["event"] == "provider_request_end"
    ]
    event.pop("recorded_at")
    for key in ("started_at", "ended_at", "duration_seconds", "request_id"):
        event.pop(key)
    return event


def test_failed_request_records_its_cause(tmp_path: Path) -> None:
    def refuse() -> httpx.Response:
        raise httpx.ConnectError(
            "[Errno 8] nodename nor servname provided, or not known"
        )

    with (
        close_event_scope(tmp_path),
        pytest.raises(httpx.ConnectError),
    ):
        observe_provider_request("tushare", "margin_detail", refuse)

    assert _end_event(tmp_path) == {
        "event": "provider_request_end",
        "source": "tushare",
        "endpoint": "margin_detail",
        "outcome": "request_error",
        "failure_type": "ConnectError",
        "failure_detail": "[Errno 8] nodename nor servname provided, or not known",
    }


def test_timeout_names_its_subclass(tmp_path: Path) -> None:
    def stall() -> httpx.Response:
        raise httpx.ReadTimeout("timed out")

    with (
        close_event_scope(tmp_path),
        pytest.raises(httpx.ReadTimeout),
    ):
        observe_provider_request("fred", "series/observations", stall)

    event = _end_event(tmp_path)
    assert event["outcome"] == "timeout"
    assert event["failure_type"] == "ReadTimeout"


def test_cause_text_loses_url_query_strings_and_user_info(tmp_path: Path) -> None:
    def leak() -> httpx.Response:
        raise httpx.InvalidURL(
            "Invalid URL 'https://host.invalid/fred/series?api_key=SECRET_KEY&file=x': "
            "proxy http://proxy-user:SECRET_PASS@127.0.0.1:7897"
        )

    with (
        close_event_scope(tmp_path),
        pytest.raises(httpx.InvalidURL),
    ):
        observe_provider_request("fred", "series/observations", leak)

    event = _end_event(tmp_path)
    assert event["failure_type"] == "InvalidURL"
    assert "SECRET_KEY" not in str(event)
    assert "SECRET_PASS" not in str(event)
    assert event["failure_detail"] == (
        "Invalid URL 'https://host.invalid/fred/series?<redacted>': "
        "proxy http://<redacted>@127.0.0.1:7897"
    )


def test_successful_request_has_no_cause(tmp_path: Path) -> None:
    with close_event_scope(tmp_path):
        response = observe_provider_request(
            "tushare", "trade_cal", lambda: httpx.Response(200, json={"code": 0})
        )

    assert response.status_code == 200
    event = _end_event(tmp_path)
    assert event["outcome"] == "response"
    assert event["status_code"] == 200
    assert "failure_type" not in event
    assert "failure_detail" not in event


@pytest.mark.parametrize("detail", ["<b>kept</b>", "<redacted>kept</redacted>"])
def test_angle_brackets_in_a_field_never_drop_or_change_the_event(
    tmp_path: Path, detail: str
) -> None:
    # The sink hands its record to Loguru as a format string, which reads
    # "<word>" as a color tag: an unknown one dropped the whole event and a
    # known one such as <b> was stripped from the stored text.
    with (
        close_event_scope(tmp_path),
        logger.contextualize(event="ingestion_attempt_end"),
    ):
        logger.info("Attempt ended", outcome="error", failure_detail=detail)

    (event,) = load_close_events(tuple(tmp_path.glob("*.jsonl")))
    assert event["failure_detail"] == detail
