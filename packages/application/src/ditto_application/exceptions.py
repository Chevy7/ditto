"""Application-domain exception root with declarative transport semantics."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import ClassVar, Final

from ditto_kernel.exceptions import DittoError

_QUERY_NOT_FOUND_CODES: Final = frozenset(
    {
        "ACCOUNT_NOT_FOUND",
        "BACKTEST_RUN_NOT_FOUND",
        "INSTRUMENT_NOT_FOUND",
        "PAPER_HISTORY_SESSION_NOT_FOUND",
        "PAPER_SESSION_NOT_FOUND",
        "STRATEGY_NOT_FOUND",
        "STRATEGY_VERSION_NOT_FOUND",
    }
)
_QUERY_NOT_FOUND_REASONS: Final = frozenset(
    {
        "account_review_not_found",
        "next_day_plan_not_found",
        "research_judgment_not_found",
    }
)


class AppErrorCategory(StrEnum):
    """Declarative transport semantics for application-domain errors."""

    VALIDATION = "validation"  # HTTP 422 + optional RFC 9457 field errors
    NOT_FOUND = "not_found"  # HTTP 404
    CONFLICT = "conflict"  # HTTP 409
    FORBIDDEN = "forbidden"  # HTTP 403
    BAD_REQUEST = "bad_request"  # HTTP 400
    UNAVAILABLE = "unavailable"  # HTTP 503
    INSUFFICIENT_STORAGE = "insufficient_storage"  # HTTP 507
    INTERNAL = "internal"  # HTTP 500


@dataclass(frozen=True, slots=True)
class AppFieldError:
    """Typed RFC 9457 field-level validation diagnostic."""

    pointer: str
    code: str = "VALIDATION_ERROR"
    detail: str = "Invalid value"


def _normalize_field_error(
    item: AppFieldError | Mapping[str, str],
) -> AppFieldError:
    if isinstance(item, AppFieldError):
        return item
    return AppFieldError(
        pointer=str(item.get("pointer", "#")),
        code=str(item.get("code", "VALIDATION_ERROR")),
        detail=str(item.get("detail", "Invalid value")),
    )


class AppError(DittoError):
    """应用域基础异常，自带声明式传输分类与业务错误码。"""

    default_category: ClassVar[AppErrorCategory] = AppErrorCategory.VALIDATION
    default_error_code: ClassVar[str] = "VALIDATION_ERROR"

    def __init__(
        self,
        message: str,
        details: Mapping[str, object] | None = None,
        *,
        category: AppErrorCategory | None = None,
        error_code: str | None = None,
        field_errors: Sequence[AppFieldError | Mapping[str, str]] | None = None,
        **kwargs: object,
    ) -> None:
        super().__init__(message, details=details, **kwargs)
        resolved_category = category if category is not None else self._infer_category()
        self.category: AppErrorCategory = resolved_category
        self.error_code: str = self._resolve_error_code(error_code, resolved_category)
        self.field_errors: tuple[AppFieldError, ...] = (
            tuple(_normalize_field_error(item) for item in field_errors)
            if field_errors
            else ()
        )

    def _infer_category(self) -> AppErrorCategory:
        return self.default_category

    def _resolve_error_code(
        self,
        explicit_code: str | None,
        category: AppErrorCategory,
    ) -> str:
        if explicit_code:
            return explicit_code
        if category is AppErrorCategory.NOT_FOUND:
            return "NOT_FOUND"
        raw_code = self.details.get("code")
        if isinstance(raw_code, str) and raw_code:
            return raw_code
        raw_reason = self.details.get("reason")
        if isinstance(raw_reason, str) and raw_reason:
            return raw_reason
        return self.default_error_code


class AppConfigurationError(AppError):
    """应用配置异常."""

    default_category: ClassVar[AppErrorCategory] = AppErrorCategory.BAD_REQUEST
    default_error_code: ClassVar[str] = "APP_CONFIGURATION_ERROR"


class AppCommandError(AppError):
    """应用命令异常."""


class AppNotFoundError(AppCommandError):
    """命令或查询目标不存在。"""

    default_category: ClassVar[AppErrorCategory] = AppErrorCategory.NOT_FOUND
    default_error_code: ClassVar[str] = "NOT_FOUND"


class AppConflictError(AppCommandError):
    """命令幂等键或当前资源状态发生冲突。"""

    default_category: ClassVar[AppErrorCategory] = AppErrorCategory.CONFLICT
    default_error_code: ClassVar[str] = "CONFLICT"


class AppQueryError(AppError):
    """应用查询异常."""

    def _infer_category(self) -> AppErrorCategory:
        raw_code = self.details.get("code")
        if isinstance(raw_code, str) and raw_code in _QUERY_NOT_FOUND_CODES:
            return AppErrorCategory.NOT_FOUND
        raw_reason = self.details.get("reason")
        if isinstance(raw_reason, str) and raw_reason in _QUERY_NOT_FOUND_REASONS:
            return AppErrorCategory.NOT_FOUND
        return self.default_category


class AppProcessError(AppError):
    """应用流程编排异常."""


class AppBuilderError(AppError):
    """应用运行时装配异常."""

    default_category: ClassVar[AppErrorCategory] = AppErrorCategory.BAD_REQUEST
    default_error_code: ClassVar[str] = "APP_BUILDER_ERROR"


class AppValidationError(AppError):
    """应用输入与 DSL 表达式校验异常."""


class IntradayQuotesUnavailableError(AppQueryError):
    """Neither eltdx nor the HTTP fallback can quote: the intraday checks are blind."""

    default_category: ClassVar[AppErrorCategory] = AppErrorCategory.UNAVAILABLE
    default_error_code: ClassVar[str] = "INTRADAY_QUOTES_UNAVAILABLE"


__all__ = [
    "AppBuilderError",
    "AppCommandError",
    "AppConfigurationError",
    "AppConflictError",
    "AppError",
    "AppErrorCategory",
    "AppFieldError",
    "AppNotFoundError",
    "AppProcessError",
    "AppQueryError",
    "AppValidationError",
    "IntradayQuotesUnavailableError",
]
