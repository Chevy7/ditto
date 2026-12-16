"""Integration tests for EodSignalV3StorePort range queries."""

from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from ditto_platform.foundation import SQLitePool
from ditto_strategy.spec_v3.store import (
    EodSignalItemV3,
    EodSignalPackageV3,
    SQLiteEodSignalV3Store,
)

_NOW = datetime(2026, 3, 20, 16, 0, tzinfo=UTC)


def _pkg(
    strategy_id: str,
    version: int,
    signal_date: date,
    intended_trade_date: date,
    weight: float,
) -> EodSignalPackageV3:
    return EodSignalPackageV3(
        package_id=f"pkg-{strategy_id}-v{version}-{signal_date.isoformat()}",
        strategy_id=strategy_id,
        strategy_version=version,
        strategy_name=strategy_id,
        signal_date=signal_date,
        intended_trade_date=intended_trade_date,
        spec_hash="strategy-spec-v3:sha256:" + "a" * 64,
        created_at=_NOW,
        items=(
            EodSignalItemV3(
                signal_id=f"sig-{strategy_id}-v{version}-{signal_date.isoformat()}",
                instrument_id=1,
                ts_code="000001.SZ",
                name="BankA",
                direction="buy",
                target_weight=weight,
                score=1.0,
                rank=1,
                reference_price=10.0,
            ),
        ),
    )


@pytest.mark.pit
def test_eod_signal_v3_store_list_for_strategy_range_orders_dedups_and_truncates(
    tmp_path: Path,
) -> None:
    """Range query orders ascending, picks max version per date, excludes future."""
    pool = SQLitePool(str(tmp_path / "signals.sqlite"))
    try:
        store = SQLiteEodSignalV3Store(pool)
        store.init_schema()
        store.save_package(_pkg("s1", 1, date(2026, 3, 1), date(2026, 3, 2), 0.4))
        store.save_package(_pkg("s1", 1, date(2026, 3, 3), date(2026, 3, 4), 0.5))
        store.save_package(_pkg("s1", 2, date(2026, 3, 3), date(2026, 3, 4), 0.8))
        store.save_package(_pkg("s1", 2, date(2026, 3, 6), date(2026, 3, 7), 0.6))
        # Future sentinel strictly after end_date
        store.save_package(_pkg("s1", 2, date(2026, 3, 11), date(2026, 3, 12), 1.0))
        # Unrelated strategy on overlapping date
        store.save_package(_pkg("s2", 1, date(2026, 3, 3), date(2026, 3, 4), 0.9))

        in_range = store.list_for_strategy_range(
            "s1",
            start_date=date(2026, 3, 2),
            end_date=date(2026, 3, 10),
        )
        assert [p.signal_date for p in in_range] == [
            date(2026, 3, 3),
            date(2026, 3, 6),
        ]
        # Highest strategy_version wins on duplicate signal_date
        assert in_range[0].strategy_version == 2
        assert in_range[0].items[0].target_weight == pytest.approx(0.8)
        assert in_range[1].items[0].target_weight == pytest.approx(0.6)

        # Unbounded start_date still enforces end_date PIT cutoff
        up_to_cut = store.list_for_strategy_range("s1", end_date=date(2026, 3, 6))
        assert [p.signal_date for p in up_to_cut] == [
            date(2026, 3, 1),
            date(2026, 3, 3),
            date(2026, 3, 6),
        ]
    finally:
        pool.close_all()
