"""Execution contracts type-checking tests."""

from typing import Protocol

from ditto_execution.contracts import TradeAuditor


def test_trade_auditor_is_protocol() -> None:
    assert issubclass(TradeAuditor, Protocol)
