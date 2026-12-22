"""Unit tests for YahooChartClient (G8A)."""

from __future__ import annotations

from datetime import UTC, date, datetime

import httpx
import polars as pl
import pytest
from ditto_data.sources.base import (
    SourceConfigurationError,
    SourceFetchError,
    SourceRateLimitError,
)
from ditto_data.sources.circuit_breaker import CircuitBreaker, CircuitOpenError
from ditto_data.sources.yahoo import YAHOO_CHART_BASE_URL, YahooChartClient


def _chart_payload(
    *,
    symbol: str = "ES=F",
    timestamps: list[int] | None = None,
    opens: list[float | None] | None = None,
    highs: list[float | None] | None = None,
    lows: list[float | None] | None = None,
    closes: list[float | None] | None = None,
    volumes: list[float | None] | None = None,
    tz_name: str = "America/New_York",
) -> dict[str, object]:
    ts = (
        timestamps
        if timestamps is not None
        else [
            int(datetime(2026, 1, 2, 14, 30, tzinfo=UTC).timestamp()),
            int(datetime(2026, 1, 5, 14, 30, tzinfo=UTC).timestamp()),
        ]
    )
    return {
        "chart": {
            "result": [
                {
                    "meta": {
                        "symbol": symbol,
                        "currency": "USD",
                        "exchangeName": "CME",
                        "exchangeTimezoneName": tz_name,
                        "regularMarketPrice": 5980.25,
                        "chartPreviousClose": 5920.0,
                        "regularMarketDayHigh": 6000.0,
                        "regularMarketDayLow": 5910.0,
                        "regularMarketTime": 1_767_623_400,
                        "marketState": "REGULAR",
                    },
                    "timestamp": ts,
                    "indicators": {
                        "quote": [
                            {
                                "open": opens
                                if opens is not None
                                else [5900.0, 5950.0],
                                "high": highs
                                if highs is not None
                                else [5960.0, 6000.0],
                                "low": lows if lows is not None else [5890.0, 5910.0],
                                "close": closes
                                if closes is not None
                                else [5950.0, 5980.25],
                                "volume": volumes
                                if volumes is not None
                                else [1200000.0, 1350000.0],
                            }
                        ]
                    },
                }
            ],
            "error": None,
        }
    }


@pytest.mark.unit
class TestYahooChartClient:
    """YahooChartClient parsing, CNH=X rejection, quote, and circuit breaker."""

    def test_fetch_daily_bars_parses_ohlcv_and_drops_null_close(
        self, respx_mock
    ) -> None:
        payload = _chart_payload(
            symbol="ES=F",
            timestamps=[
                int(datetime(2026, 1, 2, 14, 30, tzinfo=UTC).timestamp()),
                int(datetime(2026, 1, 3, 14, 30, tzinfo=UTC).timestamp()),
                int(datetime(2026, 1, 5, 14, 30, tzinfo=UTC).timestamp()),
            ],
            opens=[5900.0, None, 5950.0],
            highs=[5960.0, None, 6000.0],
            lows=[5890.0, None, 5910.0],
            closes=[5950.0, None, 5980.25],
            volumes=[100.0, None, 200.0],
        )
        route = respx_mock.get(f"{YAHOO_CHART_BASE_URL}/v8/finance/chart/ES=F").mock(
            return_value=httpx.Response(200, json=payload)
        )

        with YahooChartClient(min_request_interval=0.0) as client:
            df = client.fetch_daily_bars(
                "ES=F",
                start_date=date(2026, 1, 2),
                end_date=date(2026, 1, 5),
            )

        assert route.call_count == 1
        assert route.calls[0].request.headers.get("user-agent")
        assert df.height == 2
        assert df.schema["trade_date"] == pl.Date
        assert df["trade_date"].to_list() == [date(2026, 1, 2), date(2026, 1, 5)]
        assert df["close"].to_list() == [5950.0, 5980.25]

    def test_rejects_cnh_x_for_historical_bars_with_zero_http_calls(
        self, respx_mock
    ) -> None:
        route = respx_mock.get(f"{YAHOO_CHART_BASE_URL}/v8/finance/chart/CNH=X").mock(
            return_value=httpx.Response(200, json=_chart_payload(symbol="CNH=X"))
        )
        with (
            YahooChartClient(min_request_interval=0.0) as client,
            pytest.raises(SourceConfigurationError, match="CNH=X"),
        ):
            client.fetch_daily_bars(
                "CNH=X",
                start_date=date(2025, 1, 1),
                end_date=date(2025, 12, 31),
            )
        assert route.call_count == 0

    def test_fetch_quote_and_async_quote_parse_meta(self, respx_mock) -> None:
        respx_mock.get(f"{YAHOO_CHART_BASE_URL}/v8/finance/chart/%5ENDX").mock(
            return_value=httpx.Response(200, json=_chart_payload(symbol="^NDX"))
        )
        with YahooChartClient(min_request_interval=0.0) as client:
            snap = client.fetch_quote("^NDX")

        assert snap is not None
        assert snap.symbol == "^NDX"
        assert snap.last_price == pytest.approx(5980.25)
        assert snap.previous_close == pytest.approx(5920.0)
        assert snap.change_amount == pytest.approx(60.25)
        assert snap.change_rate == pytest.approx(60.25 / 5920.0)
        assert snap.quote_time is not None
        assert snap.quote_time.tzinfo == UTC
        assert snap.market_state == "REGULAR"

    @pytest.mark.asyncio
    async def test_afetch_quote_async(self, respx_mock) -> None:
        respx_mock.get(f"{YAHOO_CHART_BASE_URL}/v8/finance/chart/GC=F").mock(
            return_value=httpx.Response(200, json=_chart_payload(symbol="GC=F"))
        )
        with YahooChartClient(min_request_interval=0.0) as client:
            snap = await client.afetch_quote("GC=F")
        assert snap is not None
        assert snap.symbol == "GC=F"
        assert snap.last_price == pytest.approx(5980.25)

    def test_circuit_breaker_opens_on_repeated_5xx_and_blocks_calls(
        self, respx_mock
    ) -> None:
        now = [100.0]
        breaker = CircuitBreaker(
            source="yahoo_chart",
            min_samples=3,
            failure_rate_threshold=0.6,
            cooldown_seconds=30.0,
            clock=lambda: now[0],
        )
        route = respx_mock.get(f"{YAHOO_CHART_BASE_URL}/v8/finance/chart/ES=F").mock(
            return_value=httpx.Response(503)
        )

        with YahooChartClient(
            min_request_interval=0.0,
            max_attempts=1,
            circuit_breaker=breaker,
        ) as client:
            for _ in range(3):
                with pytest.raises(SourceFetchError):
                    client.fetch_quote("ES=F")
            assert route.call_count == 3

            # Breaker is now OPEN -> fast-fail with 0 additional HTTP calls.
            with pytest.raises(CircuitOpenError):
                client.fetch_quote("ES=F")
            assert route.call_count == 3

    def test_http_429_raises_rate_limit_error(self, respx_mock) -> None:
        respx_mock.get(f"{YAHOO_CHART_BASE_URL}/v8/finance/chart/ES=F").mock(
            return_value=httpx.Response(429, headers={"Retry-After": "10"})
        )
        with (
            YahooChartClient(min_request_interval=0.0, max_attempts=1) as client,
            pytest.raises(SourceRateLimitError),
        ):
            client.fetch_quote("ES=F")

    def test_chart_error_payload_raises_source_fetch_error(self, respx_mock) -> None:
        respx_mock.get(f"{YAHOO_CHART_BASE_URL}/v8/finance/chart/BAD").mock(
            return_value=httpx.Response(
                200,
                json={
                    "chart": {
                        "result": None,
                        "error": {"code": "Not Found", "description": "No data"},
                    }
                },
            )
        )
        with (
            YahooChartClient(min_request_interval=0.0, max_attempts=1) as client,
            pytest.raises(SourceFetchError, match="Not Found"),
        ):
            client.fetch_daily_bars(
                "BAD",
                start_date=date(2026, 1, 1),
                end_date=date(2026, 1, 2),
            )
