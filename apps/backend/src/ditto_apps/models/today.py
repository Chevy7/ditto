"""Strict Pydantic query/response models for Today v2 workstation summary."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Self, cast

from ditto_kernel.query_clock import QueryClock, QueryPhase
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from ditto_apps.models.account_ledger import PendingCorporateActionResponse
from ditto_apps.models.market_yields import YieldEvidenceResponse
from ditto_apps.models.signals import DataLineageSummaryResponse
from ditto_apps.models.system_ops import QueryClockBoundaryResponse

__all__ = [
    "CoreIndexQuoteResponse",
    "MacroSentimentPulseResponse",
    "MarketBreadthResponse",
    "OptionalQueryClockParams",
    "TodayAccountPnlResponse",
    "TodayHoldingContributionResponse",
    "TodayStrategySignalItem",
    "TodaySummaryQueryParams",
    "TodaySummaryResponse",
    "WatchlistAlertResponse",
]

_RESPONSE_CONFIG = ConfigDict(strict=True, frozen=True)


class OptionalQueryClockParams(BaseModel):
    """Fail-closed optional paired ``QueryClock`` HTTP query parameters."""

    model_config = ConfigDict(extra="forbid")

    as_of_date: date | None = Field(
        default=None,
        description="Optional QueryClock business date (YYYY-MM-DD, paired with phase)",
    )
    phase: QueryPhase | None = Field(
        default=None,
        description=(
            "Optional QueryClock phase (PRE_OPEN or POST_CLOSE, paired with as_of_date)"
        ),
    )

    @model_validator(mode="after")
    def _validate_clock_pair(self) -> Self:
        if (self.as_of_date is None) != (self.phase is None):
            msg = "as_of_date and phase must be provided together as a QueryClock pair"
            raise ValueError(msg)
        if self.as_of_date is not None and self.phase is not None:
            QueryClock(as_of_date=self.as_of_date, phase=self.phase)
        return self

    def to_query_clock(self) -> QueryClock | None:
        """Convert validated query parameters into ``QueryClock`` or ``None``."""
        if self.as_of_date is None or self.phase is None:
            return None
        return QueryClock(as_of_date=self.as_of_date, phase=self.phase)


class TodaySummaryQueryParams(OptionalQueryClockParams):
    """HTTP query parameters for ``GET /api/v1/today/summary``."""

    account_id: str | None = Field(
        default=None,
        min_length=1,
        max_length=128,
        description="Optional account_id (defaults to first manual/paper account)",
    )
    watchlist_ids: list[int] = Field(
        default_factory=list,
        max_length=200,
        description="Optional watchlist instrument IDs (repeatable or comma-separated)",
    )

    @field_validator("watchlist_ids", mode="before")
    @classmethod
    def _split_watchlist_ids(cls, value: object) -> object:
        if value is None:
            return []
        if isinstance(value, str):
            return [part.strip() for part in value.split(",") if part.strip()]
        if isinstance(value, list):
            expanded: list[object] = []
            for item in cast(list[object], value):
                if isinstance(item, str) and "," in item:
                    expanded.extend(
                        part.strip() for part in item.split(",") if part.strip()
                    )
                else:
                    expanded.append(item)
            return expanded
        return value


class CoreIndexQuoteResponse(BaseModel):
    """Latest PIT-visible quote for one core China benchmark index."""

    model_config = _RESPONSE_CONFIG

    index_code: str
    name: str
    trade_date: str | None = None
    close: float | None = None
    pre_close: float | None = None
    change_rate: float | None = None
    amount: float | None = None


class MarketBreadthResponse(BaseModel):
    """Market-wide A-share breadth, turnover, limit sentiment, and core indices."""

    model_config = _RESPONSE_CONFIG

    trade_date: str | None = None
    up_count: int
    down_count: int
    flat_count: int
    valid_count: int
    suspended_count: int
    up_ratio: float | None = None
    total_turnover_cny: float | None = None
    limit_up_count: int
    limit_down_count: int
    broken_limit_count: int
    core_indices: list[CoreIndexQuoteResponse] = Field(default_factory=list)


class TodayHoldingContributionResponse(BaseModel):
    """Per-holding reconciled pre-fee daily contribution."""

    model_config = _RESPONSE_CONFIG

    instrument_id: int
    ticker: str | None = None
    name: str | None = None
    prev_quantity: Decimal
    curr_quantity: Decimal
    prev_price: Decimal | None = None
    curr_price: Decimal | None = None
    sold_contribution: Decimal
    held_contribution: Decimal
    pre_fee_pnl: Decimal
    fees_and_taxes_for_instrument: Decimal


class TodayAccountPnlResponse(BaseModel):
    """Reconciled daily holding P&L vs equity change breakdown."""

    model_config = _RESPONSE_CONFIG

    account_id: str
    account_name: str
    account_kind: str
    currency: str
    prev_as_of: str | None = None
    as_of: str
    prev_equity: Decimal
    curr_equity: Decimal
    equity_change: Decimal
    gross_holding_pnl: Decimal
    fees_and_taxes: Decimal
    daily_holding_pnl_after_fees: Decimal
    cash_income: Decimal
    net_external_flow: Decimal
    net_security_transfers: Decimal
    reconciles: bool
    valuation_complete: bool
    missing_price_instruments: list[int] = Field(default_factory=list)
    contributions: list[TodayHoldingContributionResponse] = Field(default_factory=list)


class MacroSentimentPulseResponse(BaseModel):
    """Latest PIT-visible global macro & China equity sentiment pulse."""

    model_config = _RESPONSE_CONFIG

    cn_10y_yield: float | None = None
    cn_10y_date: str | None = None
    erp_yield_date: str | None = None
    cn_yield: YieldEvidenceResponse | None = None
    us_yield: YieldEvidenceResponse | None = None
    us_10y_yield: float | None = None
    us_10y_date: str | None = None
    cn_us_10y_spread: float | None = None
    fed_net_liquidity_bn_usd: float | None = None
    fed_liquidity_date: str | None = None
    csi300_pe_ttm: float | None = None
    csi300_erp: float | None = None
    csi300_valuation_date: str | None = None
    a_share_turnover_cny: float | None = None
    limit_up_count: int
    limit_down_count: int


class WatchlistAlertResponse(BaseModel):
    """Latest PIT-visible quote and move/risk flags for one watchlist instrument."""

    model_config = _RESPONSE_CONFIG

    instrument_id: int
    ticker: str
    name: str
    asset_class: str
    trade_date: str | None = None
    close: float | None = None
    pre_close: float | None = None
    change_rate: float | None = None
    amount: float | None = None
    adj_status: str | None = None
    is_suspended: bool
    is_limit_up: bool
    is_limit_down: bool
    alert_flags: list[str] = Field(default_factory=list)


class TodayStrategySignalItem(BaseModel):
    """Active strategy signal summary displayed on Today v2."""

    model_config = _RESPONSE_CONFIG

    strategy_id: str
    strategy_name: str
    run_id: str
    signal_date: str
    summary: str
    target_count: int = 0
    status: str = "completed"


class TodaySummaryResponse(BaseModel):
    """Full response payload for ``GET /api/v1/today/summary``."""

    model_config = _RESPONSE_CONFIG

    clock: QueryClockBoundaryResponse | None = None
    lake_generation_id: int | None = Field(default=None, ge=0)
    data_available: bool
    market_breadth: MarketBreadthResponse
    account_pnl: TodayAccountPnlResponse | None = None
    macro_pulse: MacroSentimentPulseResponse
    watchlist_alerts: list[WatchlistAlertResponse] = Field(default_factory=list)
    active_strategy_signals: list[TodayStrategySignalItem] = Field(default_factory=list)
    data_lineage_summary: DataLineageSummaryResponse | None = None
    pending_corporate_actions: list[PendingCorporateActionResponse] = Field(
        default_factory=list
    )
