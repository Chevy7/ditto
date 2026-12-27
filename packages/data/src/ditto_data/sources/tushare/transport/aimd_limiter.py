"""AIMD adaptive concurrency, 3-state circuit breaker, and tiered retry policy."""

from __future__ import annotations

import random
import threading
from collections import deque
from collections.abc import Callable, Generator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Final, Literal

from ditto_platform.foundation import logger

from ditto_data.sources.base import (
    SourceAuthenticationError,
    SourceFetchError,
    SourceRateLimitError,
)
from ditto_data.sources.circuit_breaker import (
    CircuitBreaker,
    CircuitState,
)

__all__ = [
    "RETRY_BACKOFF_SCHEDULE",
    "AIMDCongestionController",
    "AIMDSnapshot",
    "CriticalityTier",
    "TushareTransportTelemetrySnapshot",
    "compute_retry_wait",
    "current_tushare_criticality_tier",
    "current_tushare_lane_cap",
    "get_shared_aimd_controller",
    "get_shared_circuit_breaker",
    "get_tushare_transport_telemetry",
    "is_fatal_source_error",
    "is_transient_rate_limit_error",
    "max_retry_attempts",
    "register_circuit_open_listener",
    "reset_shared_tushare_telemetry",
    "retry_backoff_schedule",
    "tushare_criticality_tier",
    "tushare_lane_cap",
]

type CriticalityTier = Literal["C0", "C1", "C2", "C3"]

_MIN_LANES: Final[int] = 1
_MAX_LANES: Final[int] = 8
_DEFAULT_AI_WINDOW: Final[int] = 30
_DEFAULT_LATENCY_WINDOW: Final[int] = 60
_BASELINE_MIN_SAMPLES: Final[int] = 5
_BASELINE_EPSILON_SECONDS: Final[float] = 1e-6
_DEFAULT_LATENCY_P95_MULTIPLIER: Final[float] = 2.5

# local-222 G6A: Tiered transient backoff schedules (base seconds before +0..15% jitter)
# C0: 6 attempts (~60.5s), C1: 5 (~40.5s), C2: 4 (~17.5s), C3: 3 (~5.5s)
RETRY_BACKOFF_SCHEDULE: Final[dict[CriticalityTier, tuple[float, ...]]] = {
    "C0": (1.5, 4.0, 9.0, 18.0, 28.0),
    "C1": (1.5, 4.0, 10.0, 25.0),
    "C2": (1.5, 4.0, 12.0),
    "C3": (1.5, 4.0),
}

_active_criticality_tier: ContextVar[CriticalityTier] = ContextVar(
    "ditto_tushare_criticality_tier", default="C1"
)
_active_lane_cap: ContextVar[int | None] = ContextVar(
    "ditto_tushare_lane_cap", default=None
)


@dataclass(frozen=True, slots=True)
class AIMDSnapshot:
    """Point-in-time snapshot of AIMD adaptive concurrency state."""

    effective_limit: int
    max_limit: int
    inflight: int
    consecutive_successes: int
    baseline_latency_seconds: float | None
    p95_latency_seconds: float | None


@dataclass(frozen=True, slots=True)
class TushareTransportTelemetrySnapshot:
    """Combined process-level transport telemetry for ``/api/v1/system/data-health``."""

    effective_fetch_lanes: int
    configured_fetch_lanes: int
    circuit_breaker_state: CircuitState
    last_24h_transient_retries: int
    window_failure_rate: float
    cooldown_remaining_seconds: float


def _clamp_lanes(value: int) -> int:
    return max(_MIN_LANES, min(_MAX_LANES, int(value)))


def _percentile(values: list[float], pct: float) -> float:
    ordered = sorted(values)
    if not ordered:
        return 0.0
    idx = min(len(ordered) - 1, max(0, int((len(ordered) - 1) * pct)))
    return ordered[idx]


@contextmanager
def tushare_criticality_tier(tier: CriticalityTier) -> Generator[None]:
    """Scope Tushare retry budget to the active dataset criticality tier (C0..C3)."""
    token = _active_criticality_tier.set(tier)
    try:
        yield
    finally:
        _active_criticality_tier.reset(token)


def current_tushare_criticality_tier() -> CriticalityTier:
    """Return active Tushare criticality tier (defaults to ``'C1'``)."""
    return _active_criticality_tier.get()


@contextmanager
def tushare_lane_cap(max_lanes: int) -> Generator[None]:
    """Temporarily cap concurrent Tushare in-flight permits in the current context."""
    clamped = _clamp_lanes(max_lanes)
    existing = _active_lane_cap.get()
    effective = min(existing, clamped) if existing is not None else clamped
    token = _active_lane_cap.set(effective)
    try:
        yield
    finally:
        _active_lane_cap.reset(token)


def current_tushare_lane_cap() -> int | None:
    """Return active contextual Tushare lane cap, if any."""
    return _active_lane_cap.get()


def retry_backoff_schedule(tier: CriticalityTier | None = None) -> tuple[float, ...]:
    """Return base backoff wait tuple (seconds) for the given or active tier."""
    resolved = tier or _active_criticality_tier.get()
    return RETRY_BACKOFF_SCHEDULE[resolved]


def max_retry_attempts(tier: CriticalityTier | None = None) -> int:
    """Return total attempts (initial + retries) for the given or active tier."""
    return 1 + len(retry_backoff_schedule(tier))


def compute_retry_wait(
    attempt_number: int,
    tier: CriticalityTier | None = None,
    *,
    jitter_ratio: float = 0.15,
) -> float:
    """Compute positive-jittered backoff wait for 1-based failed ``attempt_number``."""
    schedule = retry_backoff_schedule(tier)
    idx = min(max(0, attempt_number - 1), len(schedule) - 1)
    base = schedule[idx]
    if jitter_ratio <= 0.0:
        return base
    return base + random.uniform(0.0, base * jitter_ratio)  # noqa: S311


class AIMDCongestionController:
    """
    Additive-Increase / Multiplicative-Decrease (AIMD) concurrency controller.

    - Multiplicative decrease: on congestion (429 / timeout / network reset / 5xx),
      halve ``effective_limit`` immediately (floor 1) and reset consecutive successes.
    - Additive increase: every ``ai_window`` (30) consecutive successful responses
      whose P95 latency stays within ``2.5x`` of healthy baseline, increment
      ``effective_limit`` by 1 up to ``max_limit``.
    """

    def __init__(
        self,
        *,
        max_limit: int = _MAX_LANES,
        ai_window: int = _DEFAULT_AI_WINDOW,
        latency_p95_multiplier: float = _DEFAULT_LATENCY_P95_MULTIPLIER,
    ) -> None:
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._max_limit = _clamp_lanes(max_limit)
        self._effective_limit = self._max_limit
        self._inflight = 0
        self._ai_window = max(1, int(ai_window))
        self._latency_p95_multiplier = max(1.0, float(latency_p95_multiplier))
        self._consecutive_successes = 0
        self._latencies: deque[float] = deque(maxlen=_DEFAULT_LATENCY_WINDOW)
        self._baseline_latency: float | None = None

    @property
    def max_limit(self) -> int:
        """Configured maximum concurrency limit."""
        with self._lock:
            return self._max_limit

    @property
    def effective_limit(self) -> int:
        """Current AIMD-adjusted concurrency limit."""
        with self._lock:
            return self._effective_limit

    def set_max_limit(self, new_max: int) -> None:
        """Update configured ceiling while preserving active congestion backoff."""
        clamped = _clamp_lanes(new_max)
        with self._cond:
            prev_max = self._max_limit
            self._max_limit = clamped
            if self._effective_limit == prev_max:
                self._effective_limit = clamped
            else:
                self._effective_limit = min(self._effective_limit, clamped)
            self._cond.notify_all()

    def reset(self, *, max_limit: int | None = None) -> None:
        """Reset adaptive window and latency baseline back to full healthy capacity."""
        with self._cond:
            if max_limit is not None:
                self._max_limit = _clamp_lanes(max_limit)
            self._effective_limit = self._max_limit
            self._consecutive_successes = 0
            self._latencies.clear()
            self._baseline_latency = None
            self._cond.notify_all()

    @contextmanager
    def slot(self, *, cap: int | None = None) -> Generator[None]:
        """Acquire one dynamic concurrency permit and release on exit."""
        clamped_cap = _clamp_lanes(cap) if cap is not None else None
        with self._cond:
            while True:
                limit = self._effective_limit
                if clamped_cap is not None:
                    limit = min(limit, clamped_cap)
                if self._inflight < limit:
                    self._inflight += 1
                    break
                self._cond.wait()
        try:
            yield
        finally:
            with self._cond:
                self._inflight = max(0, self._inflight - 1)
                self._cond.notify_all()

    def on_success(self, latency_seconds: float) -> int:
        """Record a healthy response and apply additive increase when eligible."""
        latency = max(0.0, float(latency_seconds))
        with self._cond:
            self._latencies.append(latency)
            if self._baseline_latency is None:
                if len(self._latencies) >= _BASELINE_MIN_SAMPLES:
                    self._baseline_latency = _percentile(list(self._latencies), 0.5)
            elif latency > 0.0 and (
                self._baseline_latency <= 0.0
                or latency <= self._baseline_latency * self._latency_p95_multiplier
            ):
                self._baseline_latency = 0.95 * self._baseline_latency + 0.05 * latency

            self._consecutive_successes += 1
            if self._consecutive_successes >= self._ai_window:
                self._consecutive_successes = 0
                if self._effective_limit < self._max_limit and self._latency_healthy():
                    prev = self._effective_limit
                    self._effective_limit = min(
                        self._max_limit, self._effective_limit + 1
                    )
                    logger.info(
                        "Tushare AIMD additive concurrency increase",
                        event="tushare_aimd_increase",
                        previous_limit=prev,
                        effective_limit=self._effective_limit,
                        max_limit=self._max_limit,
                    )
                    self._cond.notify_all()
            return self._effective_limit

    def on_congestion(self, *, reason: str = "") -> int:
        """Apply multiplicative decrease on transient congestion or network error."""
        with self._cond:
            self._consecutive_successes = 0
            prev = self._effective_limit
            self._effective_limit = max(_MIN_LANES, self._effective_limit // 2)
            if self._effective_limit != prev:
                logger.warning(
                    "Tushare AIMD multiplicative concurrency decrease",
                    event="tushare_aimd_decrease",
                    previous_limit=prev,
                    effective_limit=self._effective_limit,
                    max_limit=self._max_limit,
                    reason=reason[:160],
                )
            self._cond.notify_all()
            return self._effective_limit

    def _latency_healthy(self) -> bool:
        baseline = self._baseline_latency
        if (
            baseline is None
            or baseline <= _BASELINE_EPSILON_SECONDS
            or not self._latencies
        ):
            return True
        p95 = _percentile(list(self._latencies), 0.95)
        return p95 <= baseline * self._latency_p95_multiplier

    def snapshot(self) -> AIMDSnapshot:
        """Return thread-safe telemetry snapshot."""
        with self._lock:
            p95 = _percentile(list(self._latencies), 0.95) if self._latencies else None
            return AIMDSnapshot(
                effective_limit=self._effective_limit,
                max_limit=self._max_limit,
                inflight=self._inflight,
                consecutive_successes=self._consecutive_successes,
                baseline_latency_seconds=self._baseline_latency,
                p95_latency_seconds=p95,
            )


_shared_aimd = AIMDCongestionController(max_limit=_MAX_LANES)
_shared_circuit_breaker = CircuitBreaker(source="tushare")


def get_shared_aimd_controller(
    *, max_limit: int | None = None
) -> AIMDCongestionController:
    """Return process-wide shared AIMD controller, updating max_limit if provided."""
    if max_limit is not None:
        _shared_aimd.set_max_limit(max_limit)
    return _shared_aimd


def get_shared_circuit_breaker() -> CircuitBreaker:
    """Return process-wide shared Tushare circuit breaker."""
    return _shared_circuit_breaker


def register_circuit_open_listener(listener: Callable[[str], None]) -> None:
    """Attach a process-wide listener invoked when the shared circuit breaker opens."""
    _shared_circuit_breaker.add_open_listener(listener)


def get_tushare_transport_telemetry() -> TushareTransportTelemetrySnapshot:
    """Return live process-wide AIMD + circuit breaker telemetry."""
    aimd_snap = _shared_aimd.snapshot()
    cb_snap = _shared_circuit_breaker.snapshot()
    return TushareTransportTelemetrySnapshot(
        effective_fetch_lanes=aimd_snap.effective_limit,
        configured_fetch_lanes=aimd_snap.max_limit,
        circuit_breaker_state=cb_snap.state,
        last_24h_transient_retries=cb_snap.last_24h_transient_retries,
        window_failure_rate=cb_snap.failure_rate,
        cooldown_remaining_seconds=cb_snap.cooldown_remaining_seconds,
    )


_NON_RETRYABLE_QUOTA_MARKERS: Final[tuple[str, ...]] = (
    "daily quota",
    "每天最多访问",
    "ip超限",
)
_FATAL_FETCH_FAILURE_CODES: Final[frozenset[str]] = frozenset(
    {
        "SOURCE_PARAMETER_ERROR",
        "SOURCE_CONTRACT_ERROR",
        "SOURCE_UNSUPPORTED",
        "SOURCE_PERMISSION_DENIED",
    }
)


def is_transient_rate_limit_error(error: BaseException) -> bool:
    """Return True for minute-frequency/concurrency limits (not daily quota/IP)."""
    if not isinstance(error, SourceRateLimitError):
        return False
    if error.details.get("retryable") is False:
        return False
    lowered = str(error).lower()
    return not any(marker in lowered for marker in _NON_RETRYABLE_QUOTA_MARKERS)


def is_fatal_source_error(exc: BaseException) -> bool:
    """Return True for non-retryable source errors (401/403, quota, bad params)."""
    if isinstance(exc, SourceAuthenticationError):
        return True
    if isinstance(exc, SourceRateLimitError):
        return not is_transient_rate_limit_error(exc)
    if isinstance(exc, SourceFetchError):
        return exc.details.get("failure_code") in _FATAL_FETCH_FAILURE_CODES
    return False


def reset_shared_tushare_telemetry(*, max_limit: int = _MAX_LANES) -> None:
    """Reset process-wide shared AIMD and circuit breaker (for tests)."""
    _shared_aimd.reset(max_limit=max_limit)
    _shared_circuit_breaker.reset()
