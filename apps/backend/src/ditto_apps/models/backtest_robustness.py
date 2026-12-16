"""Pydantic HTTP DTOs for Stage N4C backtest robustness stress 3-pack."""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ditto_apps.models.backtest_dual_speed import PriceModeParam, RebalanceFreqParam
from ditto_apps.models.factor_lab import (
    AssetClassParam,
    FactorMaskConfigRequest,
    FactorPreprocessConfigRequest,
)

__all__ = [
    "BlockBootstrapRequestBody",
    "BlockBootstrapResponse",
    "BootstrapQuantilesResponse",
    "CostSensitivityPointResponse",
    "CostSensitivityRequestBody",
    "CostSensitivityResponse",
    "RebalanceTimingSensitivityRequestBody",
    "RebalanceTimingSensitivityResponse",
    "RebalanceTimingSlotResponse",
]

_REQUEST_CONFIG = ConfigDict(extra="forbid")
_RESPONSE_CONFIG = ConfigDict(extra="forbid", from_attributes=True)
_MAX_WEEKDAY_SLOT = 4


class RebalanceTimingSensitivityRequestBody(BaseModel):
    """5-slot weekday rebalance-timing sensitivity request."""

    model_config = _REQUEST_CONFIG

    start_date: date
    end_date: date
    as_of_date: date | None = None
    strategy_id: str | None = Field(default=None, min_length=1, max_length=128)
    expression: str | None = Field(default=None, min_length=1, max_length=4096)
    asset_class: AssetClassParam = "stock"
    instrument_ids: list[int] | None = None
    initial_cash: float = Field(default=1_000_000.0, gt=0.0)
    rebalance_freq: RebalanceFreqParam = "weekly"
    rebalance_interval_days: int | None = Field(default=None, ge=1, le=244)
    price_mode: PriceModeParam = "next_open"
    top_k: int = Field(default=20, ge=1, le=500)
    commission_rate: float = Field(default=0.0003, ge=0.0, le=0.05)
    stamp_duty_rate: float = Field(default=0.0005, ge=0.0, le=0.05)
    transfer_fee_rate: float = Field(default=0.00001, ge=0.0, le=0.01)
    base_slippage_bps: float = Field(default=2.0, ge=0.0, le=500.0)
    impact_y: float = Field(default=0.25, ge=0.0, le=5.0)
    max_adv_participation: float = Field(default=0.05, ge=0.0, le=1.0)
    slots: list[int] = Field(
        default_factory=lambda: [0, 1, 2, 3, 4],
        min_length=1,
        max_length=5,
    )
    mask: FactorMaskConfigRequest = Field(default_factory=FactorMaskConfigRequest)
    preprocess: FactorPreprocessConfigRequest = Field(
        default_factory=FactorPreprocessConfigRequest
    )

    @model_validator(mode="after")
    def _validate_target(self) -> RebalanceTimingSensitivityRequestBody:
        if not self.strategy_id and not self.expression:
            raise ValueError("either strategy_id or expression must be provided")
        if any(s < 0 or s > _MAX_WEEKDAY_SLOT for s in self.slots):
            raise ValueError("slots entries must be in 0..4 (Mon..Fri)")
        return self


class RebalanceTimingSlotResponse(BaseModel):
    """Single weekday/offset slot performance in the rebalance luck matrix."""

    model_config = _RESPONSE_CONFIG

    slot_index: int
    weekday_label: str
    annual_return_pct: float
    total_return_pct: float
    sharpe: float
    max_drawdown_pct: float
    calmar: float
    total_turnover: float
    rebalance_count: int
    nav_preview: tuple[float, ...]


class RebalanceTimingSensitivityResponse(BaseModel):
    """5-slot weekday rebalance-timing sensitivity matrix and robustness verdict."""

    model_config = _RESPONSE_CONFIG

    strategy_id: str | None
    rebalance_freq: str
    slots: tuple[RebalanceTimingSlotResponse, ...]
    sharpe_mean: float
    sharpe_std: float
    sharpe_min: float
    sharpe_max: float
    sharpe_range: float
    annual_return_mean_pct: float
    annual_return_std_pct: float
    annual_return_range_pct: float
    max_drawdown_worst_pct: float
    best_slot_index: int
    worst_slot_index: int
    robustness_grade: Literal["robust", "moderate", "luck_sensitive"]
    assessment_note: str
    elapsed_ms: float


class CostSensitivityRequestBody(BaseModel):
    """Transaction cost slippage & impact multiplier sensitivity request."""

    model_config = _REQUEST_CONFIG

    start_date: date
    end_date: date
    as_of_date: date | None = None
    strategy_id: str | None = Field(default=None, min_length=1, max_length=128)
    expression: str | None = Field(default=None, min_length=1, max_length=4096)
    asset_class: AssetClassParam = "stock"
    instrument_ids: list[int] | None = None
    initial_cash: float = Field(default=1_000_000.0, gt=0.0)
    rebalance_freq: RebalanceFreqParam = "weekly"
    rebalance_interval_days: int | None = Field(default=None, ge=1, le=244)
    price_mode: PriceModeParam = "next_open"
    top_k: int = Field(default=20, ge=1, le=500)
    commission_rate: float = Field(default=0.0003, ge=0.0, le=0.05)
    stamp_duty_rate: float = Field(default=0.0005, ge=0.0, le=0.05)
    transfer_fee_rate: float = Field(default=0.00001, ge=0.0, le=0.01)
    base_slippage_bps: float = Field(default=2.0, ge=0.0, le=500.0)
    impact_y: float = Field(default=0.25, ge=0.0, le=5.0)
    max_adv_participation: float = Field(default=0.05, ge=0.0, le=1.0)
    multipliers: list[float] = Field(
        default_factory=lambda: [1.0, 1.5, 2.0, 3.0],
        min_length=2,
        max_length=10,
    )
    mask: FactorMaskConfigRequest = Field(default_factory=FactorMaskConfigRequest)
    preprocess: FactorPreprocessConfigRequest = Field(
        default_factory=FactorPreprocessConfigRequest
    )

    @model_validator(mode="after")
    def _validate_target(self) -> CostSensitivityRequestBody:
        if not self.strategy_id and not self.expression:
            raise ValueError("either strategy_id or expression must be provided")
        if any(m < 0.0 for m in self.multipliers):
            raise ValueError("multipliers must be non-negative")
        return self


class CostSensitivityPointResponse(BaseModel):
    """Strategy metrics at one slippage & market-impact cost multiplier."""

    model_config = _RESPONSE_CONFIG

    multiplier: float
    base_slippage_bps: float
    impact_y: float
    total_return_pct: float
    annual_return_pct: float
    sharpe: float
    max_drawdown_pct: float
    calmar: float
    total_turnover: float
    total_fees: float
    total_slippage: float
    cost_drag_pct: float
    nav_preview: tuple[float, ...]


class CostSensitivityResponse(BaseModel):
    """Transaction cost decay curve with interpolated breakeven cost multiple."""

    model_config = _RESPONSE_CONFIG

    strategy_id: str | None
    points: tuple[CostSensitivityPointResponse, ...]
    breakeven_cost_multiple: float | None
    breakeven_status: Literal[
        "interpolated", "extrapolated", "already_negative", "insensitive"
    ]
    baseline_sharpe: float
    worst_sharpe: float
    elapsed_ms: float


class BlockBootstrapRequestBody(BaseModel):
    """Deterministic Block Bootstrap Monte Carlo stress request."""

    model_config = _REQUEST_CONFIG

    run_id: str | None = Field(default=None, min_length=1, max_length=128)
    daily_returns: list[float] | None = Field(
        default=None, min_length=2, max_length=20_000
    )
    block_size: int = Field(default=10, ge=1, le=252)
    n_samples: int = Field(default=1000, ge=50, le=10_000)
    seed: int = Field(default=42, ge=0, le=2_147_483_647)
    initial_nav: float = Field(default=1.0, gt=0.0)

    @model_validator(mode="after")
    def _validate_source(self) -> BlockBootstrapRequestBody:
        if not self.run_id and not self.daily_returns:
            raise ValueError("either run_id or daily_returns must be provided")
        return self


class BootstrapQuantilesResponse(BaseModel):
    """Monotonic quantile confidence summary across Monte Carlo realizations."""

    model_config = _RESPONSE_CONFIG

    p01: float
    p05: float
    p50: float
    p95: float
    p99: float
    mean: float
    std: float


class BlockBootstrapResponse(BaseModel):
    """Deterministic Block Bootstrap drawdown & terminal NAV confidence intervals."""

    model_config = _RESPONSE_CONFIG

    source: str
    run_id: str | None
    seed: int
    block_size: int
    effective_block_size: int
    n_samples: int
    n_observations: int
    initial_nav: float
    observed_max_drawdown_pct: float
    observed_terminal_return_pct: float
    observed_terminal_nav: float
    observed_sharpe: float
    observed_lag1_autocorr: float
    bootstrap_mean_lag1_autocorr: float
    prob_loss: float
    max_drawdown_pct: BootstrapQuantilesResponse
    terminal_return_pct: BootstrapQuantilesResponse
    terminal_nav: BootstrapQuantilesResponse
    sharpe: BootstrapQuantilesResponse
    elapsed_ms: float
