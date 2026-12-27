"""EOD package evidence must outlive readiness changes and preserve zero orders."""

from dataclasses import replace
from datetime import date, datetime
from zoneinfo import ZoneInfo

from ditto_application.queries.signal_dispatch import (
    describe_dispatch,
    recovered_datasets,
)
from ditto_data.catalog.lake_catalog_store import IngestionRunRow
from ditto_data.ingestion.signal_gate import PerStrategyGateDecision
from ditto_strategy.specs.store import EodSignalPackage

DAY = date(2026, 12, 25)
TZ = ZoneInfo("Asia/Shanghai")
GATE = PerStrategyGateDecision(
    "strategy", "动量", "stock", "emitted", ("eq_bar_daily",), (), ()
)
FAILED = IngestionRunRow(
    "r1",
    "wave1",
    "eq_bar_daily",
    DAY,
    "failed",
    "tushare",
    0,
    0,
    25,
    None,
    "2026-12-25T09:31:30Z",
    "2026-12-25T09:32:00Z",
)
RETRY = replace(
    FAILED,
    run_id="r2",
    wave="wave3",
    status="success",
    rows_written=2,
    finished_at="2026-12-25T14:16:30Z",
)
AFTER = datetime(2026, 12, 26, 8, tzinfo=TZ)


def test_dispatch_uses_original_deadline_and_verifiable_recovery() -> None:
    before = datetime(2026, 12, 25, 20, 14, tzinfo=TZ)
    assert describe_dispatch(GATE, DAY, before, {}, None).state == "pending"
    assert describe_dispatch(GATE, DAY, AFTER, {}, None).state == "missing"
    recovered = describe_dispatch(
        GATE, DAY, AFTER, recovered_datasets(DAY, [FAILED, RETRY], through=AFTER), None
    )
    assert recovered.state == "recovered_not_sent"
    assert recovered.scheduled_at.isoformat() == "2026-12-25T20:15:00+08:00"
    held = replace(GATE, status="held_pending_recovery")
    assert (
        describe_dispatch(
            held,
            DAY,
            AFTER,
            recovered_datasets(DAY, [FAILED, RETRY], through=AFTER),
            None,
        ).state
        == "missing"
    )
    assert not recovered_datasets(DAY, [RETRY], through=AFTER)
    assert not recovered_datasets(
        DAY, [replace(FAILED, wave="wave3"), RETRY], through=AFTER
    )
    assert not recovered_datasets(
        DAY, [replace(FAILED, finished_at=RETRY.finished_at), RETRY], through=AFTER
    )
    for invalid in (
        replace(RETRY, rows_written=0),
        replace(RETRY, finished_at="bad"),
        replace(RETRY, finished_at="2026-12-25T09:10:00Z"),
        replace(RETRY, target_date=date(2026, 12, 28)),
    ):
        assert not recovered_datasets(DAY, [FAILED, invalid], through=AFTER)


def test_empty_package_and_late_issue_do_not_change_the_gate() -> None:
    pkg = EodSignalPackage(
        "p",
        "strategy",
        1,
        "动量",
        DAY,
        date(2026, 12, 28),
        "h",
        datetime(2026, 12, 25, 20, 17, tzinfo=TZ),
        (),
    )
    sent = describe_dispatch(GATE, DAY, AFTER, {}, pkg)
    assert sent.item_count == 0
    assert sent.state == "sent"
    late = replace(pkg, created_at=datetime(2026, 12, 25, 22, 18, tzinfo=TZ))
    assert (
        describe_dispatch(
            GATE,
            DAY,
            AFTER,
            recovered_datasets(DAY, [FAILED, RETRY], through=AFTER),
            late,
        ).state
        == "reissued"
    )
    assert describe_dispatch(GATE, DAY, AFTER, {}, late).state == "sent"
    assert describe_dispatch(GATE, DAY, pkg.created_at, {}, late).state == "unknown"
