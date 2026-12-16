"""Unit tests for Tencent ifzq lightweight 15m/60m emergency fallback adapter."""

from __future__ import annotations

import json
from datetime import datetime
from zoneinfo import ZoneInfo

import httpx
import pytest
from ditto_data.config.data_source import DataSourceSettings
from ditto_data.errors import SourceFetchError
from ditto_data.sources.tencent import TencentIfzqFallbackSource

CST = ZoneInfo("Asia/Shanghai")


def test_tencent_ifzq_parses_ochl_splits_in_progress_and_marks_degraded() -> None:
    captured_urls: list[str] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        captured_urls.append(str(request.url))
        # Tencent mkline wire order: [time, open, close, high, low, hands, {}, amount]
        payload = {
            "code": 0,
            "msg": "",
            "data": {
                "sh510300": {
                    "m15": [
                        [
                            "202612110945",
                            "4.050",
                            "4.060",
                            "4.070",
                            "4.040",
                            "1500.00",
                            {},
                            "609000.00",
                        ],
                        [
                            "202612111000",
                            "4.060",
                            "4.065",
                            "4.080",
                            "4.055",
                            "1000.00",
                        ],
                        [
                            "202612111015",
                            "4.065",
                            "4.072",
                            "4.075",
                            "4.062",
                            "400.00",
                            {},
                            "162800.00",
                        ],
                    ]
                }
            },
        }
        return httpx.Response(200, content=json.dumps(payload).encode())

    transport = httpx.MockTransport(_handler)
    with TencentIfzqFallbackSource(
        settings=DataSourceSettings(),
        transport=transport,
    ) as source:
        result = source.fetch_bars(
            "510300.SH",
            period="15m",
            count=320,
            now_cst=datetime(2026, 12, 11, 10, 4, tzinfo=CST),
        )

    assert len(captured_urls) == 1
    assert "param=sh510300%2Cm15%2C%2C320" in captured_urls[0] or (
        "param=sh510300,m15,,320" in captured_urls[0]
    )
    assert result.source == "tencent_ifzq"
    assert result.degraded_source == "tencent_ifzq"
    assert result.is_partial_depth is True
    assert result.closed_bars.height == 2
    # Verify OCHL -> OHLC mapping accurately!
    row0 = result.closed_bars.row(0, named=True)
    assert row0["bar_end"] == datetime(2026, 12, 11, 9, 45, tzinfo=CST)
    assert row0["open"] == pytest.approx(4.050)
    assert row0["high"] == pytest.approx(4.070)
    assert row0["low"] == pytest.approx(4.040)
    assert row0["close"] == pytest.approx(4.060)
    assert row0["volume"] == pytest.approx(150_000.0)
    assert row0["amount"] == pytest.approx(609_000.0)

    # Row without [7] falls back cleanly to typical_price * shares
    row1 = result.closed_bars.row(1, named=True)
    assert row1["volume"] == pytest.approx(100_000.0)
    assert row1["amount"] == pytest.approx(((4.080 + 4.055 + 4.065) / 3.0) * 100_000.0)

    # 10:15 bar is strictly in-progress (10:15 > 10:04)
    assert result.in_progress_bar is not None
    assert result.in_progress_bar.height == 1
    assert result.in_progress_bar["bar_end"].to_list() == [
        datetime(2026, 12, 11, 10, 15, tzinfo=CST)
    ]


def test_tencent_ifzq_fails_closed_on_errors_and_when_disabled() -> None:
    def _error_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="service unavailable")

    with TencentIfzqFallbackSource(
        settings=DataSourceSettings(),
        transport=httpx.MockTransport(_error_handler),
    ) as source:
        with pytest.raises(SourceFetchError, match="http"):
            source.fetch_bars("000001.SZ", period="60m")

    def _bad_code_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"code": -1, "msg": "denied", "data": {}})

    with TencentIfzqFallbackSource(
        settings=DataSourceSettings(),
        transport=httpx.MockTransport(_bad_code_handler),
    ) as source:
        with pytest.raises(SourceFetchError, match="code=-1"):
            source.fetch_bars("000001.SZ", period="15m")

    called = False

    def _never_called(_req: httpx.Request) -> httpx.Response:
        nonlocal called
        called = True
        return httpx.Response(200, json={})

    with TencentIfzqFallbackSource(
        settings=DataSourceSettings(tencent_intraday_fallback_enabled=False),
        transport=httpx.MockTransport(_never_called),
    ) as disabled_source:
        with pytest.raises(SourceFetchError, match="disabled"):
            disabled_source.fetch_bars("000001.SZ", period="15m")
    assert called is False
