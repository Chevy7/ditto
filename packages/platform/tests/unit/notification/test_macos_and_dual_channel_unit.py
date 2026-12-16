"""Unit tests for MacOSNotificationSender, EmailSender subject, and AlertManager."""

from __future__ import annotations

import subprocess
from collections.abc import Sequence
from pathlib import Path
from unittest.mock import patch

import ditto_platform.services.notification.channels.email as email_module
import pytest
from ditto_platform.services.notification import (
    AlertManager,
    ChannelDeliveryResult,
    EmailSender,
    MacOSDeliveryReceipt,
    MacOSNotificationSender,
    NotificationLevel,
    NotificationSettings,
    TemplateEngine,
)


def _email_settings(**overrides: object) -> NotificationSettings:
    values: dict[str, object] = {
        "email_smtp_host": "smtp.invalid",
        "email_smtp_port": 2525,
        "email_from": "ditto@example.test",
        "email_to": "ops@example.test",
        "macos_notification_enabled": True,
    }
    values.update(overrides)
    return NotificationSettings.model_validate(values)


def test_macos_sender_passes_user_text_via_osascript_argv_without_injection() -> None:
    captured_cmds: list[list[str]] = []

    def _fake_runner(args: Sequence[str]) -> subprocess.CompletedProcess[str]:
        captured_cmds.append(list(args))
        return subprocess.CompletedProcess(
            args=list(args), returncode=0, stdout="", stderr=""
        )

    sender = MacOSNotificationSender(
        NotificationSettings(macos_notification_enabled=True),
        platform_name="darwin",
        runner=_fake_runner,
    )
    assert sender.channel_name == "macos"

    adversarial_title = 'Alert "$(whoami)" `id`; rm -rf /\x00'
    adversarial_subtitle = "-flag \"quote\" 'single'"
    adversarial_body = "Line 1\nLine 2 with \\ and $HOME and 'quotes'"

    receipt = sender.send_notification(
        title=adversarial_title,
        body=adversarial_body,
        subtitle=adversarial_subtitle,
        sound="Glass",
    )

    assert receipt == MacOSDeliveryReceipt(status="sent", reason=None)
    assert len(captured_cmds) == 1
    cmd = captured_cmds[0]
    assert cmd[0] == "osascript"
    assert cmd[1] == "-e"
    # Static AppleScript uses `on run argv` and never embeds user content.
    script = cmd[2]
    assert "on run argv" in script
    assert "whoami" not in script
    assert "rm -rf" not in script
    assert cmd[3] == "--"
    argv = cmd[4:]
    assert len(argv) == 4
    # NUL byte stripped, other payload chars passed literally as argv.
    assert "\x00" not in argv[1]
    assert argv[1] == 'Alert "$(whoami)" `id`; rm -rf /'
    assert argv[2] == adversarial_subtitle
    assert "Line 1" in argv[0]
    assert "$HOME" in argv[0]
    assert argv[3] == "Glass"


def test_macos_sender_degrades_cleanly_on_non_darwin_without_calling_runner() -> None:
    called = False

    def _boom(_args: Sequence[str]) -> subprocess.CompletedProcess[str]:
        nonlocal called
        called = True
        raise AssertionError("runner must not be called on non-darwin")

    sender = MacOSNotificationSender(
        NotificationSettings(macos_notification_enabled=True),
        platform_name="linux",
        runner=_boom,
    )

    receipt = sender.send_notification(title="Ditto", body="Hello")
    assert receipt.status == "unsupported_platform"
    assert receipt.reason == "platform_linux_not_darwin"
    assert sender.send("Ditto\nHello") is False
    assert called is False


def test_macos_sender_respects_disabled_setting_and_handles_runner_errors() -> None:
    disabled_sender = MacOSNotificationSender(
        NotificationSettings(macos_notification_enabled=False),
        platform_name="darwin",
        runner=lambda args: subprocess.CompletedProcess(args, 0, "", ""),
    )
    assert disabled_sender.send_notification(
        title="T", body="B"
    ) == MacOSDeliveryReceipt(
        status="disabled",
        reason="macos_notifications_disabled",
    )

    failing_sender = MacOSNotificationSender(
        NotificationSettings(macos_notification_enabled=True),
        platform_name="darwin",
        runner=lambda args: subprocess.CompletedProcess(
            args, 1, "", "permission denied"
        ),
    )
    failed = failing_sender.send_notification(title="T", body="B")
    assert failed.status == "failed"
    assert failed.reason is not None
    assert "permission denied" in failed.reason

    def _raise_timeout(args: Sequence[str]) -> subprocess.CompletedProcess[str]:
        raise subprocess.TimeoutExpired(cmd=list(args), timeout=5.0)

    timeout_sender = MacOSNotificationSender(
        NotificationSettings(macos_notification_enabled=True),
        platform_name="darwin",
        runner=_raise_timeout,
    )
    timed_out = timeout_sender.send_notification(title="T", body="B")
    assert timed_out.status == "failed"
    assert timed_out.reason == "macos_osascript_timeout"

    def _raise_missing(_args: Sequence[str]) -> subprocess.CompletedProcess[str]:
        raise FileNotFoundError("osascript not found")

    missing_sender = MacOSNotificationSender(
        NotificationSettings(macos_notification_enabled=True),
        platform_name="darwin",
        runner=_raise_missing,
    )
    missing = missing_sender.send_notification(title="T", body="B")
    assert missing.status == "failed"
    assert missing.reason == "macos_osascript_not_found"


def test_email_sender_supports_optional_custom_subject_and_strips_header_newlines() -> (
    None
):
    with patch.object(email_module.smtplib, "SMTP") as smtp:
        server = smtp.return_value.__enter__.return_value
        server.send_message.return_value = {}
        sender = EmailSender(_email_settings())

        assert sender.send("<p>default</p>") is True
        default_msg = server.send_message.call_args.args[0]
        assert default_msg["Subject"] == "Ditto Notification"

        receipt = sender.send_with_receipt(
            "<p>custom</p>",
            subject="[Ditto P0] Wave 1 Failed\r\nBcc: evil@example.test",
        )
        assert receipt.status == "smtp_accepted"
        custom_msg = server.send_message.call_args.args[0]
        assert "\r" not in custom_msg["Subject"]
        assert "\n" not in custom_msg["Subject"]
        assert custom_msg["Subject"].startswith("[Ditto P0] Wave 1 Failed")


def test_alert_manager_legacy_send_alert_never_fails_missing_macos_template(
    tmp_path: Path,
) -> None:
    (tmp_path / "dq_failure_email.j2").write_text("DQ: {{ detail }}", encoding="utf-8")

    macos_calls: list[list[str]] = []
    macos_sender = MacOSNotificationSender(
        NotificationSettings(macos_notification_enabled=True),
        platform_name="darwin",
        runner=lambda args: (
            macos_calls.append(list(args))
            or subprocess.CompletedProcess(args, 0, "", "")
        ),
    )

    with patch.object(email_module.smtplib, "SMTP") as smtp:
        server = smtp.return_value.__enter__.return_value
        server.send_message.return_value = {}
        email_sender = EmailSender(_email_settings())
        manager = AlertManager(
            template_engine=TemplateEngine([tmp_path]),
            senders=[email_sender, macos_sender],
        )

        result = manager.send_alert(
            template="dq_failure",
            context={"detail": "L1 reject"},
            level=NotificationLevel.ERROR,
        )

    assert result == {"email": True}
    assert macos_calls == []


def test_alert_manager_send_direct_supports_dual_channel_p0_and_macos_only_p1(
    tmp_path: Path,
) -> None:
    macos_calls: list[list[str]] = []
    macos_sender = MacOSNotificationSender(
        NotificationSettings(macos_notification_enabled=True),
        platform_name="darwin",
        runner=lambda args: (
            macos_calls.append(list(args))
            or subprocess.CompletedProcess(args, 0, "", "")
        ),
    )

    with patch.object(email_module.smtplib, "SMTP") as smtp:
        server = smtp.return_value.__enter__.return_value
        server.send_message.return_value = {}
        email_sender = EmailSender(_email_settings())
        manager = AlertManager(
            template_engine=TemplateEngine([tmp_path]),
            senders=[macos_sender, email_sender],
        )

        # P0: dual-channel macOS + email
        p0_results = manager.send_direct(
            title="[Ditto P0] Wave 3 Backup Failed",
            subtitle="ops_backup_failure",
            body="Disk free space < 2 GiB",
            level=NotificationLevel.CRITICAL,
            channels=("macos", "email"),
        )
        assert p0_results["macos"] == ChannelDeliveryResult(
            channel="macos",
            ok=True,
            status="sent",
            reason=None,
        )
        assert p0_results["email"] == ChannelDeliveryResult(
            channel="email",
            ok=True,
            status="smtp_accepted",
            reason=None,
        )
        assert len(macos_calls) == 1
        sent_email = server.send_message.call_args.args[0]
        assert sent_email["Subject"] == "[Ditto P0] Wave 3 Backup Failed"

        # P1: macOS only -> email NOT invoked
        p1_results = manager.send_direct(
            title="Wave 2 Signals Ready",
            body="Buy 2 / Sell 1",
            level=NotificationLevel.INFO,
            channels=("macos",),
        )
        assert list(p1_results.keys()) == ["macos"]
        assert p1_results["macos"].ok is True
        assert len(macos_calls) == 2
        assert server.send_message.call_count == 1


@pytest.mark.parametrize(
    ("channel", "expected_status"),
    [
        ("macos", "disabled"),
        ("email", "not_configured"),
    ],
)
def test_alert_manager_send_direct_reports_unconfigured_or_disabled_channels(
    tmp_path: Path,
    channel: str,
    expected_status: str,
) -> None:
    manager = AlertManager(template_engine=TemplateEngine([tmp_path]), senders=[])
    results = manager.send_direct(
        title="Test",
        body="Body",
        level=NotificationLevel.INFO,
        channels=(channel,),
    )
    assert results[channel].ok is False
    assert results[channel].status == expected_status
