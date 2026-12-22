"""邮件通知渠道."""

import smtplib
from collections.abc import Callable
from email.message import EmailMessage
from typing import Literal, NamedTuple

from ditto_platform.foundation import failure_detail, logger
from ditto_platform.services.notification.config import NotificationSettings


class EmailDeliveryReceipt(NamedTuple):
    """SMTP handoff outcome, independent of inbox delivery."""

    status: Literal["not_configured", "failed", "smtp_accepted", "pending_confirmation"]
    reason: str | None = None


class EmailSender:
    """
    Email notification sender via SMTP.

    Sends HTML email notifications using configured SMTP server.
    """

    def __init__(self, settings: NotificationSettings) -> None:
        """
        Initialize email sender with settings.

        Args:
            settings: Notification settings with SMTP configuration.

        """
        self._settings = settings
        self._to_addrs = settings.email_to.split(",") if settings.email_to else []

        if not self._to_addrs:
            logger.warning(
                "Email recipients not configured",
                event="email_not_configured",
            )

    @property
    def channel_name(self) -> str:
        """Get channel identifier."""
        return "email"

    def send(
        self,
        rendered_content: str,
        *,
        subject: str | None = None,
    ) -> bool:
        """
        Send rendered HTML email via SMTP.

        Args:
            rendered_content: Rendered HTML content to send.
            subject: Optional custom email subject (defaults to "Ditto Notification").

        Returns:
            True if send was successful, False otherwise.

        """
        return (
            self.send_with_receipt(rendered_content, subject=subject).status
            == "smtp_accepted"
        )

    def send_with_receipt(
        self,
        rendered_content: str,
        *,
        subject: str | None = None,
        message_id: str | None = None,
        before_submit: Callable[[], None] | None = None,
    ) -> EmailDeliveryReceipt:
        """Distinguish a definite rejection from an uncertain SMTP handoff."""
        if not self._to_addrs:
            logger.warning(
                "Email alert skipped (no recipients)",
                event="email_skipped",
            )
            return EmailDeliveryReceipt("not_configured")

        submitted = False
        accepted = False
        try:
            msg = EmailMessage()
            msg["From"] = self._settings.email_from
            msg["To"] = ", ".join(self._to_addrs)
            msg["Subject"] = _sanitize_email_subject(subject)
            if message_id is not None:
                msg["Message-ID"] = message_id
            msg.set_content(rendered_content, subtype="html")

            with smtplib.SMTP(
                self._settings.email_smtp_host,
                self._settings.email_smtp_port,
                timeout=30,
            ) as server:
                if self._settings.email_username and self._settings.email_password:
                    server.starttls()
                    server.login(
                        self._settings.email_username,
                        self._settings.email_password,
                    )
                if before_submit is not None:
                    before_submit()
                submitted = True
                refused = server.send_message(msg)
                if refused:
                    return EmailDeliveryReceipt(
                        "pending_confirmation", "email_recipients_partially_refused"
                    )
                accepted = True

            logger.info(
                "Email alert sent successfully",
                event="email_sent",
                recipients=len(self._to_addrs),
            )
            return EmailDeliveryReceipt("smtp_accepted")

        except (smtplib.SMTPException, OSError) as error:
            event = _smtp_error_event(error)
            logger.error("Email send failed", event=event)
            if accepted:
                return EmailDeliveryReceipt("smtp_accepted")
            definite = isinstance(
                error,
                (
                    smtplib.SMTPDataError,
                    smtplib.SMTPRecipientsRefused,
                    smtplib.SMTPSenderRefused,
                    smtplib.SMTPHeloError,
                    smtplib.SMTPNotSupportedError,
                ),
            )
            return EmailDeliveryReceipt(
                "pending_confirmation" if submitted and not definite else "failed",
                event,
            )
        except Exception as e:
            # 未预期的错误应该抛出，让调用方处理
            logger.exception(
                "Email send failed with unexpected error",
                event="email_unexpected_error",
                error_type=type(e).__name__,
                error=failure_detail(e),
            )
            raise


def _sanitize_email_subject(subject: str | None) -> str:
    if not subject:
        return "Ditto Notification"
    # Strip CR/LF to prevent SMTP header injection.
    cleaned = subject.replace("\r", " ").replace("\n", " ").strip()
    return cleaned or "Ditto Notification"


def _smtp_error_event(error: OSError) -> str:
    for error_type, event in (
        (smtplib.SMTPAuthenticationError, "email_auth_error"),
        (smtplib.SMTPConnectError, "email_connect_error"),
        (smtplib.SMTPDataError, "email_data_refused"),
        (smtplib.SMTPSenderRefused, "email_sender_refused"),
        (smtplib.SMTPRecipientsRefused, "email_recipients_refused"),
        (smtplib.SMTPException, "email_smtp_error"),
    ):
        if isinstance(error, error_type):
            return event
    return "email_network_error"


__all__ = ["EmailDeliveryReceipt", "EmailSender"]
