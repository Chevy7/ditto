"""Unit tests for Tencent ifzq lightweight 15m/60m emergency fallback adapter."""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any, cast
from zoneinfo import ZoneInfo

import httpx
import pytest
from ditto_data.config.data_source import DataSourceSettings
from ditto_data.errors import DataValidationError, SourceFetchError
from ditto_data.sources.tencent import TencentIfzqFallbackSource
from ditto_data.sources.tencent.intraday_fallback import (
    _parse_bar_end,
    _parse_float,
    _parse_mkline_rows,
    _to_tencent_symbol,
)

CST = ZoneInfo("Asia/Shanghai")


@pytest.mark.parametrize("bad", [None, True, "-1", "nan", "inf", ""])
def test_invalid_reported_amount_is_not_a_missing_field_or_a_valid_old_quote(
    bad: object,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        row = ["202612110945", "4", "4", "4", "4", "32", {}]
        rows = [
            [*row, "12800"],
            ["2026-12-11 09:45", *row[1:], bad],
            ["202612111000", *row[1:], "0"],
            ["202612111015", *row[1:], bad],
        ]
        return httpx.Response(
            200, json={"code": 0, "data": {"sh510300": {"m15": rows}}}
        )

    with TencentIfzqFallbackSource(
        settings=DataSourceSettings(), transport=httpx.MockTransport(handler)
    ) as source:
        result = source.fetch_bars(
            "510300.SH",
            period="15m",
            now_cst=datetime(2026, 12, 11, 10, 4, tzinfo=CST),
        )
    assert result.closed_bars["amount"].to_list() == [0.0]
    assert result.in_progress_bar is None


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


def test_tencent_ifzq_parsing_helpers_and_edge_cases() -> None:
    """Exercise symbol validation, timestamp/float parsing, and malformed rows."""
    assert _to_tencent_symbol("sh510300") == "sh510300"
    assert _to_tencent_symbol("SZ000001") == "sz000001"
    with pytest.raises(DataValidationError, match="Invalid"):
        _to_tencent_symbol("AAPL")

    assert _parse_bar_end("20261211094500") == datetime(2026, 12, 11, 9, 45, tzinfo=CST)
    assert _parse_bar_end("2026-12-11 09:45") == datetime(
        2026, 12, 11, 9, 45, tzinfo=CST
    )
    assert _parse_bar_end("2026-12-11 09:45:00") == datetime(
        2026, 12, 11, 9, 45, tzinfo=CST
    )
    assert _parse_bar_end("not-a-timestamp") is None

    assert _parse_float(True) is None
    assert _parse_float(12.5) == pytest.approx(12.5)
    assert _parse_float(float("nan")) is None
    assert _parse_float("   ") is None
    assert _parse_float("abc") is None
    assert _parse_float("inf") is None
    assert _parse_float(None) is None

    for row in (
        "not-a-list",
        ["202612110945", "1.0"],
        ["bad-ts", "1", "1", "1", "1", "10"],
        ["202602310945", "1", "1", "1", "1", "10"],
        ["202612110945", "0", "1", "1", "1", "10"],
        ["202612110945", "1", "1", "1", "1", "0"],
        ["202612110945", "1", "1", "1", "1", 10**400],
        ["202612110945", "1", "1", "1", "1", "1e308", {}, "0"],
        ["202612110945", "1", "1", "1e308", "1", "1e200"],
    ):
        assert _parse_mkline_rows([row]) == []


def test_tencent_ifzq_envelope_network_and_empty_row_handling() -> None:
    """Verify unsupported period, empty rows, envelope validation, and HTTP errors."""

    def _empty_rows_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"code": 0, "msg": "", "data": {"sh510300": {"m15": [["bad"]]}}},
        )

    with TencentIfzqFallbackSource(
        settings=DataSourceSettings(),
        transport=httpx.MockTransport(_empty_rows_handler),
    ) as source:
        with pytest.raises(SourceFetchError, match="only supports 15m/60m"):
            source.fetch_bars("510300.SH", period=cast(Any, "5m"))
        res = source.fetch_bars(
            "sh510300",
            period="15m",
            now_cst=datetime(2026, 12, 11, 10, 0),
        )
        assert res.closed_bars.is_empty()
        assert res.in_progress_bar is None
        assert res.degraded_source == "tencent_ifzq"

    bad_payloads = [
        (b'{"code":0,"data":[]}', "empty data"),
        (b'{"code":0,"data":{}}', "missing symbol"),
        (b'{"code":0,"data":{"sh510300":{"m15":"not-seq"}}}', "missing m15"),
        (b"not-json", "non-JSON"),
        (b"[1, 2, 3]", "non-object JSON"),
    ]
    for raw_body, match_msg in bad_payloads:

        def _make_handler(body: bytes) -> Any:
            return lambda _req: httpx.Response(200, content=body)

        with TencentIfzqFallbackSource(
            settings=DataSourceSettings(),
            transport=httpx.MockTransport(_make_handler(raw_body)),
        ) as src:
            with pytest.raises(SourceFetchError, match=match_msg):
                src.fetch_bars("510300.SH", period="15m")

    def _net_err(req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=req)

    with TencentIfzqFallbackSource(
        settings=DataSourceSettings(),
        transport=httpx.MockTransport(_net_err),
    ) as src:
        with pytest.raises(SourceFetchError, match="network error"):
            src.fetch_bars("510300.SH", period="15m")
