"""Strict HTTP DTOs for multi-run Backtest first-divergence-day comparison."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, model_validator

from ditto_apps.models.unit_normalization import map_domain_payload

__all__ = [
    "BacktestCostBreakdownResponse",
    "BacktestCostComparisonResponse",
    "BacktestDivergenceAnalysisResponse",
    "BacktestDivergenceComparisonResponse",
    "DivergencePointSeriesItemResponse",
    "Post5dImpactContributorResponse",
]

_RESPONSE_CONFIG = ConfigDict(strict=True, frozen=True, from_attributes=True)


class BacktestCostBreakdownResponse(BaseModel):
    """4-item execution cost breakdown (commission, stamp, transfer, slippage)."""

    model_config = _RESPONSE_CONFIG

    commission: float
    stamp_duty: float
    transfer_fee: float
    slippage: float
    total_cost: float


class BacktestCostComparisonResponse(BaseModel):
    """Baseline vs variant 4-item cost breakdown & delta."""

    model_config = _RESPONSE_CONFIG

    baseline: BacktestCostBreakdownResponse
    variant: BacktestCostBreakdownResponse
    delta: BacktestCostBreakdownResponse


class Post5dImpactContributorResponse(BaseModel):
    """Per-instrument post-5d impact strictly excluding divergence day."""

    model_config = _RESPONSE_CONFIG

    instrument_id: int
    symbol: str | None
    name: str | None
    impact_pp: float
    weight_diff: float
    window_start_date: str
    window_end_date: str
    includes_divergence_day: bool

    @model_validator(mode="before")
    @classmethod
    def _from_domain(cls, data: object) -> object:
        return map_domain_payload(
            data,
            pct_to_rate_fields={"weight_diff_pct": "weight_diff"},
        )


class DivergencePointSeriesItemResponse(BaseModel):
    """Aligned daily comparison series point."""

    model_config = _RESPONSE_CONFIG

    trade_date: str
    baseline_nav: float
    variant_nav: float
    baseline_daily_return_rate: float
    variant_daily_return_rate: float
    daily_return_diff_pp: float
    cumulative_gap_pp: float

    @model_validator(mode="before")
    @classmethod
    def _from_domain(cls, data: object) -> object:
        return map_domain_payload(
            data,
            pct_to_rate_fields={
                "baseline_daily_return_pct": "baseline_daily_return_rate",
                "variant_daily_return_pct": "variant_daily_return_rate",
            },
        )


class BacktestDivergenceAnalysisResponse(BaseModel):
    """First-divergence-day analysis strictly separating D0 from post-5d impact."""

    model_config = _RESPONSE_CONFIG

    is_coincident: bool
    summary_sentence: str
    first_divergence_date: str | None
    same_day_return_diff_pp: float
    post_5d_window_dates: tuple[str, ...]
    post_5d_cumulative_diff_pp: float
    post_5d_impact_contributors: tuple[Post5dImpactContributorResponse, ...]
    cost_breakdown: BacktestCostComparisonResponse
    aligned_series: tuple[DivergencePointSeriesItemResponse, ...]


class BacktestDivergenceComparisonResponse(BaseModel):
    """Response for ``GET /api/v1/backtests/compare-divergence``."""

    model_config = _RESPONSE_CONFIG

    baseline_run_id: str
    variant_run_id: str
    baseline_strategy_id: str
    variant_strategy_id: str
    analysis: BacktestDivergenceAnalysisResponse
