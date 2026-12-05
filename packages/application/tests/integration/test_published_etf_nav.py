"""NAV revisions require completed receipts and honor the source disclosure day."""

from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import polars as pl
import pytest
from ditto_application.processes.ingestion.prepare_etf_nav import PrepareEtfNav
from ditto_application.queries.etf_nav import read_etf_nav
from ditto_application.settings import ResearchExecutionSettings
from ditto_data.catalog.snapshot_reader import SnapshotReadService
from ditto_data.services.canonical_data import (
    CanonicalDataService,
    CanonicalDataset,
    CanonicalRead,
    PublicationInputs,
)
from time_machine import TimeMachineFixture


@pytest.mark.pit
def test_nav_uses_actual_completion_and_does_not_replay_undated_disclosures(
    tmp_path: Path, time_machine: TimeMachineFixture
) -> None:
    observed = datetime(2026, 11, 25, 3, tzinfo=UTC)
    completed = observed + timedelta(minutes=2)
    late_available = datetime(2026, 11, 26, 16, tzinfo=UTC)
    time_machine.move_to(late_available + timedelta(hours=2), tick=False)
    valuation_day = date(2026, 11, 24)
    rows = pl.DataFrame(
        {
            "source_ticker": ["510300.SH"] * 3 + ["506999.SH"],
            "instrument_id": [1, 1, 1, 2],
            "trade_date": [
                valuation_day,
                valuation_day,
                date(2026, 11, 23),
                valuation_day,
            ],
            "knowledge_date": [
                observed.date(),
                date(2026, 11, 26),
                None,
                observed.date(),
            ],
            "unit_nav": [4.5, 4.6, 4.4, 100.0],
            "acc_nav": [9.0, 9.1, None, None],
            "source": ["tushare"] * 4,
        }
    )
    canonical = CanonicalDataService(tmp_path)
    canonical.publish(
        {
            "etf_basic": CanonicalDataset(
                pl.DataFrame(
                    {
                        "source_ticker": ["510300.SH"],
                        "knowledge_date": [observed.date()],
                        "source_snapshot_id": ["complete-listing"],
                    }
                ),
                "knowledge_date",
                ("source_ticker", "knowledge_date"),
            )
        },
        PublicationInputs(
            scope_key="etf_basic",
            source_observations=("complete-listing",),
            source_cutoff=completed,
            mapping_hash="1" * 64,
            rules_hash="2" * 64,
            code_hash="3" * 64,
            environment_hash="4" * 64,
            limitations=(),
        ),
    )
    market = MagicMock()
    market.get_etf_nav.return_value = rows
    metadata = MagicMock()
    metadata.instrument.find_securities.return_value = rows.head(1).select(
        "instrument_id"
    )
    metadata.instrument.get_ticker_aliases.return_value = [("510300.SH", 1, True)]
    receipts = MagicMock(spec=SnapshotReadService)
    receipts.list_snapshots.return_value = tuple(
        SimpleNamespace(
            snapshot_id=key,
            dataset_id="etf_nav",
            source="tushare",
            created_at=observed,
            row_count=4,
            payload_retained=True,
            research_withdrawn=False,
        )
        for key in ("complete-nav", "unfinished-nav")
    )
    receipts.completion_times.return_value = {"complete-nav": completed}
    receipts.read.return_value = SimpleNamespace(
        frame=rows.drop("instrument_id"), observed_at=observed
    )

    publisher = PrepareEtfNav(
        receipts, canonical, market, metadata, ResearchExecutionSettings()
    )
    version = publisher.run()
    market.get_etf_nav.assert_called_once_with(include_revisions=True)
    publication = canonical.bind(version, scope_key="etf_nav")
    assert publication.manifest.inputs.source_observations == ("complete-nav",)
    assert canonical.read(publication, "etf_nav").height == 3
    assert read_etf_nav(
        canonical, publication, CanonicalRead(), cutoff=observed
    ).is_empty()
    first = read_etf_nav(canonical, publication, CanonicalRead(), cutoff=completed)
    assert first["unit_nav"].to_list() == [4.5]
    display = read_etf_nav(
        canonical, publication, CanonicalRead(), cutoff=completed, latest_display=True
    )
    assert display["unit_nav"].to_list() == [4.4, 4.5]
    before = read_etf_nav(
        canonical,
        publication,
        CanonicalRead(),
        cutoff=late_available - timedelta(microseconds=1),
    )
    assert before["unit_nav"].to_list() == [4.5]
    revised = read_etf_nav(
        canonical, publication, CanonicalRead(), cutoff=late_available
    )
    assert revised["unit_nav"].to_list() == [4.6]
