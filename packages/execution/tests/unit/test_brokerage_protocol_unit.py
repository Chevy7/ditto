"""Brokerage protocol and standard broker event taxonomy tests."""

from __future__ import annotations

import ditto_execution.brokerage as brokerage_module
import ditto_execution.models as execution_models
import pytest
from ditto_execution.brokerage import Brokerage


def test_brokerage_protocol_retains_runtime_facing_contract() -> None:
    assert hasattr(Brokerage, "place_order")
    assert hasattr(Brokerage, "process_pending")
    assert not hasattr(Brokerage, "snapshot_fill_counter")
    assert not hasattr(Brokerage, "restore_fill_counter")

    brokerage_docs = "\n".join(
        (
            Brokerage.__module__,
            brokerage_module.__doc__ or "",
            Brokerage.__doc__ or "",
            Brokerage.place_order.__doc__ or "",
            Brokerage.process_pending.__doc__ or "",
        )
    ).lower()
    brokerage_words = " ".join(brokerage_docs.split())

    assert "runtime-facing" in brokerage_docs
    assert "backtest/live execution loops" in brokerage_docs
    assert "place_order" in brokerage_docs
    assert "process_pending" in brokerage_docs
    assert "execution/application wiring" in brokerage_docs
    assert "not in backtest" in brokerage_words


def test_standard_broker_event_taxonomy_is_explicit_and_validated() -> None:
    assert hasattr(execution_models, "STANDARD_BROKER_EVENT_TYPES")
    assert hasattr(execution_models, "require_standard_broker_event_type")
    assert execution_models.STANDARD_BROKER_EVENT_TYPES == (
        "connect",
        "order_ack",
        "fill",
        "fill_query_error",
        "cancel",
        "reject",
        "account_update",
    )
    assert execution_models.require_standard_broker_event_type("fill") == "fill"

    with pytest.raises(ValueError, match="Unsupported broker event type"):
        execution_models.require_standard_broker_event_type("custom_adapter_callback")
