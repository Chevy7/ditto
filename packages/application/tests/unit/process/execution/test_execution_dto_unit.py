"""Phase 2 领域对象单元测试 — app DTO + data Record + 跨层映射."""

from __future__ import annotations

import pytest

# ===========================================================================
# Data 层 Record 构造测试
# ===========================================================================


class TestSignalRecord:
    """SignalRecord — 交易意图持久化记录."""

    def test_construction_with_required_fields(self) -> None:
        from ditto_execution.models import SignalRecord

        record = SignalRecord(
            intent_id="intent-1",
            strategy_id="strat-1",
            signal_date="2026-04-10",
            instrument_id=1,
            direction="buy",
            target_weight=0.3,
            current_weight=0.1,
            delta_weight=0.2,
        )
        assert record.intent_id == "intent-1"
        assert record.instrument_id == 1
        assert record.direction == "buy"
        assert record.delta_weight == 0.2
        assert record.quantity is None
        assert record.status == "pending"
        assert record.created_at == ""

    def test_frozen_immutability(self) -> None:
        from ditto_execution.models import SignalRecord

        record = SignalRecord(
            intent_id="intent-1",
            strategy_id="strat-1",
            signal_date="2026-04-10",
            instrument_id=1,
            direction="buy",
            target_weight=0.3,
            current_weight=0.1,
            delta_weight=0.2,
        )
        with pytest.raises(AttributeError):
            record.status = "filled"  # ty: ignore[invalid-assignment]


class TestFillRecord:
    """FillRecord — 人工成交持久化记录."""

    def test_construction_with_required_fields(self) -> None:
        from ditto_execution.models import FillRecord

        record = FillRecord(
            fill_id="fill-1",
            intent_id="intent-1",
            strategy_id="strat-1",
            trade_date="2026-04-11",
            instrument_id=1,
            direction="buy",
            quantity=1000,
            fill_price=1.5,
            fee=5.0,
        )
        assert record.fill_id == "fill-1"
        assert record.quantity == 1000
        assert record.fill_price == 1.5
        assert record.fee == 5.0
        assert record.slippage == 0.0
        assert record.notes == ""
        assert record.settlement_date == ""
        assert record.created_at == ""


class TestPositionRecord:
    """PositionRecord — 实际持仓快照持久化记录."""

    def test_construction_with_required_fields(self) -> None:
        from ditto_execution.models import PositionRecord

        record = PositionRecord(
            snapshot_id="snap-1",
            strategy_id="strat-1",
            snapshot_date="2026-04-11",
            instrument_id=1,
            quantity=1000,
            available_quantity=0,
            average_cost=1.5,
            market_value=1500.0,
            unrealized_pnl=0.0,
            realized_pnl=0.0,
            total_fees=5.0,
        )
        assert record.snapshot_id == "snap-1"
        assert record.quantity == 1000
        assert record.available_quantity == 0
        assert record.created_at == ""
