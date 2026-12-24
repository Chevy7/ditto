"""Exact next-day plan reads for reopening saved post-market records."""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest
from ditto_analysis.research.plans import NextDayPlan, PlanCandidateNote
from ditto_application.exceptions import AppQueryError
from ditto_application.queries.next_day_plans import (
    NextDayPlanQueryService,
    NextDayPlanSummary,
)
from ditto_kernel.identity import InstrumentId

_CREATED = datetime(2026, 11, 10, 15, 5, tzinfo=UTC)


def _plan(
    *,
    observation_date: date = date(2026, 11, 10),
    created_at: datetime = _CREATED,
    source_judgment_id: str | None = None,
    source_review_id: str | None = None,
    next_day_plan: str = "次日开盘观察放量",
    notes: tuple[tuple[int, str], ...] = ((600779, "缩量回踩"), (510888, "跟随大盘")),
) -> NextDayPlan:
    return NextDayPlan(
        observation_date=observation_date,
        candidate_notes=tuple(
            PlanCandidateNote(InstrumentId(iid), reason) for iid, reason in notes
        ),
        next_day_plan=next_day_plan,
        created_at=created_at,
        source_judgment_id=source_judgment_id,
        source_review_id=source_review_id,
    )


class _Reader:
    def __init__(self, plans: tuple[NextDayPlan, ...]) -> None:
        self._plans = plans

    def get(self, plan_id: str) -> NextDayPlan | None:
        return next((item for item in self._plans if item.plan_id == plan_id), None)

    def list_recent(self, *, limit: int = 20) -> tuple[NextDayPlan, ...]:
        return self._plans[:limit]

    def list_by_observation(
        self, observation_date: str, *, limit: int = 20
    ) -> tuple[NextDayPlan, ...]:
        return tuple(
            item
            for item in self._plans
            if item.observation_date.isoformat() == observation_date
        )[:limit]


def test_get_returns_the_exact_recorded_plan() -> None:
    view = _plan()
    service = NextDayPlanQueryService(_Reader((view,)))

    assert service.get(view.plan_id) is view


def test_get_fails_closed_for_an_unknown_or_blank_identity() -> None:
    service = NextDayPlanQueryService(_Reader((_plan(),)))

    with pytest.raises(AppQueryError) as missing:
        service.get("next-day-plan:sha256:" + "0" * 64)
    assert missing.value.details["reason"] == "next_day_plan_not_found"
    with pytest.raises(AppQueryError):
        service.get("  ")


def test_list_recent_summarizes_without_live_market_state() -> None:
    view = _plan()
    service = NextDayPlanQueryService(_Reader((view,)))

    summaries = service.list_recent(limit=10)

    assert summaries == (
        NextDayPlanSummary(
            plan_id=view.plan_id,
            observation_date=view.observation_date,
            created_at=view.created_at,
            candidate_count=2,
            next_day_plan="次日开盘观察放量",
            source_judgment_id=None,
            source_review_id=None,
        ),
    )


def test_list_recent_exposes_the_source_judgment_reference() -> None:
    sourced = _plan(
        notes=((600779, "缩量回踩"),),
        next_day_plan="按判断结论执行观察",
        source_judgment_id="research-judgment:sha256:" + "4" * 64,
    )
    service = NextDayPlanQueryService(_Reader((sourced,)))

    summaries = service.list_recent(limit=10)

    assert summaries[0].source_judgment_id == "research-judgment:sha256:" + "4" * 64


def test_list_recent_exposes_the_source_review_reference() -> None:
    sourced = _plan(
        notes=((600779, "缩量回踩"),),
        next_day_plan="按复盘改进执行观察",
        source_review_id="account-review:sha256:" + "6" * 64,
    )
    service = NextDayPlanQueryService(_Reader((sourced,)))

    summaries = service.list_recent(limit=10)

    assert summaries[0].source_review_id == "account-review:sha256:" + "6" * 64
    assert summaries[0].source_judgment_id is None
