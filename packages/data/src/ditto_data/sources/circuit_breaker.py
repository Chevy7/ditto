"""Shared 3-state sliding-window upstream circuit breaker (CLOSED/OPEN/HALF_OPEN)."""

from __future__ import annotations

import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from typing import Final, Literal

from ditto_platform.foundation import failure_detail, logger

from ditto_data.sources.base import SourceFetchError

__all__ = [
    "DEFAULT_CIRCUIT_COOLDOWN_SECONDS",
    "DEFAULT_CIRCUIT_FAILURE_RATE",
    "DEFAULT_CIRCUIT_MIN_SAMPLES",
    "DEFAULT_CIRCUIT_WINDOW_SECONDS",
    "CircuitBreaker",
    "CircuitBreakerSnapshot",
    "CircuitOpenError",
    "CircuitState",
]

type CircuitState = Literal["closed", "open", "half_open"]

_RETRY_RETENTION_SECONDS: Final[float] = 86_400.0
DEFAULT_CIRCUIT_WINDOW_SECONDS: Final[float] = 60.0
DEFAULT_CIRCUIT_MIN_SAMPLES: Final[int] = 10
DEFAULT_CIRCUIT_FAILURE_RATE: Final[float] = 0.60
DEFAULT_CIRCUIT_COOLDOWN_SECONDS: Final[float] = 30.0


class CircuitOpenError(SourceFetchError):
    """Raised immediately when an upstream circuit breaker is OPEN or probing."""

    def __init__(
        self,
        *,
        cooldown_remaining_seconds: float,
        circuit_state: CircuitState = "open",
        source: str = "tushare",
        message: str | None = None,
    ) -> None:
        label = source.capitalize() if source else "Upstream"
        resolved = message or (
            f"{label} upstream circuit breaker is "
            f"{circuit_state.upper()} "
            f"(cooldown remaining {cooldown_remaining_seconds:.1f}s)"
        )
        super().__init__(
            message=resolved,
            source=source,
            details={
                "failure_code": "UPSTREAM_CIRCUIT_OPEN",
                "retryable": False,
                "circuit_state": circuit_state,
                "cooldown_remaining_seconds": round(
                    max(0.0, cooldown_remaining_seconds), 2
                ),
            },
        )


@dataclass(frozen=True, slots=True)
class CircuitBreakerSnapshot:
    """Point-in-time snapshot of the 3-state circuit breaker."""

    state: CircuitState
    window_samples: int
    window_failures: int
    failure_rate: float
    cooldown_remaining_seconds: float
    last_24h_transient_retries: int


class CircuitBreaker:
    """
    Three-state sliding-window circuit breaker (CLOSED -> OPEN -> HALF_OPEN).

    Opens when at least ``min_samples`` (10) outcomes in the last ``window_seconds``
    (60s) have a transient failure rate >= ``failure_rate_threshold`` (60%).
    After ``cooldown_seconds`` (30s), allows a single ``HALF_OPEN`` probe.
    """

    def __init__(
        self,
        *,
        source: str = "tushare",
        window_seconds: float = DEFAULT_CIRCUIT_WINDOW_SECONDS,
        min_samples: int = DEFAULT_CIRCUIT_MIN_SAMPLES,
        failure_rate_threshold: float = DEFAULT_CIRCUIT_FAILURE_RATE,
        cooldown_seconds: float = DEFAULT_CIRCUIT_COOLDOWN_SECONDS,
        clock: Callable[[], float] | None = None,
        on_open: Callable[[str], None] | None = None,
    ) -> None:
        self._lock = threading.Lock()
        self._source = source
        self._event_prefix = f"{source}_circuit"
        self._label = source.capitalize() if source else "Upstream"
        self._window_seconds = max(1.0, float(window_seconds))
        self._min_samples = max(1, int(min_samples))
        self._failure_rate_threshold = max(0.0, min(1.0, float(failure_rate_threshold)))
        self._cooldown_seconds = max(0.0, float(cooldown_seconds))
        self._clock = clock or time.monotonic
        self._on_open_listeners: list[Callable[[str], None]] = (
            [on_open] if on_open is not None else []
        )
        self._state: CircuitState = "closed"
        self._events: deque[tuple[float, bool]] = deque()
        self._opened_at: float | None = None
        self._half_open_probe_inflight = False
        self._retry_timestamps_24h: deque[float] = deque()

    def add_open_listener(self, listener: Callable[[str], None]) -> None:
        """Register callback invoked when breaker transitions to ``OPEN``."""
        with self._lock:
            if listener not in self._on_open_listeners:
                self._on_open_listeners.append(listener)

    def _prune_locked(self, now: float) -> None:
        cutoff = now - self._window_seconds
        while self._events and self._events[0][0] < cutoff:
            self._events.popleft()
        retry_cutoff = now - _RETRY_RETENTION_SECONDS
        while (
            self._retry_timestamps_24h and self._retry_timestamps_24h[0] < retry_cutoff
        ):
            self._retry_timestamps_24h.popleft()

    def _notify_open(self, listeners: list[Callable[[str], None]], reason: str) -> None:
        for listener in listeners:
            try:
                listener(reason)
            except Exception as exc:  # pragma: no cover - defensive observer guard
                logger.warning(
                    "Circuit breaker open listener raised an error",
                    event=f"{self._event_prefix}_listener_error",
                    source=self._source,
                    error=failure_detail(exc),
                )

    def before_request(self) -> bool:
        """Check if a request may proceed; True when this is a HALF_OPEN probe."""
        now = self._clock()
        with self._lock:
            self._prune_locked(now)
            if self._state == "closed":
                return False
            if self._state == "open":
                opened_at = self._opened_at if self._opened_at is not None else now
                elapsed = now - opened_at
                if elapsed < self._cooldown_seconds:
                    raise CircuitOpenError(
                        cooldown_remaining_seconds=self._cooldown_seconds - elapsed,
                        circuit_state="open",
                        source=self._source,
                    )
                self._state = "half_open"
                self._half_open_probe_inflight = True
                logger.info(
                    f"{self._label} circuit breaker entering HALF_OPEN probe",
                    event=f"{self._event_prefix}_half_open",
                    source=self._source,
                )
                return True
            if self._half_open_probe_inflight:
                raise CircuitOpenError(
                    cooldown_remaining_seconds=0.0,
                    circuit_state="half_open",
                    source=self._source,
                    message=(
                        f"{self._label} upstream circuit breaker is HALF_OPEN "
                        "(probe request already in flight)"
                    ),
                )
            self._half_open_probe_inflight = True
            return True

    def record_success(self, *, is_probe: bool = False) -> None:
        """Record a successful request; only an explicit probe closes HALF_OPEN."""
        now = self._clock()
        with self._lock:
            self._prune_locked(now)
            if is_probe:
                self._state = "closed"
                self._opened_at = None
                self._half_open_probe_inflight = False
                self._events.clear()
                logger.info(
                    f"{self._label} circuit breaker CLOSED after successful probe",
                    event=f"{self._event_prefix}_closed",
                    source=self._source,
                )
                self._events.append((now, False))
                return
            if self._state == "closed":
                self._events.append((now, False))

    def record_non_transient_outcome(self, *, is_probe: bool = False) -> None:
        """Release HALF_OPEN probe lock on non-transient errors (401/param)."""
        if not is_probe:
            return
        with self._lock:
            self._half_open_probe_inflight = False

    def record_transient_failure(
        self,
        *,
        is_probe: bool = False,
        reason: str = "",
    ) -> None:
        """Record a transient failure and open circuit when threshold is reached."""
        now = self._clock()
        listeners_to_notify: list[Callable[[str], None]] = []
        open_reason = reason or "upstream transient failure threshold exceeded"
        with self._lock:
            self._prune_locked(now)
            if is_probe:
                self._state = "open"
                self._opened_at = now
                self._half_open_probe_inflight = False
                listeners_to_notify = list(self._on_open_listeners)
                logger.warning(
                    f"{self._label} circuit breaker re-OPENED after failed probe",
                    event=f"{self._event_prefix}_opened",
                    source=self._source,
                    reason=open_reason[:200],
                    cooldown_seconds=self._cooldown_seconds,
                )
            elif self._state == "closed":
                self._events.append((now, True))
                total = len(self._events)
                if total >= self._min_samples:
                    failures = sum(1 for _, is_fail in self._events if is_fail)
                    rate = failures / total
                    if rate >= self._failure_rate_threshold:
                        self._state = "open"
                        self._opened_at = now
                        self._half_open_probe_inflight = False
                        listeners_to_notify = list(self._on_open_listeners)
                        open_reason = (
                            f"failure_rate={rate:.0%} ({failures}/{total} in "
                            f"{self._window_seconds:.0f}s): {open_reason}"
                        )
                        logger.warning(
                            f"{self._label} circuit breaker OPENED",
                            event=f"{self._event_prefix}_opened",
                            source=self._source,
                            failure_rate=round(rate, 4),
                            window_samples=total,
                            cooldown_seconds=self._cooldown_seconds,
                            reason=open_reason[:200],
                        )
        if listeners_to_notify:
            self._notify_open(listeners_to_notify, open_reason)

    def record_retry(self) -> None:
        """Increment rolling 24h transient retry counter."""
        now = self._clock()
        with self._lock:
            self._prune_locked(now)
            self._retry_timestamps_24h.append(now)

    def reset(self) -> None:
        """Reset breaker back to healthy CLOSED state."""
        with self._lock:
            self._state = "closed"
            self._events.clear()
            self._opened_at = None
            self._half_open_probe_inflight = False
            self._retry_timestamps_24h.clear()

    def snapshot(self) -> CircuitBreakerSnapshot:
        """Return thread-safe circuit breaker snapshot."""
        now = self._clock()
        with self._lock:
            self._prune_locked(now)
            total = len(self._events)
            failures = sum(1 for _, is_fail in self._events if is_fail)
            rate = (failures / total) if total > 0 else 0.0
            state = self._state
            remaining = 0.0
            if state == "open" and self._opened_at is not None:
                elapsed = now - self._opened_at
                if elapsed >= self._cooldown_seconds:
                    state = "half_open"
                    remaining = 0.0
                else:
                    remaining = self._cooldown_seconds - elapsed
            return CircuitBreakerSnapshot(
                state=state,
                window_samples=total,
                window_failures=failures,
                failure_rate=round(rate, 4),
                cooldown_remaining_seconds=round(max(0.0, remaining), 2),
                last_24h_transient_retries=len(self._retry_timestamps_24h),
            )
