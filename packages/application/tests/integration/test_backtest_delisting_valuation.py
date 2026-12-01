"""Ordinary report valuation for a delisted balance backed by a frozen quote."""

from dataclasses import replace
from datetime import UTC, date, datetime

import orjson
import polars as pl
import pytest
from ditto_application.processes.execution.backtest_serialization import (
    serialize_report,
)
from ditto_application.processes.ingestion.frozen_history import FrozenHistoryProvider
from ditto_backtest.audit import ExecutionAuditCollector
from ditto_backtest.statistics import build_report
from ditto_data.services.canonical_data import (
    CanonicalDataService,
    CanonicalDataset,
    PublicationInputs,
)
from ditto_kernel.identity import InstrumentId
from ditto_portfolio.accounting import Account, CashBook, Position


def test_retained_delisting_is_disclosed_with_a_separate_zero_residual(
    tmp_path,
) -> None:
    iid = InstrumentId(1005888)
    source = "retained:stock_daily"
    last_quote = date(2021, 8, 27)
    exit_day = date(2021, 8, 30)
    retained = 938
    as_of = "2026-11-11"
    cash = 8601.938346023653
    service = CanonicalDataService(tmp_path)
    version = service.publish(
        {
            "stock_execution": CanonicalDataset(
                pl.DataFrame(
                    {
                        "instrument_id": [iid],
                        "trade_date": [last_quote],
                        "knowledge_date": [exit_day],
                        "close": [1.34],
                        "source_snapshot_id": [source],
                    }
                ),
                "trade_date",
                ("instrument_id", "trade_date"),
                "execution",
            )
        },
        PublicationInputs(
            scope_key="retained",
            source_cutoff=datetime(2026, 12, 1, tzinfo=UTC),
            source_observations=(source,),
            mapping_hash="1" * 64,
            rules_hash="2" * 64,
            code_hash="3" * 64,
            environment_hash="4" * 64,
            limitations=("historical reconstruction",),
            context={
                "asset_class": "stock",
                "source": "tushare",
                "start": str(last_quote),
                "execution_start": str(last_quote),
                "end": as_of,
                "ticker_ids": {"300362.SZ": iid},
                "benchmark_ids": {},
                "members": ["300362.SZ"],
                "sample_pool": {},
                "roster": [
                    {
                        "instrument_id": iid,
                        "source_ticker": "300362.SZ",
                        "delist_date": str(exit_day),
                        "effective_from": "2014-01-01",
                        "effective_to": "2019-01-01",
                    },
                    {
                        "instrument_id": iid,
                        "source_ticker": "300362.SZ",
                        "delist_date": str(exit_day),
                        "effective_from": "2020-01-01",
                    },
                ],
                "membership_intervals": [],
                "sources": [],
                "status_coverage": {},
                "cash_dividends": [],
                "share_conversions": [],
            },
        ),
    )
    provider = FrozenHistoryProvider.from_publication(service, service.bind(version))
    account = Account(
        positions={iid: Position(iid, 700, 700, 1.34, retained, 0, 0, 0)},
        cash=CashBook(cash, cash, 0),
    ).get_view()
    collector = ExecutionAuditCollector()
    collector.record_account_view(as_of, account)
    old_report = build_report(collector, run_id="retained")
    old_payload, _ = serialize_report(old_report)
    assert "delisting_valuation" not in orjson.loads(old_payload)

    report = replace(
        old_report, delisting_valuation=provider.delisting_valuation(account, as_of)
    )
    payload, tables = serialize_report(report)
    saved = orjson.loads(payload)
    assert saved["final_nav"] == pytest.approx(cash + retained)
    assert "fill_log" not in tables
    valuation = saved["delisting_valuation"]
    assert valuation["nav_at_zero_residual"] == pytest.approx(cash)
    assert valuation["retained_value"] == retained
    assert valuation["holdings"] == [
        {
            "instrument_id": iid,
            "ticker": "300362.SZ",
            "delisted_on": str(exit_day),
            "last_quote_date": str(last_quote),
            "valuation_date": str(last_quote),
            "quantity": 700,
            "mark": 1.34,
            "market_value": retained,
            "source_snapshot_id": source,
        }
    ]
    assert provider.delisting_valuation(account, str(last_quote)).holdings == ()
