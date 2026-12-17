"""Wave 2 execution bars must carry exchange price limits (local-201 S1A)."""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace
from typing import Any, cast

import polars as pl
from ditto_application.processes.execution.wave2_signal_automation import (
    Wave2EodSignalAutomation,
)


class _FakeLake:
    def __init__(self, frames: dict[str, pl.DataFrame]) -> None:
        self._frames = frames

    def query(self, dataset: str, **kwargs: Any) -> pl.DataFrame:
        _ = kwargs
        return self._frames.get(dataset, pl.DataFrame())


def _frame(**overrides: Any) -> pl.DataFrame:
    row: dict[str, Any] = {
        "instrument_id": 1,
        "open": 10.0,
        "high": 10.0,
        "low": 10.0,
        "close": 10.0,
        "pre_close": 9.0,
        "volume": 100.0,
        "amount": 1000.0,
        "is_suspended": False,
    }
    row.update(overrides)
    return pl.DataFrame({key: [value] for key, value in row.items()})


def _load(frames: dict[str, pl.DataFrame], instrument_ids: list[int]) -> dict[int, Any]:
    owner = cast(
        Wave2EodSignalAutomation, SimpleNamespace(_lake_query=_FakeLake(frames))
    )
    # Only ``self._lake_query`` is read, so a stub owner is enough.
    return Wave2EodSignalAutomation._load_execution_bars(
        owner, date(2026, 12, 17), instrument_ids
    )


def test_execution_bars_read_equity_limits_from_lake_columns() -> None:
    bars = _load(
        {"equity_daily": _frame(up_limit=9.9, down_limit=8.1)},
        [1],
    )
    assert (bars[1].limit_up, bars[1].limit_down) == (9.9, 8.1)


def test_execution_bars_derive_etf_limits_from_pre_close_and_limit_pct() -> None:
    bars = _load(
        {"etf_daily": _frame(instrument_id=2, pre_close=1.234, limit_pct=0.10)},
        [2],
    )
    assert (bars[2].limit_up, bars[2].limit_down) == (1.357, 1.111)


def test_execution_bars_default_a_missing_etf_limit_pct_to_ten_percent() -> None:
    # A missing ratio must not silently switch limit interception off.
    bars = _load({"etf_daily": _frame(instrument_id=2, pre_close=2.0)}, [2])
    assert (bars[2].limit_up, bars[2].limit_down) == (2.2, 1.8)
