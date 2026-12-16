"""应用级基础设施服务."""

from ditto_platform.services.notification import (
    AlertManager,
    AppleScriptRunner,
    ChannelDeliveryResult,
    ChannelDeliveryStatus,
    EmailDeliveryReceipt,
    EmailSender,
    MacOSDeliveryReceipt,
    MacOSNotificationSender,
    Notification,
    NotificationLevel,
    NotificationSender,
    NotificationSettings,
    TelegramSender,
    TemplateEngine,
    WebhookSender,
)

__all__ = [
    "AlertManager",
    "AppleScriptRunner",
    "ChannelDeliveryResult",
    "ChannelDeliveryStatus",
    "EmailDeliveryReceipt",
    "EmailSender",
    "MacOSDeliveryReceipt",
    "MacOSNotificationSender",
    "Notification",
    "NotificationLevel",
    "NotificationSender",
    "NotificationSettings",
    "TelegramSender",
    "TemplateEngine",
    "WebhookSender",
]
