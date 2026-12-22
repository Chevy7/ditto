"""CNBC pipe-batched live quote JSON client (Tier 2 in-memory dashboard only)."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Final

import httpx
from ditto_platform.foundation import failure_detail

from ditto_data.sources.base import SourceFetchError
from ditto_data.sources.http_evidence import (
    observe_provider_request,
    observe_provider_request_async,
)
from ditto_data.sources.throttle import MinIntervalThrottle

__all__ = [
    "CNBC_QUOTE_BASE_URL",
    "CnbcBatchQuoteClient",
    "CnbcQuoteItem",
]

CNBC_QUOTE_BASE_URL: Final[str] = (
    "https://quote.cnbc.com/quote-html-webservice/restQuote/symbolType/symbol"
)

_SOURCE_NAME: Final[str] = "cnbc_batch"
_DEFAULT_MIN_INTERVAL_SECONDS: Final[float] = 5.0
_DEFAULT_TIMEOUT_SECONDS: Final[float] = 3.0
_EMPTY_TOKENS: Final[frozenset[str]] = frozenset(
    {"", "N/A", "NA", "NAN", "--", "UNCH", "NONE"}
)
_DEFAULT_USER_AGENT: Final[str] = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


@dataclass(frozen=True, slots=True)
class CnbcQuoteItem:
    """Normalized quote snapshot parsed from CNBC ``FormattedQuote``."""

    symbol: str
    name: str | None
    last: float | None
    is_yield_percent: bool
    change: float | None
    change_rate: float | None
    high: float | None
    low: float | None
    previous_close: float | None
    last_time: datetime | None
    last_time_raw: str | None
    is_realtime: bool
    market_state: str | None
    currency: str | None


def _parse_numeric(
    raw: object, *, force_percent_scale: bool = False
) -> tuple[float | None, bool]:
    """Parse CNBC numeric/percent string; percent values convert to 0..1 ratio."""
    if raw is None or isinstance(raw, bool):
        return None, False
    text = str(raw).strip()
    if text.upper() in _EMPTY_TOKENS:
        return None, False
    is_percent = text.endswith("%")
    cleaned = text.rstrip("%").replace(",", "").replace("+", "").strip()
    try:
        value = float(cleaned)
    except ValueError:
        return None, is_percent
    if not math.isfinite(value):
        return None, is_percent
    if is_percent or force_percent_scale:
        return value / 100.0, is_percent
    return value, is_percent


def _parse_change_rate(raw: object) -> float | None:
    if raw is None or isinstance(raw, bool):
        return None
    text = str(raw).strip()
    if text.upper() in _EMPTY_TOKENS:
        return None
    cleaned = text.rstrip("%").replace(",", "").replace("+", "").strip()
    try:
        value = float(cleaned) / 100.0
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def _parse_cnbc_time(raw_msec: object, raw_iso: object) -> datetime | None:
    """Parse UTC timestamp from ``last_time_msec`` or tz-aware ISO ``last_time``."""
    if raw_msec is not None:
        try:
            ms = int(str(raw_msec).strip())
            if ms > 0:
                return datetime.fromtimestamp(ms / 1000.0, tz=UTC)
        except ValueError:
            pass
    if isinstance(raw_iso, str) and raw_iso.strip():
        iso = raw_iso.strip()
        if iso.endswith("Z"):
            iso = f"{iso[:-1]}+00:00"
        try:
            dt = datetime.fromisoformat(iso)
        except ValueError:
            return None
        # Fail closed on naive timestamps rather than guessing UTC.
        if dt.tzinfo is None:
            return None
        return dt.astimezone(UTC)
    return None


def _parse_realtime_flag(raw: object) -> bool:
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, str):
        return raw.strip().lower() == "true"
    return False


def _parse_quote_dict(entry: dict[str, object]) -> CnbcQuoteItem | None:
    symbol = str(entry.get("symbol") or "").strip()
    if not symbol:
        return None
    last_val, is_yield_pct = _parse_numeric(entry.get("last"))
    high_val, _ = _parse_numeric(entry.get("high"), force_percent_scale=is_yield_pct)
    low_val, _ = _parse_numeric(entry.get("low"), force_percent_scale=is_yield_pct)
    prev_val, _ = _parse_numeric(
        entry.get("previous_day_closing"), force_percent_scale=is_yield_pct
    )
    change_val, _ = _parse_numeric(
        entry.get("change"), force_percent_scale=is_yield_pct
    )
    last_time_raw = (
        str(entry["last_time"]).strip() if entry.get("last_time") is not None else None
    )
    return CnbcQuoteItem(
        symbol=symbol,
        name=str(entry["name"]).strip() if entry.get("name") else None,
        last=last_val,
        is_yield_percent=is_yield_pct,
        change=change_val,
        change_rate=_parse_change_rate(entry.get("change_pct")),
        high=high_val,
        low=low_val,
        previous_close=prev_val,
        last_time=_parse_cnbc_time(entry.get("last_time_msec"), last_time_raw),
        last_time_raw=last_time_raw,
        is_realtime=_parse_realtime_flag(entry.get("realTime")),
        market_state=(
            str(entry["curmktstatus"]).strip() if entry.get("curmktstatus") else None
        ),
        currency=(
            str(entry["currencyCode"]).strip() if entry.get("currencyCode") else None
        ),
    )


def _decode_batch_response(response: httpx.Response) -> list[CnbcQuoteItem]:
    try:
        payload: object = response.json()
    except ValueError as exc:
        raise SourceFetchError(
            message="CNBC Batch Quote returned non-JSON body",
            source=_SOURCE_NAME,
            details={"original_error": failure_detail(exc)},
        ) from exc
    if not isinstance(payload, dict):
        raise SourceFetchError(
            message="CNBC Batch Quote returned invalid JSON root",
            source=_SOURCE_NAME,
        )
    wrapper = payload.get("FormattedQuoteResult")
    if not isinstance(wrapper, dict):
        raise SourceFetchError(
            message="CNBC Batch Quote missing FormattedQuoteResult",
            source=_SOURCE_NAME,
        )
    raw_quotes = wrapper.get("FormattedQuote")
    if raw_quotes is None:
        return []
    entries: list[object] = (
        [raw_quotes]
        if isinstance(raw_quotes, dict)
        else (raw_quotes if isinstance(raw_quotes, list) else [])
    )
    items: list[CnbcQuoteItem] = []
    for entry in entries:
        if isinstance(entry, dict):
            parsed = _parse_quote_dict(entry)
            if parsed is not None:
                items.append(parsed)
    return items


class CnbcBatchQuoteClient:
    """Single-request ``|``-batched live quote client for CNBC."""

    def __init__(
        self,
        *,
        base_url: str = CNBC_QUOTE_BASE_URL,
        timeout: float = _DEFAULT_TIMEOUT_SECONDS,
        min_request_interval: float = _DEFAULT_MIN_INTERVAL_SECONDS,
        user_agent: str = _DEFAULT_USER_AGENT,
    ) -> None:
        self._base_url = base_url
        self._timeout = timeout
        self._throttle = MinIntervalThrottle(min_request_interval)
        self._headers = {
            "User-Agent": user_agent,
            "Accept": "application/json",
        }
        self._client = httpx.Client(timeout=self._timeout, headers=self._headers)

    def close(self) -> None:
        """Close underlying sync HTTP client."""
        self._client.close()

    def __enter__(self) -> CnbcBatchQuoteClient:
        """Enter context manager."""
        return self

    def __exit__(self, *args: object) -> None:
        """Exit context manager and close HTTP client."""
        self.close()

    @staticmethod
    def _build_params(symbols: Sequence[str]) -> dict[str, str]:
        cleaned = [s.strip() for s in symbols if s and s.strip()]
        return {
            "symbols": "|".join(cleaned),
            "requestMethod": "itv",
            "noform": "1",
            "partnerId": "2",
            "fund": "1",
            "exthrs": "1",
            "output": "json",
            "events": "1",
        }

    def fetch_batch_quotes(self, symbols: Sequence[str]) -> list[CnbcQuoteItem]:
        """Fetch quotes for all ``symbols`` in a single pipe-joined GET request."""
        cleaned = [s.strip() for s in symbols if s and s.strip()]
        if not cleaned:
            return []
        params = self._build_params(cleaned)
        try:
            self._throttle.wait()
            response = observe_provider_request(
                _SOURCE_NAME,
                "restQuote",
                lambda: self._client.get(self._base_url, params=params),
            )
            response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            raise SourceFetchError(
                message=f"CNBC Batch Quote HTTP {exc.response.status_code}",
                source=_SOURCE_NAME,
                details={
                    "status_code": exc.response.status_code,
                    "original_error": failure_detail(exc),
                },
            ) from exc
        except httpx.RequestError as exc:
            raise SourceFetchError(
                message="CNBC Batch Quote network error",
                source=_SOURCE_NAME,
                details={"original_error": failure_detail(exc)},
            ) from exc
        return _decode_batch_response(response)

    async def afetch_batch_quotes(self, symbols: Sequence[str]) -> list[CnbcQuoteItem]:
        """Async single-request pipe-joined batch quote fetch for Tier 2 dashboard."""
        cleaned = [s.strip() for s in symbols if s and s.strip()]
        if not cleaned:
            return []
        params = self._build_params(cleaned)
        await self._throttle.await_wait()
        async with httpx.AsyncClient(
            timeout=self._timeout, headers=self._headers
        ) as client:
            try:
                response = await observe_provider_request_async(
                    _SOURCE_NAME,
                    "restQuote",
                    lambda: client.get(self._base_url, params=params),
                )
                response.raise_for_status()
            except httpx.HTTPStatusError as exc:
                raise SourceFetchError(
                    message=f"CNBC Batch Quote HTTP {exc.response.status_code}",
                    source=_SOURCE_NAME,
                    details={
                        "status_code": exc.response.status_code,
                        "original_error": failure_detail(exc),
                    },
                ) from exc
            except httpx.RequestError as exc:
                raise SourceFetchError(
                    message="CNBC Batch Quote async network error",
                    source=_SOURCE_NAME,
                    details={"original_error": failure_detail(exc)},
                ) from exc
        return _decode_batch_response(response)
