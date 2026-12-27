"""Capital movements between successive closes, including control events."""

from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal

from ditto_portfolio.account_ledger import AccountEvent, AccountEventType, FlowPosition
from ditto_portfolio.account_projection import (
    account_streams_through,
    resolve_effective_events,
)
from ditto_portfolio.account_returns import ExternalFlow, ExternalFlowKind

_ZERO = Decimal(0)
_CASH_CAPITAL = frozenset(
    {
        AccountEventType.DEPOSIT,
        AccountEventType.WITHDRAWAL,
        AccountEventType.OPENING_CASH,
    }
)
_TRANSFER_CAPITAL = frozenset(
    {
        AccountEventType.TRANSFER_IN,
        AccountEventType.TRANSFER_OUT,
        AccountEventType.OPENING_POSITION,
    }
)


@dataclass(frozen=True, kw_only=True)
class CapitalChange:
    """One change to contributed capital between consecutive ledger closes."""

    flow: ExternalFlow
    signed_value: Decimal
    opening: bool


def _capital_change(
    event: AccountEvent, day: str, *, removed: bool, cash_only: bool
) -> CapitalChange | None:
    kind = event.replacement_event_type or event.event_type
    if kind in _TRANSFER_CAPITAL:
        value = (
            -event.security_transfer_value
            if kind is AccountEventType.TRANSFER_OUT
            else event.security_transfer_value
        )
        return CapitalChange(
            flow=ExternalFlow(
                on_date=day,
                amount=_ZERO,
                position=None,
                kind=ExternalFlowKind.SECURITY_TRANSFER,
            ),
            signed_value=-value if removed else value,
            opening=False,
        )
    if kind not in _CASH_CAPITAL:
        return None
    amount = -event.net_cash if removed else event.net_cash
    opening = (
        kind is AccountEventType.OPENING_CASH
        and not removed
        and day == event.trade_date
    )
    position = FlowPosition.START_OF_DAY if opening else event.flow_position
    if removed or day != event.trade_date:
        # A reversal is a change in booked capital, not a new timed deposit.
        # With pure cash both timing conventions give zero P&L. Otherwise
        # the control supplies no flow time and we must break the return leg.
        position = FlowPosition.END_OF_DAY if cash_only else None
    return CapitalChange(
        flow=ExternalFlow(on_date=day, amount=amount, position=position),
        signed_value=amount,
        opening=opening,
    )


@dataclass(frozen=True, slots=True, kw_only=True)
class LedgerMovement:
    """One effective entry added to or removed from a closing snapshot."""

    on_date: str
    event: AccountEvent
    is_removed: bool
    capital: CapitalChange | None


def ledger_movements(
    events: Iterable[AccountEvent], *, start: str, end: str
) -> tuple[LedgerMovement, ...]:
    """
    Match daily funding to the same visible stream as each closing valuation.

    Non-control days need only their new entries. On control dates compare
    effective events before and after that date, preserving journal order
    and resolving IDs separately per account, including reversals of reversals.
    """
    accounts = account_streams_through(events, end)
    # A later trade or fee must not change an earlier leg's timing status.
    first_non_cash = min(
        (
            event.trade_date
            for stream in accounts.values()
            for event in stream
            if (event.replacement_event_type or event.event_type) not in _CASH_CAPITAL
            and event.event_type is not AccountEventType.REVERSAL
        ),
        default=None,
    )
    movements: list[LedgerMovement] = []

    def record(event: AccountEvent, day: str, *, removed: bool) -> None:
        capital = _capital_change(
            event,
            day,
            removed=removed,
            cash_only=first_non_cash is None or day < first_non_cash,
        )
        movements.append(
            LedgerMovement(
                on_date=day, event=event, is_removed=removed, capital=capital
            )
        )

    for stream in accounts.values():
        control_days = {
            event.trade_date
            for event in stream
            if event.trade_date >= start
            and event.event_type
            in (AccountEventType.REVERSAL, AccountEventType.CORRECTION)
        }
        for event in stream:
            if event.trade_date < start or event.trade_date in control_days:
                continue
            record(event, event.trade_date, removed=False)
        for day in sorted(control_days):
            before = {
                e.event_id: e
                for e in resolve_effective_events(
                    e for e in stream if e.trade_date < day
                )
            }
            after = {
                e.event_id: e
                for e in resolve_effective_events(
                    e for e in stream if e.trade_date <= day
                )
            }
            for source, other, removed in (
                (before, after, True),
                (after, before, False),
            ):
                for key, event in source.items():
                    if key not in other:
                        record(event, day, removed=removed)
    return tuple(sorted(movements, key=lambda movement: movement.on_date))


def ledger_capital_changes(
    events: Iterable[AccountEvent], *, start: str, end: str
) -> tuple[CapitalChange, ...]:
    return tuple(
        movement.capital
        for movement in ledger_movements(events, start=start, end=end)
        if movement.capital is not None
    )
