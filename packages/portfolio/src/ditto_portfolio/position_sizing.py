"""
Pre-trade 1R position sizing & post-buy SW L1 industry concentration calculator.

Board-lot & price-increment rules delegate to ``ditto_kernel.microstructure``:
- Mainboard / ChiNext / ETF: min 100, step 100 (stock tick 0.01, ETF tick 0.001)
- STAR board (``688*`` / ``689*`` or ``board == "STAR"``): min 200, step 1 (0 if < 200)
- BSE (``43*`` / ``83*`` / ``87*`` / ``92*``): min 100, step 1 (0 if < 100)
- Odd-lot sell balance below ``min_buy_qty`` sells in full in one shot.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

from ditto_kernel.microstructure import (
    resolve_instrument_microstructure,
    round_order_quantity,
)
from ditto_kernel.order import OrderSide

from ditto_portfolio.errors import PortfolioError

__all__ = [
    "HoldingIndustryExposure",
    "IndustryConcentrationItem",
    "PreTrade1RRequest",
    "PreTrade1RResult",
    "board_lot_step",
    "calculate_pre_trade_1r",
]

_ZERO = Decimal("0")
_MONEY_Q = Decimal("0.01")
_WEIGHT_Q = Decimal("0.000001")
_RATIO_Q = Decimal("0.01")


class PositionSizingError(PortfolioError):
    """Raised when pre-trade 1R sizing inputs violate risk invariants."""


@dataclass(frozen=True, slots=True)
class HoldingIndustryExposure:
    """One existing holding's market value and SW L1 industry label."""

    instrument_id: int
    market_value: Decimal
    industry: str = "Unclassified"


@dataclass(frozen=True, slots=True)
class PreTrade1RRequest:
    """Inputs for deterministic A-share pre-trade 1R position sizing."""

    total_capital: Decimal
    risk_pct: Decimal
    entry_price: Decimal
    stop_price: Decimal
    instrument_code: str = ""
    board: str | None = None
    asset_class: str = "stock"
    target_price: Decimal | None = None
    available_cash: Decimal | None = None
    max_position_weight: Decimal = Decimal("1.0")
    instrument_industry: str = "Unclassified"
    current_holdings: tuple[HoldingIndustryExposure, ...] = ()


@dataclass(frozen=True, slots=True)
class IndustryConcentrationItem:
    """SW L1 industry concentration before and after adding the candidate trade."""

    industry: str
    pre_buy_value: Decimal
    post_buy_value: Decimal
    pre_buy_weight: Decimal
    post_buy_weight: Decimal


@dataclass(frozen=True, slots=True)
class PreTrade1RResult:
    """Deterministic 1R sizing output with board-lot rounding & concentration."""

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
    post_buy_industry_breakdown: tuple[IndustryConcentrationItem, ...]
    min_buy_qty: int = 100
    buy_step_qty: int = 100
    price_increment: Decimal = Decimal("0.01")
    asset_class: str = "stock"


def board_lot_step(
    *, instrument_code: str = "", board: str | None = None
) -> tuple[int, bool]:
    """Return ``(min_buy_qty, is_star_board)`` via ``InstrumentMicrostructure``."""
    micro = resolve_instrument_microstructure(
        asset_class="stock",
        board=board,
        ticker=instrument_code,
    )
    return (micro.min_buy_qty, micro.board == "star")


def _q(value: Decimal, quantum: Decimal) -> Decimal:
    return value.quantize(quantum, rounding=ROUND_HALF_UP)


def _validate_positive_decimal(value: Decimal, name: str) -> Decimal:
    if not value.is_finite() or value <= _ZERO:
        raise PositionSizingError(f"{name} must be a finite positive Decimal")
    return value


def _validate_sizing_request(
    request: PreTrade1RRequest,
) -> tuple[Decimal, Decimal, Decimal, Decimal, Decimal | None]:
    total_capital = _validate_positive_decimal(request.total_capital, "total_capital")
    risk_pct = _validate_positive_decimal(request.risk_pct, "risk_pct")
    if risk_pct > Decimal("1"):
        raise PositionSizingError("risk_pct must be expressed as a fraction in (0, 1]")
    entry_price = _validate_positive_decimal(request.entry_price, "entry_price")
    stop_price = _validate_positive_decimal(request.stop_price, "stop_price")
    if stop_price >= entry_price:
        raise PositionSizingError(
            "stop_price must be strictly below entry_price for long A-share sizing"
        )
    target_price: Decimal | None = None
    if request.target_price is not None:
        target_price = _validate_positive_decimal(request.target_price, "target_price")
        if target_price <= entry_price:
            raise PositionSizingError(
                "target_price must be strictly above entry_price when set"
            )
    if (
        not request.max_position_weight.is_finite()
        or request.max_position_weight <= _ZERO
        or request.max_position_weight > Decimal("1")
    ):
        raise PositionSizingError("max_position_weight must be in (0, 1]")
    if request.available_cash is not None and (
        not request.available_cash.is_finite() or request.available_cash < _ZERO
    ):
        raise PositionSizingError(
            "available_cash must be a finite non-negative Decimal"
        )
    return total_capital, risk_pct, entry_price, stop_price, target_price


def calculate_pre_trade_1r(request: PreTrade1RRequest) -> PreTrade1RResult:
    """Compute pre-trade 1R position size, board-lot shares, and industry exposure."""
    total_capital, risk_pct, entry_price, stop_price, target_price = (
        _validate_sizing_request(request)
    )

    micro = resolve_instrument_microstructure(
        asset_class=request.asset_class,
        board=request.board,
        ticker=request.instrument_code,
    )
    lot_step = micro.min_buy_qty
    is_star = micro.board == "star"
    risk_budget = _q(total_capital * risk_pct, _MONEY_Q)
    risk_per_share = entry_price - stop_price
    raw_by_risk = int(risk_budget // risk_per_share)

    capped_by_weight = False
    max_weight_shares = int(
        (total_capital * request.max_position_weight) // entry_price
    )
    effective_raw = raw_by_risk
    if max_weight_shares < effective_raw:
        effective_raw = max_weight_shares
        capped_by_weight = True

    capped_by_cash = False
    if request.available_cash is not None:
        max_cash_shares = int(request.available_cash // entry_price)
        if max_cash_shares < effective_raw:
            effective_raw = max_cash_shares
            capped_by_cash = True

    effective_raw = max(0, effective_raw)
    suggested_shares = round_order_quantity(OrderSide.BUY, effective_raw, 0, micro)
    shares_dec = Decimal(suggested_shares)

    notional_amount = _q(shares_dec * entry_price, _MONEY_Q)
    position_weight = _q(notional_amount / total_capital, _WEIGHT_Q)
    risk_1r = _q(shares_dec * risk_per_share, _MONEY_Q)
    actual_risk_rate = _q(risk_1r / total_capital, _WEIGHT_Q)
    reward_risk_ratio = (
        _q((target_price - entry_price) / risk_per_share, _RATIO_Q)
        if target_price is not None
        else None
    )

    industry = request.instrument_industry.strip() or "Unclassified"
    pre_industry_values, post_industry_values = _aggregate_industries(
        request.current_holdings,
        candidate_industry=industry,
        candidate_notional=notional_amount,
    )
    breakdown: list[IndustryConcentrationItem] = []
    for ind in sorted(
        post_industry_values,
        key=lambda k: (-post_industry_values[k], k),
    ):
        pre_v = _q(pre_industry_values.get(ind, _ZERO), _MONEY_Q)
        post_v = _q(post_industry_values[ind], _MONEY_Q)
        breakdown.append(
            IndustryConcentrationItem(
                industry=ind,
                pre_buy_value=pre_v,
                post_buy_value=post_v,
                pre_buy_weight=_q(pre_v / total_capital, _WEIGHT_Q),
                post_buy_weight=_q(post_v / total_capital, _WEIGHT_Q),
            )
        )
    pre_ind_w = _q(
        pre_industry_values.get(industry, _ZERO) / total_capital,
        _WEIGHT_Q,
    )
    post_ind_w = _q(
        post_industry_values.get(industry, _ZERO) / total_capital,
        _WEIGHT_Q,
    )
    return PreTrade1RResult(
        lot_step=lot_step,
        is_star_board=is_star,
        risk_budget=risk_budget,
        risk_per_share=risk_per_share,
        raw_shares=raw_by_risk,
        suggested_shares=suggested_shares,
        notional_amount=notional_amount,
        position_weight=position_weight,
        risk_1r=risk_1r,
        actual_risk_rate=actual_risk_rate,
        reward_risk_ratio=reward_risk_ratio,
        capped_by_cash=capped_by_cash,
        capped_by_weight=capped_by_weight,
        instrument_industry=industry,
        pre_buy_industry_weight=pre_ind_w,
        post_buy_industry_weight=post_ind_w,
        post_buy_industry_breakdown=tuple(breakdown),
        min_buy_qty=micro.min_buy_qty,
        buy_step_qty=micro.buy_step_qty,
        price_increment=Decimal(str(micro.price_increment)),
        asset_class=request.asset_class,
    )


def _aggregate_industries(
    holdings: Sequence[HoldingIndustryExposure],
    *,
    candidate_industry: str,
    candidate_notional: Decimal,
) -> tuple[dict[str, Decimal], dict[str, Decimal]]:
    pre: dict[str, Decimal] = {}
    for item in holdings:
        if item.market_value < _ZERO:
            raise PositionSizingError("holding market_value must be non-negative")
        ind = item.industry.strip() or "Unclassified"
        pre[ind] = pre.get(ind, _ZERO) + item.market_value
    post = dict(pre)
    post[candidate_industry] = post.get(candidate_industry, _ZERO) + candidate_notional
    return pre, post
