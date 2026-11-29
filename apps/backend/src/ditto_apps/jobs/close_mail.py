"""Persist close email handoff under the caller's session lock."""

from datetime import UTC, date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from ditto_platform.foundation.util.io import atomic_bytes_write
from ditto_platform.services.notification.channels.email import EmailSender
from ditto_platform.services.notification.config import NotificationSettings
from ditto_platform.services.notification.message import (
    Notification,
    NotificationLevel,
)
from ditto_platform.services.notification.template import TemplateEngine

from ditto_apps.models.close_session import (
    CloseAlertEvent,
    CloseAlertMailReceipt,
    CloseMailEvent,
    CloseMailReceipt,
)


def read_close_mail(
    root: Path, day: date, event: CloseMailEvent
) -> CloseMailReceipt | None:
    """Read the stored outcome, including an interrupted SMTP handoff."""
    try:
        return CloseMailReceipt.model_validate_json(
            _path(root, day, event).read_bytes()
        )
    except FileNotFoundError:
        return None


def notify_close_session(
    root: Path,
    day: date,
    event: CloseMailEvent | CloseAlertEvent,
    *,
    gaps: tuple[str, ...],
    settings: NotificationSettings,
    templates: TemplateEngine,
) -> CloseMailReceipt | CloseAlertMailReceipt:
    """Dispatch once per known result, preserving an ambiguous handoff."""
    path = _path(root, day, event)
    receipt_type = (
        CloseMailReceipt if event in {"overdue", "recovered"} else CloseAlertMailReceipt
    )
    try:
        previous = receipt_type.model_validate_json(path.read_bytes())
    except FileNotFoundError:
        previous = None
    if previous is not None and (
        previous.status in {"pending_confirmation", "smtp_accepted"}
        or (previous.status == "not_configured" and not settings.email_to)
    ):
        return previous
    now = datetime.now(UTC)
    message_id = f"<close-{day.isoformat()}-{event}@ditto.local>"
    message = Notification(
        template="close_session",
        context={
            "trade_date": day.isoformat(),
            "purpose": "A 股价格与执行",
            "event": event,
            "gaps": gaps,
            "details_path": f"/?data-health-date={day.isoformat()}",
        },
        level=NotificationLevel.INFO
        if event == "recovered"
        else NotificationLevel.WARNING,
        timestamp=now.astimezone(ZoneInfo("Asia/Shanghai")),
    )
    rendered = templates.render(message, "email")
    receipt = receipt_type.model_validate(
        {
            "event": event,
            "message_id": message_id,
            "checked_at": now,
            "status": "pending_confirmation",
            "reason": "SMTP_HANDOFF_UNCONFIRMED",
            "gaps": gaps,
        }
    )
    outcome = EmailSender(settings).send_with_receipt(
        rendered,
        message_id=message_id,
        before_submit=lambda: atomic_bytes_write(
            receipt.model_dump_json().encode(), path
        ),
    )
    receipt = receipt.model_copy(
        update={"status": outcome.status, "reason": outcome.reason}
    )
    atomic_bytes_write(receipt.model_dump_json().encode(), path)
    return receipt


def _path(root: Path, day: date, event: str) -> Path:
    return root / "mail" / day.isoformat() / f"{event}.json"
