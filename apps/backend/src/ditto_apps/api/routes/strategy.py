"""
策略 API 路由（经典回测目录只读与 CRUD，多角色审批/交接已由 Strategy v3 接管）.

端点:
- POST   /strategies                          创建策略
- GET    /strategies                          列出策略
- GET    /strategies/{id}                     获取策略详情
- PUT    /strategies/{id}                     更新策略
- GET    /strategies/{id}/versions            版本历史
- GET    /strategies/{id}/versions/{v}        版本详情
- GET    /strategies/{id}/active              active pointer + payload
- POST   /strategies/{id}/versions/{v}/validate  candidate spec pre-save 校验
- GET    /strategies/{id}/versions/{v}/diff      版本 spec diff（vs parent）
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Annotated, Never

from dishka import FromComponent
from dishka.integrations.fastapi import inject
from ditto_application.commands.strategy import (
    CreateStrategyCommand,
    CreateStrategyHandler,
    UpdateStrategyCommand,
    UpdateStrategyHandler,
)
from ditto_application.contracts.core import (
    StrategyActiveInfo,
    StrategySpecInfo,
    StrategySpecValidationInfo,
    StrategyVersionDetailInfo,
    StrategyVersionDiffInfo,
    StrategyVersionInfo,
)
from ditto_application.exceptions import AppError
from ditto_application.queries.strategy import StrategyQueryFacade
from ditto_application.runtime.mutation_idempotency import canonical_resource_id
from fastapi import APIRouter, Depends, Path

from ditto_apps.api.deps import paginate, pagination_params
from ditto_apps.api.errors import (
    APIError,
    ConflictError,
    NotFoundError,
    raise_business_error,
)
from ditto_apps.api.json_values import (
    to_json_mapping,
    to_json_value,
    to_object_mapping,
)
from ditto_apps.api.mutation_idempotency import (
    IdempotencyKeyHeader,
    mutation_idempotency,
)
from ditto_apps.models.common import APIResponse, PaginationRequest
from ditto_apps.models.strategy import (
    CreateStrategyRequest,
    SpecChangeResponse,
    StrategyActiveResponse,
    StrategyResponse,
    StrategySpecValidateRequest,
    StrategySpecValidationResponse,
    StrategyVersionDetailResponse,
    StrategyVersionDiffResponse,
    StrategyVersionResponse,
    UpdateStrategyRequest,
)

router = APIRouter(prefix="/strategies", tags=["strategies"])

_CONFLICT_KEYWORDS = ("conflict",)


def _raise_mutation_error(exc: AppError) -> Never:
    """Map stable mutation-idempotency failures before generic message mapping."""
    code = exc.details.get("code")
    if isinstance(code, str) and code == "IDEMPOTENCY_KEY_REUSED":
        raise ConflictError(str(exc), error_code=code) from exc
    if isinstance(code, str) and code == "IDEMPOTENCY_RECEIPT_INVALID":
        raise APIError(str(exc), status_code=500, error_code=code) from exc
    if isinstance(code, str) and code in {
        "STRATEGY_REVISION_CONFLICT",
        "STRATEGY_ALREADY_EXISTS",
        "STRATEGY_VERSION_ALREADY_EXISTS",
    }:
        raise ConflictError(str(exc), error_code=code) from exc
    raise_business_error(exc, conflict_keywords=_CONFLICT_KEYWORDS)


async def run_blocking[**P, R](
    func: Callable[P, R], /, *args: P.args, **kwargs: P.kwargs
) -> R:
    """Run blocking application work off the event loop."""
    return await asyncio.to_thread(func, *args, **kwargs)


def to_strategy_response(info: StrategySpecInfo) -> StrategyResponse:
    """将 App StrategySpecInfo 转为 API 响应."""
    return StrategyResponse(
        strategy_id=info.strategy_id,
        name=info.name,
        spec_json=to_json_mapping(info.spec_json),
        version=info.version,
        status=info.status,
        created_at=info.created_at,
        tags=list(info.tags),
    )


def to_version_response(info: StrategyVersionInfo) -> StrategyVersionResponse:
    """将版本投影转为 API 响应（不含 payload bytes）."""
    return StrategyVersionResponse(
        strategy_id=info.strategy_id,
        version=info.version,
        parent_version=info.parent_version,
        spec_hash=info.spec_hash,
        state=info.state,
        review_outcome=info.review_outcome,
        created_at=info.created_at,
        experiment_id=info.experiment_id,
    )


def to_version_detail_response(
    info: StrategyVersionDetailInfo,
) -> StrategyVersionDetailResponse:
    """Map the immutable application detail DTO without reading storage."""
    return StrategyVersionDetailResponse(
        strategy_id=info.strategy_id,
        version=info.version,
        canonical_spec=to_json_mapping(info.canonical_spec),
        spec_hash=info.spec_hash,
        parent_version=info.parent_version,
        state=info.state,
        review_outcome=info.review_outcome,
        created_at=info.created_at,
    )


def to_active_response(active: StrategyActiveInfo) -> StrategyActiveResponse:
    """将 active pointer + payload 转为 API 响应."""
    return StrategyActiveResponse(
        strategy_id=active.strategy_id,
        active_version=active.active_version,
        pointer_revision=active.pointer_revision,
        spec=to_strategy_response(active.spec),
    )


@router.post(
    "",
    response_model=APIResponse[StrategyResponse],
    operation_id="strategies_create_strategy",
    deprecated=True,
)
@inject
async def create_strategy(
    request: CreateStrategyRequest,
    handler: Annotated[CreateStrategyHandler, FromComponent()],
    idempotency_key: IdempotencyKeyHeader,
) -> APIResponse[StrategyResponse]:
    """创建策略."""
    cmd = CreateStrategyCommand(
        strategy_id=request.strategy_id,
        name=request.name,
        spec_json=to_object_mapping(request.spec_json),
        tags=tuple(request.tags),
        idempotency=mutation_idempotency(
            operation_id="strategies_create_strategy",
            resource_id=canonical_resource_id(
                "strategy",
                {"strategy_id": request.strategy_id},
            ),
            raw_key=idempotency_key,
            request_payload=request.model_dump(mode="json"),
        ),
    )
    try:
        info = await run_blocking(handler.handle, cmd)
    except AppError as exc:
        _raise_mutation_error(exc)
    return APIResponse(data=to_strategy_response(info))


@router.get(
    "",
    response_model=APIResponse[list[StrategyResponse]],
    operation_id="strategies_list_strategies",
    deprecated=True,
)
@inject
async def list_strategies(
    facade: Annotated[StrategyQueryFacade, FromComponent()],
    pagination: PaginationRequest = Depends(pagination_params),
) -> APIResponse[list[StrategyResponse]]:
    """列出策略."""
    specs = await run_blocking(facade.list_specs)
    return paginate([to_strategy_response(s) for s in specs], pagination)


@router.get(
    "/{strategy_id}",
    response_model=APIResponse[StrategyResponse],
    operation_id="strategies_get_strategy",
    deprecated=True,
)
@inject
async def get_strategy(
    strategy_id: str,
    facade: Annotated[StrategyQueryFacade, FromComponent()],
) -> APIResponse[StrategyResponse]:
    """获取策略详情."""
    info = await run_blocking(facade.get_spec, strategy_id)
    if info is None:
        raise NotFoundError(f"Strategy not found: {strategy_id}")
    return APIResponse(data=to_strategy_response(info))


@router.put(
    "/{strategy_id}",
    response_model=APIResponse[StrategyResponse],
    operation_id="strategies_update_strategy",
    deprecated=True,
)
@inject
async def update_strategy(
    strategy_id: str,
    request: UpdateStrategyRequest,
    handler: Annotated[UpdateStrategyHandler, FromComponent()],
    idempotency_key: IdempotencyKeyHeader,
) -> APIResponse[StrategyResponse]:
    """更新策略."""
    cmd = UpdateStrategyCommand(
        strategy_id=strategy_id,
        name=request.name,
        spec_json=to_object_mapping(request.spec_json),
        version=request.version,
        tags=tuple(request.tags),
        idempotency=mutation_idempotency(
            operation_id="strategies_update_strategy",
            resource_id=canonical_resource_id(
                "strategy",
                {"strategy_id": strategy_id},
            ),
            raw_key=idempotency_key,
            request_payload=request.model_dump(mode="json"),
        ),
    )
    try:
        info = await run_blocking(handler.handle, cmd)
    except (AppError, ValueError) as exc:
        if isinstance(exc, AppError):
            _raise_mutation_error(exc)
        raise_business_error(exc, conflict_keywords=("conflict",))
    return APIResponse(data=to_strategy_response(info))


@router.get(
    "/{strategy_id}/versions",
    response_model=APIResponse[list[StrategyVersionResponse]],
    operation_id="strategies_list_strategy_versions",
    deprecated=True,
)
@inject
async def list_strategy_versions(
    strategy_id: str,
    facade: Annotated[StrategyQueryFacade, FromComponent()],
) -> APIResponse[list[StrategyVersionResponse]]:
    """列出策略的版本历史（newest first）."""
    versions = await run_blocking(facade.list_versions, strategy_id)
    return APIResponse(data=[to_version_response(v) for v in versions])


@router.get(
    "/{strategy_id}/versions/{version}",
    response_model=APIResponse[StrategyVersionDetailResponse],
    operation_id="design_strategy_version_detail",
    deprecated=True,
)
@inject
async def get_strategy_version_detail(
    strategy_id: str,
    version: Annotated[int, Path(ge=1)],
    facade: Annotated[StrategyQueryFacade, FromComponent()],
) -> APIResponse[StrategyVersionDetailResponse]:
    """Return one immutable canonical version and its catalog state."""
    detail = await run_blocking(facade.get_version_detail, strategy_id, version)
    if detail is None:
        raise APIError(
            f"Strategy version not found: {strategy_id} v{version}",
            status_code=404,
            error_code="STRATEGY_VERSION_NOT_FOUND",
        )
    return APIResponse(data=to_version_detail_response(detail))


@router.get(
    "/{strategy_id}/active",
    response_model=APIResponse[StrategyActiveResponse],
    operation_id="strategies_get_active_strategy",
    deprecated=True,
)
@inject
async def get_active_strategy(
    strategy_id: str,
    facade: Annotated[StrategyQueryFacade, FromComponent()],
) -> APIResponse[StrategyActiveResponse]:
    """获取 active pointer + published payload；无 active pointer 返回 404."""
    active = await run_blocking(facade.get_active, strategy_id)
    if active is None:
        raise NotFoundError(f"Active strategy not found: {strategy_id}")
    return APIResponse(data=to_active_response(active))


def to_validation_response(
    info: StrategySpecValidationInfo,
) -> StrategySpecValidationResponse:
    """将 candidate spec 校验 read model 转为 API 响应."""
    return StrategySpecValidationResponse(
        strategy_id=info.strategy_id,
        version=info.version,
        canonical_hash=info.canonical_hash,
        base_spec_hash=info.base_spec_hash,
        changed=info.changed,
        valid=info.valid,
        errors=list(info.errors),
    )


def to_diff_response(
    info: StrategyVersionDiffInfo,
) -> StrategyVersionDiffResponse:
    """将 version diff read model 转为 API 响应."""
    return StrategyVersionDiffResponse(
        strategy_id=info.strategy_id,
        version=info.version,
        parent_version=info.parent_version,
        base_spec_hash=info.base_spec_hash,
        target_spec_hash=info.target_spec_hash,
        changed=info.changed,
        changes=[
            SpecChangeResponse(
                path=change.path,
                op=change.op,
                old=to_json_value(change.old_value),
                new=to_json_value(change.new_value),
            )
            for change in info.changes
        ],
    )


@router.post(
    "/{strategy_id}/versions/{version}/validate",
    response_model=APIResponse[StrategySpecValidationResponse],
    operation_id="strategies_validate_strategy_version",
    deprecated=True,
)
@inject
async def validate_strategy_version(
    strategy_id: str,
    version: int,
    request: StrategySpecValidateRequest,
    facade: Annotated[StrategyQueryFacade, FromComponent()],
) -> APIResponse[StrategySpecValidationResponse]:
    """校验 candidate spec_json（pre-save），返回 canonical hash + 合法性 + 变更检测."""
    info = await run_blocking(
        facade.validate_spec,
        strategy_id,
        version,
        to_object_mapping(request.spec_json),
    )
    if info is None:
        raise NotFoundError(f"Strategy version not found: {strategy_id} v{version}")
    return APIResponse(data=to_validation_response(info))


@router.get(
    "/{strategy_id}/versions/{version}/diff",
    response_model=APIResponse[StrategyVersionDiffResponse],
    operation_id="strategies_diff_strategy_version",
    deprecated=True,
)
@inject
async def diff_strategy_version(
    strategy_id: str,
    version: int,
    facade: Annotated[StrategyQueryFacade, FromComponent()],
) -> APIResponse[StrategyVersionDiffResponse]:
    """返回 version v 相对 parent_version 的 canonical spec 字段级 diff."""
    info = await run_blocking(facade.diff_version, strategy_id, version)
    if info is None:
        raise NotFoundError(f"Strategy version not found: {strategy_id} v{version}")
    return APIResponse(data=to_diff_response(info))
