"""C2 evidence keeps the first cutoff and treats gaps as absent proof."""

import json
from datetime import date, datetime, time, timedelta
from typing import cast
from zoneinfo import ZoneInfo

import pytest
from apps.backend.tests.fixtures.close_five_day_readiness import (
    CalendarDay,
    OriginalCheckpoint,
    ReadinessLedger,
    evaluate,
    main,
)

_SHANGHAI = ZoneInfo("Asia/Shanghai")
_START = date(2026, 11, 23)
_REVISION = "a" * 40


def _clock(day: date, hour: int, minute: int = 0) -> datetime:
    return datetime.combine(day, time(hour, minute), _SHANGHAI)


def _ledger(days: int = 5) -> ReadinessLedger:
    calendar: list[CalendarDay] = []
    observations: list[OriginalCheckpoint] = []
    for offset in range(days):
        session = _START + timedelta(days=offset)
        deadline = _clock(session, 22, 45) if session.weekday() < 5 else None
        calendar.append(CalendarDay(trade_date=session, deadline=deadline))
        if deadline is not None:
            observations.append(
                OriginalCheckpoint(
                    trade_date=session,
                    evidence_ref=f"reviewed-original:{session}",
                    worker_revision=_REVISION,
                    mode="natural",
                    started_at=_clock(session, 21, 55),
                    cutoff_at=deadline,
                    recorded_at=deadline + timedelta(seconds=1),
                    outcome="ready_by_deadline",
                    qualified_at=deadline,
                )
            )
    return ReadinessLedger(
        purpose="A 股次日建议",
        checkpoint="22:45",
        deadline_day_offset=0,
        policy_ref="local-080#C2",
        calendar_ref="pinned-calendar-sha",
        deployed_at=_clock(_START, 12),
        as_of=_clock(calendar[-1].trade_date, 23),
        accepted_worker_revisions=[_REVISION],
        calendar=calendar,
        observations=observations,
    )


@pytest.mark.pit
def test_late_day_stays_failed_after_recovery_and_weekend_is_not_a_gap():
    ledger = _ledger(8)
    failed = ledger.observations[0]
    failed.outcome = "open_at_check"
    failed.qualified_at = None
    failed.recovered_at = _clock(_START, 23)

    report = evaluate(ledger)
    assert report["five_day_on_time"] is True
    assert report["qualifying_trade_dates"] == [
        _START + timedelta(days=offset) for offset in (1, 2, 3, 4, 7)
    ]
    sessions = cast("list[dict[str, object]]", report["sessions"])
    assert sessions[0]["result"] == "open_at_check"
    assert sessions[0]["recovered_at"] == failed.recovered_at


@pytest.mark.pit
@pytest.mark.parametrize(
    ("change", "expected"),
    [
        ({"mode": "manual"}, "ineligible"),
        ({"mode": "accelerated"}, "ineligible"),
        ({"mode": "isolated"}, "ineligible"),
        ({"worker_revision": "b" * 40}, "ineligible"),
        ({"started_at": _clock(_START, 11)}, "ineligible"),
        ({"cutoff_at": _clock(_START, 22) + timedelta(days=5)}, "ineligible"),
        ({"outcome": "published_after_deadline"}, "published_after_deadline"),
        ({"outcome": "closed"}, "closed"),
        ({"started_at": _clock(_START + timedelta(days=4), 22, 46)}, "ineligible"),
        ({"recorded_at": _clock(_START + timedelta(days=4), 22, 44)}, "ineligible"),
        ({"qualified_at": _clock(_START + timedelta(days=4), 22, 46)}, "unverified"),
        ({"recorded_at": _clock(_START + timedelta(days=4), 23, 5)}, "missing"),
    ],
)
def test_fifth_day_requires_its_exact_natural_first_cutoff(change, expected):
    ledger = _ledger()
    ledger.observations[-1] = ledger.observations[-1].model_copy(update=change)
    report = evaluate(ledger)
    assert report["five_day_on_time"] is False
    sessions = cast("list[dict[str, object]]", report["sessions"])
    assert sessions[-1]["result"] == expected


@pytest.mark.pit
def test_natural_cutoff_worker_can_read_evidence_of_earlier_readiness():
    ledger = _ledger()
    item = ledger.observations[-1]
    item.started_at = item.cutoff_at + timedelta(milliseconds=100)
    item.qualified_at = item.cutoff_at - timedelta(minutes=20)

    assert evaluate(ledger)["five_day_on_time"] is True


def test_missing_calendar_fails_and_missing_due_checkpoint_breaks_a_streak():
    ledger = _ledger(8)
    ledger.calendar.pop(5)
    with pytest.raises(ValueError, match="calendar coverage missing"):
        evaluate(ledger)
    ledger = _ledger(8)
    ledger.observations.pop()
    report = evaluate(ledger)
    assert report["five_day_on_time"] is False
    assert report["consecutive_on_time"] == 0


@pytest.mark.pit
def test_malformed_cutoff_cannot_hide_a_later_session():
    ledger = _ledger(8)
    ledger.calendar[7].deadline = _clock(_START, 11)
    ledger.observations.pop()
    with pytest.raises(
        ValueError, match="cutoff falls outside its declared date offset"
    ):
        evaluate(ledger)


def test_cli_keeps_five_due_days_when_the_next_cutoff_is_pending(
    tmp_path, monkeypatch, capsys
):
    ledger = _ledger(8)
    ledger.as_of = _clock(ledger.calendar[-1].trade_date, 20)
    item = ledger.observations[-1]
    item.outcome = "ready_by_deadline"
    item.recorded_at = _clock(ledger.calendar[-1].trade_date, 19)
    path = tmp_path / "ledger.json"
    path.write_text(ledger.model_dump_json())
    monkeypatch.setattr("sys.argv", ["close_five_day_readiness", str(path)])

    assert main() == 0
    output = json.loads(capsys.readouterr().out)
    assert output["five_day_on_time"] is True
    assert output["sessions"][-1]["result"] == "pending"
    assert output["sessions"][-1]["original"] is None
    assert output["sessions"][-1]["recorded_at"] is None


@pytest.mark.pit
def test_morning_checkpoint_uses_business_date_before_midnight_deployment():
    ledger = _ledger(8)
    next_day = _START + timedelta(days=1)
    ledger.deadline_day_offset = 1
    ledger.deployed_at = _clock(next_day, 0, 10)
    ledger.as_of = _clock(next_day, 8)
    ledger.calendar = [
        CalendarDay(trade_date=_START, deadline=_clock(next_day, 7, 30)),
        CalendarDay(
            trade_date=next_day, deadline=_clock(next_day + timedelta(days=1), 7, 30)
        ),
    ]
    ledger.observations = [
        ledger.observations[0].model_copy(
            update={
                "cutoff_at": _clock(next_day, 7, 30),
                "started_at": _clock(next_day, 7, 30),
                "qualified_at": _clock(next_day, 6),
                "recorded_at": _clock(next_day, 7, 31),
            }
        )
    ]

    report = evaluate(ledger)
    sessions = cast("list[dict[str, object]]", report["sessions"])
    assert sessions[0]["trade_date"] == _START
    assert sessions[0]["result"] == "on_time"
    assert sessions[1]["result"] == "pending"


@pytest.mark.pit
def test_recovery_before_the_original_cutoff_is_invalid():
    ledger = _ledger()
    item = ledger.observations[-1]
    item.outcome = "open_at_check"
    item.recovered_at = item.cutoff_at - timedelta(minutes=1)

    with pytest.raises(ValueError, match="recovery must follow the original cutoff"):
        evaluate(ledger)
