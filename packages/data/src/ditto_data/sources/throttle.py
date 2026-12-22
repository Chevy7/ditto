"""
最小间隔节流器 — 基于 ``pyrate-limiter`` GCRA 的数据源请求起点间隔下限实现（#516）.

FRED（官方 2 req/s）与 fuyao（限流后自适应降频）共用的唯一权威实现；
``min_interval`` 为可变属性，供限流退避路径运行时上调（fuyao），0 表示禁用.
"""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime

from pyrate_limiter import (
    GCRA,
    AbstractClock,
    InMemoryStateStore,
    Rate,
    RateItem,
    StateBucket,
)

__all__ = [
    "MinIntervalThrottle",
    "parse_retry_after_seconds",
    "retry_after_backoff_seconds",
]


class _ModuleMonotonicClock(AbstractClock):
    """Monotonic clock reading ``time.monotonic`` in integer milliseconds."""

    def now(self) -> int:
        return round(time.monotonic() * 1000.0)


def parse_retry_after_seconds(
    header_value: str | None,
    *,
    cap_seconds: float = 120.0,
) -> float | None:
    """Parse HTTP ``Retry-After`` (seconds or HTTP-date), clamped to ``cap_seconds``."""
    if header_value is None:
        return None
    raw = header_value.strip()
    if not raw:
        return None
    try:
        delay = float(raw)
    except ValueError:
        try:
            target = parsedate_to_datetime(raw)
        except (TypeError, ValueError):
            return None
        if target.tzinfo is None:
            target = target.replace(tzinfo=UTC)
        delay = (target - datetime.now(UTC)).total_seconds()
    if delay < 0.0:
        return 0.0
    return min(delay, max(0.0, cap_seconds))


def retry_after_backoff_seconds(
    header_value: str | None,
    *,
    attempt: int,
    base_seconds: float = 1.0,
    cap_seconds: float = 120.0,
) -> float:
    """Return ``Retry-After`` delay when present, else capped exponential backoff."""
    parsed = parse_retry_after_seconds(header_value, cap_seconds=cap_seconds)
    if parsed is not None:
        return parsed
    exponent = max(0, attempt - 1)
    return min(max(0.0, base_seconds) * (2.0**exponent), max(0.0, cap_seconds))


class MinIntervalThrottle:
    """
    把相邻请求起点间隔压到 ``min_interval`` 以上（``pyrate-limiter`` GCRA）.

    线程安全（#658 批次4a correctness F2）：回补车道按 chunk 并发
    （ThreadPoolExecutor 多线程共享同一 source 实例），锁内完成
    「判余量→睡→记起点」，任意并发形态下相邻起点间隔恒达标。
    支持运行时动态调整 ``min_interval``（如 ``fuyao`` 限流退避）。
    """

    def __init__(
        self,
        min_interval: float,
        *,
        clock: AbstractClock | None = None,
        sleep: Callable[[float], None] | None = None,
    ) -> None:
        self.min_interval = max(0.0, min_interval)
        self._clock: AbstractClock = clock or _ModuleMonotonicClock()
        self._sleep_override = sleep
        self._lock = threading.Lock()
        self._bucket: StateBucket | None = None
        self._bucket_interval_ms: int | None = None
        self._last_start_ms: int | None = None
        self._last_request_monotonic: float | None = None

    def _ensure_bucket_unlocked(self, interval_ms: int) -> StateBucket:
        if self._bucket is None or self._bucket_interval_ms != interval_ms:
            bucket = StateBucket(
                [Rate(1, interval_ms, burst=1)],
                algorithm=GCRA(),
                store=InMemoryStateStore(),
                clock=self._clock,
            )
            if self._last_start_ms is not None:
                bucket.put(RateItem("throttle", self._last_start_ms, weight=1))
            self._bucket = bucket
            self._bucket_interval_ms = interval_ms
        return self._bucket

    def wait(self) -> None:
        """阻塞到距上次请求起点满 ``min_interval``；记录本次起点."""
        sleep_fn = self._sleep_override or time.sleep
        with self._lock:
            while True:
                current_interval = self.min_interval
                if current_interval <= 0:
                    return
                interval_ms = max(1, round(current_interval * 1000.0))
                bucket = self._ensure_bucket_unlocked(interval_ms)
                raw_now = self._clock.now()
                if not isinstance(raw_now, int):  # pragma: no cover - sync clocks only
                    msg = "MinIntervalThrottle requires a synchronous integer clock"
                    raise TypeError(msg)
                now_ms = raw_now
                item = RateItem("throttle", now_ms, weight=1)
                if bucket.put(item) is True:
                    self._last_start_ms = now_ms
                    self._last_request_monotonic = time.monotonic()
                    return
                wait_ms = bucket.waiting(item)
                delay_s = (
                    max(1, int(wait_ms)) / 1000.0 if isinstance(wait_ms, int) else 0.001
                )
                sleep_fn(delay_s)

    def _try_acquire_or_delay_seconds(self) -> float:
        """Atomically acquire a token (0.0) or return required delay in seconds."""
        with self._lock:
            current_interval = self.min_interval
            if current_interval <= 0:
                return 0.0
            interval_ms = max(1, round(current_interval * 1000.0))
            bucket = self._ensure_bucket_unlocked(interval_ms)
            raw_now = self._clock.now()
            if not isinstance(raw_now, int):  # pragma: no cover - sync clocks only
                msg = "MinIntervalThrottle requires a synchronous integer clock"
                raise TypeError(msg)
            now_ms = raw_now
            item = RateItem("throttle", now_ms, weight=1)
            if bucket.put(item) is True:
                self._last_start_ms = now_ms
                self._last_request_monotonic = time.monotonic()
                return 0.0
            wait_ms = bucket.waiting(item)
            return max(1, int(wait_ms)) / 1000.0 if isinstance(wait_ms, int) else 0.001

    async def await_wait(self) -> None:
        """Async counterpart of ``wait()`` using non-blocking ``asyncio.sleep``."""
        while True:
            delay_s = self._try_acquire_or_delay_seconds()
            if delay_s <= 0.0:
                return
            await asyncio.sleep(delay_s)
