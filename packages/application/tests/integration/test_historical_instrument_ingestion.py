"""Historical identity -> normal DQ/write -> durable provider evidence."""

from datetime import date
from pathlib import Path
from unittest.mock import Mock

import polars as pl
import pytest
from ditto_data.errors import SourceRateLimitError
from ditto_kernel.instrument import InstrumentIngestParams
from ditto_platform.foundation import SQLiteClient, SQLitePool
from packages.application.tests.integration.test_ingestion_evidence_recovery import (
    _coordinator,
    _MarketSource,
    _pipeline,
)
from packages.data.tests.integration.test_historical_identifier import (
    make_historical_metadata,
)


@pytest.fixture
def service(tmp_path):
    schema = (
        Path(__file__).parents[4] / "packages/data/src/ditto_data/scripts/schema.sql"
    )
    pool = SQLitePool(str(tmp_path / "metadata.sqlite"), schema_path=schema)
    pool.init_schema()
    try:
        yield make_historical_metadata(SQLiteClient(pool))
    finally:
        pool.close()


@pytest.mark.parametrize(("ticker", "instrument_id"), [("600247", 1), ("000760", 2)])
def test_retired_ingestion_repeats_without_duplicate_or_reassigned_rows(
    tmp_path, service, ticker, instrument_id
):
    with _pipeline(tmp_path, "stock_daily") as runtime:
        symbol = f"{ticker}.{'SH' if ticker == '600247' else 'SZ'}"
        source = Mock(spec=_MarketSource)
        source.fetch_stock_daily.return_value = pl.DataFrame(
            {
                "source_ticker": [symbol],
                "trade_date": [date(2012, 11, 15)],
                "knowledge_date": [date(2012, 11, 16)],
                "close": [10.0],
            }
        )
        coordinator, _ = _coordinator(runtime, source, service)
        params = InstrumentIngestParams(
            ticker=ticker, start_date="2012-01-01", end_date="2012-12-31"
        )
        first = coordinator.ingest_by_instrument("stock_daily", params)
        assert first.status == "success", first
        source.fetch_stock_daily.assert_called_once_with(
            source_ticker=symbol, start_date=params.start_date, end_date=params.end_date
        )
        rows = runtime.store.read("market/stock/bars")
        assert rows["instrument_id"].to_list() == [instrument_id]
        evidence = runtime.ports.lifecycle_reader.list_complete()
        snapshots = runtime.ports.snapshot_reader.list_snapshots()
        assert evidence
        assert len(snapshots) == 1
        repeated = coordinator.ingest_by_instrument("stock_daily", params)
        assert repeated.status == "success", repeated
        assert runtime.store.read("market/stock/bars").equals(rows)
        assert runtime.ports.lifecycle_reader.list_complete() == evidence
        assert len(runtime.ports.snapshot_reader.list_snapshots()) == 1

        source.fetch_stock_daily.return_value = (
            source.fetch_stock_daily.return_value.with_columns(
                pl.lit(-1.0).alias("close")
            )
        )
        rejected = coordinator.ingest_by_instrument("stock_daily", params)
        assert rejected.status == "failed"
        assert runtime.store.read("market/stock/bars").equals(rows)
        assert runtime.ports.lifecycle_reader.list_complete() == evidence

        source.fetch_stock_daily.return_value = (
            source.fetch_stock_daily.return_value.head(0)
        )
        empty_params = InstrumentIngestParams(
            ticker=ticker, start_date="2012-12-29", end_date="2012-12-30"
        )
        empty = coordinator.ingest_by_instrument("stock_daily", empty_params)
        # A zero-row observation is not full-market coverage or a transport failure.
        assert empty.status == "success", empty
        empty_snapshot = next(
            item
            for item in runtime.ports.snapshot_reader.list_snapshots()
            if item.row_count == 0
        )
        assert empty_snapshot.request_start == empty_params.start_date
        before_failure = runtime.ports.lifecycle_reader.list_complete()
        source.fetch_stock_daily.side_effect = SourceRateLimitError(
            message="injected provider rate limit", source="tushare"
        )
        failed = coordinator.ingest_by_instrument("stock_daily", empty_params)
        assert failed.status == "failed"
        assert failed.error == "RATE_LIMIT"
        assert runtime.ports.lifecycle_reader.list_complete() == before_failure
        assert runtime.store.read("market/stock/bars").equals(rows)
