"""Historical identity -> normal DQ/write -> durable provider evidence."""

from datetime import date
from pathlib import Path
from unittest.mock import Mock

import polars as pl
import pytest
from ditto_application.exceptions import AppProcessError
from ditto_application.processes.ingestion.data_writer import IngestionDataWriter
from ditto_data.errors import SourceRateLimitError
from ditto_data.services.deps import FundamentalWriters
from ditto_data.services.fundamental_store import FundamentalStore
from ditto_data.storage.fundamental.corporate.dividend_writer import DividendWriter
from ditto_data.storage.fundamental.financial.balance_sheet_writer import (
    BalanceSheetWriter,
)
from ditto_data.storage.fundamental.financial.cash_flow_writer import CashFlowWriter
from ditto_data.storage.fundamental.financial.income_statement_writer import (
    IncomeStatementWriter,
)
from ditto_data.storage.fundamental.specs import (
    BALANCE_SHEET_SPEC,
    CASH_FLOW_SPEC,
    DIVIDEND_SPEC,
    INCOME_STATEMENT_SPEC,
)
from ditto_kernel.instrument import InstrumentIngestParams
from ditto_platform.foundation import OnDuplicate, SQLiteClient, SQLitePool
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
        with pytest.raises(AssertionError):
            coordinator.ingest_by_instrument("stock_daily", params)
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


@pytest.mark.pit
@pytest.mark.parametrize(
    "dataset", ["income_statement", "balance_sheet", "cash_flow", "dividend"]
)
def test_historical_disclosures_use_announcement_identity(tmp_path, service, dataset):
    pool = SQLitePool(str(tmp_path / "metadata.sqlite"))
    client = SQLiteClient(pool)
    specs = {
        "income_statement": INCOME_STATEMENT_SPEC,
        "balance_sheet": BALANCE_SHEET_SPEC,
        "cash_flow": CASH_FLOW_SPEC,
        "dividend": DIVIDEND_SPEC,
    }
    store = FundamentalStore(
        Mock(),
        FundamentalWriters(
            balance_sheet=BalanceSheetWriter(BALANCE_SHEET_SPEC, client),
            income_statement=IncomeStatementWriter(INCOME_STATEMENT_SPEC, client),
            cash_flow=CashFlowWriter(CASH_FLOW_SPEC, client),
            dividend=DividendWriter(DIVIDEND_SPEC, client),
            corporate_actions=Mock(),
        ),
    )
    writer = IngestionDataWriter(service, Mock(), store, Mock(), Mock(), "tushare")
    row: dict[str, object] = dict.fromkeys(specs[dataset].columns, 1.0)
    row.update(
        source_ticker="600247.SH",
        report_date=date(2012, 9, 30),
        knowledge_date=date(2012, 11, 15),
        effective_from=date(2012, 11, 15),
        effective_to=None,
    )
    if dataset == "dividend":
        row.update(ex_dividend_date=date(2012, 12, 5), div_proc="实施")
    try:
        frame = pl.DataFrame([row])
        result = writer.write_data(dataset, frame, "2012-11-15", OnDuplicate.KEEP_FIRST)
        assert result.rows_written == 1
        # Dataset names are the fixed test parameter set above.
        records = client.fetchall(f"SELECT instrument_id FROM {dataset}")
        assert [record["instrument_id"] for record in records] == [1]
        with pytest.raises(AppProcessError, match="identity date"):
            writer.write_data(dataset, frame.drop("knowledge_date"), "2012-11-15")
        with pytest.raises(AppProcessError, match="identity date"):
            writer.write_data(
                dataset,
                frame.with_columns(pl.lit(None).alias("knowledge_date")),
                "2012-11-15",
            )
        with pytest.raises(AppProcessError, match="invalid identity date"):
            writer.write_data(
                dataset,
                frame.with_columns(pl.lit("").alias("knowledge_date")),
                "2012-11-15",
            )
        assert [
            record["instrument_id"]
            for record in client.fetchall(f"SELECT instrument_id FROM {dataset}")
        ] == [1]

        # The reused code's later announcement maps to the new issuer even when
        # its report period or ex-dividend date still points back to 2012.
        announced = date(2025, 1, 15)
        later = frame.with_columns(
            pl.lit(announced).alias("knowledge_date"),
            pl.lit(announced).alias("effective_from"),
        )
        later_result = writer.write_data(
            dataset, later, announced.isoformat(), OnDuplicate.KEEP_FIRST
        )
        assert later_result.rows_written == 1
        assert sorted(
            record["instrument_id"]
            for record in client.fetchall(f"SELECT instrument_id FROM {dataset}")
        ) == [1, 4]
    finally:
        pool.close()
