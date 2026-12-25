"""
Research catalog REST routes — governed core-factor registry surface.

Maturity: experimental — exposes the governed core-factor catalog via
application-owned query facades; no capability imports and no mutation
authority live here.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Annotated

from dishka import FromComponent
from dishka.integrations.fastapi import inject
from ditto_application.queries.research_catalog import (
    FactorDescriptorInfo,
    ResearchCatalogQueryFacade,
)
from fastapi import APIRouter

from ditto_apps.api.json_values import to_json_mapping
from ditto_apps.models.envelope import APIResponse
from ditto_apps.models.research import FactorDescriptorResponse

router = APIRouter(prefix="/research", tags=["research"])


async def run_blocking[**P, R](
    func: Callable[P, R], /, *args: P.args, **kwargs: P.kwargs
) -> R:
    """Run blocking application work off the event loop."""
    return await asyncio.to_thread(func, *args, **kwargs)


def _to_factor_response(info: FactorDescriptorInfo) -> FactorDescriptorResponse:
    """将 application read model 转 API 响应."""
    return FactorDescriptorResponse(
        factor_id=info.factor_id,
        resolved_payload=to_json_mapping(info.resolved_payload),
    )


@router.get(
    "/factors",
    response_model=APIResponse[list[FactorDescriptorResponse]],
    operation_id="research_list_research_factors",
)
@inject
async def list_research_factors(
    facade: Annotated[ResearchCatalogQueryFacade, FromComponent()],
) -> APIResponse[list[FactorDescriptorResponse]]:
    """列出受控核心因子目录(governed catalog order)."""
    factors = await run_blocking(facade.list_factors)
    return APIResponse(
        data=[_to_factor_response(factor) for factor in factors],
        read_semantics="latest_available",
    )
