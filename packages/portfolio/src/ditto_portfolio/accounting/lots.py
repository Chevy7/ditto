"""
Immutable Beancount/Portfolio-Performance-style PositionLot model (local-204 S4A).

Supports:
- Exact FIFO lot consumption on sells and transfers
- Track 2 rights-issue (paid subscription) lot creation on ``ex_date``
- Corporate-action lot rescaling (share conversions / bonus shares) with
  100% ``total_cost_cny`` and share conservation
- Stage S5 ``财税〔2015〕101号`` holding-period FIFO dividend tax calculation
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import date
from decimal import ROUND_FLOOR, Decimal

from ditto_portfolio.account_ledger import security_value

__all__ = [
    "CbConversionTransferRequest",
    "CbConversionTransferResult",
    "LotConsumption",
    "LotLedgerEventInput",
    "PositionLot",
    "add_position_lot",
    "apply_bonus_shares_to_lots",
    "apply_ledger_event_to_lots",
    "consume_lots_fifo",
    "rescale_lots_for_conversion",
    "transfer_cb_lots_to_stock",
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
    acquired_date_exact: bool = True
    holding_period_tier: str | None = None
    dividend_basis_status: str = "verified"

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


def _distribute_integer_delta(
    lots: Sequence[PositionLot],
    *,
    instrument_id: int,
    target_total_shares: int,
    exact_fn: Callable[[PositionLot], Decimal],
) -> tuple[PositionLot, ...]:
    """Reconcile per-lot rounded integer shares to ``target_total_shares``."""
    selected = [
        (idx, lot) for idx, lot in enumerate(lots) if lot.instrument_id == instrument_id
    ]
    if not selected:
        return tuple(lots)
    if target_total_shares <= 0:
        return tuple(lot for lot in lots if lot.instrument_id != instrument_id)

    exact = [exact_fn(lot) for _, lot in selected]
    floors = [int(val.to_integral_value(rounding=ROUND_FLOOR)) for val in exact]
    residual = target_total_shares - sum(floors)
    order = sorted(
        range(len(selected)),
        key=lambda i: (-(exact[i] - floors[i]), selected[i][1].acquired_date),
    )
    new_counts = list(floors)
    for step_idx in range(abs(residual)):
        pos = order[step_idx % len(order)]
        new_counts[pos] += 1 if residual > 0 else -1

    # Preserve book cost & taxable dividend pool if a tiny lot rounds to zero shares.
    dropped_cost = sum(
        (
            selected[i][1].total_cost_cny
            for i in range(len(selected))
            if new_counts[i] <= 0
        ),
        _ZERO,
    )
    dropped_tax_pool = sum(
        (
            selected[i][1].shares * selected[i][1].cum_taxable_div_per_share
            for i in range(len(selected))
            if new_counts[i] <= 0
        ),
        _ZERO,
    )
    surviving = [i for i in range(len(selected)) if new_counts[i] > 0]
    result = list(lots)
    for i, (orig_idx, lot) in enumerate(selected):
        if new_counts[i] <= 0:
            result[orig_idx] = replace(
                lot,
                shares=Decimal("1"),
                total_cost_cny=_ZERO,
                cum_taxable_div_per_share=_ZERO,
            )
        else:
            is_first_surviving = bool(surviving) and i == surviving[0]
            extra_cost = (
                dropped_cost if is_first_surviving and dropped_cost > _ZERO else _ZERO
            )
            extra_tax_pool = (
                dropped_tax_pool
                if is_first_surviving and dropped_tax_pool > _ZERO
                else _ZERO
            )
            new_shares = Decimal(new_counts[i])
            lot_tax_pool = lot.shares * lot.cum_taxable_div_per_share + extra_tax_pool
            diluted_div = lot_tax_pool / new_shares if lot_tax_pool > _ZERO else _ZERO
            result[orig_idx] = replace(
                lot,
                shares=new_shares,
                total_cost_cny=lot.total_cost_cny + extra_cost,
                cum_taxable_div_per_share=diluted_div,
            )
    zero_orig_indices = {
        selected[i][0] for i in range(len(selected)) if new_counts[i] <= 0
    }
    return tuple(lot for idx, lot in enumerate(result) if idx not in zero_orig_indices)


def rescale_lots_for_conversion(
    lots: Sequence[PositionLot],
    *,
    instrument_id: int,
    target_total_shares: int,
    exact_shares_fn: Callable[[int], Decimal],
) -> tuple[PositionLot, ...]:
    """Rescale an instrument's lots on split/reverse-split conserving book cost."""
    return _distribute_integer_delta(
        lots,
        instrument_id=instrument_id,
        target_total_shares=target_total_shares,
        exact_fn=lambda lot: exact_shares_fn(int(lot.shares)),
    )


def apply_bonus_shares_to_lots(
    lots: Sequence[PositionLot],
    *,
    instrument_id: int,
    credited_shares: int,
) -> tuple[PositionLot, ...]:
    """Pro-rate bonus/script dividend shares onto existing lots conserving cost."""
    if credited_shares <= 0:
        return tuple(lots)
    current_total = sum(
        (lot.shares for lot in lots if lot.instrument_id == instrument_id),
        _ZERO,
    )
    if current_total <= _ZERO:
        return tuple(lots)
    target_total = int(current_total) + credited_shares
    ratio = Decimal(target_total) / current_total
    return _distribute_integer_delta(
        lots,
        instrument_id=instrument_id,
        target_total_shares=target_total,
        exact_fn=lambda lot: lot.shares * ratio,
    )


@dataclass(frozen=True, slots=True)
class CbConversionTransferRequest:
    """Parameters for transferring FIFO convertible bond lots into a stock lot."""

    cb_instrument_id: int
    convert_cb_shares: Decimal
    stock_instrument_id: int
    stock_ticker: str
    converted_stock_shares: Decimal
    trade_date: date
    transfer_pair_id: str


@dataclass(frozen=True, slots=True)
class CbConversionTransferResult:
    """Cost-conserving result of converting convertible bond lots into stock."""

    updated_lots: tuple[PositionLot, ...]
    created_stock_lot: PositionLot
    transferred_cost_cny: Decimal
    cash_delta_cny: Decimal = _ZERO


@dataclass(frozen=True, slots=True)
class LotLedgerEventInput:
    """Minimal account-event projection needed to advance FIFO ``PositionLot`` state."""

    event_id: str
    event_type: str
    instrument_id: int | None
    ticker: str
    trade_date: date
    quantity: Decimal
    gross_amount: Decimal
    fees: Decimal = _ZERO
    tax: Decimal = _ZERO
    acquired_date: date | None = None
    cum_taxable_div_per_share: Decimal | None = None
    holding_period_tier: str | None = None
    dividend_basis_status: str | None = None
    price: Decimal = _ZERO


def _apply_split_or_merge_to_lots(
    lots: Sequence[PositionLot],
    *,
    instrument_id: int,
    delta_shares: Decimal,
) -> tuple[PositionLot, ...]:
    current_total = sum(
        (lot.shares for lot in lots if lot.instrument_id == instrument_id),
        _ZERO,
    )
    target_total = int(current_total + delta_shares)
    if current_total <= _ZERO or target_total <= 0:
        return tuple(lots)
    ratio = Decimal(target_total) / current_total
    return rescale_lots_for_conversion(
        lots,
        instrument_id=instrument_id,
        target_total_shares=target_total,
        exact_shares_fn=lambda sh: Decimal(sh) * ratio,
    )


def apply_ledger_event_to_lots(
    lots: Sequence[PositionLot],
    event: LotLedgerEventInput,
) -> tuple[PositionLot, ...]:
    """Advance FIFO ``PositionLot`` state for one effective account ledger event."""
    if event.instrument_id is None:
        return tuple(lots)
    kind = event.event_type.upper()
    if kind in {"BUY", "OPENING_POSITION", "TRANSFER_IN"} and event.quantity > _ZERO:
        cost = (
            event.gross_amount + event.fees + event.tax
            if kind == "BUY"
            else security_value(
                gross=event.gross_amount, quantity=event.quantity, price=event.price
            )
        )
        return add_position_lot(
            lots,
            PositionLot(
                lot_id=event.event_id,
                instrument_id=event.instrument_id,
                ticker=event.ticker,
                acquired_date=event.acquired_date or event.trade_date,
                shares=event.quantity,
                total_cost_cny=max(_ZERO, cost),
                cum_taxable_div_per_share=(
                    event.cum_taxable_div_per_share
                    if event.cum_taxable_div_per_share is not None
                    else _ZERO
                ),
                acquired_date_exact=(
                    event.acquired_date is not None or kind != "OPENING_POSITION"
                ),
                holding_period_tier=event.holding_period_tier,
                dividend_basis_status=event.dividend_basis_status
                or (
                    "unknown"
                    if kind == "OPENING_POSITION"
                    and event.cum_taxable_div_per_share is None
                    else "verified"
                ),
            ),
        )
    if kind in {"SELL", "TRANSFER_OUT"} and event.quantity > _ZERO:
        try:
            return consume_lots_fifo(
                lots,
                instrument_id=event.instrument_id,
                shares_to_consume=event.quantity,
            ).remaining_lots
        except ValueError:
            return tuple(lots)
    if kind in {"SPLIT", "MERGE"} and event.quantity != _ZERO:
        signed_delta = -event.quantity if kind == "MERGE" else event.quantity
        return _apply_split_or_merge_to_lots(
            lots,
            instrument_id=event.instrument_id,
            delta_shares=signed_delta,
        )
    return tuple(lots)


def transfer_cb_lots_to_stock(
    lots: Sequence[PositionLot],
    request: CbConversionTransferRequest,
) -> CbConversionTransferResult:
    """
    Transfer 100% of FIFO-consumed CB ``PositionLot`` book cost into a stock lot.

    Invariants:
    - ``cash_delta_cny == Decimal("0")``
    - ``created_stock_lot.total_cost_cny == consumed_cb_cost`` (100% cost conservation)
    - ``created_stock_lot.acquired_date == trade_date`` (holding period resets)
    - ``created_stock_lot.cum_taxable_div_per_share == Decimal("0")``
    """
    consumption = consume_lots_fifo(
        lots,
        instrument_id=request.cb_instrument_id,
        shares_to_consume=request.convert_cb_shares,
    )
    stock_lot = PositionLot(
        lot_id=f"cbconv:{request.transfer_pair_id}",
        instrument_id=request.stock_instrument_id,
        ticker=request.stock_ticker,
        acquired_date=request.trade_date,
        shares=request.converted_stock_shares,
        total_cost_cny=consumption.consumed_cost_cny,
        cum_taxable_div_per_share=_ZERO,
    )
    return CbConversionTransferResult(
        updated_lots=add_position_lot(consumption.remaining_lots, stock_lot),
        created_stock_lot=stock_lot,
        transferred_cost_cny=consumption.consumed_cost_cny,
        cash_delta_cny=_ZERO,
    )
