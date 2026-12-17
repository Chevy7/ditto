"""Strict HTTP DTOs for N4B multi-strategy StrategyPortfolio & netting routes."""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

__all__ = [
    "CreateStrategyPortfolioBody",
    "DeleteStrategyPortfolioResponse",
    "GenerateNettedSignalsBody",
    "JointCashSimulationResponse",
    "MemberSymbolContributionResponse",
    "NettedSignalItemResponse",
    "NettedSymbolDetailResponse",
    "PortfolioMemberBody",
    "PortfolioMemberResponse",
    "RollingCorrelationResponse",
    "SimulateJointCashBody",
    "StrategyPortfolioAnalyticsResponse",
    "StrategyPortfolioListResponse",
    "StrategyPortfolioNettedSignalsResponse",
    "StrategyPortfolioResponse",
    "UpdateStrategyPortfolioBody",
]

_REQUEST_CONFIG = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)
_RESPONSE_CONFIG = ConfigDict(strict=True, frozen=True, from_attributes=True)

type WeightingModeDTO = Literal["fixed", "inverse_vol", "risk_parity"]
type RebalanceSyncModeDTO = Literal["unified", "independent"]
type PortfolioStatusDTO = Literal["active", "paused", "archived"]


class PortfolioMemberBody(BaseModel):
    """Single member strategy entry when creating or updating a portfolio."""

    model_config = _REQUEST_CONFIG

    strategy_id: str = Field(min_length=1, max_length=128)
    fixed_weight: float | None = Field(default=None, gt=0.0, le=1.0)
    enabled: bool = True


class CreateStrategyPortfolioBody(BaseModel):
    """Request body for POST /api/v1/strategies/v3/portfolios."""

    model_config = _REQUEST_CONFIG

    portfolio_id: str | None = Field(default=None, min_length=1, max_length=128)
    name: str = Field(min_length=1, max_length=256)
    weighting_mode: WeightingModeDTO = "fixed"
    rebalance_sync_mode: RebalanceSyncModeDTO = "unified"
    members: list[PortfolioMemberBody] = Field(min_length=2, max_length=5)


class UpdateStrategyPortfolioBody(BaseModel):
    """Request body for PUT /api/v1/strategies/v3/portfolios/{portfolio_id}."""

    model_config = _REQUEST_CONFIG

    name: str = Field(min_length=1, max_length=256)
    weighting_mode: WeightingModeDTO = "fixed"
    rebalance_sync_mode: RebalanceSyncModeDTO = "unified"
    status: PortfolioStatusDTO = "active"
    members: list[PortfolioMemberBody] = Field(min_length=2, max_length=5)


class GenerateNettedSignalsBody(BaseModel):
    """Request body for generating cross-strategy netted signals."""

    model_config = _REQUEST_CONFIG

    signal_date: date | None = Field(default=None, strict=False)
    total_capital_cny: float = Field(default=1_000_000.0, gt=0.0)
    persist: bool = True


class PortfolioMemberResponse(BaseModel):
    """Serialized StrategyPortfolio member with strategy status metadata."""

    model_config = _RESPONSE_CONFIG

    strategy_id: str
    strategy_name: str
    strategy_state: str
    fixed_weight: float | None
    enabled: bool


class StrategyPortfolioResponse(BaseModel):
    """Serialized multi-strategy StrategyPortfolio."""

    model_config = _RESPONSE_CONFIG

    portfolio_id: str
    name: str
    weighting_mode: WeightingModeDTO
    rebalance_sync_mode: RebalanceSyncModeDTO
    status: PortfolioStatusDTO
    members: tuple[PortfolioMemberResponse, ...]
    created_at: datetime
    updated_at: datetime


class StrategyPortfolioListResponse(BaseModel):
    """Collection envelope for listing StrategyPortfolios."""

    model_config = _RESPONSE_CONFIG

    portfolios: tuple[StrategyPortfolioResponse, ...]


class DeleteStrategyPortfolioResponse(BaseModel):
    """Delete receipt for StrategyPortfolio."""

    model_config = _RESPONSE_CONFIG

    portfolio_id: str
    deleted: bool


class RollingCorrelationResponse(BaseModel):
    """Single rolling pairwise correlation data point."""

    model_config = _RESPONSE_CONFIG

    trade_date: str
    strategy_a: str
    strategy_b: str
    correlation: float


class StrategyPortfolioAnalyticsResponse(BaseModel):
    """Member weights, correlation matrix & combined synthetic performance."""

    model_config = _RESPONSE_CONFIG

    portfolio_id: str
    weighting_mode: WeightingModeDTO
    as_of_date: date
    lookback_days: int
    rolling_window: int
    strategy_ids: tuple[str, ...]
    member_weights: dict[str, float]
    correlation_matrix: tuple[tuple[float, ...], ...]
    rolling_correlations: tuple[RollingCorrelationResponse, ...]
    total_return: float
    annual_return: float
    annual_volatility: float
    sharpe: float
    max_drawdown: float
    calmar: float
    diversification_ratio: float
    nav_series: tuple[tuple[str, float], ...]


class MemberSymbolContributionResponse(BaseModel):
    """Single member strategy's contribution to one symbol's net target."""

    model_config = _RESPONSE_CONFIG

    strategy_id: str
    strategy_weight: float
    strategy_current_weight: float
    strategy_target_weight: float
    weighted_current_weight: float
    weighted_target_weight: float
    weighted_delta_weight: float


class NettedSymbolDetailResponse(BaseModel):
    """Per-instrument cross-strategy netting breakdown and offset savings."""

    model_config = _RESPONSE_CONFIG

    instrument_id: int
    ts_code: str
    name: str
    current_net_weight: float
    target_net_weight: float
    net_delta_weight: float
    gross_buy_weight: float
    gross_sell_weight: float
    offset_weight: float
    gross_turnover_weight: float
    net_turnover_weight: float
    saved_turnover_weight: float
    saved_notional_cny: float
    contributions: tuple[MemberSymbolContributionResponse, ...]


class NettedSignalItemResponse(BaseModel):
    """Unified netted signal item for next-session execution."""

    model_config = _RESPONSE_CONFIG

    signal_id: str
    instrument_id: int
    ts_code: str
    name: str
    direction: Literal["buy", "sell", "hold"]
    target_weight: float
    score: float
    rank: int
    reference_price: float
    is_one_word_limit: bool
    is_suspended: bool
    has_recent_unlock_30d: bool
    industry: str


class StrategyPortfolioNettedSignalsResponse(BaseModel):
    """Netted signal package & cross-strategy turnover savings report."""

    model_config = _RESPONSE_CONFIG

    portfolio_id: str
    portfolio_name: str
    package_id: str
    signal_date: date
    intended_trade_date: date
    weighting_mode: WeightingModeDTO
    total_capital_cny: float
    member_weights: dict[str, float]
    gross_turnover: float
    net_turnover: float
    saved_turnover: float
    netting_saved_cny: float
    netting_saved_cost_cny: float = 0.0
    netting_efficiency_pct: float
    items: tuple[NettedSignalItemResponse, ...]
    symbol_details: tuple[NettedSymbolDetailResponse, ...]


class SimulateJointCashBody(BaseModel):
    """Request body for true joint-cash multi-strategy Track 2 netting simulation."""

    model_config = _REQUEST_CONFIG

    start_date: date
    end_date: date
    as_of_date: date | None = None
    initial_cash_cny: float = Field(default=1_000_000.0, gt=0.0, le=1e12)
    commission_rate: float = Field(default=0.00025, ge=0.0, le=0.01)
    slippage_bps: float = Field(default=5.0, ge=0.0, le=200.0)
    enable_gc001: bool = False
    gc001_default_annual_rate: float = Field(default=0.018, ge=0.0, le=0.25)
    hedge_product: Literal["IF", "IC", "IM", "IH"] | None = None
    target_beta: float = Field(default=0.0, ge=0.0, le=1.5)


class JointCashSimulationResponse(BaseModel):
    """Realized single-pool joint-cash netting vs separate-sleeve baseline report."""

    model_config = _RESPONSE_CONFIG

    strategy_ids: tuple[str, ...]
    member_weights: dict[str, float]
    dates: tuple[str, ...]
    netted_nav_series: tuple[tuple[str, float], ...]
    unnetted_nav_series: tuple[tuple[str, float], ...]
    hedged_nav_series: tuple[tuple[str, float], ...] = ()
    gross_turnover: float
    net_turnover: float
    saved_turnover: float
    netting_efficiency_pct: float
    unnetted_total_cost_cny: float
    netted_total_cost_cny: float
    realized_netting_savings_cny: float
    gc001_repo_income_cny: float
    futures_hedge_pnl_cny: float
    futures_roll_cost_cny: float
    realized_unhedged_beta: float | None = None
    realized_hedged_beta: float | None = None
    netted_total_return: float
    unnetted_total_return: float
    netting_alpha_bps: float
    netted_sharpe: float
    netted_max_drawdown: float
    netted_order_count: int
    unnetted_order_count: int
