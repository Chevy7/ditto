"""5-block StrategySpec Studio & lifecycle routes (/api/v1/strategies/*)."""

from __future__ import annotations

import asyncio
import os
from datetime import date
from typing import Annotated, Literal

from dishka import FromComponent
from dishka.integrations.fastapi import inject
from ditto_application.exceptions import AppFieldError, AppValidationError
from ditto_application.processes.strategy.inputs import (
    AllocationRebalanceInput,
    ExecutionAssumptionsInput,
    FullBacktestRequest,
    RegimeExitInput,
    StrategyCreateInput,
    StrategyPaperBindingReceipt,
    StrategyUpdateInput,
)
from ditto_application.processes.strategy.service import StrategyService
from ditto_application.processes.strategy.validation_report import (
    screen_record,
    validation_record,
)
from ditto_application.queries.lot_diagnostics import (
    LotSizeDiagnosticsQueryService,
)
from ditto_kernel.query_clock import QueryPhase
from fastapi import APIRouter, Path, Query, status

from ditto_apps.api.query_clock import clock_daily_end_bound
from ditto_apps.api.routes._strategy_mappers import (
    to_alpha_input,
    to_universe_input,
)
from ditto_apps.errors import (
    NotFoundError,
    UnprocessableEntityError,
)
from ditto_apps.models.backtest_dual_speed import (
    FastScreenResponse,
)
from ditto_apps.models.envelope import APIResponse, DeleteReceipt
from ditto_apps.models.signals import StrategyPromotionPrecheckResponse
from ditto_apps.models.strategies import (
    ActivateStrategyRequest,
    AllocationRebalanceBlockRequest,
    CloneStrategyRequest,
    CreateStrategyRequest,
    ExecutionAssumptionsBlockRequest,
    RegimeExitBlockRequest,
    RunStrategyFastScreenRequest,
    RunStrategyFullBacktestRequest,
    SpecFieldDiffResponse,
    StrategyFullBacktestResponse,
    StrategyPaperBindingReceiptResponse,
    StrategySpecDiffResponse,
    StrategySpecListResponse,
    StrategySpecResponse,
    UpdateStrategyRequest,
)

router = APIRouter(prefix="/strategies", tags=["strategies"])


def _to_strategy_response(
    spec: object,
    binding: StrategyPaperBindingReceipt | None = None,
) -> StrategySpecResponse:
    base = StrategySpecResponse.model_validate(spec)
    if binding is None:
        return base
    return base.model_copy(
        update={
            "paper_binding": StrategyPaperBindingReceiptResponse.model_validate(binding)
        }
    )


def _to_regime(body: RegimeExitBlockRequest) -> RegimeExitInput:
    return RegimeExitInput(
        macro_regime_filter=body.macro_regime_filter,
        breadth_min_ratio=body.breadth_min_ratio,
        trailing_stop_rate=body.trailing_stop_rate,
        april_small_cap_empty=body.april_small_cap_empty,
        benchmark_ma_window=body.benchmark_ma_window,
        trailing_stop_mode=body.trailing_stop_mode,
        trailing_stop_value=body.trailing_stop_value,
        target_vol_annual=body.target_vol_annual,
        defensive_asset_instrument_id=body.defensive_asset_instrument_id,
    )


def _to_allocation(body: AllocationRebalanceBlockRequest) -> AllocationRebalanceInput:
    return AllocationRebalanceInput(
        allocation_method=body.allocation_method,
        rebalance_freq=body.rebalance_freq,
        rebalance_interval_days=body.rebalance_interval_days,
        cash_target=body.cash_target,
        max_single_weight=body.max_single_weight,
        min_weight=body.min_weight,
        enter_rank=body.enter_rank,
        exit_rank=body.exit_rank,
        turnover_penalty_lambda=body.turnover_penalty_lambda,
        max_industry_weight=body.max_industry_weight,
    )


def _to_execution(body: ExecutionAssumptionsBlockRequest) -> ExecutionAssumptionsInput:
    return ExecutionAssumptionsInput(
        price_mode=body.price_mode,
        commission_rate=body.commission_rate,
        stamp_duty_rate=body.stamp_duty_rate,
        transfer_fee_rate=body.transfer_fee_rate,
        base_slippage_bps=body.base_slippage_bps,
        impact_model=body.impact_model,
        impact_y=body.impact_y,
        max_adv_participation=body.max_adv_participation,
    )


@router.get(
    "",
    response_model=APIResponse[StrategySpecListResponse],
    operation_id="strategies_list",
)
@inject
async def list_strategies(
    service: Annotated[StrategyService, FromComponent()],
    state: Annotated[Literal["draft", "active", "archived"] | None, Query()] = None,
    include_prior_active: Annotated[
        bool,
        Query(
            description="Include active versions behind drafts. Requires state=active."
        ),
    ] = False,
) -> APIResponse[StrategySpecListResponse]:
    """List latest versions by state, or opt into actual active signal producers."""
    if include_prior_active:
        if state != "active":
            detail = "include_prior_active requires state=active"
            raise AppValidationError(
                detail,
                error_code="STRATEGY_INVALID",
                field_errors=(
                    AppFieldError(
                        pointer="query.include_prior_active",
                        code="STRATEGY_INVALID",
                        detail=detail,
                    ),
                ),
            )
        items = await asyncio.to_thread(service.list_signal_strategies)
    else:
        items = await asyncio.to_thread(service.list_strategies, state=state)
    bindings = await asyncio.to_thread(service.list_paper_bindings)
    return APIResponse(
        read_semantics="latest_available",
        data=StrategySpecListResponse(
            strategies=tuple(
                _to_strategy_response(s, bindings.get(s.strategy_id)) for s in items
            )
        ),
    )


@router.post(
    "",
    response_model=APIResponse[StrategySpecResponse],
    status_code=status.HTTP_201_CREATED,
    operation_id="strategies_create",
)
@inject
async def create_strategy(
    body: CreateStrategyRequest,
    service: Annotated[StrategyService, FromComponent()],
) -> APIResponse[StrategySpecResponse]:
    """Create a fresh version-1 Draft 5-block StrategySpec."""
    created = await asyncio.to_thread(
        service.create_from_input,
        StrategyCreateInput(
            strategy_id=body.strategy_id,
            name=body.name,
            description=body.description,
            universe=to_universe_input(body.universe),
            alpha=to_alpha_input(body.alpha),
            regime=_to_regime(body.regime) if body.regime is not None else None,
            allocation=(
                _to_allocation(body.allocation) if body.allocation is not None else None
            ),
            execution=(
                _to_execution(body.execution) if body.execution is not None else None
            ),
            auto_follow_paper=body.auto_follow_paper,
            paper_price_mode=body.paper_price_mode,
            source_screener_id=body.source_screener_id,
        ),
    )
    return APIResponse(data=StrategySpecResponse.model_validate(created))


@router.get(
    "/{strategy_id}",
    response_model=APIResponse[StrategySpecResponse],
    operation_id="strategies_get",
)
@inject
async def get_strategy(
    strategy_id: Annotated[str, Path(min_length=1)],
    service: Annotated[StrategyService, FromComponent()],
    version: Annotated[int | None, Query(ge=1)] = None,
) -> APIResponse[StrategySpecResponse]:
    """Read one exact 5-block StrategySpec (latest or specific version)."""
    spec = await asyncio.to_thread(service.get_strategy, strategy_id, version=version)
    binding = await asyncio.to_thread(service.get_paper_binding, strategy_id)
    return APIResponse(
        data=_to_strategy_response(spec, binding),
        read_semantics="latest_available",
    )


@router.put(
    "/{strategy_id}",
    response_model=APIResponse[StrategySpecResponse],
    operation_id="strategies_update",
)
@inject
async def update_strategy(
    strategy_id: Annotated[str, Path(min_length=1)],
    body: UpdateStrategyRequest,
    service: Annotated[StrategyService, FromComponent()],
) -> APIResponse[StrategySpecResponse]:
    """Update a Draft 5-block StrategySpec in place (rejects Active/Archived)."""
    updated = await asyncio.to_thread(
        service.update_from_input,
        strategy_id,
        StrategyUpdateInput(
            name=body.name,
            description=body.description,
            universe=(
                to_universe_input(body.universe) if body.universe is not None else None
            ),
            alpha=(to_alpha_input(body.alpha) if body.alpha is not None else None),
            regime=_to_regime(body.regime) if body.regime is not None else None,
            allocation=(
                _to_allocation(body.allocation) if body.allocation is not None else None
            ),
            execution=(
                _to_execution(body.execution) if body.execution is not None else None
            ),
            auto_follow_paper=body.auto_follow_paper,
            paper_price_mode=body.paper_price_mode,
        ),
        expected_revision=body.expected_revision,
    )
    return APIResponse(data=StrategySpecResponse.model_validate(updated))


@router.get(
    "/{strategy_id}/diff",
    response_model=APIResponse[StrategySpecDiffResponse],
    operation_id="strategies_get_diff",
)
@inject
async def diff_strategy(
    strategy_id: Annotated[str, Path(min_length=1)],
    service: Annotated[StrategyService, FromComponent()],
    version: Annotated[int | None, Query(ge=1)] = None,
) -> APIResponse[StrategySpecDiffResponse]:
    """Compute field-level diff of a StrategySpec relative to its parent version."""
    current, parent, diffs = await asyncio.to_thread(
        service.diff_from_parent, strategy_id, version=version
    )
    return APIResponse(
        read_semantics="latest_available",
        data=StrategySpecDiffResponse(
            strategy_id=current.strategy_id,
            version=current.version,
            spec_hash=current.spec_hash,
            parent_version=parent.version if parent is not None else None,
            parent_spec_hash=parent.spec_hash if parent is not None else None,
            diffs=tuple(SpecFieldDiffResponse.model_validate(d) for d in diffs),
        ),
    )


@router.get(
    "/{strategy_id}/promotion-precheck",
    response_model=APIResponse[StrategyPromotionPrecheckResponse],
    operation_id="strategies_get_promotion_precheck",
)
@inject
async def get_strategy_promotion_precheck(
    strategy_id: Annotated[str, Path(min_length=1)],
    as_of_date: Annotated[date, Query(description="评估基准交易日 (YYYY-MM-DD)")],
    service: Annotated[LotSizeDiagnosticsQueryService, FromComponent()],
    phase: Annotated[QueryPhase, Query(description="日内时相")] = "POST_CLOSE",
    account_id: Annotated[str | None, Query(min_length=1)] = None,
    account_nav_cny: Annotated[float | None, Query(gt=0.0)] = None,
) -> APIResponse[StrategyPromotionPrecheckResponse]:
    """Run Draft -> Active real-account NAV lot-size discretization precheck."""
    effective_as_of = clock_daily_end_bound(as_of_date, phase)
    view = await asyncio.to_thread(
        service.diagnose_strategy_promotion,
        strategy_id=strategy_id,
        as_of_date=effective_as_of,
        account_id=account_id,
        account_nav_cny=account_nav_cny,
    )
    return APIResponse(
        data=StrategyPromotionPrecheckResponse.model_validate(view),
        read_semantics="pit_asof",
    )


@router.post(
    "/{strategy_id}/activate",
    response_model=APIResponse[StrategySpecResponse],
    operation_id="strategies_activate",
)
@inject
async def activate_strategy(
    strategy_id: Annotated[str, Path(min_length=1)],
    body: ActivateStrategyRequest,
    service: Annotated[StrategyService, FromComponent()],
) -> APIResponse[StrategySpecResponse]:
    """Transition Draft -> Active (idempotent on Active; rejects Archived)."""
    outcome = await asyncio.to_thread(
        service.activate_with_binding,
        strategy_id,
        auto_follow_paper=body.auto_follow_paper,
        paper_price_mode=body.paper_price_mode,
        paper_binding_mode=body.paper_binding_mode,
        target_paper_account_id=body.target_paper_account_id,
        initial_cash=body.initial_cash,
        confirm_rebind=body.confirm_rebind,
        expected_bound_strategy_id=body.expected_bound_strategy_id,
        expected_revision=body.expected_revision,
    )
    return APIResponse(data=_to_strategy_response(outcome.spec, outcome.paper_binding))


@router.post(
    "/{strategy_id}/archive",
    response_model=APIResponse[StrategySpecResponse],
    operation_id="strategies_archive",
)
@inject
async def archive_strategy(
    strategy_id: Annotated[str, Path(min_length=1)],
    service: Annotated[StrategyService, FromComponent()],
) -> APIResponse[StrategySpecResponse]:
    """Transition Draft or Active -> Archived."""
    archived = await asyncio.to_thread(service.archive, strategy_id)
    return APIResponse(data=StrategySpecResponse.model_validate(archived))


@router.delete(
    "/{strategy_id}",
    response_model=APIResponse[DeleteReceipt],
    operation_id="strategies_delete_draft",
)
@inject
async def delete_draft_strategy(
    strategy_id: Annotated[str, Path(min_length=1)],
    service: Annotated[StrategyService, FromComponent()],
) -> APIResponse[DeleteReceipt]:
    """Delete a draft-only StrategySpec (refuses active or archived strategies)."""
    deleted = await asyncio.to_thread(service.delete_draft, strategy_id)
    if not deleted:
        raise NotFoundError(f"Strategy '{strategy_id}' not found")
    return APIResponse(data=DeleteReceipt(deleted_id=strategy_id))


@router.post(
    "/{strategy_id}/clone",
    response_model=APIResponse[StrategySpecResponse],
    status_code=status.HTTP_201_CREATED,
    operation_id="strategies_clone",
)
@inject
async def clone_strategy(
    strategy_id: Annotated[str, Path(min_length=1)],
    body: CloneStrategyRequest,
    service: Annotated[StrategyService, FromComponent()],
) -> APIResponse[StrategySpecResponse]:
    """Clone any StrategySpec state into a fresh Draft version."""
    cloned = await asyncio.to_thread(
        service.clone,
        strategy_id,
        new_strategy_id=body.new_strategy_id,
        new_name=body.new_name,
    )
    return APIResponse(data=StrategySpecResponse.model_validate(cloned))


@router.post(
    "/{strategy_id}/fast-screen",
    response_model=APIResponse[FastScreenResponse],
    operation_id="strategies_run_fast_screen",
)
@inject
async def fast_screen_strategy(
    strategy_id: Annotated[str, Path(min_length=1)],
    body: RunStrategyFastScreenRequest,
    service: Annotated[StrategyService, FromComponent()],
) -> APIResponse[FastScreenResponse]:
    """Run Track 1 vectorized fast-screen directly from a saved StrategySpec."""
    if body.end_date < body.start_date:
        raise UnprocessableEntityError(
            "end_date cannot precede start_date",
            error_code="STRATEGY_INVALID",
        )
    out = await asyncio.to_thread(
        service.run_fast_screen,
        strategy_id,
        start_date=body.start_date,
        end_date=body.end_date,
        as_of_date=body.as_of_date,
        phase=body.phase,
        version=body.strategy_version,
        expected_spec_hash=body.expected_spec_hash,
        initial_cash=body.initial_cash,
        record_trial=body.record_trial,
    )
    return APIResponse(
        data=FastScreenResponse.model_validate(screen_record(out)),
        read_semantics="pit_asof",
    )


@router.post(
    "/{strategy_id}/full-backtest",
    response_model=APIResponse[StrategyFullBacktestResponse],
    operation_id="strategies_run_full_backtest",
)
@inject
async def full_backtest_strategy(
    strategy_id: Annotated[str, Path(min_length=1)],
    body: RunStrategyFullBacktestRequest,
    service: Annotated[StrategyService, FromComponent()],
) -> APIResponse[StrategyFullBacktestResponse]:
    """Run Track-2 full backtest validation (impact + ADV + Buffer + WF + Capacity)."""
    if body.end_date < body.start_date:
        raise UnprocessableEntityError(
            "end_date cannot precede start_date",
            error_code="STRATEGY_INVALID",
        )
    out = await asyncio.to_thread(
        service.run_full_backtest,
        strategy_id,
        FullBacktestRequest(
            code_version=os.getenv("DITTO_GIT_SHA", ""),
            start_date=body.start_date,
            end_date=body.end_date,
            as_of_date=body.as_of_date,
            phase=body.phase,
            strategy_version=body.strategy_version,
            expected_spec_hash=body.expected_spec_hash,
            initial_cash=body.initial_cash,
            include_walk_forward=body.include_walk_forward,
            include_capacity_curve=body.include_capacity_curve,
            capital_tiers=tuple(float(x) for x in body.capital_tiers),
        ),
    )
    return APIResponse(
        data=StrategyFullBacktestResponse.model_validate(validation_record(out)),
        read_semantics="pit_asof",
    )
