"""Unit tests for deterministic annual macro calendar (2025-2027)."""

from __future__ import annotations

from datetime import date

import pytest
from ditto_data.reference.macro_calendar import list_macro_calendar_events


@pytest.mark.unit
def test_macro_calendar_covers_fomc_lpr_cpi_pmi_for_2025_to_2027() -> None:
    """Deterministic schedule includes FOMC, LPR, CPI/PPI & PMI across 2025-2027."""
    events = list_macro_calendar_events(date(2025, 1, 1), date(2027, 12, 31))
    categories = {ev.category for ev in events}
    assert categories == {"fomc", "lpr", "cpi_ppi", "pmi"}

    for year in (2025, 2026, 2027):
        year_events = [ev for ev in events if ev.event_date.year == year]
        assert sum(1 for ev in year_events if ev.category == "fomc") == 8
        assert sum(1 for ev in year_events if ev.category == "lpr") == 12
        assert sum(1 for ev in year_events if ev.category == "cpi_ppi") == 12
        assert sum(1 for ev in year_events if ev.category == "pmi") == 12

    # LPR dates never fall on Saturday or Sunday.
    for ev in events:
        if ev.category == "lpr":
            assert ev.event_date.weekday() < 5


@pytest.mark.unit
def test_macro_calendar_filters_by_date_window_and_category() -> None:
    """Window and category filtering returns deterministically ordered events."""
    events = list_macro_calendar_events(
        date(2026, 12, 1),
        date(2026, 12, 31),
        categories=("fomc", "lpr"),
    )
    assert len(events) == 2
    assert all(
        date(2026, 12, 1) <= ev.event_date <= date(2026, 12, 31) for ev in events
    )
    assert {ev.category for ev in events} == {"fomc", "lpr"}
    assert [ev.event_date for ev in events] == sorted(ev.event_date for ev in events)
