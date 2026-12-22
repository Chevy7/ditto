"""Observe the provider HTTP interval without recording request contents."""

from collections.abc import Callable
from datetime import UTC, datetime
from time import perf_counter
from uuid import uuid4

import httpx
from ditto_platform.foundation import logger
from ditto_platform.foundation.observability.logging import failure_detail


def observe_provider_request(
    source: str, endpoint: str, request: Callable[[], httpx.Response]
) -> httpx.Response:
    """Record one terminal wide event without clobbering inbound request_id."""
    provider_request_id = uuid4().hex
    started = datetime.now(UTC)
    clock = perf_counter()
    context = {
        "provider_request_id": provider_request_id,
        "source": source,
        "endpoint": endpoint,
    }
    status_code = None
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
        cause = (
            {"failure_type": failure_type, "failure_detail": detail}
            if failure_type
            else {}
        )
        log_fn = logger.debug if outcome == "response" else logger.warning
        log_fn(
            "Provider request ended",
            event="provider_request_end",
            started_at=started.isoformat(),
            ended_at=datetime.now(UTC).isoformat(),
            duration_ms=round((perf_counter() - clock) * 1000.0, 2),
            status_code=status_code,
            outcome=outcome,
            **context,
            **cause,
        )
