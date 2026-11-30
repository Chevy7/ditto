"""Tushare 数据源错误处理模块."""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager

from ditto_platform.foundation import logger

from ditto_data.sources.base import (
    SourceAuthenticationError,
    SourceFetchError,
    SourceRateLimitError,
)


@contextmanager
def tushare_fetch_error_handler(
    dataset: str,
    api_name: str,
) -> Generator[None]:
    """
    统一的 Tushare fetch 错误处理上下文管理器。

    将 TushareSource 中的错误处理逻辑提取为独立函数，可复用于其他场景。

    异常处理策略：
    - 认证和限流错误直接传播，保留供降级选择的类型
    - 其他异常附上数据集上下文，保留请求失败的结构化原因

    Args:
        dataset: 数据集名称（用于日志和错误消息）
        api_name: API 名称（用于错误消息）

    Yields:
        None

    Raises:
        SourceAuthenticationError: 认证错误直接抛出
        SourceRateLimitError: 限流错误直接抛出
        SourceFetchError: 其他异常包装为 SourceFetchError

    Examples:
        ```python
        with tushare_fetch_error_handler("calendar", "trade_cal"):
            response = client.query(api_name="trade_cal", ...)
            # 处理响应
        ```

    """
    try:
        yield
    except (SourceAuthenticationError, SourceRateLimitError):
        raise
    except Exception as e:
        details: dict[str, object] = {
            "failure_code": "SOURCE_CONTRACT_ERROR",
            "retryable": False,
        }
        if isinstance(e, SourceFetchError):
            details = e.details.copy()
        logger.error(
            f"Tushare {dataset} fetch failed",
            event=f"tushare_{dataset}_fetch_error",
            error=str(e),
            api_name=api_name,
        )
        raise SourceFetchError(
            message=f"Failed to fetch {dataset} from Tushare: {e}",
            source="tushare",
            details={
                "api_name": api_name,
                "original_error": str(e),
                **details,
            },
            cause=e,
        ) from e
