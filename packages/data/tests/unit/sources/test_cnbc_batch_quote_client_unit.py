"""Unit tests for CnbcBatchQuoteClient (G8A)."""

from __future__ import annotations

from datetime import UTC, datetime

import httpx
import pytest
from ditto_data.sources.base import SourceFetchError
from ditto_data.sources.cnbc import CNBC_QUOTE_BASE_URL, CnbcBatchQuoteClient


@pytest.mark.unit
class TestCnbcBatchQuoteClient:
    """CnbcBatchQuoteClient pipe-batch request, numeric/yield/time parsing & errors."""

    def test_fetch_batch_quotes_single_pipe_request_and_parsing(
        self, respx_mock
    ) -> None:
        payload = {
            "FormattedQuoteResult": {
                "FormattedQuote": [
                    {
                        "symbol": ".DXY",
                        "name": "US Dollar Index",
                        "last": "106.42",
                        "change": "+0.32",
                        "change_pct": "+0.30%",
                        "high": "106.60",
                        "low": "106.05",
                        "previous_day_closing": "106.10",
                        "last_time": "2026-12-22T15:59:59.000-0500",
                        "last_time_msec": "1797973199000",
                        "realTime": "true",
                        "curmktstatus": "REG_MKT",
                        "currencyCode": "USD",
                    },
                    {
                        "symbol": "US10Y",
                        "name": "U.S. 10 Year Treasury",
                        "last": "4.250%",
                        "change": "+0.040",
                        "change_pct": "+0.95%",
                        "high": "4.280%",
                        "low": "4.200%",
                        "previous_day_closing": "4.210%",
                        "last_time": "2026-12-22T15:59:00.000-0500",
                        "realTime": "true",
                        "curmktstatus": "REG_MKT",
                        "currencyCode": "USD",
                    },
                    {
                        "symbol": "@SP.1",
                        "name": "E-Mini S&P 500",
                        "last": "5,980.25",
                        "change": "-12.50",
                        "change_pct": "-0.21%",
                        "high": "6,001.00",
                        "low": "5,965.50",
                        "previous_day_closing": "5,992.75",
                        "last_time": "2026-12-22T15:49:00.000-0500",
                        "realTime": "false",
                        "curmktstatus": "REG_MKT",
                        "currencyCode": "USD",
                    },
                ]
            }
        }
        route = respx_mock.get(CNBC_QUOTE_BASE_URL).mock(
            return_value=httpx.Response(200, json=payload)
        )

        with CnbcBatchQuoteClient(min_request_interval=0.0) as client:
            quotes = client.fetch_batch_quotes([".DXY", "US10Y", "@SP.1"])

        assert route.call_count == 1
        assert route.calls[0].request.url.params["symbols"] == ".DXY|US10Y|@SP.1"
        assert len(quotes) == 3

        dxy, us10y, es = quotes
        assert dxy.symbol == ".DXY"
        assert dxy.last == pytest.approx(106.42)
        assert dxy.change_rate == pytest.approx(0.003)
        assert dxy.is_realtime is True
        assert dxy.last_time == datetime.fromtimestamp(1_797_973_199, tz=UTC)

        assert us10y.symbol == "US10Y"
        assert us10y.is_yield_percent is True
        assert us10y.last == pytest.approx(0.0425)
        assert us10y.high == pytest.approx(0.0428)
        assert us10y.previous_close == pytest.approx(0.0421)
        assert us10y.change == pytest.approx(0.0004)
        assert us10y.last_time == datetime(2026, 12, 22, 20, 59, 0, tzinfo=UTC)
        assert us10y.market_state == "REG_MKT"

        assert es.symbol == "@SP.1"
        assert es.last == pytest.approx(5980.25)
        assert es.change == pytest.approx(-12.5)
        assert es.change_rate == pytest.approx(-0.0021)
        assert es.is_realtime is False

    def test_handles_single_dict_quote_and_empty_input(self, respx_mock) -> None:
        route = respx_mock.get(CNBC_QUOTE_BASE_URL).mock(
            return_value=httpx.Response(
                200,
                json={
                    "FormattedQuoteResult": {
                        "FormattedQuote": {
                            "symbol": "XAU=",
                            "last": "2,650.50",
                            "change": "N/A",
                            "change_pct": "",
                            "realTime": "true",
                        }
                    }
                },
            )
        )
        with CnbcBatchQuoteClient(min_request_interval=0.0) as client:
            assert client.fetch_batch_quotes([]) == []
            assert route.call_count == 0
            single = client.fetch_batch_quotes(["XAU="])

        assert route.call_count == 1
        assert len(single) == 1
        assert single[0].symbol == "XAU="
        assert single[0].last == pytest.approx(2650.5)
        assert single[0].change is None
        assert single[0].change_rate is None

    @pytest.mark.asyncio
    async def test_afetch_batch_quotes_async(self, respx_mock) -> None:
        route = respx_mock.get(CNBC_QUOTE_BASE_URL).mock(
            return_value=httpx.Response(
                200,
                json={
                    "FormattedQuoteResult": {
                        "FormattedQuote": [
                            {
                                "symbol": "XAU=",
                                "last": "2655.00",
                                "change": "+10.0",
                                "change_pct": "+0.38%",
                                "realTime": "true",
                            }
                        ]
                    }
                },
            )
        )
        with CnbcBatchQuoteClient(min_request_interval=0.0) as client:
            quotes = await client.afetch_batch_quotes(["XAU="])
        assert route.call_count == 1
        assert len(quotes) == 1
        assert quotes[0].last == pytest.approx(2655.0)

    def test_timeout_or_http_5xx_raises_source_fetch_error(self, respx_mock) -> None:
        respx_mock.get(CNBC_QUOTE_BASE_URL).mock(
            side_effect=httpx.ReadTimeout("timed out")
        )
        with (
            CnbcBatchQuoteClient(min_request_interval=0.0) as client,
            pytest.raises(SourceFetchError),
        ):
            client.fetch_batch_quotes([".DXY"])

    def test_yield_negative_change_naive_time_and_non_finite_guards(
        self, respx_mock
    ) -> None:
        """F3/F6/F7 regression: yield change scaled, naive time None, NaN rejected."""
        respx_mock.get(CNBC_QUOTE_BASE_URL).mock(
            return_value=httpx.Response(
                200,
                json={
                    "FormattedQuoteResult": {
                        "FormattedQuote": [
                            {
                                "symbol": "US2Y",
                                "last": "4.015%",
                                "change": "-0.035",
                                "change_pct": "-0.86%",
                                "previous_day_closing": "4.050%",
                                "last_time": "2026-12-22T15:59:00",
                                "realTime": "true",
                            },
                            {
                                "symbol": ".DXY",
                                "last": "NaN",
                                "change": "Infinity",
                                "change_pct": "NaN",
                                "realTime": "false",
                            },
                        ]
                    }
                },
            )
        )
        with CnbcBatchQuoteClient(min_request_interval=0.0) as client:
            us2y, dxy = client.fetch_batch_quotes(["US2Y", ".DXY"])

        assert us2y.last == pytest.approx(0.04015)
        assert us2y.change == pytest.approx(-0.00035)
        assert us2y.last_time is None  # naive ISO fails closed
        assert dxy.last is None
        assert dxy.change is None
        assert dxy.change_rate is None

    @pytest.mark.asyncio
    async def test_afetch_batch_quotes_enforces_async_throttle(
        self, respx_mock
    ) -> None:
        """F7 regression: async CNBC batch calls respect min_request_interval."""
        import time

        respx_mock.get(CNBC_QUOTE_BASE_URL).mock(
            return_value=httpx.Response(
                200,
                json={
                    "FormattedQuoteResult": {
                        "FormattedQuote": [
                            {"symbol": ".DXY", "last": "106.0", "realTime": "true"}
                        ]
                    }
                },
            )
        )
        with CnbcBatchQuoteClient(min_request_interval=0.05) as client:
            t0 = time.monotonic()
            await client.afetch_batch_quotes([".DXY"])
            await client.afetch_batch_quotes([".DXY"])
            elapsed = time.monotonic() - t0
        assert elapsed >= 0.045

    @pytest.mark.asyncio
    async def test_error_and_edge_parsing_branches(self, respx_mock) -> None:
        with CnbcBatchQuoteClient(min_request_interval=0.0) as client:
            assert await client.afetch_batch_quotes([]) == []

            # Sync HTTP 500, async HTTP 502, async network timeout.
            respx_mock.get(CNBC_QUOTE_BASE_URL).mock(
                side_effect=[
                    httpx.Response(500),
                    httpx.Response(502),
                    httpx.ReadTimeout("async timeout"),
                ]
            )
            with pytest.raises(SourceFetchError, match="HTTP 500"):
                client.fetch_batch_quotes([".DXY"])
            with pytest.raises(SourceFetchError, match="HTTP 502"):
                await client.afetch_batch_quotes([".DXY"])
            with pytest.raises(SourceFetchError, match="async network error"):
                await client.afetch_batch_quotes([".DXY"])

            # Non-JSON, non-dict root, missing result wrapper, null FormattedQuote.
            respx_mock.get(CNBC_QUOTE_BASE_URL).mock(
                side_effect=[
                    httpx.Response(200, text="not-json"),
                    httpx.Response(200, json=["not-dict"]),
                    httpx.Response(200, json={"other": {}}),
                    httpx.Response(
                        200, json={"FormattedQuoteResult": {"FormattedQuote": None}}
                    ),
                    httpx.Response(
                        200,
                        json={
                            "FormattedQuoteResult": {
                                "FormattedQuote": [
                                    {"symbol": ""},
                                    {
                                        "symbol": ".DXY",
                                        "last": "abc",
                                        "change": True,
                                        "change_pct": "bad%",
                                        "last_time_msec": "not-ms",
                                        "last_time": "2026-12-22T20:00:00Z",
                                        "realTime": True,
                                    },
                                    {
                                        "symbol": "US10Y",
                                        "last": "4.20%",
                                        "change_pct": None,
                                        "last_time": "not-a-date",
                                        "realTime": 1,
                                    },
                                ]
                            }
                        },
                    ),
                ]
            )
            with pytest.raises(SourceFetchError, match="non-JSON"):
                client.fetch_batch_quotes([".DXY"])
            with pytest.raises(SourceFetchError, match="invalid JSON root"):
                client.fetch_batch_quotes([".DXY"])
            with pytest.raises(SourceFetchError, match="FormattedQuoteResult"):
                client.fetch_batch_quotes([".DXY"])
            assert client.fetch_batch_quotes([".DXY"]) == []

            parsed = client.fetch_batch_quotes([".DXY", "US10Y"])
            assert len(parsed) == 2
            assert parsed[0].last is None
            assert parsed[0].change is None
            assert parsed[0].change_rate is None
            assert parsed[0].last_time == datetime(2026, 12, 22, 20, 0, 0, tzinfo=UTC)
            assert parsed[0].is_realtime is True
            assert parsed[1].last_time is None
            assert parsed[1].is_realtime is False
