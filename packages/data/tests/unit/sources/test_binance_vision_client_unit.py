"""Unit tests for BinanceVisionClient (G8A)."""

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
from ditto_data.sources.binance import (
    ALLOWED_CRYPTO_SYMBOLS,
    BINANCE_VISION_BASE_URL,
    BinanceVisionClient,
)


def _kline_row(
    day: date,
    o: str,
    h: str,
    low: str,
    c: str,
    vol: str = "1234.5",
    quote_vol: str = "98765432.1",
    trades: int = 42000,
) -> list[object]:
    open_ms = int(datetime(day.year, day.month, day.day, tzinfo=UTC).timestamp() * 1000)
    close_ms = open_ms + 86_400_000 - 1
    return [
        open_ms,
        o,
        h,
        low,
        c,
        vol,
        close_ms,
        quote_vol,
        trades,
        "600.0",
        "48000000.0",
        "0",
    ]


@pytest.mark.unit
class TestBinanceVisionClient:
    """BinanceVisionClient contract, whitelist, pagination, and error semantics."""

    def test_whitelist_locked_to_btc_eth_sol(self) -> None:
        assert frozenset({"BTCUSDT", "ETHUSDT", "SOLUSDT"}) == ALLOWED_CRYPTO_SYMBOLS

    @pytest.mark.parametrize("bad_symbol", ["DOGEUSDT", "XRPUSDT", "BTCUSD", ""])
    def test_rejects_non_whitelisted_symbol_with_zero_http_calls(
        self, respx_mock, bad_symbol: str
    ) -> None:
        route = respx_mock.get(f"{BINANCE_VISION_BASE_URL}/api/v3/klines").mock(
            return_value=httpx.Response(200, json=[])
        )
        with (
            BinanceVisionClient(min_request_interval=0.0) as client,
            pytest.raises(SourceConfigurationError, match="whitelist"),
        ):
            client.fetch_daily_klines(
                bad_symbol,
                start_date=date(2026, 1, 1),
                end_date=date(2026, 1, 2),
            )
        assert route.call_count == 0

    def test_fetch_24hr_tickers_rejects_non_whitelisted_symbol(
        self, respx_mock
    ) -> None:
        route = respx_mock.get(f"{BINANCE_VISION_BASE_URL}/api/v3/ticker/24hr").mock(
            return_value=httpx.Response(200, json=[])
        )
        with (
            BinanceVisionClient(min_request_interval=0.0) as client,
            pytest.raises(SourceConfigurationError, match="whitelist"),
        ):
            client.fetch_24hr_tickers(["BTCUSDT", "PEPEUSDT"])
        assert route.call_count == 0

    def test_fetch_daily_klines_parses_and_paginates(self, respx_mock) -> None:
        page1 = [
            _kline_row(date(2026, 1, 1), "90000", "92000", "89500", "91000"),
            _kline_row(date(2026, 1, 2), "91000", "93000", "90500", "92500"),
        ]
        page2 = [
            _kline_row(date(2026, 1, 3), "92500", "94000", "92000", "93500"),
        ]
        calls: list[dict[str, str]] = []

        def _handler(request: httpx.Request) -> httpx.Response:
            params = dict(request.url.params)
            calls.append(params)
            if len(calls) == 1:
                return httpx.Response(200, json=page1)
            return httpx.Response(200, json=page2)

        respx_mock.get(f"{BINANCE_VISION_BASE_URL}/api/v3/klines").mock(
            side_effect=_handler
        )

        with BinanceVisionClient(min_request_interval=0.0) as client:
            df = client.fetch_daily_klines(
                "btcusdt",
                start_date=date(2026, 1, 1),
                end_date=date(2026, 1, 3),
                page_limit=2,
            )

        assert len(calls) == 2
        assert calls[0]["symbol"] == "BTCUSDT"
        assert calls[0]["interval"] == "1d"
        assert df.height == 3
        assert df.schema["trade_date"] == pl.Date
        assert df.schema["trade_count"] == pl.Int64
        assert df["trade_date"].to_list() == [
            date(2026, 1, 1),
            date(2026, 1, 2),
            date(2026, 1, 3),
        ]
        assert df["close"].to_list() == [91000.0, 92500.0, 93500.0]
        assert df["quote_amount"][0] == pytest.approx(98765432.1)
        assert df["trade_count"][0] == 42000

    def test_fetch_daily_klines_empty_response_preserves_schema(
        self, respx_mock
    ) -> None:
        respx_mock.get(f"{BINANCE_VISION_BASE_URL}/api/v3/klines").mock(
            return_value=httpx.Response(200, json=[])
        )
        with BinanceVisionClient(min_request_interval=0.0) as client:
            df = client.fetch_daily_klines(
                "ETHUSDT",
                start_date=date(2026, 1, 1),
                end_date=date(2026, 1, 5),
            )
        assert df.is_empty()
        assert set(df.columns) == {
            "symbol",
            "trade_date",
            "open",
            "high",
            "low",
            "close",
            "volume",
            "quote_amount",
            "trade_count",
        }

    def test_fetch_24hr_tickers_single_batch_request(self, respx_mock) -> None:
        payload = [
            {
                "symbol": "BTCUSDT",
                "lastPrice": "95123.45",
                "priceChange": "1123.45",
                "priceChangePercent": "1.195",
                "highPrice": "96000.00",
                "lowPrice": "93500.00",
                "prevClosePrice": "94000.00",
                "volume": "25000.5",
                "quoteVolume": "2375000000.0",
                "closeTime": 1_766_390_400_000,
            },
            {
                "symbol": "ETHUSDT",
                "lastPrice": "3450.00",
                "priceChange": "-50.00",
                "priceChangePercent": "-1.429",
                "highPrice": "3550.00",
                "lowPrice": "3400.00",
                "prevClosePrice": "3500.00",
                "volume": "180000.0",
                "quoteVolume": "621000000.0",
                "closeTime": 1_766_390_400_000,
            },
            {
                "symbol": "SOLUSDT",
                "lastPrice": "210.50",
                "priceChange": "5.50",
                "priceChangePercent": "2.683",
                "highPrice": "215.00",
                "lowPrice": "204.00",
                "prevClosePrice": "205.00",
                "volume": "3200000.0",
                "quoteVolume": "673600000.0",
                "closeTime": 1_766_390_400_000,
            },
        ]
        route = respx_mock.get(f"{BINANCE_VISION_BASE_URL}/api/v3/ticker/24hr").mock(
            return_value=httpx.Response(200, json=payload)
        )

        with BinanceVisionClient(min_request_interval=0.0) as client:
            tickers = client.fetch_24hr_tickers()

        assert route.call_count == 1
        assert len(tickers) == 3
        btc = tickers[0]
        assert btc.symbol == "BTCUSDT"
        assert btc.last_price == pytest.approx(95123.45)
        assert btc.change_rate == pytest.approx(0.01195)
        assert btc.close_time is not None
        assert btc.close_time.tzinfo == UTC

    @pytest.mark.asyncio
    async def test_afetch_24hr_tickers_async_batch(self, respx_mock) -> None:
        route = respx_mock.get(f"{BINANCE_VISION_BASE_URL}/api/v3/ticker/24hr").mock(
            return_value=httpx.Response(
                200,
                json=[
                    {
                        "symbol": "SOLUSDT",
                        "lastPrice": "210.5",
                        "priceChange": "5.5",
                        "priceChangePercent": "2.50",
                        "highPrice": "215.0",
                        "lowPrice": "204.0",
                        "prevClosePrice": "205.0",
                        "volume": "100.0",
                        "quoteVolume": "21050.0",
                        "closeTime": 1_766_390_400_000,
                    }
                ],
            )
        )
        with BinanceVisionClient(min_request_interval=0.0) as client:
            tickers = await client.afetch_24hr_tickers(["SOLUSDT"])

        assert route.call_count == 1
        assert len(tickers) == 1
        assert tickers[0].symbol == "SOLUSDT"
        assert tickers[0].change_rate == pytest.approx(0.025)

    def test_http_429_raises_source_rate_limit_error(self, respx_mock) -> None:
        respx_mock.get(f"{BINANCE_VISION_BASE_URL}/api/v3/ticker/24hr").mock(
            return_value=httpx.Response(429, headers={"Retry-After": "15"})
        )
        with (
            BinanceVisionClient(min_request_interval=0.0, max_attempts=1) as client,
            pytest.raises(SourceRateLimitError) as exc_info,
        ):
            client.fetch_24hr_tickers(["BTCUSDT"])
        assert exc_info.value.source == "binance_vision"

    def test_non_json_200_raises_source_fetch_error(self, respx_mock) -> None:
        respx_mock.get(f"{BINANCE_VISION_BASE_URL}/api/v3/klines").mock(
            return_value=httpx.Response(200, text="<html>blocked</html>")
        )
        with (
            BinanceVisionClient(min_request_interval=0.0, max_attempts=1) as client,
            pytest.raises(SourceFetchError),
        ):
            client.fetch_daily_klines(
                "BTCUSDT",
                start_date=date(2026, 1, 1),
                end_date=date(2026, 1, 2),
            )

    def test_fetch_daily_klines_fails_closed_on_stalled_pagination(
        self, respx_mock
    ) -> None:
        """F5 regression: non-advancing upstream page raises SourceFetchError."""
        stalled = [_kline_row(date(2026, 1, 1), "90000", "92000", "89500", "91000")]
        respx_mock.get(f"{BINANCE_VISION_BASE_URL}/api/v3/klines").mock(
            return_value=httpx.Response(200, json=stalled)
        )
        with (
            BinanceVisionClient(min_request_interval=0.0) as client,
            pytest.raises(SourceFetchError, match="did not advance"),
        ):
            client.fetch_daily_klines(
                "BTCUSDT",
                start_date=date(2026, 1, 2),
                end_date=date(2026, 1, 5),
                page_limit=1,
            )

    def test_retries_on_429_5xx_and_network_errors(
        self, respx_mock, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(
            "ditto_data.sources.binance.client.time.sleep", lambda _: None
        )
        route = respx_mock.get(f"{BINANCE_VISION_BASE_URL}/api/v3/ticker/24hr").mock(
            side_effect=[
                httpx.Response(429, headers={"Retry-After": "1"}),
                httpx.Response(503),
                httpx.ConnectError("transient reset"),
            ]
        )
        with (
            BinanceVisionClient(min_request_interval=0.0, max_attempts=3) as client,
            pytest.raises(SourceFetchError, match="network error"),
        ):
            client.fetch_24hr_tickers(["BTCUSDT"])
        assert route.call_count == 3

        # Retry recovers on 502 -> 200; non-retryable 400 fails immediately.
        route2 = respx_mock.get(f"{BINANCE_VISION_BASE_URL}/api/v3/ticker/24hr").mock(
            side_effect=[
                httpx.Response(502),
                httpx.Response(
                    200,
                    json=[{"symbol": "BTCUSDT", "lastPrice": "91000.0"}],
                ),
                httpx.Response(400),
            ]
        )
        with BinanceVisionClient(min_request_interval=0.0, max_attempts=2) as client:
            recovered = client.fetch_24hr_tickers(["BTCUSDT"])
            assert len(recovered) == 1
            assert recovered[0].last_price == pytest.approx(91000.0)
            with pytest.raises(SourceFetchError, match="HTTP 400"):
                client.fetch_24hr_tickers(["BTCUSDT"])
        assert route2.call_count == 6

    @pytest.mark.asyncio
    async def test_afetch_24hr_tickers_empty_and_network_error(
        self, respx_mock
    ) -> None:
        respx_mock.get(f"{BINANCE_VISION_BASE_URL}/api/v3/ticker/24hr").mock(
            side_effect=httpx.ConnectError("async down")
        )
        with BinanceVisionClient(min_request_interval=0.0) as client:
            assert client.fetch_24hr_tickers([]) == []
            assert await client.afetch_24hr_tickers([]) == []
            with pytest.raises(SourceFetchError, match="async network error"):
                await client.afetch_24hr_tickers(["BTCUSDT"])

    def test_malformed_payloads_and_edge_inputs(self, respx_mock) -> None:
        with BinanceVisionClient(min_request_interval=0.0, max_attempts=1) as client:
            # end_date < start_date returns empty schema with 0 HTTP calls.
            empty_df = client.fetch_daily_klines(
                "BTCUSDT", start_date=date(2026, 1, 5), end_date=date(2026, 1, 1)
            )
            assert empty_df.is_empty()

            # Non-list JSON body.
            respx_mock.get(f"{BINANCE_VISION_BASE_URL}/api/v3/ticker/24hr").mock(
                return_value=httpx.Response(200, json={"error": "bad"})
            )
            with pytest.raises(SourceFetchError, match="unexpected JSON shape"):
                client.fetch_24hr_tickers(["BTCUSDT"])

            # Non-dict ticker item & missing lastPrice.
            respx_mock.get(f"{BINANCE_VISION_BASE_URL}/api/v3/ticker/24hr").mock(
                side_effect=[
                    httpx.Response(200, json=["not-a-dict"]),
                    httpx.Response(
                        200,
                        json=[{"symbol": "BTCUSDT", "lastPrice": "NaN"}],
                    ),
                ]
            )
            with pytest.raises(SourceFetchError, match="not a JSON object"):
                client.fetch_24hr_tickers(["BTCUSDT"])
            with pytest.raises(SourceFetchError, match="missing lastPrice"):
                client.fetch_24hr_tickers(["BTCUSDT"])

            # Malformed kline rows skipped; bad trade_count defaults to 0.
            bad_rows: list[object] = [
                "not-a-list",
                [1, "2"],
                ["bad-ms", "1", "2", "1", "2", "1", 0, "1", 1],
                [0, "1", "2", "1", "2", "1", 0, "1", 1],
                [
                    1_767_225_600_000,
                    "bad",
                    "2",
                    "1",
                    "2",
                    "1",
                    0,
                    "1",
                    1,
                ],
                [
                    1_767_225_600_000,
                    "90000",
                    "92000",
                    "89000",
                    "91000",
                    "10",
                    0,
                    "910000",
                    "not-int",
                ],
            ]
            respx_mock.get(f"{BINANCE_VISION_BASE_URL}/api/v3/klines").mock(
                return_value=httpx.Response(200, json=bad_rows)
            )
            df = client.fetch_daily_klines(
                "BTCUSDT", start_date=date(2026, 1, 1), end_date=date(2026, 1, 2)
            )
            assert df.height == 1
            assert df["trade_count"][0] == 0

            # Malformed tail row and non-int openTime fail closed on pagination.
            respx_mock.get(f"{BINANCE_VISION_BASE_URL}/api/v3/klines").mock(
                side_effect=[
                    httpx.Response(200, json=["bad-tail"]),
                    httpx.Response(200, json=[["bad-ts", "1", "2", "1", "2"]]),
                ]
            )
            with pytest.raises(SourceFetchError, match="malformed tail"):
                client.fetch_daily_klines(
                    "BTCUSDT",
                    start_date=date(2026, 1, 1),
                    end_date=date(2026, 1, 5),
                    page_limit=1,
                )
            with pytest.raises(SourceFetchError, match="invalid openTime"):
                client.fetch_daily_klines(
                    "BTCUSDT",
                    start_date=date(2026, 1, 1),
                    end_date=date(2026, 1, 5),
                    page_limit=1,
                )
