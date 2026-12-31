"""Lightweight Tencent ifzq emergency fallback provider for 15m/60m intraday bars."""

from __future__ import annotations

import json
import math
import re
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from typing import Any, Final, cast
from zoneinfo import ZoneInfo

import httpx
import polars as pl

from ditto_data.config.data_source import DataSourceSettings
from ditto_data.errors import DataValidationError, SourceFetchError
from ditto_data.intraday_cache.protocols import (
    BARS_5M_SCHEMA,
    IntradayBarFetchResult,
    IntradayFallbackPeriod,
    LiveBatchQuote,
)

__all__ = [
    "TENCENT_IFZQ_SOURCE_NAME",
    "TENCENT_QT_LIVE_SOURCE_NAME",
    "TencentIfzqFallbackSource",
]

TENCENT_IFZQ_SOURCE_NAME: Final = "tencent_ifzq"
TENCENT_QT_LIVE_SOURCE_NAME: Final = "degraded_tencent_live"
_QT_BASE_URL: Final = "https://qt.gtimg.cn"
_QT_LINE_RE: Final = re.compile(r'v_((?:sh|sz|bj)\d{6})="([^"]*)";')
_QT_MIN_FIELDS: Final = 38
_WAN_TO_CNY: Final = 10_000.0
_QT_IDX_LAST: Final = 3
_QT_IDX_PRE_CLOSE: Final = 4
_QT_IDX_OPEN: Final = 5
_QT_IDX_VOLUME_LOTS: Final = 6
_QT_IDX_OUTER_LOTS: Final = 7
_QT_IDX_INSIDE_LOTS: Final = 8
_QT_IDX_CHANGE_PCT: Final = 32
_QT_IDX_HIGH: Final = 33
_QT_IDX_LOW: Final = 34
_QT_IDX_AMOUNT_WAN: Final = 37
_QT_MAX_SHARD: Final = 60
_SHANGHAI_TZ: Final = ZoneInfo("Asia/Shanghai")
_MKLINE_PATH: Final = "/appstock/app/kline/mkline"
_MAX_FALLBACK_BARS: Final = 320
_LOTS_TO_SHARES: Final = 100.0
_MIN_ROW_FIELDS: Final = 6
_AMOUNT_FIELD_INDEX: Final = 7
_TS_CODE_RE: Final = re.compile(r"^(\d{6})\.(SH|SZ|BJ)$", re.IGNORECASE)
_TDX_CODE_RE: Final = re.compile(r"^(sh|sz|bj)(\d{6})$", re.IGNORECASE)
_PERIOD_TO_KEY: Final[dict[IntradayFallbackPeriod, str]] = {
    "15m": "m15",
    "60m": "m60",
}


def _default_cst_now() -> datetime:
    return datetime.now(_SHANGHAI_TZ)


def _to_tencent_symbol(symbol: str) -> str:
    cleaned = symbol.strip()
    if match := _TS_CODE_RE.fullmatch(cleaned):
        return f"{match.group(2).lower()}{match.group(1)}"
    if match := _TDX_CODE_RE.fullmatch(cleaned):
        return f"{match.group(1).lower()}{match.group(2)}"
    raise DataValidationError(
        f"Invalid A-share/ETF symbol for tencent_ifzq: {symbol!r}",
        source=TENCENT_IFZQ_SOURCE_NAME,
        field="symbol",
    )


def _parse_bar_end(raw: object) -> datetime | None:
    text = str(raw).strip()
    formats = {12: "%Y%m%d%H%M", 14: "%Y%m%d%H%M%S"}
    if text.isdigit():
        if len(text) not in formats:
            return None
        candidates = (formats[len(text)],)
    else:
        candidates = ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S")
    for fmt in candidates:
        try:
            return datetime.strptime(text, fmt).replace(tzinfo=_SHANGHAI_TZ)
        except ValueError:
            continue
    return None


def _parse_float(value: object) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        try:
            parsed = float(value)
        except OverflowError:
            return None
        return parsed if math.isfinite(parsed) else None
    if isinstance(value, str):
        cleaned = value.strip()
        if not cleaned:
            return None
        try:
            parsed = float(cleaned)
        except ValueError:
            return None
        return parsed if math.isfinite(parsed) else None
    return None


def _parse_mkline_rows(rows: Sequence[object]) -> list[dict[str, object]]:
    # Revisions may use different spellings of the same close. Resolve them
    # before validation so a bad last revision cannot revive the old quote.
    latest: dict[datetime, Sequence[object]] = {}
    for row in rows:
        if not isinstance(row, Sequence) or isinstance(row, (str, bytes)) or not row:
            continue
        end = _parse_bar_end(row[0])
        if end is not None:
            latest[end] = row
    return [
        parsed
        for end, row in latest.items()
        if (parsed := _parse_mkline_values(end, row)) is not None
    ]


def _parse_mkline_values(
    bar_end: datetime, raw_row: Sequence[object]
) -> dict[str, object] | None:
    if len(raw_row) < _MIN_ROW_FIELDS:
        return None
    # Tencent ifzq mkline row order: [time, open, close, high, low, volume_hands, ...]
    open_px = _parse_float(raw_row[1])
    close_px = _parse_float(raw_row[2])
    high_px = _parse_float(raw_row[3])
    low_px = _parse_float(raw_row[4])
    vol_hands = _parse_float(raw_row[5])
    if (
        open_px is None
        or close_px is None
        or high_px is None
        or low_px is None
        or vol_hands is None
        or min(open_px, close_px, high_px, low_px) <= 0.0
        or vol_hands <= 0.0
    ):
        return None
    volume_shares = vol_hands * _LOTS_TO_SHARES
    if len(raw_row) > _AMOUNT_FIELD_INDEX:
        amount = _parse_float(raw_row[_AMOUNT_FIELD_INDEX])
        if amount is None or amount < 0.0:
            return None
    else:
        amount = ((high_px + low_px + close_px) / 3.0) * volume_shares
    if not math.isfinite(volume_shares) or not math.isfinite(amount):
        return None
    return {
        "bar_end": bar_end,
        "trade_date": bar_end.date(),
        "open": open_px,
        "high": high_px,
        "low": low_px,
        "close": close_px,
        "volume": volume_shares,
        "amount": amount,
    }


def _extract_raw_rows(
    envelope: Mapping[str, Any],
    *,
    tencent_code: str,
    period_key: str,
) -> Sequence[object]:
    code = envelope.get("code")
    if code != 0:
        raise SourceFetchError(
            f"tencent_ifzq business error: code={code} msg={envelope.get('msg')}",
            source=TENCENT_IFZQ_SOURCE_NAME,
        )
    data = envelope.get("data")
    if not isinstance(data, Mapping):
        raise SourceFetchError(
            "tencent_ifzq returned empty data object",
            source=TENCENT_IFZQ_SOURCE_NAME,
        )
    symbol_payload = data.get(tencent_code)
    if not isinstance(symbol_payload, Mapping):
        raise SourceFetchError(
            f"tencent_ifzq missing symbol payload for {tencent_code}",
            source=TENCENT_IFZQ_SOURCE_NAME,
        )
    rows = symbol_payload.get(period_key)
    if not isinstance(rows, Sequence) or isinstance(rows, (str, bytes)):
        raise SourceFetchError(
            f"tencent_ifzq missing {period_key} rows for {tencent_code}",
            source=TENCENT_IFZQ_SOURCE_NAME,
        )
    return rows


def _parse_qt_float(raw: str) -> float:
    try:
        val = float(raw.strip())
    except ValueError:
        return 0.0
    return val if math.isfinite(val) else 0.0


def _parse_qt_quote(
    *,
    canonical: str,
    payload: str,
    fetched_at: datetime,
) -> LiveBatchQuote | None:
    fields = payload.split("~")
    if len(fields) < _QT_MIN_FIELDS:
        return None
    last_price = _parse_qt_float(fields[_QT_IDX_LAST])
    pre_close = _parse_qt_float(fields[_QT_IDX_PRE_CLOSE])
    if last_price <= 0.0 and pre_close <= 0.0:
        return None
    open_price = _parse_qt_float(fields[_QT_IDX_OPEN])
    high_price = _parse_qt_float(fields[_QT_IDX_HIGH])
    low_price = _parse_qt_float(fields[_QT_IDX_LOW])
    volume_shares = max(
        0.0, _parse_qt_float(fields[_QT_IDX_VOLUME_LOTS]) * _LOTS_TO_SHARES
    )
    outer_shares = max(
        0.0, _parse_qt_float(fields[_QT_IDX_OUTER_LOTS]) * _LOTS_TO_SHARES
    )
    inside_shares = max(
        0.0, _parse_qt_float(fields[_QT_IDX_INSIDE_LOTS]) * _LOTS_TO_SHARES
    )
    amount_cny = max(0.0, _parse_qt_float(fields[_QT_IDX_AMOUNT_WAN]) * _WAN_TO_CNY)
    raw_chg = fields[_QT_IDX_CHANGE_PCT].strip()
    if raw_chg:
        chg_rate: float | None = round(_parse_qt_float(raw_chg) / 100.0, 8)
    elif pre_close > 0.0 and last_price > 0.0:
        chg_rate = round((last_price - pre_close) / pre_close, 6)
    else:
        chg_rate = None
    return LiveBatchQuote(
        symbol=canonical,
        last_price=last_price,
        pre_close=pre_close,
        open_price=open_price,
        high_price=high_price,
        low_price=low_price,
        change_rate=chg_rate,
        volume_shares=volume_shares,
        amount_cny=amount_cny,
        inside_dish_shares=inside_shares,
        outer_disc_shares=outer_shares,
        fetched_at=fetched_at,
    )


class TencentIfzqFallbackSource:
    """Emergency HTTP fallback fetching recent 15m/60m bars from ``ifzq.gtimg.cn``."""

    def __init__(
        self,
        *,
        settings: DataSourceSettings,
        transport: httpx.BaseTransport | None = None,
        cst_clock: Callable[[], datetime] = _default_cst_now,
        monotonic_clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._settings = settings
        self._cst_clock = cst_clock
        self._mono = monotonic_clock
        self._health_lock = threading.Lock()
        self._consecutive_failures = 0
        self._last_latency_ms: float | None = None
        self._last_error: str | None = None
        self._client = httpx.Client(
            base_url=settings.tencent_ifzq_base_url.rstrip("/"),
            timeout=settings.tencent_ifzq_timeout_seconds,
            transport=transport,
        )
        self._qt_client = httpx.Client(
            base_url=_QT_BASE_URL,
            timeout=settings.tencent_ifzq_timeout_seconds,
            transport=transport,
        )

    def fetch_bars(
        self,
        symbol: str,
        *,
        period: IntradayFallbackPeriod,
        count: int = _MAX_FALLBACK_BARS,
        now_cst: datetime | None = None,
    ) -> IntradayBarFetchResult:
        """Fetch 15m/60m bars marked with ``degraded_source='tencent_ifzq'``."""
        if not self._settings.tencent_intraday_fallback_enabled:
            raise SourceFetchError(
                "tencent_ifzq intraday fallback is disabled",
                source=TENCENT_IFZQ_SOURCE_NAME,
            )
        if period not in _PERIOD_TO_KEY:
            raise SourceFetchError(
                f"tencent_ifzq only supports 15m/60m fallback, got {period!r}",
                source=TENCENT_IFZQ_SOURCE_NAME,
            )
        tencent_code = _to_tencent_symbol(symbol)
        period_key = _PERIOD_TO_KEY[period]
        capped_count = max(1, min(_MAX_FALLBACK_BARS, count))
        resolved_now = now_cst or self._cst_clock()
        cutoff = (
            resolved_now.replace(tzinfo=_SHANGHAI_TZ)
            if resolved_now.tzinfo is None
            else resolved_now.astimezone(_SHANGHAI_TZ)
        )
        envelope = self._request_json(tencent_code, period_key, capped_count)
        raw_rows = _extract_raw_rows(
            envelope,
            tencent_code=tencent_code,
            period_key=period_key,
        )
        parsed_rows = _parse_mkline_rows(raw_rows)
        if not parsed_rows:
            empty = pl.DataFrame(schema=BARS_5M_SCHEMA)
            return IntradayBarFetchResult(
                closed_bars=empty,
                in_progress_bar=None,
                source=TENCENT_IFZQ_SOURCE_NAME,
                degraded_source=TENCENT_IFZQ_SOURCE_NAME,
                is_partial_depth=True,
                fetched_at=cutoff,
            )

        frame = pl.DataFrame(parsed_rows, schema=BARS_5M_SCHEMA).sort("bar_end")
        closed = frame.filter(pl.col("bar_end") <= cutoff)
        in_flight = frame.filter(pl.col("bar_end") > cutoff)
        return IntradayBarFetchResult(
            closed_bars=closed,
            in_progress_bar=in_flight if in_flight.height > 0 else None,
            source=TENCENT_IFZQ_SOURCE_NAME,
            degraded_source=TENCENT_IFZQ_SOURCE_NAME,
            is_partial_depth=True,
            fetched_at=cutoff,
        )

    def fetch_live_quotes(
        self,
        symbols: Sequence[str],
        *,
        now_cst: datetime | None = None,
    ) -> dict[str, LiveBatchQuote]:
        """Fetch emergency HTTP live quotes from ``qt.gtimg.cn`` when eltdx fails."""
        if not self._settings.tencent_intraday_fallback_enabled:
            raise SourceFetchError(
                "tencent live quote HTTP fallback is disabled",
                source=TENCENT_QT_LIVE_SOURCE_NAME,
            )
        canonical_by_tx: dict[str, str] = {}
        for raw in symbols:
            sym = raw.strip().upper()
            if not sym:
                continue
            try:
                tx_code = _to_tencent_symbol(sym)
            except DataValidationError:
                continue
            canonical_by_tx[tx_code] = sym
        if not canonical_by_tx:
            return {}

        resolved_now = now_cst or self._cst_clock()
        fetched_at = (
            resolved_now.replace(tzinfo=_SHANGHAI_TZ)
            if resolved_now.tzinfo is None
            else resolved_now.astimezone(_SHANGHAI_TZ)
        )
        tx_codes = list(canonical_by_tx.keys())
        quotes: dict[str, LiveBatchQuote] = {}
        for idx in range(0, len(tx_codes), _QT_MAX_SHARD):
            shard = tx_codes[idx : idx + _QT_MAX_SHARD]
            raw_text = self._request_qt_text(shard)
            for match in _QT_LINE_RE.finditer(raw_text):
                tx_code = match.group(1).lower()
                canonical = canonical_by_tx.get(tx_code)
                if canonical is None:
                    continue
                parsed = _parse_qt_quote(
                    canonical=canonical,
                    payload=match.group(2),
                    fetched_at=fetched_at,
                )
                if parsed is not None:
                    quotes[canonical] = parsed
        return quotes

    def _request_qt_text(self, tx_codes: Sequence[str]) -> str:
        started = self._mono()
        query = ",".join(tx_codes)
        try:
            response = self._qt_client.get(f"/q={query}")
            response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            self._record_failure(f"QT HTTP {status}")
            raise SourceFetchError(
                f"tencent qt http error {status}",
                source=TENCENT_QT_LIVE_SOURCE_NAME,
                cause=exc,
            ) from exc
        except httpx.RequestError as exc:
            self._record_failure(str(exc))
            raise SourceFetchError(
                f"tencent qt network error: {exc}",
                source=TENCENT_QT_LIVE_SOURCE_NAME,
                cause=exc,
            ) from exc
        elapsed_ms = max(0.0, (self._mono() - started) * 1000.0)
        with self._health_lock:
            self._consecutive_failures = 0
            self._last_error = None
            self._last_latency_ms = round(elapsed_ms, 2)
        for enc in ("gb18030", "gbk", "utf-8"):
            try:
                return response.content.decode(enc)
            except UnicodeDecodeError:
                continue
        return response.text

    def _request_json(
        self,
        tencent_code: str,
        period_key: str,
        count: int,
    ) -> Mapping[str, Any]:
        param = f"{tencent_code},{period_key},,{count}"
        started = self._mono()
        try:
            response = self._client.get(_MKLINE_PATH, params={"param": param})
            response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            self._record_failure(f"HTTP {status}")
            raise SourceFetchError(
                f"tencent_ifzq http error {status} for {tencent_code}",
                source=TENCENT_IFZQ_SOURCE_NAME,
                cause=exc,
            ) from exc
        except httpx.RequestError as exc:
            self._record_failure(str(exc))
            raise SourceFetchError(
                f"tencent_ifzq network error for {tencent_code}: {exc}",
                source=TENCENT_IFZQ_SOURCE_NAME,
                cause=exc,
            ) from exc
        try:
            payload: object = json.loads(response.content)
        except ValueError as exc:
            self._record_failure("non-JSON payload")
            raise SourceFetchError(
                f"tencent_ifzq returned non-JSON payload for {tencent_code}",
                source=TENCENT_IFZQ_SOURCE_NAME,
                cause=exc,
            ) from exc
        if not isinstance(payload, Mapping):
            self._record_failure("non-object JSON envelope")
            raise SourceFetchError(
                "tencent_ifzq returned non-object JSON envelope",
                source=TENCENT_IFZQ_SOURCE_NAME,
            )
        elapsed_ms = max(0.0, (self._mono() - started) * 1000.0)
        with self._health_lock:
            self._consecutive_failures = 0
            self._last_error = None
            self._last_latency_ms = round(elapsed_ms, 2)
        return cast("Mapping[str, Any]", payload)

    def _record_failure(self, error: str) -> None:
        with self._health_lock:
            self._consecutive_failures += 1
            self._last_error = error

    def health_snapshot(self) -> dict[str, object]:
        """Return operational diagnostics for ``/api/v1/system/data-health``."""
        with self._health_lock:
            return {
                "enabled": self._settings.tencent_intraday_fallback_enabled,
                "consecutive_failures": self._consecutive_failures,
                "last_latency_ms": self._last_latency_ms,
                "last_error": self._last_error,
            }

    def close(self) -> None:
        """Close the underlying httpx clients idempotently."""
        self._client.close()
        self._qt_client.close()

    def __enter__(self) -> TencentIfzqFallbackSource:
        """Enter managed lifecycle."""
        return self

    def __exit__(self, *args: object) -> None:
        """Close on context exit."""
        self.close()
