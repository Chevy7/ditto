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
    """Record one transport attempt after source throttling and before parsing."""
    request_id = uuid4().hex
    started = datetime.now(UTC)
    clock = perf_counter()
    context = {"request_id": request_id, "source": source, "endpoint": endpoint}
    logger.info(
        "Provider request started",
        event="provider_request_start",
        started_at=started.isoformat(),
        **context,
    )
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
        logger.info(
            "Provider request ended",
            event="provider_request_end",
            started_at=started.isoformat(),
            ended_at=datetime.now(UTC).isoformat(),
            duration_seconds=perf_counter() - clock,
            status_code=status_code,
            outcome=outcome,
            **context,
            **cause,
        )
