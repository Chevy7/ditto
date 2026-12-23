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

from ditto_platform.foundation import failure_detail, logger

from ditto_data.sources.base import SourceFetchError
from ditto_data.sources.circuit_breaker import CircuitBreaker, CircuitOpenError

__all__ = [
    "EldtxExQuote",
    "EldtxExQuoteClient",
    "parse_eltdx_ex_alias",
]

_SOURCE_NAME: Final[str] = "eltdx_ex"
_DEFAULT_TCP_TIMEOUT_SECONDS: Final[float] = 3.0
_DEFAULT_BATCH_BUDGET_SECONDS: Final[float] = 1.5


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
    volume: int = 0


class _OnceSettlement:
    """Thread-safe once-only settlement gate shared between timeout & worker."""

    __slots__ = ("_done", "_lock")

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._done = False

    def claim(self) -> bool:
        """Return True exactly once across racing timeout & worker threads."""
        with self._lock:
            if self._done:
                return False
            self._done = True
            return True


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


def _nonneg_int(value: object) -> int:
    if value is None or isinstance(value, bool):
        return 0
    try:
        parsed = int(str(value))
    except (TypeError, ValueError):
        return 0
    return max(0, parsed)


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
        volume=_nonneg_int(getattr(raw, "zongliang", 0)),
    )


def _default_ex_client_factory(timeout: float) -> object:
    """Lazily import and connect ``eltdx.ExTdxClient`` on first demand."""
    from eltdx import ExTdxClient  # noqa: PLC0415  # 惰性导入避免冷启动建连

    client = ExTdxClient(
        timeout=timeout,
        probe_on_connect=True,
        probe_timeout=min(0.5, timeout),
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

    Zero TCP activity happens during construction. Circuit-breaker & busy checks
    execute BEFORE thread-pool dispatch so an open circuit or wedged socket fails
    fast (<1ms) without queueing zombie work or blocking the main dashboard.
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
        self._state_lock = threading.Lock()
        self._io_lock = threading.Lock()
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
        """Non-blocking idempotent shutdown of the lazy TCP client & pool."""
        with self._state_lock:
            if self._closed:
                return
            self._closed = True
            client = self._client
            self._client = None
        if self._io_lock.acquire(blocking=False):
            try:
                _safe_close(client)
            finally:
                self._io_lock.release()
        else:
            # Socket is mid-flight; close best-effort without blocking teardown.
            _safe_close(client)
        self._executor.shutdown(wait=False, cancel_futures=True)

    def _get_or_connect_locked(self) -> object:
        with self._state_lock:
            if self._closed:
                raise SourceFetchError(
                    "EldtxExQuoteClient is closed", source=_SOURCE_NAME
                )
            existing = self._client
        if existing is not None:
            return existing
        created = self._factory()
        with self._state_lock:
            if self._closed:
                _safe_close(created)
                raise SourceFetchError(
                    "EldtxExQuoteClient closed during connect",
                    source=_SOURCE_NAME,
                )
            self._client = created
        return created

    def _reset_client_locked(self) -> None:
        with self._state_lock:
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

    def _fetch_worker(
        self,
        alias_codes: Sequence[str],
        *,
        is_probe: bool,
        settlement: _OnceSettlement,
    ) -> dict[str, EldtxExQuote]:
        try:
            results, any_error = self._fetch_batch_locked(alias_codes)
            if any_error is not None:
                if settlement.claim():
                    self._breaker.record_transient_failure(
                        is_probe=is_probe,
                        reason=failure_detail(any_error),
                    )
                raise SourceFetchError(
                    message="eltdx extended-market quote fetch failed",
                    source=_SOURCE_NAME,
                    details={
                        "partial_count": len(results),
                        "original_error": failure_detail(any_error),
                    },
                ) from any_error
            if settlement.claim():
                self._breaker.record_success(is_probe=is_probe)
            return results
        except SourceFetchError:
            if settlement.claim():
                self._breaker.record_non_transient_outcome(is_probe=is_probe)
            raise
        except Exception as exc:
            self._reset_client_locked()
            if settlement.claim():
                self._breaker.record_transient_failure(
                    is_probe=is_probe,
                    reason=failure_detail(exc),
                )
            raise SourceFetchError(
                message="eltdx extended-market connection failed",
                source=_SOURCE_NAME,
                details={"original_error": failure_detail(exc)},
            ) from exc
        finally:
            self._io_lock.release()

    def _acquire_dispatch_slot(self) -> bool:
        with self._state_lock:
            if self._closed:
                raise SourceFetchError(
                    "EldtxExQuoteClient is closed", source=_SOURCE_NAME
                )
        is_probe = self._breaker.before_request()
        if not self._io_lock.acquire(blocking=False):
            self._breaker.record_transient_failure(
                is_probe=is_probe,
                reason="eltdx_socket_busy",
            )
            raise SourceFetchError(
                message="eltdx extended-market socket busy with stalled call",
                source=_SOURCE_NAME,
            )
        return is_probe

    async def afetch_quotes(
        self,
        alias_codes: Sequence[str],
        *,
        timeout_seconds: float = _DEFAULT_BATCH_BUDGET_SECONDS,
    ) -> dict[str, EldtxExQuote]:
        """Fetch extended-market quotes within ``timeout_seconds`` (fail-fast)."""
        if not self._enabled or not alias_codes:
            return {}
        is_probe = self._acquire_dispatch_slot()
        settlement = _OnceSettlement()
        loop = asyncio.get_running_loop()
        try:
            future = loop.run_in_executor(
                self._executor,
                lambda: self._fetch_worker(
                    list(alias_codes),
                    is_probe=is_probe,
                    settlement=settlement,
                ),
            )
        except Exception:
            self._io_lock.release()
            if settlement.claim():
                self._breaker.record_non_transient_outcome(is_probe=is_probe)
            raise

        try:
            return await asyncio.wait_for(future, timeout=max(0.05, timeout_seconds))
        except TimeoutError as exc:
            if settlement.claim():
                self._breaker.record_transient_failure(
                    is_probe=is_probe,
                    reason=f"timeout>{timeout_seconds:.1f}s",
                )
            raise SourceFetchError(
                message=(
                    f"eltdx extended-market timed out after {timeout_seconds:.1f}s"
                ),
                source=_SOURCE_NAME,
                details={"timeout_seconds": timeout_seconds},
            ) from exc
        except asyncio.CancelledError:
            if settlement.claim():
                self._breaker.record_non_transient_outcome(is_probe=is_probe)
            raise
        except CircuitOpenError:  # pragma: no cover - checked before dispatch
            raise
