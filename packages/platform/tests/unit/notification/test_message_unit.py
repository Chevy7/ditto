"""Notification level unit tests."""

from ditto_platform.services.notification.message import NotificationLevel


class TestNotificationLevel:
    """NotificationLevel enum tests."""

    def test_level_values(self) -> None:
        """Test level enum values."""
        assert NotificationLevel.INFO.value == "info"
        assert NotificationLevel.WARNING.value == "warning"
        assert NotificationLevel.ERROR.value == "error"
        assert NotificationLevel.CRITICAL.value == "critical"

    def test_level_ordering(self) -> None:
        """Test level severity ordering."""
        assert NotificationLevel.INFO < NotificationLevel.WARNING
        assert NotificationLevel.WARNING < NotificationLevel.ERROR
        assert NotificationLevel.ERROR < NotificationLevel.CRITICAL

    def test_level_equality(self) -> None:
        """Test level comparison."""
        assert NotificationLevel.ERROR == NotificationLevel.ERROR
        assert NotificationLevel.ERROR <= NotificationLevel.ERROR
        assert NotificationLevel.ERROR >= NotificationLevel.ERROR
