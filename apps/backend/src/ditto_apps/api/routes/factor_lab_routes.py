"""In-memory Factor Lab HTTP routes (/api/v1/research/factors/*)."""

from __future__ import annotations

import asyncio
from typing import Annotated

from dishka import FromComponent
from dishka.integrations.fastapi import inject
from ditto_application.exceptions import AppError, AppValidationError
from ditto_application.factor_engine.combiner import (
    FactorCombineItem,
    FactorCombineRequest,
    FactorCombinerService,
)
from ditto_application.factor_engine.pipeline import (
    FactorCorrelationOptions,
    FactorEvaluationRequest,
    FactorLabService,
    PreprocessConfig,
)
from ditto_application.factor_engine.tradable_mask import TradableMaskConfig
from ditto_kernel.query_clock import QueryClock
from fastapi import APIRouter

from ditto_apps.api.errors import UnprocessableEntityError, raise_business_error
from ditto_apps.models.common import APIResponse
from ditto_apps.models.factor_lab import (
    CrossSectionEntryResponse,
    DeviationBarItemResponse,
    DropOneContributionResponse,
    FactorCombineRequestBody,
    FactorCombineResponse,
    FactorCorrelationMatrixResponse,
    FactorCorrelationRequestBody,
    FactorEvaluateRequestBody,
    FactorEvaluateResponse,
    FactorLabPresetResponse,
    FactorMaskConfigRequest,
    FactorPreprocessConfigRequest,
    FactorSchemaDictionaryResponse,
    HorizonDecayPointResponse,
    MonthlyIcPointResponse,
    OperatorDocResponse,
    QuantilePerformanceResponse,
    RankAutocorrPointResponse,
    RegimeIcPointResponse,
    RollingIrPointResponse,
    SchemaFieldDocResponse,
    StrategyBlock2DraftResponse,
    TradableMaskSummaryResponse,
)

router = APIRouter(prefix="/research/factors", tags=["research"])


def _to_mask(req: FactorMaskConfigRequest) -> TradableMaskConfig:
    return TradableMaskConfig(
        exclude_st=req.exclude_st,
        exclude_suspended=req.exclude_suspended,
        min_listing_days=req.min_listing_days,
        exclude_one_word_limit=req.exclude_one_word_limit,
        allowed_boards=req.allowed_boards,
        min_adv_20d=req.min_adv_20d,
        exclude_recent_unlock_30d=req.exclude_recent_unlock_30d,
        exclude_recent_holder_reduce_30d=req.exclude_recent_holder_reduce_30d,
        exclude_recent_earnings_loss_30d=req.exclude_recent_earnings_loss_30d,
    )


def _to_preprocess(req: FactorPreprocessConfigRequest) -> PreprocessConfig:
    return PreprocessConfig(
        winsorize_mad=req.winsorize_mad,
        mad_multiplier=req.mad_multiplier,
        fill_industry_median=req.fill_industry_median,
        neutralize_industry_size=req.neutralize_industry_size,
        standardize=req.standardize,
    )


@router.get(
    "/schema-dictionary",
    response_model=APIResponse[FactorSchemaDictionaryResponse],
    operation_id="research_get_factor_schema_dictionary",
)
@inject
async def get_factor_schema_dictionary(
    service: Annotated[FactorLabService, FromComponent()],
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
    service: Annotated[FactorLabService, FromComponent()],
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
    service: Annotated[FactorLabService, FromComponent()],
) -> APIResponse[FactorEvaluateResponse]:
    """Compile and evaluate a factor DSL expression in memory."""
    if body.start_date > body.end_date:
        raise UnprocessableEntityError(
            "start_date must be on or before end_date",
            error_code="INVALID_DATE_RANGE",
        )
    clock = QueryClock.post_close(body.as_of_date or body.end_date)
    req = FactorEvaluationRequest(
        expression=body.expression,
        clock=clock,
        start_date=body.start_date,
        end_date=body.end_date,
        asset_class=body.asset_class,
        instrument_ids=(
            tuple(body.instrument_ids) if body.instrument_ids is not None else None
        ),
        benchmark_code=body.benchmark_code,
        mask=_to_mask(body.mask),
        preprocess=_to_preprocess(body.preprocess),
        holding_period=body.holding_period,
        n_quantiles=body.n_quantiles,
        rolling_ir_window=body.rolling_ir_window,
        cost_bps_one_way=body.cost_bps_one_way,
        top_k=body.top_k,
    )
    try:
        out = await asyncio.to_thread(service.evaluate, req)
    except AppValidationError as exc:
        raise UnprocessableEntityError(
            str(exc), error_code="FACTOR_EXPRESSION_COMPILE_ERROR"
        ) from exc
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
    service: Annotated[FactorLabService, FromComponent()],
) -> APIResponse[FactorCorrelationMatrixResponse]:
    """Compute cross-sectional Spearman rank correlation matrix across factors."""
    if body.start_date > body.end_date:
        raise UnprocessableEntityError(
            "start_date must be on or before end_date",
            error_code="INVALID_DATE_RANGE",
        )
    clock = QueryClock.post_close(body.as_of_date or body.end_date)
    opts = FactorCorrelationOptions(
        instrument_ids=(
            tuple(body.instrument_ids) if body.instrument_ids is not None else None
        ),
        mask=_to_mask(body.mask),
        preprocess=_to_preprocess(body.preprocess),
    )
    try:
        mat = await asyncio.to_thread(
            service.compute_correlation_matrix,
            named_expressions=[(item.name, item.expression) for item in body.factors],
            clock=clock,
            start_date=body.start_date,
            end_date=body.end_date,
            asset_class=body.asset_class,
            options=opts,
        )
    except AppValidationError as exc:
        raise UnprocessableEntityError(
            str(exc), error_code="FACTOR_EXPRESSION_COMPILE_ERROR"
        ) from exc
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
    service: Annotated[FactorCombinerService, FromComponent()],
) -> APIResponse[FactorCombineResponse]:
    """Combine 2-6 factors with Drop-One marginal attribution and Block 2 draft."""
    if body.start_date > body.end_date:
        raise UnprocessableEntityError(
            "start_date must be on or before end_date",
            error_code="INVALID_DATE_RANGE",
        )
    clock = QueryClock.post_close(body.as_of_date or body.end_date)
    req = FactorCombineRequest(
        factors=tuple(
            FactorCombineItem(name=item.name, expression=item.expression)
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
        mask=_to_mask(body.mask),
        preprocess=_to_preprocess(body.preprocess),
        holding_period=body.holding_period,
        n_quantiles=body.n_quantiles,
    )
    try:
        out = await asyncio.to_thread(service.combine, req)
    except AppValidationError as exc:
        raise UnprocessableEntityError(
            str(exc), error_code="FACTOR_EXPRESSION_COMPILE_ERROR"
        ) from exc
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
                factors=list(out.block2_draft.factors),
                holding_period=out.block2_draft.holding_period,
                composite_expression=out.block2_draft.composite_expression,
            ),
        )
    )
