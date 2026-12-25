"""Exact deterministic technical-analysis API."""

from __future__ import annotations

import asyncio
from typing import Annotated

from dishka import FromComponent
from dishka.integrations.fastapi import inject
from ditto_application.exceptions import AppQueryError
from ditto_application.queries.technical_analysis import (
    TechnicalAnalysisFacade,
    TechnicalAnalysisSpecDraft,
)
from ditto_application.queries.technical_analysis import (
    TechnicalAnalysisRequest as AppTechnicalAnalysisRequest,
)
from ditto_kernel.identity import InstrumentId
from fastapi import APIRouter, Path

from ditto_apps.api.errors import UnprocessableEntityError
from ditto_apps.api.query_clock import clock_to_shanghai_cutoff
from ditto_apps.models.envelope import APIResponse
from ditto_apps.models.technical_analysis import (
    TechnicalAnalysisRequest,
    TechnicalAnalysisSnapshotResponse,
)

router = APIRouter(prefix="/instruments", tags=["instruments"])


@router.post(
    "/{instrument_id}/technical-analysis",
    response_model=APIResponse[TechnicalAnalysisSnapshotResponse],
    operation_id="instruments_query_technical_analysis",
)
@inject
async def query_technical_analysis(
    instrument_id: Annotated[InstrumentId, Path(gt=0, description="标的 ID")],
    body: TechnicalAnalysisRequest,
    facade: Annotated[TechnicalAnalysisFacade, FromComponent()],
) -> APIResponse[TechnicalAnalysisSnapshotResponse]:
    """Compute one exact snapshot from retained, Lake v2 server-resolved data."""
    spec = body.spec
    source_snapshot_ids = body.source_snapshot_ids
    cutoff = clock_to_shanghai_cutoff(body.as_of_date, body.phase)
    try:
        snapshot = await asyncio.to_thread(
            facade.get_snapshot,
            AppTechnicalAnalysisRequest(
                instrument_id=instrument_id,
                instrument_name=body.instrument_name,
                instrument_code=body.ticker,
                as_of=cutoff,
                knowledge_cutoff=cutoff,
                publication_cutoff=cutoff,
                source_snapshot_ids=source_snapshot_ids or (),
                spec=TechnicalAnalysisSpecDraft(
                    spec_id=spec.spec_id,
                    spec_version=spec.spec_version,
                    algorithm_version=spec.algorithm_version,
                    timeframes=spec.timeframes,
                    return_window=spec.return_window,
                    trend_window=spec.trend_window,
                    slope_window=spec.slope_window,
                    rsi_window=spec.rsi_window,
                    macd_fast=spec.macd_fast,
                    macd_slow=spec.macd_slow,
                    macd_signal=spec.macd_signal,
                    atr_window=spec.atr_window,
                    volatility_window=spec.volatility_window,
                    volume_window=spec.volume_window,
                    donchian_window=spec.donchian_window,
                    support_resistance_window=spec.support_resistance_window,
                ),
                selection_run_id=body.selection_run_id,
                research_case_id=body.research_case_id,
                portfolio_snapshot_id=body.portfolio_snapshot_id,
            ),
        )
    except (AppQueryError, ValueError) as error:
        raise UnprocessableEntityError(
            str(error),
            error_code="TECHNICAL_ANALYSIS_INVALID",
        ) from error
    return APIResponse(
        data=TechnicalAnalysisSnapshotResponse.model_validate(snapshot),
        read_semantics="pit_asof",
    )
