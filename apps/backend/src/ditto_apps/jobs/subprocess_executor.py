"""Bounded spawn-context subprocess pool isolating CPU/IO-heavy jobs from FastAPI."""

from __future__ import annotations

import asyncio
import multiprocessing
import os
import threading
from collections.abc import Callable
from concurrent.futures import Future, ProcessPoolExecutor
from functools import partial
from typing import Final

from ditto_platform.foundation import logger

__all__ = [
    "DEFAULT_SUBPROCESS_MAX_WORKERS",
    "MAX_SUBPROCESS_WORKERS",
    "BoundedSubprocessExecutor",
    "get_subprocess_executor",
    "shutdown_subprocess_executor",
]

DEFAULT_SUBPROCESS_MAX_WORKERS: Final[int] = 2
MAX_SUBPROCESS_WORKERS: Final[int] = 4


def _configured_max_workers() -> int:
    raw = os.getenv("DITTO_SUBPROCESS_MAX_WORKERS", "").strip()
    if not raw:
        return DEFAULT_SUBPROCESS_MAX_WORKERS
    try:
        parsed = int(raw)
    except ValueError:
        return DEFAULT_SUBPROCESS_MAX_WORKERS
    return max(1, min(parsed, MAX_SUBPROCESS_WORKERS))


class BoundedSubprocessExecutor:
    """Lazy, bounded ``spawn`` process pool for backtests and ingestion waves."""

    def __init__(self, *, max_workers: int | None = None) -> None:
        resolved = _configured_max_workers() if max_workers is None else max_workers
        if not 1 <= resolved <= MAX_SUBPROCESS_WORKERS:
            msg = f"max_workers must be between 1 and {MAX_SUBPROCESS_WORKERS}"
            raise ValueError(msg)
        self._max_workers = resolved
        self._lock = threading.Lock()
        self._pool: ProcessPoolExecutor | None = None

    @property
    def max_workers(self) -> int:
        """Return configured maximum worker processes."""
        return self._max_workers

    @property
    def active(self) -> bool:
        """Return whether the underlying process pool has been started."""
        with self._lock:
            return self._pool is not None

    def _ensure_pool(self) -> ProcessPoolExecutor:
        with self._lock:
            if self._pool is None:
                ctx = multiprocessing.get_context("spawn")
                self._pool = ProcessPoolExecutor(
                    max_workers=self._max_workers,
                    mp_context=ctx,
                )
                logger.info(
                    "Started bounded subprocess executor",
                    event="subprocess_executor_started",
                    max_workers=self._max_workers,
                )
            return self._pool

    def submit[**P, R](
        self,
        fn: Callable[P, R],
        *args: P.args,
        **kwargs: P.kwargs,
    ) -> Future[R]:
        """Submit a top-level picklable callable to the bounded process pool."""
        pool = self._ensure_pool()
        return pool.submit(fn, *args, **kwargs)

    async def run_async[**P, R](
        self,
        fn: Callable[P, R],
        *args: P.args,
        **kwargs: P.kwargs,
    ) -> R:
        """Run a top-level picklable callable without blocking the ASGI event loop."""
        pool = self._ensure_pool()
        loop = asyncio.get_running_loop()
        if kwargs:
            return await loop.run_in_executor(pool, partial(fn, *args, **kwargs))
        return await loop.run_in_executor(pool, fn, *args)

    def shutdown(self, *, wait: bool = False, cancel_futures: bool = True) -> None:
        """Shut down the worker pool cleanly and allow lazy re-initialization."""
        with self._lock:
            pool = self._pool
            self._pool = None
        if pool is not None:
            pool.shutdown(wait=wait, cancel_futures=cancel_futures)
            logger.info(
                "Stopped bounded subprocess executor",
                event="subprocess_executor_stopped",
            )


_SHARED_LOCK = threading.Lock()
_SHARED_EXECUTOR: BoundedSubprocessExecutor | None = None


def get_subprocess_executor() -> BoundedSubprocessExecutor:
    """Return the process-wide bounded subprocess executor."""
    global _SHARED_EXECUTOR  # noqa: PLW0603 - process-wide bounded worker pool
    with _SHARED_LOCK:
        if _SHARED_EXECUTOR is None:
            _SHARED_EXECUTOR = BoundedSubprocessExecutor()
        return _SHARED_EXECUTOR


def shutdown_subprocess_executor(*, wait: bool = False) -> None:
    """Shut down and clear the process-wide bounded subprocess executor."""
    global _SHARED_EXECUTOR  # noqa: PLW0603 - process-wide bounded worker pool
    with _SHARED_LOCK:
        executor = _SHARED_EXECUTOR
        _SHARED_EXECUTOR = None
    if executor is not None:
        executor.shutdown(wait=wait, cancel_futures=True)
