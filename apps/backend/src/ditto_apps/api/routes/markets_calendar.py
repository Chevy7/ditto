"""HTTP routes for 3-source Markets Event Calendar & personal calendar CRUD."""

from __future__ import annotations

import asyncio
from typing import Annotated, Never

from dishka import FromComponent
from dishka.integrations.fastapi import inject
from ditto_application.exceptions import (
    AppCommandError,
    AppError,
    AppNotFoundError,
    AppQueryError,
)
from ditto_application.processes.markets.calendar_workspace import (
    CreateCalendarCustomEventCommand,
    MarketsCalendarService,
    UpdateCalendarCustomEventCommand,
)
from fastapi import APIRouter, Path, Query, status

from ditto_apps.api.errors import NotFoundError, UnprocessableEntityError
from ditto_apps.models.common import APIResponse
from ditto_apps.models.markets_calendar import (
    CalendarCustomEventResponse,
    CalendarEventItemResponse,
    CalendarPlanProgressResponse,
    CreateCalendarCustomEventRequest,
    DeleteCalendarCustomEventResponse,
    MarketsCalendarQueryParams,
    MarketsCalendarResponse,
    UpdateCalendarCustomEventRequest,
)
from ditto_apps.models.system_ops import QueryClockBoundaryResponse

__all__ = ["router"]

router = APIRouter(prefix="/markets/calendar", tags=["markets"])


def _raise_calendar_error(exc: Exception) -> Never:
    if isinstance(exc, AppNotFoundError):
        raise NotFoundError(str(exc)) from exc
    code = (
        str(exc.details.get("code", "MARKETS_CALENDAR_INVALID"))
        if isinstance(exc, (AppCommandError, AppQueryError))
        else "MARKETS_CALENDAR_INVALID"
    )
    raise UnprocessableEntityError(str(exc), error_code=code) from exc


@router.get(
    "",
    response_model=APIResponse[MarketsCalendarResponse],
    operation_id="markets_get_calendar",
)
@inject
async def get_markets_calendar(
    query: Annotated[MarketsCalendarQueryParams, Query()],
    service: Annotated[MarketsCalendarService, FromComponent()],
) -> APIResponse[MarketsCalendarResponse]:
    """Aggregate PIT Lake v2 corporate, annual macro & personal calendar events."""
    try:
        view = await asyncio.to_thread(
            service.get_calendar,
            start_date=query.start_date,
            end_date=query.end_date,
            clock=query.to_query_clock(),
            account_id=query.account_id,
            categories=tuple(query.category) if query.category is not None else None,
            holdings_only=query.holdings_only,
        )
    except (AppError, ValueError) as exc:
        _raise_calendar_error(exc)

    return APIResponse(
        data=MarketsCalendarResponse(
            start_date=view.start_date,
            end_date=view.end_date,
            clock=QueryClockBoundaryResponse(
                as_of_date=view.clock.as_of_date.isoformat(),
                phase=view.clock.phase,
            ),
            events=tuple(
                CalendarEventItemResponse(
                    event_id=ev.event_id,
                    source=ev.source,
                    category=ev.category,
                    event_date=ev.event_date,
                    days_remaining=ev.days_remaining,
                    title=ev.title,
                    summary=ev.summary,
                    country=ev.country,
                    importance=ev.importance,
                    instrument_id=ev.instrument_id,
                    ticker=ev.ts_code,
                    instrument_name=ev.instrument_name,
                    ann_date=ev.ann_date,
                    holding_alert_status=ev.holding_alert_status,
                    holding_alert_active=ev.holding_alert_active,
                    current_shares=ev.current_shares,
                    cash_div_per_share=ev.cash_div_per_share,
                    estimated_dividend_payout=ev.estimated_dividend_payout,
                    float_share=ev.float_share,
                    float_ratio=ev.float_ratio,
                    estimated_unlock_value_cny=ev.estimated_unlock_value_cny,
                    plan_progress=(
                        CalendarPlanProgressResponse.model_validate(ev.plan_progress)
                        if ev.plan_progress is not None
                        else None
                    ),
                    notes=ev.notes,
                    editable=ev.editable,
                )
                for ev in view.events
            ),
            active_holding_alert_count=view.active_holding_alert_count,
            exited_holding_event_count=view.exited_holding_event_count,
        ),
        read_semantics="pit_asof",
    )


@router.post(
    "/events",
    response_model=APIResponse[CalendarCustomEventResponse],
    status_code=status.HTTP_201_CREATED,
    operation_id="markets_create_calendar_event",
)
@inject
async def create_calendar_custom_event(
    body: CreateCalendarCustomEventRequest,
    service: Annotated[MarketsCalendarService, FromComponent()],
) -> APIResponse[CalendarCustomEventResponse]:
    """Create a user-authored personal calendar event in workstation.sqlite."""
    try:
        saved = await asyncio.to_thread(
            service.create_custom_event,
            CreateCalendarCustomEventCommand(
                event_id=body.event_id,
                event_date=body.event_date,
                title=body.title,
                category=body.category,
                instrument_id=body.instrument_id,
                notes=body.notes,
            ),
        )
    except (AppError, ValueError) as exc:
        _raise_calendar_error(exc)
    return APIResponse(data=CalendarCustomEventResponse.model_validate(saved))


@router.put(
    "/events/{event_id}",
    response_model=APIResponse[CalendarCustomEventResponse],
    operation_id="markets_update_calendar_event",
)
@inject
async def update_calendar_custom_event(
    event_id: Annotated[str, Path(min_length=1)],
    body: UpdateCalendarCustomEventRequest,
    service: Annotated[MarketsCalendarService, FromComponent()],
) -> APIResponse[CalendarCustomEventResponse]:
    """Update an existing personal calendar event."""
    try:
        saved = await asyncio.to_thread(
            service.update_custom_event,
            event_id,
            UpdateCalendarCustomEventCommand(
                event_date=body.event_date,
                title=body.title,
                category=body.category,
                instrument_id=body.instrument_id,
                clear_instrument_id=body.clear_instrument_id,
                notes=body.notes,
            ),
        )
    except (AppError, ValueError) as exc:
        _raise_calendar_error(exc)
    return APIResponse(data=CalendarCustomEventResponse.model_validate(saved))


@router.delete(
    "/events/{event_id}",
    response_model=APIResponse[DeleteCalendarCustomEventResponse],
    operation_id="markets_delete_calendar_event",
)
@inject
async def delete_calendar_custom_event(
    event_id: Annotated[str, Path(min_length=1)],
    service: Annotated[MarketsCalendarService, FromComponent()],
) -> APIResponse[DeleteCalendarCustomEventResponse]:
    """Delete a personal calendar event."""
    try:
        deleted = await asyncio.to_thread(service.delete_custom_event, event_id)
    except (AppError, ValueError) as exc:
        _raise_calendar_error(exc)
    return APIResponse(
        data=DeleteCalendarCustomEventResponse(event_id=event_id, deleted=deleted)
    )
