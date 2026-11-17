"""Actual prepared Parquet prices bind mixed-account retrospective valuation."""

from datetime import UTC, date, datetime, timedelta

import polars as pl
import pytest
from ditto_application.exceptions import AppQueryError
from ditto_application.queries.published_valuation import PublishedValuation
from ditto_data.services.canonical_data import (
    CanonicalDataService,
    CanonicalDataset,
    PublicationInputs,
)

_CUTOFF = datetime(2014, 10, 20, tzinfo=UTC)


def _publish(service, asset, iid, *, future=False, calendar_gap=False):
    dates = pl.DataFrame(
        {"trade_date": pl.date_range(date(2014, 10, 9), date(2014, 10, 17), eager=True)}
    ).with_columns((pl.col("trade_date").dt.weekday() <= 5).alias("is_open"))
    bars = (
        dates.filter(pl.col("is_open"))
        .select("trade_date")
        .with_columns(
            pl.lit(iid).cast(pl.Int64).alias("instrument_id"),
            (pl.col("trade_date") + timedelta(days=1)).alias("knowledge_date"),
            pl.lit(9.0 if asset == "stock" else 2.0).alias("close"),
            pl.lit(f"{asset}:source").alias("source_snapshot_id"),
            pl.col("trade_date")
            .is_between(date(2014, 10, 13), date(2014, 10, 14))
            .alias("is_suspended"),
            pl.when(
                pl.col("trade_date").is_between(date(2014, 10, 13), date(2014, 10, 14))
            )
            .then(pl.lit(date(2014, 10, 10)))
            .otherwise(pl.col("trade_date"))
            .alias("valuation_date"),
        )
    )
    if future:
        bars = bars.with_columns(
            pl.when(pl.col("trade_date") == date(2014, 10, 17))
            .then(pl.lit(date(2014, 10, 21)))
            .otherwise(pl.col("knowledge_date"))
            .alias("knowledge_date"),
            pl.when(pl.col("trade_date") == date(2014, 10, 17))
            .then(float("nan"))
            .otherwise(pl.col("close"))
            .alias("close"),
        )
    if calendar_gap:
        dates = dates.filter(pl.col("trade_date") != date(2014, 10, 14))
    return service.publish(
        {
            f"{asset}_execution": CanonicalDataset(
                bars, "trade_date", ("instrument_id", "trade_date"), "execution"
            ),
            "calendar": CanonicalDataset(
                dates.with_columns(
                    pl.lit(f"{asset}:source").alias("source_snapshot_id")
                ),
                "trade_date",
                ("trade_date",),
                "calendar",
            ),
        },
        PublicationInputs(
            scope_key=asset,
            source_observations=(f"{asset}:source",),
            source_cutoff=datetime(2014, 10, 19, tzinfo=UTC),
            mapping_hash="1" * 64,
            rules_hash="2" * 64,
            code_hash="3" * 64,
            environment_hash="4" * 64,
            limitations=("historical reconstruction",),
            context={
                "asset_class": asset,
                "execution_start": "2014-10-09",
                "end": "2014-10-17",
                "roster": [{"instrument_id": iid, "delist_date": None}],
                "benchmark_ids": {},
            },
        ),
    )


def _read(service, versions, *, cutoff=_CUTOFF, ids=(1, 2)):
    return PublishedValuation(
        service,
        versions,
        start=date(2014, 10, 13),
        end=date(2014, 10, 17),
        instrument_ids=ids,
        knowledge_cutoff=cutoff,
        publication_cutoff=cutoff,
    )


def test_exact_mixed_publications_keep_prepared_marks_and_visible_dates(tmp_path):
    service = CanonicalDataService(tmp_path)
    stock = _publish(service, "stock", 1, future=True)
    etf = _publish(service, "etf", 2)
    prices = _read(CanonicalDataService(tmp_path), (stock, etf))
    assert prices.bars[1][0].close == 9.0
    assert prices.bars[1][0].valuation_date == date(2014, 10, 10)
    assert prices.bars[1][0].publication_at.date() == date(2014, 10, 14)
    assert prices.bars[2][0].close == 2.0
    assert {bar.source_snapshot_id for bar in prices.bars[1]} == {f"canonical:{stock}"}
    assert prices.trading_days == {date(2014, 10, day) for day in range(13, 18)}
    assert (
        len(prices.bars[1]) == 4
    )  # Future invalid source value cannot affect this cutoff.
    assert len(prices.bars[2]) == 5
    assert prices.limitations == ("historical reconstruction",)
    service.revoke(stock, "source correction")
    with pytest.raises(ValueError, match="revoked"):
        prices.assert_usable()
    with pytest.raises(AppQueryError, match="revoked"):
        _read(service, (stock, etf))


@pytest.mark.parametrize(
    "defect", ["future", "calendar", "missing_identity", "same_asset"]
)
def test_published_valuation_refuses_ambiguous_or_incomplete_inputs(tmp_path, defect):
    service = CanonicalDataService(tmp_path)
    first = _publish(service, "stock", 1, calendar_gap=defect == "calendar")
    second = _publish(service, "stock" if defect == "same_asset" else "etf", 2)
    with pytest.raises(AppQueryError):
        _read(
            service,
            (first, second),
            cutoff=datetime(2014, 10, 18, tzinfo=UTC)
            if defect == "future"
            else _CUTOFF,
            ids=(1, 99) if defect == "missing_identity" else (1, 2),
        )


def test_manual_history_preserves_paid_cash_with_prepared_suspension_marks(tmp_path):
    from decimal import Decimal

    from ditto_application.queries.portfolio_history import (
        AccountHistoryRequest,
        GetManualHistoryQuery,
    )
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

    service = CanonicalDataService(tmp_path / "canonical")
    versions = (_publish(service, "stock", 1), _publish(service, "etf", 2))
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
    for event_id, kind, day, iid, quantity, price, cash in (
        ("opening", AccountEventType.OPENING_CASH, "2014-10-10", None, "0", "0", "110"),
        ("stock", AccountEventType.BUY, "2014-10-10", 1, "10", "10", "0"),
        ("etf", AccountEventType.BUY, "2014-10-10", 2, "5", "2", "0"),
        ("paid", AccountEventType.DIVIDEND, "2014-10-14", 1, "0", "0", "10"),
    ):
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
        query = GetManualHistoryQuery(journal=journal, canonical=service)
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
        assert journal.list_events(account.account_id) == events
        service.revoke(versions[0], "corrected distribution")
        with pytest.raises(AppQueryError, match="revoked"):
            query.history(request)
    finally:
        journal.close()
        client.close()
