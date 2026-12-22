"""Unit tests for TwelveDataClient (G8A)."""

from __future__ import annotations

import logging
from datetime import date

import httpx
import polars as pl
import pytest
from ditto_data.sources.base import SourceAuthenticationError, SourceFetchError
from ditto_data.sources.twelvedata import (
    DEFAULT_DAILY_CREDIT_LIMIT,
    DEFAULT_MIN_REQUEST_INTERVAL_SECONDS,
    TWELVEDATA_BASE_URL,
    TwelveDataClient,
)


@pytest.mark.unit
class TestTwelveDataClient:
    """TwelveDataClient quota guard, graceful degradation, and 100% key redaction."""

    def test_defaults_protect_free_tier_limits(self) -> None:
        assert pytest.approx(10.0) == DEFAULT_MIN_REQUEST_INTERVAL_SECONDS
        assert DEFAULT_DAILY_CREDIT_LIMIT == 700

    def test_unconfigured_key_skips_gracefully_with_zero_http_calls(
        self, respx_mock
    ) -> None:
        route = respx_mock.get(f"{TWELVEDATA_BASE_URL}/time_series").mock(
            return_value=httpx.Response(200, json={"values": []})
        )
        with TwelveDataClient(api_key="", min_request_interval=0.0) as client:
            assert client.is_configured is False
            result = client.fetch_daily_bars(
                "USD/CNH",
                start_date=date(2026, 1, 1),
                end_date=date(2026, 1, 5),
            )

        assert route.call_count == 0
        assert result.frame.is_empty()
        assert result.degraded_reason == "twelvedata_api_key_unconfigured"
        assert result.credits_consumed == 0

    def test_fetch_daily_bars_parses_ascending_ohlc_and_uses_auth_header(
        self, respx_mock
    ) -> None:
        secret = "td-live-secret-999"
        route = respx_mock.get(f"{TWELVEDATA_BASE_URL}/time_series").mock(
            return_value=httpx.Response(
                200,
                json={
                    "meta": {"symbol": "USD/CNH", "interval": "1day"},
                    "values": [
                        {
                            "datetime": "2026-01-05",
                            "open": "7.2100",
                            "high": "7.2300",
                            "low": "7.2000",
                            "close": "7.2250",
                        },
                        {
                            "datetime": "2026-01-02",
                            "open": "7.1900",
                            "high": "7.2150",
                            "low": "7.1850",
                            "close": "7.2100",
                        },
                    ],
                    "status": "ok",
                },
            )
        )

        with TwelveDataClient(api_key=secret, min_request_interval=0.0) as client:
            assert client.is_configured is True
            result = client.fetch_daily_bars(
                "USD/CNH",
                start_date=date(2026, 1, 1),
                end_date=date(2026, 1, 5),
            )
            assert client.daily_credits_used == 1
            assert client.daily_credits_remaining == DEFAULT_DAILY_CREDIT_LIMIT - 1

        assert route.call_count == 1
        req = route.calls[0].request
        assert req.headers.get("authorization") == f"apikey {secret}"
        assert "apikey" not in str(req.url)
        assert result.degraded_reason is None
        assert result.credits_consumed == 1
        assert result.frame.height == 2
        assert result.frame.schema["trade_date"] == pl.Date
        assert result.frame["trade_date"].to_list() == [
            date(2026, 1, 2),
            date(2026, 1, 5),
        ]
        assert result.frame["close"].to_list() == [7.21, 7.225]

    def test_daily_hard_quota_triggers_deterministic_degrade_and_resets_next_day(
        self, respx_mock
    ) -> None:
        current_day = [date(2026, 1, 5)]
        route = respx_mock.get(f"{TWELVEDATA_BASE_URL}/time_series").mock(
            return_value=httpx.Response(
                200,
                json={
                    "status": "ok",
                    "values": [
                        {
                            "datetime": "2026-01-05",
                            "open": "2650.0",
                            "high": "2670.0",
                            "low": "2640.0",
                            "close": "2660.0",
                        }
                    ],
                },
            )
        )

        with TwelveDataClient(
            api_key="td-quota-key",
            min_request_interval=0.0,
            daily_credit_limit=2,
            today_fn=lambda: current_day[0],
        ) as client:
            r1 = client.fetch_daily_bars(
                "XAU/USD", start_date=date(2026, 1, 1), end_date=date(2026, 1, 5)
            )
            r2 = client.fetch_daily_bars(
                "XAG/USD", start_date=date(2026, 1, 1), end_date=date(2026, 1, 5)
            )
            r3 = client.fetch_daily_bars(
                "USD/CNH", start_date=date(2026, 1, 1), end_date=date(2026, 1, 5)
            )
            assert r1.degraded_reason is None
            assert r2.degraded_reason is None
            assert r3.frame.is_empty()
            assert r3.degraded_reason == "twelvedata_daily_quota_exhausted"
            assert route.call_count == 2

            # Next UTC calendar day resets local credit counter.
            current_day[0] = date(2026, 1, 6)
            r4 = client.fetch_daily_bars(
                "USD/CNH", start_date=date(2026, 1, 1), end_date=date(2026, 1, 6)
            )
            assert r4.degraded_reason is None
            assert route.call_count == 3

    def test_http_429_and_json_429_degrade_gracefully_without_crashing(
        self, respx_mock
    ) -> None:
        respx_mock.get(f"{TWELVEDATA_BASE_URL}/time_series").mock(
            side_effect=[
                httpx.Response(429),
                httpx.Response(
                    200,
                    json={
                        "code": 429,
                        "message": "You have run out of API credits for the day.",
                        "status": "error",
                    },
                ),
            ]
        )
        with TwelveDataClient(api_key="td-key", min_request_interval=0.0) as client:
            r1 = client.fetch_daily_bars(
                "USD/CNH", start_date=date(2026, 1, 1), end_date=date(2026, 1, 5)
            )
            r2 = client.fetch_daily_bars(
                "USD/CNY", start_date=date(2026, 1, 1), end_date=date(2026, 1, 5)
            )
        assert r1.frame.is_empty()
        assert r1.degraded_reason == "twelvedata_rate_limited"
        assert r2.frame.is_empty()
        assert r2.degraded_reason == "twelvedata_daily_quota_exhausted"

    def test_api_key_redacted_in_exceptions_and_httpx_logs(self, respx_mock) -> None:
        token_value = "SUPER_SECRET_TD_KEY_XYZ123"
        respx_mock.get(f"{TWELVEDATA_BASE_URL}/time_series").mock(
            side_effect=[
                httpx.ConnectError(
                    f"failed calling https://api.twelvedata.com/time_series?apikey={token_value}"
                ),
                httpx.Response(
                    401,
                    json={
                        "code": 401,
                        "message": f"Invalid apikey {token_value} provided",
                        "status": "error",
                    },
                ),
            ]
        )

        with TwelveDataClient(api_key=token_value, min_request_interval=0.0) as client:
            with pytest.raises(SourceFetchError) as fetch_exc:
                client.fetch_daily_bars(
                    "USD/CNH",
                    start_date=date(2026, 1, 1),
                    end_date=date(2026, 1, 2),
                )
            assert token_value not in str(fetch_exc.value)
            assert token_value not in repr(fetch_exc.value.details)
            assert "<redacted>" in str(fetch_exc.value.details.get("original_error"))

            with pytest.raises(SourceAuthenticationError) as auth_exc:
                client.fetch_daily_bars(
                    "USD/CNH",
                    start_date=date(2026, 1, 1),
                    end_date=date(2026, 1, 2),
                )
            assert token_value not in str(auth_exc.value)
            assert token_value not in repr(auth_exc.value.details)

            # Verify installed httpx logger filter scrubs raw apikey query param.
            httpx_logger = logging.getLogger("httpx")
            redaction_filters = [
                f for f in httpx_logger.filters if isinstance(f, logging.Filter)
            ]
            assert redaction_filters
            record = logging.LogRecord(
                name="httpx",
                level=logging.INFO,
                pathname=__file__,
                lineno=1,
                msg="HTTP Request: GET https://api.twelvedata.com/time_series?apikey=%s",
                args=("dummy-td-token-001",),
                exc_info=None,
            )
            for flt in redaction_filters:
                assert flt.filter(record)
            rendered = record.getMessage()
            assert "dummy-td-token-001" not in rendered
            assert "<redacted>" in rendered

            direct_record = logging.LogRecord(
                name="httpx",
                level=logging.INFO,
                pathname=__file__,
                lineno=2,
                msg="GET https://api.twelvedata.com/time_series?apikey=dummy-td-token-002",
                args=(),
                exc_info=None,
            )
            for flt in redaction_filters:
                assert flt.filter(direct_record)
            assert "dummy-td-token-002" not in direct_record.getMessage()
            assert "<redacted>" in direct_record.getMessage()

    def test_rejects_paid_locked_global_index_symbols_with_zero_http_calls(
        self, respx_mock
    ) -> None:
        """Spec red-line: Twelve Data Free REST forbids paid-locked global indices."""
        from ditto_data.sources.base import SourceConfigurationError

        route = respx_mock.get(f"{TWELVEDATA_BASE_URL}/time_series").mock(
            return_value=httpx.Response(200, json={"values": []})
        )
        with (
            TwelveDataClient(api_key="td-key", min_request_interval=0.0) as client,
            pytest.raises(SourceConfigurationError, match="unsupported/paid"),
        ):
            client.fetch_daily_bars(
                "SPX", start_date=date(2026, 1, 1), end_date=date(2026, 1, 5)
            )
        assert route.call_count == 0

    def test_scrubs_secret_crossing_char_300_and_latches_daily_429_quota(
        self, respx_mock
    ) -> None:
        """F9 regression: secret past offset 290 redacted & HTTP 429 daily latches."""
        secret = "SUPER_SECRET_TD_KEY_XYZ123"
        padded_body = ("x" * 290) + secret + " trailing error"
        route = respx_mock.get(f"{TWELVEDATA_BASE_URL}/time_series").mock(
            side_effect=[
                httpx.Response(500, text=padded_body),
                httpx.Response(
                    429,
                    json={
                        "code": 429,
                        "message": "Daily API credits exhausted for the day.",
                        "status": "error",
                    },
                ),
            ]
        )
        with TwelveDataClient(api_key=secret, min_request_interval=0.0) as client:
            with pytest.raises(SourceFetchError) as exc_info:
                client.fetch_daily_bars(
                    "USD/CNH", start_date=date(2026, 1, 1), end_date=date(2026, 1, 5)
                )
            detail = str(exc_info.value.details.get("original_error"))
            assert secret not in detail
            assert secret[:10] not in detail
            assert "<redacted>" in detail

            r_daily = client.fetch_daily_bars(
                "USD/CNH", start_date=date(2026, 1, 1), end_date=date(2026, 1, 5)
            )
            assert r_daily.degraded_reason == "twelvedata_daily_quota_exhausted"
            assert client.daily_credits_remaining == 0

            # Subsequent same-day call must short-circuit with 0 additional HTTP calls.
            r_short = client.fetch_daily_bars(
                "EUR/USD", start_date=date(2026, 1, 1), end_date=date(2026, 1, 5)
            )
            assert r_short.degraded_reason == "twelvedata_daily_quota_exhausted"
            assert route.call_count == 2

    def test_fetch_daily_bars_paginates_when_page_hits_outputsize(
        self, respx_mock
    ) -> None:
        """F5 regression: paginates across outputsize boundary without truncation."""
        route = respx_mock.get(f"{TWELVEDATA_BASE_URL}/time_series").mock(
            side_effect=[
                httpx.Response(
                    200,
                    json={
                        "status": "ok",
                        "values": [
                            {
                                "datetime": "2026-01-02",
                                "open": "7.2",
                                "high": "7.3",
                                "low": "7.1",
                                "close": "7.25",
                            },
                            {
                                "datetime": "2026-01-03",
                                "open": "7.25",
                                "high": "7.35",
                                "low": "7.2",
                                "close": "7.3",
                            },
                        ],
                    },
                ),
                httpx.Response(
                    200,
                    json={
                        "status": "ok",
                        "values": [
                            {
                                "datetime": "2026-01-05",
                                "open": "7.3",
                                "high": "7.4",
                                "low": "7.25",
                                "close": "7.35",
                            }
                        ],
                    },
                ),
            ]
        )
        with TwelveDataClient(api_key="td-key", min_request_interval=0.0) as client:
            res = client.fetch_daily_bars(
                "USD/CNH",
                start_date=date(2026, 1, 2),
                end_date=date(2026, 1, 5),
                outputsize=2,
            )
        assert route.call_count == 2
        assert res.credits_consumed == 2
        assert res.frame["trade_date"].to_list() == [
            date(2026, 1, 2),
            date(2026, 1, 3),
            date(2026, 1, 5),
        ]

    def test_error_payloads_malformed_rows_and_edge_cases(self, respx_mock) -> None:
        with TwelveDataClient(api_key="td-key", min_request_interval=0.0) as client:
            # end_date < start_date short-circuits with 0 HTTP calls.
            empty = client.fetch_daily_bars(
                "USD/CNH",
                start_date=date(2026, 1, 10),
                end_date=date(2026, 1, 5),
            )
            assert empty.frame.is_empty()
            assert empty.credits_consumed == 0

            # Non-JSON 200 body.
            respx_mock.get(f"{TWELVEDATA_BASE_URL}/time_series").mock(
                return_value=httpx.Response(200, text="<html>oops</html>")
            )
            with pytest.raises(SourceFetchError, match="non-JSON"):
                client.fetch_daily_bars(
                    "USD/CNH", start_date=date(2026, 1, 1), end_date=date(2026, 1, 5)
                )

            # Non-dict JSON root.
            respx_mock.get(f"{TWELVEDATA_BASE_URL}/time_series").mock(
                return_value=httpx.Response(200, json=["bad"])
            )
            with pytest.raises(SourceFetchError, match="unexpected JSON root"):
                client.fetch_daily_bars(
                    "USD/CNH", start_date=date(2026, 1, 1), end_date=date(2026, 1, 5)
                )

            # JSON error 401 and generic JSON error 500.
            respx_mock.get(f"{TWELVEDATA_BASE_URL}/time_series").mock(
                side_effect=[
                    httpx.Response(
                        200,
                        json={
                            "status": "error",
                            "code": 401,
                            "message": "bad key",
                        },
                    ),
                    httpx.Response(
                        200,
                        json={
                            "status": "error",
                            "code": 500,
                            "message": "internal boom",
                        },
                    ),
                ]
            )
            with pytest.raises(SourceAuthenticationError):
                client.fetch_daily_bars(
                    "USD/CNH", start_date=date(2026, 1, 1), end_date=date(2026, 1, 5)
                )
            with pytest.raises(SourceFetchError, match="internal boom"):
                client.fetch_daily_bars(
                    "USD/CNH", start_date=date(2026, 1, 1), end_date=date(2026, 1, 5)
                )

            # Malformed / non-dict / out-of-range / non-numeric rows dropped cleanly.
            respx_mock.get(f"{TWELVEDATA_BASE_URL}/time_series").mock(
                return_value=httpx.Response(
                    200,
                    json={
                        "status": "ok",
                        "values": [
                            "not-a-dict",
                            {"datetime": None},
                            {"datetime": "short"},
                            {"datetime": "2026-99-99"},
                            {
                                "datetime": "2026-01-10",
                                "open": "7",
                                "high": "7",
                                "low": "7",
                                "close": "7",
                            },
                            {
                                "datetime": "2026-01-02",
                                "open": "bad",
                                "high": "7",
                                "low": "7",
                                "close": "7",
                            },
                            {
                                "datetime": "2026-01-02",
                                "open": True,
                                "high": "7",
                                "low": "7",
                                "close": "7",
                            },
                        ],
                    },
                )
            )
            res = client.fetch_daily_bars(
                "USD/CNH", start_date=date(2026, 1, 1), end_date=date(2026, 1, 5)
            )
            assert res.frame.is_empty()
            assert res.credits_consumed == 1

            # Empty values list also yields empty frame.
            respx_mock.get(f"{TWELVEDATA_BASE_URL}/time_series").mock(
                return_value=httpx.Response(200, json={"status": "ok", "values": []})
            )
            res_empty = client.fetch_daily_bars(
                "USD/CNH", start_date=date(2026, 1, 1), end_date=date(2026, 1, 5)
            )
            assert res_empty.frame.is_empty()

    def test_pagination_exceeds_max_pages_raises_source_fetch_error(
        self, respx_mock
    ) -> None:
        day_counter = [1]

        def _page(_request: httpx.Request) -> httpx.Response:
            d = date(2026, 1, day_counter[0])
            day_counter[0] += 1
            return httpx.Response(
                200,
                json={
                    "status": "ok",
                    "values": [
                        {
                            "datetime": d.isoformat(),
                            "open": "7.2",
                            "high": "7.3",
                            "low": "7.1",
                            "close": "7.25",
                        }
                    ],
                },
            )

        respx_mock.get(f"{TWELVEDATA_BASE_URL}/time_series").mock(side_effect=_page)
        with (
            TwelveDataClient(api_key="td-key", min_request_interval=0.0) as client,
            pytest.raises(SourceFetchError, match="exceeded"),
        ):
            client.fetch_daily_bars(
                "USD/CNH",
                start_date=date(2026, 1, 1),
                end_date=date(2026, 1, 25),
                outputsize=1,
            )
