"""Pledge history is exposed only after the receipt can be used."""

import sqlite3
from datetime import UTC, date, datetime, timedelta
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import polars as pl
import pytest
from ditto_application.exceptions import AppQueryError
from ditto_application.processes.ingestion.prepare_pledge_history import (
    PreparePledgeHistory,
)
from ditto_application.published_history import PLEDGE_RATIO_DATASET
from ditto_application.queries.capital import CapitalQueryFacade
from ditto_application.queries.pledge_history import read_pledge_history
from ditto_application.settings import ResearchExecutionSettings
from ditto_data.catalog.snapshot_reader import SnapshotReadService
from ditto_data.services.canonical_data import CanonicalDataService, CanonicalRead
from ditto_data.services.metadata.instrument import InstrumentService
from time_machine import TimeMachineFixture


@pytest.mark.pit
def test_pledge_catalog_query_error_can_degrade_a_consumer() -> None:
    canonical = MagicMock(spec=CanonicalDataService)
    canonical.bind.side_effect = sqlite3.OperationalError("catalog lookup failed")
    instruments = MagicMock(spec=InstrumentService)
    instruments.get_ticker_aliases.return_value = [("000006.SZ", None, None)]
    with pytest.raises(AppQueryError, match="catalog lookup failed"):
        read_pledge_history(canonical, instruments, 1, date(2026, 11, 30))


@pytest.mark.pit
def test_pledge_query_uses_verified_receipt_time_and_retains_reversions(
    tmp_path: Path, time_machine: TimeMachineFixture
) -> None:
    time_machine.move_to(datetime(2026, 12, 6, tzinfo=UTC), tick=False)
    source_ticker = "000006.SZ"
    previous_period = date(2026, 11, 20)
    report_period = date(2026, 11, 27)
    receipts = {
        "previous": (previous_period, datetime(2026, 11, 23, 2, tzinfo=UTC), 4.0),
        "first": (report_period, datetime(2026, 11, 29, 18, tzinfo=UTC), 9.63),
        "repeat": (report_period, datetime(2026, 12, 1, 2, tzinfo=UTC), 9.63),
        "revision": (report_period, datetime(2026, 12, 2, 2, tzinfo=UTC), 18.0),
        "reversion": (report_period, datetime(2026, 12, 3, 2, tzinfo=UTC), 9.63),
        "incomplete": (report_period, datetime(2026, 12, 4, 2, tzinfo=UTC), 99.0),
    }
    reader = MagicMock(spec=SnapshotReadService)
    reader.list_snapshots.return_value = tuple(
        SimpleNamespace(
            snapshot_id=identity,
            request_end=period.isoformat(),
            created_at=stamp,
            payload_retained=True,
            row_count=2,
            research_withdrawn=False,
            market_wide=True,
            source_ticker_scope=frozenset(),
        )
        for identity, (period, stamp, _) in receipts.items()
    )
    reader.completion_times.return_value = {
        key: stamp + timedelta(seconds=30)
        for key, (_, stamp, _) in receipts.items()
        if key != "incomplete"
    }

    def load(snapshot_id: str, *, completed_before: datetime) -> SimpleNamespace:
        assert snapshot_id != "incomplete"
        period, stamp, ratio = receipts[snapshot_id]
        assert stamp < completed_before
        return SimpleNamespace(
            frame=pl.DataFrame(
                {
                    "source_ticker": [source_ticker, "300001.SZ"],
                    "report_date": [period, period],
                    "knowledge_date": [period, period],
                    "pledge_ratio": [ratio, 3.0],
                    "total_shares": [2500.0, 1500.0],
                }
            )
        )

    reader.read.side_effect = load
    canonical = CanonicalDataService(tmp_path)
    instruments = MagicMock(spec=InstrumentService)
    instruments.get_ticker_aliases.return_value = [(source_ticker, 1, False)]
    instruments.get_source_tickers.return_value = dict.fromkeys(
        (previous_period.isoformat(), report_period.isoformat()), source_ticker
    )
    legacy = MagicMock()
    facade = CapitalQueryFacade(
        legacy, pledge_history=partial(read_pledge_history, canonical, instruments)
    )

    def query(day: date) -> list[tuple[date, float, str]]:
        frame = facade.get_pledge_ratio(1, day, allow_experimental_data=True)
        pairs = frame.select("report_date", "pledge_ratio", "source_snapshot_id")
        return pairs.rows(named=False)

    with pytest.raises(AppQueryError, match="no completed canonical data"):
        query(report_period)
    publisher = PreparePledgeHistory(reader, canonical, ResearchExecutionSettings())
    version = publisher.run()
    before = reader.read.call_count
    assert publisher.run() == version
    assert reader.read.call_count == before
    bound = canonical.bind(version, scope_key=PLEDGE_RATIO_DATASET)
    observed = canonical.read(bound, PLEDGE_RATIO_DATASET, CanonicalRead())
    assert set(observed["source_snapshot_id"].to_list()) == {
        "previous",
        "first",
        "revision",
        "reversion",
    }
    assert set(observed["source_ticker"].to_list()) == {source_ticker, "300001.SZ"}
    previous = [(previous_period, 4.0, "previous")]
    assert query(report_period) == previous
    assert query(date(2026, 11, 30)) == [(report_period, 9.63, "first"), *previous]
    assert query(date(2026, 12, 1)) == [(report_period, 9.63, "first"), *previous]
    assert query(date(2026, 12, 2)) == [(report_period, 18.0, "revision"), *previous]
    assert query(date(2026, 12, 5)) == [(report_period, 9.63, "reversion"), *previous]
    assert reader.read.call_count == before
    legacy.get_pledge_ratio.assert_not_called()
