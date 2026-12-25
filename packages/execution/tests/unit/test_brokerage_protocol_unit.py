"""Brokerage protocol runtime-facing contract tests."""

from __future__ import annotations

import ditto_execution.brokerage as brokerage_module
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
