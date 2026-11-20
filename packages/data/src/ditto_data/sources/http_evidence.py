"""Observe the provider HTTP interval without recording request contents."""

from collections.abc import Callable
from datetime import UTC, datetime
from time import perf_counter
from uuid import uuid4

import httpx
from ditto_platform.foundation import logger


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
    try:
        response = request()
        status_code = response.status_code
        outcome = "response" if response.is_success else "http_error"
        return response
    except httpx.TimeoutException:
        outcome = "timeout"
        raise
    except Exception:
        outcome = "request_error"
        raise
    finally:
        logger.info(
            "Provider request ended",
            event="provider_request_end",
            started_at=started.isoformat(),
            ended_at=datetime.now(UTC).isoformat(),
            duration_seconds=perf_counter() - clock,
            status_code=status_code,
            outcome=outcome,
            **context,
        )
