"""Concurrent callers share a calculation, never a caller's local cancellation."""

from __future__ import annotations

import threading
from collections.abc import Generator
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager

import pytest
from ditto_application.exceptions import AppCommandError
from ditto_application.processes.execution._dual_speed_dedup import (
    CancelToken,
    SingleflightBoundedGate,
    _InFlightCall,
    check_cancel,
)


@contextmanager
def _observe_join(
    gate: SingleflightBoundedGate, monkeypatch: pytest.MonkeyPatch
) -> Generator[threading.Event]:
    """Release the owner only after the follower has claimed its share."""
    joined = threading.Event()
    wait = gate._wait_follower

    def notify(flight: _InFlightCall, cancel_event: threading.Event | None) -> object:
        joined.set()
        return wait(flight, cancel_event)

    with monkeypatch.context() as patch:
        patch.setattr(gate, "_wait_follower", notify)
        yield joined


def _cancelled(result: Future[int]) -> None:
    with pytest.raises(AppCommandError) as exc:
        result.result(timeout=10)
    assert exc.value.details["code"] == "COMPUTATION_CANCELLED"


@pytest.mark.parametrize(
    ("first", "second"), [(False, False), (True, False), (False, True), (True, True)]
)
def test_each_caller_controls_only_its_own_wait(
    first: bool, second: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    gate = SingleflightBoundedGate(max_in_flight=1)
    cancel_a, cancel_b = threading.Event(), threading.Event()
    start, release = threading.Event(), threading.Event()
    stopped: list[bool] = []

    def compute(token: CancelToken) -> int:
        start.set()
        assert release.wait(10)
        stopped.append(token.is_set())
        check_cancel(token)
        return 42

    with ThreadPoolExecutor(2) as workers, _observe_join(gate, monkeypatch) as joined:
        a = workers.submit(gate.run, "sweep", compute, cancel_event=cancel_a)
        assert start.wait(10)
        b = workers.submit(gate.run, "sweep", compute, cancel_event=cancel_b)
        try:
            assert joined.wait(10)
            if first:
                cancel_a.set()
            if second:
                cancel_b.set()
                _cancelled(b)
        finally:
            release.set()
        for cancel, result in ((first, a), (second, b)):
            if cancel:
                _cancelled(result)
            else:
                assert result.result(timeout=10) == 42
    assert stopped == [first and second]
    assert gate.active_count == gate.waiter_count == 0
    assert gate.run("sweep", lambda _: 43) == 43


def test_shared_failure_wakes_everyone_and_is_not_cached(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gate = SingleflightBoundedGate()
    start = threading.Event()
    with ThreadPoolExecutor(2) as workers, _observe_join(gate, monkeypatch) as joined:

        def fail(_: CancelToken) -> int:
            start.set()
            assert joined.wait(10)
            raise ValueError("panel unavailable")

        a = workers.submit(gate.run, "wf", fail)
        assert start.wait(10)
        b = workers.submit(gate.run, "wf", lambda _: 11)
        for result in (a, b):
            with pytest.raises(ValueError, match="panel unavailable"):
                result.result(timeout=10)
    assert gate.run("wf", lambda _: 42) == 42


def test_retry_during_cancelled_computation_cleanup_gets_a_new_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gate = SingleflightBoundedGate(max_in_flight=1)
    cancel, draining, release = threading.Event(), threading.Event(), threading.Event()

    def abandon(token: CancelToken) -> int:
        cancel.set()
        assert token.is_set()
        draining.set()
        assert release.wait(10)
        check_cancel(token)
        return 0

    with ThreadPoolExecutor(2) as workers, _observe_join(gate, monkeypatch) as admitted:
        a = workers.submit(gate.run, "wf", abandon, cancel_event=cancel)
        assert draining.wait(10)
        b = workers.submit(gate.run, "wf", lambda _: 42, on_queued=admitted.set)
        try:
            assert admitted.wait(10)
        finally:
            release.set()
        _cancelled(a)
        assert b.result(timeout=10) == 42
    assert gate.active_count == gate.waiter_count == 0
