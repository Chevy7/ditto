"""Completed market listings reach both ordinary security queries."""

from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import polars as pl
import pytest
from ditto_application.processes.ingestion.prepare_etf_listings import (
    PrepareETFListings,
)
from ditto_application.published_history import ETF_BASIC_DATASET
from ditto_application.queries.metadata import MetadataQueryFacade
from ditto_application.queries.published_etf_listings import read_etf_listings
from ditto_application.settings import ResearchExecutionSettings
from ditto_data.catalog.snapshot_reader import SnapshotReadService
from ditto_data.services.canonical_data import CanonicalDataService
from time_machine import TimeMachineFixture


@pytest.mark.pit
def test_listing_status_changes_at_completed_receipt_for_the_same_listing(
    tmp_path: Path, time_machine: TimeMachineFixture
) -> None:
    listed = date(2024, 5, 20)
    replacement = date(2026, 11, 27)
    delisted = date(2026, 11, 30)
    now = datetime(2026, 11, 30, 8, tzinfo=UTC)
    received = now - timedelta(seconds=30)
    earlier = received - timedelta(days=1)
    source_cutoff = now + timedelta(minutes=2)
    time_machine.move_to(source_cutoff, tick=False)
    reader = MagicMock(spec=SnapshotReadService)
    reader.list_snapshots.return_value = tuple(
        SimpleNamespace(
            snapshot_id=key,
            created_at=stamp,
            market_wide=True,
            payload_retained=True,
            row_count=3,
            research_withdrawn=False,
            schema_fingerprint='{"list_status":"String"}'
            if key != "identity_only"
            else '{"name":"String"}',
        )
        for key, stamp in (
            ("earlier", earlier),
            ("confirmed", received),
            ("unfinished", now),
            ("identity_only", now + timedelta(seconds=10)),
        )
    )
    reader.completion_times.return_value = {
        "earlier": earlier,
        "confirmed": now,
        "identity_only": now + timedelta(seconds=20),
    }

    def load(snapshot_id: str, *, completed_before: datetime) -> SimpleNamespace:
        assert completed_before == source_cutoff
        assert snapshot_id in ("earlier", "confirmed")
        first = snapshot_id == "earlier"
        rows = pl.DataFrame(
            {
                "exchange": ["SZSE", "SZSE", "SSE"],
                "ticker": ["159528", "159528", "563280"],
                "source_ticker": ["159528.SZ", "159528.SZ", "563280.SH"],
                "list_date": [listed, replacement, listed],
                "list_status": ["L" if first else "D", "L", "L" if first else "D"],
            }
        )
        if not first:
            rows = rows.with_columns(pl.Series("delist_date", [delisted, None, None]))
        return SimpleNamespace(frame=rows)

    reader.read.side_effect = load
    canonical = CanonicalDataService(tmp_path)
    publisher = PrepareETFListings(reader, canonical, ResearchExecutionSettings())
    version_id = publisher.run()
    assert publisher.run() == version_id
    assert reader.read.call_count == 2
    bound = canonical.bind(version_id, scope_key=ETF_BASIC_DATASET)
    assert bound.manifest.inputs.source_observations == ("earlier", "confirmed")
    assert read_etf_listings(
        canonical, bound, cutoff=earlier - timedelta(microseconds=1)
    ).is_empty()
    assert read_etf_listings(canonical, bound, cutoff=received)[
        "source_snapshot_id"
    ].unique().to_list() == ["earlier"]
    confirmed = read_etf_listings(canonical, bound, cutoff=now)
    assert confirmed["source_snapshot_id"].unique().to_list() == ["confirmed"]
    assert confirmed.filter(pl.col("ticker") == "563280")["delist_date"].item() is None

    metadata = MagicMock()
    registered = pl.DataFrame(
        {
            "instrument_id": [1, 2, 3, 4],
            "asset_class": ["etf", "etf", "etf", "stock"],
            "exchange": ["SZSE", "SZSE", "SSE", "SZSE"],
            "ticker": ["159528", "159528", "563280", "159528"],
            "list_date": [
                listed.isoformat(),
                replacement.isoformat(),
                listed.isoformat(),
                listed.isoformat(),
            ],
            "is_active": [1, 1, 1, 1],
        }
    )
    metadata.find_securities.return_value = registered
    metadata.instrument.get_instrument.side_effect = lambda identity: registered.row(
        identity - 1, named=True
    )
    facade = MetadataQueryFacade(metadata, canonical=canonical)
    time_machine.move_to(now - timedelta(microseconds=1), tick=False)
    before = facade.get_instrument(1)
    assert before is not None
    assert before["is_active"] == 1
    time_machine.move_to(now, tick=False)
    after = facade.get_instrument(1)
    reused = facade.get_instrument(2)
    assert after is not None
    assert reused is not None
    assert after["is_active"] == 0
    assert reused["is_active"] == 1
    assert facade.find_securities(is_active=False)["instrument_id"].to_list() == [1, 3]
    assert facade.find_securities(is_active=True)["instrument_id"].to_list() == [2, 4]
    assert registered["is_active"].to_list() == [1, 1, 1, 1]
