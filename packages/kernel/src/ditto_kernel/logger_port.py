"""Minimal zero-dependency structured logging port for domain & backtest modules."""

from __future__ import annotations

from typing import Final, Protocol, runtime_checkable

__all__ = [
    "NOOP_LOGGER",
    "LoggerPort",
    "NoOpLogger",
]


@runtime_checkable
class LoggerPort(Protocol):
    """Minimal structured logger contract satisfied by ``NoOpLogger`` and Loguru."""

    def debug(self, message: str, /, *args: object, **kwargs: object) -> None:
        """Emit a debug-level diagnostic message."""
        ...

    def info(self, message: str, /, *args: object, **kwargs: object) -> None:
        """Emit an info-level operational message."""
        ...

    def warning(self, message: str, /, *args: object, **kwargs: object) -> None:
        """Emit a warning-level recoverable anomaly message."""
        ...

    def error(self, message: str, /, *args: object, **kwargs: object) -> None:
        """Emit an error-level failure message."""
        ...


class NoOpLogger:
    """Zero-allocation silent logger default when no outer sink is injected."""

    __slots__ = ()

    def debug(self, message: str, /, *args: object, **kwargs: object) -> None:
        """Discard debug message."""

    def info(self, message: str, /, *args: object, **kwargs: object) -> None:
        """Discard info message."""

    def warning(self, message: str, /, *args: object, **kwargs: object) -> None:
        """Discard warning message."""

    def error(self, message: str, /, *args: object, **kwargs: object) -> None:
        """Discard error message."""


NOOP_LOGGER: Final[LoggerPort] = NoOpLogger()
