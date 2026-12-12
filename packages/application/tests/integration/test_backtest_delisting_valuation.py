"""Report valuation serialization for a delisted holding with a last verified mark."""

from __future__ import annotations

from dataclasses import replace

import orjson
import pytest
from ditto_application.processes.execution.backtest_serialization import (
    serialize_report,
)
from ditto_backtest.audit import ExecutionAuditCollector
from ditto_backtest.delisting_valuation import (
    DelistingValuation,
    RetainedDelistedPosition,
)
from ditto_backtest.statistics import build_report
from ditto_kernel.identity import InstrumentId
from ditto_portfolio.accounting import Account, CashBook, Position


@pytest.mark.integration
def test_retained_delisting_is_disclosed_with_a_separate_zero_residual() -> None:
    iid = InstrumentId(1005888)
    source = "lake-v2:equity_daily:gen-1"
    last_quote = "2021-08-27"
    exit_day = "2021-08-30"
    retained = 938.0
    as_of = "2026-11-11"
    cash = 8601.938346023653

    account = Account(
        positions={iid: Position(iid, 700, 700, 1.34, retained, 0, 0, 0)},
        cash=CashBook(cash, cash, 0),
    ).get_view()
    collector = ExecutionAuditCollector()
    collector.record_account_view(as_of, account)
    old_report = build_report(collector, run_id="retained")
    old_payload, _ = serialize_report(old_report)
    assert "delisting_valuation" not in orjson.loads(old_payload)

    disclosure = DelistingValuation(
        as_of=as_of,
        holdings=(
            RetainedDelistedPosition(
                instrument_id=iid,
                ticker="300362.SZ",
                delisted_on=exit_day,
                last_quote_date=last_quote,
                valuation_date=last_quote,
                quantity=700,
                mark=1.34,
                market_value=retained,
                source_snapshot_id=source,
            ),
        ),
        retained_value=retained,
        nav_at_zero_residual=cash,
    )
    report = replace(old_report, delisting_valuation=disclosure)
    payload, tables = serialize_report(report)
    saved = orjson.loads(payload)
    assert saved["final_nav"] == pytest.approx(cash + retained)
    assert "fill_log" not in tables
    valuation = saved["delisting_valuation"]
    assert valuation["nav_at_zero_residual"] == pytest.approx(cash)
    assert valuation["retained_value"] == retained
    assert valuation["holdings"] == [
        {
            "instrument_id": int(iid),
            "ticker": "300362.SZ",
            "delisted_on": exit_day,
            "last_quote_date": last_quote,
            "valuation_date": last_quote,
            "quantity": 700,
            "mark": 1.34,
            "market_value": retained,
            "source_snapshot_id": source,
        }
    ]
