"""The indicator publisher keeps one value per disclosure: the one fetched last."""

from datetime import UTC, date, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

import polars as pl
import pytest
from ditto_application.exceptions import AppQueryError
from ditto_application.processes.ingestion.prepare_financial_indicators import (
    PrepareFinancialIndicators,
)
from ditto_application.published_history import FINANCIAL_INDICATOR_DATASET
from ditto_application.queries.financial_indicators import financial_indicators_as_of
from ditto_application.settings import ResearchExecutionSettings
from ditto_data.catalog.snapshot_reader import SnapshotReadService
from ditto_data.services.canonical_data import CanonicalDataService, CanonicalRead
from ditto_data.services.metadata_service import MetadataService
from ditto_platform.foundation.storage import CORRECTION_FLAG_COLUMN

_TICKER = "600356.SH"
_PERIOD = date(2026, 9, 30)
# (receipt id, completed at, rows of announcement day, eps, vendor correction)
_RECEIPTS = (
    (
        "original",
        datetime(2026, 11, 25, 14, tzinfo=UTC),
        ((date(2026, 10, 30), 0.46, False),),
    ),
    (
        "correction",
        datetime(2026, 11, 28, 14, tzinfo=UTC),
        ((date(2026, 10, 30), 0.47, True),),
    ),
    (
        "later",
        datetime(2026, 12, 2, 14, tzinfo=UTC),
        (
            # A lagging proxy returns the value the vendor already corrected.
            (date(2026, 10, 30), 0.46, False),
            (date(2026, 11, 20), 0.50, False),
        ),
    ),
)


@pytest.mark.pit
def test_indicator_disclosure_keeps_the_value_fetched_last(tmp_path) -> None:
    known = 2
    reader = MagicMock(spec=SnapshotReadService)
    reader.list_snapshots.side_effect = lambda **_: tuple(
        SimpleNamespace(
            snapshot_id=name,
            source="tushare",
            created_at=completed,
            payload_retained=True,
            row_count=len(rows),
            research_withdrawn=False,
        )
        for name, completed, rows in _RECEIPTS[:known]
    )
    reader.completion_times.side_effect = lambda candidates, cutoff: {
        row.snapshot_id: row.created_at for row in candidates
    }

    def read(snapshot_id: str, *, completed_before: datetime) -> SimpleNamespace:
        rows = next(rows for name, _, rows in _RECEIPTS if name == snapshot_id)
        return SimpleNamespace(
            frame=pl.DataFrame(
                {
                    "source_ticker": [_TICKER] * len(rows),
                    "report_date": [_PERIOD] * len(rows),
                    "knowledge_date": [day for day, _, _ in rows],
                    "eps": [eps for _, eps, _ in rows],
                    CORRECTION_FLAG_COLUMN: [flag for _, _, flag in rows],
                }
            )
        )

    reader.read.side_effect = read
    canonical = CanonicalDataService(tmp_path / "canonical")
    metadata = MagicMock(spec=MetadataService)
    metadata.instrument.resolve_instrument_ids_batch.return_value = {_TICKER: 1}
    publisher = PrepareFinancialIndicators(
        reader, metadata, canonical, ResearchExecutionSettings()
    )
    first = publisher.run()
    reader.read.reset_mock()
    known = 3
    second = publisher.run()
    assert second != first
    # Only the new receipt is read; the published prefix is reused as it is.
    reader.read.assert_called_once()
    assert reader.read.call_args.args[0] == "later"
    assert publisher.run() == second
    frame = canonical.read(
        canonical.bind(second, scope_key=FINANCIAL_INDICATOR_DATASET),
        FINANCIAL_INDICATOR_DATASET,
        CanonicalRead(),
    )
    assert frame.select("knowledge_date", "eps", "source_snapshot_id").sort(
        "knowledge_date"
    ).rows() == [
        (date(2026, 10, 30), 0.47, "correction"),
        (date(2026, 11, 20), 0.50, "later"),
    ]
    assert not {"available_at", "observed_at", "values_sha256"} & set(frame.columns)

    # Each disclosure is known from the day after its announcement, whenever it
    # was fetched.
    window = CanonicalRead(start=date(2026, 1, 1), end=_PERIOD, instrument_ids=(1,))
    for announced in (date(2026, 10, 29), date(2026, 10, 30)):
        with pytest.raises(AppQueryError, match="no disclosure known"):
            financial_indicators_as_of(canonical, window, announced)
    for cutoff, eps in (
        (date(2026, 10, 31), 0.47),
        (date(2026, 11, 19), 0.47),
        (date(2026, 11, 20), 0.47),
        (date(2026, 11, 21), 0.50),
    ):
        visible = financial_indicators_as_of(canonical, window, cutoff)
        assert visible["eps"].to_list() == [eps]
        assert visible["data_version_id"].to_list() == [second]
