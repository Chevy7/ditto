"""
通知服务基础设施.

包含:
- 发送能力: NotificationSender, EmailSender, WebhookSender, TelegramSender
- 消息模型: NotificationLevel
- 告警编排: AlertManager
"""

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
from ditto_platform.services.notification.config import NotificationSettings
from ditto_platform.services.notification.manager import (
    AlertManager,
    ChannelDeliveryResult,
    ChannelDeliveryStatus,
)
from ditto_platform.services.notification.message import NotificationLevel
from ditto_platform.services.notification.sender import NotificationSender

__all__ = [
    "AlertManager",
    "AppleScriptRunner",
    "ChannelDeliveryResult",
    "ChannelDeliveryStatus",
    "EmailDeliveryReceipt",
    "EmailSender",
    "MacOSDeliveryReceipt",
    "MacOSNotificationSender",
    "NotificationLevel",
    "NotificationSender",
    "NotificationSettings",
    "TelegramSender",
    "WebhookSender",
]
