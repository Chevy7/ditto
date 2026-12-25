"""Unit tests for ditto_kernel.scalars domain validation primitives."""

from __future__ import annotations

import math
from datetime import UTC, date, datetime, timedelta, timezone, tzinfo

import pytest
from ditto_kernel.scalars import (
    finite_float,
    require_calendar_date,
    require_unpadded_text,
    require_utc_datetime,
)


class _UnresolvedTz(tzinfo):
    def utcoffset(self, dt: datetime | None) -> timedelta | None:
        return None

    def tzname(self, dt: datetime | None) -> str | None:
        return None

    def dst(self, dt: datetime | None) -> timedelta | None:
        return None


def test_finite_float_handles_numbers_bools_overflow_and_non_finite() -> None:
    assert finite_float(3) == 3.0
    assert finite_float(1.25) == 1.25
    assert finite_float(0) == 0.0
    assert finite_float(None) is None
    assert finite_float(True) is None
    assert finite_float(False) is None
    assert finite_float(math.nan) is None
    assert finite_float(math.inf) is None
    assert finite_float(10**400) is None
    assert finite_float("1.25") is None


def test_require_unpadded_text_rejects_empty_padded_and_non_str() -> None:
    assert require_unpadded_text("600519.SH", field_name="ticker") == "600519.SH"
    for bad in (None, 123, "", "  ", " padded", "padded "):
        with pytest.raises(
            ValueError, match="ticker must be a non-empty unpadded string"
        ):
            require_unpadded_text(bad, field_name="ticker")


def test_require_utc_datetime_normalizes_offset_and_rejects_naive() -> None:
    cst = timezone(timedelta(hours=8))
    dt = datetime(2026, 12, 25, 15, 0, tzinfo=cst)
    out = require_utc_datetime(dt, field_name="created_at")
    assert out == datetime(2026, 12, 25, 7, 0, tzinfo=UTC)

    err_msg = "created_at must be a timezone-aware datetime"
    with pytest.raises(ValueError, match=err_msg):
        require_utc_datetime(datetime(2026, 12, 25, 15, 0), field_name="created_at")
    with pytest.raises(ValueError, match=err_msg):
        require_utc_datetime(
            datetime(2026, 12, 25, 15, 0, tzinfo=_UnresolvedTz()),
            field_name="created_at",
        )
    with pytest.raises(ValueError, match=err_msg):
        require_utc_datetime("2026-12-25T15:00:00Z", field_name="created_at")


def test_require_calendar_date_rejects_datetime_subclass() -> None:
    d = date(2026, 12, 25)
    assert require_calendar_date(d, field_name="trade_date") == d
    dt_utc = datetime(2026, 12, 25, 0, 0, tzinfo=UTC)
    with pytest.raises(ValueError, match="trade_date must be a plain calendar date"):
        require_calendar_date(dt_utc, field_name="trade_date")
    with pytest.raises(ValueError, match="trade_date must be a plain calendar date"):
        require_calendar_date("2026-12-25", field_name="trade_date")
