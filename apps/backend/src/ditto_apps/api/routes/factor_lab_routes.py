"""In-memory Factor Lab HTTP routes (/api/v1/research/factors/*)."""

from __future__ import annotations

import asyncio
from typing import Annotated

from dishka import FromComponent
from dishka.integrations.fastapi import inject
from ditto_application.exceptions import AppError, AppValidationError
from ditto_application.processes.research.factor_lab import (
    FactorCombineItemInput,
    FactorCombineUseCaseInput,
    FactorCorrelationUseCaseInput,
    FactorCustomUpsertInput,
    FactorEvaluateUseCaseInput,
    FactorLabApplicationService,
    build_preprocess_config,
    build_tradable_mask_config,
)
from fastapi import APIRouter, HTTPException, Query

from ditto_apps.api.errors import raise_business_error
from ditto_apps.api.routes._factor_common import (
    raise_factor_validation_error,
    resolve_window_clock,
)
from ditto_apps.models.common import APIResponse
from ditto_apps.models.factor_lab import (
    AnnualIcRowResponse,
    AssetClassParam,
    CrossSectionEntryResponse,
    CustomFactorLibraryItemResponse,
    CustomFactorUpsertRequestBody,
    DeleteResearchItemResponse,
    DeviationBarItemResponse,
    DropOneContributionResponse,
    ExternalAlphaSignalRegisterRequestBody,
    ExternalAlphaSignalResponse,
    FactorCombineRequestBody,
    FactorCombineResponse,
    FactorCorrelationMatrixResponse,
    FactorCorrelationRequestBody,
    FactorEvaluateRequestBody,
    FactorEvaluateResponse,
    FactorLabPresetResponse,
    FactorSchemaDictionaryResponse,
    FamaMacBethSummaryResponse,
    HorizonDecayPointResponse,
    MonthlyIcPointResponse,
    OperatorDocResponse,
    QuantilePerformanceResponse,
    RankAutocorrPointResponse,
    RegimeIcPointResponse,
    RollingIrPointResponse,
    RollingRidgeFoldResponse,
    SchemaFieldDocResponse,
    StrategyBlock2DraftResponse,
    StrategyBlock2FactorResponse,
    TradableMaskSummaryResponse,
)

router = APIRouter(prefix="/research/factors", tags=["research"])
library_router = APIRouter(prefix="/research", tags=["research"])


@router.get(
    "/schema-dictionary",
    response_model=APIResponse[FactorSchemaDictionaryResponse],
    operation_id="research_get_factor_schema_dictionary",
)
@inject
async def get_factor_schema_dictionary(
    service: Annotated[FactorLabApplicationService, FromComponent()],
) -> APIResponse[FactorSchemaDictionaryResponse]:
    """Return Lake v2 field dictionary and registered DSL operator reference."""
    fields, operators = await asyncio.to_thread(service.get_schema_dictionary)
    return APIResponse(
        data=FactorSchemaDictionaryResponse(
            fields=tuple(SchemaFieldDocResponse.model_validate(f) for f in fields),
            operators=tuple(OperatorDocResponse.model_validate(o) for o in operators),
        )
    )


@router.get(
    "/presets",
    response_model=APIResponse[tuple[FactorLabPresetResponse, ...]],
    operation_id="research_list_factor_presets",
)
@inject
async def list_factor_presets(
    service: Annotated[FactorLabApplicationService, FromComponent()],
) -> APIResponse[tuple[FactorLabPresetResponse, ...]]:
    """Return built-in cold-start Factor Lab expression presets."""
    presets = await asyncio.to_thread(service.get_presets)
    return APIResponse(
        data=tuple(FactorLabPresetResponse.model_validate(p) for p in presets)
    )


@router.post(
    "/evaluate",
    response_model=APIResponse[FactorEvaluateResponse],
    operation_id="research_evaluate_factor_expression",
)
@inject
async def evaluate_factor_expression(
    body: FactorEvaluateRequestBody,
    service: Annotated[FactorLabApplicationService, FromComponent()],
) -> APIResponse[FactorEvaluateResponse]:
    """Compile and evaluate a factor DSL expression in memory."""
    clock = resolve_window_clock(body.start_date, body.end_date, body.as_of_date)
    req = FactorEvaluateUseCaseInput(
        expression=body.expression,
        clock=clock,
        start_date=body.start_date,
        end_date=body.end_date,
        asset_class=body.asset_class,
        instrument_ids=(
            tuple(body.instrument_ids) if body.instrument_ids is not None else None
        ),
        benchmark_code=body.benchmark_code,
        mask=build_tradable_mask_config(body.mask),
        preprocess=build_preprocess_config(body.preprocess),
        holding_period=body.holding_period,
        n_quantiles=body.n_quantiles,
        rolling_ir_window=body.rolling_ir_window,
        cost_bps_one_way=body.cost_bps_one_way,
        top_k=body.top_k,
        regime_dimension=body.regime_dimension,
    )
    try:
        out = await asyncio.to_thread(service.evaluate, req)
    except AppValidationError as exc:
        raise_factor_validation_error(exc)
    except (AppError, ValueError) as exc:
        raise_business_error(exc)

    d = out.diagnostics
    return APIResponse(
        data=FactorEvaluateResponse(
            expression=out.expression,
            dependencies=out.dependencies,
            lookback=out.lookback,
            elapsed_ms=out.elapsed_ms,
            mask_summary=TradableMaskSummaryResponse.model_validate(out.mask_summary),
            n_dates=d.n_dates,
            avg_cross_section=d.avg_cross_section,
            mean_rank_ic=d.mean_rank_ic,
            ic_std=d.ic_std,
            ic_ir=d.ic_ir,
            ic_t_stat=d.ic_t_stat,
            ic_win_rate=d.ic_win_rate,
            mean_pearson_ic=d.mean_pearson_ic,
            long_only_top_annual_return=d.long_only_top_annual_return,
            long_only_excess_annual=d.long_only_excess_annual,
            long_only_net_excess_annual=d.long_only_net_excess_annual,
            long_only_excess_sharpe=d.long_only_excess_sharpe,
            avg_top_turnover=d.avg_top_turnover,
            monotonicity=d.monotonicity,
            quantiles=tuple(
                QuantilePerformanceResponse.model_validate(q) for q in d.quantiles
            ),
            dates=d.dates,
            ic_series=tuple(
                RollingIrPointResponse.model_validate(p) for p in d.ic_series
            ),
            monthly_ic=tuple(
                MonthlyIcPointResponse.model_validate(m) for m in d.monthly_ic
            ),
            quantile_nav={str(k): v for k, v in d.quantile_nav.items()},
            long_only_excess_nav=d.long_only_excess_nav,
            long_only_net_excess_nav=d.long_only_net_excess_nav,
            horizon_decay=tuple(
                HorizonDecayPointResponse.model_validate(h) for h in d.horizon_decay
            ),
            rank_autocorrelation=tuple(
                RankAutocorrPointResponse.model_validate(r)
                for r in d.rank_autocorrelation
            ),
            regime_ic=tuple(
                RegimeIcPointResponse.model_validate(g) for g in d.regime_ic
            ),
            latest_date=d.latest_date,
            top_holdings=tuple(
                CrossSectionEntryResponse.model_validate(h) for h in d.top_holdings
            ),
            bottom_holdings=tuple(
                CrossSectionEntryResponse.model_validate(h) for h in d.bottom_holdings
            ),
            industry_deviations=tuple(
                DeviationBarItemResponse.model_validate(b)
                for b in d.industry_deviations
            ),
            mcap_deviations=tuple(
                DeviationBarItemResponse.model_validate(b) for b in d.mcap_deviations
            ),
            holding_period=d.holding_period,
            decay_horizons=d.decay_horizons,
            fama_macbeth=(
                FamaMacBethSummaryResponse.model_validate(d.fama_macbeth)
                if d.fama_macbeth is not None
                else None
            ),
            annual_ic_matrix=tuple(
                AnnualIcRowResponse.model_validate(row) for row in d.annual_ic_matrix
            ),
            regime_source=d.regime_source,
            regime_dimension=d.regime_dimension,
            regime_fallback_reason=d.regime_fallback_reason,
        )
    )


@router.post(
    "/correlation-matrix",
    response_model=APIResponse[FactorCorrelationMatrixResponse],
    operation_id="research_compute_factor_correlation_matrix",
)
@inject
async def compute_factor_correlation_matrix(
    body: FactorCorrelationRequestBody,
    service: Annotated[FactorLabApplicationService, FromComponent()],
) -> APIResponse[FactorCorrelationMatrixResponse]:
    """Compute cross-sectional Spearman rank correlation matrix across factors."""
    clock = resolve_window_clock(body.start_date, body.end_date, body.as_of_date)
    req = FactorCorrelationUseCaseInput(
        named_expressions=[(item.name, item.expression) for item in body.factors],
        clock=clock,
        start_date=body.start_date,
        end_date=body.end_date,
        asset_class=body.asset_class,
        instrument_ids=(
            tuple(body.instrument_ids) if body.instrument_ids is not None else None
        ),
        mask=build_tradable_mask_config(body.mask),
        preprocess=build_preprocess_config(body.preprocess),
    )
    try:
        mat = await asyncio.to_thread(service.compute_correlation_matrix, req)
    except AppValidationError as exc:
        raise_factor_validation_error(exc)
    except (AppError, ValueError) as exc:
        raise_business_error(exc)

    return APIResponse(
        data=FactorCorrelationMatrixResponse(
            factor_names=mat.factor_names,
            matrix=mat.matrix,
            n_dates=mat.n_dates,
        )
    )


@router.post(
    "/combine",
    response_model=APIResponse[FactorCombineResponse],
    operation_id="research_combine_factors",
)
@inject
async def combine_factors(
    body: FactorCombineRequestBody,
    service: Annotated[FactorLabApplicationService, FromComponent()],
) -> APIResponse[FactorCombineResponse]:
    """Combine 2-6 factors with Drop-One marginal attribution and Block 2 draft."""
    clock = resolve_window_clock(body.start_date, body.end_date, body.as_of_date)
    req = FactorCombineUseCaseInput(
        factors=tuple(
            FactorCombineItemInput(name=item.name, expression=item.expression)
            for item in body.factors
        ),
        clock=clock,
        start_date=body.start_date,
        end_date=body.end_date,
        method=body.method,
        asset_class=body.asset_class,
        instrument_ids=(
            tuple(body.instrument_ids) if body.instrument_ids is not None else None
        ),
        mask=build_tradable_mask_config(body.mask),
        preprocess=build_preprocess_config(body.preprocess),
        holding_period=body.holding_period,
        n_quantiles=body.n_quantiles,
        ridge_train_window=body.ridge_train_window,
        ridge_rebalance_step=body.ridge_rebalance_step,
        ridge_alphas=body.ridge_alphas,
    )
    try:
        out = await asyncio.to_thread(service.combine, req)
    except AppValidationError as exc:
        raise_factor_validation_error(exc)
    except (AppError, ValueError) as exc:
        raise_business_error(exc)

    return APIResponse(
        data=FactorCombineResponse(
            method=out.method,
            weights=out.weights,
            composite_ic=out.composite_ic,
            composite_ir=out.composite_ir,
            composite_long_only_excess=out.composite_long_only_excess,
            n_dates=out.n_dates,
            drop_one=tuple(
                DropOneContributionResponse.model_validate(item)
                for item in out.drop_one
            ),
            block2_draft=StrategyBlock2DraftResponse(
                combine_method=out.block2_draft.combine_method,
                asset_class=out.block2_draft.asset_class,
                factors=[
                    StrategyBlock2FactorResponse.model_validate(f)
                    for f in out.block2_draft.factors
                ],
                holding_period=out.block2_draft.holding_period,
                composite_expression=out.block2_draft.composite_expression,
            ),
            rolling_weights=tuple(
                RollingRidgeFoldResponse.model_validate(fold)
                for fold in out.rolling_weights
            ),
        )
    )


@library_router.get(
    "/custom-factors",
    response_model=APIResponse[tuple[CustomFactorLibraryItemResponse, ...]],
    operation_id="research_list_custom_factors",
)
@inject
async def list_custom_factors(
    service: Annotated[FactorLabApplicationService, FromComponent()],
    asset_class: Annotated[AssetClassParam | None, Query()] = None,
) -> APIResponse[tuple[CustomFactorLibraryItemResponse, ...]]:
    """List persistent custom factors stored in workstation.sqlite."""
    rows = await asyncio.to_thread(service.list_custom_factors, asset_class=asset_class)
    return APIResponse(
        data=tuple(CustomFactorLibraryItemResponse.model_validate(r) for r in rows)
    )


@library_router.post(
    "/custom-factors",
    response_model=APIResponse[CustomFactorLibraryItemResponse],
    operation_id="research_upsert_custom_factor",
)
@inject
async def upsert_custom_factor(
    body: CustomFactorUpsertRequestBody,
    service: Annotated[FactorLabApplicationService, FromComponent()],
) -> APIResponse[CustomFactorLibraryItemResponse]:
    """Validate and persist a custom factor expression into workstation.sqlite."""
    try:
        row = await asyncio.to_thread(
            service.upsert_custom_factor,
            FactorCustomUpsertInput(
                name=body.name,
                expression=body.expression,
                asset_class=body.asset_class,
                category=body.category,
                description=body.description,
                tags=body.tags,
                last_ic=body.last_ic,
                last_icir=body.last_icir,
                factor_id=body.factor_id,
            ),
        )
    except AppValidationError as exc:
        raise_factor_validation_error(exc)
    except (AppError, ValueError) as exc:
        raise_business_error(exc)
    return APIResponse(data=CustomFactorLibraryItemResponse.model_validate(row))


@library_router.delete(
    "/custom-factors/{factor_id}",
    response_model=APIResponse[DeleteResearchItemResponse],
    operation_id="research_delete_custom_factor",
)
@inject
async def delete_custom_factor(
    factor_id: str,
    service: Annotated[FactorLabApplicationService, FromComponent()],
) -> APIResponse[DeleteResearchItemResponse]:
    """Delete one persisted custom factor by id."""
    deleted = await asyncio.to_thread(service.delete_custom_factor, factor_id)
    if not deleted:
        raise HTTPException(
            status_code=404, detail=f"custom factor not found: {factor_id}"
        )
    return APIResponse(data=DeleteResearchItemResponse(deleted=True, item_id=factor_id))


@library_router.get(
    "/external-signals",
    response_model=APIResponse[tuple[ExternalAlphaSignalResponse, ...]],
    operation_id="research_list_external_signals",
)
@inject
async def list_external_signals(
    service: Annotated[FactorLabApplicationService, FromComponent()],
) -> APIResponse[tuple[ExternalAlphaSignalResponse, ...]]:
    """List PIT-validated external alpha signals registered in workstation.sqlite."""
    rows = await asyncio.to_thread(service.list_external_signals)
    return APIResponse(
        data=tuple(ExternalAlphaSignalResponse.model_validate(r) for r in rows)
    )


@library_router.post(
    "/external-signals",
    response_model=APIResponse[ExternalAlphaSignalResponse],
    operation_id="research_register_external_signal",
)
@inject
async def register_external_signal(
    body: ExternalAlphaSignalRegisterRequestBody,
    service: Annotated[FactorLabApplicationService, FromComponent()],
) -> APIResponse[ExternalAlphaSignalResponse]:
    """Validate and register an external Parquet/CSV alpha signal file."""
    try:
        row = await asyncio.to_thread(
            service.register_external_signal_file,
            signal_name=body.signal_name,
            file_path=body.file_path,
            asset_class=body.asset_class,
            description=body.description,
        )
    except AppValidationError as exc:
        raise_factor_validation_error(exc)
    except (AppError, ValueError) as exc:
        raise_business_error(exc)
    return APIResponse(data=ExternalAlphaSignalResponse.model_validate(row))


@library_router.delete(
    "/external-signals/{signal_name}",
    response_model=APIResponse[DeleteResearchItemResponse],
    operation_id="research_delete_external_signal",
)
@inject
async def delete_external_signal(
    signal_name: str,
    service: Annotated[FactorLabApplicationService, FromComponent()],
) -> APIResponse[DeleteResearchItemResponse]:
    """Unregister an external alpha signal without deleting user disk files."""
    deleted = await asyncio.to_thread(service.delete_external_signal, signal_name)
    if not deleted:
        raise HTTPException(
            status_code=404, detail=f"external signal not found: {signal_name}"
        )
    return APIResponse(
        data=DeleteResearchItemResponse(deleted=True, item_id=signal_name)
    )
