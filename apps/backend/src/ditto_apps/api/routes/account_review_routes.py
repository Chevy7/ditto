"""Saved account period review record and reopen routes."""

from __future__ import annotations

import asyncio
from typing import Annotated, Never

from dishka import FromComponent
from dishka.integrations.fastapi import inject
from ditto_application.exceptions import AppCommandError, AppQueryError
from ditto_application.processes.portfolio.record_account_review import (
    RecordAccountPeriodReview,
    RecordAccountPeriodReviewRequest,
)
from ditto_application.queries.account_reviews import (
    AccountPeriodReviewQueryService,
)
from fastapi import APIRouter, Path, Query, status

from ditto_apps.api.errors import NotFoundError, UnprocessableEntityError
from ditto_apps.models.account_review import (
    AccountReviewResponse,
    AccountReviewSummaryResponse,
    CreateAccountReviewRequest,
)
from ditto_apps.models.common import APIResponse

router = APIRouter(prefix="/portfolio/reviews", tags=["portfolio"])


@router.post(
    "",
    response_model=APIResponse[AccountReviewResponse],
    status_code=status.HTTP_201_CREATED,
    operation_id="portfolio_record_account_review",
)
@inject
async def record_account_review(
    body: CreateAccountReviewRequest,
    process: Annotated[RecordAccountPeriodReview, FromComponent()],
) -> APIResponse[AccountReviewResponse]:
    """Append one immutable review bound to an exact account window."""
    try:
        view = await asyncio.to_thread(
            process.record,
            RecordAccountPeriodReviewRequest(
                account_kind=body.account_kind,
                account_id=body.account_id,
                start_date=body.start_date.isoformat(),
                end_date=body.end_date.isoformat(),
                judgment=body.judgment,
                deviation=body.deviation,
                improvement=body.improvement,
                evidence_ids=body.evidence_ids,
                session_id=body.session_id,
            ),
        )
    except AppCommandError as exc:
        raise UnprocessableEntityError(
            str(exc),
            error_code=str(exc.details.get("code", "ACCOUNT_REVIEW_INVALID")),
        ) from exc
    return APIResponse(
        data=AccountReviewResponse.model_validate(view),
        read_semantics="frozen_snapshot",
    )


@router.get(
    "",
    response_model=APIResponse[list[AccountReviewSummaryResponse]],
    operation_id="portfolio_list_account_reviews",
)
@inject
async def list_account_reviews(
    query: Annotated[AccountPeriodReviewQueryService, FromComponent()],
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
) -> APIResponse[list[AccountReviewSummaryResponse]]:
    """Reopen saved reviews by their exact account window identities."""
    try:
        summaries = await asyncio.to_thread(query.list_recent, limit=limit)
    except AppQueryError as exc:
        _raise_review_query_error(exc)
    return APIResponse(
        data=[AccountReviewSummaryResponse.model_validate(item) for item in summaries],
        read_semantics="latest_available",
    )


@router.get(
    "/{review_id}",
    response_model=APIResponse[AccountReviewResponse],
    operation_id="portfolio_get_account_review",
)
@inject
async def get_account_review(
    review_id: Annotated[str, Path(min_length=1)],
    query: Annotated[AccountPeriodReviewQueryService, FromComponent()],
) -> APIResponse[AccountReviewResponse]:
    """Reopen one exact review; current data never rewrites the saved texts."""
    try:
        view = await asyncio.to_thread(query.get, review_id)
    except AppQueryError as exc:
        _raise_review_query_error(exc)
    return APIResponse(
        data=AccountReviewResponse.model_validate(view),
        read_semantics="frozen_snapshot",
    )


def _raise_review_query_error(exc: AppQueryError) -> Never:
    reason = str(exc.details.get("reason", "ACCOUNT_REVIEW_INVALID"))
    if reason == "account_review_not_found":
        raise NotFoundError(str(exc)) from exc
    raise UnprocessableEntityError(str(exc), error_code=reason) from exc
