"""Non-PIT System intraday cache prune route."""

from __future__ import annotations

import asyncio
from typing import Annotated

from dishka import FromComponent
from dishka.integrations.fastapi import inject
from ditto_application.processes.intraday_cache_maintenance import (
    PruneIntradayCacheHandler,
)
from fastapi import APIRouter

from ditto_apps.models.envelope import APIResponse
from ditto_apps.models.intraday import (
    IntradayCacheHealthResponse,
    IntradayCachePruneRequest,
    IntradayCachePruneResponse,
)

__all__ = ["router"]

router = APIRouter(prefix="/system", tags=["system"])


@router.post(
    "/actions/prune-intraday-cache",
    response_model=APIResponse[IntradayCachePruneResponse],
    operation_id="system_action_prune_intraday_cache",
)
@inject
async def post_system_prune_intraday_cache(
    handler: Annotated[PruneIntradayCacheHandler, FromComponent()],
    body: IntradayCachePruneRequest | None = None,
) -> APIResponse[IntradayCachePruneResponse]:
    """Prune expired & over-quota Tier-2.5 intraday Parquet files under cache_root."""
    blocking = body.blocking if body is not None else True
    receipt = await asyncio.to_thread(handler.prune_cache, blocking=blocking)
    stats = receipt.cache_after
    return APIResponse(
        data=IntradayCachePruneResponse(
            freshness_semantics=receipt.freshness_semantics,
            pruned_at=receipt.pruned_at.isoformat(),
            scanned_files=receipt.scanned_files,
            total_bytes_before=receipt.total_bytes_before,
            total_bytes_after=receipt.total_bytes_after,
            bytes_reclaimed=receipt.bytes_reclaimed,
            evicted_count=receipt.evicted_count,
            evicted_files=list(receipt.evicted_files),
            skipped_due_to_lock=receipt.skipped_due_to_lock,
            cache_after=IntradayCacheHealthResponse(
                total_bytes=stats.total_bytes,
                max_total_bytes=stats.max_total_bytes,
                usage_ratio=stats.usage_ratio,
                bars_file_count=stats.bars_file_count,
                ticks_file_count=stats.ticks_file_count,
                cache_hits=stats.cache_hits,
                cache_misses=stats.cache_misses,
                hit_rate=stats.hit_rate,
            ),
        )
    )
