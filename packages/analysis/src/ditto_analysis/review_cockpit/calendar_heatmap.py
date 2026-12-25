"""Monthly daily PnL & discipline calendar heatmap aggregator."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

from ditto_kernel.trade_tags import is_discipline_violation_tag

__all__ = [
    "CalendarDayCell",
    "CalendarFillInput",
    "CalendarPlanInput",
    "CalendarReviewInput",
    "compute_pnl_discipline_calendar",
]


@dataclass(frozen=True, slots=True)
class CalendarFillInput:
    """One dated trade fill contributing to a calendar day cell."""

    trade_date: date
    realized_pnl: float
    total_pnl: float
    tags: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class CalendarPlanInput:
    """One dated next-day plan observation."""

    observation_date: date
    plan_id: str


@dataclass(frozen=True, slots=True)
class CalendarReviewInput:
    """One dated review note or period review marker."""

    review_date: date
    has_note: bool = True


@dataclass(frozen=True, slots=True)
class CalendarDayCell:
    """Calendar-date aggregation of PnL, fills, structure/discipline tags & notes."""

    trade_date: date
    realized_pnl: float
    total_pnl: float
    fill_count: int
    structure_tag_count: int
    discipline_violation_count: int
    plan_count: int
    has_review_note: bool
    tags: tuple[str, ...]


def _summarize_day_tags(
    day_fills: Sequence[CalendarFillInput],
) -> tuple[int, int, tuple[str, ...]]:
    tag_list: list[str] = []
    struct_cnt = 0
    viol_cnt = 0
    for f in day_fills:
        for raw in f.tags:
            tag = raw.strip()
            if not tag:
                continue
            if is_discipline_violation_tag(tag):
                viol_cnt += 1
            else:
                struct_cnt += 1
            if tag not in tag_list:
                tag_list.append(tag)
    return struct_cnt, viol_cnt, tuple(tag_list)


def compute_pnl_discipline_calendar(
    *,
    fills: Sequence[CalendarFillInput],
    plans: Sequence[CalendarPlanInput] = (),
    reviews: Sequence[CalendarReviewInput] = (),
    start_date: date | None = None,
    end_date: date | None = None,
) -> tuple[CalendarDayCell, ...]:
    """Aggregate PnL, fill counts, structure/violation tag counts & notes per date."""
    fills_by_day: dict[date, list[CalendarFillInput]] = {}
    plans_by_day: dict[date, int] = {}
    notes_by_day: dict[date, bool] = {}

    def _in_range(d: date) -> bool:
        return (start_date is None or d >= start_date) and (
            end_date is None or d <= end_date
        )

    for f in fills:
        if _in_range(f.trade_date):
            fills_by_day.setdefault(f.trade_date, []).append(f)
    for p in plans:
        if _in_range(p.observation_date):
            plans_by_day[p.observation_date] = (
                plans_by_day.get(p.observation_date, 0) + 1
            )
    for r in reviews:
        if _in_range(r.review_date) and r.has_note:
            notes_by_day[r.review_date] = True

    all_days = sorted(set(fills_by_day) | set(plans_by_day) | set(notes_by_day))
    cells: list[CalendarDayCell] = []
    for day in all_days:
        day_fills = fills_by_day.get(day, [])
        struct_cnt, viol_cnt, tags = _summarize_day_tags(day_fills)
        cells.append(
            CalendarDayCell(
                trade_date=day,
                realized_pnl=sum(f.realized_pnl for f in day_fills),
                total_pnl=sum(f.total_pnl for f in day_fills),
                fill_count=len(day_fills),
                structure_tag_count=struct_cnt,
                discipline_violation_count=viol_cnt,
                plan_count=plans_by_day.get(day, 0),
                has_review_note=notes_by_day.get(day, False),
                tags=tags,
            )
        )
    return tuple(cells)
