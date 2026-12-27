"""
Statutory China A-share two-stage dividend booking and FIFO dividend tax rules.

Implements ``财税〔2012〕85号`` and ``财税〔2015〕101号`` strictly in pure
``Decimal`` arithmetic over immutable :class:`PositionLot` records:

Stage 1 (Ex-dividend / ex-rights date):
    * Pre-tax cash dividends (``cash_div_per_share_pretax`` for A-share stocks,
      ``cash_div_per_unit`` for public ETFs) are booked at **100% pre-tax** with
      zero withholding on ex-date.
    * Bonus shares (``bonus_share_ratio``, 送红股) and capital-reserve transfers
      (``transfer_share_ratio``, 资本公积转增股本) are pro-rated onto parent
      lots, inheriting each parent lot's original ``acquired_date`` and
      conserving 100% of ``total_cost_cny`` and taxable dividend pool.
    * For A-share stocks, each pre-ex share accrues taxable dividend base:
      ``cash_div_per_share_pretax + bonus_share_ratio * Decimal("1.00")``
      (par value 1.00 CNY per bonus share). Capital-reserve transfers and public
      ETF distributions carry **zero** taxable base.

Stage 2 (Stock sell delivery date, CSDC FIFO):
    * Holding period from each FIFO-consumed lot's ``acquired_date`` to
      ``sell_date`` uses statutory calendar-month / calendar-year anniversary
      bounds:
      - ``<= 1 month`` -> ``Decimal("0.20")``
      - ``> 1 month and <= 1 year`` -> ``Decimal("0.10")``
      - ``> 1 year`` -> ``Decimal("0.00")`` (exempt)
    * Public ETFs and non-stock assets are exempt (tax = ``Decimal("0.00")``).
    * Stock lots created by CB conversion (:func:`transfer_cb_lots_to_stock`)
      naturally start their holding period on the conversion date with
      ``cum_taxable_div_per_share == Decimal("0")``.
"""

from __future__ import annotations

import calendar
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date
from decimal import ROUND_FLOOR, ROUND_HALF_UP, Decimal
from typing import Literal

from ditto_portfolio.account_ledger import AccountEvent, AccountEventType
from ditto_portfolio.account_projection import resolve_effective_events
from ditto_portfolio.accounting.lots import (
    LotLedgerEventInput,
    PositionLot,
    apply_bonus_shares_to_lots,
    apply_ledger_event_to_lots,
    consume_lots_fifo,
)

__all__ = [
    "AssetTaxClass",
    "ExDateDistributionInput",
    "ExDateDistributionResult",
    "FifoLotTaxSlice",
    "FifoSellDividendTaxResult",
    "HoldingPeriodBucket",
    "StatutoryDividendEvent",
    "apply_ex_date_distribution_to_lots",
    "compute_fifo_sell_dividend_tax",
    "holding_period_bucket",
    "holding_period_tax_rate",
    "replay_account_lots_with_dividends",
]

type HoldingPeriodBucket = Literal["le_1m", "gt_1m_le_1y", "gt_1y"]
type AssetTaxClass = Literal["stock", "etf", "cb"]

_ZERO = Decimal("0")
_ONE = Decimal("1")
_PAR_VALUE_CNY = Decimal("1.00")
_MONEY_QUANTUM = Decimal("0.01")
_RATE_LE_1M = Decimal("0.20")
_RATE_1M_TO_1Y = Decimal("0.10")
_RATE_GT_1Y = Decimal("0.00")


def _money(value: Decimal) -> Decimal:
    return value.quantize(_MONEY_QUANTUM, rounding=ROUND_HALF_UP)


def _add_calendar_months(origin: date, months: int) -> date:
    """Return calendar-month anniversary clamped to the target month's last day."""
    total_months = origin.month - 1 + months
    year = origin.year + total_months // 12
    month = total_months % 12 + 1
    last_day = calendar.monthrange(year, month)[1]
    return date(year, month, min(origin.day, last_day))


def _add_calendar_years(origin: date, years: int) -> date:
    """Return calendar-year anniversary clamped to Feb 28 on non-leap years."""
    target_year = origin.year + years
    last_day = calendar.monthrange(target_year, origin.month)[1]
    return date(target_year, origin.month, min(origin.day, last_day))


def holding_period_bucket(
    acquired_date: date,
    sell_date: date,
) -> HoldingPeriodBucket:
    """Classify holding period under statutory calendar-anniversary rules."""
    if sell_date < acquired_date:
        msg = (
            f"sell_date ({sell_date.isoformat()}) cannot precede "
            f"acquired_date ({acquired_date.isoformat()})"
        )
        raise ValueError(msg)
    if sell_date <= _add_calendar_months(acquired_date, 1):
        return "le_1m"
    if sell_date <= _add_calendar_years(acquired_date, 1):
        return "gt_1m_le_1y"
    return "gt_1y"


def holding_period_tax_rate(
    acquired_date: date,
    sell_date: date,
) -> Decimal:
    """Return statutory A-share dividend tax rate (0.20, 0.10, or 0.00)."""
    bucket = holding_period_bucket(acquired_date, sell_date)
    if bucket == "le_1m":
        return _RATE_LE_1M
    if bucket == "gt_1m_le_1y":
        return _RATE_1M_TO_1Y
    return _RATE_GT_1Y


@dataclass(frozen=True, slots=True)
class ExDateDistributionInput:
    """Single ex-date corporate action terms for one instrument."""

    instrument_id: int
    asset_class: AssetTaxClass
    ex_date: date
    cash_div_per_share_pretax: Decimal = _ZERO
    bonus_share_ratio: Decimal = _ZERO
    transfer_share_ratio: Decimal = _ZERO
    par_value_cny: Decimal = _PAR_VALUE_CNY

    def __post_init__(self) -> None:
        """Validate non-negative distribution parameters and positive par value."""
        for field_name, val in (
            ("cash_div_per_share_pretax", self.cash_div_per_share_pretax),
            ("bonus_share_ratio", self.bonus_share_ratio),
            ("transfer_share_ratio", self.transfer_share_ratio),
        ):
            if not val.is_finite() or val < _ZERO:
                msg = f"{field_name} must be finite and non-negative, got {val}"
                raise ValueError(msg)
        if not self.par_value_cny.is_finite() or self.par_value_cny <= _ZERO:
            msg = f"par_value_cny must be finite and positive, got {self.par_value_cny}"
            raise ValueError(msg)


@dataclass(frozen=True, slots=True)
class ExDateDistributionResult:
    """Stage-1 ex-date booking outputs and updated immutable lots."""

    updated_lots: tuple[PositionLot, ...]
    eligible_shares: Decimal
    pretax_cash_dividend_cny: Decimal
    bonus_shares_credited: int
    transfer_shares_credited: int
    total_new_shares_credited: int
    taxable_base_accrued_cny: Decimal


def apply_ex_date_distribution_to_lots(
    lots: Sequence[PositionLot],
    event: ExDateDistributionInput,
) -> ExDateDistributionResult:
    """
    Apply Stage-1 ex-date cash dividend and bonus/transfer shares to lots.

    - Pays 100% pre-tax cash dividend (zero withholding on ex-date).
    - Adds statutory taxable dividend base per pre-ex share for A-share stocks
      only (``cash_div_per_share_pretax + bonus_share_ratio * 1.00``).
      ``transfer_share_ratio`` and public ETF distributions add ``0`` tax base.
    - Credits bonus + transfer shares onto existing parent lots, preserving
      each lot's ``acquired_date``, total book cost, and total taxable base.
    """
    eligible_shares = sum(
        (lot.shares for lot in lots if lot.instrument_id == event.instrument_id),
        _ZERO,
    )
    if eligible_shares <= _ZERO:
        return ExDateDistributionResult(
            updated_lots=tuple(lots),
            eligible_shares=_ZERO,
            pretax_cash_dividend_cny=_ZERO,
            bonus_shares_credited=0,
            transfer_shares_credited=0,
            total_new_shares_credited=0,
            taxable_base_accrued_cny=_ZERO,
        )

    pretax_cash = _money(eligible_shares * event.cash_div_per_share_pretax)
    bonus_shares = int(
        (eligible_shares * event.bonus_share_ratio).to_integral_value(
            rounding=ROUND_FLOOR
        )
    )
    transfer_shares = int(
        (eligible_shares * event.transfer_share_ratio).to_integral_value(
            rounding=ROUND_FLOOR
        )
    )
    total_new_shares = bonus_shares + transfer_shares

    # Statutory tax base: stock cash dividend + bonus share par value.
    # Capital-reserve transfers and public ETF dividends are strictly tax-exempt (0).
    if event.asset_class == "stock":
        taxable_per_old_share = (
            event.cash_div_per_share_pretax
            + event.bonus_share_ratio * event.par_value_cny
        )
    else:
        taxable_per_old_share = _ZERO

    accrued_lots: list[PositionLot] = []
    for lot in lots:
        if lot.instrument_id == event.instrument_id and taxable_per_old_share > _ZERO:
            accrued_lots.append(
                replace(
                    lot,
                    cum_taxable_div_per_share=(
                        lot.cum_taxable_div_per_share + taxable_per_old_share
                    ),
                )
            )
        else:
            accrued_lots.append(lot)

    # Distribute bonus/transfer shares across parent lots. Because
    # apply_bonus_shares_to_lots conserves lot.shares * cum_taxable_div_per_share,
    # the taxable dividend pool is diluted strictly proportionally with new shares.
    updated = (
        apply_bonus_shares_to_lots(
            accrued_lots,
            instrument_id=event.instrument_id,
            credited_shares=total_new_shares,
        )
        if total_new_shares > 0
        else tuple(accrued_lots)
    )

    return ExDateDistributionResult(
        updated_lots=updated,
        eligible_shares=eligible_shares,
        pretax_cash_dividend_cny=pretax_cash,
        bonus_shares_credited=bonus_shares,
        transfer_shares_credited=transfer_shares,
        total_new_shares_credited=total_new_shares,
        taxable_base_accrued_cny=_money(eligible_shares * taxable_per_old_share),
    )


@dataclass(frozen=True, slots=True)
class FifoLotTaxSlice:
    """Dividend withholding tax breakdown for one FIFO-consumed lot slice."""

    lot_id: str
    acquired_date: date
    sell_date: date
    shares_sold: Decimal
    holding_bucket: HoldingPeriodBucket
    tax_rate: Decimal
    taxable_dividend_base_cny: Decimal
    tax_cny: Decimal


@dataclass(frozen=True, slots=True)
class FifoSellDividendTaxResult:
    """Stage-2 sell-date FIFO dividend withholding tax calculation result."""

    remaining_lots: tuple[PositionLot, ...]
    consumed_lots: tuple[PositionLot, ...]
    slices: tuple[FifoLotTaxSlice, ...]
    total_taxable_dividend_base_cny: Decimal
    total_tax_cny: Decimal
    has_unverified_tax_basis: bool = False


def compute_fifo_sell_dividend_tax(
    lots: Sequence[PositionLot],
    *,
    instrument_id: int,
    asset_class: AssetTaxClass,
    shares_to_sell: Decimal,
    sell_date: date,
) -> FifoSellDividendTaxResult:
    """
    Consume shares FIFO and compute ``财税〔2015〕101号`` dividend withholding tax.

    Non-stock assets (public ETFs, convertible bonds) and lots held strictly
    longer than 1 calendar year yield ``Decimal("0.00")`` tax.
    """
    consumption = consume_lots_fifo(
        lots,
        instrument_id=instrument_id,
        shares_to_consume=shares_to_sell,
    )
    slices: list[FifoLotTaxSlice] = []
    raw_base_sum = _ZERO
    raw_tax_sum = _ZERO
    has_unverified = False
    for lot in consumption.consumed_lots:
        lot_unverified = asset_class == "stock" and (
            not lot.acquired_date_exact or lot.dividend_basis_status != "verified"
        )
        if lot_unverified:
            has_unverified = True
        tier_bucket_map: dict[str, HoldingPeriodBucket] = {
            "lte_1m": "le_1m",
            "gt_1m_lte_1y": "gt_1m_le_1y",
            "gt_1y": "gt_1y",
        }
        if not lot.acquired_date_exact and lot.holding_period_tier in tier_bucket_map:
            bucket: HoldingPeriodBucket = tier_bucket_map[lot.holding_period_tier]
        else:
            bucket = holding_period_bucket(lot.acquired_date, sell_date)
        rate = (
            holding_period_tax_rate(lot.acquired_date, sell_date)
            if asset_class == "stock" and not lot_unverified
            else _RATE_GT_1Y
        )
        taxable_base = (
            lot.shares * lot.cum_taxable_div_per_share
            if asset_class == "stock" and not lot_unverified
            else _ZERO
        )
        lot_tax = taxable_base * rate
        raw_base_sum += taxable_base
        raw_tax_sum += lot_tax
        slices.append(
            FifoLotTaxSlice(
                lot_id=lot.lot_id,
                acquired_date=lot.acquired_date,
                sell_date=sell_date,
                shares_sold=lot.shares,
                holding_bucket=bucket,
                tax_rate=rate,
                taxable_dividend_base_cny=_money(taxable_base),
                tax_cny=_money(lot_tax),
            )
        )
    return FifoSellDividendTaxResult(
        remaining_lots=consumption.remaining_lots,
        consumed_lots=consumption.consumed_lots,
        slices=tuple(slices),
        total_taxable_dividend_base_cny=_money(raw_base_sum),
        total_tax_cny=_money(raw_tax_sum),
        has_unverified_tax_basis=has_unverified,
    )


@dataclass(frozen=True, slots=True)
class StatutoryDividendEvent:
    """PIT-visible ex-date dividend event used during deterministic lot replay."""

    instrument_id: int
    asset_class: AssetTaxClass
    ex_date: date
    cash_div_per_share_pretax: Decimal = _ZERO
    bonus_share_ratio: Decimal = _ZERO
    transfer_share_ratio: Decimal = _ZERO
    par_value_cny: Decimal = _PAR_VALUE_CNY

    def __post_init__(self) -> None:
        """Reject non-positive or non-finite statutory share par values."""
        if not self.par_value_cny.is_finite() or self.par_value_cny <= _ZERO:
            msg = (
                f"par_value_cny must be positive and finite, got {self.par_value_cny!r}"
            )
            raise ValueError(msg)


def _effective_event_type(ev: AccountEvent) -> AccountEventType:
    return ev.replacement_event_type or ev.event_type


def _apply_ex_date_dividends_for_day(
    lots: tuple[PositionLot, ...],
    *,
    day_divs: Sequence[StatutoryDividendEvent],
    d_iso: str,
    booked_dividends: set[tuple[int, str]],
    booked_splits: set[tuple[int, str]],
    classes: Mapping[int, AssetTaxClass],
    apply_unbooked_dividends: bool,
) -> tuple[PositionLot, ...]:
    updated = lots
    for div in day_divs:
        div_booked = (div.instrument_id, d_iso) in booked_dividends
        split_booked = (div.instrument_id, d_iso) in booked_splits
        is_stock = classes.get(div.instrument_id, div.asset_class) == "stock"

        # Accrue cash dividend taxable base when cash dividend is booked/unbooked.
        taxable_per_old = _ZERO
        if is_stock:
            if (apply_unbooked_dividends or div_booked) and (
                div.cash_div_per_share_pretax > _ZERO
            ):
                taxable_per_old += div.cash_div_per_share_pretax
            if (apply_unbooked_dividends or split_booked) and (
                div.bonus_share_ratio > _ZERO
            ):
                taxable_per_old += div.bonus_share_ratio * div.par_value_cny

        if taxable_per_old > _ZERO:
            updated = tuple(
                replace(
                    lot,
                    cum_taxable_div_per_share=(
                        lot.cum_taxable_div_per_share + taxable_per_old
                    ),
                )
                if lot.instrument_id == div.instrument_id
                else lot
                for lot in updated
            )

        # Apply unbooked share distributions (including pure tax-exempt capital-reserve
        # transfers) so cum_taxable_div_per_share dilutes accurately.
        if apply_unbooked_dividends and not split_booked:
            total_ratio = div.bonus_share_ratio + div.transfer_share_ratio
            if total_ratio > _ZERO:
                held = sum(
                    (
                        lot.shares
                        for lot in updated
                        if lot.instrument_id == div.instrument_id
                    ),
                    _ZERO,
                )
                credited = int(
                    (held * total_ratio).to_integral_value(rounding=ROUND_FLOOR)
                )
                if credited > 0:
                    updated = apply_bonus_shares_to_lots(
                        updated,
                        instrument_id=div.instrument_id,
                        credited_shares=credited,
                    )
    return updated


def _event_day_priority(ev: AccountEvent) -> int:
    """Apply ex-date open SPLIT/MERGE before same-day BUY/SELL."""
    et = _effective_event_type(ev)
    if et in {AccountEventType.SPLIT, AccountEventType.MERGE}:
        return 0
    if et in {
        AccountEventType.OPENING_POSITION,
        AccountEventType.TRANSFER_IN,
        AccountEventType.BUY,
    }:
        return 1
    return 2


def replay_account_lots_with_dividends(
    events: Sequence[AccountEvent],
    *,
    as_of: date,
    dividend_events: Sequence[StatutoryDividendEvent] = (),
    asset_class_by_iid: Mapping[int, AssetTaxClass] | None = None,
    ticker_by_iid: Mapping[int, str] | None = None,
    apply_unbooked_dividends: bool = False,
) -> tuple[PositionLot, ...]:
    """
    Deterministically replay ``PositionLot`` state (including taxable dividend base).

    Chronologically interleaves ex-date taxable dividend accruals with ledger
    events up to ``as_of`` so lot quantities and tax bases stay aligned.
    """
    effective = tuple(
        ev
        for ev in resolve_effective_events(events)
        if ev.trade_date <= as_of.isoformat()
    )
    divs_by_date: dict[str, list[StatutoryDividendEvent]] = {}
    for div in dividend_events:
        if div.ex_date <= as_of:
            divs_by_date.setdefault(div.ex_date.isoformat(), []).append(div)

    booked_dividends: set[tuple[int, str]] = {
        (int(ev.instrument_id), ev.trade_date)
        for ev in effective
        if ev.instrument_id is not None
        and _effective_event_type(ev) is AccountEventType.DIVIDEND
    }
    booked_splits: set[tuple[int, str]] = {
        (int(ev.instrument_id), ev.trade_date)
        for ev in effective
        if ev.instrument_id is not None
        and _effective_event_type(ev) is AccountEventType.SPLIT
    }

    events_by_date: dict[str, list[AccountEvent]] = {}
    for ev in effective:
        events_by_date.setdefault(ev.trade_date, []).append(ev)

    all_dates = sorted(set(events_by_date) | set(divs_by_date))
    lots: tuple[PositionLot, ...] = ()
    tickers = ticker_by_iid or {}
    classes = asset_class_by_iid or {}

    for d_iso in all_dates:
        lots = _apply_ex_date_dividends_for_day(
            lots,
            day_divs=divs_by_date.get(d_iso, ()),
            d_iso=d_iso,
            booked_dividends=booked_dividends,
            booked_splits=booked_splits,
            classes=classes,
            apply_unbooked_dividends=apply_unbooked_dividends,
        )
        day_events = sorted(
            events_by_date.get(d_iso, ()),
            key=_event_day_priority,
        )
        for ev in day_events:
            if ev.instrument_id is None:
                continue
            iid = int(ev.instrument_id)
            eff_type = _effective_event_type(ev)
            lots = apply_ledger_event_to_lots(
                lots,
                LotLedgerEventInput(
                    event_id=ev.event_id,
                    event_type=eff_type.value,
                    instrument_id=iid,
                    ticker=ev.ticker or tickers.get(iid, str(iid)),
                    trade_date=date.fromisoformat(ev.trade_date),
                    quantity=ev.quantity,
                    gross_amount=ev.gross_amount,
                    price=ev.price,
                    fees=ev.fees,
                    tax=ev.tax,
                    acquired_date=(
                        date.fromisoformat(ev.acquired_date)
                        if ev.acquired_date is not None
                        else None
                    ),
                    cum_taxable_div_per_share=ev.cum_taxable_div_per_share,
                    holding_period_tier=ev.holding_period_tier,
                    dividend_basis_status=ev.dividend_basis_status,
                ),
            )

    return lots
