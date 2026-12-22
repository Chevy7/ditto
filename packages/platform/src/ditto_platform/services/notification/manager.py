"""通知管理器."""

from __future__ import annotations

import html
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

from ditto_platform.foundation import logger
from ditto_platform.services.notification.channels.email import EmailSender
from ditto_platform.services.notification.channels.macos import (
    MacOSNotificationSender,
)
from ditto_platform.services.notification.message import (
    Notification,
    NotificationLevel,
)
from ditto_platform.services.notification.sender import NotificationSender
from ditto_platform.services.notification.template import TemplateEngine

type ChannelDeliveryStatus = Literal[
    "sent",
    "smtp_accepted",
    "pending_confirmation",
    "disabled",
    "not_configured",
    "unsupported_platform",
    "failed",
]


@dataclass(frozen=True, slots=True)
class ChannelDeliveryResult:
    """Structured per-channel notification delivery outcome."""

    channel: str
    ok: bool
    status: ChannelDeliveryStatus
    reason: str | None = None


def _render_direct_html(
    *,
    title: str,
    body: str,
    level: NotificationLevel,
    subtitle: str | None = None,
) -> str:
    esc_title = html.escape(title)
    esc_level = html.escape(level.value.upper())
    esc_body = html.escape(body).replace("\n", "<br/>")
    subtitle_block = (
        f"<p style='color:#666;margin:4px 0;'>{html.escape(subtitle)}</p>"
        if subtitle
        else ""
    )
    return (
        "<html><body>"
        f"<h3>[{esc_level}] {esc_title}</h3>"
        f"{subtitle_block}"
        f"<p>{esc_body}</p>"
        "</body></html>"
    )


class AlertManager:
    """
    Alert management.

    Coordinates template rendering and multi-channel notification delivery.
    Supports both legacy template-based broadcast (`send_alert`) and structured
    channel-targeted dispatch (`send_direct`) for macOS + email tiered alerts.
    """

    def __init__(
        self,
        template_engine: TemplateEngine,
        senders: Sequence[NotificationSender],
    ) -> None:
        self._template_engine = template_engine
        self._senders = list(senders)

    def configured_channels(self) -> frozenset[str]:
        """Return channel names currently registered on this manager."""
        return frozenset(sender.channel_name for sender in self._senders)

    def has_channel(self, channel: str) -> bool:
        """Return whether a sender for ``channel`` is registered."""
        return any(sender.channel_name == channel for sender in self._senders)

    def get_sender(self, channel: str) -> NotificationSender | None:
        """Return the first registered sender matching ``channel`` if present."""
        for sender in self._senders:
            if sender.channel_name == channel:
                return sender
        return None

    def send_alert(
        self,
        template: str,
        context: dict[str, Any],
        level: NotificationLevel,
        timestamp: datetime | None = None,
        *,
        channels: Collection[str] | None = None,
    ) -> dict[str, bool]:
        """
        Send a template-rendered alert to all (or selected) configured channels.

        When ``channels`` is omitted, channels without a matching ``macos`` template
        are skipped gracefully so legacy templates never fail with ``TemplateNotFound``.
        """
        message = Notification(
            template=template,
            context=context,
            level=level,
            timestamp=timestamp,
        )
        allowed = frozenset(channels) if channels is not None else None
        results: dict[str, bool] = {}

        for sender in self._senders:
            if allowed is not None and sender.channel_name not in allowed:
                continue
            if (
                allowed is None
                and sender.channel_name == "macos"
                and not self._template_engine.has_template(template, "macos")
            ):
                logger.debug(
                    "Skipping macOS channel for legacy template without macos.j2",
                    channel=sender.channel_name,
                    template=template,
                )
                continue
            try:
                rendered = self._template_engine.render(message, sender.channel_name)
                success = sender.send(rendered)
                results[sender.channel_name] = success

                if success:
                    logger.info(
                        "Alert sent successfully",
                        channel=sender.channel_name,
                        template=template,
                        level=level.value,
                    )
                else:
                    logger.warning(
                        "Alert send failed",
                        channel=sender.channel_name,
                        template=template,
                        level=level.value,
                    )
            except Exception as e:
                logger.error(
                    "Error sending alert",
                    channel=sender.channel_name,
                    template=template,
                    error=str(e),
                )
                results[sender.channel_name] = False

        return results

    def send_direct(
        self,
        *,
        title: str,
        body: str,
        level: NotificationLevel,
        channels: Collection[str] | None = None,
        subtitle: str | None = None,
        sound: str | None = None,
        html_body: str | None = None,
    ) -> dict[str, ChannelDeliveryResult]:
        """Dispatch a structured notification directly to explicit target channels."""
        target_channels = (
            tuple(dict.fromkeys(channels))
            if channels is not None
            else tuple(dict.fromkeys(s.channel_name for s in self._senders))
        )
        sender_by_channel = {sender.channel_name: sender for sender in self._senders}
        results: dict[str, ChannelDeliveryResult] = {}

        for channel in target_channels:
            sender = sender_by_channel.get(channel)
            if sender is None:
                if channel == "macos":
                    results[channel] = ChannelDeliveryResult(
                        channel=channel,
                        ok=False,
                        status="disabled",
                        reason="macos_notifications_disabled",
                    )
                else:
                    results[channel] = ChannelDeliveryResult(
                        channel=channel,
                        ok=False,
                        status="not_configured",
                        reason=f"{channel}_not_configured",
                    )
                continue

            results[channel] = self._deliver_direct_to_sender(
                sender=sender,
                title=title,
                body=body,
                level=level,
                subtitle=subtitle,
                sound=sound,
                html_body=html_body,
            )

        return results

    def _deliver_direct_to_sender(
        self,
        *,
        sender: NotificationSender,
        title: str,
        body: str,
        level: NotificationLevel,
        subtitle: str | None,
        sound: str | None,
        html_body: str | None,
    ) -> ChannelDeliveryResult:
        channel = sender.channel_name
        try:
            if isinstance(sender, MacOSNotificationSender):
                receipt = sender.send_notification(
                    title=title,
                    body=body,
                    subtitle=subtitle,
                    sound=sound,
                )
                return ChannelDeliveryResult(
                    channel=channel,
                    ok=receipt.status == "sent",
                    status=receipt.status,
                    reason=receipt.reason,
                )
            if isinstance(sender, EmailSender):
                rendered_html = (
                    html_body
                    if html_body is not None
                    else _render_direct_html(
                        title=title,
                        body=body,
                        level=level,
                        subtitle=subtitle,
                    )
                )
                email_receipt = sender.send_with_receipt(
                    rendered_html,
                    subject=title,
                )
                return ChannelDeliveryResult(
                    channel=channel,
                    ok=email_receipt.status == "smtp_accepted",
                    status=email_receipt.status,
                    reason=email_receipt.reason,
                )
            plain_payload = (
                f"{title}\n{subtitle}\n{body}" if subtitle else f"{title}\n{body}"
            )
            ok = sender.send(plain_payload)
            return ChannelDeliveryResult(
                channel=channel,
                ok=ok,
                status="sent" if ok else "failed",
                reason=None if ok else f"{channel}_send_failed",
            )
        except Exception as exc:
            logger.error(
                "Error sending direct alert",
                channel=channel,
                error=str(exc),
            )
            return ChannelDeliveryResult(
                channel=channel,
                ok=False,
                status="failed",
                reason=f"{type(exc).__name__}: {exc}",
            )


__all__ = [
    "AlertManager",
    "ChannelDeliveryResult",
    "ChannelDeliveryStatus",
]
