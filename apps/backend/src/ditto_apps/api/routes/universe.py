"""
Universe API 路由.

端点:
- GET    /universes                           列出 Universe
- GET    /universes/{id}/members              查询成分列表
- POST   /universes                           创建自定义 Universe
- PUT    /universes/{id}                      更新 Universe
- DELETE /universes/{id}                      删除 Universe
"""

from __future__ import annotations

import asyncio
from datetime import date
from typing import Annotated

from dishka import FromComponent
from dishka.integrations.fastapi import inject
from ditto_application.commands.universe import (
    CreateCustomUniverseCommand,
    CreateCustomUniverseHandler,
    DeleteCustomUniverseCommand,
    DeleteCustomUniverseHandler,
    UpdateCustomUniverseCommand,
    UpdateCustomUniverseHandler,
)
from ditto_application.exceptions import AppCommandError
from ditto_application.queries.universe import UniverseQueryFacade
from ditto_kernel.query_clock import QueryPhase
from fastapi import APIRouter, Depends, Query

from ditto_apps.api.deps import paginate, pagination_params
from ditto_apps.api.errors import BadRequestError, ForbiddenError, NotFoundError
from ditto_apps.api.query_clock import clock_daily_end_bound
from ditto_apps.models.envelope import (
    APIResponse,
    DeleteReceipt,
    PaginationRequest,
)
from ditto_apps.models.universe import (
    CreateUniverseRequest,
    MemberResponse,
    UniverseResponse,
    UpdateUniverseRequest,
    to_universe_response,
)

router = APIRouter(prefix="/markets/universes", tags=["markets"])


def _is_not_found_command_error(exc: AppCommandError) -> bool:
    """Return whether command failure represents a missing universe."""
    if exc.details.get("reason") == "not_found":
        return True
    return "not found" in str(exc).lower()


def _is_preset_command_error(exc: AppCommandError) -> bool:
    """Return whether command failure represents a preset-universe guard."""
    if exc.details.get("reason") == "non_custom_universe":
        return True
    if exc.details.get("universe_type") == "preset":
        return True
    return "preset" in str(exc).lower()


@router.get(
    "",
    response_model=APIResponse[list[UniverseResponse]],
    operation_id="markets_list_universes",
)
@inject
async def list_universes(
    facade: Annotated[UniverseQueryFacade, FromComponent()],
    pagination: PaginationRequest = Depends(pagination_params),
    universe_type: str | None = Query(None, description="类型过滤"),
) -> APIResponse[list[UniverseResponse]]:
    """列出所有 Universe."""
    rows = await asyncio.to_thread(facade.list_universes, universe_type)
    resp = paginate([to_universe_response(r) for r in rows], pagination)
    return resp.model_copy(update={"read_semantics": "latest_available"})


@router.get(
    "/{universe_id}/members",
    response_model=APIResponse[list[MemberResponse]],
    operation_id="markets_get_universe_members",
)
@inject
async def get_members(
    universe_id: str,
    facade: Annotated[UniverseQueryFacade, FromComponent()],
    as_of_date: Annotated[date | None, Query(description="PIT 观察截止日期")] = None,
    phase: Annotated[QueryPhase, Query(description="日内时相")] = "POST_CLOSE",
) -> APIResponse[list[MemberResponse]]:
    """获取 Universe 成分股."""
    effective_date = (
        clock_daily_end_bound(as_of_date, phase).isoformat()
        if as_of_date is not None
        else None
    )
    ids = await asyncio.to_thread(facade.get_members, universe_id, effective_date)
    return APIResponse(
        data=[MemberResponse(instrument_id=iid) for iid in ids],
        read_semantics="pit_asof" if as_of_date is not None else "latest_available",
    )


@router.post(
    "",
    status_code=201,
    response_model=APIResponse[UniverseResponse],
    operation_id="markets_create_universe",
)
@inject
async def create_universe(
    body: CreateUniverseRequest,
    handler: Annotated[CreateCustomUniverseHandler, FromComponent()],
) -> APIResponse[UniverseResponse]:
    """创建自定义 Universe."""
    cmd = CreateCustomUniverseCommand(
        universe_id=body.universe_id,
        name=body.name,
        description=body.description,
    )
    try:
        row = await asyncio.to_thread(handler.handle, cmd)
    except (AppCommandError, ValueError) as exc:
        raise BadRequestError(str(exc)) from exc
    return APIResponse(data=to_universe_response(row))


@router.put(
    "/{universe_id}",
    response_model=APIResponse[UniverseResponse],
    operation_id="markets_update_universe",
)
@inject
async def update_universe(
    universe_id: str,
    body: UpdateUniverseRequest,
    handler: Annotated[UpdateCustomUniverseHandler, FromComponent()],
) -> APIResponse[UniverseResponse]:
    """更新自定义 Universe."""
    cmd = UpdateCustomUniverseCommand(
        universe_id=universe_id,
        name=body.name,
        description=body.description,
        members=body.members,
        effective_date=body.effective_date,
    )
    try:
        row = await asyncio.to_thread(handler.handle, cmd)
    except AppCommandError as exc:
        msg = str(exc)
        if _is_preset_command_error(exc):
            raise ForbiddenError(msg) from exc
        if _is_not_found_command_error(exc):
            raise NotFoundError(msg) from exc
        if exc.details.get("field") is not None:
            raise BadRequestError(msg) from exc
        raise BadRequestError(msg) from exc
    except PermissionError as exc:
        raise ForbiddenError(str(exc)) from exc
    except ValueError as exc:
        raise BadRequestError(str(exc)) from exc
    return APIResponse(data=to_universe_response(row))


@router.delete(
    "/{universe_id}",
    response_model=APIResponse[DeleteReceipt],
    operation_id="markets_delete_universe",
)
@inject
async def delete_universe(
    universe_id: str,
    handler: Annotated[DeleteCustomUniverseHandler, FromComponent()],
) -> APIResponse[DeleteReceipt]:
    """删除自定义 Universe（预设不可删）."""
    cmd = DeleteCustomUniverseCommand(universe_id=universe_id)
    try:
        result = await asyncio.to_thread(handler.handle, cmd)
    except AppCommandError as exc:
        msg = str(exc)
        if _is_preset_command_error(exc):
            raise ForbiddenError(msg) from exc
        if _is_not_found_command_error(exc):
            raise NotFoundError(msg) from exc
        raise BadRequestError(msg) from exc
    except ValueError as exc:
        raise BadRequestError(str(exc)) from exc
    if not result:
        raise NotFoundError(f"Universe '{universe_id}' not found")
    return APIResponse(data=DeleteReceipt(deleted_id=universe_id))
