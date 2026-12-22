"""Observe the provider HTTP interval without recording request contents."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from time import perf_counter
from uuid import uuid4

import httpx
from ditto_platform.foundation import logger
from ditto_platform.foundation.observability.logging import failure_detail

__all__ = ["observe_provider_request", "observe_provider_request_async"]


@dataclass(frozen=True, slots=True)
class _ProviderRequestOutcome:
    provider_request_id: str
    source: str
    endpoint: str
    started: datetime
    clock: float
    status_code: int | None
    outcome: str
    failure_type: str
    detail: str


def _emit_provider_request_end(record: _ProviderRequestOutcome) -> None:
    cause = (
        {"failure_type": record.failure_type, "failure_detail": record.detail}
        if record.failure_type
        else {}
    )
    log_fn = logger.debug if record.outcome == "response" else logger.warning
    log_fn(
        "Provider request ended",
        event="provider_request_end",
        started_at=record.started.isoformat(),
        ended_at=datetime.now(UTC).isoformat(),
        duration_ms=round((perf_counter() - record.clock) * 1000.0, 2),
        status_code=record.status_code,
        outcome=record.outcome,
        provider_request_id=record.provider_request_id,
        source=record.source,
        endpoint=record.endpoint,
        **cause,
    )


def observe_provider_request(
    source: str, endpoint: str, request: Callable[[], httpx.Response]
) -> httpx.Response:
    """Record one terminal wide event without clobbering inbound request_id."""
    provider_request_id = uuid4().hex
    started = datetime.now(UTC)
    clock = perf_counter()
    status_code: int | None = None
    outcome = "interrupted"
    failure_type = ""
    detail = ""
    try:
        response = request()
        status_code = response.status_code
        outcome = "response" if response.is_success else "http_error"
        return response
    except Exception as error:
        outcome = (
            "timeout" if isinstance(error, httpx.TimeoutException) else "request_error"
        )
        failure_type = type(error).__name__
        detail = failure_detail(error)
        raise
    finally:
        _emit_provider_request_end(
            _ProviderRequestOutcome(
                provider_request_id=provider_request_id,
                source=source,
                endpoint=endpoint,
                started=started,
                clock=clock,
                status_code=status_code,
                outcome=outcome,
                failure_type=failure_type,
                detail=detail,
            )
        )


async def observe_provider_request_async(
    source: str, endpoint: str, request: Callable[[], Awaitable[httpx.Response]]
) -> httpx.Response:
    """Async counterpart of ``observe_provider_request`` emitting one wide event."""
    provider_request_id = uuid4().hex
    started = datetime.now(UTC)
    clock = perf_counter()
    status_code: int | None = None
    outcome = "interrupted"
    failure_type = ""
    detail = ""
    try:
        response = await request()
        status_code = response.status_code
        outcome = "response" if response.is_success else "http_error"
        return response
    except Exception as error:
        outcome = (
            "timeout" if isinstance(error, httpx.TimeoutException) else "request_error"
        )
        failure_type = type(error).__name__
        detail = failure_detail(error)
        raise
    finally:
        _emit_provider_request_end(
            _ProviderRequestOutcome(
                provider_request_id=provider_request_id,
                source=source,
                endpoint=endpoint,
                started=started,
                clock=clock,
                status_code=status_code,
                outcome=outcome,
                failure_type=failure_type,
                detail=detail,
            )
        )
