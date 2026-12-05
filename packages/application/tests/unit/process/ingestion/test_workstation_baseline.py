"""Qualification of actual sessions and source inputs in one workstation baseline."""

from datetime import UTC, date, datetime, timedelta
from unittest.mock import Mock, call

import polars as pl
import pytest
from ditto_application.exceptions import AppQueryError
from ditto_application.processes.ingestion.advance_history import CLOSE_ETF_HISTORY
from ditto_application.processes.ingestion.historical_members import (
    FULL_A_SHARE_HISTORY,
)
from ditto_application.processes.ingestion.workstation_baseline import (
    WorkstationBaselineService,
)
from ditto_application.settings import ResearchExecutionSettings
from ditto_data.catalog.workstation_baseline import (
    BaselineObservation,
    BaselinePublication,
    WorkstationBaseline,
    WorkstationBaselineChanged,
)
from ditto_data.services.canonical_data import CanonicalDataService

_PREVIOUS = date(2026, 12, 2)
_DAY = date(2026, 12, 3)
_CUTOFF = datetime(2026, 12, 3, 15, tzinfo=UTC)


def _baseline(*observations: BaselineObservation) -> WorkstationBaseline:
    return WorkstationBaseline(
        publications=(
            BaselinePublication(
                scope_key=FULL_A_SHARE_HISTORY,
                version_id="a" * 64,
                first=_PREVIOUS,
                through=_DAY,
                source_cutoff=_CUTOFF,
            ),
            BaselinePublication(
                scope_key=CLOSE_ETF_HISTORY,
                version_id="b" * 64,
                first=_PREVIOUS,
                through=_DAY,
                source_cutoff=_CUTOFF,
            ),
        ),
        observations=observations,
    )


@pytest.mark.parametrize("problem", ["closed session", "missing payload"])
def test_joint_qualification_checks_both_live_archives_and_calendars(problem):
    canonical = Mock(spec=CanonicalDataService)
    canonical.bind.return_value.manifest.datasets = {}
    canonical.read.side_effect = [
        pl.DataFrame({"is_open": [True]}),
        pl.DataFrame({"is_open": [False]}),
    ]
    if problem == "missing payload":
        canonical.assert_archive_present.side_effect = [None, ValueError("missing")]
    service = WorkstationBaselineService(
        canonical, Mock(), Mock(), Mock(), Mock(), Mock()
    )

    with pytest.raises(AppQueryError, match="same business date"):
        service.joint_versions(_baseline(), _DAY)


@pytest.mark.pit
def test_morning_share_only_refresh_uses_actual_cutoff_and_reloads_newer_baseline(
    monkeypatch, time_machine
):
    canonical = Mock(spec=CanonicalDataService)
    financial = BaselineObservation(
        dataset="income_statement",
        source="tushare",
        snapshot_id="financial",
        checksum="financial-checksum",
        first=_DAY,
        through=_DAY,
        knowledge_cutoff=_CUTOFF,
    )
    ready_at = datetime.fromisoformat("2026-12-04T10:46:00+08:00")
    share = financial.model_copy(
        update={
            "dataset": "fund_share",
            "snapshot_id": "late-share",
            "knowledge_cutoff": ready_at,
        }
    )
    active = _baseline(financial)
    canonical.workstation_baseline.return_value = active
    shares, reads = Mock(), Mock()
    shares.market_receipt.side_effect = lambda source, _: (
        share if source == "tushare" else None
    )
    reads.read.return_value.frame = pl.DataFrame(
        {"trade_date": [_DAY], "knowledge_date": [ready_at.date()], "fd_share": [999.0]}
    )
    service = WorkstationBaselineService(
        canonical, Mock(), Mock(), reads, shares, Mock()
    )
    monkeypatch.setattr(service, "_etf_sessions", lambda _: [_DAY])
    monkeypatch.setattr(service, "_binding", lambda snapshot, *, session: snapshot)
    monkeypatch.setattr(service, "_publish_observation", lambda item, **_: item)

    time_machine.move_to("2026-12-04T08:45:00+08:00", tick=False)
    service.refresh_listed_share()
    canonical.stage_workstation_baseline.assert_not_called()
    canonical.activate_workstation_baseline.assert_not_called()

    newer_financial = financial.model_copy(update={"snapshot_id": "financial-newer"})
    concurrent = _baseline(newer_financial)
    candidates = [_baseline(financial, share), _baseline(newer_financial, share)]
    canonical.workstation_baseline.side_effect = [active, concurrent]
    canonical.stage_workstation_baseline.side_effect = candidates
    canonical.activate_workstation_baseline.side_effect = [
        WorkstationBaselineChanged("active baseline advanced"),
        None,
    ]
    time_machine.move_to(ready_at, tick=False)
    service.refresh_listed_share()
    versions = {FULL_A_SHARE_HISTORY: "a" * 64, CLOSE_ETF_HISTORY: "b" * 64}
    assert canonical.stage_workstation_baseline.call_args_list == [
        call(versions, (financial, share)),
        call(versions, (newer_financial, share)),
    ]
    assert canonical.activate_workstation_baseline.call_args_list == [
        call(candidates[0].baseline_id, previous=active.baseline_id),
        call(candidates[1].baseline_id, previous=concurrent.baseline_id),
    ]


@pytest.mark.pit
def test_published_index_rows_preserve_the_receipt_cutoff_and_same_day_qualification(
    tmp_path,
):
    binding = BaselineObservation(
        dataset="global_index_daily",
        source="tushare",
        snapshot_id="id",
        checksum="checksum",
        first=_PREVIOUS,
        through=_DAY,
        knowledge_cutoff=_CUTOFF,
    )
    raw = pl.DataFrame(
        {
            "source_ticker": ["XIN9", "SPX", "SPX"],
            "trade_date": [_PREVIOUS, _DAY, _DAY],
            "available_at": [_CUTOFF, _CUTOFF, _CUTOFF + timedelta(microseconds=1)],
            "close": [3000.0, 4000.0, 999999.0],
        }
    )
    snapshots, reads = Mock(), Mock()
    snapshots.get_snapshot.return_value = Mock(
        dataset_id=binding.dataset,
        source=binding.source,
        checksum=binding.checksum,
        payload_retained=True,
        research_withdrawn=False,
    )
    reads.read.return_value.frame = raw
    service = WorkstationBaselineService(
        CanonicalDataService(tmp_path),
        snapshots,
        Mock(),
        reads,
        Mock(),
        ResearchExecutionSettings(),
    )
    (published,) = service.prepare_bound_observations(_baseline(binding))
    reads.read.side_effect = AssertionError("consumer opened provider payload")
    for ticker, expected in (("XIN9", []), ("SPX", [_DAY])):
        result = service.read_input(
            _baseline(binding),
            "global_index_daily",
            scope=None,
            day=_DAY,
            instrument_id=None,
            source_ticker=ticker,
            same_session=True,
        )
        assert result.identity == published.version_id
        assert result.frame["trade_date"].to_list() == expected
        if ticker == "SPX":
            assert result.frame["close"].to_list() == [4000.0]
    stale = service.read_input(
        _baseline(binding),
        "global_index_daily",
        scope=None,
        day=_DAY,
        instrument_id=None,
        source_ticker="XIN9",
    )
    assert stale.frame["trade_date"].to_list() == [_PREVIOUS]
    assert reads.read.call_count == 1
