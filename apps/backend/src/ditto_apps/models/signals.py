"""Strict HTTP DTOs for Today's Signals, Pre-Trade 1R Sizing, and Signal Vetoes."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ditto_apps.models.unit_normalization import map_domain_payload

__all__ = [
    "DataLineageSummaryResponse",
    "GenerationDiffItemResponse",
    "IndustryConcentrationItemResponse",
    "LotBasketItemRequest",
    "LotDiagnosticsRequest",
    "LotDiscretizationDiagnosticsResponse",
    "LotDiscretizationItemResponse",
    "PreTrade1RRequest",
    "PreTrade1RResponse",
    "RecordSignalVetoRequest",
    "SignalVetoListResponse",
    "SignalVetoResponse",
    "SourceAuthorityTier",
    "StrategyDataLineageSummaryResponse",
    "StrategyGenerationDiffResponse",
    "StrategyPromotionPrecheckResponse",
    "TodaySignalRowResponse",
    "TodaySignalsResponse",
]

type SourceAuthorityTier = Literal[
    "statutory_exchange", "official_macro", "vendor_modeled"
]

_REQUEST_CONFIG = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)
_RESPONSE_CONFIG = ConfigDict(strict=True, frozen=True, from_attributes=True)


class TodaySignalRowResponse(BaseModel):
    """One active strategy target signal with Paper/Manual weight diff & minefields."""

    model_config = _RESPONSE_CONFIG

    signal_id: str
    strategy_id: str
    strategy_name: str
    signal_date: date
    intended_trade_date: date
    instrument_id: int
    ticker: str
    name: str
    direction: Literal["buy", "sell", "hold"]
    target_weight: float
    manual_current_weight: float
    paper_current_weight: float
    weight_delta_vs_manual: float
    score: float
    rank: int
    reference_price: float
    industry: str
    is_one_word_limit: bool
    is_suspended: bool
    has_recent_unlock_30d: bool
    is_vetoed: bool
    veto_reason_code: str | None

    @model_validator(mode="before")
    @classmethod
    def _from_domain(cls, data: object) -> object:
        return map_domain_payload(data, renames={"ts_code": "ticker"})


class DataLineageSummaryResponse(BaseModel):
    """AST-scoped data credibility and provenance summary for decision surfaces."""

    model_config = _RESPONSE_CONFIG

    aligned_business_date: date | None = None
    max_lake_generation_id: int
    referenced_dataset_count: int
    authority_tiers: tuple[SourceAuthorityTier, ...] = ()
    emergency_provenance_datasets: tuple[str, ...] = ()
    emergency_provenance_sources: tuple[str, ...] = ()
    degraded_datasets: tuple[str, ...] = ()
    has_core_degradation: bool = False
    macro_carry_forward_days: int | None = None


class StrategyDataLineageSummaryResponse(BaseModel):
    """Per-strategy AST-scoped data credibility summary."""

    model_config = _RESPONSE_CONFIG

    strategy_id: str
    strategy_name: str
    summary: DataLineageSummaryResponse


class TodaySignalsResponse(BaseModel):
    """Active strategy targets vs Paper/Manual holdings on one signal date."""

    model_config = _RESPONSE_CONFIG

    signal_date: date
    active_strategy_count: int
    signals: tuple[TodaySignalRowResponse, ...]
    veto_count: int
    data_lineage_summary: DataLineageSummaryResponse | None = None
    strategy_lineage_summaries: tuple[StrategyDataLineageSummaryResponse, ...] = ()


class GenerationDiffItemResponse(BaseModel):
    """One instrument delta between persisted EOD signal snapshot and recompute."""

    model_config = _RESPONSE_CONFIG

    instrument_id: int
    ticker: str
    name: str
    industry: str
    original_weight: float
    recomputed_weight: float
    weight_delta: float
    original_direction: Literal["buy", "sell", "hold"] | None = None
    recomputed_direction: Literal["buy", "sell", "hold"] | None = None
    original_rank: int | None = None
    recomputed_rank: int | None = None


class StrategyGenerationDiffResponse(BaseModel):
    """Read-only generation recompute diff for an Active strategy EOD package."""

    model_config = _RESPONSE_CONFIG

    strategy_id: str
    strategy_name: str
    strategy_version: int
    original_package_id: str
    signal_date: date
    intended_trade_date: date
    clock_as_of_date: date
    clock_phase: Literal["PRE_OPEN", "POST_CLOSE"]
    recompute_semantics_note: str
    original_max_lake_generation_id: int
    current_max_lake_generation_id: int
    referenced_datasets: tuple[str, ...]
    changed_candidate_datasets: tuple[str, ...]
    added_items: tuple[GenerationDiffItemResponse, ...]
    removed_items: tuple[GenerationDiffItemResponse, ...]
    reweighted_items: tuple[GenerationDiffItemResponse, ...]
    has_material_diff: bool
    max_abs_weight_delta: float
    original_item_count: int
    recomputed_item_count: int
    data_lineage_summary: DataLineageSummaryResponse


class PreTrade1RRequest(BaseModel):
    """Pre-trade 1R sizing input (Option A: 100-share / STAR 200-share floor)."""

    model_config = _REQUEST_CONFIG

    total_capital: Decimal = Field(gt=0, strict=False)
    risk_rate: Decimal = Field(gt=0, le=Decimal("0.20"), strict=False)
    entry_price: Decimal = Field(gt=0, strict=False)
    stop_price: Decimal = Field(gt=0, strict=False)
    instrument_id: int | None = Field(default=None, gt=0)
    ticker: str = Field(default="", max_length=32)
    board: str | None = Field(default=None, max_length=32)
    target_price: Decimal | None = Field(default=None, gt=0, strict=False)
    available_cash: Decimal | None = Field(default=None, ge=0, strict=False)
    max_position_weight: Decimal = Field(
        default=Decimal("1.0"), gt=0, le=Decimal("1.0"), strict=False
    )
    account_id: str | None = Field(default=None, min_length=1, max_length=128)
    as_of_date: date | None = Field(default=None, strict=False)


class IndustryConcentrationItemResponse(BaseModel):
    """SW L1 industry concentration before and after adding the candidate trade."""

    model_config = _RESPONSE_CONFIG

    industry: str
    pre_buy_value: Decimal
    post_buy_value: Decimal
    pre_buy_weight: Decimal
    post_buy_weight: Decimal

    @model_validator(mode="before")
    @classmethod
    def _from_domain(cls, data: object) -> object:
        return map_domain_payload(
            data,
            decimal_pct_to_rate_fields={
                "pre_buy_weight_pct": "pre_buy_weight",
                "post_buy_weight_pct": "post_buy_weight",
            },
        )


class PreTrade1RResponse(BaseModel):
    """Pre-trade 1R sizing output with A-share lot rounding and SW L1 concentration."""

    model_config = _RESPONSE_CONFIG

    lot_step: int
    is_star_board: bool
    risk_budget: Decimal
    risk_per_share: Decimal
    raw_shares: int
    suggested_shares: int
    notional_amount: Decimal
    position_weight: Decimal
    risk_1r: Decimal
    actual_risk_rate: Decimal
    reward_risk_ratio: Decimal | None
    capped_by_cash: bool
    capped_by_weight: bool
    instrument_industry: str
    pre_buy_industry_weight: Decimal
    post_buy_industry_weight: Decimal
    post_buy_industry_breakdown: tuple[IndustryConcentrationItemResponse, ...]

    @model_validator(mode="before")
    @classmethod
    def _from_domain(cls, data: object) -> object:
        return map_domain_payload(
            data,
            decimal_pct_to_rate_fields={
                "position_weight_pct": "position_weight",
                "actual_risk_pct": "actual_risk_rate",
                "pre_buy_industry_weight_pct": "pre_buy_industry_weight",
                "post_buy_industry_weight_pct": "post_buy_industry_weight",
            },
        )


class RecordSignalVetoRequest(BaseModel):
    """Persist user PA/ICT/Wyckoff veto decision for an active strategy signal."""

    model_config = _REQUEST_CONFIG

    signal_id: str = Field(min_length=1, max_length=256)
    strategy_id: str = Field(min_length=1, max_length=128)
    signal_date: date = Field(strict=False)
    instrument_id: int = Field(gt=0)
    direction: Literal["buy", "sell"]
    signal_weight: float = Field(gt=0.0, le=1.0)
    reference_price: float = Field(gt=0.0)
    veto_reason_code: str = Field(min_length=1, max_length=128)
    ticker: str = Field(default="", max_length=32)
    veto_tags: list[str] = Field(default_factory=list, max_length=16)
    note: str = Field(default="", max_length=4000)
    account_id: str | None = Field(default=None, min_length=1, max_length=128)


class SignalVetoResponse(BaseModel):
    """One persisted signal veto record."""

    model_config = _RESPONSE_CONFIG

    veto_id: str
    signal_id: str
    strategy_id: str
    signal_date: date
    instrument_id: int
    ticker: str
    direction: Literal["buy", "sell"]
    signal_weight: float
    reference_price: float
    veto_reason_code: str
    veto_tags: tuple[str, ...]
    note: str
    account_id: str | None
    created_at: datetime = Field(strict=False)

    @model_validator(mode="before")
    @classmethod
    def _from_domain(cls, data: object) -> object:
        return map_domain_payload(data, renames={"ts_code": "ticker"})


class SignalVetoListResponse(BaseModel):
    """List of persisted PA/ICT/Wyckoff signal vetoes."""

    model_config = _RESPONSE_CONFIG

    vetoes: tuple[SignalVetoResponse, ...]


class LotBasketItemRequest(BaseModel):
    """One target position submitted for lot-size discretization diagnostics."""

    model_config = _REQUEST_CONFIG

    instrument_id: int = Field(gt=0)
    target_weight: float = Field(ge=0.0, le=1.0)
    price: float | None = Field(default=None, gt=0.0)


class LotDiagnosticsRequest(BaseModel):
    """Request body for ``POST /api/v1/portfolio/signals/lot-diagnostics``."""

    model_config = _REQUEST_CONFIG

    as_of_date: date = Field(strict=False)
    account_id: str | None = Field(default=None, min_length=1, max_length=128)
    account_nav_cny: float | None = Field(default=None, gt=0.0)
    max_single_weight: float = Field(default=0.25, gt=0.0, le=1.0)
    items: list[LotBasketItemRequest] = Field(min_length=1, max_length=200)


class LotDiscretizationItemResponse(BaseModel):
    """Per-instrument lot discretization outcome under A-share board rules."""

    model_config = _RESPONSE_CONFIG

    instrument_id: int
    ticker: str
    name: str
    asset_class: str
    board: str
    min_buy_qty: int
    buy_step_qty: int
    price: float
    min_lot_notional_cny: float
    target_weight: float
    realized_weight: float
    weight_abs_diff: float
    realized_qty: int
    is_excluded_over_cap: bool
    is_truncated_to_zero: bool


class LotDiscretizationDiagnosticsResponse(BaseModel):
    """Account-NAV lot-size discretization diagnostics (AIP-140 ``0..1`` rates)."""

    model_config = _RESPONSE_CONFIG

    account_nav_cny: float
    max_single_weight: float
    target_count: int
    realized_count: int
    excluded_over_cap_count: int
    truncated_to_zero_count: int
    target_weight_sum: float
    realized_weight_sum: float
    l1_truncation_error_rate: float
    idle_cash_drag_rate: float
    is_adjustment_recommended: bool
    recommended_max_positions: int | None = None
    recommended_etf_tickers: tuple[str, ...] = ()
    advice_summary: str | None = None
    items: tuple[LotDiscretizationItemResponse, ...] = ()

    @model_validator(mode="before")
    @classmethod
    def _from_domain(cls, data: object) -> object:
        return map_domain_payload(
            data,
            renames={"needs_adjustment": "is_adjustment_recommended"},
        )


class StrategyPromotionPrecheckResponse(BaseModel):
    """Draft -> Active strategy promotion precheck with lot-size diagnostics."""

    model_config = _RESPONSE_CONFIG

    strategy_id: str
    strategy_name: str
    strategy_state: str
    account_id: str | None = None
    as_of_date: date
    basket_source: str
    diagnostics: LotDiscretizationDiagnosticsResponse
