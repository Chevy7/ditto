"""Managed lazy connection pool with 60s circuit breaker for eltdx."""

from __future__ import annotations

import queue
import threading
import time
from collections.abc import Callable
from typing import Final, TypeVar

from ditto_platform.foundation.observability import logger

from ditto_data.config.data_source import DataSourceSettings
from ditto_data.errors import DataValidationError, SourceFetchError

__all__ = ["EldtxCircuitOpenError", "EldtxClientPool"]

_T = TypeVar("_T")
_ELTDX_SOURCE: Final = "eltdx"


class EldtxCircuitOpenError(SourceFetchError):
    """Raised immediately while the eltdx transport circuit breaker is open."""


def _default_eltdx_client_factory(settings: DataSourceSettings) -> object:
    """Create one real ``eltdx.TdxClient`` instance lazily on first demand."""
    from eltdx import TdxClient  # noqa: PLC0415  # 惰性导入避免冷启动建连

    hosts = list(settings.eltdx_hosts) if settings.eltdx_hosts else None
    if hosts:
        client = TdxClient.from_hosts(
            hosts=hosts,
            timeout=settings.eltdx_timeout_seconds,
            pool_size=settings.eltdx_pool_size,
        )
    else:
        client = TdxClient(
            timeout=settings.eltdx_timeout_seconds,
            pool_size=settings.eltdx_pool_size,
        )
    client.connect()
    return client


class EldtxClientPool:
    """
    Thread-safe lazy pool + 60s circuit breaker for ``eltdx.TdxClient``.

    Zero network activity occurs during construction. Designed for Dishka
    ``Scope.APP`` generator lifecycle management (``try: yield pool finally: close``).
    """

    def __init__(
        self,
        *,
        settings: DataSourceSettings,
        client_factory: Callable[[], object] | None = None,
        monotonic_clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._settings = settings
        self._factory: Callable[[], object] = (
            client_factory
            if client_factory is not None
            else lambda: _default_eltdx_client_factory(settings)
        )
        self._clock = monotonic_clock
        self._pool_size = settings.eltdx_pool_size
        self._semaphore = threading.BoundedSemaphore(self._pool_size)
        self._idle: queue.LifoQueue[object] = queue.LifoQueue(maxsize=self._pool_size)
        self._state_lock = threading.Lock()
        self._all_clients: list[object] = []
        self._closed = False
        self._consecutive_failures = 0
        self._circuit_opened_at: float | None = None
        self._last_error: str | None = None
        self._last_latency_ms: float | None = None

    def _check_available_or_raise(self) -> None:
        with self._state_lock:
            if not self._settings.eltdx_enabled:
                raise SourceFetchError(
                    "eltdx intraday source is disabled",
                    source=_ELTDX_SOURCE,
                )
            if self._closed:
                raise SourceFetchError(
                    "EldtxClientPool is closed",
                    source=_ELTDX_SOURCE,
                )
            if self._circuit_opened_at is None:
                return
            elapsed = self._clock() - self._circuit_opened_at
            cooldown = self._settings.eltdx_circuit_breaker_cooldown_seconds
            if elapsed < cooldown:
                remaining = max(0.0, cooldown - elapsed)
                raise EldtxCircuitOpenError(
                    f"eltdx circuit breaker open ({remaining:.1f}s remaining)",
                    source=_ELTDX_SOURCE,
                    details={
                        "cooldown_remaining_seconds": remaining,
                        "last_error": self._last_error,
                    },
                )

    def _record_success(self, latency_ms: float | None = None) -> None:
        with self._state_lock:
            self._consecutive_failures = 0
            self._circuit_opened_at = None
            self._last_error = None
            if latency_ms is not None:
                self._last_latency_ms = round(max(0.0, latency_ms), 2)

    def _record_failure(self, exc: Exception) -> None:
        with self._state_lock:
            self._consecutive_failures += 1
            self._last_error = f"{type(exc).__name__}: {exc}"
            threshold = self._settings.eltdx_circuit_breaker_threshold
            if self._consecutive_failures >= threshold:
                self._circuit_opened_at = self._clock()
                logger.warning(
                    "eltdx circuit breaker opened",
                    event="eltdx_circuit_open",
                    consecutive_failures=self._consecutive_failures,
                    cooldown_seconds=(
                        self._settings.eltdx_circuit_breaker_cooldown_seconds
                    ),
                    error=self._last_error,
                )

    def _acquire_client(self) -> object:
        try:
            return self._idle.get_nowait()
        except queue.Empty:
            client = self._factory()
            with self._state_lock:
                if self._closed:
                    _safe_close(client)
                    raise SourceFetchError(
                        "EldtxClientPool closed during client creation",
                        source=_ELTDX_SOURCE,
                    ) from None
                self._all_clients.append(client)
            return client

    def _release_client(self, client: object, *, broken: bool) -> None:
        if broken:
            with self._state_lock:
                if client in self._all_clients:
                    self._all_clients.remove(client)
            _safe_close(client)
            return
        with self._state_lock:
            is_closed = self._closed
        if is_closed:
            _safe_close(client)
            return
        try:
            self._idle.put_nowait(client)
        except queue.Full:
            _safe_close(client)

    def execute(self, fn: Callable[[object], _T]) -> _T:
        """Execute ``fn(client)`` inside bounded pool concurrency & circuit breaker."""
        self._check_available_or_raise()
        acquired = self._semaphore.acquire(timeout=self._settings.eltdx_timeout_seconds)
        if not acquired:
            err = SourceFetchError(
                "Timed out waiting for eltdx pool slot", source=_ELTDX_SOURCE
            )
            self._record_failure(err)
            raise err
        client: object | None = None
        broken = False
        started = self._clock()
        try:
            client = self._acquire_client()
            result = fn(client)
            self._record_success((self._clock() - started) * 1000.0)
            return result
        except DataValidationError:
            # Payload-level L1 fail-closed errors must not trip transport breaker.
            raise
        except SourceFetchError as exc:
            broken = True
            self._record_failure(exc)
            raise
        except Exception as exc:
            broken = True
            self._record_failure(exc)
            raise SourceFetchError(
                f"eltdx request failed: {exc}",
                source=_ELTDX_SOURCE,
                cause=exc,
            ) from exc
        finally:
            if client is not None:
                self._release_client(client, broken=broken)
            self._semaphore.release()

    def health_snapshot(self) -> dict[str, object]:
        """Return operational status for ``/system/data-health`` diagnostics."""
        with self._state_lock:
            now = self._clock()
            cooldown = self._settings.eltdx_circuit_breaker_cooldown_seconds
            if self._circuit_opened_at is None:
                circuit_open = False
                remaining = 0.0
            else:
                elapsed = now - self._circuit_opened_at
                circuit_open = elapsed < cooldown
                remaining = max(0.0, cooldown - elapsed) if circuit_open else 0.0
            return {
                "enabled": self._settings.eltdx_enabled,
                "closed": self._closed,
                "pool_size": self._pool_size,
                "connected_clients": len(self._all_clients),
                "circuit_open": circuit_open,
                "consecutive_failures": self._consecutive_failures,
                "cooldown_remaining_seconds": round(remaining, 2),
                "last_latency_ms": self._last_latency_ms,
                "last_error": self._last_error,
            }

    def close(self) -> None:
        """Idempotently close all lazily created eltdx clients."""
        with self._state_lock:
            if self._closed:
                return
            self._closed = True
            clients = list(self._all_clients)
            self._all_clients.clear()
        while True:
            try:
                self._idle.get_nowait()
            except queue.Empty:
                break
        for client in clients:
            _safe_close(client)


def _safe_close(client: object) -> None:
    close_fn = getattr(client, "close", None)
    if callable(close_fn):
        try:
            close_fn()
        except Exception as exc:
            logger.debug(
                "Ignoring error while closing eltdx client",
                event="eltdx_client_close_error",
                error=str(exc),
            )
