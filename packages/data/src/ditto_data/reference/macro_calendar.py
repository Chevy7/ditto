"""
Deterministic 2025-2027 annual macro event calendar (FOMC, LPR, CPI/PPI, PMI).

Zero network scrapers or runtime I/O: encodes Federal Reserve published FOMC
meeting conclusion dates and China PBOC LPR / NBS CPI-PPI / NBS PMI standard
monthly release windows for deterministic workstation calendar rendering.
"""

from __future__ import annotations

import calendar
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Final, Literal

__all__ = [
    "MacroCalendarCategory",
    "MacroCalendarEvent",
    "list_macro_calendar_events",
]

type MacroCalendarCategory = Literal["fomc", "lpr", "cpi_ppi", "pmi"]

_WEEKEND_START = 5

# Federal Reserve published / scheduled FOMC 2-day meeting conclusion dates.
_FOMC_DATES: Final[dict[int, tuple[tuple[int, int], ...]]] = {
    2025: (
        (1, 29),
        (3, 19),
        (5, 7),
        (6, 18),
        (7, 30),
        (9, 17),
        (10, 29),
        (12, 10),
    ),
    2026: (
        (1, 28),
        (3, 18),
        (4, 29),
        (6, 17),
        (7, 29),
        (9, 16),
        (10, 28),
        (12, 9),
    ),
    2027: (
        (1, 27),
        (3, 17),
        (4, 28),
        (6, 9),
        (7, 28),
        (9, 15),
        (10, 27),
        (12, 8),
    ),
}

_SUPPORTED_YEARS: Final[tuple[int, ...]] = (2025, 2026, 2027)


@dataclass(frozen=True, slots=True)
class MacroCalendarEvent:
    """One deterministic annual macro calendar event."""

    event_id: str
    event_date: date
    title: str
    category: MacroCalendarCategory
    country: Literal["US", "CN"]
    importance: Literal["high", "medium"]
    summary: str


def _roll_to_weekday(day: date) -> date:
    cur = day
    while cur.weekday() >= _WEEKEND_START:
        cur += timedelta(days=1)
    return cur


def _build_annual_macro_events() -> tuple[MacroCalendarEvent, ...]:
    events: list[MacroCalendarEvent] = []
    for year in _SUPPORTED_YEARS:
        for idx, (month, day_num) in enumerate(_FOMC_DATES[year], start=1):
            ev_date = date(year, month, day_num)
            events.append(
                MacroCalendarEvent(
                    event_id=f"macro:fomc:{ev_date.isoformat()}",
                    event_date=ev_date,
                    title=f"FOMC 利率决议 (#{idx})",
                    category="fomc",
                    country="US",
                    importance="high",
                    summary="美联储联邦公开市场委员会利率决议与政策声明发布窗",
                )
            )

        for month in range(1, 13):
            # PBOC LPR quotation: 20th of each month (next weekday if weekend).
            lpr_date = _roll_to_weekday(date(year, month, 20))
            events.append(
                MacroCalendarEvent(
                    event_id=f"macro:lpr:{lpr_date.isoformat()}",
                    event_date=lpr_date,
                    title=f"中国 {month:02d}月 LPR 报价",
                    category="lpr",
                    country="CN",
                    importance="high",
                    summary="全国银行间同业拆借中心 1Y/5Y 以上贷款市场报价利率",
                )
            )

            # China NBS CPI & PPI monthly release: 9th of month (or next weekday).
            cpi_date = _roll_to_weekday(date(year, month, 9))
            prev_month = 12 if month == 1 else month - 1
            events.append(
                MacroCalendarEvent(
                    event_id=f"macro:cpi_ppi:{cpi_date.isoformat()}",
                    event_date=cpi_date,
                    title=f"中国 {prev_month:02d}月 CPI / PPI",
                    category="cpi_ppi",
                    country="CN",
                    importance="medium",
                    summary="国家统计局月度居民消费价格指数与工业生产者出厂价格指数窗口",
                )
            )

            # China NBS Official Manufacturing & Non-Manufacturing PMI: month-end.
            last_day = calendar.monthrange(year, month)[1]
            pmi_date = date(year, month, last_day)
            events.append(
                MacroCalendarEvent(
                    event_id=f"macro:pmi:{pmi_date.isoformat()}",
                    event_date=pmi_date,
                    title=f"中国 {month:02d}月 官方 PMI",
                    category="pmi",
                    country="CN",
                    importance="medium",
                    summary="国家统计局制造业与非制造业采购经理指数发布",
                )
            )

    events.sort(key=lambda e: (e.event_date, e.event_id))
    return tuple(events)


_ALL_MACRO_EVENTS: Final[tuple[MacroCalendarEvent, ...]] = _build_annual_macro_events()


def list_macro_calendar_events(
    start_date: date,
    end_date: date,
    *,
    categories: Sequence[str] | None = None,
) -> tuple[MacroCalendarEvent, ...]:
    """Return deterministic macro events within ``[start_date, end_date]``."""
    if end_date < start_date:
        return ()
    allowed = {c.strip().lower() for c in categories} if categories else None
    return tuple(
        ev
        for ev in _ALL_MACRO_EVENTS
        if start_date <= ev.event_date <= end_date
        and (allowed is None or ev.category in allowed)
    )
