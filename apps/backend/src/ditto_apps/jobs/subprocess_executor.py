"""Bounded spawn-context subprocess pool isolating CPU/IO-heavy jobs from FastAPI."""

from __future__ import annotations

import asyncio
import contextlib
import multiprocessing
import os
import threading
from collections.abc import Callable
from concurrent.futures import Future, ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from functools import partial
from typing import Any, Final

from ditto_platform.foundation import logger

__all__ = [
    "DEFAULT_SUBPROCESS_MAX_TASKS_PER_CHILD",
    "DEFAULT_SUBPROCESS_MAX_WORKERS",
    "MAX_SUBPROCESS_WORKERS",
    "BoundedSubprocessExecutor",
    "get_subprocess_executor",
    "get_wave_subprocess_executor",
    "shutdown_subprocess_executor",
]

DEFAULT_SUBPROCESS_MAX_WORKERS: Final[int] = 2
MAX_SUBPROCESS_WORKERS: Final[int] = 4
DEFAULT_SUBPROCESS_MAX_TASKS_PER_CHILD: Final[int] = 10


def _configured_max_workers() -> int:
    raw = os.getenv("DITTO_SUBPROCESS_MAX_WORKERS", "").strip()
    if not raw:
        return DEFAULT_SUBPROCESS_MAX_WORKERS
    try:
        parsed = int(raw)
    except ValueError:
        return DEFAULT_SUBPROCESS_MAX_WORKERS
    return max(1, min(parsed, MAX_SUBPROCESS_WORKERS))


def _configured_max_tasks_per_child() -> int:
    raw = os.getenv("DITTO_SUBPROCESS_MAX_TASKS_PER_CHILD", "").strip()
    if not raw:
        return DEFAULT_SUBPROCESS_MAX_TASKS_PER_CHILD
    try:
        parsed = int(raw)
    except ValueError:
        return DEFAULT_SUBPROCESS_MAX_TASKS_PER_CHILD
    return max(1, parsed)


def _snapshot_pool_processes(pool: object) -> list[Any]:
    """Snapshot worker handles safely even if ``pool._processes`` mutates."""
    raw = getattr(pool, "_processes", None)
    if not raw:
        return []
    for _ in range(3):
        try:
            return list(raw.values())
        except RuntimeError:
            continue
    return []


def _terminate_pool_processes(pool: object) -> None:
    """Best-effort terminate/kill remaining worker processes after shutdown timeout."""
    processes = _snapshot_pool_processes(pool)
    for proc in processes:
        with contextlib.suppress(ValueError, OSError):
            if proc.is_alive():
                proc.terminate()
    for proc in processes:
        with contextlib.suppress(ValueError, OSError):
            proc.join(timeout=0.5)
    for proc in processes:
        with contextlib.suppress(ValueError, OSError):
            if proc.is_alive():
                proc.kill()
                proc.join(timeout=0.5)


class BoundedSubprocessExecutor:
    """Lazy, bounded ``spawn`` process pool for backtests and ingestion waves."""

    def __init__(
        self,
        *,
        max_workers: int | None = None,
        max_tasks_per_child: int | None = None,
    ) -> None:
        resolved = _configured_max_workers() if max_workers is None else max_workers
        if not 1 <= resolved <= MAX_SUBPROCESS_WORKERS:
            msg = f"max_workers must be between 1 and {MAX_SUBPROCESS_WORKERS}"
            raise ValueError(msg)
        resolved_tasks = (
            _configured_max_tasks_per_child()
            if max_tasks_per_child is None
            else max_tasks_per_child
        )
        if resolved_tasks < 1:
            msg = f"max_tasks_per_child must be >= 1, got {resolved_tasks}"
            raise ValueError(msg)
        self._max_workers = resolved
        self._max_tasks_per_child = resolved_tasks
        self._lock = threading.Lock()
        self._pool: ProcessPoolExecutor | None = None

    @property
    def max_workers(self) -> int:
        """Return configured maximum worker processes."""
        return self._max_workers

    @property
    def max_tasks_per_child(self) -> int:
        """Return worker recycle threshold to release Polars/Arrow memory arenas."""
        return self._max_tasks_per_child

    @property
    def active(self) -> bool:
        """Return whether the underlying process pool has been started."""
        with self._lock:
            return self._pool is not None and not getattr(self._pool, "_broken", False)

    def _discard_pool(
        self,
        pool: ProcessPoolExecutor,
        *,
        shutdown_pool: bool = True,
    ) -> None:
        """Detach (and optionally shut down) a broken pool so next call recreates it."""
        with self._lock:
            if self._pool is not pool:
                return
            self._pool = None
        if shutdown_pool:
            try:
                pool.shutdown(wait=False, cancel_futures=True)
            except Exception as exc:  # pragma: no cover - defensive cleanup
                logger.debug(
                    "Broken pool shutdown raised during recycle",
                    event="subprocess_executor_recycle_cleanup_error",
                    error=str(exc),
                )
        logger.warning(
            "Recycled broken subprocess pool",
            event="subprocess_executor_recycled",
            max_workers=self._max_workers,
        )

    def _ensure_pool(self) -> ProcessPoolExecutor:
        broken_pool: ProcessPoolExecutor | None = None
        with self._lock:
            if self._pool is not None and getattr(self._pool, "_broken", False):
                broken_pool = self._pool
                self._pool = None
            if self._pool is None:
                ctx = multiprocessing.get_context("spawn")
                self._pool = ProcessPoolExecutor(
                    max_workers=self._max_workers,
                    mp_context=ctx,
                    max_tasks_per_child=self._max_tasks_per_child,
                )
                logger.info(
                    "Started bounded subprocess executor",
                    event="subprocess_executor_started",
                    max_workers=self._max_workers,
                    max_tasks_per_child=self._max_tasks_per_child,
                )
            pool = self._pool
        if broken_pool is not None:
            try:
                broken_pool.shutdown(wait=False, cancel_futures=True)
            except Exception as exc:  # pragma: no cover - defensive cleanup
                logger.debug(
                    "Broken pool shutdown raised during replacement",
                    event="subprocess_executor_replace_cleanup_error",
                    error=str(exc),
                )
        return pool

    def submit[**P, R](
        self,
        fn: Callable[P, R],
        *args: P.args,
        **kwargs: P.kwargs,
    ) -> Future[R]:
        """Submit a top-level picklable callable to the bounded process pool."""
        pool = self._ensure_pool()
        try:
            future = pool.submit(fn, *args, **kwargs)
        except BrokenProcessPool:
            self._discard_pool(pool)
            raise

        def _recycle_on_broken(done: Future[R]) -> None:
            if done.cancelled():
                return
            if isinstance(done.exception(), BrokenProcessPool):
                # Runs on ProcessPoolExecutor's manager thread while it holds
                # shutdown_lock during terminate_broken(); calling pool.shutdown()
                # synchronously here would self-deadlock on shutdown_lock.
                self._discard_pool(pool, shutdown_pool=False)

        future.add_done_callback(_recycle_on_broken)
        return future

    async def run_async[**P, R](
        self,
        fn: Callable[P, R],
        *args: P.args,
        **kwargs: P.kwargs,
    ) -> R:
        """Run a top-level picklable callable without blocking the ASGI event loop."""
        pool = self._ensure_pool()
        loop = asyncio.get_running_loop()
        try:
            if kwargs:
                return await loop.run_in_executor(pool, partial(fn, *args, **kwargs))
            return await loop.run_in_executor(pool, fn, *args)
        except BrokenProcessPool:
            self._discard_pool(pool)
            raise

    def shutdown(
        self,
        *,
        wait: bool = False,
        cancel_futures: bool = True,
        timeout: float | None = None,
    ) -> None:
        """Shut down the worker pool cleanly with an optional bounded grace timeout."""
        with self._lock:
            pool = self._pool
            self._pool = None
        if pool is None:
            return
        if not wait or timeout is None:
            pool.shutdown(wait=wait, cancel_futures=cancel_futures)
        else:
            grace = max(0.0, float(timeout))
            closer = threading.Thread(
                target=pool.shutdown,
                kwargs={"wait": True, "cancel_futures": cancel_futures},
                name="ditto-subprocess-shutdown",
                daemon=True,
            )
            closer.start()
            closer.join(timeout=grace)
            if closer.is_alive():
                logger.warning(
                    "Subprocess executor shutdown timed out; terminating workers",
                    event="subprocess_executor_shutdown_timeout",
                    timeout_seconds=grace,
                )
                _terminate_pool_processes(pool)
                closer.join(timeout=1.0)
        logger.info(
            "Stopped bounded subprocess executor",
            event="subprocess_executor_stopped",
        )


_SHARED_LOCK = threading.Lock()
_SHARED_EXECUTOR: BoundedSubprocessExecutor | None = None
_WAVE_EXECUTOR: BoundedSubprocessExecutor | None = None


def get_subprocess_executor() -> BoundedSubprocessExecutor:
    """Return the process-wide bounded subprocess executor for research/backtests."""
    global _SHARED_EXECUTOR  # noqa: PLW0603 - process-wide bounded worker pool
    with _SHARED_LOCK:
        if _SHARED_EXECUTOR is None:
            _SHARED_EXECUTOR = BoundedSubprocessExecutor()
        return _SHARED_EXECUTOR


def get_wave_subprocess_executor() -> BoundedSubprocessExecutor:
    """Return a dedicated 1-worker subprocess pool isolated for scheduled waves."""
    global _WAVE_EXECUTOR  # noqa: PLW0603 - dedicated single-worker wave pool
    with _SHARED_LOCK:
        if _WAVE_EXECUTOR is None:
            _WAVE_EXECUTOR = BoundedSubprocessExecutor(max_workers=1)
        return _WAVE_EXECUTOR


def shutdown_subprocess_executor(
    *,
    wait: bool = False,
    timeout: float | None = None,
) -> None:
    """Shut down and clear both research and wave bounded subprocess executors."""
    global _SHARED_EXECUTOR, _WAVE_EXECUTOR  # noqa: PLW0603 - process-wide pools
    with _SHARED_LOCK:
        executors = [ex for ex in (_SHARED_EXECUTOR, _WAVE_EXECUTOR) if ex is not None]
        _SHARED_EXECUTOR = None
        _WAVE_EXECUTOR = None
    for executor in executors:
        executor.shutdown(wait=wait, cancel_futures=True, timeout=timeout)
