"""Observe the provider HTTP interval without recording request contents."""

import re
from collections.abc import Callable
from datetime import UTC, datetime
from time import perf_counter
from uuid import uuid4

import httpx
from ditto_platform.foundation import logger

# 异常原文会进入可导出的留证。httpx 的异常文本只可能经 URL 带出密钥（FRED 把密钥放在
# 查询参数里，带口令的代理地址带用户信息），所以只抹这两样、留下路径。
_QUERY_STRING = re.compile(r"\?[^\s'\"<>]+")
_URL_USERINFO = re.compile(r"//[^/\s@]+@")
# 孤立的代理项会让 orjson 拒绝整条事件。
_LONE_SURROGATE = re.compile(r"[\ud800-\udfff]")
_FAILURE_DETAIL_LIMIT = 300


def _failure_detail(error: BaseException) -> str:
    detail = _LONE_SURROGATE.sub("\ufffd", str(error))
    detail = _QUERY_STRING.sub("?<redacted>", detail)
    detail = _URL_USERINFO.sub("//<redacted>@", detail)
    return detail[:_FAILURE_DETAIL_LIMIT]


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
    failure_detail = ""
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
        failure_detail = _failure_detail(error)
        raise
    finally:
        cause = (
            {"failure_type": failure_type, "failure_detail": failure_detail}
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
