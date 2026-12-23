"""Bounded-timeout thread-safe wrapper over ``eltdx.ExTdxClient`` for Tier 2 quotes."""

from __future__ import annotations

import asyncio
import math
import threading
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Final

from ditto_platform.foundation import failure_detail
from ditto_platform.foundation.observability import logger

from ditto_data.sources.base import SourceFetchError
from ditto_data.sources.circuit_breaker import CircuitBreaker, CircuitOpenError

__all__ = [
    "EldtxExQuote",
    "EldtxExQuoteClient",
    "parse_eltdx_ex_alias",
]

_SOURCE_NAME: Final[str] = "eltdx_ex"
_DEFAULT_TCP_TIMEOUT_SECONDS: Final[float] = 3.0
_DEFAULT_BATCH_BUDGET_SECONDS: Final[float] = 2.5


@dataclass(frozen=True, slots=True)
class EldtxExQuote:
    """Normalized extended-market real-time quote from ``eltdx.ExTdxClient``."""

    alias_code: str
    last_price: float
    pre_close: float | None
    change_amount: float | None
    change_rate: float | None
    day_high: float | None
    day_low: float | None
    fetched_at: datetime


def parse_eltdx_ex_alias(alias_code: str) -> tuple[int, str]:
    """Parse ``'<market_id>:<code>'`` alias such as ``'16:GC00W'``."""
    raw = alias_code.strip()
    if ":" not in raw:
        raise ValueError(f"Invalid eltdx extended-market alias: {alias_code!r}")
    market_str, code = raw.split(":", 1)
    market_id = int(market_str.strip())
    cleaned_code = code.strip()
    if not cleaned_code:
        raise ValueError(f"Empty code in eltdx extended-market alias: {alias_code!r}")
    return market_id, cleaned_code


def _finite_pos(value: object) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = float(str(value))
    except (TypeError, ValueError):
        return None
    # Round float32 protocol noise (e.g. 3612.800048828125 -> 3612.8)
    return round(parsed, 6) if math.isfinite(parsed) and parsed > 0.0 else None


def _parse_ex_quote(
    alias: str,
    raw: object | None,
    fetched_at: datetime,
) -> EldtxExQuote | None:
    if raw is None:
        return None
    last_price = _finite_pos(getattr(raw, "price", None))
    if last_price is None:
        return None
    pre_close = _finite_pos(getattr(raw, "pre_close", None))
    change_amount = (last_price - pre_close) if pre_close is not None else None
    change_rate = (
        (change_amount / pre_close)
        if change_amount is not None and pre_close is not None
        else None
    )
    return EldtxExQuote(
        alias_code=alias,
        last_price=last_price,
        pre_close=pre_close,
        change_amount=change_amount,
        change_rate=change_rate,
        day_high=_finite_pos(getattr(raw, "high", None)),
        day_low=_finite_pos(getattr(raw, "low", None)),
        fetched_at=fetched_at,
    )


def _default_ex_client_factory(timeout: float) -> object:
    """Lazily import and connect ``eltdx.ExTdxClient`` on first demand."""
    from eltdx import ExTdxClient  # noqa: PLC0415  # 惰性导入避免冷启动建连

    client = ExTdxClient(
        timeout=timeout,
        probe_on_connect=True,
        probe_timeout=min(0.7, timeout),
    )
    client.connect()
    return client


def _safe_close(client: object | None) -> None:
    if client is None:
        return
    close_fn = getattr(client, "close", None)
    if callable(close_fn):
        try:
            close_fn()
        except Exception as exc:
            logger.debug(
                "Ignoring error while closing ExTdxClient",
                event="eltdx_ex_close_error",
                error=failure_detail(exc),
            )


class EldtxExQuoteClient:
    """
    Lazy, circuit-broken Tier 2 live quote fetcher over ``eltdx.ExTdxClient``.

    Zero TCP activity happens during construction. Slow or unreachable extended
    market hosts are bounded by a hard per-batch timeout budget so the main
    CNBC/Binance dashboard response is never delayed.
    """

    def __init__(
        self,
        *,
        enabled: bool = True,
        timeout_seconds: float = _DEFAULT_TCP_TIMEOUT_SECONDS,
        client_factory: Callable[[], object] | None = None,
        circuit_breaker: CircuitBreaker | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._enabled = enabled
        self._timeout = max(0.5, float(timeout_seconds))
        self._factory: Callable[[], object] = (
            client_factory
            if client_factory is not None
            else lambda: _default_ex_client_factory(self._timeout)
        )
        self._breaker = circuit_breaker or CircuitBreaker(
            source=_SOURCE_NAME,
            window_seconds=60.0,
            min_samples=3,
            failure_rate_threshold=0.8,
            cooldown_seconds=60.0,
        )
        self._clock = clock or (lambda: datetime.now(UTC))
        self._lock = threading.Lock()
        self._client: object | None = None
        self._closed = False
        self._executor = ThreadPoolExecutor(
            max_workers=2,
            thread_name_prefix="ditto-eltdx-ex",
        )

    @property
    def enabled(self) -> bool:
        """Return whether eltdx extended-market fetching is enabled."""
        return self._enabled

    def close(self) -> None:
        """Idempotently close the lazy TCP client and worker pool."""
        with self._lock:
            if self._closed:
                return
            self._closed = True
            client = self._client
            self._client = None
        _safe_close(client)
        self._executor.shutdown(wait=False, cancel_futures=True)

    def _get_or_connect_locked(self) -> object:
        if self._closed:
            raise SourceFetchError("EldtxExQuoteClient is closed", source=_SOURCE_NAME)
        if self._client is None:
            self._client = self._factory()
        return self._client

    def _reset_client_locked(self) -> None:
        client = self._client
        self._client = None
        _safe_close(client)

    def _fetch_batch_locked(
        self, alias_codes: Sequence[str]
    ) -> tuple[dict[str, EldtxExQuote], Exception | None]:
        client = self._get_or_connect_locked()
        get_quote = getattr(client, "get_instrument_quote", None)
        if not callable(get_quote):
            raise SourceFetchError(
                "ExTdxClient missing get_instrument_quote",
                source=_SOURCE_NAME,
            )
        results: dict[str, EldtxExQuote] = {}
        any_error: Exception | None = None
        for alias in alias_codes:
            try:
                market_id, code = parse_eltdx_ex_alias(alias)
            except ValueError:
                continue
            try:
                raw = get_quote(market_id, code)
            except Exception as exc:
                any_error = exc
                self._reset_client_locked()
                break
            parsed = _parse_ex_quote(alias, raw, self._clock().astimezone(UTC))
            if parsed is not None:
                results[alias] = parsed
        return results, any_error

    def _fetch_sync(self, alias_codes: Sequence[str]) -> dict[str, EldtxExQuote]:
        if not self._enabled or not alias_codes:
            return {}
        is_probe = self._breaker.before_request()
        settled = False
        try:
            with self._lock:
                results, any_error = self._fetch_batch_locked(alias_codes)
            if not results and any_error is not None:
                self._breaker.record_transient_failure(
                    is_probe=is_probe,
                    reason=failure_detail(any_error),
                )
                settled = True
                raise SourceFetchError(
                    message="eltdx extended-market quote fetch failed",
                    source=_SOURCE_NAME,
                    details={"original_error": failure_detail(any_error)},
                ) from any_error
            self._breaker.record_success(is_probe=is_probe)
            settled = True
            return results
        except (CircuitOpenError, SourceFetchError):
            raise
        except Exception as exc:
            self._breaker.record_transient_failure(
                is_probe=is_probe,
                reason=failure_detail(exc),
            )
            settled = True
            with self._lock:
                self._reset_client_locked()
            raise SourceFetchError(
                message="eltdx extended-market connection failed",
                source=_SOURCE_NAME,
                details={"original_error": failure_detail(exc)},
            ) from exc
        finally:
            if is_probe and not settled:
                self._breaker.record_non_transient_outcome(is_probe=True)

    async def afetch_quotes(
        self,
        alias_codes: Sequence[str],
        *,
        timeout_seconds: float = _DEFAULT_BATCH_BUDGET_SECONDS,
    ) -> dict[str, EldtxExQuote]:
        """Fetch extended-market quotes asynchronously within ``timeout_seconds``."""
        if not self._enabled or not alias_codes:
            return {}
        loop = asyncio.get_running_loop()
        future = loop.run_in_executor(
            self._executor,
            self._fetch_sync,
            list(alias_codes),
        )
        try:
            return await asyncio.wait_for(future, timeout=max(0.1, timeout_seconds))
        except TimeoutError as exc:
            self._breaker.record_transient_failure(
                is_probe=False,
                reason=f"timeout>{timeout_seconds:.1f}s",
            )
            raise SourceFetchError(
                message=(
                    f"eltdx extended-market timed out after {timeout_seconds:.1f}s"
                ),
                source=_SOURCE_NAME,
                details={"timeout_seconds": timeout_seconds},
            ) from exc
