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


def ledger_capital_changes(
    events: Iterable[AccountEvent], *, start: str, end: str
) -> tuple[CapitalChange, ...]:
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
    changes: list[CapitalChange] = []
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
            if change := _capital_change(
                event,
                event.trade_date,
                removed=False,
                cash_only=first_non_cash is None or event.trade_date < first_non_cash,
            ):
                changes.append(change)
        for day in sorted(control_days):
            cash_only = first_non_cash is None or day < first_non_cash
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
                    if key not in other and (
                        change := _capital_change(
                            event, day, removed=removed, cash_only=cash_only
                        )
                    ):
                        changes.append(change)
    return tuple(sorted(changes, key=lambda change: change.flow.on_date))
