"""Pydantic request/response models for /api/v1/system/alerts/* endpoints."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

__all__ = [
    "AlertChannelDeliveryResultResponse",
    "AlertChannelReadinessResponse",
    "AlertPreferencesResponse",
    "AlertPreferencesUpdateRequest",
    "AlertRulePreferenceResponse",
    "AlertRulePreferenceUpdateItem",
    "TestAlertRequest",
    "TestAlertResponse",
]


class AlertChannelReadinessResponse(BaseModel):
    """Availability status of Ditto's primary notification channels."""

    model_config = ConfigDict(strict=True)

    macos_available: bool
    macos_enabled: bool
    email_configured: bool


class AlertRulePreferenceResponse(BaseModel):
    """Persisted or default routing preference for one Q11 alert rule."""

    model_config = ConfigDict(strict=True)

    rule_key: str
    tier: Literal["P0", "P1"]
    dedup_mode: Literal["cooldown", "once_per_day"]
    label: str
    description: str
    enabled: bool
    macos_enabled: bool
    email_enabled: bool
    cooldown_minutes: int
    updated_at: str | None = None


class AlertPreferencesResponse(BaseModel):
    """Full alert rule preferences snapshot and channel readiness."""

    model_config = ConfigDict(strict=True)

    channels: AlertChannelReadinessResponse
    rules: list[AlertRulePreferenceResponse]


class AlertRulePreferenceUpdateItem(BaseModel):
    """Single rule preference update entry."""

    model_config = ConfigDict(extra="forbid")

    rule_key: str = Field(min_length=1, description="Canonical Q11 alert rule key")
    enabled: bool
    macos_enabled: bool
    email_enabled: bool
    cooldown_minutes: int = Field(
        default=0,
        ge=0,
        le=1440,
        description="Cooldown window in minutes for anti-storm dedup (0..1440)",
    )


class AlertPreferencesUpdateRequest(BaseModel):
    """Request body for ``PUT /api/v1/system/alerts/preferences``."""

    model_config = ConfigDict(extra="forbid")

    rules: list[AlertRulePreferenceUpdateItem] = Field(
        min_length=1,
        description="One or more Q11 alert rule preferences to persist",
    )


class TestAlertRequest(BaseModel):
    """Request body for ``POST /api/v1/system/alerts/test``."""

    model_config = ConfigDict(extra="forbid")

    channel: Literal["macos", "email", "both"] = Field(
        default="both",
        description="Target notification channel(s) to verify connectivity",
    )
    title: str | None = Field(
        default=None,
        max_length=160,
        description="Optional custom test notification title",
    )
    body: str | None = Field(
        default=None,
        max_length=500,
        description="Optional custom test notification body",
    )


class AlertChannelDeliveryResultResponse(BaseModel):
    """Per-channel delivery outcome returned by test alert dispatch."""

    model_config = ConfigDict(strict=True)

    channel: str
    ok: bool
    status: Literal[
        "sent",
        "smtp_accepted",
        "pending_confirmation",
        "disabled",
        "not_configured",
        "unsupported_platform",
        "failed",
    ]
    reason: str | None = None


class TestAlertResponse(BaseModel):
    """Structured delivery receipt for ``POST /api/v1/system/alerts/test``."""

    model_config = ConfigDict(strict=True)

    ok: bool
    requested_channel: Literal["macos", "email", "both"]
    results: list[AlertChannelDeliveryResultResponse]
    sent_at: str
