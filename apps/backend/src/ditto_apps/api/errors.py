"""Compatibility exports for HTTP API error classes."""

from ditto_apps.errors import (
    APIError,
    BadRequestError,
    ConflictError,
    DateRangeError,
    ForbiddenError,
    FutureDateError,
    NotFoundError,
    RateLimitError,
    UnprocessableEntityError,
)

__all__ = [
    "APIError",
    "BadRequestError",
    "ConflictError",
    "DateRangeError",
    "ForbiddenError",
    "FutureDateError",
    "NotFoundError",
    "RateLimitError",
    "UnprocessableEntityError",
]
