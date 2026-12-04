"""Qualification of actual sessions and source inputs in one workstation baseline."""

from datetime import UTC, date, datetime
from unittest.mock import Mock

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
from ditto_data.catalog.workstation_baseline import (
    BaselineObservation,
    BaselinePublication,
    WorkstationBaseline,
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
def test_older_index_row_cannot_be_taken_as_a_same_day_workstation_input(monkeypatch):
    service = WorkstationBaselineService(Mock(), Mock(), Mock(), Mock(), Mock(), Mock())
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
            "source_ticker": ["XIN9", "SPX"],
            "trade_date": [_PREVIOUS, _DAY],
            "close": [3000.0, 4000.0],
        }
    )
    monkeypatch.setattr(service, "read_observation", lambda _: raw)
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
        assert result.frame["trade_date"].to_list() == expected
    stale = service.read_input(
        _baseline(binding),
        "global_index_daily",
        scope=None,
        day=_DAY,
        instrument_id=None,
        source_ticker="XIN9",
    )
    assert stale.frame["trade_date"].to_list() == [_PREVIOUS]
