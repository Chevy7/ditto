"""FRED API client with retry and PIT support."""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, cast

import httpx
import polars as pl
from polars import exceptions as pl_exceptions
from tenacity import (
    RetryCallState,
    retry,
    retry_if_exception,
    stop_after_attempt,
    wait_exponential,
)

from ditto_data.sources.base import (
    SourceAuthenticationError,
    SourceConfigurationError,
    SourceFetchError,
    SourceRateLimitError,
)
from ditto_data.sources.http_evidence import observe_provider_request
from ditto_data.sources.throttle import MinIntervalThrottle

FRED_API_BASE_URL = "https://api.stlouisfed.org/fred"
_HTTP_BAD_REQUEST = 400
HTTP_UNAUTHORIZED = 401
_HTTP_TOO_MANY_REQUESTS = 429

# 官方限速 120 req/min（≈2 req/s），超限先收到 429、持续违反可致 key 封禁
# （https://fred.stlouisfed.org/docs/api/fred/errors.html）。全量日更 ≈51
# 序列突发，默认 0.5s 节流把请求压在限速内；429 仍触发时走专用退避
# （10s 起指数，存在 Retry-After 则优先遵从，上限 120s），与瞬态错误的
# 2-10s 通用退避分离（#516）。
_FRED_DEFAULT_MIN_REQUEST_INTERVAL = 0.5
_TRANSIENT_SERVER_ERRORS = frozenset({500, 502, 503, 504})
_RATE_LIMIT_BACKOFF_BASE_SECONDS = 10.0
_RATE_LIMIT_RETRY_AFTER_CAP_SECONDS = 120.0
_FRED_OBSERVATIONS_PAGE_LIMIT = 100_000
_FRED_OBSERVATIONS_MAX_PAGES = 50
_FRED_VINTAGE_DATES_PAGE_LIMIT = 10000
_FRED_VINTAGE_DATES_MAX_PAGES = 20

_REDACTED_QUERY_VALUE = "%3Credacted%3E"
_SENSITIVE_QUERY_PARAMETER = re.compile(r"(?i)([?&]api_key=)[^&\s\"']+")


class _FREDHTTPLogFilter(logging.Filter):
    """Remove FRED credentials from HTTPX's rendered request URL."""

    def filter(self, record: logging.LogRecord) -> bool:
        """Redact query credentials before any logger handler sees the record."""
        if isinstance(record.args, tuple):
            record.args = tuple(_redact_log_argument(value) for value in record.args)
        elif isinstance(record.args, Mapping):
            record.args = {
                key: _redact_log_argument(value) for key, value in record.args.items()
            }
        return True


def _redact_log_argument(value: object) -> object:
    rendered = str(value)
    if not _SENSITIVE_QUERY_PARAMETER.search(rendered):
        return value
    return _SENSITIVE_QUERY_PARAMETER.sub(
        rf"\1{_REDACTED_QUERY_VALUE}",
        rendered,
    )


def _install_http_log_filter() -> None:
    httpx_logger = logging.getLogger("httpx")
    if not any(isinstance(value, _FREDHTTPLogFilter) for value in httpx_logger.filters):
        httpx_logger.addFilter(_FREDHTTPLogFilter())


def _extract_fred_error_message(response: httpx.Response) -> str | None:
    try:
        payload: object = response.json()
    except ValueError:
        return None
    if isinstance(payload, dict):
        msg = payload.get("error_message")
        if isinstance(msg, str) and msg.strip():
            return msg.strip()
    return None


def _error_details(
    series_id: str, exc: BaseException, *, error_message: str | None = None
) -> dict[str, Any]:
    details: dict[str, Any] = {
        "dataset": series_id,
        "original_error": str(_redact_log_argument(str(exc))),
    }
    if error_message is not None:
        details["error_message"] = error_message
    return details


def _is_vintage_limit_error(status: int, error_message: str | None) -> bool:
    return (
        status == _HTTP_BAD_REQUEST
        and error_message is not None
        and "maximum number of vintage dates" in error_message.lower()
    )


class _PermanentFetchError(SourceFetchError):
    """确定性失败（非限流 4xx、200 但响应体非法）——重试无意义，立即抛出."""


class FredVintageLimitExceededError(_PermanentFetchError):
    """FRED 400 error when >2000 vintage dates span the real-time period."""


def _is_retryable(exc: BaseException) -> bool:
    return isinstance(exc, SourceFetchError | SourceRateLimitError) and not isinstance(
        exc, _PermanentFetchError
    )


_TRANSIENT_WAIT = wait_exponential(multiplier=1, min=2, max=10)


@dataclass(frozen=True, slots=True)
class _ObservationQuery:
    """Internal parameter bundle for paginated FRED observation queries."""

    series_id: str
    observation_start: str
    observation_end: str
    realtime_start: str | None = None
    realtime_end: str | None = None
    output_type: int | None = None


def _decode_observations_page(
    response: httpx.Response,
    series_id: str,
    *,
    expected_offset: int,
) -> tuple[list[dict[str, Any]], int | None]:
    """Decode one `/series/observations` page and validate offset/count metadata."""
    body: object
    try:
        body = response.json()
    except ValueError as e:
        # 200 但非 JSON（网关/防护页等）：确定性失败，不重试不裸抛（#516）
        raise _PermanentFetchError(
            message="FRED API returned 200 with a non-JSON body",
            source="fred",
            details={"dataset": series_id, "original_error": str(e)},
        ) from e
    observations = (
        cast("dict[str, Any]", body).get("observations")
        if isinstance(body, dict)
        else None
    )
    if not isinstance(observations, list):
        raise _PermanentFetchError(
            message="FRED API response body is not an observations document",
            source="fred",
            details={"dataset": series_id},
        )
    malformed = [
        type(element).__name__
        for element in cast("list[object]", observations)
        if not isinstance(element, dict)
    ]
    if malformed:
        # 标量/混合元素（如 [1,2,3]）会让下游 polars 构造裸抛（#516 评审）
        raise _PermanentFetchError(
            message=(
                f"FRED API observations contain non-object elements: {malformed[:5]}"
            ),
            source="fred",
            details={"dataset": series_id},
        )
    typed_observations = cast("list[dict[str, Any]]", observations)
    document = cast("dict[str, Any]", body)
    response_offset = document.get("offset", expected_offset)
    if type(response_offset) is not int or response_offset != expected_offset:
        raise _PermanentFetchError(
            message=(
                "FRED API observations are incomplete; unexpected response offset"
            ),
            source="fred",
            details={
                "dataset": series_id,
                "expected_offset": expected_offset,
                "offset": response_offset,
                "rows": len(typed_observations),
            },
        )
    declared_count: int | None = None
    if "count" in document:
        raw_count = document["count"]
        if type(raw_count) is not int or raw_count < 0:
            raise _PermanentFetchError(
                message="FRED API observations are incomplete; invalid count",
                source="fred",
                details={
                    "dataset": series_id,
                    "count": raw_count,
                    "rows": len(typed_observations),
                    "offset": response_offset,
                },
            )
        declared_count = raw_count
    return typed_observations, declared_count


def _rate_limit_aware_wait(retry_state: RetryCallState) -> float:
    """429 专用退避（优先 Retry-After）；其余可重试错误沿用指数退避 2-10s."""
    outcome = retry_state.outcome
    error = outcome.exception() if outcome is not None else None
    if isinstance(error, SourceRateLimitError):
        retry_after = error.details.get("retry_after_seconds")
        if (
            isinstance(retry_after, int | float)
            and 0 < retry_after <= _RATE_LIMIT_RETRY_AFTER_CAP_SECONDS
        ):
            return float(retry_after)
        return _RATE_LIMIT_BACKOFF_BASE_SECONDS * 2 ** max(
            0, retry_state.attempt_number - 1
        )
    return _TRANSIENT_WAIT(retry_state)


def _decode_vintage_dates_page(
    response: httpx.Response, series_id: str
) -> tuple[list[str], int | None]:
    try:
        body: object = response.json()
    except ValueError as e:
        raise _PermanentFetchError(
            message="FRED API vintagedates returned 200 with a non-JSON body",
            source="fred",
            details=_error_details(series_id, e),
        ) from e

    raw_dates = (
        cast("dict[str, Any]", body).get("vintage_dates")
        if isinstance(body, dict)
        else None
    )
    if not isinstance(raw_dates, list):
        raise _PermanentFetchError(
            message="FRED API response body is not a vintagedates document",
            source="fred",
            details={"dataset": series_id},
        )
    raw_count = (
        cast("dict[str, Any]", body).get("count") if isinstance(body, dict) else None
    )
    declared_count = (
        raw_count
        if isinstance(raw_count, int) and not isinstance(raw_count, bool)
        else None
    )
    cleaned = [d.strip() for d in raw_dates if isinstance(d, str) and d.strip()]
    return cleaned, declared_count


class FredClient:
    """
    FRED API client.

    Features:
    - API key authentication from parameter or environment variable
    - Client-side throttling to the official 2 req/s limit (#516)
    - Retry with exponential backoff (Tenacity); 429 gets dedicated
      longer backoff honoring Retry-After, deterministic 4xx fails fast
    - PIT (Point-in-Time) query support via realtime_start/realtime_end
    - Returns polars DataFrame

    Attributes:
        _api_key: FRED API key.
        _client: HTTPX client instance.
        _throttle: 请求起点间隔节流器（官方 2 req/s，0 禁用）.

    """

    def __init__(
        self,
        api_key: str | None = None,
        *,
        min_request_interval: float | None = None,
    ) -> None:
        """
        Initialize FRED client.

        Args:
            api_key: FRED API Key（由 DataSourceSettings.fred_api_key 注入）.
            min_request_interval: 相邻请求起点最小间隔（秒）；None 取模块
                默认 0.5（官方 2 req/s），0 显式禁用（测试用）.

        Raises:
            SourceConfigurationError: If API key not configured.

        """
        # 唯一配置入口（#433）：DITTO_CONFIG_ROOT 配置经 backend config loader
        # 汇入 DataSourceSettings 注入；数据层不读环境变量，避免第二入口。
        self._api_key = api_key
        if not self._api_key:
            raise SourceConfigurationError(
                message=(
                    "FRED API Key not configured. "
                    "Set FRED_API_KEY in the DITTO_CONFIG_ROOT data_source "
                    "config (or keyring); it is injected via "
                    "DataSourceSettings.fred_api_key."
                ),
                env_var="FRED_API_KEY",
            )
        self._throttle = MinIntervalThrottle(
            _FRED_DEFAULT_MIN_REQUEST_INTERVAL
            if min_request_interval is None
            else min_request_interval
        )

        _install_http_log_filter()
        self._client = httpx.Client(
            base_url=FRED_API_BASE_URL,
            timeout=30.0,
        )

    @staticmethod
    def _rate_limit_error(http_error: httpx.HTTPStatusError) -> SourceRateLimitError:
        """429 → SourceRateLimitError，携带 Retry-After（存在且为秒数时）."""
        error = SourceRateLimitError(
            message="FRED API rate limit exceeded (429)",
            source="fred",
            limit=2,
            window=1,
        )
        retry_after = http_error.response.headers.get("Retry-After", "")
        if retry_after.isdigit():
            error.details["retry_after_seconds"] = int(retry_after)
        return error

    def close(self) -> None:
        """Close HTTP client and release resources."""
        if hasattr(self, "_client"):
            self._client.close()

    def __enter__(self) -> FredClient:
        """Context manager entry."""
        return self

    def __exit__(self, *args: object) -> None:
        """Context manager exit."""
        self.close()

    def _build_observation_params(
        self,
        query: _ObservationQuery,
        *,
        offset: int = 0,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {
            "series_id": query.series_id,
            "api_key": self._api_key,
            "observation_start": query.observation_start,
            "observation_end": query.observation_end,
            "file_type": "json",
            "limit": _FRED_OBSERVATIONS_PAGE_LIMIT,
        }
        if offset > 0:
            params["offset"] = offset
        if query.realtime_start:
            params["realtime_start"] = query.realtime_start
        if query.realtime_end:
            params["realtime_end"] = query.realtime_end
        if query.output_type is not None:
            params["output_type"] = str(query.output_type)
        return params

    @retry(
        stop=stop_after_attempt(3),
        wait=_rate_limit_aware_wait,
        retry=retry_if_exception(_is_retryable),
    )
    def _fetch_observations_page(
        self,
        query: _ObservationQuery,
        *,
        offset: int,
    ) -> tuple[list[dict[str, Any]], int | None]:
        params = self._build_observation_params(query, offset=offset)
        series_id = query.series_id

        try:
            self._throttle.wait()
            response = observe_provider_request(
                "fred",
                "series/observations",
                lambda: self._client.get("/series/observations", params=params),
            )
            response.raise_for_status()
        except httpx.HTTPStatusError as e:
            status = e.response.status_code
            if status == HTTP_UNAUTHORIZED:
                raise SourceAuthenticationError(
                    message="FRED API authentication failed. Check your API key.",
                    source="fred",
                ) from e
            if status == _HTTP_TOO_MANY_REQUESTS:
                raise self._rate_limit_error(e) from e
            if status not in _TRANSIENT_SERVER_ERRORS:
                err_msg = _extract_fred_error_message(e.response)
                details = _error_details(series_id, e, error_message=err_msg)
                if _is_vintage_limit_error(status, err_msg):
                    raise FredVintageLimitExceededError(
                        message=f"FRED API vintage date limit exceeded: {err_msg}",
                        source="fred",
                        details=details,
                    ) from e
                # 400/404 等确定性 4xx：重试不会改变结果（#508 调研缺陷）
                raise _PermanentFetchError(
                    message=f"FRED API request failed: {status}",
                    source="fred",
                    details=details,
                ) from e
            raise SourceFetchError(
                message=f"FRED API request failed: {status}",
                source="fred",
                details=_error_details(series_id, e),
            ) from e
        except httpx.RequestError as e:
            raise SourceFetchError(
                message="FRED API network error",
                source="fred",
                details=_error_details(series_id, e),
            ) from e

        return _decode_observations_page(response, series_id, expected_offset=offset)

    def get_series_observations(
        self,
        series_id: str,
        observation_start: str,
        observation_end: str,
        *,
        realtime_start: str | None = None,
        realtime_end: str | None = None,
        output_type: int | None = None,
    ) -> pl.DataFrame:
        """
        Fetch series observations from FRED API (paginating past the 100k row cap).

        Args:
            series_id: FRED series ID (e.g., "UNRATE", "GDP").
            observation_start: Start date (YYYY-MM-DD).
            observation_end: End date (YYYY-MM-DD).
            realtime_start: PIT parameter - only return data known by this date.
            realtime_end: PIT parameter - only return data known by this date.
            output_type: Optional FRED ``output_type`` (1=all vintages by real-time
                period, 2=by vintage dates, 4=initial release only).

        Returns:
            DataFrame with columns: date, value, realtime_start, realtime_end

        Raises:
            SourceAuthenticationError: If API key is invalid.
            SourceFetchError: If request fails after retries.

        """
        query = _ObservationQuery(
            series_id=series_id,
            observation_start=observation_start,
            observation_end=observation_end,
            realtime_start=realtime_start,
            realtime_end=realtime_end,
            output_type=output_type,
        )
        observations: list[dict[str, Any]] = []
        offset = 0
        declared_count: int | None = None
        for _ in range(_FRED_OBSERVATIONS_MAX_PAGES):
            page, page_count = self._fetch_observations_page(query, offset=offset)
            if page_count is not None:
                if declared_count is None:
                    declared_count = page_count
                elif page_count != declared_count:
                    raise _PermanentFetchError(
                        message=(
                            "FRED API observations count changed during pagination; "
                            "narrow the requested window"
                        ),
                        source="fred",
                        details={
                            "dataset": series_id,
                            "expected_count": declared_count,
                            "count": page_count,
                            "offset": offset,
                        },
                    )
            if not page:
                break
            observations.extend(page)
            if declared_count is None or len(observations) >= declared_count:
                break
            offset += len(page)
        else:
            raise _PermanentFetchError(
                message=(
                    "FRED API observations exceeded maximum pagination pages; "
                    "narrow the requested window"
                ),
                source="fred",
                details={
                    "dataset": series_id,
                    "count": declared_count,
                    "rows": len(observations),
                },
            )

        if declared_count is not None and len(observations) != declared_count:
            raise _PermanentFetchError(
                message=(
                    "FRED API observations are incomplete; narrow the requested window"
                ),
                source="fred",
                details={
                    "dataset": series_id,
                    "count": declared_count,
                    "rows": len(observations),
                    "offset": offset,
                },
            )

        if not observations:
            return pl.DataFrame(
                schema={
                    "date": pl.Date,
                    "value": pl.Float64,
                    "realtime_start": pl.Date,
                    "realtime_end": pl.Date,
                }
            )

        try:
            df = pl.DataFrame(observations, infer_schema_length=None)
            return df.with_columns(
                pl.col("date").str.to_date(strict=False),
                pl.col("value").cast(pl.Float64, strict=False),
                pl.col("realtime_start").str.to_date(strict=False),
                pl.col("realtime_end").str.to_date(strict=False),
            ).select("date", "value", "realtime_start", "realtime_end")
        except (pl_exceptions.PolarsError, TypeError, KeyError) as e:
            # 缺键/异构行等形态违约：包装为确定性失败，不留 polars 裸抛（#516）
            raise _PermanentFetchError(
                message="FRED API observations have a malformed element shape",
                source="fred",
                details={"dataset": series_id, "original_error": str(e)},
            ) from e

    @retry(
        stop=stop_after_attempt(3),
        wait=_rate_limit_aware_wait,
        retry=retry_if_exception(_is_retryable),
    )
    def _fetch_vintage_dates_page(
        self,
        series_id: str,
        *,
        realtime_start: str | None,
        realtime_end: str | None,
        offset: int,
    ) -> tuple[list[str], int | None]:
        params: dict[str, Any] = {
            "series_id": series_id,
            "api_key": self._api_key,
            "file_type": "json",
            "limit": _FRED_VINTAGE_DATES_PAGE_LIMIT,
        }
        if offset > 0:
            params["offset"] = offset
        if realtime_start:
            params["realtime_start"] = realtime_start
        if realtime_end:
            params["realtime_end"] = realtime_end

        try:
            self._throttle.wait()
            response = observe_provider_request(
                "fred",
                "series/vintagedates",
                lambda: self._client.get("/series/vintagedates", params=params),
            )
            response.raise_for_status()
        except httpx.HTTPStatusError as e:
            status = e.response.status_code
            if status == HTTP_UNAUTHORIZED:
                raise SourceAuthenticationError(
                    message="FRED API authentication failed. Check your API key.",
                    source="fred",
                ) from e
            if status == _HTTP_TOO_MANY_REQUESTS:
                raise self._rate_limit_error(e) from e
            if status not in _TRANSIENT_SERVER_ERRORS:
                raise _PermanentFetchError(
                    message=f"FRED API vintage dates request failed: {status}",
                    source="fred",
                    details=_error_details(series_id, e),
                ) from e
            raise SourceFetchError(
                message=f"FRED API vintage dates request failed: {status}",
                source="fred",
                details=_error_details(series_id, e),
            ) from e
        except httpx.RequestError as e:
            raise SourceFetchError(
                message="FRED API network error",
                source="fred",
                details=_error_details(series_id, e),
            ) from e

        return _decode_vintage_dates_page(response, series_id)

    def get_series_vintage_dates(
        self,
        series_id: str,
        *,
        realtime_start: str | None = None,
        realtime_end: str | None = None,
    ) -> list[str]:
        """Fetch all ALFRED release vintage dates (paginating past FRED's 10k cap)."""
        collected: list[str] = []
        offset = 0
        for _ in range(_FRED_VINTAGE_DATES_MAX_PAGES):
            page, declared_count = self._fetch_vintage_dates_page(
                series_id,
                realtime_start=realtime_start,
                realtime_end=realtime_end,
                offset=offset,
            )
            if not page:
                break
            collected.extend(page)
            if declared_count is None or len(collected) >= declared_count:
                break
            offset += len(page)
        else:
            raise _PermanentFetchError(
                message="FRED API vintagedates exceeded maximum pagination pages",
                source="fred",
                details={"dataset": series_id, "collected": len(collected)},
            )
        return collected
