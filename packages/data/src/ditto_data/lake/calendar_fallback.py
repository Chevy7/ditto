"""Single-authority trading-session stepping with horizon and gap-safe fallback."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Final

from ditto_kernel.reference import ReferenceReaderPort

__all__ = [
    "next_trading_day_with_fallback",
    "offset_trading_days_with_fallback",
]

_WEEKEND_WEEKDAY: Final[int] = 5
# Modern exchange holiday closures span at most ~10-14 calendar days; spans > 20 days
# between adjacent open rows indicate an unseeded calendar gap rather than a holiday.
_MAX_HOLIDAY_SPAN_DAYS: Final[int] = 20


def _is_open_or_unseeded_weekday(
    day: date,
    reference_store: ReferenceReaderPort | None,
    *,
    exchange: str,
) -> bool:
    """Return True if ``day`` is open in calendar or an unseeded Mon-Fri weekday."""
    if reference_store is None:
        return day.weekday() < _WEEKEND_WEEKDAY
    try:
        return reference_store.is_trading_day(day, exchange=exchange)
    except LookupError:
        pass
    # No explicit row for `day`. In open-only calendar fixtures (only True rows
    # seeded), an omitted date between two nearby open sessions (<= 20d apart) is a
    # closed holiday; outside the seeded span or across a multi-week unseeded hole,
    # fall back to Mon-Fri weekdays.
    try:
        prev_open = reference_store.prev_trading_day(
            day + timedelta(days=1), exchange=exchange
        )
        next_open = reference_store.on_or_next_trading_day(day, exchange=exchange)
    except LookupError:
        return day.weekday() < _WEEKEND_WEEKDAY
    if (
        prev_open < day < next_open
        and (next_open - prev_open).days <= _MAX_HOLIDAY_SPAN_DAYS
    ):
        return False
    return day.weekday() < _WEEKEND_WEEKDAY


def next_trading_day_with_fallback(
    day: date,
    reference_store: ReferenceReaderPort | None,
    *,
    exchange: str = "SSE",
) -> date:
    """
    Return the first trading session strictly after ``day``.

    Honors recorded open/closed rows and open-only holiday gaps while falling back
    to Mon-Fri weekdays before ``min_open``, after ``max_open``, or across >20d
    unseeded calendar holes so historical warmup dates never jump to ``min_open``.
    """
    if reference_store is not None:
        min_open, _ = reference_store.calendar_bounds(exchange=exchange)
        if min_open is not None and day >= min_open:
            try:
                cand = reference_store.first_trading_day_strictly_after(
                    day, exchange=exchange
                )
                if (cand - day).days <= _MAX_HOLIDAY_SPAN_DAYS:
                    return cand
            except LookupError:
                pass
    cur = day + timedelta(days=1)
    while not _is_open_or_unseeded_weekday(cur, reference_store, exchange=exchange):
        cur += timedelta(days=1)
    return cur


def offset_trading_days_with_fallback(
    day: date,
    offset: int,
    reference_store: ReferenceReaderPort | None,
    *,
    exchange: str = "SSE",
) -> date:
    """
    Advance (``offset > 0``) or step back (``offset < 0``) by ``offset`` sessions.

    For ``offset == 0``, returns ``day`` unchanged. Uses ``O(log N)`` calendar lookup
    when the entire span fits within ``<= 20`` contiguous calendar days inside
    ``[min_open, max_open]``, and steps with ``_is_open_or_unseeded_weekday`` across
    pre/post horizons, large offsets, or unseeded gaps.
    """
    if offset == 0:
        return day
    if reference_store is not None:
        min_open, max_open = reference_store.calendar_bounds(exchange=exchange)
        if (
            min_open is not None
            and max_open is not None
            and min_open <= day <= max_open
        ):
            try:
                cand = reference_store.offset_trading_days(
                    day, offset, exchange=exchange
                )
                if abs((cand - day).days) <= _MAX_HOLIDAY_SPAN_DAYS:
                    return cand
            except LookupError:
                pass
    step = timedelta(days=1 if offset > 0 else -1)
    cur = day
    remaining = abs(offset)
    while remaining > 0:
        cur += step
        if _is_open_or_unseeded_weekday(cur, reference_store, exchange=exchange):
            remaining -= 1
    return cur
