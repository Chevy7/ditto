"""
Immutable Beancount/Portfolio-Performance-style PositionLot model (local-204 S4A).

Supports:
- Exact FIFO lot consumption on sells and transfers
- Track 2 rights-issue (paid subscription) lot creation on ``ex_date``
- Stage S4C convertible-bond-to-stock (债转股) cost-preserving lot conversion
- Stage S5 ``财税〔2015〕101号`` holding-period FIFO dividend tax calculation
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal

__all__ = [
    "CbToStockConversionSpec",
    "LotConsumption",
    "PositionLot",
    "add_position_lot",
    "consume_lots_fifo",
    "convert_cb_lots_to_stock_lot",
]

_ZERO = Decimal("0")


@dataclass(frozen=True, slots=True)
class PositionLot:
    """Immutable holding lot with exact acquisition date and book cost."""

    lot_id: str
    instrument_id: int
    ticker: str
    acquired_date: date
    shares: Decimal
    total_cost_cny: Decimal
    cum_taxable_div_per_share: Decimal = Decimal("0")

    def __post_init__(self) -> None:
        """Validate lot invariants."""
        if not self.lot_id.strip():
            msg = "lot_id must be non-empty"
            raise ValueError(msg)
        if self.instrument_id <= 0:
            msg = f"instrument_id must be positive, got {self.instrument_id}"
            raise ValueError(msg)
        if not self.shares.is_finite() or self.shares <= _ZERO:
            msg = f"lot shares must be positive and finite, got {self.shares}"
            raise ValueError(msg)
        if not self.total_cost_cny.is_finite() or self.total_cost_cny < _ZERO:
            msg = (
                "lot total_cost_cny must be non-negative and finite, "
                f"got {self.total_cost_cny}"
            )
            raise ValueError(msg)
        if (
            not self.cum_taxable_div_per_share.is_finite()
            or self.cum_taxable_div_per_share < _ZERO
        ):
            msg = (
                "cum_taxable_div_per_share must be non-negative and finite, "
                f"got {self.cum_taxable_div_per_share}"
            )
            raise ValueError(msg)

    @property
    def unit_cost_cny(self) -> Decimal:
        """Exact average book cost per share in this lot."""
        return self.total_cost_cny / self.shares


@dataclass(frozen=True, slots=True)
class LotConsumption:
    """Result of consuming shares from a lot sequence under FIFO order."""

    remaining_lots: tuple[PositionLot, ...]
    consumed_lots: tuple[PositionLot, ...]
    consumed_shares: Decimal
    consumed_cost_cny: Decimal


def add_position_lot(
    lots: Sequence[PositionLot],
    lot: PositionLot,
) -> tuple[PositionLot, ...]:
    """Append a new immutable ``PositionLot`` in chronological order."""
    return (*lots, lot)


def consume_lots_fifo(
    lots: Sequence[PositionLot],
    *,
    instrument_id: int,
    shares_to_consume: Decimal,
) -> LotConsumption:
    """
    Consume ``shares_to_consume`` from ``instrument_id`` lots strictly FIFO.

    Pro-rates ``total_cost_cny`` exactly when partially consuming a lot so total
    cost across remaining + consumed lots is 100% conserved.
    """
    if not shares_to_consume.is_finite() or shares_to_consume <= _ZERO:
        msg = f"shares_to_consume must be positive, got {shares_to_consume}"
        raise ValueError(msg)

    remaining: list[PositionLot] = []
    consumed: list[PositionLot] = []
    needed = shares_to_consume
    consumed_cost = _ZERO

    matching_indices = [
        idx for idx, lot in enumerate(lots) if lot.instrument_id == instrument_id
    ]
    ordered_matching = sorted(
        matching_indices,
        key=lambda i: (lots[i].acquired_date, lots[i].lot_id),
    )
    matching_rank = {idx: pos for pos, idx in enumerate(ordered_matching)}
    # Process matching lots in FIFO order while preserving non-matching lots.
    updated_matching: dict[int, PositionLot | None] = {}
    for idx in ordered_matching:
        lot = lots[idx]
        if needed <= _ZERO:
            updated_matching[idx] = lot
            continue
        if lot.shares <= needed:
            consumed.append(lot)
            consumed_cost += lot.total_cost_cny
            needed -= lot.shares
            updated_matching[idx] = None
        else:
            frac_cost = (lot.total_cost_cny * needed) / lot.shares
            rem_shares = lot.shares - needed
            rem_cost = lot.total_cost_cny - frac_cost
            consumed.append(
                replace(
                    lot,
                    shares=needed,
                    total_cost_cny=frac_cost,
                )
            )
            consumed_cost += frac_cost
            updated_matching[idx] = replace(
                lot,
                shares=rem_shares,
                total_cost_cny=rem_cost,
            )
            needed = _ZERO

    if needed > _ZERO:
        msg = (
            f"insufficient lot shares for instrument {instrument_id}: short by {needed}"
        )
        raise ValueError(msg)

    for idx, lot in enumerate(lots):
        if idx in matching_rank:
            kept = updated_matching[idx]
            if kept is not None:
                remaining.append(kept)
        else:
            remaining.append(lot)

    return LotConsumption(
        remaining_lots=tuple(remaining),
        consumed_lots=tuple(consumed),
        consumed_shares=shares_to_consume,
        consumed_cost_cny=consumed_cost,
    )


@dataclass(frozen=True, slots=True)
class CbToStockConversionSpec:
    """Terms for converting convertible-bond lots into one stock lot (债转股)."""

    cb_instrument_id: int
    cb_shares_converted: Decimal
    stock_instrument_id: int
    stock_ticker: str
    stock_shares_received: Decimal
    conversion_date: date
    new_lot_id: str


def convert_cb_lots_to_stock_lot(
    lots: Sequence[PositionLot],
    spec: CbToStockConversionSpec,
) -> tuple[tuple[PositionLot, ...], PositionLot, LotConsumption]:
    """
    Convert CB lots into one underlying stock ``PositionLot`` (债转股).

    Preserves 100% of consumed CB book cost onto the newly created stock lot,
    resets ``acquired_date = conversion_date`` and ``cum_taxable_div_per_share = 0``,
    with zero cash movement.
    """
    consumption = consume_lots_fifo(
        lots,
        instrument_id=spec.cb_instrument_id,
        shares_to_consume=spec.cb_shares_converted,
    )
    stock_lot = PositionLot(
        lot_id=spec.new_lot_id,
        instrument_id=spec.stock_instrument_id,
        ticker=spec.stock_ticker,
        acquired_date=spec.conversion_date,
        shares=spec.stock_shares_received,
        total_cost_cny=consumption.consumed_cost_cny,
        cum_taxable_div_per_share=_ZERO,
    )
    next_lots = add_position_lot(consumption.remaining_lots, stock_lot)
    return next_lots, stock_lot, consumption
