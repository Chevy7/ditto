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


def _publish(
    service,
    asset,
    iid,
    *,
    future=False,
    calendar_gap=False,
    limitations=("historical reconstruction",),
):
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
            limitations=limitations,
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


@pytest.mark.parametrize("outside_holding", ["none", "cleared", "future"])
def test_manual_history_preserves_paid_cash_with_prepared_suspension_marks(
    tmp_path, outside_holding
):
    from dataclasses import replace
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
        # The old exact revision remains replayable, but a revision containing
        # a late-recorded correction must not be admitted at the earlier cutoff.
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
        service.revoke(versions[0], "corrected distribution")
        with pytest.raises(AppQueryError, match="revoked"):
            query.history(request)
    finally:
        journal.close()
        client.close()


@pytest.mark.parametrize("revoke_phase", ["before_model", "during_benchmark"])
def test_revalued_saved_target_keeps_origin_limits_and_revocation(
    tmp_path, monkeypatch, revoke_phase
):
    from decimal import Decimal

    from ditto_application.queries.model_history import (
        GetModelHistoryQuery,
        ModelHistoryRequest,
    )
    from ditto_application.signal_package_contract import (
        compute_signal_package_checksum,
    )
    from ditto_platform.foundation import SQLitePool
    from ditto_strategy.models import ArtifactKind, StrategyArtifactRecord
    from ditto_strategy.storage.sqlite.strategy_artifact_store import (
        SQLiteStrategyArtifactReader,
        SQLiteStrategyArtifactWriter,
    )

    service = CanonicalDataService(tmp_path / "canonical")
    origin = _publish(service, "stock", 1)
    valuation = _publish(service, "stock", 1, limitations=())
    bound = service.bind(valuation)
    datasets = {
        name: CanonicalDataset(
            service.read(bound, name),
            definition.date_column,
            definition.key_columns,
            definition.time_semantics,
        )
        for name, definition in bound.manifest.datasets.items()
    }
    datasets["index_daily"] = CanonicalDataset(
        service.read(bound, "stock_execution").with_columns(
            pl.lit(2, dtype=pl.Int64).alias("instrument_id")
        ),
        "trade_date",
        ("instrument_id", "trade_date"),
    )
    valuation = service.publish(
        datasets,
        bound.manifest.inputs.model_copy(
            update={
                "context": {
                    **bound.manifest.inputs.context,
                    "benchmark_ids": {"index": 2},
                }
            }
        ),
    )
    payload = {
        "strategy_id": "model",
        "strategy_version": "1",
        "signal_date": "2014-10-13",
        "data_version_id": origin,
        "dataset_snapshot_ids": {"stock_daily": f"canonical:{origin}"},
        "factor_ids": [],
        "factor_values": {},
        "intents": [],
        "risk_flags": [],
        "selection_reasons": {"1": {"target_weight": 1.0}},
    }
    pool = SQLitePool(str(tmp_path / "targets.sqlite"))
    writer = SQLiteStrategyArtifactWriter(pool)
    writer.init_schema()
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
        query = GetModelHistoryQuery(
            artifact_reader=SQLiteStrategyArtifactReader(pool), canonical=service
        )
        request = ModelHistoryRequest(
            strategy_id="model",
            start_date="2014-10-13",
            end_date="2014-10-14",
            knowledge_cutoff=_CUTOFF,
            publication_cutoff=_CUTOFF,
            initial_capital=Decimal("100"),
            data_version_ids=(valuation,),
            artifact_ids=("saved-target",),
        )
        result = query.history(request)
        assert result.data_version_ids == (valuation,)
        assert result.data_limitations == ("historical reconstruction",)
        assert all(point.total_value == Decimal("100") for point in result.points)
        if revoke_phase == "before_model":
            service.revoke(origin, "incorrect target-generation inputs")
            with pytest.raises(AppQueryError, match="revoked"):
                query.history(request)
        else:
            _assert_comparison_rechecks_origin(
                service, query, request, origin, tmp_path, monkeypatch
            )
    finally:
        pool.close()


def _assert_comparison_rechecks_origin(
    service, query, request, origin, tmp_path, monkeypatch
):
    from decimal import Decimal

    from ditto_application.queries.history_comparison import (
        GetHistoryComparisonQuery,
        HistoryComparisonRequest,
    )
    from ditto_application.queries.portfolio_history import (
        GetManualHistoryQuery,
        GetPaperHistoryQuery,
    )
    from ditto_execution.paper.session import InMemoryPaperSessionStore
    from ditto_execution.storage.sqlite.account_journal import SqliteAccountEventJournal
    from ditto_platform.foundation import SQLiteClient, SQLitePool
    from ditto_portfolio.account_ledger import (
        AccountDefinition,
        AccountEventDraft,
        AccountEventSource,
        AccountEventType,
        AccountKind,
        create_account_event,
    )

    valuation = request.data_version_ids[0]
    client = SQLiteClient(SQLitePool(str(tmp_path / "ledger.sqlite")))
    journal = SqliteAccountEventJournal(client)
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
        manual_query=GetManualHistoryQuery(journal=journal, canonical=service),
        paper_query=GetPaperHistoryQuery(
            journal=journal,
            session_store=InMemoryPaperSessionStore(),
            canonical=service,
        ),
        model_query=query,
        journal=journal,
        canonical=service,
    )
    comparison_request = HistoryComparisonRequest(
        strategy_id="model",
        manual_account_id="manual",
        start_date=request.start_date,
        end_date=request.end_date,
        model_initial_capital=request.initial_capital,
        knowledge_cutoff=_CUTOFF,
        publication_cutoff=_CUTOFF,
        data_version_ids=(valuation,),
        model_artifact_ids=request.artifact_ids,
        benchmark_symbol="2",
        benchmark_type="price",
    )
    try:
        assert comparison.history(comparison_request).status == "comparable"
        read = service.read

        def revoke_at_benchmark(publication, dataset, *args):
            if dataset == "index_daily":
                service.revoke(origin, "revoked during benchmark load")
            return read(publication, dataset, *args)

        monkeypatch.setattr(service, "read", revoke_at_benchmark)
        with pytest.raises(AppQueryError, match="revoked"):
            comparison.history(comparison_request)
    finally:
        journal.close()
        client.close()
