"""ASGI integration tests for /api/v1/system/alerts/* preferences and test dispatch."""

from __future__ import annotations

import subprocess
from pathlib import Path
from unittest.mock import patch

import ditto_platform.services.notification.channels.email as email_module
import pytest
from dishka import Provider, Scope, make_async_container, provide
from dishka.integrations.fastapi import setup_dishka
from ditto_application.processes.alerts import (
    AlertManagerTransport,
    TieredAlertService,
)
from ditto_apps.openapi_contract import create_openapi_app
from ditto_apps.registry.container import make_app_container
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_platform.foundation.storage.workstation_backup import (
    WorkstationBackupService,
)
from ditto_platform.services.notification import (
    AlertManager,
    EmailSender,
    MacOSNotificationSender,
    NotificationSettings,
    TemplateEngine,
)
from fastapi.testclient import TestClient


def _build_alerts_client(
    tmp_path: Path,
    *,
    email_to: str = "ops@example.test",
    macos_enabled: bool = True,
) -> tuple[TestClient, list[list[str]], LakeCatalogStore]:
    store = LakeCatalogStore(tmp_path / "state")
    macos_calls: list[list[str]] = []
    settings = NotificationSettings(
        macos_notification_enabled=macos_enabled,
        email_smtp_host="smtp.invalid",
        email_smtp_port=2525,
        email_from="ditto@example.test",
        email_to=email_to,
    )
    senders = []
    if macos_enabled:
        senders.append(
            MacOSNotificationSender(
                settings,
                platform_name="darwin",
                runner=lambda args: (
                    macos_calls.append(list(args))
                    or subprocess.CompletedProcess(args, 0, "", "")
                ),
            )
        )
    if email_to:
        senders.append(EmailSender(settings))

    manager = AlertManager(TemplateEngine([tmp_path]), senders)
    alert_service = TieredAlertService(
        catalog_store=store,
        transport=AlertManagerTransport(manager, platform_name="darwin"),
    )

    class _AlertsOverrideProvider(Provider):
        scope = Scope.APP

        @provide
        def provide_alert_service(self) -> TieredAlertService:
            return alert_service

    app = create_openapi_app(include_debug=False)
    container = make_async_container(_AlertsOverrideProvider())
    setup_dishka(container=container, app=app)
    return TestClient(app), macos_calls, store


@pytest.mark.integration
def test_system_alerts_openapi_operations_and_maturity() -> None:
    schema = create_openapi_app(include_debug=False).openapi()
    paths = schema["paths"]

    assert "/api/v1/system/alerts/preferences" in paths
    assert "/api/v1/system/alerts/test" in paths
    get_op = paths["/api/v1/system/alerts/preferences"]["get"]
    put_op = paths["/api/v1/system/alerts/preferences"]["put"]
    post_op = paths["/api/v1/system/alerts/test"]["post"]

    assert get_op["operationId"] == "system_get_alert_preferences"
    assert put_op["operationId"] == "system_update_alert_preferences"
    assert post_op["operationId"] == "system_send_test_alert"
    assert get_op["x-ditto-maturity"] == "infrastructure"
    assert put_op["x-ditto-maturity"] == "infrastructure"
    assert post_op["x-ditto-maturity"] == "infrastructure"


@pytest.mark.integration
def test_system_alerts_preferences_get_put_and_validation(tmp_path: Path) -> None:
    client, _macos_calls, _store = _build_alerts_client(tmp_path)

    # 1. GET returns 9 Q11 rules with channel readiness
    get_res = client.get("/api/v1/system/alerts/preferences")
    assert get_res.status_code == 200, get_res.text
    payload = get_res.json()["data"]
    assert payload["channels"] == {
        "macos_available": True,
        "macos_enabled": True,
        "email_configured": True,
    }
    rules = {r["rule_key"]: r for r in payload["rules"]}
    assert len(rules) == 14
    assert rules["ops_calendar_hole_detected"]["tier"] == "P0"
    assert rules["ops_historical_tamper_blocked"]["tier"] == "P0"
    assert rules["decision_strategy_partial_hold"]["tier"] == "P1"
    assert rules["ops_wave_failure"]["tier"] == "P0"
    assert rules["ops_wave_failure"]["macos_enabled"] is True
    assert rules["ops_wave_failure"]["email_enabled"] is True
    assert rules["decision_wave2_signals_ready"]["tier"] == "P1"
    assert rules["decision_wave2_signals_ready"]["macos_enabled"] is True
    assert rules["decision_wave2_signals_ready"]["email_enabled"] is False

    # 2. PUT updates rules and persists in ditto.sqlite
    put_res = client.put(
        "/api/v1/system/alerts/preferences",
        json={
            "rules": [
                {
                    "rule_key": "decision_wave2_signals_ready",
                    "enabled": True,
                    "macos_enabled": True,
                    "email_enabled": True,
                    "cooldown_minutes": 0,
                },
                {
                    "rule_key": "ops_dq_severe",
                    "enabled": False,
                    "macos_enabled": True,
                    "email_enabled": True,
                    "cooldown_minutes": 45,
                },
            ]
        },
    )
    assert put_res.status_code == 200, put_res.text
    updated_rules = {r["rule_key"]: r for r in put_res.json()["data"]["rules"]}
    assert updated_rules["decision_wave2_signals_ready"]["email_enabled"] is True
    assert updated_rules["decision_wave2_signals_ready"]["updated_at"] is not None
    assert updated_rules["ops_dq_severe"]["enabled"] is False
    assert updated_rules["ops_dq_severe"]["cooldown_minutes"] == 45

    # Re-read via GET confirms durable SQLite persistence
    reread = client.get("/api/v1/system/alerts/preferences").json()["data"]
    reread_rules = {r["rule_key"]: r for r in reread["rules"]}
    assert reread_rules["decision_wave2_signals_ready"]["email_enabled"] is True
    assert reread_rules["ops_dq_severe"]["enabled"] is False

    # 3. Unknown rule_key -> HTTP 422 fail-closed
    bad_rule = client.put(
        "/api/v1/system/alerts/preferences",
        json={
            "rules": [
                {
                    "rule_key": "not_a_real_rule",
                    "enabled": True,
                    "macos_enabled": True,
                    "email_enabled": False,
                    "cooldown_minutes": 0,
                }
            ]
        },
    )
    assert bad_rule.status_code == 422

    # 4. Out-of-range cooldown_minutes -> HTTP 422
    bad_cooldown = client.put(
        "/api/v1/system/alerts/preferences",
        json={
            "rules": [
                {
                    "rule_key": "ops_wave_failure",
                    "enabled": True,
                    "macos_enabled": True,
                    "email_enabled": True,
                    "cooldown_minutes": -5,
                }
            ]
        },
    )
    assert bad_cooldown.status_code == 422


@pytest.mark.integration
def test_system_alerts_test_endpoint_supports_macos_email_and_both(
    tmp_path: Path,
) -> None:
    client, macos_calls, store = _build_alerts_client(tmp_path)

    with patch.object(email_module.smtplib, "SMTP") as smtp:
        server = smtp.return_value.__enter__.return_value
        server.send_message.return_value = {}

        # 1. macOS only
        res_macos = client.post(
            "/api/v1/system/alerts/test",
            json={"channel": "macos", "title": "Ping macOS", "body": "Hello macOS"},
        )
        assert res_macos.status_code == 200, res_macos.text
        data_macos = res_macos.json()["data"]
        assert data_macos["ok"] is True
        assert data_macos["requested_channel"] == "macos"
        assert data_macos["results"] == [
            {"channel": "macos", "ok": True, "status": "sent", "reason": None}
        ]
        assert len(macos_calls) == 1
        assert server.send_message.call_count == 0

        # 2. Email only
        res_email = client.post(
            "/api/v1/system/alerts/test",
            json={"channel": "email", "title": "Ping Email", "body": "Hello Email"},
        )
        assert res_email.status_code == 200, res_email.text
        data_email = res_email.json()["data"]
        assert data_email["ok"] is True
        assert data_email["results"] == [
            {
                "channel": "email",
                "ok": True,
                "status": "smtp_accepted",
                "reason": None,
            }
        ]
        assert len(macos_calls) == 1
        assert server.send_message.call_count == 1

        # 3. Both channels
        res_both = client.post(
            "/api/v1/system/alerts/test",
            json={"channel": "both"},
        )
        assert res_both.status_code == 200, res_both.text
        data_both = res_both.json()["data"]
        assert data_both["ok"] is True
        assert [r["channel"] for r in data_both["results"]] == ["macos", "email"]
        assert len(macos_calls) == 2
        assert server.send_message.call_count == 2

    # All 4 channel attempts persisted in alert_dispatch_log
    assert len(store.list_alert_dispatch_log(rule_key="system_test_alert")) == 4

    # 4. Partial failure when email is unconfigured
    no_email_client, _, _ = _build_alerts_client(tmp_path / "no_email", email_to="")
    res_partial = no_email_client.post(
        "/api/v1/system/alerts/test",
        json={"channel": "both"},
    )
    assert res_partial.status_code == 200
    partial = res_partial.json()["data"]
    assert partial["ok"] is False
    by_ch = {item["channel"]: item for item in partial["results"]}
    assert by_ch["macos"]["status"] == "sent"
    assert by_ch["email"]["status"] == "not_configured"


@pytest.mark.integration
def test_real_app_container_resolves_tiered_alert_service_and_backup_alert_callback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Real composition root wires TieredAlertService and backup on_failure_alert."""
    monkeypatch.setenv("DITTO_ENV", "testing")
    monkeypatch.setenv("DITTO_STATE_ROOT", str(tmp_path / "state_root"))
    monkeypatch.setenv("DITTO_CONFIG_ROOT", str(tmp_path / "config_root"))
    monkeypatch.setenv("DITTO_CACHE_ROOT", str(tmp_path / "cache_root"))
    monkeypatch.setenv("PYTHON_KEYRING_BACKEND", "keyring.backends.null.Keyring")
    (tmp_path / "config_root").mkdir(parents=True, exist_ok=True)

    container = make_app_container()
    try:
        alert_service = container.get(TieredAlertService)
        backup_service = container.get(WorkstationBackupService)
        assert isinstance(alert_service, TieredAlertService)
        assert backup_service._on_failure_alert is not None
    finally:
        container.close()
