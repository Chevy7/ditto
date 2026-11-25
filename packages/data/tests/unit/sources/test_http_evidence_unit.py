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
