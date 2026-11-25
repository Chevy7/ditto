"""Observe the provider HTTP interval without recording request contents."""

import re
from collections.abc import Callable
from datetime import UTC, datetime
from time import perf_counter
from uuid import uuid4

import httpx
from ditto_platform.foundation import logger

# 异常原文会进入可导出的留证：URL 的查询串（FRED 把密钥放在查询参数里）与地址里
# 的用户信息一律抹掉，只留路径。
_QUERY_STRING = re.compile(r"\?[^\s'\"<>]*")
_URL_USERINFO = re.compile(r"://[^/\s@]+@")
_FAILURE_DETAIL_LIMIT = 300


def _failure_detail(error: BaseException) -> str:
    detail = _QUERY_STRING.sub("?<redacted>", str(error))
    return _URL_USERINFO.sub("://<redacted>@", detail)[:_FAILURE_DETAIL_LIMIT]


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
    failure: BaseException | None = None
    try:
        response = request()
        status_code = response.status_code
        outcome = "response" if response.is_success else "http_error"
        return response
    except httpx.TimeoutException as error:
        outcome = "timeout"
        failure = error
        raise
    except Exception as error:
        outcome = "request_error"
        failure = error
        raise
    finally:
        cause = (
            {}
            if failure is None
            else {
                "failure_type": type(failure).__name__,
                "failure_detail": _failure_detail(failure),
            }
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
