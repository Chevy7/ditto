"""Strict HTTP DTOs for 5-block StrategySpec and Screener."""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from ditto_apps.models.backtest_dual_speed import (
    CapacityCurveResponse,
    FastScreenResponse,
    WalkForwardResponse,
)

__all__ = [
    "ActivateStrategyRequest",
    "AllocationRebalanceBlockRequest",
    "AllocationRebalanceBlockResponse",
    "AlphaFactorTermRequest",
    "AlphaFactorTermResponse",
    "AlphaRankingBlockRequest",
    "AlphaRankingBlockResponse",
    "CloneStrategyRequest",
    "CreateStrategyRequest",
    "ExecutionAssumptionsBlockRequest",
    "ExecutionAssumptionsBlockResponse",
    "RegimeExitBlockRequest",
    "RegimeExitBlockResponse",
    "RuleTriggerSummaryResponse",
    "RunScreenerRequest",
    "RunStrategyFastScreenRequest",
    "RunStrategyFullBacktestRequest",
    "ScreenerCandidateResponse",
    "ScreenerChangeItemResponse",
    "ScreenerChangeListResponse",
    "ScreenerChangeSourceResponse",
    "ScreenerFilterRuleRequest",
    "ScreenerFilterRuleResponse",
    "ScreenerRunSnapshotResponse",
    "ScreenerSpecRequest",
    "ScreenerSpecResponse",
    "ScreenerTemporalContextResponse",
    "ScreenerToStrategyDraftRequest",
    "ScreenerWatchedListResponse",
    "SpecFieldDiffResponse",
    "StrategyFullBacktestResponse",
    "StrategyPaperBindingReceiptResponse",
    "StrategySpecDiffResponse",
    "StrategySpecListResponse",
    "StrategySpecResponse",
    "UniverseMaskBlockRequest",
    "UniverseMaskBlockResponse",
    "UpdateStrategyRequest",
    "UpsertWatchedScreenerRequest",
]

_REQUEST_CONFIG = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)
_RESPONSE_CONFIG = ConfigDict(strict=True, frozen=True, from_attributes=True)


class UniverseMaskBlockRequest(BaseModel):
    """Block 1 · Universe & Mask request payload."""

    model_config = _REQUEST_CONFIG

    asset_class: Literal["stock", "etf"] = "stock"
    universe_id: str | None = Field(default=None, max_length=128)
    instrument_ids: list[int] | None = Field(default=None, max_length=5000)
    exclude_st: bool = True
    exclude_suspended: bool = True
    min_listing_days: int = Field(default=60, ge=0, le=3650)
    exclude_one_word_limit: bool = True
    allowed_boards: list[str] | None = Field(
        default_factory=lambda: ["MAIN", "CHINEXT", "STAR", "BSE"]
    )
    min_adv_20d: float = Field(default=0.0, ge=0.0)
    exclude_recent_unlock_30d: bool = False
    exclude_recent_holder_reduce_30d: bool = False
    exclude_recent_earnings_loss_30d: bool = False
    min_market_cap: float | None = Field(default=None, ge=0.0)
    max_market_cap: float | None = Field(default=None, gt=0.0)


class UniverseMaskBlockResponse(BaseModel):
    """Block 1 · Universe & Mask response payload."""

    model_config = _RESPONSE_CONFIG

    asset_class: Literal["stock", "etf"]
    universe_id: str | None
    instrument_ids: tuple[int, ...] | None
    exclude_st: bool
    exclude_suspended: bool
    min_listing_days: int
    exclude_one_word_limit: bool
    allowed_boards: tuple[str, ...] | None
    min_adv_20d: float
    exclude_recent_unlock_30d: bool
    exclude_recent_holder_reduce_30d: bool
    exclude_recent_earnings_loss_30d: bool
    min_market_cap: float | None
    max_market_cap: float | None


class AlphaFactorTermRequest(BaseModel):
    """One named factor expression term in Block 2."""

    model_config = _REQUEST_CONFIG

    name: str = Field(min_length=1, max_length=128)
    expression: str = Field(min_length=1, max_length=4000)
    weight: float = Field(default=1.0)
    direction: Literal["desc", "asc"] = "desc"


class AlphaFactorTermResponse(BaseModel):
    """One named factor expression term response."""

    model_config = _RESPONSE_CONFIG

    name: str
    expression: str
    weight: float
    direction: Literal["desc", "asc"]


class ScreenerFilterRuleRequest(BaseModel):
    """Optional threshold predicate over a scored column."""

    model_config = _REQUEST_CONFIG

    column: str = Field(min_length=1, max_length=128)
    operator: Literal["gt", "gte", "lt", "lte"]
    threshold: float
    label: str = Field(default="", max_length=256)


class ScreenerFilterRuleResponse(BaseModel):
    """Screener threshold predicate read model."""

    model_config = _RESPONSE_CONFIG

    column: str
    operator: Literal["gt", "gte", "lt", "lte"]
    threshold: float
    label: str


class AlphaRankingBlockRequest(BaseModel):
    """Block 2 · Alpha / Ranking request payload."""

    model_config = _REQUEST_CONFIG

    factors: list[AlphaFactorTermRequest] = Field(default_factory=list, max_length=20)
    composite_expression: str = Field(default="", max_length=8000)
    combine_method: Literal["equal_weight", "ic_weighted", "ic_ir_weighted"] = (
        "equal_weight"
    )
    holding_period: int = Field(default=5, ge=1, le=252)
    winsorize_mad: float | None = Field(default=3.0, gt=0.0)
    standardize: Literal["zscore", "rank", "none"] = "zscore"
    neutralize_industry: bool = False
    neutralize_size: bool = False
    top_k: int = Field(default=20, ge=1, le=500)
    filter_rules: list[ScreenerFilterRuleRequest] | None = Field(
        default=None, max_length=20
    )


class AlphaRankingBlockResponse(BaseModel):
    """Block 2 · Alpha / Ranking response payload."""

    model_config = _RESPONSE_CONFIG

    factors: tuple[AlphaFactorTermResponse, ...]
    composite_expression: str
    combine_method: Literal["equal_weight", "ic_weighted", "ic_ir_weighted"]
    holding_period: int
    winsorize_mad: float | None
    standardize: Literal["zscore", "rank", "none"]
    neutralize_industry: bool
    neutralize_size: bool
    top_k: int
    filter_rules: tuple[ScreenerFilterRuleResponse, ...] = ()


class RegimeExitBlockRequest(BaseModel):
    """Block 3 · Regime & Exit Overlay request payload."""

    model_config = _REQUEST_CONFIG

    macro_regime_filter: Literal["none", "risk_on_only", "defensive_cash"] = "none"
    breadth_min_ratio: float | None = Field(default=None, ge=0.0, le=1.0)
    trailing_stop_rate: float | None = Field(default=None, gt=0.0, lt=1.0)
    april_small_cap_empty: bool = False
    benchmark_ma_window: int | None = Field(default=None, ge=2, le=500)
    trailing_stop_mode: Literal["none", "hwm_pct", "atr_multiple"] = "none"
    trailing_stop_value: float | None = Field(default=None, gt=0.0)
    target_vol_annual: float | None = Field(default=None, gt=0.0)
    defensive_asset_instrument_id: int | None = Field(default=None, ge=1)


class RegimeExitBlockResponse(BaseModel):
    """Block 3 · Regime & Exit Overlay response payload."""

    model_config = _RESPONSE_CONFIG

    macro_regime_filter: Literal["none", "risk_on_only", "defensive_cash"]
    breadth_min_ratio: float | None
    trailing_stop_rate: float | None
    april_small_cap_empty: bool
    benchmark_ma_window: int | None
    trailing_stop_mode: Literal["none", "hwm_pct", "atr_multiple"] = "none"
    trailing_stop_value: float | None = None
    target_vol_annual: float | None = None
    defensive_asset_instrument_id: int | None = None


class AllocationRebalanceBlockRequest(BaseModel):
    """Block 4 · Allocation & Buffer Rebalance request payload."""

    model_config = _REQUEST_CONFIG

    allocation_method: Literal[
        "equal_weight",
        "inverse_vol",
        "score_weight",
        "risk_parity",
        "cvxpy_turnover_penalized",
        "cvxpy_cvar",
        "cvxpy_risk_parity",
    ] = "equal_weight"
    rebalance_freq: Literal["daily", "weekly", "monthly"] = "weekly"
    rebalance_interval_days: int | None = Field(default=None, ge=1, le=252)
    cash_target: float = Field(default=0.0, ge=0.0, lt=1.0)
    max_single_weight: float = Field(default=0.25, gt=0.0, le=1.0)
    min_weight: float = Field(default=0.0, ge=0.0, le=1.0)
    enter_rank: int = Field(default=20, ge=1, le=500)
    exit_rank: int = Field(default=30, ge=1, le=1000)
    turnover_penalty_lambda: float | None = Field(default=None, ge=0.0)
    max_industry_weight: float | None = Field(default=None, gt=0.0, le=1.0)


class AllocationRebalanceBlockResponse(BaseModel):
    """Block 4 · Allocation & Buffer Rebalance response payload."""

    model_config = _RESPONSE_CONFIG

    allocation_method: Literal[
        "equal_weight",
        "inverse_vol",
        "score_weight",
        "risk_parity",
        "cvxpy_turnover_penalized",
        "cvxpy_cvar",
        "cvxpy_risk_parity",
    ]
    rebalance_freq: Literal["daily", "weekly", "monthly"]
    rebalance_interval_days: int | None
    cash_target: float
    max_single_weight: float
    min_weight: float
    enter_rank: int
    exit_rank: int
    turnover_penalty_lambda: float | None = None
    max_industry_weight: float | None = None


class ExecutionAssumptionsBlockRequest(BaseModel):
    """Block 5 · Execution Assumptions request payload."""

    model_config = _REQUEST_CONFIG

    price_mode: Literal["next_open", "next_vwap", "close"] = "next_open"
    commission_rate: float = Field(default=0.0003, ge=0.0, le=0.05)
    stamp_duty_rate: float = Field(default=0.0005, ge=0.0, le=0.05)
    transfer_fee_rate: float = Field(default=0.00001, ge=0.0, le=0.05)
    base_slippage_bps: float = Field(default=2.0, ge=0.0, le=500.0)
    impact_model: Literal["none", "square_root"] = "square_root"
    impact_y: float = Field(default=0.25, ge=0.0, le=5.0)
    max_adv_participation: float = Field(default=0.05, gt=0.0, le=1.0)


class ExecutionAssumptionsBlockResponse(BaseModel):
    """Block 5 · Execution Assumptions response payload."""

    model_config = _RESPONSE_CONFIG

    price_mode: Literal["next_open", "next_vwap", "close"]
    commission_rate: float
    stamp_duty_rate: float
    transfer_fee_rate: float
    base_slippage_bps: float
    impact_model: Literal["none", "square_root"]
    impact_y: float
    max_adv_participation: float


class CreateStrategyRequest(BaseModel):
    """Create a fresh Draft 5-block StrategySpecV3."""

    model_config = _REQUEST_CONFIG

    strategy_id: str = Field(min_length=1, max_length=128)
    name: str = Field(min_length=1, max_length=256)
    description: str = Field(default="", max_length=2000)
    universe: UniverseMaskBlockRequest
    alpha: AlphaRankingBlockRequest
    regime: RegimeExitBlockRequest | None = None
    allocation: AllocationRebalanceBlockRequest | None = None
    execution: ExecutionAssumptionsBlockRequest | None = None
    auto_follow_paper: bool = False
    paper_price_mode: Literal["next_open", "next_vwap"] = "next_open"
    source_screener_id: str | None = Field(default=None, max_length=128)


class _DraftWriteRequest(BaseModel):
    """A client editing a reviewed draft pins both parts of its identity."""

    model_config = _REQUEST_CONFIG

    strategy_version: int | None = Field(default=None, ge=1)
    expected_spec_hash: str | None = Field(default=None, min_length=1)

    @model_validator(mode="after")
    def paired_revision(self) -> Self:
        if (self.strategy_version is None) != (self.expected_spec_hash is None):
            raise ValueError(
                "strategy_version and expected_spec_hash must be supplied together"
            )
        return self

    @property
    def expected_revision(self) -> tuple[int, str] | None:
        if self.strategy_version is None or self.expected_spec_hash is None:
            return None
        return self.strategy_version, self.expected_spec_hash


class UpdateStrategyRequest(_DraftWriteRequest):
    """Update a Draft 5-block StrategySpecV3 in place."""

    name: str | None = Field(default=None, min_length=1, max_length=256)
    description: str | None = Field(default=None, max_length=2000)
    universe: UniverseMaskBlockRequest | None = None
    alpha: AlphaRankingBlockRequest | None = None
    regime: RegimeExitBlockRequest | None = None
    allocation: AllocationRebalanceBlockRequest | None = None
    execution: ExecutionAssumptionsBlockRequest | None = None
    auto_follow_paper: bool | None = None
    paper_price_mode: Literal["next_open", "next_vwap"] | None = None


class ActivateStrategyRequest(_DraftWriteRequest):
    """Optional overrides and 1:1 Paper account binding on Draft activation."""

    auto_follow_paper: bool | None = None
    paper_price_mode: Literal["next_open", "next_vwap"] | None = None
    paper_binding_mode: (
        Literal["auto_create_dedicated", "bind_existing", "none"] | None
    ) = None
    target_paper_account_id: str | None = Field(
        default=None, min_length=1, max_length=128 + len("paper:")
    )
    initial_cash: float = Field(default=1_000_000.0, gt=0.0)
    confirm_rebind: bool = False
    expected_bound_strategy_id: str | None = Field(
        default=None, min_length=1, max_length=128 + len("portfolio:")
    )

    @model_validator(mode="after")
    def valid_rebind(self) -> Self:
        if self.expected_bound_strategy_id is not None and (
            not self.confirm_rebind or self.paper_binding_mode in {None, "none"}
        ):
            raise ValueError(
                "expected_bound_strategy_id requires a Paper rebind confirmation"
            )
        return self


class CloneStrategyRequest(BaseModel):
    """Clone any StrategySpecV3 state into a fresh Draft."""

    model_config = _REQUEST_CONFIG

    new_strategy_id: str | None = Field(default=None, min_length=1, max_length=128)
    new_name: str | None = Field(default=None, min_length=1, max_length=256)

    @field_validator("new_strategy_id", "new_name")
    @classmethod
    def reject_blank_target(cls, value: str | None) -> str | None:
        """Report an explicit blank on its own field before attempting a clone."""
        if value is not None and not value.strip():
            raise ValueError("克隆目标不能只含空白字符。")
        return value


class RunStrategyFastScreenRequest(BaseModel):
    """Trigger Track 1 vectorized fast-screen on a saved StrategySpecV3."""

    model_config = _REQUEST_CONFIG

    start_date: date = Field(strict=False)
    end_date: date = Field(strict=False)
    as_of_date: date | None = Field(default=None, strict=False)
    phase: Literal["PRE_OPEN", "POST_CLOSE"] = "POST_CLOSE"
    strategy_version: int | None = Field(default=None, gt=0)
    expected_spec_hash: str | None = Field(default=None, min_length=1)
    initial_cash: float = Field(default=1_000_000.0, gt=0.0)
    record_trial: bool = True


class RunStrategyFullBacktestRequest(BaseModel):
    """Trigger full realistic validation (impact + ADV + Buffer + WF + Capacity)."""

    model_config = _REQUEST_CONFIG

    start_date: date = Field(strict=False)
    end_date: date = Field(strict=False)
    as_of_date: date | None = Field(default=None, strict=False)
    phase: Literal["PRE_OPEN", "POST_CLOSE"] = "POST_CLOSE"
    strategy_version: int | None = Field(default=None, gt=0)
    expected_spec_hash: str | None = Field(default=None, min_length=1)
    initial_cash: float = Field(default=1_000_000.0, gt=0.0)
    include_walk_forward: bool = True
    include_capacity_curve: bool = True
    capital_tiers: list[float] = Field(
        default_factory=lambda: [500_000.0, 2_000_000.0, 10_000_000.0],
        min_length=1,
        max_length=8,
    )


class StrategyPaperBindingReceiptResponse(BaseModel):
    """Readback & activation receipt for 1:1 StrategyV3 -> Paper account binding."""

    model_config = _RESPONSE_CONFIG

    account_id: str
    account_name: str
    auto_follow: bool
    price_mode: Literal["next_open", "next_vwap"]
    account_created: bool = False
    initial_cash: float | None = None
    next_signal_date: str | None = None
    rebound_from_strategy_id: str | None = None
    rebound_from_strategy_name: str | None = None


class StrategySpecResponse(BaseModel):
    """Immutable 5-block StrategySpecV3 read model."""

    model_config = _RESPONSE_CONFIG

    strategy_id: str
    version: int
    name: str
    description: str
    universe: UniverseMaskBlockResponse
    alpha: AlphaRankingBlockResponse
    regime: RegimeExitBlockResponse
    allocation: AllocationRebalanceBlockResponse
    execution: ExecutionAssumptionsBlockResponse
    state: Literal["draft", "active", "archived"]
    parent_version: int | None
    parent_spec_hash: str | None
    auto_follow_paper: bool
    paper_price_mode: Literal["next_open", "next_vwap"]
    source_screener_id: str | None
    spec_hash: str
    created_at: datetime
    updated_at: datetime
    paper_binding: StrategyPaperBindingReceiptResponse | None = None


class StrategySpecListResponse(BaseModel):
    """Versions matching the requested strategy directory."""

    model_config = _RESPONSE_CONFIG

    strategies: tuple[StrategySpecResponse, ...]


class SpecFieldDiffResponse(BaseModel):
    """One field-level change between parent and current StrategySpecV3."""

    model_config = _RESPONSE_CONFIG

    block: str
    path: str
    before: object
    after: object
    change_type: Literal["added", "removed", "changed"]


class StrategySpecDiffResponse(BaseModel):
    """Parent-version field diff for one StrategySpecV3."""

    model_config = _RESPONSE_CONFIG

    strategy_id: str
    version: int
    spec_hash: str
    parent_version: int | None
    parent_spec_hash: str | None
    diffs: tuple[SpecFieldDiffResponse, ...]


class RuleTriggerSummaryResponse(BaseModel):
    """Deterministic Block 3/4 and A-share execution rule trigger counts."""

    model_config = _RESPONSE_CONFIG

    breadth_de_risk_days: int = 0
    macro_de_risk_days: int = 0
    benchmark_ma_de_risk_days: int = 0
    april_empty_days: int = 0
    trailing_stop_exits: int = 0
    single_weight_cap_clips: int = 0
    min_weight_drops: int = 0
    suspension_deferrals: int = 0
    one_word_limit_blocks: int = 0
    limit_blocks: int = 0
    adv_capped_orders: int = 0
    vol_target_de_risk_days: int = 0


class StrategyFullBacktestResponse(BaseModel):
    """Full realistic backtest bundle for a 5-block StrategySpecV3."""

    model_config = _RESPONSE_CONFIG

    strategy_id: str
    strategy_version: int
    spec_hash: str
    screen: FastScreenResponse
    walk_forward: WalkForwardResponse | None
    capacity: CapacityCurveResponse | None
    run_id: str | None = None
    engine_track: Literal["track1", "track2"] = "track2"
    verified_spec_hash: str | None = None
    rule_triggers: RuleTriggerSummaryResponse | None = None
    total_trades: int = 0
    final_nav: float | None = None


# ── Screener v2 DTOs (reusing Block 1 + Block 2) ──────────────────────────


class ScreenerSpecRequest(BaseModel):
    """Screener v2 specification strictly reusing Block 1 + Block 2."""

    model_config = _REQUEST_CONFIG

    screener_id: str = Field(min_length=1, max_length=128)
    name: str = Field(min_length=1, max_length=256)
    description: str = Field(default="", max_length=2000)
    universe: UniverseMaskBlockRequest
    alpha: AlphaRankingBlockRequest
    filter_rules: list[ScreenerFilterRuleRequest] = Field(
        default_factory=list, max_length=20
    )


class ScreenerSpecResponse(BaseModel):
    """Saved Screener v2 specification read model."""

    model_config = _RESPONSE_CONFIG

    screener_id: str
    name: str
    description: str
    spec_hash: str
    universe: UniverseMaskBlockResponse
    alpha: AlphaRankingBlockResponse
    filter_rules: tuple[ScreenerFilterRuleResponse, ...]


class UpsertWatchedScreenerRequest(BaseModel):
    """Register or update a daily post-close watched screener."""

    model_config = _REQUEST_CONFIG

    spec: ScreenerSpecRequest
    enabled: bool = True


class ScreenerWatchedListResponse(BaseModel):
    """List of watched daily post-close screeners."""

    model_config = _RESPONSE_CONFIG

    screeners: tuple[ScreenerSpecResponse, ...]


class RunScreenerRequest(BaseModel):
    """Execute Block 1+2 Screener v2 under explicit PIT QueryClock."""

    model_config = _REQUEST_CONFIG

    spec: ScreenerSpecRequest
    as_of_date: date = Field(strict=False)
    phase: Literal["PRE_OPEN", "POST_CLOSE"] = "POST_CLOSE"
    save_run: bool = True


class ScreenerTemporalContextResponse(BaseModel):
    """Explicit dual-temporal triad for screener runs and daily changes."""

    model_config = _RESPONSE_CONFIG

    observation_date: date
    basis_close_date: date
    earliest_executable_date: date


class ScreenerCandidateResponse(BaseModel):
    """One ranked candidate returned by Screener v2."""

    model_config = _RESPONSE_CONFIG

    instrument_id: int
    ticker: str
    name: str
    rank: int
    score: float
    hit_value: float | None
    threshold: float | None
    metric_label: str
    is_tradable: bool
    close: float | None
    sparkline_10d: tuple[float, ...]
    prev_rank: int | None = None
    stay_days: int = 1
    entry_rank_threshold: int | None = None
    exit_rank_threshold: int | None = None


class ScreenerRunSnapshotResponse(BaseModel):
    """Persisted post-close Screener v2 run snapshot."""

    model_config = _RESPONSE_CONFIG

    run_id: str
    screener_id: str
    screener_name: str
    spec_hash: str
    trade_date: date
    as_of_phase: Literal["PRE_OPEN", "POST_CLOSE"]
    candidates: tuple[ScreenerCandidateResponse, ...]
    created_at: datetime
    entry_rank_threshold: int | None = None
    exit_rank_threshold: int | None = None
    temporal_context: ScreenerTemporalContextResponse | None = None


class ScreenerChangeSourceResponse(BaseModel):
    """Per-screener add/exit provenance on an aggregated change row."""

    model_config = _RESPONSE_CONFIG

    screener_id: str
    screener_name: str
    change_kind: Literal["added", "exited"]
    current_date: date
    comparison_date: date
    rank: int | None
    score: float | None
    hit_value: float | None
    threshold: float | None
    metric_label: str
    prev_rank: int | None = None
    stay_days: int | None = None
    entry_rank_threshold: int | None = None
    exit_rank_threshold: int | None = None


class ScreenerChangeItemResponse(BaseModel):
    """Per-instrument aggregated Added/Exited row across 1+ watched screeners."""

    model_config = _RESPONSE_CONFIG

    instrument_id: int
    ticker: str
    name: str
    close: float | None
    sparkline_10d: tuple[float, ...]
    sources: tuple[ScreenerChangeSourceResponse, ...]


class ScreenerChangeListResponse(BaseModel):
    """Daily post-close aggregated Screener v2 Added/Exited change list."""

    model_config = _RESPONSE_CONFIG

    observation_date: date
    status: Literal[
        "no_watched_rules",
        "waiting_close",
        "no_comparable_prior",
        "no_changes",
        "changes_found",
    ]
    items: tuple[ScreenerChangeItemResponse, ...]
    comparable_screener_count: int
    watched_screener_count: int
    temporal_context: ScreenerTemporalContextResponse | None = None


class ScreenerToStrategyDraftRequest(BaseModel):
    """Lossless conversion of Screener Block 1+2 into a StrategySpecV3 Draft."""

    model_config = _REQUEST_CONFIG

    spec: ScreenerSpecRequest
    strategy_id: str = Field(min_length=1, max_length=128)
    name: str | None = Field(default=None, min_length=1, max_length=256)
    description: str | None = Field(default=None, max_length=2000)
