"""Execution contracts type-checking tests."""

from typing import Protocol

from ditto_execution.contracts import BrokerEventDataPort, TradeAuditor
from ditto_execution.storage.sqlite.broker_events import SqliteBrokerEventStore


def test_broker_event_data_port_is_protocol() -> None:
    assert issubclass(BrokerEventDataPort, Protocol)
    for method_name in ("save_broker_event", "list_broker_events"):
        assert hasattr(BrokerEventDataPort, method_name)
        assert hasattr(SqliteBrokerEventStore, method_name)


def test_trade_auditor_is_protocol() -> None:
    assert issubclass(TradeAuditor, Protocol)
