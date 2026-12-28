"""Canonical trial dedup fingerprinting and bounded singleflight compute gate."""

from __future__ import annotations

import hashlib
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from datetime import date, timedelta
from typing import Protocol, TypeVar, cast

from ditto_features.panel.panel_builder import AssetClass
from ditto_features.panel.pipeline import PreprocessConfig
from ditto_features.panel.tradable_mask import TradableMaskConfig
from ditto_kernel.query_clock import QueryClock
from ditto_platform.foundation import json_dumps_bytes
from ditto_strategy.specs.models import ScreenerFilterRule
from ditto_strategy.trial_counter import TrialScope

from ditto_application.exceptions import AppCommandError, AppErrorCategory

__all__ = [
    "CancelToken",
    "CandidateFingerprintSpec",
    "SingleflightBoundedGate",
    "SweepSingleflightSpec",
    "WalkForwardFingerprintSpec",
    "canonical_candidate_fingerprint",
    "canonical_sweep_singleflight_key",
    "canonical_walk_forward_fingerprint",
    "check_cancel",
    "effective_dedup_end_date",
    "make_dedup_key",
]

_TResult = TypeVar("_TResult")
_MAX_CONCURRENT_HEAVY_COMPUTE = 4
_MAX_WAITERS_HEAVY_COMPUTE = 8
_CANCEL_POLL_INTERVAL_SECONDS = 0.02


class CancelToken(Protocol):
    """Minimal read-only cancellation signal checked between compute iterations."""

    def is_set(self) -> bool:
        """Return True once cancellation has been requested."""
        ...


def effective_dedup_end_date(end_date: date, clock: QueryClock) -> date:
    """
    Return the effective evaluated window end date under ``clock``.

    - If ``clock.as_of_date > end_date``, the historical window ``[start, end_date]``
      is already complete regardless of ``clock.phase``.
    - Otherwise, ``POST_CLOSE(D)`` evaluates through ``D`` while ``PRE_OPEN(D)``
      strictly excludes day ``D`` close bars (evaluating through ``D - 1``).
    """
    if clock.as_of_date > end_date:
        return end_date
    if clock.phase == "PRE_OPEN":
        return clock.as_of_date - timedelta(days=1)
    return clock.as_of_date


def make_dedup_key(
    *,
    scope: TrialScope,
    strategy_family: str,
    spec_fingerprint: str,
    start_date: date,
    end_date: date,
) -> str:
    """Build deterministic SHA-256 trial dedup key excluding lake generation IDs."""
    payload = {
        "scope": scope,
        "strategy_family": strategy_family.strip(),
        "spec_fingerprint": spec_fingerprint,
        "start_date": start_date.isoformat(),
        "end_date": end_date.isoformat(),
    }
    digest = hashlib.sha256(json_dumps_bytes(payload, sort_keys=True)).hexdigest()
    return f"{scope}:sha256:{digest}"


@dataclass(frozen=True, slots=True)
class CandidateFingerprintSpec:
    """Canonical inputs identifying one candidate strategy evaluation."""

    expression: str
    spec_hash: str | None
    asset_class: AssetClass
    instrument_ids: tuple[int, ...] | None
    mask: TradableMaskConfig
    preprocess: PreprocessConfig
    config_dict: Mapping[str, object]
    min_market_cap: float | None
    max_market_cap: float | None
    filter_rules: Sequence[ScreenerFilterRule]


def canonical_candidate_fingerprint(spec: CandidateFingerprintSpec) -> str:
    """Return canonical content hash for one candidate specification."""
    if spec.spec_hash:
        return spec.spec_hash
    payload = {
        "expression": spec.expression.strip(),
        "asset_class": spec.asset_class,
        "instrument_ids": (
            list(spec.instrument_ids) if spec.instrument_ids is not None else None
        ),
        "mask": asdict(spec.mask),
        "preprocess": asdict(spec.preprocess),
        "min_market_cap": spec.min_market_cap,
        "max_market_cap": spec.max_market_cap,
        "filter_rules": [r.to_canonical_dict() for r in spec.filter_rules],
        "config": dict(spec.config_dict),
    }
    digest = hashlib.sha256(json_dumps_bytes(payload, sort_keys=True)).hexdigest()
    return f"candidate:sha256:{digest}"


@dataclass(frozen=True, slots=True)
class WalkForwardFingerprintSpec:
    """Canonical inputs identifying one Walk-Forward meta-strategy design."""

    spec_hash: str | None
    expression_template: str
    asset_class: AssetClass
    instrument_ids: tuple[int, ...] | None
    mask: TradableMaskConfig
    preprocess: PreprocessConfig
    min_market_cap: float | None
    max_market_cap: float | None
    filter_rules: Sequence[ScreenerFilterRule]
    base_config_dict: Mapping[str, object]
    train_days: int
    test_days: int
    step_days: int | None
    purge_days: int
    embargo_days: int
    expanding: bool
    param_name: str
    param_values: Sequence[float | int | str]


def canonical_walk_forward_fingerprint(spec: WalkForwardFingerprintSpec) -> str:
    """Return canonical content hash for one Walk-Forward meta-strategy design."""
    payload = {
        "spec_hash": spec.spec_hash,
        "expression_template": spec.expression_template.strip(),
        "asset_class": spec.asset_class,
        "instrument_ids": (
            list(spec.instrument_ids) if spec.instrument_ids is not None else None
        ),
        "mask": asdict(spec.mask),
        "preprocess": asdict(spec.preprocess),
        "min_market_cap": spec.min_market_cap,
        "max_market_cap": spec.max_market_cap,
        "filter_rules": [r.to_canonical_dict() for r in spec.filter_rules],
        "base_config": dict(spec.base_config_dict),
        "train_days": int(spec.train_days),
        "test_days": int(spec.test_days),
        "step_days": int(spec.step_days) if spec.step_days is not None else None,
        "purge_days": int(spec.purge_days),
        "embargo_days": int(spec.embargo_days),
        "expanding": bool(spec.expanding),
        "param_name": spec.param_name,
        "param_values": list(spec.param_values),
    }
    digest = hashlib.sha256(json_dumps_bytes(payload, sort_keys=True)).hexdigest()
    return f"walk-forward:sha256:{digest}"


@dataclass(frozen=True, slots=True)
class SweepSingleflightSpec:
    """Complete request identity for 2D parameter sweep singleflight coalescing."""

    strategy_family: str
    expression_template: str
    asset_class: AssetClass
    instrument_ids: tuple[int, ...] | None
    mask: TradableMaskConfig
    preprocess: PreprocessConfig
    min_market_cap: float | None
    max_market_cap: float | None
    filter_rules: Sequence[ScreenerFilterRule]
    base_config_dict: Mapping[str, object]
    param_x_name: str
    param_x_values: Sequence[float | int | str]
    param_y_name: str
    param_y_values: Sequence[float | int | str]
    start_date: date
    end_date: date
    clock: QueryClock
    record_trials: bool


def canonical_sweep_singleflight_key(spec: SweepSingleflightSpec) -> str:
    """Return complete singleflight coalescing key for one 2D sweep request."""
    payload = {
        "family": spec.strategy_family.strip(),
        "template": spec.expression_template.strip(),
        "asset_class": spec.asset_class,
        "instrument_ids": (
            list(spec.instrument_ids) if spec.instrument_ids is not None else None
        ),
        "mask": asdict(spec.mask),
        "preprocess": asdict(spec.preprocess),
        "min_market_cap": spec.min_market_cap,
        "max_market_cap": spec.max_market_cap,
        "filter_rules": [r.to_canonical_dict() for r in spec.filter_rules],
        "base_config": dict(spec.base_config_dict),
        "x": [spec.param_x_name, list(spec.param_x_values)],
        "y": [spec.param_y_name, list(spec.param_y_values)],
        "start_date": spec.start_date.isoformat(),
        "end_date": spec.end_date.isoformat(),
        "clock_as_of_date": spec.clock.as_of_date.isoformat(),
        "clock_phase": spec.clock.phase,
        "record_trials": bool(spec.record_trials),
    }
    digest = hashlib.sha256(json_dumps_bytes(payload, sort_keys=True)).hexdigest()
    return f"sweep:sha256:{digest}"


def check_cancel(cancel_token: CancelToken | None) -> None:
    """Raise ``COMPUTATION_CANCELLED`` when caller cancellation is set."""
    if cancel_token is not None and cancel_token.is_set():
        raise AppCommandError(
            "Backtest computation cancelled by caller",
            category=AppErrorCategory.BAD_REQUEST,
            code="COMPUTATION_CANCELLED",
        )


@dataclass(slots=True)
class _InFlightCall:
    done: threading.Event = field(default_factory=threading.Event)
    value: object = None
    error: BaseException | None = None
    draining: bool = False
    caller_events: list[threading.Event | None] = field(default_factory=list)


class _FlightCancelToken:
    """Aggregate cancel token: set only when every active caller has cancelled."""

    def __init__(self, cond: threading.Condition, flight: _InFlightCall) -> None:
        self._cond = cond
        self._flight = flight

    def is_set(self) -> bool:
        with self._cond:
            events = self._flight.caller_events
            # Once the worker has observed cancellation a new request must
            # wait for cleanup, never rejoin a computation that is stopping.
            if not self._flight.draining:
                self._flight.draining = all(
                    ev is not None and ev.is_set() for ev in events
                )
            return self._flight.draining


class SingleflightBoundedGate:
    """Coalesce identical heavy interactive computations with a bounded queue."""

    def __init__(
        self,
        *,
        max_in_flight: int = _MAX_CONCURRENT_HEAVY_COMPUTE,
        max_waiters: int = _MAX_WAITERS_HEAVY_COMPUTE,
    ) -> None:
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._max_in_flight = max_in_flight
        self._max_waiters = max_waiters
        self._active = 0
        self._waiting = 0
        self._inflight: dict[str, _InFlightCall] = {}

    @property
    def active_count(self) -> int:
        """Current count of in-flight executions."""
        with self._cond:
            return self._active

    @property
    def waiter_count(self) -> int:
        """Current count of queued requests awaiting an execution slot."""
        with self._cond:
            return self._waiting

    def _acquire(
        self,
        key: str,
        *,
        cancel_event: threading.Event | None,
        on_queued: Callable[[], None] | None,
    ) -> tuple[_InFlightCall, bool]:
        queued = False
        with self._cond:
            try:
                while True:
                    check_cancel(cancel_event)
                    existing = self._inflight.get(key)
                    if existing is not None and not existing.draining:
                        existing.caller_events.append(cancel_event)
                        return existing, False
                    if existing is None and self._active < self._max_in_flight:
                        flight = _InFlightCall(caller_events=[cancel_event])
                        self._inflight[key] = flight
                        self._active += 1
                        # Others queued for this same key may now join, even
                        # though this start just consumed the last slot.
                        self._cond.notify_all()
                        return flight, True
                    if not queued:
                        if self._waiting >= self._max_waiters:
                            raise AppCommandError(
                                "Interactive backtest queue is full; retry shortly",
                                category=AppErrorCategory.BAD_REQUEST,
                                code="COMPUTATION_QUEUE_FULL",
                            )
                        self._waiting += 1
                        queued = True
                        if on_queued is not None:
                            on_queued()
                    self._cond.wait(
                        timeout=_CANCEL_POLL_INTERVAL_SECONDS
                        if cancel_event is not None
                        else None
                    )
            finally:
                if queued:
                    self._waiting -= 1

    def _wait_follower(
        self,
        flight: _InFlightCall,
        cancel_event: threading.Event | None,
    ) -> _TResult:
        while not flight.done.wait(
            timeout=(
                _CANCEL_POLL_INTERVAL_SECONDS if cancel_event is not None else None
            )
        ):
            if cancel_event is not None and cancel_event.is_set():
                with self._cond:
                    if cancel_event in flight.caller_events:
                        flight.caller_events.remove(cancel_event)
                check_cancel(cancel_event)
        check_cancel(cancel_event)
        if flight.error is not None:
            raise flight.error
        return cast("_TResult", flight.value)

    def run(
        self,
        key: str,
        fn: Callable[[CancelToken], _TResult],
        *,
        cancel_event: threading.Event | None = None,
        on_queued: Callable[[], None] | None = None,
    ) -> _TResult:
        """Execute ``fn`` once per concurrent ``key`` under bounded concurrency."""
        check_cancel(cancel_event)
        flight, owner = self._acquire(
            key, cancel_event=cancel_event, on_queued=on_queued
        )
        if not owner:
            return self._wait_follower(flight, cancel_event)

        token = _FlightCancelToken(self._cond, flight)
        try:
            result = fn(token)
            flight.value = result
        except BaseException as exc:
            flight.error = exc
            raise
        finally:
            with self._cond:
                self._inflight.pop(key, None)
                self._active -= 1
                flight.done.set()
                self._cond.notify_all()
        # Publish only the computation outcome. This caller's cancellation
        # belongs to this return path, just like a follower's cancellation.
        check_cancel(cancel_event)
        return result
