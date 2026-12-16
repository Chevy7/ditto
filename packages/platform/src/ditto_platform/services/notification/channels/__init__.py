"""通知渠道发送器."""

from ditto_platform.services.notification.channels.email import (
    EmailDeliveryReceipt,
    EmailSender,
)
from ditto_platform.services.notification.channels.macos import (
    AppleScriptRunner,
    MacOSDeliveryReceipt,
    MacOSNotificationSender,
)
from ditto_platform.services.notification.channels.telegram import TelegramSender
from ditto_platform.services.notification.channels.webhook import WebhookSender

__all__ = [
    "AppleScriptRunner",
    "EmailDeliveryReceipt",
    "EmailSender",
    "MacOSDeliveryReceipt",
    "MacOSNotificationSender",
    "TelegramSender",
    "WebhookSender",
]
