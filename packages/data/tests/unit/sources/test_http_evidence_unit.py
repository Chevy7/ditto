"""The provider request observer records a failure's cause, never its credentials."""

import httpx
import pytest
from ditto_data.sources.http_evidence import observe_provider_request
from ditto_platform.foundation import logger


@pytest.fixture
def request_ends():
    """Collect the ``extra`` of every close event the observer emits."""
    records: list[dict[str, object]] = []
    sink_id = logger.add(lambda message: records.append(dict(message.record["extra"])))
    yield records
    logger.remove(sink_id)


def _ended(records: list[dict[str, object]]) -> dict[str, object]:
    return next(
        record for record in records if record["event"] == "provider_request_end"
    )


def test_long_cause_is_cut_at_300_characters(request_ends) -> None:
    def fail() -> httpx.Response:
        raise httpx.ConnectError("x" * 1000)

    with pytest.raises(httpx.ConnectError):
        observe_provider_request("tushare", "daily", fail)

    assert _ended(request_ends)["failure_detail"] == "x" * 300


def test_only_url_query_strings_and_user_info_are_redacted(request_ends) -> None:
    def fail() -> httpx.Response:
        raise httpx.InvalidURL(
            "why? because of https://host.invalid/path?api_key=SECRET_KEY and"
            " //proxy-user:SECRET_PASS@127.0.0.1:7897"
        )

    with pytest.raises(httpx.InvalidURL):
        observe_provider_request("fred", "series", fail)

    detail = _ended(request_ends)["failure_detail"]
    assert detail == (
        "why? because of https://host.invalid/path?<redacted> and"
        " //<redacted>@127.0.0.1:7897"
    )


def test_unencodable_cause_text_still_produces_the_record(request_ends) -> None:
    def fail() -> httpx.Response:
        raise httpx.ReadError("bad '\udcff' byte")

    with pytest.raises(httpx.ReadError):
        observe_provider_request("tushare", "daily", fail)

    assert _ended(request_ends)["failure_detail"] == "bad '\ufffd' byte"


def test_success_emits_single_debug_event_preserving_inbound_request_id() -> None:
    """2xx provider call emits 1 DEBUG wide event preserving inbound request_id."""
    records: list[dict[str, object]] = []
    sink_id = logger.add(
        lambda message: records.append(
            {
                "level": message.record["level"].name,
                "extra": dict(message.record["extra"]),
            }
        ),
        level="DEBUG",
    )
    try:
        with logger.contextualize(request_id="inbound-req-123"):
            response = observe_provider_request(
                "tushare",
                "daily",
                lambda: httpx.Response(200, json={"ok": True}),
            )
    finally:
        logger.remove(sink_id)

    assert response.status_code == 200
    assert len(records) == 1
    entry = records[0]
    assert entry["level"] == "DEBUG"
    extra = entry["extra"]
    assert isinstance(extra, dict)
    assert extra["event"] == "provider_request_end"
    assert extra["request_id"] == "inbound-req-123"
    assert isinstance(extra.get("provider_request_id"), str)
    assert extra["provider_request_id"] != "inbound-req-123"
    assert isinstance(extra.get("duration_ms"), float)
    assert "duration_seconds" not in extra


def test_http_error_and_exception_emit_warning_level() -> None:
    """Non-2xx responses and transport exceptions emit WARNING level wide events."""
    records: list[dict[str, object]] = []
    sink_id = logger.add(
        lambda message: records.append(
            {
                "level": message.record["level"].name,
                "extra": dict(message.record["extra"]),
            }
        ),
        level="DEBUG",
    )
    try:
        observe_provider_request(
            "tushare",
            "daily",
            lambda: httpx.Response(429, text="rate limited"),
        )
        with pytest.raises(httpx.TimeoutException):
            observe_provider_request(
                "tushare",
                "daily",
                lambda: (_ for _ in ()).throw(httpx.TimeoutException("timed out")),
            )
    finally:
        logger.remove(sink_id)

    assert len(records) == 2
    assert all(r["level"] == "WARNING" for r in records)
    extra0 = records[0]["extra"]
    extra1 = records[1]["extra"]
    assert isinstance(extra0, dict)
    assert isinstance(extra1, dict)
    assert extra0["outcome"] == "http_error"
    assert extra1["outcome"] == "timeout"
