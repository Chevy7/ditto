"""
Application-layer input DTOs for StrategySpec and Screener v2.

Keeps HTTP route handlers strictly isolated from capability packages by
translating plain input structures inside ``ditto_application``.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Literal

from ditto_strategy.specs.models import (
    DEFAULT_ALLOWED_BOARDS_V3,
    AllocationMethodV3,
    AllocationRebalanceBlock,
    AlphaFactorTerm,
    AlphaRankingBlock,
    AssetClassV3,
    CombineMethodV3,
    ExecutionAssumptionsBlock,
    ImpactModelV3,
    MacroRegimeFilterV3,
    PaperPriceModeV3,
    PriceModeV3,
    RebalanceFreqV3,
    RegimeExitBlock,
    ScreenerFilterRule,
    StandardizeMethodV3,
    StrategySpec,
    StrategySpecValidationError,
    TrailingStopModeV3,
    UniverseMaskBlock,
)
from ditto_strategy.specs.screener import ScreenerSpec

from ditto_application.exceptions import AppCommandError
from ditto_application.processes.execution.dual_speed_backtest import (
    CapacityCurveOutput,
    FastScreenOutput,
    WalkForwardOutput,
)

__all__ = [
    "AllocationRebalanceInput",
    "AlphaFactorInput",
    "AlphaRankingInput",
    "ExecutionAssumptionsInput",
    "FullBacktestOutput",
    "FullBacktestRequest",
    "PaperBindingMode",
    "RegimeExitInput",
    "RuleTriggerSummary",
    "ScreenerFilterRuleInput",
    "ScreenerSpecInput",
    "StrategyActivationOutput",
    "StrategyCreateInput",
    "StrategyPaperBindingReceipt",
    "StrategyUpdateInput",
    "UniverseMaskInput",
    "to_allocation_block",
    "to_alpha_block",
    "to_execution_block",
    "to_regime_block",
    "to_screener_spec",
    "to_universe_block",
]


@dataclass(frozen=True, slots=True)
class UniverseMaskInput:
    """Application input for Block 1 (Universe & Mask)."""

    asset_class: AssetClassV3 = "stock"
    universe_id: str | None = None
    instrument_ids: tuple[int, ...] | None = None
    exclude_st: bool = True
    exclude_suspended: bool = True
    min_listing_days: int = 60
    exclude_one_word_limit: bool = True
    allowed_boards: tuple[str, ...] | None = DEFAULT_ALLOWED_BOARDS_V3
    min_adv_20d: float = 0.0
    exclude_recent_unlock_30d: bool = False
    exclude_recent_holder_reduce_30d: bool = False
    exclude_recent_earnings_loss_30d: bool = False
    min_market_cap: float | None = None
    max_market_cap: float | None = None


@dataclass(frozen=True, slots=True)
class AlphaFactorInput:
    """Application input for one named Block 2 factor expression."""

    name: str
    expression: str
    weight: float = 1.0
    direction: Literal["desc", "asc"] = "desc"


@dataclass(frozen=True, slots=True)
class AlphaRankingInput:
    """Application input for Block 2 (Alpha / Ranking)."""

    factors: tuple[AlphaFactorInput, ...] = ()
    composite_expression: str = ""
    combine_method: CombineMethodV3 = "equal_weight"
    holding_period: int = 5
    winsorize_mad: float | None = 3.0
    standardize: StandardizeMethodV3 = "zscore"
    neutralize_industry: bool = False
    neutralize_size: bool = False
    top_k: int = 20
    filter_rules: tuple[ScreenerFilterRuleInput, ...] = ()


@dataclass(frozen=True, slots=True)
class RegimeExitInput:
    """Application input for Block 3 (Regime & Exit Overlay)."""

    macro_regime_filter: MacroRegimeFilterV3 = "none"
    breadth_min_ratio: float | None = None
    trailing_stop_rate: float | None = None
    april_small_cap_empty: bool = False
    benchmark_ma_window: int | None = None
    trailing_stop_mode: TrailingStopModeV3 = "none"
    trailing_stop_value: float | None = None
    target_vol_annual: float | None = None
    defensive_asset_instrument_id: int | None = None


@dataclass(frozen=True, slots=True)
class AllocationRebalanceInput:
    """Application input for Block 4 (Allocation & Buffer Rebalance)."""

    allocation_method: AllocationMethodV3 = "equal_weight"
    rebalance_freq: RebalanceFreqV3 = "weekly"
    rebalance_interval_days: int | None = None
    cash_target: float = 0.0
    max_single_weight: float = 0.25
    min_weight: float = 0.0
    enter_rank: int = 20
    exit_rank: int = 30
    turnover_penalty_lambda: float | None = None
    max_industry_weight: float | None = None


@dataclass(frozen=True, slots=True)
class ExecutionAssumptionsInput:
    """Application input for Block 5 (Execution Assumptions)."""

    price_mode: PriceModeV3 = "next_open"
    commission_rate: float = 0.0003
    stamp_duty_rate: float = 0.0005
    transfer_fee_rate: float = 0.00001
    base_slippage_bps: float = 2.0
    impact_model: ImpactModelV3 = "square_root"
    impact_y: float = 0.25
    max_adv_participation: float = 0.05


@dataclass(frozen=True, slots=True)
class ScreenerFilterRuleInput:
    """Application input for one threshold rule on Screener v2."""

    column: str
    operator: Literal["gt", "gte", "lt", "lte"]
    threshold: float
    label: str = ""


@dataclass(frozen=True, slots=True)
class ScreenerSpecInput:
    """Application input for Screener v2 (Block 1 + Block 2 + filter rules)."""

    screener_id: str
    name: str
    universe: UniverseMaskInput
    alpha: AlphaRankingInput
    filter_rules: tuple[ScreenerFilterRuleInput, ...] = ()
    description: str = ""


@dataclass(frozen=True, slots=True)
class StrategyCreateInput:
    """Application command input to create a Draft StrategySpec."""

    strategy_id: str
    name: str
    universe: UniverseMaskInput
    alpha: AlphaRankingInput
    description: str = ""
    regime: RegimeExitInput | None = None
    allocation: AllocationRebalanceInput | None = None
    execution: ExecutionAssumptionsInput | None = None
    auto_follow_paper: bool = False
    paper_price_mode: PaperPriceModeV3 = "next_open"
    source_screener_id: str | None = None


@dataclass(frozen=True, slots=True)
class StrategyUpdateInput:
    """Application command input to update a Draft StrategySpec in place."""

    name: str | None = None
    description: str | None = None
    universe: UniverseMaskInput | None = None
    alpha: AlphaRankingInput | None = None
    regime: RegimeExitInput | None = None
    allocation: AllocationRebalanceInput | None = None
    execution: ExecutionAssumptionsInput | None = None
    auto_follow_paper: bool | None = None
    paper_price_mode: PaperPriceModeV3 | None = None


type PaperBindingMode = Literal["auto_create_dedicated", "bind_existing", "none"]


@dataclass(frozen=True, slots=True)
class StrategyPaperBindingReceipt:
    """Readback & activation receipt for 1:1 StrategyV3 -> Paper account binding."""

    account_id: str
    account_name: str
    auto_follow: bool
    price_mode: PaperPriceModeV3
    account_created: bool = False
    initial_cash: float | None = None
    next_signal_date: str | None = None
    rebound_from_strategy_id: str | None = None
    rebound_from_strategy_name: str | None = None


@dataclass(frozen=True, slots=True)
class StrategyActivationOutput:
    """Combined StrategyV3 activation result with optional Paper binding receipt."""

    spec: StrategySpec
    paper_binding: StrategyPaperBindingReceipt | None = None


@dataclass(frozen=True, slots=True)
class FullBacktestRequest:
    """Parameters for running realistic full backtest validation on a StrategySpec."""

    start_date: date
    end_date: date
    as_of_date: date | None = None
    phase: Literal["PRE_OPEN", "POST_CLOSE"] = "POST_CLOSE"
    strategy_version: int | None = None
    expected_spec_hash: str | None = None
    initial_cash: float = 1_000_000.0
    code_version: str = ""
    include_walk_forward: bool = True
    include_capacity_curve: bool = True
    capital_tiers: tuple[float, ...] = (500_000.0, 2_000_000.0, 10_000_000.0)


@dataclass(frozen=True, slots=True)
class RuleTriggerSummary:
    """Deterministic counts of Block 3 / Block 4 / A-share execution rule triggers."""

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

    def to_dict(self) -> dict[str, int]:
        """Serialize trigger counts into a JSON-ready mapping."""
        return {
            "breadth_de_risk_days": self.breadth_de_risk_days,
            "macro_de_risk_days": self.macro_de_risk_days,
            "benchmark_ma_de_risk_days": self.benchmark_ma_de_risk_days,
            "april_empty_days": self.april_empty_days,
            "trailing_stop_exits": self.trailing_stop_exits,
            "single_weight_cap_clips": self.single_weight_cap_clips,
            "min_weight_drops": self.min_weight_drops,
            "suspension_deferrals": self.suspension_deferrals,
            "one_word_limit_blocks": self.one_word_limit_blocks,
            "limit_blocks": self.limit_blocks,
            "adv_capped_orders": self.adv_capped_orders,
            "vol_target_de_risk_days": self.vol_target_de_risk_days,
        }


@dataclass(frozen=True, slots=True)
class FullBacktestOutput:
    """Realistic full-backtest validation bundle for a 5-block StrategySpec."""

    strategy_id: str
    strategy_version: int
    spec_hash: str
    screen: FastScreenOutput
    walk_forward: WalkForwardOutput | None
    capacity: CapacityCurveOutput | None
    run_id: str | None = None
    engine_track: Literal["track1", "track2"] = "track2"
    verified_spec_hash: str | None = None
    rule_triggers: RuleTriggerSummary | None = None
    total_trades: int = 0
    final_nav: float | None = None


def to_universe_block(inp: UniverseMaskInput) -> UniverseMaskBlock:
    """Translate ``UniverseMaskInput`` into domain ``UniverseMaskBlock``."""
    try:
        return UniverseMaskBlock(
            asset_class=inp.asset_class,
            universe_id=inp.universe_id,
            instrument_ids=inp.instrument_ids,
            exclude_st=inp.exclude_st,
            exclude_suspended=inp.exclude_suspended,
            min_listing_days=inp.min_listing_days,
            exclude_one_word_limit=inp.exclude_one_word_limit,
            allowed_boards=inp.allowed_boards,
            min_adv_20d=inp.min_adv_20d,
            exclude_recent_unlock_30d=inp.exclude_recent_unlock_30d,
            exclude_recent_holder_reduce_30d=inp.exclude_recent_holder_reduce_30d,
            exclude_recent_earnings_loss_30d=inp.exclude_recent_earnings_loss_30d,
            min_market_cap=inp.min_market_cap,
            max_market_cap=inp.max_market_cap,
        )
    except StrategySpecValidationError as exc:
        raise AppCommandError(str(exc)) from exc


def to_alpha_block(inp: AlphaRankingInput) -> AlphaRankingBlock:
    """Translate ``AlphaRankingInput`` into domain ``AlphaRankingBlock``."""
    try:
        return AlphaRankingBlock(
            factors=tuple(
                AlphaFactorTerm(
                    name=f.name,
                    expression=f.expression,
                    weight=f.weight,
                    direction=f.direction,
                )
                for f in inp.factors
            ),
            composite_expression=inp.composite_expression,
            combine_method=inp.combine_method,
            holding_period=inp.holding_period,
            winsorize_mad=inp.winsorize_mad,
            standardize=inp.standardize,
            neutralize_industry=inp.neutralize_industry,
            neutralize_size=inp.neutralize_size,
            top_k=inp.top_k,
            filter_rules=tuple(
                ScreenerFilterRule(
                    column=r.column,
                    operator=r.operator,
                    threshold=r.threshold,
                    label=r.label,
                )
                for r in inp.filter_rules
            ),
        )
    except StrategySpecValidationError as exc:
        raise AppCommandError(str(exc)) from exc


def to_regime_block(inp: RegimeExitInput) -> RegimeExitBlock:
    """Translate ``RegimeExitInput`` into domain ``RegimeExitBlock``."""
    try:
        return RegimeExitBlock(
            macro_regime_filter=inp.macro_regime_filter,
            breadth_min_ratio=inp.breadth_min_ratio,
            trailing_stop_rate=inp.trailing_stop_rate,
            april_small_cap_empty=inp.april_small_cap_empty,
            benchmark_ma_window=inp.benchmark_ma_window,
            trailing_stop_mode=inp.trailing_stop_mode,
            trailing_stop_value=inp.trailing_stop_value,
            target_vol_annual=inp.target_vol_annual,
            defensive_asset_instrument_id=inp.defensive_asset_instrument_id,
        )
    except StrategySpecValidationError as exc:
        raise AppCommandError(str(exc)) from exc


def to_allocation_block(inp: AllocationRebalanceInput) -> AllocationRebalanceBlock:
    """Translate ``AllocationRebalanceInput`` into ``AllocationRebalanceBlock``."""
    try:
        return AllocationRebalanceBlock(
            allocation_method=inp.allocation_method,
            rebalance_freq=inp.rebalance_freq,
            rebalance_interval_days=inp.rebalance_interval_days,
            cash_target=inp.cash_target,
            max_single_weight=inp.max_single_weight,
            min_weight=inp.min_weight,
            enter_rank=inp.enter_rank,
            exit_rank=inp.exit_rank,
            turnover_penalty_lambda=inp.turnover_penalty_lambda,
            max_industry_weight=inp.max_industry_weight,
        )
    except StrategySpecValidationError as exc:
        raise AppCommandError(str(exc)) from exc


def to_execution_block(inp: ExecutionAssumptionsInput) -> ExecutionAssumptionsBlock:
    """Translate ``ExecutionAssumptionsInput`` into ``ExecutionAssumptionsBlock``."""
    try:
        return ExecutionAssumptionsBlock(
            price_mode=inp.price_mode,
            commission_rate=inp.commission_rate,
            stamp_duty_rate=inp.stamp_duty_rate,
            transfer_fee_rate=inp.transfer_fee_rate,
            base_slippage_bps=inp.base_slippage_bps,
            impact_model=inp.impact_model,
            impact_y=inp.impact_y,
            max_adv_participation=inp.max_adv_participation,
        )
    except StrategySpecValidationError as exc:
        raise AppCommandError(str(exc)) from exc


def to_screener_spec(inp: ScreenerSpecInput) -> ScreenerSpec:
    """Translate ``ScreenerSpecInput`` into domain ``ScreenerSpec``."""
    try:
        return ScreenerSpec(
            screener_id=inp.screener_id,
            name=inp.name,
            universe=to_universe_block(inp.universe),
            alpha=to_alpha_block(inp.alpha),
            filter_rules=tuple(
                ScreenerFilterRule(
                    column=r.column,
                    operator=r.operator,
                    threshold=r.threshold,
                    label=r.label,
                )
                for r in inp.filter_rules
            ),
            description=inp.description,
        )
    except StrategySpecValidationError as exc:
        raise AppCommandError(str(exc)) from exc
