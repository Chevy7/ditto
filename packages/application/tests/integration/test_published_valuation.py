"""Lake v2 Parquet prices bind mixed-account retrospective valuation."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import polars as pl
import pytest
from ditto_application.contracts.signal_package import compute_signal_package_checksum
from ditto_application.exceptions import AppQueryError
from ditto_application.queries.history_comparison import (
    GetHistoryComparisonQuery,
    HistoryComparisonRequest,
)
from ditto_application.queries.model_history import (
    GetModelHistoryQuery,
    ModelHistoryRequest,
)
from ditto_application.queries.portfolio_history import (
    AccountHistoryRequest,
    GetManualHistoryQuery,
    GetPaperHistoryQuery,
)
from ditto_application.queries.published_valuation import PublishedValuation
from ditto_execution.paper.session import InMemoryPaperSessionStore
from ditto_execution.storage.sqlite.account_journal import SqliteAccountEventJournal
from ditto_kernel.identity import InstrumentId
from ditto_platform.foundation import SQLiteClient, SQLitePool
from ditto_portfolio.account_ledger import (
    AccountDefinition,
    AccountEventDraft,
    AccountEventSource,
    AccountEventType,
    AccountKind,
    create_account_event,
    ledger_hash,
)
from ditto_strategy.models import ArtifactKind, StrategyArtifactRecord
from ditto_strategy.storage.sqlite.strategy_artifact_store import (
    SQLiteStrategyArtifactReader,
    SQLiteStrategyArtifactWriter,
)
from packages.application.tests.lake_v2_test_support import (
    build_lake_fixture,
    seed_instruments,
    seed_weekday_calendar,
    write_equity_bars,
    write_etf_bars,
    write_index_bars,
)

_CUTOFF = datetime(2014, 10, 20, tzinfo=UTC)


def _seed_valuation_lake(
    tmp_path: Path,
    *,
    future_bad_bar: bool = False,
    calendar_gap: bool = False,
    include_index: bool = False,
):
    fx = build_lake_fixture(tmp_path)
    all_days = pl.date_range(
        date(2014, 10, 9), date(2014, 10, 17), eager=True
    ).to_list()
    if calendar_gap:
        entries = [
            (day, day.isoweekday() <= 5)
            for day in all_days
            if day != date(2014, 10, 14)
        ]
        fx.reference_store.upsert_trading_calendar("SSE", entries)
        open_days = [day for day, is_open in entries if is_open]
    else:
        open_days = seed_weekday_calendar(
            fx.reference_store, date(2014, 10, 9), date(2014, 10, 22)
        )
        open_days = [day for day in open_days if day <= date(2014, 10, 17)]

    seed_instruments(
        fx.reference_store, [1], asset_class="stock", list_dates={1: date(2010, 1, 1)}
    )
    seed_instruments(
        fx.reference_store, [2], asset_class="etf", list_dates={2: date(2010, 1, 1)}
    )

    stock_rows = []
    for day in open_days:
        suspended = date(2014, 10, 13) <= day <= date(2014, 10, 14)
        stock_rows.append(
            {
                "instrument_id": 1,
                "trade_date": day,
                "close": 9.0,
                "is_suspended": suspended,
            }
        )
    if future_bad_bar:
        stock_rows.append(
            {
                "instrument_id": 1,
                "trade_date": date(2014, 10, 21),
                "close": float("nan"),
                "is_suspended": False,
            }
        )
    write_equity_bars(fx.writer, pl.DataFrame(stock_rows))

    etf_rows = [
        {
            "instrument_id": 2,
            "trade_date": day,
            "close": 2.0,
            "volume": 0.0
            if date(2014, 10, 13) <= day <= date(2014, 10, 14)
            else 10_000.0,
        }
        for day in open_days
    ]
    write_etf_bars(fx.writer, pl.DataFrame(etf_rows))

    if include_index:
        seed_instruments(
            fx.reference_store,
            [3],
            asset_class="index",
            list_dates={3: date(2010, 1, 1)},
            ts_codes={3: "000300.SH"},
        )
        write_index_bars(
            fx.writer,
            pl.DataFrame(
                {
                    "index_code": ["000300.SH"] * len(open_days),
                    "trade_date": open_days,
                    "close": [2400.0] * len(open_days),
                }
            ),
        )
    return fx


def _read(fx, *, cutoff: datetime = _CUTOFF, ids: tuple[int, ...] = (1, 2)):
    return PublishedValuation(
        fx.lake_market,
        start=date(2014, 10, 13),
        end=date(2014, 10, 17),
        instrument_ids=ids,
        knowledge_cutoff=cutoff,
        publication_cutoff=cutoff,
    )


@pytest.mark.integration
@pytest.mark.pit
def test_mixed_lake_valuation_keeps_marks_and_hides_future_bad_bars(
    tmp_path: Path,
) -> None:
    fx = _seed_valuation_lake(tmp_path, future_bad_bar=True)
    prices = _read(fx)
    stock_bars = [
        b for b in prices.bars[1] if b.occurred_at.date() >= date(2014, 10, 13)
    ]
    etf_bars = [b for b in prices.bars[2] if b.occurred_at.date() >= date(2014, 10, 13)]
    assert stock_bars[0].close == 9.0
    assert stock_bars[0].suspended is True
    assert stock_bars[0].valuation_date == date(2014, 10, 10)
    assert etf_bars[0].close == 2.0
    assert {bar.source_snapshot_id for bar in prices.bars[1]} == {
        fx.lake_market.version_id("eq_bars_daily")
    }
    assert prices.trading_days == {date(2014, 10, day) for day in range(13, 18)}
    # Future bad NaN bar on 2014-10-21 must never leak past the 2014-10-20 QueryClock.
    assert all(bar.valuation_date <= date(2014, 10, 17) for bar in prices.bars[1])


@pytest.mark.integration
@pytest.mark.parametrize("defect", ["calendar", "missing_identity", "bad_cutoff"])
def test_published_valuation_refuses_ambiguous_or_incomplete_inputs(
    tmp_path: Path, defect: str
) -> None:
    fx = _seed_valuation_lake(tmp_path, calendar_gap=defect == "calendar")
    if defect == "bad_cutoff":
        with pytest.raises(AppQueryError):
            PublishedValuation(
                fx.lake_market,
                start=date(2014, 10, 13),
                end=date(2014, 10, 17),
                instrument_ids=(1, 2),
                knowledge_cutoff=datetime(2014, 10, 18, tzinfo=UTC),
                publication_cutoff=_CUTOFF,
            )
    else:
        ids = (1, 99) if defect == "missing_identity" else (1, 2)
        with pytest.raises(AppQueryError):
            _read(fx, ids=ids)


@pytest.mark.integration
@pytest.mark.parametrize("outside_holding", ["none", "cleared", "future"])
def test_manual_history_preserves_paid_cash_with_suspension_marks(
    tmp_path: Path, outside_holding: str
) -> None:
    fx = _seed_valuation_lake(tmp_path)
    versions = (
        fx.lake_market.version_id("eq_bars_daily"),
        fx.lake_market.version_id("etf_bars_nav_daily"),
    )
    recorded = datetime(2014, 10, 19, tzinfo=UTC)
    client = SQLiteClient(SQLitePool(str(tmp_path / "ledger.sqlite")))
    journal = SqliteAccountEventJournal(client)
    account = AccountDefinition(
        account_id="mixed",
        kind=AccountKind.MANUAL,
        name="mixed",
        opened_at=datetime(2014, 10, 9, tzinfo=UTC),
    )
    journal.create_account(account)
    specs: list[tuple[str, AccountEventType, str, int | None, str, str, str]] = [
        ("opening", AccountEventType.OPENING_CASH, "2014-10-09", None, "0", "0", "110"),
    ]
    if outside_holding == "cleared":
        specs.extend(
            [
                ("past-buy", AccountEventType.BUY, "2014-10-09", 99, "1", "5", "0"),
                ("past-sell", AccountEventType.SELL, "2014-10-10", 99, "1", "5", "0"),
            ]
        )
    specs.extend(
        [
            ("stock", AccountEventType.BUY, "2014-10-10", 1, "10", "10", "0"),
            ("etf", AccountEventType.BUY, "2014-10-10", 2, "5", "2", "0"),
            ("paid", AccountEventType.DIVIDEND, "2014-10-14", 1, "0", "0", "10"),
        ]
    )
    if outside_holding == "future":
        specs.append(
            ("future-buy", AccountEventType.BUY, "2014-10-17", 99, "1", "5", "0")
        )
    for event_id, kind, day, iid, quantity, price, cash in specs:
        journal.append(
            create_account_event(
                account=account,
                draft=AccountEventDraft(
                    event_id=event_id,
                    event_type=kind,
                    trade_date=day,
                    settlement_date=day,
                    recorded_at=recorded,
                    idempotency_key=event_id,
                    actor="user:fixture",
                    source=AccountEventSource.MANUAL_ENTRY,
                    instrument_id=None if iid is None else InstrumentId(iid),
                    quantity=Decimal(quantity),
                    price=Decimal(price),
                    gross_amount=Decimal(cash),
                ),
            )
        )
    try:
        events = journal.list_events(account.account_id)
        query = GetManualHistoryQuery(journal=journal, lake_market=fx.lake_market)
        request = AccountHistoryRequest(
            account_id=account.account_id,
            start_date="2014-10-13",
            end_date="2014-10-14",
            knowledge_cutoff=_CUTOFF,
            publication_cutoff=_CUTOFF,
            data_version_ids=versions,
            ledger_event_count=len(events),
            ledger_hash=ledger_hash(events),
        )
        result = query.history(request)
        assert [point.total_value for point in result.points] == [
            Decimal("100"),
            Decimal("110"),
        ]
        assert [point.cash for point in result.points] == [Decimal("0"), Decimal("10")]
        assert all(point.stale and point.external_flow == 0 for point in result.points)
        assert result.data_version_ids == versions
        assert query.history(request) == result
        journal.append(
            create_account_event(
                account=account,
                draft=AccountEventDraft(
                    event_id="late-backfill",
                    event_type=AccountEventType.DEPOSIT,
                    trade_date="2014-10-13",
                    settlement_date="2014-10-13",
                    recorded_at=_CUTOFF + timedelta(days=1),
                    idempotency_key="late-backfill",
                    actor="user:fixture",
                    source=AccountEventSource.MANUAL_ENTRY,
                    gross_amount=Decimal("1000"),
                ),
            )
        )
        assert query.history(request) == result
        latest = journal.list_events(account.account_id)
        with pytest.raises(AppQueryError, match="recorded after"):
            query.history(
                replace(
                    request,
                    ledger_event_count=len(latest),
                    ledger_hash=ledger_hash(latest),
                )
            )
    finally:
        journal.close()
        client.close()


@pytest.mark.integration
def test_revalued_saved_target_and_history_comparison_on_lake_v2(
    tmp_path: Path,
) -> None:
    fx = _seed_valuation_lake(tmp_path, include_index=True)
    version = fx.lake_market.version_id("eq_bars_daily")
    payload = {
        "strategy_id": "model",
        "strategy_version": "1",
        "signal_date": "2014-10-13",
        "data_version_id": version,
        "dataset_snapshot_ids": {"eq_bars_daily": version},
        "factor_ids": [],
        "factor_values": {},
        "intents": [],
        "risk_flags": [],
        "selection_reasons": {"1": {"target_weight": 1.0}},
    }
    pool = SQLitePool(str(tmp_path / "targets.sqlite"))
    writer = SQLiteStrategyArtifactWriter(pool)
    writer.init_schema()
    client = SQLiteClient(SQLitePool(str(tmp_path / "ledger.sqlite")))
    journal = SqliteAccountEventJournal(client)
    try:
        writer.save(
            StrategyArtifactRecord(
                artifact_id="saved-target",
                strategy_id="model",
                run_id="eod-2014-10-13-model-1",
                artifact_type=ArtifactKind.SIGNAL_PACKAGE,
                file_path="saved-target.json",
                metadata={
                    **payload,
                    "schema_version": "1.0",
                    "business_payload": payload,
                    "checksum": compute_signal_package_checksum(payload),
                    "batch_key": "eod-2014-10-13-model-1",
                    "no_rebalance": True,
                    "outcome": "no_rebalance",
                },
                status="active",
                created_at="2014-10-19T00:00:00+00:00",
            )
        )
        model_query = GetModelHistoryQuery(
            artifact_reader=SQLiteStrategyArtifactReader(pool),
            lake_market=fx.lake_market,
        )
        request = ModelHistoryRequest(
            strategy_id="model",
            start_date="2014-10-13",
            end_date="2014-10-14",
            knowledge_cutoff=_CUTOFF,
            publication_cutoff=_CUTOFF,
            initial_capital=Decimal("100"),
            data_version_ids=(version,),
            artifact_ids=("saved-target",),
        )
        result = model_query.history(request)
        assert result.data_version_ids == (version,)
        assert all(point.total_value == Decimal("100") for point in result.points)

        account = AccountDefinition(
            account_id="manual",
            kind=AccountKind.MANUAL,
            name="manual",
            opened_at=_CUTOFF - timedelta(days=12),
        )
        journal.create_account(account)
        journal.append(
            create_account_event(
                account=account,
                draft=AccountEventDraft(
                    event_id="cash",
                    event_type=AccountEventType.OPENING_CASH,
                    trade_date="2014-10-10",
                    settlement_date="2014-10-10",
                    recorded_at=_CUTOFF - timedelta(days=1),
                    idempotency_key="cash",
                    actor="user:fixture",
                    source=AccountEventSource.MANUAL_ENTRY,
                    gross_amount=Decimal("100"),
                ),
            )
        )
        comparison = GetHistoryComparisonQuery(
            manual_query=GetManualHistoryQuery(
                journal=journal, lake_market=fx.lake_market
            ),
            paper_query=GetPaperHistoryQuery(
                journal=journal,
                session_store=InMemoryPaperSessionStore(),
                lake_market=fx.lake_market,
            ),
            model_query=model_query,
            journal=journal,
            lake_market=fx.lake_market,
        )
        comparison_request = HistoryComparisonRequest(
            strategy_id="model",
            manual_account_id="manual",
            start_date=request.start_date,
            end_date=request.end_date,
            model_initial_capital=request.initial_capital,
            knowledge_cutoff=_CUTOFF,
            publication_cutoff=_CUTOFF,
            data_version_ids=(version,),
            model_artifact_ids=request.artifact_ids,
            benchmark_symbol="3",
            benchmark_type="price",
        )
        assert comparison.history(comparison_request).status == "comparable"
    finally:
        journal.close()
        client.close()
        pool.close()
