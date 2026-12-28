"""HTTP 工具函数单元测试."""

import httpx
import polars as pl
import pytest
from ditto_data.errors.network import (
    SourceAuthenticationError,
    SourceFetchError,
    SourceRateLimitError,
)
from ditto_data.sources.tushare.client import _should_retry_tushare_error
from ditto_data.sources.tushare.proxy_probe import is_permission_denied_error
from ditto_data.sources.tushare.transport.gateway_response import (
    map_http_error,
    response_to_dataframe,
    validate_tushare_response,
)
from polars.testing import assert_frame_equal


class TestValidateTushareResponse:
    """测试 validate_tushare_response 函数."""

    def test_success_response_returns_data(self):
        """成功响应返回 data 字段."""
        # Arrange
        response_json: dict[str, object] = {
            "code": 0,
            "msg": None,
            "data": {
                "fields": ["cal_date", "is_open"],
                "items": [["20240101", 0], ["20240102", 1]],
            },
        }

        # Act
        result = validate_tushare_response(response_json)

        # Assert
        assert result == {
            "fields": ["cal_date", "is_open"],
            "items": [["20240101", 0], ["20240102", 1]],
        }

    def test_auth_error_raises_authentication_error(self):
        """code 2002 抛出 SourceAuthenticationError."""
        # Arrange
        response_json: dict[str, object] = {
            "code": 2002,
            "msg": "token不对, 您传过来的是sensitive-token请确认",
        }

        # Act & Assert
        with pytest.raises(SourceAuthenticationError) as exc_info:
            validate_tushare_response(response_json)

        assert "没有权限" in str(exc_info.value)
        assert "code=2002" in str(exc_info.value)
        assert "sensitive-token" not in str(exc_info.value)

    def test_business_error_raises_fetch_error(self):
        """其他非零 code 抛出 SourceFetchError."""
        # Arrange
        response_json: dict[str, object] = {
            "code": 1001,
            "msg": "参数错误",
        }

        # Act & Assert
        with pytest.raises(SourceFetchError) as exc_info:
            validate_tushare_response(response_json)

        assert "参数错误" in str(exc_info.value)

    def test_proxy_code_403_raises_non_retryable_permission_denied(self):
        """代理网关在 HTTP 200 中返回 code=403 须判为不可重试权限拒绝."""
        response_json: dict[str, object] = {
            "code": 403,
            "msg": "请联系管理员添加此权限",
        }

        with pytest.raises(SourceFetchError) as exc_info:
            validate_tushare_response(response_json)

        assert exc_info.value.details["code"] == 403
        assert exc_info.value.details["failure_code"] == "SOURCE_PERMISSION_DENIED"
        assert exc_info.value.details["retryable"] is False
        assert _should_retry_tushare_error(exc_info.value) is False
        assert is_permission_denied_error(exc_info.value) is True

    def test_missing_data_raises_fetch_error(self):
        """缺少 data 字段抛出 SourceFetchError."""
        # Arrange
        response_json: dict[str, object] = {
            "code": 0,
            "msg": None,
        }

        # Act & Assert
        with pytest.raises(SourceFetchError) as exc_info:
            validate_tushare_response(response_json)

        assert "缺少 data 字段" in str(exc_info.value)

    def test_invalid_data_type_raises_fetch_error(self):
        """data 字段类型错误抛出 SourceFetchError."""
        # Arrange
        response_json: dict[str, object] = {
            "code": 0,
            "msg": None,
            "data": "not_a_dict",  # [REVIEW] dict
        }

        # Act & Assert
        with pytest.raises(SourceFetchError) as exc_info:
            validate_tushare_response(response_json)

        assert "类型错误" in str(exc_info.value)


class TestMapHttpError:
    """测试 map_http_error 函数."""

    def test_401_raises_authentication_error(self):
        """401 映射到认证错误."""
        # Arrange
        request = httpx.Request("POST", "http://api.tushare.pro")
        response = httpx.Response(401, request=request)
        error = httpx.HTTPStatusError(
            "Unauthorized", request=request, response=response
        )

        # Act & Assert
        with pytest.raises(SourceAuthenticationError) as exc_info:
            map_http_error(error, "trade_cal")

        assert exc_info.value.details.get("source") == "tushare"

    def test_403_raises_authentication_error(self):
        """403 映射到认证错误."""
        # Arrange
        request = httpx.Request("POST", "http://api.tushare.pro")
        response = httpx.Response(403, request=request)
        error = httpx.HTTPStatusError("Forbidden", request=request, response=response)

        # Act & Assert
        with pytest.raises(SourceAuthenticationError) as exc_info:
            map_http_error(error, "daily")

        assert exc_info.value.details.get("source") == "tushare"

    def test_429_raises_rate_limit_error(self):
        """429 映射到限流错误."""
        # Arrange
        request = httpx.Request("POST", "http://api.tushare.pro")
        response = httpx.Response(429, request=request)
        error = httpx.HTTPStatusError(
            "Too Many Requests", request=request, response=response
        )

        # Act & Assert
        with pytest.raises(SourceRateLimitError) as exc_info:
            map_http_error(error, "stock_basic")

        assert exc_info.value.details.get("source") == "tushare"

    def test_5xx_raises_fetch_error_with_retry(self):
        """5xx 映射到抓取错误并支持重试."""
        # Arrange
        request = httpx.Request("POST", "http://api.tushare.pro")
        response = httpx.Response(500, request=request)
        error = httpx.HTTPStatusError(
            "Internal Server Error", request=request, response=response
        )

        # Act & Assert
        with pytest.raises(SourceFetchError) as exc_info:
            map_http_error(error, "adj_factor")

        assert exc_info.value.details.get("source") == "tushare"
        assert exc_info.value.details["transport_error"] == "HTTPStatusError"

    @pytest.mark.parametrize(
        "error_type", [httpx.NetworkError, httpx.RemoteProtocolError]
    )
    def test_network_error_raises_fetch_error(self, error_type):
        """网络错误映射到抓取错误."""
        # Arrange
        error = error_type("Connection failed")

        # Act & Assert
        with pytest.raises(SourceFetchError) as exc_info:
            map_http_error(error, "fund_adj")

        assert exc_info.value.details.get("source") == "tushare"
        assert exc_info.value.details["transport_error"] == error_type.__name__

    def test_timeout_raises_fetch_error(self):
        """超时映射到抓取错误."""
        # Arrange
        error = httpx.TimeoutException("Request timeout")

        # Act & Assert
        with pytest.raises(SourceFetchError) as exc_info:
            map_http_error(error, "trade_cal")

        assert exc_info.value.details.get("source") == "tushare"
        assert exc_info.value.details["transport_error"] == "TimeoutException"

    def test_unknown_error_raises_fetch_error(self):
        """未知错误映射到抓取错误."""
        # Arrange
        error = Exception("Unknown error")

        # Act & Assert
        with pytest.raises(SourceFetchError) as exc_info:
            map_http_error(error, "daily")

        assert exc_info.value.details.get("source") == "tushare"
        assert exc_info.value.details["transport_error"] == "Exception"


class TestResponseToDataFrame:
    """测试 response_to_dataframe 函数."""

    def test_converts_response_to_dataframe(self):
        """正常响应转换成功."""
        # Arrange
        response_data: dict[str, object] = {
            "fields": ["cal_date", "is_open"],
            "items": [["20240101", 0], ["20240102", 1]],
        }

        # Act
        result = response_to_dataframe(response_data)

        # Assert
        expected = pl.DataFrame(
            {
                "cal_date": ["20240101", "20240102"],
                "is_open": [0, 1],
            }
        )
        assert_frame_equal(result, expected)

    def test_empty_response_returns_empty_dataframe(self):
        """空响应返回空 DataFrame."""
        # Arrange
        response_data: dict[str, object] = {
            "fields": ["cal_date", "is_open"],
            "items": [],
        }

        # Act
        result = response_to_dataframe(response_data)

        # Assert
        # [REVIEW] Polars 会推断为 Null 类型,这是正常行为
        assert result.height == 0
        assert result.columns == ["cal_date", "is_open"]

    def test_preserve_column_names(self):
        """字段名正确映射."""
        # Arrange
        response_data: dict[str, object] = {
            "fields": ["ts_code", "trade_date", "close"],
            "items": [["000001.SZ", "20240102", 10.5]],
        }

        # Act
        result = response_to_dataframe(response_data)

        # Assert
        assert result.columns == ["ts_code", "trade_date", "close"]
        assert result.height == 1

    def test_mixed_int_and_float_column_past_100_rows(self):
        """同列前 120 行为 int、后续为 float 时不触发 Polars strict TypeError."""
        response_data: dict[str, object] = {
            "fields": ["ts_code", "amount"],
            "items": [[f"00000{i}.SZ", 0] for i in range(120)]
            + [["600519.SH", 1.1891e8]],
        }

        result = response_to_dataframe(response_data)

        assert result.height == 121
        assert result.schema["amount"] == pl.Float64
        assert result["amount"][-1] == pytest.approx(1.1891e8)


@pytest.mark.parametrize("code", [403, 50101])
@pytest.mark.parametrize(
    ("message", "failure", "is_permission"),
    [
        ("参数错误", "SOURCE_PARAMETER_ERROR", False),
        ("参数错误: HTTP 403 权限不足", "SOURCE_PARAMETER_ERROR", False),
        ("没有接口访问权限", "SOURCE_PERMISSION_DENIED", True),
        ("请联系管理员添加此权限", "SOURCE_PERMISSION_DENIED", True),
        ("接口权限不足", "SOURCE_PERMISSION_DENIED", True),
        ("未分类的错误", "SOURCE_CONTRACT_ERROR", False),
        ("Forbidden", "SOURCE_CONTRACT_ERROR", False),
        ("Forbidden: upstream", "SOURCE_CONTRACT_ERROR", False),
    ],
)
def test_gateway_business_classification_survives_decoding(
    code: int, message: str, failure: str, is_permission: bool
) -> None:
    with pytest.raises(SourceFetchError) as error:
        validate_tushare_response({"code": code, "msg": message, "data": None})
    assert error.value.details["failure_code"] == failure
    assert is_permission_denied_error(error.value) is is_permission
    assert _should_retry_tushare_error(error.value) is (failure == "FETCH_ERROR")


@pytest.mark.parametrize(
    "failure",
    [
        "SOURCE_PARAMETER_ERROR",
        "SOURCE_CONTRACT_ERROR",
        "SOURCE_TIMEOUT",
        "NETWORK_ERROR",
        "FETCH_ERROR",
        "UNKNOWN",
    ],
)
def test_structured_failure_has_priority_over_numbers_and_permission_words(
    failure: str,
) -> None:
    parsed = SourceFetchError(
        "HTTP 403 没有权限",
        source="tushare",
        details={"code": 403, "failure_code": failure},
    )
    assert not is_permission_denied_error(parsed)


@pytest.mark.parametrize(
    ("code", "message"),
    [
        (2002, "token不对"),
        (2002, "token invalid"),
        (403, "Forbidden: invalid token"),
        (403, "Forbidden: token is invalid"),
        (50101, "Forbidden: token has expired"),
        (50101, "Permission denied. Your TOKEN is not valid."),
        (2002, "没有权限: token 已失效"),
        (50101, "Forbidden: expired token"),
        (40101, "权限不足"),
        (403, "您的 Token 已过期"),
    ],
)
def test_explicit_auth_is_not_a_dataset_permission(code: int, message: str) -> None:
    with pytest.raises(SourceAuthenticationError) as error:
        validate_tushare_response(
            {"code": code, "msg": message + " private-value", "data": None}
        )
    assert not is_permission_denied_error(error.value)
    assert not _should_retry_tushare_error(error.value)
    assert "private-value" not in str(error.value)
    assert "private-value" not in str(error.value.details)


@pytest.mark.parametrize("code", [2002, 403, 50101])
def test_mixed_credentials_do_not_override_a_parameter_or_quota_error(
    code: int,
) -> None:
    with pytest.raises(SourceRateLimitError) as quota:
        validate_tushare_response(
            {"code": code, "msg": "没有权限, 每分钟最多访问该接口10次"}
        )
    assert not is_permission_denied_error(quota.value)
    for prefix in ("Forbidden: ", "权限不足" + " " * 350):
        with pytest.raises(SourceFetchError) as invalid:
            validate_tushare_response({"code": code, "msg": prefix + "参数错误"})
        assert invalid.value.details["failure_code"] == "SOURCE_PARAMETER_ERROR"
        assert not is_permission_denied_error(invalid.value)


@pytest.mark.parametrize("message", ["参数错误", "每分钟最多访问该接口2次"])
def test_gateway_failure_keeps_the_decision_without_credentials(message: str) -> None:
    token = "fixture-token"
    with pytest.raises((SourceRateLimitError, SourceFetchError)) as error:
        validate_tushare_response(
            {
                "code": 50101,
                "msg": message
                + " https://name:password@example.invalid/data?token=fixture-token&key=other-secret",
            },
            token=token,
        )
    assert message in str(error.value)
    assert _should_retry_tushare_error(error.value) is (message != "参数错误")
    assert not is_permission_denied_error(error.value)
    assert "other-secret" not in str(error.value)
    assert "password" not in str(error.value)
    assert token not in str(error.value)
