"""macOS native Notification Center channel via safe osascript argv dispatch."""

from __future__ import annotations

import json
import subprocess
import sys
from collections.abc import Callable, Sequence
from typing import Final, Literal, NamedTuple

from ditto_platform.foundation import logger
from ditto_platform.services.notification.config import NotificationSettings

type AppleScriptRunner = Callable[[Sequence[str]], subprocess.CompletedProcess[str]]

_MAX_TITLE_LEN: Final[int] = 200
_MAX_SUBTITLE_LEN: Final[int] = 200
_MAX_BODY_LEN: Final[int] = 1000
_MAX_SOUND_LEN: Final[int] = 64

# Static AppleScript source: all user values arrive exclusively via `on run argv`,
# guaranteeing zero shell interpolation and zero AppleScript code injection.
_NOTIFY_BOTH: Final[str] = (
    "    display notification msgBody with title msgTitle "
    "subtitle msgSubtitle sound name msgSound"
)
_APPLESCRIPT_DISPLAY_NOTIFICATION: Final[str] = "\n".join(
    (
        "on run argv",
        "  set msgBody to item 1 of argv",
        "  set msgTitle to item 2 of argv",
        "  set msgSubtitle to item 3 of argv",
        "  set msgSound to item 4 of argv",
        '  if msgSubtitle is not "" and msgSound is not "" then',
        _NOTIFY_BOTH,
        '  else if msgSubtitle is not "" then',
        "    display notification msgBody with title msgTitle subtitle msgSubtitle",
        '  else if msgSound is not "" then',
        "    display notification msgBody with title msgTitle sound name msgSound",
        "  else",
        "    display notification msgBody with title msgTitle",
        "  end if",
        "end run",
    )
)


class MacOSDeliveryReceipt(NamedTuple):
    """Structured outcome for one macOS native notification dispatch attempt."""

    status: Literal["sent", "disabled", "unsupported_platform", "failed"]
    reason: str | None = None


def _sanitize_arg(value: str | None, *, max_len: int) -> str:
    if not value:
        return ""
    cleaned = value.replace("\x00", "").strip()
    if len(cleaned) > max_len:
        return cleaned[: max_len - 1] + "…"
    return cleaned


def _parse_rendered_content(
    rendered_content: str,
    *,
    default_title: str,
) -> tuple[str, str, str | None, str | None]:
    stripped = rendered_content.strip()
    if stripped.startswith("{"):
        try:
            parsed = json.loads(stripped)
        except ValueError:
            parsed = None
        if isinstance(parsed, dict):
            title = str(parsed.get("title") or default_title)
            body = str(parsed.get("body") or parsed.get("message") or "")
            subtitle = (
                str(parsed["subtitle"]) if parsed.get("subtitle") is not None else None
            )
            sound = str(parsed["sound"]) if parsed.get("sound") is not None else None
            return title, body, subtitle, sound

    lines = [line.strip() for line in rendered_content.splitlines() if line.strip()]
    if not lines:
        return default_title, "", None, None
    if len(lines) == 1:
        return default_title, lines[0], None, None
    return lines[0], "\n".join(lines[1:]), None, None


class MacOSNotificationSender:
    """
    macOS Notification Center sender backed by ``osascript``.

    Passes title, subtitle, body, and optional sound exclusively through
    AppleScript ``argv`` (``osascript -e <static_script> -- ...``) so user
    strings never undergo shell or script interpolation. On non-Darwin hosts
    (Linux, CI, Windows), degrades cleanly without raising.
    """

    def __init__(
        self,
        settings: NotificationSettings | None = None,
        *,
        platform_name: str | None = None,
        runner: AppleScriptRunner | None = None,
        default_title: str = "Ditto",
        timeout_seconds: float = 5.0,
    ) -> None:
        self._settings = settings or NotificationSettings()
        self._platform_name = (
            platform_name if platform_name is not None else sys.platform
        )
        self._runner = runner
        self._default_title = default_title
        self._timeout_seconds = max(0.5, float(timeout_seconds))

    @property
    def channel_name(self) -> str:
        """Return canonical channel identifier."""
        return "macos"

    @property
    def is_supported_platform(self) -> bool:
        """Return whether the runtime host is macOS (Darwin)."""
        return self._platform_name == "darwin"

    @property
    def is_enabled(self) -> bool:
        """Return whether macOS native notifications are enabled in settings."""
        return bool(self._settings.macos_notification_enabled)

    def send(self, rendered_content: str) -> bool:
        """Send rendered notification content via macOS Notification Center."""
        title, body, subtitle, sound = _parse_rendered_content(
            rendered_content,
            default_title=self._default_title,
        )
        return (
            self.send_notification(
                title=title,
                body=body,
                subtitle=subtitle,
                sound=sound,
            ).status
            == "sent"
        )

    def send_notification(
        self,
        *,
        title: str,
        body: str,
        subtitle: str | None = None,
        sound: str | None = None,
    ) -> MacOSDeliveryReceipt:
        """Dispatch a structured macOS native notification and return a receipt."""
        if not self._settings.macos_notification_enabled:
            logger.debug(
                "macOS notification skipped (disabled)",
                event="macos_notification_disabled",
            )
            return MacOSDeliveryReceipt("disabled", "macos_notifications_disabled")

        if self._platform_name != "darwin":
            logger.debug(
                "macOS notification degraded on non-Darwin platform",
                event="macos_notification_unsupported_platform",
                platform=self._platform_name,
            )
            return MacOSDeliveryReceipt(
                "unsupported_platform",
                f"platform_{self._platform_name}_not_darwin",
            )

        clean_title = (
            _sanitize_arg(title, max_len=_MAX_TITLE_LEN) or self._default_title
        )
        clean_body = _sanitize_arg(body, max_len=_MAX_BODY_LEN)
        clean_subtitle = _sanitize_arg(subtitle, max_len=_MAX_SUBTITLE_LEN)
        clean_sound = _sanitize_arg(sound, max_len=_MAX_SOUND_LEN)

        cmd: list[str] = [
            "osascript",
            "-e",
            _APPLESCRIPT_DISPLAY_NOTIFICATION,
            "--",
            clean_body,
            clean_title,
            clean_subtitle,
            clean_sound,
        ]
        return self._execute_osascript_cmd(cmd)

    def _execute_osascript_cmd(self, cmd: Sequence[str]) -> MacOSDeliveryReceipt:
        try:
            completed = self._invoke_osascript(cmd)
        except FileNotFoundError:
            logger.warning(
                "osascript binary not found",
                event="macos_osascript_not_found",
            )
            return MacOSDeliveryReceipt("failed", "macos_osascript_not_found")
        except subprocess.TimeoutExpired:
            logger.warning(
                "osascript notification timed out",
                event="macos_osascript_timeout",
            )
            return MacOSDeliveryReceipt("failed", "macos_osascript_timeout")
        except OSError as exc:
            logger.warning(
                "osascript notification OS error",
                event="macos_osascript_os_error",
                error=str(exc),
            )
            return MacOSDeliveryReceipt("failed", f"macos_os_error:{exc}")

        if completed.returncode != 0:
            err = (
                completed.stderr or ""
            ).strip() or f"exit_code_{completed.returncode}"
            logger.warning(
                "osascript notification failed",
                event="macos_osascript_failed",
                returncode=completed.returncode,
                stderr=err,
            )
            return MacOSDeliveryReceipt("failed", err)

        logger.info(
            "macOS native notification delivered",
            event="macos_notification_sent",
        )
        return MacOSDeliveryReceipt("sent", None)

    def _invoke_osascript(self, cmd: Sequence[str]) -> subprocess.CompletedProcess[str]:
        if self._runner is not None:
            return self._runner(cmd)
        return subprocess.run(  # noqa: S603 - static osascript argv, shell=False
            list(cmd),
            capture_output=True,
            text=True,
            timeout=self._timeout_seconds,
            check=False,
        )


__all__ = [
    "AppleScriptRunner",
    "MacOSDeliveryReceipt",
    "MacOSNotificationSender",
]
