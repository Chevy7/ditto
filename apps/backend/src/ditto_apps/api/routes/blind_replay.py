"""HTTP routes for Anti-Peeking Blind Replay Training Camp."""

from __future__ import annotations

import asyncio
from typing import Annotated, Never

from dishka import FromComponent
from dishka.integrations.fastapi import inject
from ditto_application.contracts.research_workspace import AppBlindReplayBar
from ditto_application.exceptions import (
    AppCommandError,
    AppConflictError,
    AppError,
    AppNotFoundError,
)
from ditto_application.processes.research.workspace import (
    BlindReplaySessionDetailView,
    CreateBlindReplaySessionCommand,
    LockBlindReplayCommand,
    ResearchWorkspaceService,
    StepBlindReplayCommand,
)
from fastapi import APIRouter, Path, Query, status

from ditto_apps.api.errors import (
    ConflictError,
    NotFoundError,
    UnprocessableEntityError,
)
from ditto_apps.models.blind_replay import (
    BlindReplayBarResponse,
    BlindReplayLockedDecisionResponse,
    BlindReplayOutcomeResponse,
    BlindReplaySessionDetailResponse,
    BlindReplaySessionListResponse,
    BlindReplaySessionSummaryResponse,
    BlindReplayStepViewResponse,
    CreateBlindReplaySessionRequest,
    LockBlindReplayRequest,
    StepBlindReplayRequest,
)
from ditto_apps.models.common import APIResponse
from ditto_apps.models.unit_normalization import pct_to_rate_required

__all__ = ["router"]

router = APIRouter(prefix="/portfolio/reviews/blind-replay", tags=["portfolio"])


def _raise_blind_replay_error(exc: Exception) -> Never:
    if isinstance(exc, AppNotFoundError):
        raise NotFoundError(str(exc)) from exc
    if isinstance(exc, AppConflictError):
        code = str(exc.details.get("code", "BLIND_REPLAY_CONFLICT"))
        raise ConflictError(str(exc), error_code=code) from exc
    code = (
        str(exc.details.get("code", "BLIND_REPLAY_INVALID"))
        if isinstance(exc, AppCommandError)
        else "BLIND_REPLAY_INVALID"
    )
    raise UnprocessableEntityError(str(exc), error_code=code) from exc


def _serialize_detail(
    view: BlindReplaySessionDetailView,
) -> BlindReplaySessionDetailResponse:
    sv = view.step_view
    # Defense-in-depth anti-peeking guard at HTTP serialization boundary.
    safe_visible = tuple(
        BlindReplayBarResponse.model_validate(b)
        for b in sv.visible_bars
        if b.bar_index <= sv.current_step
    )
    safe_outcome = (
        BlindReplayOutcomeResponse(
            decision_step=sv.revealed_outcome.decision_step,
            decision_price=sv.revealed_outcome.decision_price,
            final_price=sv.revealed_outcome.final_price,
            max_favorable_price=sv.revealed_outcome.max_favorable_price,
            max_adverse_price=sv.revealed_outcome.max_adverse_price,
            subsequent_return_rate=pct_to_rate_required(
                sv.revealed_outcome.subsequent_return_pct
            ),
            action_return_rate=pct_to_rate_required(
                sv.revealed_outcome.action_return_pct
            ),
            future_bars=tuple(
                BlindReplayBarResponse.model_validate(fb)
                for fb in sv.revealed_outcome.future_bars
            ),
        )
        if sv.is_locked and sv.revealed_outcome is not None
        else None
    )
    return BlindReplaySessionDetailResponse(
        session_id=view.session_id,
        account_id=view.account_id,
        trade_ref=view.trade_ref,
        instrument_id=view.instrument_id,
        entry_bar_index=view.entry_bar_index,
        step_drafts=view.step_drafts,
        judgment_caliber=view.judgment_caliber,
        step_view=BlindReplayStepViewResponse(
            current_step=sv.current_step,
            total_bars=sv.total_bars,
            replay_seen_watermark=sv.replay_seen_watermark,
            attempt_number=sv.attempt_number,
            preview_caliber=sv.preview_caliber,
            visible_bars=safe_visible,
            is_locked=sv.is_locked,
            locked_decision=(
                BlindReplayLockedDecisionResponse.model_validate(sv.locked_decision)
                if sv.locked_decision is not None
                else None
            ),
            revealed_outcome=safe_outcome,
        ),
        created_at=view.created_at,
        updated_at=view.updated_at,
    )


@router.get(
    "/sessions",
    response_model=APIResponse[BlindReplaySessionListResponse],
    operation_id="portfolio_review_list_blind_replay_sessions",
)
@inject
async def list_blind_replay_sessions(
    service: Annotated[ResearchWorkspaceService, FromComponent()],
    account_id: Annotated[str | None, Query(min_length=1)] = None,
    instrument_id: Annotated[int | None, Query(gt=0)] = None,
) -> APIResponse[BlindReplaySessionListResponse]:
    """List blind replay session summaries without exposing future bars or outcomes."""
    rows = await asyncio.to_thread(
        service.list_blind_replay_sessions,
        account_id=account_id,
        instrument_id=instrument_id,
    )
    return APIResponse(
        data=BlindReplaySessionListResponse(
            sessions=tuple(
                BlindReplaySessionSummaryResponse.model_validate(r) for r in rows
            )
        ),
        read_semantics="latest_available",
    )


@router.post(
    "/sessions",
    response_model=APIResponse[BlindReplaySessionDetailResponse],
    status_code=status.HTTP_201_CREATED,
    operation_id="portfolio_review_create_blind_replay_session",
)
@inject
async def create_blind_replay_session(
    body: CreateBlindReplaySessionRequest,
    service: Annotated[ResearchWorkspaceService, FromComponent()],
) -> APIResponse[BlindReplaySessionDetailResponse]:
    """Create a blind replay session strictly returning bars <= entry_bar_index."""
    try:
        view = await asyncio.to_thread(
            service.create_blind_replay_session,
            CreateBlindReplaySessionCommand(
                session_id=body.session_id,
                account_id=body.account_id,
                trade_ref=body.trade_ref,
                instrument_id=body.instrument_id,
                entry_bar_index=body.entry_bar_index,
                bars=(
                    tuple(
                        AppBlindReplayBar(
                            bar_index=b.bar_index,
                            timestamp=b.timestamp,
                            open=b.open,
                            high=b.high,
                            low=b.low,
                            close=b.close,
                            volume=b.volume,
                        )
                        for b in body.bars
                    )
                    if body.bars is not None
                    else None
                ),
                start_date=body.start_date,
                end_date=body.end_date,
                as_of_date=body.as_of_date,
            ),
        )
    except (AppError, ValueError) as exc:
        _raise_blind_replay_error(exc)
    return APIResponse(data=_serialize_detail(view))


@router.post(
    "/sessions/{session_id}/step",
    response_model=APIResponse[BlindReplaySessionDetailResponse],
    operation_id="portfolio_review_step_blind_replay_session",
)
@inject
async def step_blind_replay_session(
    session_id: Annotated[str, Path(min_length=1)],
    body: StepBlindReplayRequest,
    service: Annotated[ResearchWorkspaceService, FromComponent()],
) -> APIResponse[BlindReplaySessionDetailResponse]:
    """Step forward/rewind blind replay cursor; never leaks future bars before lock."""
    try:
        view = await asyncio.to_thread(
            service.step_blind_replay_session,
            session_id,
            StepBlindReplayCommand(
                requested_step=body.requested_step,
                draft_action=body.draft_action,
                draft_note=body.draft_note,
                draft_step_index=body.draft_step_index,
            ),
        )
    except (AppError, ValueError) as exc:
        _raise_blind_replay_error(exc)
    return APIResponse(data=_serialize_detail(view))


@router.post(
    "/sessions/{session_id}/lock",
    response_model=APIResponse[BlindReplaySessionDetailResponse],
    operation_id="portfolio_review_lock_blind_replay_session",
)
@inject
async def lock_blind_replay_session(
    session_id: Annotated[str, Path(min_length=1)],
    body: LockBlindReplayRequest,
    service: Annotated[ResearchWorkspaceService, FromComponent()],
) -> APIResponse[BlindReplaySessionDetailResponse]:
    """Lock blind replay decision, record judgment_caliber, and reveal outcome."""
    try:
        view = await asyncio.to_thread(
            service.lock_blind_replay_session,
            session_id,
            LockBlindReplayCommand(
                decision_step=body.decision_step,
                action=body.action,
                rationale=body.rationale,
            ),
        )
    except (AppError, ValueError) as exc:
        _raise_blind_replay_error(exc)
    return APIResponse(data=_serialize_detail(view))


@router.post(
    "/sessions/{session_id}/retry",
    response_model=APIResponse[BlindReplaySessionDetailResponse],
    operation_id="portfolio_review_retry_blind_replay_session",
)
@inject
async def retry_blind_replay_session(
    session_id: Annotated[str, Path(min_length=1)],
    service: Annotated[ResearchWorkspaceService, FromComponent()],
) -> APIResponse[BlindReplaySessionDetailResponse]:
    """Reset decision lock and mark subsequent attempt as retry_practice."""
    try:
        view = await asyncio.to_thread(service.retry_blind_replay_session, session_id)
    except (AppError, ValueError) as exc:
        _raise_blind_replay_error(exc)
    return APIResponse(data=_serialize_detail(view))
