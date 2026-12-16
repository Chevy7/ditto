"""Thread-safe in-process Singleflight deduplication group."""

from __future__ import annotations

import threading
from collections.abc import Callable

__all__ = ["SingleflightGroup"]


class _Call[V]:
    __slots__ = ("done", "error", "result")

    def __init__(self) -> None:
        self.done = threading.Event()
        self.result: tuple[V] | None = None
        self.error: BaseException | None = None


class SingleflightGroup[K, V]:
    """Coalesce concurrent in-process calls for the same key into one execution."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._inflight: dict[K, _Call[V]] = {}

    def do(self, key: K, fn: Callable[[], V]) -> V:
        """Execute ``fn()`` once per concurrent ``key`` and share result/error."""
        with self._lock:
            existing = self._inflight.get(key)
            if existing is None:
                call: _Call[V] = _Call()
                self._inflight[key] = call
                is_leader = True
            else:
                call = existing
                is_leader = False

        if not is_leader:
            call.done.wait()
            if call.error is not None:
                raise call.error
            if call.result is None:
                raise RuntimeError("singleflight leader exited without producing value")
            return call.result[0]

        try:
            value = fn()
            call.result = (value,)
        except BaseException as exc:
            call.error = exc
            raise
        finally:
            with self._lock:
                self._inflight.pop(key, None)
            call.done.set()
        return value
