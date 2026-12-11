"""
最小间隔节流器 — 数据源 client 共享的请求起点间隔下限实现（#516）.

FRED（官方 2 req/s）与 fuyao（限流后自适应降频）共用的唯一权威实现；
``min_interval`` 为可变属性，供限流退避路径运行时上调（fuyao），0 表示禁用.
"""

from __future__ import annotations

import threading
import time
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime

__all__ = [
    "MinIntervalThrottle",
    "parse_retry_after_seconds",
    "retry_after_backoff_seconds",
]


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
    把相邻请求起点间隔压到 ``min_interval`` 以上（monotonic 时钟）.

    线程安全（#658 批次4a correctness F2）：回补车道按 chunk 并发
    （ThreadPoolExecutor 多线程共享同一 source 实例），无锁的
    check→sleep→set 会让多线程同窗齐发、突破限频——锁内完成
    「判余量→睡→记起点」，任意并发形态下相邻起点间隔恒达标。
    """

    def __init__(self, min_interval: float) -> None:
        self.min_interval = max(0.0, min_interval)
        self._last_request_monotonic: float | None = None
        self._lock = threading.Lock()

    def wait(self) -> None:
        """阻塞到距上次请求起点满 ``min_interval``；记录本次起点."""
        if self.min_interval <= 0:
            return
        with self._lock:
            now = time.monotonic()
            if self._last_request_monotonic is not None:
                remaining = self.min_interval - (now - self._last_request_monotonic)
                if remaining > 0:
                    time.sleep(remaining)
            # 起点=请求发起时刻：即使请求随后失败也计入间隔（失败重试同样限频）
            self._last_request_monotonic = time.monotonic()
