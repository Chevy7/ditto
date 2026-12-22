"""Binance Vision public REST client (strictly whitelisted BTC/ETH/SOL)."""

from __future__ import annotations

import json
import math
import time
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Final

import httpx
import polars as pl
from ditto_platform.foundation import failure_detail

from ditto_data.sources.base import (
    SourceConfigurationError,
    SourceFetchError,
    SourceRateLimitError,
)
from ditto_data.sources.http_evidence import (
    observe_provider_request,
    observe_provider_request_async,
)
from ditto_data.sources.throttle import (
    MinIntervalThrottle,
    retry_after_backoff_seconds,
)

__all__ = [
    "ALLOWED_CRYPTO_SYMBOLS",
    "BINANCE_VISION_BASE_URL",
    "DEFAULT_CRYPTO_SYMBOLS",
    "BinanceTicker24hr",
    "BinanceVisionClient",
]

BINANCE_VISION_BASE_URL: Final[str] = "https://data-api.binance.vision"
DEFAULT_CRYPTO_SYMBOLS: Final[tuple[str, ...]] = ("BTCUSDT", "ETHUSDT", "SOLUSDT")
ALLOWED_CRYPTO_SYMBOLS: Final[frozenset[str]] = frozenset(DEFAULT_CRYPTO_SYMBOLS)

_SOURCE_NAME: Final[str] = "binance_vision"
_DEFAULT_MIN_INTERVAL_SECONDS: Final[float] = 0.2  # 5 req/s
_DEFAULT_TIMEOUT_SECONDS: Final[float] = 10.0
_DEFAULT_PAGE_LIMIT: Final[int] = 1000
_MAX_PAGES: Final[int] = 40
_DAY_MS: Final[int] = 86_400_000
_MIN_KLINE_COLUMNS: Final[int] = 9
_TRANSIENT_STATUSES: Final[frozenset[int]] = frozenset({500, 502, 503, 504})
_HTTP_TOO_MANY_REQUESTS: Final[int] = 429

_KLINE_SCHEMA: Final[dict[str, pl.DataType | type[pl.DataType]]] = {
    "symbol": pl.String,
    "trade_date": pl.Date,
    "open": pl.Float64,
    "high": pl.Float64,
    "low": pl.Float64,
    "close": pl.Float64,
    "volume": pl.Float64,
    "quote_amount": pl.Float64,
    "trade_count": pl.Int64,
}


@dataclass(frozen=True, slots=True)
class BinanceTicker24hr:
    """Normalized 24-hour ticker snapshot from Binance Vision."""

    symbol: str
    last_price: float
    change_amount: float | None
    change_rate: float | None
    high_price: float | None
    low_price: float | None
    prev_close_price: float | None
    volume: float | None
    quote_volume: float | None
    close_time: datetime | None


def _validate_symbol(raw_symbol: str) -> str:
    symbol = raw_symbol.strip().upper()
    if symbol not in ALLOWED_CRYPTO_SYMBOLS:
        allowed = ", ".join(DEFAULT_CRYPTO_SYMBOLS)
        msg = (
            f"Crypto symbol {raw_symbol!r} is outside the Binance Vision "
            f"whitelist ({allowed})"
        )
        raise SourceConfigurationError(message=msg, config_key="binance.symbols")
    return symbol


def _parse_float(value: object) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = float(str(value))
    except (TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) else None


def _parse_epoch_ms(value: object) -> datetime | None:
    if value is None:
        return None
    try:
        ms = int(str(value))
    except (TypeError, ValueError):
        return None
    if ms <= 0:
        return None
    return datetime.fromtimestamp(ms / 1000.0, tz=UTC)


def _parse_ticker_item(raw: object) -> BinanceTicker24hr:
    if not isinstance(raw, dict):
        raise SourceFetchError(
            message="Binance Vision ticker item is not a JSON object",
            source=_SOURCE_NAME,
        )
    symbol = _validate_symbol(str(raw.get("symbol") or ""))
    last_price = _parse_float(raw.get("lastPrice"))
    if last_price is None:
        raise SourceFetchError(
            message=f"Binance Vision ticker missing lastPrice for {symbol}",
            source=_SOURCE_NAME,
            details={"symbol": symbol},
        )
    raw_pct = _parse_float(raw.get("priceChangePercent"))
    return BinanceTicker24hr(
        symbol=symbol,
        last_price=last_price,
        change_amount=_parse_float(raw.get("priceChange")),
        change_rate=(raw_pct / 100.0) if raw_pct is not None else None,
        high_price=_parse_float(raw.get("highPrice")),
        low_price=_parse_float(raw.get("lowPrice")),
        prev_close_price=_parse_float(raw.get("prevClosePrice")),
        volume=_parse_float(raw.get("volume")),
        quote_volume=_parse_float(raw.get("quoteVolume")),
        close_time=_parse_epoch_ms(raw.get("closeTime")),
    )


def _decode_json_list(response: httpx.Response, *, endpoint: str) -> list[object]:
    try:
        body: object = response.json()
    except ValueError as exc:
        raise SourceFetchError(
            message=f"Binance Vision {endpoint} returned non-JSON body",
            source=_SOURCE_NAME,
            details={"endpoint": endpoint, "original_error": failure_detail(exc)},
        ) from exc
    if not isinstance(body, list):
        raise SourceFetchError(
            message=f"Binance Vision {endpoint} returned unexpected JSON shape",
            source=_SOURCE_NAME,
            details={"endpoint": endpoint},
        )
    return body


def _parse_klines_rows(symbol: str, rows: Sequence[object]) -> pl.DataFrame:
    records: list[dict[str, object]] = []
    for entry in rows:
        if not isinstance(entry, list) or len(entry) < _MIN_KLINE_COLUMNS:
            continue
        open_dt = _parse_epoch_ms(entry[0])
        if open_dt is None:
            continue
        o_val = _parse_float(entry[1])
        h_val = _parse_float(entry[2])
        l_val = _parse_float(entry[3])
        c_val = _parse_float(entry[4])
        if None in (o_val, h_val, l_val, c_val):
            continue
        try:
            trades = int(str(entry[8]))
        except (TypeError, ValueError):
            trades = 0
        records.append(
            {
                "symbol": symbol,
                "trade_date": open_dt.date(),
                "open": o_val,
                "high": h_val,
                "low": l_val,
                "close": c_val,
                "volume": _parse_float(entry[5]),
                "quote_amount": _parse_float(entry[7]),
                "trade_count": trades,
            }
        )
    if not records:
        return pl.DataFrame(schema=_KLINE_SCHEMA)
    return (
        pl.DataFrame(records, schema=_KLINE_SCHEMA)
        .unique(subset=["symbol", "trade_date"], keep="last")
        .sort("trade_date")
    )


class BinanceVisionClient:
    """Narrow public HTTP JSON client for ``data-api.binance.vision``."""

    def __init__(
        self,
        *,
        base_url: str = BINANCE_VISION_BASE_URL,
        timeout: float = _DEFAULT_TIMEOUT_SECONDS,
        min_request_interval: float = _DEFAULT_MIN_INTERVAL_SECONDS,
        max_attempts: int = 3,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout
        self._max_attempts = max(1, int(max_attempts))
        self._throttle = MinIntervalThrottle(min_request_interval)
        self._client = httpx.Client(base_url=self._base_url, timeout=self._timeout)

    def close(self) -> None:
        """Close underlying sync HTTP client."""
        self._client.close()

    def __enter__(self) -> BinanceVisionClient:
        """Enter context manager."""
        return self

    def __exit__(self, *args: object) -> None:
        """Exit context manager and close HTTP client."""
        self.close()

    def _raise_for_status(self, response: httpx.Response, *, endpoint: str) -> None:
        try:
            response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            if status == _HTTP_TOO_MANY_REQUESTS:
                err = SourceRateLimitError(
                    message="Binance Vision rate limit exceeded (429)",
                    source=_SOURCE_NAME,
                    limit=5,
                    window=1,
                )
                retry_after = exc.response.headers.get("Retry-After")
                if retry_after:
                    err.details["retry_after"] = retry_after
                raise err from exc
            raise SourceFetchError(
                message=f"Binance Vision HTTP {status} on {endpoint}",
                source=_SOURCE_NAME,
                details={
                    "endpoint": endpoint,
                    "status_code": status,
                    "retryable": status in _TRANSIENT_STATUSES,
                    "original_error": failure_detail(exc),
                },
            ) from exc

    def _request_sync(
        self, endpoint: str, params: dict[str, str | int]
    ) -> httpx.Response:
        last_exc: BaseException | None = None
        for attempt in range(1, self._max_attempts + 1):
            try:
                self._throttle.wait()
                response = observe_provider_request(
                    _SOURCE_NAME,
                    endpoint,
                    lambda: self._client.get(endpoint, params=params),
                )
                self._raise_for_status(response, endpoint=endpoint)
                return response
            except SourceRateLimitError as exc:
                last_exc = exc
                if attempt >= self._max_attempts:
                    raise
                delay = retry_after_backoff_seconds(
                    str(exc.details.get("retry_after") or ""),
                    attempt=attempt,
                    base_seconds=1.0,
                    cap_seconds=15.0,
                )
                time.sleep(delay)
            except SourceFetchError as exc:
                if not exc.details.get("retryable") or attempt >= self._max_attempts:
                    raise
                last_exc = exc
                time.sleep(min(2.0 ** (attempt - 1), 8.0))
            except httpx.RequestError as exc:
                err = SourceFetchError(
                    message=f"Binance Vision network error on {endpoint}",
                    source=_SOURCE_NAME,
                    details={
                        "endpoint": endpoint,
                        "original_error": failure_detail(exc),
                    },
                )
                last_exc = err
                if attempt >= self._max_attempts:
                    raise err from exc
                time.sleep(min(2.0 ** (attempt - 1), 8.0))
        if last_exc is not None:  # pragma: no cover - loop always raises/returns
            raise last_exc
        msg = "Binance Vision request loop terminated unexpectedly"
        raise SourceFetchError(message=msg, source=_SOURCE_NAME)  # pragma: no cover

    @staticmethod
    def _next_kline_cursor(
        page: list[object], *, canonical: str, cursor_ms: int
    ) -> int:
        last_row = page[-1]
        if not isinstance(last_row, list) or not last_row:
            raise SourceFetchError(
                message=f"Binance Vision klines malformed tail row for {canonical}",
                source=_SOURCE_NAME,
                details={"symbol": canonical},
            )
        try:
            last_open_ms = int(str(last_row[0]))
        except (TypeError, ValueError) as exc:
            raise SourceFetchError(
                message=f"Binance Vision klines invalid openTime for {canonical}",
                source=_SOURCE_NAME,
                details={"symbol": canonical},
            ) from exc
        next_ms = last_open_ms + _DAY_MS
        if next_ms <= cursor_ms:
            raise SourceFetchError(
                message=f"Binance Vision klines did not advance for {canonical}",
                source=_SOURCE_NAME,
                details={"symbol": canonical, "cursor_ms": cursor_ms},
            )
        return next_ms

    def fetch_daily_klines(
        self,
        symbol: str,
        *,
        start_date: date,
        end_date: date,
        page_limit: int = _DEFAULT_PAGE_LIMIT,
    ) -> pl.DataFrame:
        """Fetch UTC 1d klines for one whitelisted symbol in the date range."""
        canonical = _validate_symbol(symbol)
        if end_date < start_date:
            return pl.DataFrame(schema=_KLINE_SCHEMA)
        limit = max(1, min(_DEFAULT_PAGE_LIMIT, int(page_limit)))
        cursor_ms = int(
            datetime(
                start_date.year, start_date.month, start_date.day, tzinfo=UTC
            ).timestamp()
            * 1000
        )
        end_ms = (
            int(
                datetime(
                    end_date.year, end_date.month, end_date.day, tzinfo=UTC
                ).timestamp()
                * 1000
            )
            + _DAY_MS
            - 1
        )

        collected: list[object] = []
        completed = False
        for _ in range(_MAX_PAGES):
            if cursor_ms > end_ms:
                completed = True
                break
            response = self._request_sync(
                "/api/v3/klines",
                params={
                    "symbol": canonical,
                    "interval": "1d",
                    "startTime": cursor_ms,
                    "endTime": end_ms,
                    "limit": limit,
                },
            )
            page = _decode_json_list(response, endpoint="/api/v3/klines")
            if not page:
                completed = True
                break
            collected.extend(page)
            if len(page) < limit:
                completed = True
                break
            cursor_ms = self._next_kline_cursor(
                page, canonical=canonical, cursor_ms=cursor_ms
            )
            if cursor_ms > end_ms:
                completed = True
                break

        if not completed:
            raise SourceFetchError(
                message=(
                    f"Binance Vision klines pagination exceeded {_MAX_PAGES} pages "
                    f"for {canonical}"
                ),
                source=_SOURCE_NAME,
                details={"symbol": canonical, "max_pages": _MAX_PAGES},
            )

        frame = _parse_klines_rows(canonical, collected)
        if frame.is_empty():
            return frame
        return frame.filter(
            (pl.col("trade_date") >= start_date) & (pl.col("trade_date") <= end_date)
        )

    def fetch_24hr_tickers(
        self, symbols: Sequence[str] | None = None
    ) -> list[BinanceTicker24hr]:
        """Fetch 24hr tickers in one single batch HTTP GET for whitelisted symbols."""
        target = (
            list(DEFAULT_CRYPTO_SYMBOLS)
            if symbols is None
            else [_validate_symbol(s) for s in symbols]
        )
        if not target:
            return []
        response = self._request_sync(
            "/api/v3/ticker/24hr",
            params={"symbols": json.dumps(target, separators=(",", ":"))},
        )
        items = _decode_json_list(response, endpoint="/api/v3/ticker/24hr")
        return [_parse_ticker_item(item) for item in items]

    async def afetch_24hr_tickers(
        self, symbols: Sequence[str] | None = None
    ) -> list[BinanceTicker24hr]:
        """Async single-batch 24hr ticker fetch for Tier 2 live dashboard."""
        target = (
            list(DEFAULT_CRYPTO_SYMBOLS)
            if symbols is None
            else [_validate_symbol(s) for s in symbols]
        )
        if not target:
            return []
        params = {"symbols": json.dumps(target, separators=(",", ":"))}
        await self._throttle.await_wait()
        async with httpx.AsyncClient(
            base_url=self._base_url, timeout=self._timeout
        ) as client:
            try:
                response = await observe_provider_request_async(
                    _SOURCE_NAME,
                    "/api/v3/ticker/24hr",
                    lambda: client.get("/api/v3/ticker/24hr", params=params),
                )
            except httpx.RequestError as exc:
                raise SourceFetchError(
                    message="Binance Vision async network error on /api/v3/ticker/24hr",
                    source=_SOURCE_NAME,
                    details={"original_error": failure_detail(exc)},
                ) from exc
            self._raise_for_status(response, endpoint="/api/v3/ticker/24hr")
        items = _decode_json_list(response, endpoint="/api/v3/ticker/24hr")
        return [_parse_ticker_item(item) for item in items]
