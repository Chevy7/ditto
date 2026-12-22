"""Twelve Data Free REST client with 6/min + 700/day quota guard & key redaction."""

from __future__ import annotations

import math
import re
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Final

import httpx
import polars as pl
from ditto_platform.foundation import failure_detail, install_httpx_redaction_filter

from ditto_data.sources.base import (
    SourceAuthenticationError,
    SourceConfigurationError,
    SourceFetchError,
)
from ditto_data.sources.http_evidence import observe_provider_request
from ditto_data.sources.throttle import MinIntervalThrottle

__all__ = [
    "ALLOWED_TWELVEDATA_SYMBOLS",
    "DEFAULT_DAILY_CREDIT_LIMIT",
    "DEFAULT_MIN_REQUEST_INTERVAL_SECONDS",
    "TWELVEDATA_BASE_URL",
    "TwelveDataClient",
    "TwelveDataFetchResult",
]

TWELVEDATA_BASE_URL: Final[str] = "https://api.twelvedata.com"
DEFAULT_MIN_REQUEST_INTERVAL_SECONDS: Final[float] = 10.0  # 6 req/min (< 8/min free)
DEFAULT_DAILY_CREDIT_LIMIT: Final[int] = 700  # hard cap below 800/day free tier

# Free-tier FX & spot precious metals allowlist (paid-locked global indices forbidden).
ALLOWED_TWELVEDATA_SYMBOLS: Final[frozenset[str]] = frozenset(
    {
        "USD/CNH",
        "USD/CNY",
        "EUR/USD",
        "USD/JPY",
        "GBP/USD",
        "AUD/USD",
        "USD/CAD",
        "XAU/USD",
        "XAG/USD",
    }
)

_SOURCE_NAME: Final[str] = "twelvedata"
_DEFAULT_TIMEOUT_SECONDS: Final[float] = 20.0
_MAX_OUTPUTSIZE: Final[int] = 5000
_MAX_PAGES: Final[int] = 10
_HTTP_BAD_REQUEST: Final[int] = 400
_HTTP_UNAUTHORIZED: Final[int] = 401
_HTTP_TOO_MANY_REQUESTS: Final[int] = 429
_ISO_DATE_PREFIX_LEN: Final[int] = 10

_APIKEY_QUERY_RE = re.compile(r"(?i)([?&]apikey=)[^&\s\"']+")
_APIKEY_HEADER_RE = re.compile(r"(?i)(authorization:\s*apikey\s+)[^\s\"',]+")

_DAILY_SCHEMA: Final[dict[str, pl.DataType | type[pl.DataType]]] = {
    "symbol": pl.String,
    "trade_date": pl.Date,
    "open": pl.Float64,
    "high": pl.Float64,
    "low": pl.Float64,
    "close": pl.Float64,
}


@dataclass(frozen=True, slots=True)
class TwelveDataFetchResult:
    """Result envelope allowing deterministic degradation without crashing."""

    frame: pl.DataFrame
    degraded_reason: str | None = None
    credits_consumed: int = 0


def _empty_frame() -> pl.DataFrame:
    return pl.DataFrame(schema=_DAILY_SCHEMA)


def _opt_float(value: object) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = float(str(value))
    except (TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) else None


def _parse_iso_date(raw: object) -> date | None:
    if raw is None:
        return None
    text = str(raw).strip()
    if len(text) < _ISO_DATE_PREFIX_LEN:
        return None
    try:
        return date.fromisoformat(text[:_ISO_DATE_PREFIX_LEN])
    except ValueError:
        return None


def _utc_today() -> date:
    return datetime.now(UTC).date()


def _validate_twelvedata_symbol(raw_symbol: str) -> str:
    cleaned = raw_symbol.strip().upper()
    if cleaned not in ALLOWED_TWELVEDATA_SYMBOLS:
        msg = (
            f"Twelve Data Free REST rejects unsupported/paid symbol {raw_symbol!r}; "
            f"only FX and spot precious metals are permitted"
        )
        raise SourceConfigurationError(message=msg, config_key="twelvedata.symbols")
    return cleaned


class TwelveDataClient:
    """
    Narrow Twelve Data Free REST client (``/time_series`` daily FX/spot-metal only).

    Guarantees:
    - Enforces FX & spot precious-metal allowlist (blocks paid-locked global indices).
    - Strictly throttled to ``6 req/min`` (10s interval) via ``MinIntervalThrottle``.
    - Local daily credit guard capped at ``700 credits/day`` (latches on upstream
      daily-429 exhaustion and resets per UTC calendar day).
    - Missing API key or exhausted quota degrades deterministically with 0 HTTP calls.
    - API key sent via ``Authorization: apikey <key>`` header and 100% redacted as
      ``<redacted>`` from all exceptions, details, and ``httpx`` logger output.
    """

    def __init__(
        self,
        api_key: str | None = None,
        *,
        base_url: str = TWELVEDATA_BASE_URL,
        timeout: float = _DEFAULT_TIMEOUT_SECONDS,
        min_request_interval: float = DEFAULT_MIN_REQUEST_INTERVAL_SECONDS,
        daily_credit_limit: int = DEFAULT_DAILY_CREDIT_LIMIT,
        today_fn: Callable[[], date] | None = None,
    ) -> None:
        self._api_key = (api_key or "").strip()
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout
        self._daily_credit_limit = max(1, int(daily_credit_limit))
        self._today_fn = today_fn or _utc_today
        self._throttle = MinIntervalThrottle(min_request_interval)
        self._quota_lock = threading.Lock()
        self._quota_day: date | None = None
        self._credits_used = 0
        install_httpx_redaction_filter()
        self._client = httpx.Client(base_url=self._base_url, timeout=self._timeout)

    @property
    def is_configured(self) -> bool:
        """Return whether a non-empty Twelve Data API key is configured."""
        return bool(self._api_key)

    @property
    def daily_credits_used(self) -> int:
        """Return credits consumed on the current UTC calendar day."""
        with self._quota_lock:
            self._roll_quota_day_locked()
            return self._credits_used

    @property
    def daily_credits_remaining(self) -> int:
        """Return remaining credits before local hard cap triggers degradation."""
        with self._quota_lock:
            self._roll_quota_day_locked()
            return max(0, self._daily_credit_limit - self._credits_used)

    def close(self) -> None:
        """Close underlying sync HTTP client."""
        self._client.close()

    def __enter__(self) -> TwelveDataClient:
        """Enter context manager."""
        return self

    def __exit__(self, *args: object) -> None:
        """Exit context manager and close HTTP client."""
        self.close()

    def _roll_quota_day_locked(self) -> None:
        today = self._today_fn()
        if self._quota_day != today:
            self._quota_day = today
            self._credits_used = 0

    def _reserve_credit(self, cost: int = 1) -> bool:
        with self._quota_lock:
            self._roll_quota_day_locked()
            if self._credits_used + cost > self._daily_credit_limit:
                return False
            self._credits_used += cost
            return True

    def _saturate_daily_quota(self) -> None:
        with self._quota_lock:
            self._roll_quota_day_locked()
            self._credits_used = self._daily_credit_limit

    def _scrub_secret(self, text: str) -> str:
        cleaned = _APIKEY_QUERY_RE.sub(r"\1<redacted>", text)
        cleaned = _APIKEY_HEADER_RE.sub(r"\1<redacted>", cleaned)
        if self._api_key:
            cleaned = cleaned.replace(self._api_key, "<redacted>")
        return cleaned

    def _safe_error_detail(self, exc: BaseException) -> str:
        return self._scrub_secret(failure_detail(exc))

    def _parse_values(
        self, symbol: str, values: object, *, start_date: date, end_date: date
    ) -> tuple[pl.DataFrame, int]:
        if not isinstance(values, list) or not values:
            return _empty_frame(), 0
        rows: list[dict[str, object]] = []
        for item in values:
            if not isinstance(item, dict):
                continue
            day = _parse_iso_date(item.get("datetime"))
            if day is None or day < start_date or day > end_date:
                continue
            o_val = _opt_float(item.get("open"))
            h_val = _opt_float(item.get("high"))
            l_val = _opt_float(item.get("low"))
            c_val = _opt_float(item.get("close"))
            if None in (o_val, h_val, l_val, c_val):
                continue
            rows.append(
                {
                    "symbol": symbol,
                    "trade_date": day,
                    "open": o_val,
                    "high": h_val,
                    "low": l_val,
                    "close": c_val,
                }
            )
        if not rows:
            return _empty_frame(), len(values)
        frame = (
            pl.DataFrame(rows, schema=_DAILY_SCHEMA)
            .unique(subset=["symbol", "trade_date"], keep="last")
            .sort("trade_date")
        )
        return frame, len(values)

    def _classify_rate_limit(self, raw_message: str) -> str:
        lowered = raw_message.lower()
        if "day" in lowered or "daily" in lowered:
            self._saturate_daily_quota()
            return "twelvedata_daily_quota_exhausted"
        return "twelvedata_rate_limited"

    def _handle_error_body(
        self, body: dict[str, object], *, symbol: str
    ) -> tuple[pl.DataFrame, str | None, int]:
        raw_code = body.get("code")
        code = int(raw_code) if isinstance(raw_code, int) else None
        raw_msg = self._scrub_secret(str(body.get("message") or ""))
        if code == _HTTP_UNAUTHORIZED:
            raise SourceAuthenticationError(
                message=f"Twelve Data authentication failed: {raw_msg}",
                source=_SOURCE_NAME,
            )
        if code == _HTTP_TOO_MANY_REQUESTS:
            return _empty_frame(), self._classify_rate_limit(raw_msg), 0
        raise SourceFetchError(
            message=f"Twelve Data API error for {symbol}: {raw_msg}",
            source=_SOURCE_NAME,
            details={"symbol": symbol, "code": code, "original_error": raw_msg[:300]},
        )

    def _decode_page_response(
        self,
        response: httpx.Response,
        *,
        symbol: str,
        start_date: date,
        end_date: date,
    ) -> tuple[pl.DataFrame, str | None, int]:
        if response.status_code == _HTTP_TOO_MANY_REQUESTS:
            msg = ""
            try:
                body_429: object = response.json()
                if isinstance(body_429, dict):
                    msg = self._scrub_secret(str(body_429.get("message") or ""))
            except ValueError:
                msg = self._scrub_secret(response.text)
            return _empty_frame(), self._classify_rate_limit(msg), 0
        if response.status_code == _HTTP_UNAUTHORIZED:
            raise SourceAuthenticationError(
                message="Twelve Data authentication failed (401)",
                source=_SOURCE_NAME,
            )
        if response.status_code >= _HTTP_BAD_REQUEST:
            raise SourceFetchError(
                message=f"Twelve Data HTTP {response.status_code} for {symbol}",
                source=_SOURCE_NAME,
                details={
                    "symbol": symbol,
                    "status_code": response.status_code,
                    "original_error": self._scrub_secret(response.text)[:300],
                },
            )
        try:
            body: object = response.json()
        except ValueError as exc:
            raise SourceFetchError(
                message=f"Twelve Data returned non-JSON body for {symbol}",
                source=_SOURCE_NAME,
                details={
                    "symbol": symbol,
                    "original_error": self._safe_error_detail(exc),
                },
            ) from exc
        if not isinstance(body, dict):
            raise SourceFetchError(
                message=f"Twelve Data returned unexpected JSON root for {symbol}",
                source=_SOURCE_NAME,
                details={"symbol": symbol},
            )
        if body.get("status") == "error":
            return self._handle_error_body(body, symbol=symbol)
        frame, raw_count = self._parse_values(
            symbol, body.get("values"), start_date=start_date, end_date=end_date
        )
        return frame, None, raw_count

    def _fetch_single_page(
        self,
        symbol: str,
        *,
        cursor_start: date,
        end_date: date,
        page_size: int,
    ) -> tuple[pl.DataFrame, str | None, int]:
        params: dict[str, str | int] = {
            "symbol": symbol,
            "interval": "1day",
            "start_date": cursor_start.isoformat(),
            "end_date": end_date.isoformat(),
            "outputsize": page_size,
            "order": "ASC",
        }
        headers = {"Authorization": f"apikey {self._api_key}"}
        try:
            self._throttle.wait()
            response = observe_provider_request(
                _SOURCE_NAME,
                "/time_series",
                lambda: self._client.get(
                    "/time_series", params=params, headers=headers
                ),
            )
        except httpx.RequestError as exc:
            detail = self._safe_error_detail(exc)
            raise SourceFetchError(
                message=f"Twelve Data network error for {symbol}",
                source=_SOURCE_NAME,
                details={"symbol": symbol, "original_error": detail},
            ) from exc
        return self._decode_page_response(
            response, symbol=symbol, start_date=cursor_start, end_date=end_date
        )

    @staticmethod
    def _next_bar_cursor(
        page_frame: pl.DataFrame, *, cleaned: str, cursor: date, end_date: date
    ) -> date | None:
        if page_frame.is_empty():
            return None
        max_day = page_frame.get_column("trade_date").max()
        if not isinstance(max_day, date) or max_day >= end_date:
            return None
        next_cursor = max_day + timedelta(days=1)
        if next_cursor <= cursor:
            raise SourceFetchError(
                message=f"Twelve Data pagination did not advance for {cleaned}",
                source=_SOURCE_NAME,
                details={"symbol": cleaned, "cursor": cursor.isoformat()},
            )
        return next_cursor

    def fetch_daily_bars(
        self,
        symbol: str,
        *,
        start_date: date,
        end_date: date,
        outputsize: int = _MAX_OUTPUTSIZE,
    ) -> TwelveDataFetchResult:
        """Fetch 1-day OHLC bars from ``/time_series`` with pagination & guards."""
        cleaned = _validate_twelvedata_symbol(symbol)
        if not self._api_key:
            return TwelveDataFetchResult(
                frame=_empty_frame(),
                degraded_reason="twelvedata_api_key_unconfigured",
                credits_consumed=0,
            )
        if end_date < start_date:
            return TwelveDataFetchResult(frame=_empty_frame(), credits_consumed=0)

        page_size = max(1, min(_MAX_OUTPUTSIZE, int(outputsize)))
        cursor = start_date
        parts: list[pl.DataFrame] = []
        credits_used = 0
        for _ in range(_MAX_PAGES):
            if not self._reserve_credit(1):
                return TwelveDataFetchResult(
                    frame=_empty_frame(),
                    degraded_reason="twelvedata_daily_quota_exhausted",
                    credits_consumed=credits_used,
                )
            credits_used += 1
            page_frame, degraded, raw_count = self._fetch_single_page(
                cleaned,
                cursor_start=cursor,
                end_date=end_date,
                page_size=page_size,
            )
            if degraded is not None:
                return TwelveDataFetchResult(
                    frame=_empty_frame(),
                    degraded_reason=degraded,
                    credits_consumed=credits_used,
                )
            if not page_frame.is_empty():
                parts.append(page_frame)
            if raw_count < page_size:
                break
            next_cursor = self._next_bar_cursor(
                page_frame, cleaned=cleaned, cursor=cursor, end_date=end_date
            )
            if next_cursor is None:
                break
            cursor = next_cursor
        else:
            raise SourceFetchError(
                message=(
                    f"Twelve Data pagination exceeded {_MAX_PAGES} pages for {cleaned}"
                ),
                source=_SOURCE_NAME,
                details={"symbol": cleaned, "max_pages": _MAX_PAGES},
            )

        if not parts:
            return TwelveDataFetchResult(
                frame=_empty_frame(), credits_consumed=credits_used
            )
        merged = (
            pl.concat(parts, how="vertical")
            .unique(subset=["symbol", "trade_date"], keep="last")
            .sort("trade_date")
        )
        return TwelveDataFetchResult(frame=merged, credits_consumed=credits_used)
