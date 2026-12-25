"""错误处理中间件."""

from __future__ import annotations

import asyncio
import re
import time
import uuid
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from http import HTTPStatus
from typing import Final

from ditto_application.exceptions import AppError, AppErrorCategory
from ditto_kernel.exceptions import DataError, DittoError, IdentifierError
from ditto_platform.foundation import bind_request_id, logger
from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import JsonValue
from starlette.datastructures import MutableHeaders
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .errors import APIError, RateLimitError
from .models.envelope import ErrorResponse, ValidationFieldError

REQUEST_ID_HEADER: Final = "X-Request-ID"
TRACE_ID_HEADER: Final = "X-Trace-ID"
_UNMATCHED_ROUTE: Final = "unmatched"
_CLIENT_CLOSED_REQUEST_STATUS: Final = 499
_OTHER_HTTP_METHOD: Final = "_OTHER"
_STANDARD_HTTP_METHODS: Final = frozenset(
    {
        "CONNECT",
        "DELETE",
        "GET",
        "HEAD",
        "OPTIONS",
        "PATCH",
        "POST",
        "PUT",
        "TRACE",
    }
)
_CAMEL_BOUNDARY_1 = re.compile(r"(.)([A-Z][a-z]+)")
_CAMEL_BOUNDARY_2 = re.compile(r"([a-z0-9])([A-Z])")
_NON_ALNUM = re.compile(r"[^A-Za-z0-9]+")
_NON_BODY_LOC_ROOTS: Final = frozenset({"query", "path", "header", "cookie"})
_PYDANTIC_CODE_MAP: Final[dict[str, str]] = {
    "missing": "MISSING_FIELD",
    "extra_forbidden": "EXTRA_FIELD_FORBIDDEN",
    "greater_than": "OUT_OF_RANGE",
    "greater_than_equal": "OUT_OF_RANGE",
    "less_than": "OUT_OF_RANGE",
    "less_than_equal": "OUT_OF_RANGE",
    "string_too_short": "STRING_TOO_SHORT",
    "string_too_long": "STRING_TOO_LONG",
    "string_pattern_mismatch": "INVALID_FORMAT",
    "date_from_datetime_parsing": "INVALID_FORMAT",
    "date_parsing": "INVALID_FORMAT",
    "datetime_parsing": "INVALID_FORMAT",
    "decimal_parsing": "INVALID_FORMAT",
    "literal_error": "INVALID_ENUM_VALUE",
    "enum": "INVALID_ENUM_VALUE",
    "int_type": "INVALID_TYPE",
    "float_type": "INVALID_TYPE",
    "string_type": "INVALID_TYPE",
    "bool_type": "INVALID_TYPE",
    "list_type": "INVALID_TYPE",
    "dict_type": "INVALID_TYPE",
    "value_error": "INVALID_VALUE",
}


def _to_screaming_snake(raw: str, *, fallback: str = "INTERNAL_ERROR") -> str:
    """Normalize arbitrary error type/code strings into SCREAMING_SNAKE_CASE."""
    s = _CAMEL_BOUNDARY_1.sub(r"\1_\2", raw.strip())
    s = _CAMEL_BOUNDARY_2.sub(r"\1_\2", s)
    s = _NON_ALNUM.sub("_", s).strip("_").upper()
    if not s or not s[0].isalpha():
        return fallback
    return s


def _escape_json_pointer(segment: str) -> str:
    return segment.replace("~", "~0").replace("/", "~1")


def _format_validation_pointer(loc: tuple[object, ...]) -> str:
    if not loc:
        return "#"
    first = str(loc[0])
    if first == "body":
        rest = loc[1:]
        if not rest:
            return "#"
        return "#/" + "/".join(_escape_json_pointer(str(part)) for part in rest)
    if first in _NON_BODY_LOC_ROOTS:
        return ".".join(str(part) for part in loc)
    return "#/" + "/".join(_escape_json_pointer(str(part)) for part in loc)


def _format_validation_code(raw_type: str) -> str:
    mapped = _PYDANTIC_CODE_MAP.get(raw_type)
    if mapped is not None:
        return mapped
    return _to_screaming_snake(raw_type, fallback="VALIDATION_ERROR")


def _sanitize_json_details(
    raw: Mapping[str, object] | None,
) -> dict[str, JsonValue] | None:
    if not raw:
        return None
    sanitized: dict[str, JsonValue] = {}
    for key, val in raw.items():
        if isinstance(val, (str, int, float, bool)) or val is None:
            sanitized[str(key)] = val
        elif isinstance(val, (list, tuple)):
            sanitized[str(key)] = [
                item
                if isinstance(item, (str, int, float, bool)) or item is None
                else str(item)
                for item in val
            ]
        elif isinstance(val, Mapping):
            sanitized[str(key)] = _sanitize_json_details(val) or {}
        else:
            sanitized[str(key)] = str(val)
    return sanitized or None


def _http_status_error_code(status_code: int) -> str:
    try:
        phrase = HTTPStatus(status_code).name
    except ValueError:
        return f"HTTP_{status_code}_ERROR"
    return _to_screaming_snake(phrase, fallback="HTTP_ERROR")


_APP_CATEGORY_STATUS: Final[dict[AppErrorCategory, int]] = {
    AppErrorCategory.VALIDATION: status.HTTP_422_UNPROCESSABLE_CONTENT,
    AppErrorCategory.NOT_FOUND: status.HTTP_404_NOT_FOUND,
    AppErrorCategory.CONFLICT: status.HTTP_409_CONFLICT,
    AppErrorCategory.FORBIDDEN: status.HTTP_403_FORBIDDEN,
    AppErrorCategory.BAD_REQUEST: status.HTTP_400_BAD_REQUEST,
    AppErrorCategory.UNAVAILABLE: status.HTTP_503_SERVICE_UNAVAILABLE,
    AppErrorCategory.INSUFFICIENT_STORAGE: status.HTTP_507_INSUFFICIENT_STORAGE,
    AppErrorCategory.INTERNAL: status.HTTP_500_INTERNAL_SERVER_ERROR,
}


def configure_exception_handlers(app: FastAPI) -> None:
    """Install the shared runtime and contract error-envelope boundary."""
    app.add_exception_handler(AppError, app_error_handler)
    app.add_exception_handler(DataError, data_error_handler)
    app.add_exception_handler(DittoError, ditto_error_handler)
    app.add_exception_handler(StarletteHTTPException, http_exception_handler)
    app.add_exception_handler(RequestValidationError, validation_exception_handler)
    app.add_exception_handler(Exception, general_exception_handler)


def _request_id(request: Request) -> str:
    """Accept only canonical UUID request IDs; replace every other value."""
    candidate = request.headers.get(REQUEST_ID_HEADER)
    if candidate is not None:
        try:
            parsed = uuid.UUID(candidate)
        except ValueError:
            pass
        else:
            if str(parsed) == candidate:
                return candidate
    return str(uuid.uuid4())


def _route_template(scope: Scope) -> str:
    """Return a router-owned template and never an attacker-controlled raw path."""
    route = scope.get("route")
    path = getattr(route, "path", None)
    return path if isinstance(path, str) and path else _UNMATCHED_ROUTE


def _bounded_http_method(raw_method: str) -> str:
    """Map arbitrary request tokens into one finite aggregation dimension."""
    normalized = raw_method.upper()
    if normalized in _STANDARD_HTTP_METHODS:
        return normalized
    return _OTHER_HTTP_METHOD


def _trace_id(request: Request) -> str | None:
    """Read the request trace identifier without requiring middleware in unit tests."""
    value = getattr(request.state, "trace_id", None)
    return value if isinstance(value, str) and value else None


def _set_correlation_headers(
    message: Message,
    *,
    request_id: str,
    trace_id: str,
) -> None:
    """Attach correlation headers to an ASGI response-start message."""
    headers = MutableHeaders(scope=message)
    headers[REQUEST_ID_HEADER] = request_id
    headers[TRACE_ID_HEADER] = trace_id


_PROBE_ROUTES: Final = frozenset({"/healthz", "/readyz"})


def _record_http_completion(
    *,
    scope: Scope,
    method: str,
    status_code: int,
    outcome: str,
    started_at: float,
    monotonic: Callable[[], float],
) -> None:
    """Emit the single terminal wide-event log for an HTTP request."""
    route = _route_template(scope)
    duration = monotonic() - started_at
    is_quiet_probe = route in _PROBE_ROUTES and status_code == status.HTTP_200_OK
    is_quiet_static = (
        bool(scope.get("ditto_static_web"))
        and status_code < status.HTTP_400_BAD_REQUEST
    )
    if status_code >= status.HTTP_500_INTERNAL_SERVER_ERROR or outcome == "error":
        log_fn = logger.error
    elif status_code >= status.HTTP_400_BAD_REQUEST:
        log_fn = logger.warning
    elif is_quiet_probe or is_quiet_static:
        log_fn = logger.debug
    else:
        log_fn = logger.info
    log_fn(
        "HTTP request completed",
        event="http_request_completed",
        method=method,
        route=route,
        status_code=status_code,
        duration_ms=round(duration * 1000.0, 2),
        outcome=outcome,
    )


class HTTPObservabilityMiddleware:
    """Pure ASGI correlation middleware, including streamed response completion."""

    def __init__(
        self,
        app: ASGIApp,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._app = app
        self._monotonic = monotonic

    async def __call__(
        self,
        scope: Scope,
        receive: Receive,
        send: Send,
    ) -> None:
        """Observe one ASGI request and pass non-HTTP scopes through unchanged."""
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return

        request = Request(scope)
        method = _bounded_http_method(request.method)
        request_id = _request_id(request)
        trace_id = request_id
        request.state.request_id = request_id
        request.state.trace_id = trace_id
        started_at = self._monotonic()
        status_code = status.HTTP_500_INTERNAL_SERVER_ERROR
        response_started = False
        outcome = "error"

        async def send_observed(message: Message) -> None:
            nonlocal response_started, status_code
            if message["type"] == "http.response.start":
                response_started = True
                status_code = message["status"]
                _set_correlation_headers(
                    message,
                    request_id=request_id,
                    trace_id=trace_id,
                )
            await send(message)

        with (
            bind_request_id(request_id),
            logger.contextualize(request_id=request_id, trace_id=trace_id),
        ):
            try:
                await self._app(scope, receive, send_observed)
                outcome = (
                    "success"
                    if status_code < status.HTTP_500_INTERNAL_SERVER_ERROR
                    else "error"
                )
            except asyncio.CancelledError:
                status_code = _CLIENT_CLOSED_REQUEST_STATUS
                outcome = "cancelled"
                raise
            except Exception as error:
                if not response_started:
                    status_code = status.HTTP_500_INTERNAL_SERVER_ERROR
                outcome = "error"
                if response_started:
                    raise
                response = await general_exception_handler(request, error)
                await response(scope, receive, send_observed)
            finally:
                _record_http_completion(
                    scope=scope,
                    method=method,
                    status_code=status_code,
                    outcome=outcome,
                    started_at=started_at,
                    monotonic=self._monotonic,
                )


def create_error_response(
    params: ErrorResponse,
    *,
    headers: Mapping[str, str] | None = None,
) -> JSONResponse:
    """创建标准化的 RFC 9457 兼容错误响应."""
    content = params.model_dump(mode="json", exclude_none=True)
    return JSONResponse(
        status_code=params.status_code,
        content=content,
        headers=dict(headers) if headers else None,
    )


async def api_error_handler(request: Request, exc: Exception) -> JSONResponse:
    """处理 API 层异常（APIError 及其子类）。"""
    if not isinstance(exc, APIError):
        return await general_exception_handler(request, exc)

    request_id = getattr(request.state, "request_id", None)
    trace_id = _trace_id(request)
    normalized_code = _to_screaming_snake(exc.error_code, fallback="API_ERROR")
    is_server_error = exc.status_code >= status.HTTP_500_INTERNAL_SERVER_ERROR
    log_level = logger.error if is_server_error else logger.warning
    log_level(
        "API error occurred",
        error=exc.message,
        error_code=normalized_code,
        status_code=exc.status_code,
        path=request.url.path,
        method=_bounded_http_method(request.method),
        request_id=request_id,
        trace_id=trace_id,
    )

    extra_headers: dict[str, str] | None = None
    if isinstance(exc, RateLimitError):
        extra_headers = {"Retry-After": str(exc.retry_after)}

    return create_error_response(
        ErrorResponse(
            status_code=exc.status_code,
            error=exc.__class__.__name__,
            error_code=normalized_code,
            detail=exc.message,
            details=_sanitize_json_details(exc.details),
            request_id=request_id,
            trace_id=trace_id,
            timestamp=datetime.now(UTC),
        ),
        headers=extra_headers,
    )


def _map_data_error_status(exc: DataError) -> int:
    """将 DataError 子类映射为 HTTP 状态码."""
    if isinstance(exc, IdentifierError):
        return status.HTTP_400_BAD_REQUEST
    return status.HTTP_422_UNPROCESSABLE_CONTENT


async def data_error_handler(request: Request, exc: Exception) -> JSONResponse:
    """处理 Data 域异常（DataError 及其子类），映射为精细 HTTP 响应."""
    if not isinstance(exc, DataError):
        return await ditto_error_handler(request, exc)

    request_id = getattr(request.state, "request_id", None)
    trace_id = _trace_id(request)
    http_status = _map_data_error_status(exc)
    error_code = _to_screaming_snake(exc.__class__.__name__, fallback="DATA_ERROR")
    is_server_error = http_status >= status.HTTP_500_INTERNAL_SERVER_ERROR
    log_level = logger.error if is_server_error else logger.warning
    log_level(
        "Data error occurred",
        error=str(exc),
        error_type=exc.__class__.__name__,
        error_code=error_code,
        path=request.url.path,
        method=_bounded_http_method(request.method),
        request_id=request_id,
        trace_id=trace_id,
    )

    return create_error_response(
        ErrorResponse(
            status_code=http_status,
            error=exc.__class__.__name__,
            error_code=error_code,
            detail=str(exc),
            details=_sanitize_json_details(getattr(exc, "details", None)),
            request_id=request_id,
            trace_id=trace_id,
            timestamp=datetime.now(UTC),
        )
    )


async def app_error_handler(request: Request, exc: Exception) -> JSONResponse:
    """Aggregate application-domain errors via declarative AppErrorCategory."""
    if not isinstance(exc, AppError):
        return await ditto_error_handler(request, exc)

    request_id = getattr(request.state, "request_id", None)
    trace_id = _trace_id(request)
    http_status = _APP_CATEGORY_STATUS[exc.category]
    error_code = _to_screaming_snake(exc.error_code, fallback="DOMAIN_ERROR")
    is_server_error = http_status >= status.HTTP_500_INTERNAL_SERVER_ERROR
    log_level = logger.error if is_server_error else logger.warning
    log_level(
        "Application error occurred",
        event="application_error",
        error=str(exc),
        error_type=exc.__class__.__name__,
        category=str(exc.category),
        error_code=error_code,
        status_code=http_status,
        path=request.url.path,
        method=_bounded_http_method(request.method),
        request_id=request_id,
        trace_id=trace_id,
    )

    payload_details = {
        k: v for k, v in exc.details.items() if k not in {"code", "reason"}
    }
    field_errors = [
        ValidationFieldError(
            pointer=item.pointer,
            code=_to_screaming_snake(
                item.code,
                fallback="VALIDATION_ERROR",
            ),
            detail=item.detail,
        )
        for item in exc.field_errors
    ]

    return create_error_response(
        ErrorResponse(
            status_code=http_status,
            error=exc.__class__.__name__,
            error_code=error_code,
            detail=str(exc),
            details=_sanitize_json_details(payload_details),
            errors=field_errors,
            request_id=request_id,
            trace_id=trace_id,
            timestamp=datetime.now(UTC),
        )
    )


async def ditto_error_handler(request: Request, exc: Exception) -> JSONResponse:
    """处理 DittoError 域异常（非 APIError、非 AppError、非 DataError 的子类）."""
    if isinstance(exc, APIError):
        return await api_error_handler(request, exc)

    if isinstance(exc, AppError):
        return await app_error_handler(request, exc)

    if not isinstance(exc, DittoError):
        return await general_exception_handler(request, exc)

    request_id = getattr(request.state, "request_id", None)
    trace_id = _trace_id(request)
    error_msg = str(exc)
    raw_code = getattr(exc, "error_code", None) or exc.__class__.__name__
    error_code = _to_screaming_snake(str(raw_code), fallback="DOMAIN_ERROR")
    logger.error(
        "Ditto error occurred",
        error=error_msg,
        error_code=error_code,
        path=request.url.path,
        method=_bounded_http_method(request.method),
        request_id=request_id,
        trace_id=trace_id,
    )

    return create_error_response(
        ErrorResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            error=exc.__class__.__name__,
            error_code=error_code,
            detail=error_msg,
            details=_sanitize_json_details(getattr(exc, "details", None)),
            request_id=request_id,
            trace_id=trace_id,
            timestamp=datetime.now(UTC),
        )
    )


async def http_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """处理 HTTP 异常."""
    if not isinstance(exc, StarletteHTTPException):
        return await general_exception_handler(request, exc)

    request_id = getattr(request.state, "request_id", None)
    trace_id = _trace_id(request)
    error_code = _http_status_error_code(exc.status_code)
    logger.warning(
        "HTTP exception occurred",
        status_code=exc.status_code,
        error_code=error_code,
        detail=exc.detail,
        path=request.url.path,
        method=_bounded_http_method(request.method),
        request_id=request_id,
        trace_id=trace_id,
    )

    response = create_error_response(
        ErrorResponse(
            status_code=exc.status_code,
            error="HTTP_ERROR",
            error_code=error_code,
            detail=str(exc.detail),
            request_id=request_id,
            trace_id=trace_id,
            timestamp=datetime.now(UTC),
        ),
        headers=exc.headers,
    )
    return response


async def validation_exception_handler(
    request: Request, exc: Exception
) -> JSONResponse:
    """处理请求验证异常，输出 RFC 9457 / RFC 6901 字段级错误明细."""
    if not isinstance(exc, RequestValidationError):
        return await general_exception_handler(request, exc)

    request_id = getattr(request.state, "request_id", None)
    trace_id = _trace_id(request)

    field_errors: list[ValidationFieldError] = []
    for raw_error in exc.errors():
        loc = tuple(raw_error.get("loc", ()))
        msg = str(raw_error.get("msg", "Invalid value"))
        raw_type = str(raw_error.get("type", "validation_error"))
        field_errors.append(
            ValidationFieldError(
                pointer=_format_validation_pointer(loc),
                code=_format_validation_code(raw_type),
                detail=msg,
            )
        )

    logger.warning(
        "Request validation failed",
        errors=[item.model_dump() for item in field_errors],
        path=request.url.path,
        method=_bounded_http_method(request.method),
        request_id=request_id,
        trace_id=trace_id,
    )

    return create_error_response(
        ErrorResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            error="VALIDATION_ERROR",
            error_code="VALIDATION_ERROR",
            detail="Invalid request parameters",
            errors=field_errors,
            request_id=request_id,
            trace_id=trace_id,
            timestamp=datetime.now(UTC),
        )
    )


async def general_exception_handler(
    request: Request,
    exc: Exception,
) -> JSONResponse:
    """处理通用异常."""
    request_id = getattr(request.state, "request_id", None)
    trace_id = _trace_id(request)

    logger.exception(
        "Unhandled exception occurred",
        error=str(exc),
        error_type=exc.__class__.__name__,
        path=request.url.path,
        method=_bounded_http_method(request.method),
        request_id=request_id,
        trace_id=trace_id,
    )

    return create_error_response(
        ErrorResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            error="INTERNAL_SERVER_ERROR",
            error_code="INTERNAL_SERVER_ERROR",
            detail="An unexpected error occurred",
            request_id=request_id,
            trace_id=trace_id,
            timestamp=datetime.now(UTC),
        )
    )
