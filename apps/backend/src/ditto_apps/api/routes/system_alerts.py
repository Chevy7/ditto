"""System Alerts HTTP routes (Q11 macOS + email tiered alert preferences & testing)."""

from __future__ import annotations

import asyncio
from typing import Annotated

from dishka import FromComponent
from dishka.integrations.fastapi import inject
from ditto_application.exceptions import AppProcessError
from ditto_application.processes.alerts import (
    AlertPreferencesSnapshot,
    AlertPreferenceUpdateItem,
    TieredAlertService,
)
from fastapi import APIRouter

from ditto_apps.api.errors import UnprocessableEntityError
from ditto_apps.models.envelope import APIResponse
from ditto_apps.models.system_alerts import (
    AlertChannelDeliveryResultResponse,
    AlertChannelReadinessResponse,
    AlertPreferencesResponse,
    AlertPreferencesUpdateRequest,
    AlertRulePreferenceResponse,
    TestAlertRequest,
    TestAlertResponse,
)

__all__ = ["router"]

router = APIRouter(prefix="/system/alerts", tags=["system"])


def _to_preferences_response(
    snapshot: AlertPreferencesSnapshot,
) -> AlertPreferencesResponse:
    return AlertPreferencesResponse(
        channels=AlertChannelReadinessResponse(
            macos_available=snapshot.channels.macos_available,
            macos_enabled=snapshot.channels.macos_enabled,
            email_configured=snapshot.channels.email_configured,
        ),
        rules=[
            AlertRulePreferenceResponse(
                rule_key=rule.rule_key,
                tier=rule.tier,
                dedup_mode=rule.dedup_mode,
                label=rule.label,
                description=rule.description,
                enabled=rule.enabled,
                macos_enabled=rule.macos_enabled,
                email_enabled=rule.email_enabled,
                cooldown_minutes=rule.cooldown_minutes,
                updated_at=rule.updated_at,
            )
            for rule in snapshot.rules
        ],
    )


@router.get(
    "/preferences",
    response_model=APIResponse[AlertPreferencesResponse],
    operation_id="system_get_alert_preferences",
)
@inject
async def get_alert_preferences(
    alert_service: Annotated[TieredAlertService, FromComponent()],
) -> APIResponse[AlertPreferencesResponse]:
    """Read Q11 macOS + email tiered alert preferences and channel readiness."""
    snapshot = await asyncio.to_thread(alert_service.get_preferences)
    return APIResponse(
        data=_to_preferences_response(snapshot),
        read_semantics="latest_available",
    )


@router.put(
    "/preferences",
    response_model=APIResponse[AlertPreferencesResponse],
    operation_id="system_update_alert_preferences",
)
@inject
async def update_alert_preferences(
    body: AlertPreferencesUpdateRequest,
    alert_service: Annotated[TieredAlertService, FromComponent()],
) -> APIResponse[AlertPreferencesResponse]:
    """Persist per-rule macOS/email toggles and cooldowns in workstation.sqlite."""
    updates = [
        AlertPreferenceUpdateItem(
            rule_key=item.rule_key,
            enabled=item.enabled,
            macos_enabled=item.macos_enabled,
            email_enabled=item.email_enabled,
            cooldown_minutes=item.cooldown_minutes,
        )
        for item in body.rules
    ]
    try:
        snapshot = await asyncio.to_thread(alert_service.update_preferences, updates)
    except AppProcessError as exc:
        raw_code = exc.details.get("code")
        error_code = (
            raw_code
            if isinstance(raw_code, str) and raw_code
            else "ALERT_PREFERENCES_INVALID"
        )
        raise UnprocessableEntityError(
            str(exc),
            error_code=error_code,
        ) from exc
    return APIResponse(
        data=_to_preferences_response(snapshot),
        read_semantics="latest_available",
    )


@router.post(
    "/test",
    response_model=APIResponse[TestAlertResponse],
    operation_id="system_send_test_alert",
)
@inject
async def send_test_alert(
    body: TestAlertRequest,
    alert_service: Annotated[TieredAlertService, FromComponent()],
) -> APIResponse[TestAlertResponse]:
    """Send a test notification to macOS, email, or both with per-channel status."""
    receipt = await asyncio.to_thread(
        alert_service.send_test_alert,
        body.channel,
        title=body.title,
        body=body.body,
    )
    return APIResponse(
        data=TestAlertResponse(
            ok=receipt.ok,
            requested_channel=receipt.requested_channel,
            results=[
                AlertChannelDeliveryResultResponse(
                    channel=item.channel,
                    ok=item.ok,
                    status=item.status,
                    reason=item.reason,
                )
                for item in receipt.results
            ],
            sent_at=receipt.sent_at,
        )
    )
