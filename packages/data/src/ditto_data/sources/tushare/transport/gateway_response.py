"""Tushare HTTP 工具函数."""

import re
from collections.abc import Mapping
from http import HTTPStatus
from typing import NoReturn, cast

import httpx
import polars as pl
from ditto_platform.foundation import failure_detail

from ditto_data.sources.base import (
    SourceAuthenticationError,
    SourceFetchError,
    SourceRateLimitError,
)

# 官方频次超限消息特征（FAQ：抱歉，您每分钟/每天最多访问该接口…次）
_HARD_QUOTA_MARKERS = ("每天最多访问", "daily quota", "ip超限")
_RATE_LIMIT_MSG_MARKERS = (
    *_HARD_QUOTA_MARKERS,
    "每分钟最多访问",
    "请求速度过快",
    "请不要超过10个线程",
)


def is_hard_quota_message(message: str) -> bool:
    """Daily or IP limits cannot recover inside the transport retry budget."""
    folded = message.casefold()
    return any(marker in folded for marker in _HARD_QUOTA_MARKERS)


TUSHARE_GATEWAY_REJECTED = 50101

_PERMISSION_DENIED_MARKERS = (
    "没有接口访问权限",
    "没有权限",
    "权限不足",
    "积分不足",
    "添加此权限",
    "permission denied",
    "source_permission_denied",
    "source_unsupported",
    "不支持该接口",
)


def has_endpoint_denial(message: str) -> bool:
    """Identify explicit per-endpoint denials without treating a code as a reason."""
    folded = message.casefold()
    return any(marker in folded for marker in _PERMISSION_DENIED_MARKERS)


_INVALID_PARAMETERS = ("必填参数", "参数校验失败", "参数错误")
_UNSUPPORTED_ENDPOINT = "请指定正确的接口名"


def invalid_response(message: str) -> SourceFetchError:
    """Report a permanent gateway contract mismatch."""
    return SourceFetchError(
        message=message,
        source="tushare",
        details={"failure_code": "SOURCE_CONTRACT_ERROR", "retryable": False},
    )


def validate_tushare_response(
    response_json: object, *, token: str = "", api_name: str | None = None
) -> dict[str, object]:
    """Classify the gateway response before retaining or interpreting rows."""
    if not isinstance(response_json, dict):
        raise invalid_response("响应 JSON 不是对象")
    envelope = cast(Mapping[str, object], response_json)
    code = envelope.get("code")
    if not isinstance(code, int) or isinstance(code, bool):
        raise invalid_response("响应缺少有效业务码")
    if code != 0:
        _raise_business_error(code, envelope.get("msg"), token)

    data = envelope.get("data")
    if data is None:
        raise invalid_response("响应缺少 data 字段")
    if not isinstance(data, dict):
        raise invalid_response("响应 data 字段类型错误")
    payload = cast(dict[str, object], data)
    fields, rows = payload.get("fields"), payload.get("items")
    if not _valid_rows(fields, rows):
        raise invalid_response("响应行与字段声明不匹配")
    if api_name == "share_float":
        # Polars coerces bools mixed with numbers to 0/1. Reject them on each
        # validated page, before that loses the distinction from genuine zero.
        items = cast(list[list[object]], rows)
        for i, field in enumerate(cast(list[str], fields)):
            if field in {"float_share", "float_ratio"} and any(
                isinstance(row[i], bool) for row in items
            ):
                raise invalid_response(f"share_float.{field} 不接受布尔值")
    return payload


def _valid_rows(fields: object, rows: object) -> bool:
    if not isinstance(fields, list) or not isinstance(rows, list):
        return False
    columns = cast(list[object], fields)
    return (
        all(isinstance(field, str) and field for field in columns)
        and len(set(columns)) == len(columns)
        and all(
            isinstance(row, list) and len(cast(list[object], row)) == len(columns)
            for row in cast(list[object], rows)
        )
    )


_INVALID_CREDENTIAL = re.compile(
    r"(?:invalid|expired|rejected)token|"
    r"token(?:(?:is|was|has|hasbeen)?(?:invalid|notvalid|expired|rejected|revoked)|"
    r"(?:已)?(?:不对|错误|过期|无效|失效|不正确))"
)


def _raise_business_error(code: int, raw_message: object, token: str) -> NoReturn:
    raw = raw_message.strip() if isinstance(raw_message, str) else ""
    # Classify the complete envelope before truncating or masking the public text.
    folded = raw.casefold()
    normalized = "".join(c for c in folded if c.isalnum())
    invalid_credential = (
        code == 40101 or _INVALID_CREDENTIAL.search(normalized) is not None
    )
    quota_exceeded = any(marker in folded for marker in _RATE_LIMIT_MSG_MARKERS)
    invalid_parameters = any(reason in raw for reason in _INVALID_PARAMETERS)
    if invalid_credential or (
        code == 2002 and not (quota_exceeded or invalid_parameters)
    ):
        error = SourceAuthenticationError(
            message=f"Tushare 认证失败或没有权限 (code={code})", source="tushare"
        )
        error.details["code"] = code
        error.details["failure_code"] = (
            "SOURCE_PERMISSION_DENIED"
            if not invalid_credential and has_endpoint_denial(raw)
            else "SOURCE_AUTHENTICATION_ERROR"
        )
        raise error
    # Classify on the intact provider message. Only a public summary can
    # escape via exceptions, including adapters outside the retry loop.
    message = failure_detail(raw.replace(token, "[redacted]") if token else raw)
    if quota_exceeded:
        quota = SourceRateLimitError(message=message, source="tushare")
        quota.details["code"] = code
        quota.details["retryable"] = not is_hard_quota_message(raw)
        raise quota
    if invalid_parameters:
        failure_code = "SOURCE_PARAMETER_ERROR"
    elif code == TUSHARE_GATEWAY_REJECTED and raw.startswith(_UNSUPPORTED_ENDPOINT):
        failure_code = "SOURCE_UNSUPPORTED"
    elif code in (TUSHARE_GATEWAY_REJECTED, HTTPStatus.FORBIDDEN):
        failure_code = (
            "SOURCE_PERMISSION_DENIED"
            if has_endpoint_denial(raw)
            else "SOURCE_CONTRACT_ERROR"
        )
    else:
        failure_code = "FETCH_ERROR"
    raise SourceFetchError(
        message=message or f"Tushare API 返回错误码: {code}",
        source="tushare",
        details={
            "code": code,
            "failure_code": failure_code,
            "retryable": failure_code == "FETCH_ERROR",
        },
    )


def map_http_error(error: Exception, api_name: str) -> NoReturn:
    """Preserve safe transport status and classification for the final attempt."""
    details: dict[str, object] = {"transport_error": type(error).__name__}
    if isinstance(error, httpx.HTTPStatusError):
        status = error.response.status_code
        details["http_status"] = status
        if status in (401, 403):
            auth = SourceAuthenticationError(
                message=f"Tushare API 认证失败 (API: {api_name})", source="tushare"
            )
            auth.details.update(details)
            raise auth from None
        if status == HTTPStatus.TOO_MANY_REQUESTS:
            quota = SourceRateLimitError(
                message=f"Tushare API 限流 (API: {api_name})", source="tushare"
            )
            quota.details.update(details)
            raise quota from None
        failure_code = (
            "SOURCE_TIMEOUT"
            if status in (408, 504)
            else "FETCH_ERROR"
            if status >= HTTPStatus.INTERNAL_SERVER_ERROR
            else "SOURCE_PARAMETER_ERROR"
        )
        message = f"HTTP {status}"
    elif isinstance(error, httpx.TimeoutException):
        failure_code, message = "SOURCE_TIMEOUT", "请求超时"
    elif isinstance(error, httpx.NetworkError | httpx.RemoteProtocolError):
        failure_code, message = "NETWORK_ERROR", "网络错误"
    else:
        failure_code, message = "FETCH_ERROR", "请求失败"
    raise SourceFetchError(
        message=f"Tushare API {message} (API: {api_name})",
        source="tushare",
        details={
            **details,
            "failure_code": failure_code,
            "retryable": failure_code != "SOURCE_PARAMETER_ERROR",
        },
    ) from None


def response_to_dataframe(response_data: dict[str, object]) -> pl.DataFrame:
    """
    将 Tushare API 响应转换为 polars DataFrame。

    Args:
        response_data: API 响应的 data 字段

    Returns:
        polars DataFrame

    """
    fields = cast(list[str], response_data["fields"])
    items = cast(list[list[object]], response_data["items"])

    # items 是按行组织的列表，转换为按列组织的字典
    if not items:
        return pl.DataFrame(schema=fields)

    # 转置为列式字典；strict=False 兼容 JSON 同列混排 int/float
    data = {col: [row[i] for row in items] for i, col in enumerate(fields)}
    return pl.DataFrame(data, strict=False)
