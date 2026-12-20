"""Strict HTTP DTOs for Today's Signals, Pre-Trade 1R Sizing, and Signal Vetoes."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

__all__ = [
    "IndustryConcentrationItemResponse",
    "PreTrade1RBody",
    "PreTrade1RResponse",
    "RecordSignalVetoBody",
    "SignalVetoListResponse",
    "SignalVetoResponse",
    "TodaySignalRowResponse",
    "TodaySignalsResponse",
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
    ts_code: str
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


class TodaySignalsResponse(BaseModel):
    """Active strategy targets vs Paper/Manual holdings on one signal date."""

    model_config = _RESPONSE_CONFIG

    signal_date: date
    active_strategy_count: int
    signals: tuple[TodaySignalRowResponse, ...]
    veto_count: int


class PreTrade1RBody(BaseModel):
    """Pre-trade 1R sizing input (Option A: 100-share / STAR 200-share floor)."""

    model_config = _REQUEST_CONFIG

    total_capital: Decimal = Field(gt=0, strict=False)
    risk_pct: Decimal = Field(gt=0, le=Decimal("0.20"), strict=False)
    entry_price: Decimal = Field(gt=0, strict=False)
    stop_price: Decimal = Field(gt=0, strict=False)
    instrument_id: int | None = Field(default=None, gt=0)
    instrument_code: str = Field(default="", max_length=32)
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
    pre_buy_weight_pct: Decimal
    post_buy_weight_pct: Decimal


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
    position_weight_pct: Decimal
    risk_1r: Decimal
    actual_risk_pct: Decimal
    reward_risk_ratio: Decimal | None
    capped_by_cash: bool
    capped_by_weight: bool
    instrument_industry: str
    pre_buy_industry_weight_pct: Decimal
    post_buy_industry_weight_pct: Decimal
    post_buy_industry_breakdown: tuple[IndustryConcentrationItemResponse, ...]


class RecordSignalVetoBody(BaseModel):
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
    ts_code: str = Field(default="", max_length=32)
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
    ts_code: str
    direction: Literal["buy", "sell"]
    signal_weight: float
    reference_price: float
    veto_reason_code: str
    veto_tags: tuple[str, ...]
    note: str
    account_id: str | None
    created_at: datetime = Field(strict=False)


class SignalVetoListResponse(BaseModel):
    """List of persisted PA/ICT/Wyckoff signal vetoes."""

    model_config = _RESPONSE_CONFIG

    vetoes: tuple[SignalVetoResponse, ...]
