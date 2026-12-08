"""The financial query exposes each consolidated disclosure after announcement."""

from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import polars as pl
import pytest
from ditto_application.exceptions import AppQueryError
from ditto_application.processes.ingestion.prepare_financial_statements import (
    PrepareFinancialStatements,
)
from ditto_application.published_history import FINANCIAL_STATEMENT_SCOPE
from ditto_application.queries.fundamental import FundamentalQueryFacade
from ditto_application.settings import ResearchExecutionSettings
from ditto_data.catalog.snapshot_reader import SnapshotReadService
from ditto_data.services.canonical_data import CanonicalDataService
from ditto_data.services.fundamental_store import statement_query_columns
from ditto_data.services.metadata.instrument import InstrumentService


@pytest.mark.pit
def test_statement_query_reads_completed_canonical_versions(tmp_path: Path) -> None:
    dataset = "cash_flow"
    ticker = "000034.SZ"
    anchor = date(2024, 4, 15)
    first = datetime(2024, 4, 21, 15, 55, tzinfo=UTC)
    complete = datetime(2024, 4, 21, 16, 5, tzinfo=UTC)
    revision = datetime(2024, 4, 24, 12, tzinfo=UTC)
    reader = MagicMock(spec=SnapshotReadService)

    def list_snapshots(*, dataset_id: str) -> tuple[SimpleNamespace, ...]:
        return tuple(
            SimpleNamespace(
                snapshot_id=f"{dataset_id}:{kind}",
                source="tushare",
                created_at=stamp,
                observations=(stamp,),
                payload_retained=True,
                row_count=1,
                research_withdrawn=False,
                known_report_period_gaps=(),
                market_wide=False,
                source_ticker_scope=frozenset(codes),
                response_metadata=() if exchange is None else (("exchange", exchange),),
            )
            for kind, stamp, codes, exchange in (
                ("parent", first, (ticker,), None),
                ("first", first, (ticker,), None),
                ("revision", revision, (), "SZSE"),
                ("incomplete", revision, (ticker,), None),
                ("wrong_market", revision, (), "SSE"),
                ("unscoped", revision, ("000035.SZ",), None),
            )
        )

    def completed(
        candidates: tuple[SimpleNamespace, ...], cutoff: datetime
    ) -> dict[str, datetime]:
        assert revision <= cutoff
        return {
            row.snapshot_id: max(row.created_at, complete)
            for row in candidates
            if not row.snapshot_id.endswith(":incomplete")
        }

    def read(
        snapshot_id: str, *, completed_before: datetime, row_filter: pl.Expr
    ) -> SimpleNamespace:
        table, kind = snapshot_id.split(":")
        assert completed_before >= revision
        assert kind != "incomplete"
        amount = {
            "parent": 999.0,
            "first": 100.0,
            "revision": 150.0,
            "wrong_market": 999.0,
            "unscoped": 999.0,
        }[kind]
        values = {
            name: [amount]
            for name in statement_query_columns(table)
            if name
            not in {
                "instrument_id",
                "report_date",
                "knowledge_date",
                "effective_from",
                "effective_to",
            }
        }
        return SimpleNamespace(
            frame=pl.DataFrame(
                {
                    "source_ticker": [ticker],
                    "report_date": [date(2023, 12, 31)],
                    "knowledge_date": [anchor],
                    "source_report_type": ["11" if kind == "parent" else "1"],
                    **values,
                }
            ).filter(row_filter)
        )

    reader.list_snapshots.side_effect = list_snapshots
    reader.completion_times.side_effect = completed
    reader.read.side_effect = read
    canonical = CanonicalDataService(tmp_path)
    store = MagicMock()
    instruments = MagicMock(spec=InstrumentService)
    instruments.get_ticker_aliases.return_value = [(ticker, 1, False)]
    instruments.get_source_tickers.return_value = {anchor.isoformat(): ticker}
    facade = FundamentalQueryFacade(
        store, snapshot_reads=reader, instruments=instruments, canonical=canonical
    )
    with pytest.raises(AppQueryError, match="no completed canonical data"):
        facade.get_cash_flow(1, date(2024, 4, 25), allow_experimental_data=True)
    version = PrepareFinancialStatements(
        reader, canonical, ResearchExecutionSettings()
    ).run()
    bound = canonical.bind(version, scope_key=FINANCIAL_STATEMENT_SCOPE)
    assert set(bound.manifest.datasets) == {
        "income_statement",
        "balance_sheet",
        dataset,
    }
    assert all(
        receipt.endswith((":first", ":revision"))
        for receipt in bound.manifest.inputs.source_observations
    )
    reader.reset_mock()
    # Announced on 04-15: knowable from the next day, whatever day it was fetched.
    assert (
        facade.get_cash_flow(1, date(2024, 4, 15), allow_experimental_data=True) is None
    )
    for as_of in (date(2024, 4, 16), date(2024, 4, 22), date(2024, 4, 24)):
        statement = facade.get_cash_flow(1, as_of, allow_experimental_data=True)
        assert statement is not None
        # The value observed last covers the one fetched first.
        assert statement["net_cash_flow"].item() == 150.0
        assert statement["effective_from"].item() == date(2024, 4, 16)
        assert statement["knowledge_date"].item() == anchor
    reader.read.assert_not_called()
    store.get_cash_flow.assert_not_called()
