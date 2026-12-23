"""Yahoo Finance v8 chart JSON client with 3-state circuit breaker."""

from __future__ import annotations

import math
import time
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Final
from urllib.parse import quote
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx
import polars as pl
from ditto_platform.foundation import failure_detail

from ditto_data.sources.base import (
    SourceConfigurationError,
    SourceFetchError,
    SourceRateLimitError,
)
from ditto_data.sources.circuit_breaker import CircuitBreaker, CircuitOpenError
from ditto_data.sources.http_evidence import (
    observe_provider_request,
    observe_provider_request_async,
)
from ditto_data.sources.throttle import (
    MinIntervalThrottle,
    retry_after_backoff_seconds,
)

__all__ = [
    "YAHOO_CHART_BASE_URL",
    "YahooChartClient",
    "YahooQuoteSnapshot",
]

YAHOO_CHART_BASE_URL: Final[str] = "https://query1.finance.yahoo.com"

_SOURCE_NAME: Final[str] = "yahoo_chart"
_DEFAULT_MIN_INTERVAL_SECONDS: Final[float] = 0.5  # 2 req/s
_DEFAULT_TIMEOUT_SECONDS: Final[float] = 15.0
_DEFAULT_USER_AGENT: Final[str] = "Ditto/1.0"
# Verified broken on Yahoo v8 (returns only 1 truncated bar).
_FORBIDDEN_HISTORY_SYMBOLS: Final[frozenset[str]] = frozenset({"CNH=X"})
_TRANSIENT_STATUSES: Final[frozenset[int]] = frozenset({500, 502, 503, 504})
_HTTP_TOO_MANY_REQUESTS: Final[int] = 429

_DAILY_BAR_SCHEMA: Final[dict[str, pl.DataType | type[pl.DataType]]] = {
    "symbol": pl.String,
    "trade_date": pl.Date,
    "open": pl.Float64,
    "high": pl.Float64,
    "low": pl.Float64,
    "close": pl.Float64,
    "volume": pl.Float64,
}


@dataclass(frozen=True, slots=True)
class YahooQuoteSnapshot:
    """Latest quote metadata parsed from Yahoo Finance v8 ``chart.result[0].meta``."""

    symbol: str
    last_price: float
    previous_close: float | None
    change_amount: float | None
    change_rate: float | None
    day_high: float | None
    day_low: float | None
    quote_time: datetime | None
    market_state: str | None
    currency: str | None
    exchange_name: str | None
    exchange_data_delayed_by: int | None = None


def _opt_float(value: object) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = float(str(value))
    except (TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) else None


def _resolve_tz(meta: dict[str, object]) -> ZoneInfo | UTC.__class__:
    tz_name = meta.get("exchangeTimezoneName")
    if isinstance(tz_name, str) and tz_name.strip():
        try:
            return ZoneInfo(tz_name.strip())
        except ZoneInfoNotFoundError:
            return UTC
    return UTC


def _extract_chart_result(
    response: httpx.Response, *, symbol: str
) -> dict[str, object] | None:
    try:
        payload: object = response.json()
    except ValueError as exc:
        raise SourceFetchError(
            message=f"Yahoo Chart returned non-JSON body for {symbol}",
            source=_SOURCE_NAME,
            details={"symbol": symbol, "original_error": failure_detail(exc)},
        ) from exc
    if not isinstance(payload, dict):
        raise SourceFetchError(
            message=f"Yahoo Chart returned invalid JSON root for {symbol}",
            source=_SOURCE_NAME,
            details={"symbol": symbol},
        )
    chart = payload.get("chart")
    if not isinstance(chart, dict):
        raise SourceFetchError(
            message=f"Yahoo Chart payload missing 'chart' object for {symbol}",
            source=_SOURCE_NAME,
            details={"symbol": symbol},
        )
    error = chart.get("error")
    if error is not None:
        code = error.get("code") if isinstance(error, dict) else str(error)
        desc = error.get("description") if isinstance(error, dict) else ""
        raise SourceFetchError(
            message=f"Yahoo Chart API error for {symbol}: {code} {desc}".strip(),
            source=_SOURCE_NAME,
            details={"symbol": symbol, "error_code": str(code)},
        )
    results = chart.get("result")
    if not isinstance(results, list) or not results:
        return None
    first = results[0]
    return first if isinstance(first, dict) else None


def _parse_daily_bars(symbol: str, result: dict[str, object] | None) -> pl.DataFrame:
    if result is None:
        return pl.DataFrame(schema=_DAILY_BAR_SCHEMA)
    meta_raw = result.get("meta")
    meta: dict[str, object] = meta_raw if isinstance(meta_raw, dict) else {}
    tz = _resolve_tz(meta)
    timestamps = result.get("timestamp")
    indicators = result.get("indicators")
    if not isinstance(timestamps, list) or not isinstance(indicators, dict):
        return pl.DataFrame(schema=_DAILY_BAR_SCHEMA)
    quotes = indicators.get("quote")
    if not isinstance(quotes, list) or not quotes or not isinstance(quotes[0], dict):
        return pl.DataFrame(schema=_DAILY_BAR_SCHEMA)
    quote_block: dict[str, object] = quotes[0]

    opens = quote_block.get("open")
    highs = quote_block.get("high")
    lows = quote_block.get("low")
    closes = quote_block.get("close")
    volumes = quote_block.get("volume")
    if not isinstance(closes, list):
        return pl.DataFrame(schema=_DAILY_BAR_SCHEMA)

    open_list = opens if isinstance(opens, list) else []
    high_list = highs if isinstance(highs, list) else []
    low_list = lows if isinstance(lows, list) else []
    vol_list = volumes if isinstance(volumes, list) else []

    rows: list[dict[str, object]] = []
    for idx, raw_ts in enumerate(timestamps):
        if idx >= len(closes):
            break
        close_val = _opt_float(closes[idx])
        if close_val is None:
            continue
        try:
            ts_int = int(str(raw_ts))
        except (TypeError, ValueError):
            continue
        local_day = datetime.fromtimestamp(ts_int, tz=UTC).astimezone(tz).date()
        o_val = _opt_float(open_list[idx]) if idx < len(open_list) else None
        h_val = _opt_float(high_list[idx]) if idx < len(high_list) else None
        l_val = _opt_float(low_list[idx]) if idx < len(low_list) else None
        v_val = _opt_float(vol_list[idx]) if idx < len(vol_list) else None
        o_clean = o_val if o_val is not None else close_val
        h_clean = max(h_val if h_val is not None else close_val, o_clean, close_val)
        l_clean = min(l_val if l_val is not None else close_val, o_clean, close_val)
        rows.append(
            {
                "symbol": symbol,
                "trade_date": local_day,
                "open": o_clean,
                "high": h_clean,
                "low": l_clean,
                "close": close_val,
                "volume": v_val,
            }
        )
    if not rows:
        return pl.DataFrame(schema=_DAILY_BAR_SCHEMA)
    return (
        pl.DataFrame(rows, schema=_DAILY_BAR_SCHEMA)
        .unique(subset=["symbol", "trade_date"], keep="last")
        .sort("trade_date")
    )


def _parse_quote_snapshot(
    symbol: str, result: dict[str, object] | None
) -> YahooQuoteSnapshot | None:
    if result is None:
        return None
    meta = result.get("meta")
    if not isinstance(meta, dict):
        return None
    last_price = _opt_float(meta.get("regularMarketPrice"))
    if last_price is None:
        return None
    prev_close = _opt_float(meta.get("previousClose") or meta.get("chartPreviousClose"))
    change_amount: float | None = None
    change_rate: float | None = None
    if prev_close is not None and prev_close > 0.0:
        change_amount = last_price - prev_close
        change_rate = change_amount / prev_close
    raw_time = meta.get("regularMarketTime")
    quote_time: datetime | None = None
    if raw_time is not None:
        try:
            quote_time = datetime.fromtimestamp(int(str(raw_time)), tz=UTC)
        except (TypeError, ValueError):
            quote_time = None
    raw_delay = meta.get("exchangeDataDelayedBy")
    delay_minutes: int | None = None
    if raw_delay is not None and not isinstance(raw_delay, bool):
        try:
            delay_minutes = int(str(raw_delay))
        except (TypeError, ValueError):
            delay_minutes = None
    return YahooQuoteSnapshot(
        symbol=symbol,
        last_price=last_price,
        previous_close=prev_close,
        change_amount=change_amount,
        change_rate=change_rate,
        day_high=_opt_float(meta.get("regularMarketDayHigh")),
        day_low=_opt_float(meta.get("regularMarketDayLow")),
        quote_time=quote_time,
        market_state=(
            str(meta["marketState"]) if meta.get("marketState") is not None else None
        ),
        currency=str(meta["currency"]) if meta.get("currency") is not None else None,
        exchange_name=(
            str(meta["exchangeName"]) if meta.get("exchangeName") is not None else None
        ),
        exchange_data_delayed_by=delay_minutes,
    )


class YahooChartClient:
    """Narrow HTTP JSON client for Yahoo Finance ``/v8/finance/chart/{symbol}``."""

    def __init__(
        self,
        *,
        base_url: str = YAHOO_CHART_BASE_URL,
        timeout: float = _DEFAULT_TIMEOUT_SECONDS,
        min_request_interval: float = _DEFAULT_MIN_INTERVAL_SECONDS,
        max_attempts: int = 3,
        circuit_breaker: CircuitBreaker | None = None,
        user_agent: str = _DEFAULT_USER_AGENT,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout
        self._max_attempts = max(1, int(max_attempts))
        self._throttle = MinIntervalThrottle(min_request_interval)
        self._breaker = circuit_breaker or CircuitBreaker(source=_SOURCE_NAME)
        self._headers = {
            "User-Agent": user_agent,
            "Accept": "application/json",
        }
        self._client = httpx.Client(
            base_url=self._base_url,
            timeout=self._timeout,
            headers=self._headers,
        )

    @property
    def circuit_breaker(self) -> CircuitBreaker:
        """Return the attached 3-state circuit breaker."""
        return self._breaker

    def close(self) -> None:
        """Close underlying sync HTTP client."""
        self._client.close()

    def __enter__(self) -> YahooChartClient:
        """Enter context manager."""
        return self

    def __exit__(self, *args: object) -> None:
        """Exit context manager and close HTTP client."""
        self.close()

    def _classify_response(
        self, response: httpx.Response, *, symbol: str, is_probe: bool
    ) -> None:
        try:
            response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            if status == _HTTP_TOO_MANY_REQUESTS:
                self._breaker.record_transient_failure(
                    is_probe=is_probe, reason="HTTP 429"
                )
                err = SourceRateLimitError(
                    message=f"Yahoo Chart rate limit exceeded (429) for {symbol}",
                    source=_SOURCE_NAME,
                    limit=2,
                    window=1,
                )
                retry_after = exc.response.headers.get("Retry-After")
                if retry_after:
                    err.details["retry_after"] = retry_after
                raise err from exc
            if status in _TRANSIENT_STATUSES:
                self._breaker.record_transient_failure(
                    is_probe=is_probe, reason=f"HTTP {status}"
                )
                raise SourceFetchError(
                    message=f"Yahoo Chart transient HTTP {status} for {symbol}",
                    source=_SOURCE_NAME,
                    details={
                        "symbol": symbol,
                        "status_code": status,
                        "retryable": True,
                        "original_error": failure_detail(exc),
                    },
                ) from exc
            raise SourceFetchError(
                message=f"Yahoo Chart HTTP {status} for {symbol}",
                source=_SOURCE_NAME,
                details={
                    "symbol": symbol,
                    "status_code": status,
                    "retryable": False,
                    "original_error": failure_detail(exc),
                },
            ) from exc

    def _execute_chart_attempt(
        self, path: str, symbol: str, params: dict[str, str | int], *, is_probe: bool
    ) -> dict[str, object] | None:
        settled = False
        try:
            self._throttle.wait()
            response = observe_provider_request(
                _SOURCE_NAME,
                "/v8/finance/chart",
                lambda: self._client.get(path, params=params),
            )
            try:
                self._classify_response(response, symbol=symbol, is_probe=is_probe)
            except (SourceRateLimitError, SourceFetchError) as exc:
                if isinstance(exc, SourceRateLimitError) or exc.details.get(
                    "retryable"
                ):
                    settled = True
                raise
            result = _extract_chart_result(response, symbol=symbol)
            self._breaker.record_success(is_probe=is_probe)
            settled = True
            return result
        except httpx.RequestError as exc:
            detail = failure_detail(exc)
            self._breaker.record_transient_failure(is_probe=is_probe, reason=detail)
            settled = True
            raise SourceFetchError(
                message=f"Yahoo Chart network error for {symbol}",
                source=_SOURCE_NAME,
                details={
                    "symbol": symbol,
                    "retryable": True,
                    "original_error": detail,
                },
            ) from exc
        finally:
            if is_probe and not settled:
                self._breaker.record_non_transient_outcome(is_probe=True)

    def _request_chart_sync(
        self, symbol: str, params: dict[str, str | int]
    ) -> dict[str, object] | None:
        encoded = quote(symbol, safe="=.-")
        path = f"/v8/finance/chart/{encoded}"
        last_exc: BaseException | None = None
        for attempt in range(1, self._max_attempts + 1):
            is_probe = self._breaker.before_request()
            try:
                return self._execute_chart_attempt(
                    path, symbol, params, is_probe=is_probe
                )
            except CircuitOpenError:
                raise
            except SourceRateLimitError as exc:
                last_exc = exc
                if attempt >= self._max_attempts:
                    raise
                delay = retry_after_backoff_seconds(
                    str(exc.details.get("retry_after") or ""),
                    attempt=attempt,
                    base_seconds=1.5,
                    cap_seconds=20.0,
                )
                time.sleep(delay)
            except SourceFetchError as exc:
                if not exc.details.get("retryable"):
                    raise
                last_exc = exc
                if attempt >= self._max_attempts:
                    raise
                time.sleep(min(2.0 ** (attempt - 1), 8.0))
        if last_exc is not None:  # pragma: no cover
            raise last_exc
        return None  # pragma: no cover

    def fetch_daily_bars(
        self,
        symbol: str,
        *,
        start_date: date,
        end_date: date,
    ) -> pl.DataFrame:
        """Fetch daily OHLCV bars for ``symbol`` across ``[start_date, end_date]``."""
        cleaned = symbol.strip()
        if cleaned.upper() in _FORBIDDEN_HISTORY_SYMBOLS:
            msg = (
                f"Yahoo Chart historical bars are forbidden for {cleaned!r} "
                "(upstream returns only a single truncated bar)"
            )
            raise SourceConfigurationError(message=msg, config_key="yahoo.symbol")
        if end_date < start_date:
            return pl.DataFrame(schema=_DAILY_BAR_SCHEMA)
        # Pad -1d / +2d in UTC so UTC+N (BST/AEDT) & UTC-N exchanges never drop edges;
        # post-parse filtering enforces exact [start_date, end_date] inclusivity.
        start_padded = start_date - timedelta(days=1)
        period1 = int(
            datetime(
                start_padded.year, start_padded.month, start_padded.day, tzinfo=UTC
            ).timestamp()
        )
        end_exclusive = end_date + timedelta(days=2)
        period2 = int(
            datetime(
                end_exclusive.year,
                end_exclusive.month,
                end_exclusive.day,
                tzinfo=UTC,
            ).timestamp()
        )
        result = self._request_chart_sync(
            cleaned,
            params={
                "period1": period1,
                "period2": period2,
                "interval": "1d",
                "events": "history",
                "includeAdjustedClose": "false",
            },
        )
        frame = _parse_daily_bars(cleaned, result)
        if frame.is_empty():
            return frame
        return frame.filter(
            (pl.col("trade_date") >= start_date) & (pl.col("trade_date") <= end_date)
        )

    def fetch_quote(self, symbol: str) -> YahooQuoteSnapshot | None:
        """Fetch latest quote metadata snapshot synchronously."""
        cleaned = symbol.strip()
        result = self._request_chart_sync(
            cleaned,
            params={"range": "5d", "interval": "1d", "includeAdjustedClose": "false"},
        )
        return _parse_quote_snapshot(cleaned, result)

    async def afetch_quote(self, symbol: str) -> YahooQuoteSnapshot | None:
        """Fetch latest quote metadata snapshot asynchronously (Tier 2 fallback)."""
        cleaned = symbol.strip()
        encoded = quote(cleaned, safe="=.-")
        path = f"/v8/finance/chart/{encoded}"
        params = {"range": "5d", "interval": "1d", "includeAdjustedClose": "false"}
        is_probe = self._breaker.before_request()
        settled = False
        try:
            await self._throttle.await_wait()
            async with httpx.AsyncClient(
                base_url=self._base_url,
                timeout=self._timeout,
                headers=self._headers,
            ) as client:
                try:
                    response = await observe_provider_request_async(
                        _SOURCE_NAME,
                        "/v8/finance/chart",
                        lambda: client.get(path, params=params),
                    )
                except httpx.RequestError as exc:
                    detail = failure_detail(exc)
                    self._breaker.record_transient_failure(
                        is_probe=is_probe, reason=detail
                    )
                    settled = True
                    raise SourceFetchError(
                        message=f"Yahoo Chart async network error for {cleaned}",
                        source=_SOURCE_NAME,
                        details={"symbol": cleaned, "original_error": detail},
                    ) from exc
                try:
                    self._classify_response(response, symbol=cleaned, is_probe=is_probe)
                except (SourceRateLimitError, SourceFetchError) as exc:
                    if isinstance(exc, SourceRateLimitError) or exc.details.get(
                        "retryable"
                    ):
                        settled = True
                    raise
                result = _extract_chart_result(response, symbol=cleaned)
                self._breaker.record_success(is_probe=is_probe)
                settled = True
                return _parse_quote_snapshot(cleaned, result)
        finally:
            if is_probe and not settled:
                self._breaker.record_non_transient_outcome(is_probe=True)
