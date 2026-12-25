"""通知消息类型."""

from enum import StrEnum


class NotificationLevel(StrEnum):
    """Notification severity levels."""

    INFO = "info"
    WARNING = "warning"
    ERROR = "error"
    CRITICAL = "critical"

    def __lt__(self, other: object) -> bool:
        """Compare alert levels by severity."""
        if not isinstance(other, NotificationLevel):
            return NotImplemented
        order = [
            NotificationLevel.INFO,
            NotificationLevel.WARNING,
            NotificationLevel.ERROR,
            NotificationLevel.CRITICAL,
        ]
        return order.index(self) < order.index(other)

    def __le__(self, other: object) -> bool:
        """Compare alert levels by severity."""
        if not isinstance(other, NotificationLevel):
            return NotImplemented
        return self == other or self < other

    def __gt__(self, other: object) -> bool:
        """Compare alert levels by severity."""
        if not isinstance(other, NotificationLevel):
            return NotImplemented
        return not self <= other

    def __ge__(self, other: object) -> bool:
        """Compare alert levels by severity."""
        if not isinstance(other, NotificationLevel):
            return NotImplemented
        return self == other or self > other


__all__ = [
    "NotificationLevel",
]
