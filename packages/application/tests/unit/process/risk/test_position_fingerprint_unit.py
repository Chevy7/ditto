"""Tests for position_fingerprint ignoring T+1 availability."""

from __future__ import annotations

from dataclasses import replace

from ditto_application.processes.risk.fingerprint import position_fingerprint
from ditto_kernel.identity import InstrumentId
from ditto_portfolio.accounting import Account, Position


def test_position_fingerprint_ignores_t1_availability_but_not_holdings() -> None:
    position = Position(
        instrument_id=InstrumentId(1),
        quantity=100,
        available_quantity=0,
        average_cost=10.0,
        market_value=1_000.0,
        unrealized_pnl=0.0,
        realized_pnl=0.0,
        total_fees=0.0,
    )

    frozen = Account(positions={InstrumentId(1): position}).get_view()
    settled = Account(
        positions={InstrumentId(1): replace(position, available_quantity=100)}
    ).get_view()
    changed = Account(
        positions={
            InstrumentId(1): replace(position, quantity=200, available_quantity=100)
        }
    ).get_view()

    assert position_fingerprint(frozen) == position_fingerprint(settled)
    assert position_fingerprint(frozen) != position_fingerprint(changed)
