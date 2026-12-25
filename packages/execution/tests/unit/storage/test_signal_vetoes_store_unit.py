"""Unit tests for SQLiteSignalVetoStore."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest
from ditto_execution.signal_vetoes import SignalVetoInput
from ditto_execution.storage.sqlite.signal_vetoes import SQLiteSignalVetoStore
from ditto_platform.foundation import SQLitePool


@pytest.mark.unit
def test_signal_veto_store_record_list_and_delete(tmp_path: Path) -> None:
    """SQLiteSignalVetoStore persists, filters, updates, and deletes vetoes."""
    db_path = tmp_path / "workstation.sqlite"
    pool = SQLitePool(str(db_path))
    try:
        store = SQLiteSignalVetoStore(pool)
        store.init_schema()

        saved = store.record_signal_veto(
            SignalVetoInput(
                signal_id="sig-20261215-1",
                strategy_id="strat-alpha",
                signal_date=date(2026, 12, 15),
                instrument_id=603501,
                ticker="603501.SH",
                direction="buy",
                signal_weight=0.1,
                reference_price=105.5,
                veto_reason_code="resistance_rejection",
                veto_tags=("ict", "supply_zone"),
                note="Overhead weekly FVG",
                account_id="manual-1",
            )
        )
        assert saved.instrument_id == 603501
        assert saved.veto_tags == ("ict", "supply_zone")

        listed = store.list_signal_vetoes(
            start_date=date(2026, 12, 1),
            end_date=date(2026, 12, 31),
            strategy_id="strat-alpha",
            account_id="manual-1",
        )
        assert listed == [saved]

        deleted = store.delete_signal_vetoes(
            signal_date=date(2026, 12, 15),
            instrument_id=603501,
            account_id="manual-1",
            signal_id="sig-20261215-1",
            strategy_id="strat-alpha",
        )
        assert deleted == 1
        assert store.list_signal_vetoes() == []
    finally:
        pool.close_all()
