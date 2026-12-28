"""Strict HTTP DTOs for 3-source Markets Event Calendar & custom event CRUD."""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from ditto_application.contracts.markets_calendar import (
    CalendarGap,
    CorporateCategory,
    DisclosureStatus,
)
from ditto_kernel.query_clock import QueryPhase
from pydantic import BaseModel, ConfigDict, Field

from ditto_apps.models.system_ops import QueryClockBoundaryResponse
from ditto_apps.models.today import OptionalQueryClockParams

__all__ = [
    "CalendarCustomEventResponse",
    "CalendarDetailQueryParams",
    "CalendarDetailResponse",
    "CalendarEventItemResponse",
    "CalendarPlanProgressResponse",
    "CalendarUnlockBatchResponse",
    "CreateCalendarCustomEventRequest",
    "MarketsCalendarQueryParams",
    "MarketsCalendarResponse",
    "UpdateCalendarCustomEventRequest",
]

_REQUEST_CONFIG = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)
_RESPONSE_CONFIG = ConfigDict(strict=True, frozen=True, from_attributes=True)


class MarketsCalendarQueryParams(OptionalQueryClockParams):
    """HTTP query parameters for ``GET /api/v1/markets/calendar``."""

    start_date: date = Field(description="Inclusive start date (YYYY-MM-DD)")
    end_date: date = Field(description="Inclusive end date (YYYY-MM-DD)")
    account_id: str | None = Field(default=None, min_length=1)
    category: list[str] | None = None
    holdings_only: bool = False


class CalendarDetailQueryParams(BaseModel):
    """Identity of a single disclosure from a specific visible month."""

    model_config = ConfigDict(extra="forbid")
    as_of_date: date
    phase: QueryPhase
    event_date: date
    category: CorporateCategory
    event_id: str = Field(min_length=1, max_length=56)
    lake_generation_id: int = Field(ge=0)


class CalendarUnlockBatchResponse(BaseModel):
    """Source records grouped by announcement and share type."""

    model_config = _RESPONSE_CONFIG
    batch_id: str
    ann_date: date | None
    share_type: str | None
    record_count: int
    float_ratio: float | None


class CalendarDetailResponse(BaseModel):
    """Full text for the selected publication."""

    model_config = _RESPONSE_CONFIG
    event_id: str
    summary: str
    lake_generation_id: int
    unlock_batches: tuple[CalendarUnlockBatchResponse, ...]


class CalendarPlanProgressResponse(BaseModel):
    """Live multi-fill execution progress attached to a calendar holding event."""

    model_config = _RESPONSE_CONFIG

    plan_id: str
    side: Literal["buy", "sell"]
    planned_shares: int
    booked_shares: int
    confirmed_pending_shares: int
    remaining_shares: int
    status: str
    progress_label: str


class CalendarEventItemResponse(BaseModel):
    """Unified 3-source event row returned by ``GET /api/v1/markets/calendar``."""

    model_config = _RESPONSE_CONFIG

    event_id: str
    source: Literal["lake_corporate", "macro_calendar", "custom"]
    category: str
    event_date: date = Field(strict=False)
    days_remaining: int
    title: str
    summary: str
    country: str | None = None
    importance: Literal["high", "medium", "low"] = "medium"
    instrument_id: int | None = None
    ticker: str | None = None
    instrument_name: str | None = None
    ann_date: date | None = Field(default=None, strict=False)
    holding_alert_status: Literal["holding", "exiting", "exited", "none", "unknown"] = (
        "none"
    )
    holding_alert_active: bool | None = False
    current_shares: int | None = 0
    cash_div_per_share: float | None = None
    estimated_dividend_payout: float | None = None
    float_share: float | None = None
    float_ratio: float | None = None
    estimated_unlock_value_cny: float | None = None
    plan_progress: CalendarPlanProgressResponse | None = None
    notes: str = ""
    editable: bool = False
    source_group: str | None = None
    disclosure_status: DisclosureStatus = "disclosure"
    has_full_summary: bool = False


class MarketsCalendarResponse(BaseModel):
    """Aggregated 3-source Markets Event Calendar response."""

    model_config = _RESPONSE_CONFIG

    start_date: date = Field(strict=False)
    end_date: date = Field(strict=False)
    clock: QueryClockBoundaryResponse
    events: tuple[CalendarEventItemResponse, ...]
    active_holding_alert_count: int | None
    exited_holding_event_count: int | None
    unavailable_sources: tuple[CalendarGap, ...]
    lake_generation_id: int


class CreateCalendarCustomEventRequest(BaseModel):
    """Create a user-authored personal calendar event."""

    model_config = _REQUEST_CONFIG

    event_id: str | None = Field(default=None, min_length=1, max_length=128)
    event_date: str = Field(min_length=10, max_length=10)
    title: str = Field(min_length=1, max_length=256)
    category: str = Field(default="personal", min_length=1, max_length=64)
    instrument_id: int | None = Field(default=None, gt=0)
    notes: str = Field(default="", max_length=2000)


class UpdateCalendarCustomEventRequest(BaseModel):
    """Update an existing personal calendar event."""

    model_config = _REQUEST_CONFIG

    event_date: str | None = Field(default=None, min_length=10, max_length=10)
    title: str | None = Field(default=None, min_length=1, max_length=256)
    category: str | None = Field(default=None, min_length=1, max_length=64)
    instrument_id: int | None = Field(default=None, gt=0)
    clear_instrument_id: bool = False
    notes: str | None = Field(default=None, max_length=2000)


class CalendarCustomEventResponse(BaseModel):
    """Persisted personal calendar event row."""

    model_config = _RESPONSE_CONFIG

    event_id: str
    event_date: str
    title: str
    category: str
    instrument_id: int | None
    notes: str
    created_at: datetime = Field(strict=False)
    updated_at: datetime = Field(strict=False)
