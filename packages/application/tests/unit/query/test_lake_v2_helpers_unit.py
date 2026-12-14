"""Unit tests for clamped date arithmetic in ``_lake_v2_helpers``."""

from __future__ import annotations

from datetime import date
from unittest.mock import MagicMock

import polars as pl
import pytest
from ditto_application.queries._lake_v2_helpers import (
    query_recent_with_fallback,
    shift_date_clamped,
    subtract_years,
)
from ditto_kernel.query_clock import QueryClock


@pytest.mark.unit
@pytest.mark.parametrize(
    ("day", "days", "expected"),
    [
        (date(1, 1, 1), -1, date.min),
        (date(1, 1, 1), -60, date.min),
        (date(1, 2, 24), -60, date.min),
        (date(1, 3, 2), -60, date.min),
        (date(1, 3, 3), -60, date(1, 1, 2)),
        (date(2026, 3, 20), 0, date(2026, 3, 20)),
        (date(2026, 3, 20), -14, date(2026, 3, 6)),
        (date(2026, 3, 20), 14, date(2026, 4, 3)),
        (date(9999, 12, 1), 30, date.max),
        (date(9999, 12, 31), 1, date.max),
        (date(9999, 12, 31), 30, date.max),
    ],
)
def test_shift_date_clamped_respects_python_date_bounds(
    day: date,
    days: int,
    expected: date,
) -> None:
    assert shift_date_clamped(day, days) == expected


@pytest.mark.unit
@pytest.mark.parametrize(
    ("day", "years", "expected"),
    [
        (date(1, 1, 1), 10, date.min),
        (date(5, 6, 15), 5, date.min),
        (date(2024, 2, 29), 1, date(2023, 2, 28)),
        (date(2024, 2, 29), 4, date(2020, 2, 29)),
        (date(9999, 1, 1), -10, date.max),
    ],
)
def test_subtract_years_clamps_out_of_range_years(
    day: date,
    years: int,
    expected: date,
) -> None:
    assert subtract_years(day, years) == expected


@pytest.mark.unit
@pytest.mark.pit
def test_query_recent_with_fallback_clamps_lookback_at_date_min() -> None:
    lake_query = MagicMock()
    lake_query.query.return_value = pl.DataFrame()
    clock = QueryClock.post_close(date(1, 1, 1))

    result = query_recent_with_fallback(
        lake_query,
        "equity_daily",
        clock=clock,
        lookback_days=31,
    )

    assert result.is_empty()
    first_call = lake_query.query.call_args_list[0]
    assert first_call.kwargs["start_date"] == date.min
    assert first_call.kwargs["clock"] == clock
