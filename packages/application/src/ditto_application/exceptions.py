"""App domain exception root."""

from ditto_kernel.exceptions import DittoError


class AppError(DittoError):
    """应用域基础异常."""


class AppConfigurationError(AppError):
    """应用配置异常."""


class AppCommandError(AppError):
    """应用命令异常."""


class AppNotFoundError(AppCommandError):
    """命令目标不存在。"""


class AppConflictError(AppCommandError):
    """命令幂等键或当前资源状态发生冲突。"""


class AppQueryError(AppError):
    """应用查询异常."""


class AppProcessError(AppError):
    """应用流程编排异常."""


class AppBuilderError(AppError):
    """应用运行时装配异常."""


class AppValidationError(AppError):
    """应用输入与 DSL 表达式校验异常."""

    def __init__(
        self,
        message: str,
        *,
        error_code: str = "VALIDATION_ERROR",
        details: dict[str, object] | None = None,
    ) -> None:
        super().__init__(message, details=details)
        self.error_code = error_code


class IntradayQuotesUnavailableError(AppQueryError):
    """Neither eltdx nor the HTTP fallback can quote: the intraday checks are blind."""


__all__ = [
    "AppBuilderError",
    "AppCommandError",
    "AppConfigurationError",
    "AppConflictError",
    "AppError",
    "AppNotFoundError",
    "AppProcessError",
    "AppQueryError",
    "AppValidationError",
    "IntradayQuotesUnavailableError",
]
