"""NotificationProvider unit tests."""

from dishka import Provider, Scope, make_container, provide
from ditto_apps.registry.infra.config import ConfigProvider
from ditto_apps.registry.infra.notification import NotificationProvider
from ditto_platform.services.notification import (
    AlertManager,
    NotificationSender,
    NotificationSettings,
)


def _settings_provider(settings: NotificationSettings) -> Provider:
    class SettingsProvider(Provider):
        scope = Scope.APP

        @provide
        def notification_settings(self) -> NotificationSettings:
            return settings

    return SettingsProvider()


class TestNotificationProvider:
    """NotificationProvider unit tests."""

    def test_provide_notification_senders_default(self) -> None:
        """Test notification_senders with default (empty) configuration."""
        settings = NotificationSettings()
        container = make_container(_settings_provider(settings), NotificationProvider())

        senders = container.get(list[NotificationSender])

        assert isinstance(senders, list)

        container.close()

    def test_provide_notification_senders_with_email(self) -> None:
        """Test notification_senders with email configuration."""
        settings = NotificationSettings(
            email_to="test@example.com",
            email_from="noreply@ditto.local",
            email_smtp_host="localhost",
            email_smtp_port=587,
        )
        container = make_container(_settings_provider(settings), NotificationProvider())

        senders = container.get(list[NotificationSender])

        assert len(senders) >= 1
        sender_names = [s.channel_name for s in senders]
        assert "email" in sender_names

        container.close()

    def test_provide_notification_senders_with_webhook(self) -> None:
        """Test notification_senders with webhook configuration."""
        settings = NotificationSettings(webhook_url="https://example.com/webhook")
        container = make_container(_settings_provider(settings), NotificationProvider())

        senders = container.get(list[NotificationSender])

        assert len(senders) >= 1
        sender_names = [s.channel_name for s in senders]
        assert "webhook" in sender_names

        container.close()

    def test_provide_alert_manager(self) -> None:
        """Test AlertManager provisioning."""
        settings = NotificationSettings()
        container = make_container(_settings_provider(settings), NotificationProvider())

        manager = container.get(AlertManager)
        senders = container.get(list[NotificationSender])

        assert manager is not None
        assert isinstance(manager, AlertManager)
        assert manager._senders == senders

        container.close()

    def test_integration_with_config_provider(self) -> None:
        """Test NotificationProvider works with ConfigProvider."""
        container = make_container(ConfigProvider(), NotificationProvider())
        manager = container.get(AlertManager)
        assert isinstance(manager, AlertManager)
        container.close()
