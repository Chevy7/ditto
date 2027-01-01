"""PAP-06 formal paper API workflow and OpenAPI contracts."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Coroutine
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Literal, cast
from unittest.mock import Mock, patch

import pytest
from ditto_application.commands.paper_account import CreatePaperAccountHandler
from ditto_application.commands.paper_session import PaperSessionCommandHandler
from ditto_application.exceptions import (
    AppConflictError,
    AppErrorCategory,
    AppQueryError,
)
from ditto_application.processes.execution.operate_paper_session import (
    OperatePaperSession,
)
from ditto_application.processes.execution.reconcile_paper_account import (
    ReconcilePaperAccount,
)
from ditto_application.queries.account_ledger import AccountLedgerQuery
from ditto_application.queries.paper_session import GetPaperSessionQuery
from ditto_application.queries.portfolio_history import GetPaperHistoryQuery
from ditto_application.queries.published_valuation import (
    InstrumentValuationMark,
    ValuationResolution,
)
from ditto_application.queries.strategy_signal_suggestions import (
    StrategySignalSuggestion,
    StrategySignalSuggestions,
    SuggestionReason,
)
from ditto_apps.api.routes.paper import (
    create_paper_account,
    create_paper_session,
    get_paper_account_history,
    get_paper_account_ledger,
    get_paper_session,
    get_paper_session_signal_suggestions,
    operate_paper_order,
    pause_paper_session,
    reconcile_paper_session,
    recover_paper_session,
)
from ditto_apps.api.routes.paper import (
    router as paper_router,
)
from ditto_apps.models.paper import (
    CreatePaperAccountRequest,
    CreatePaperSessionRequest,
    OperatePaperOrderRequest,
    PaperFillAssumptionRequest,
    PaperHistoryQueryParams,
    PaperInstrumentRulesRequest,
    PaperMarketSnapshotRequest,
    PausePaperSessionRequest,
)
from ditto_data.lake.query_service import LakeQueryService
from ditto_execution.paper.sqlite_store import SqlitePaperSessionStore
from ditto_execution.storage.sqlite.account_journal import SqliteAccountEventJournal
from ditto_kernel.query_clock import QueryClock
from ditto_portfolio.account_ledger import (
    AccountEventDraft,
    AccountEventSource,
    AccountEventType,
    FlowPosition,
    create_account_event,
    ledger_hash,
)
from fastapi import FastAPI
from packages.application.tests.fixtures.valuation_reader_fixture import (
    valuation_service,
)
from pydantic import ValidationError

NOW = datetime(2026, 8, 31, 7, 0, tzinfo=UTC)


async def _inline(function: Callable[..., object], /, *args, **kwargs):
    return function(*args, **kwargs)


def _original[T](
    function: Callable[..., Awaitable[T]],
) -> Callable[..., Coroutine[Any, Any, T]]:
    return cast(
        Callable[..., Coroutine[Any, Any, T]],
        function.__dict__["__dishka_orig_func__"],
    )


def _operate_body() -> OperatePaperOrderRequest:
    return OperatePaperOrderRequest(
        order_id="paper-order-1",
        instrument_id=600519,
        side="buy",
        order_type="market",
        quantity=100,
        trade_date=date(2026, 8, 31),
        settlement_date=date(2026, 9, 1),
        decision_at=NOW,
        execution_at=NOW,
        market=PaperMarketSnapshotRequest(
            dataset_id="a-share-daily-bars",
            source="tushare",
            source_snapshot_id="snapshot-1",
            observed_at=NOW,
            as_of_date=date(2026, 8, 31),
            phase="PRE_OPEN",
            open=9.8,
            high=10.2,
            low=9.7,
            close=10.0,
            prev_close=9.9,
            volume=1_000_000,
            amount=10_000_000,
            limit_up=10.89,
            limit_down=8.91,
        ),
        rules=PaperInstrumentRulesRequest(
            asset_class="stock",
            exchange="XSHG",
            tick_size=0.01,
            lot_size=100,
            board_segment="main",
            settlement_cycle=1,
            commission_rate=0.0003,
            min_commission=5,
            stamp_duty_rate=0.0005,
            transfer_fee_rate=0.00001,
        ),
        assumption=PaperFillAssumptionRequest(
            assumption_id="paper-default-v1",
            version=1,
            reference_price_field="close",
            slippage_bps=1,
        ),
    )


def test_paper_request_models_accept_standard_json_wire_values() -> None:
    """FastAPI validates decoded JSON, so ISO dates and decimal strings must work."""
    account = CreatePaperAccountRequest(
        account_id="paper-account-1",
        name="Main Paper",
        opened_at=NOW,
        trade_date=date(2026, 8, 31),
        initial_cash=Decimal("100000"),
    )
    session = CreatePaperSessionRequest(
        session_id="paper-session-1",
        account_id="paper-account-1",
        strategy_id="strategy-1",
        trade_date=date(2026, 8, 31),
    )
    execution = _operate_body()

    assert (
        CreatePaperAccountRequest.model_validate(account.model_dump(mode="json"))
        == account
    )
    assert (
        CreatePaperSessionRequest.model_validate(session.model_dump(mode="json"))
        == session
    )
    assert (
        OperatePaperOrderRequest.model_validate(execution.model_dump(mode="json"))
        == execution
    )


@pytest.mark.parametrize("prefix", ["strategy:", "etf-allocation:"])
def test_paper_session_body_rejects_governed_prefix_forgery(prefix: str) -> None:
    """受管会话身份只能由交接端点铸造：自由文本不得伪造保留前缀（票 775 对抗轴）。"""
    with pytest.raises(ValidationError, match="保留前缀"):
        CreatePaperSessionRequest(
            session_id="manual-1",
            account_id="paper-a",
            strategy_id=f"{prefix}momentum:v1",
            trade_date=date(2026, 9, 2),
        )


@pytest.mark.parametrize(
    ("kind", "maximum", "minimum", "order_types", "reason"),
    [
        ("market", None, 1, ["market", "limit"], None),
        ("market", 50, 1, ["market", "limit"], "order_quantity_exceeds_dated_maximum"),
        ("limit", 50, 1, ["market", "limit"], "order_quantity_exceeds_dated_maximum"),
        ("market", None, 1, ["limit"], "unsupported_order_type"),
        (
            "market",
            None,
            200,
            ["market", "limit"],
            "order_quantity_below_dated_minimum",
        ),
    ],
)
def test_paper_routes_complete_local_workflow(
    tmp_path: Path,
    kind: Literal["market", "limit"],
    maximum: int | None,
    minimum: int,
    order_types: list[Literal["market", "limit"]],
    reason: str | None,
) -> None:
    database = str(tmp_path / "paper-api.sqlite")
    journal = SqliteAccountEventJournal(database)
    store = SqlitePaperSessionStore(database)
    reconciler = ReconcilePaperAccount(store=store, account_journal=journal)
    session_handler = PaperSessionCommandHandler(
        store=store,
        account_journal=journal,
        clock=lambda: NOW,
        reconciler=reconciler,
    )
    account_handler = CreatePaperAccountHandler(journal=journal, clock=lambda: NOW)
    operator = OperatePaperSession(store=store, account_journal=journal)
    query = GetPaperSessionQuery(store=store)
    wire = _operate_body().model_dump(mode="json")
    wire.update(order_type=kind, price=10.0 if kind == "limit" else None)
    wire["rules"].update(
        min_order_quantity=minimum,
        max_market_order_quantity=maximum,
        max_limit_order_quantity=maximum,
        order_types_supported=order_types,
    )
    body = OperatePaperOrderRequest.model_validate(wire)

    with patch("ditto_apps.api.routes.paper.asyncio.to_thread", side_effect=_inline):
        account = asyncio.run(
            _original(create_paper_account)(
                body=CreatePaperAccountRequest(
                    account_id="paper-account-1",
                    name="Main Paper",
                    opened_at=NOW,
                    trade_date=date(2026, 8, 31),
                    initial_cash=Decimal("100000"),
                ),
                handler=account_handler,
                idempotency_key="paper-account-create-1",
            )
        )
        session = asyncio.run(
            _original(create_paper_session)(
                body=CreatePaperSessionRequest(
                    session_id="paper-session-1",
                    account_id="paper-account-1",
                    strategy_id="strategy-1",
                    trade_date=date(2026, 8, 31),
                    start_immediately=True,
                ),
                handler=session_handler,
                idempotency_key="paper-session-create-1",
            )
        )
        execution = asyncio.run(
            _original(operate_paper_order)(
                session_id="paper-session-1",
                body=body,
                process=operator,
                idempotency_key="operate-1",
            )
        )
        replay = asyncio.run(
            _original(operate_paper_order)(
                session_id="paper-session-1",
                body=body,
                process=operator,
                idempotency_key="operate-1",
            )
        )
        assert replay.data.status == "replayed"
        changed = body.model_dump(mode="json")
        changed["rules"]["max_market_order_quantity"] = 1000
        with pytest.raises(
            AppConflictError, match="idempotency payload conflict"
        ) as conflict_exc:
            asyncio.run(
                _original(operate_paper_order)(
                    session_id="paper-session-1",
                    body=OperatePaperOrderRequest.model_validate(changed),
                    process=operator,
                    idempotency_key="operate-1",
                )
            )
        assert conflict_exc.value.category is AppErrorCategory.CONFLICT
        ledger = asyncio.run(
            _original(get_paper_account_ledger)(
                account_id="paper-account-1",
                as_of_date=date(2026, 8, 31),
                query=AccountLedgerQuery(journal=journal),
            )
        )
        if reason is None:
            lake = Mock(spec=LakeQueryService)
            lake.latest_generation_id.return_value = 1
            lake.reference_store = Mock()
            resolution = ValuationResolution(
                target_date=date(2026, 8, 31),
                effective_quote_date=date(2026, 8, 31),
                day_status="open_day",
                marks={
                    600519: InstrumentValuationMark(
                        instrument_id=600519,
                        valuation_status="exact_close",
                        valued_price=Decimal("12.34"),
                        quote_date=date(2026, 8, 31),
                    )
                },
            )
            with (
                patch(
                    "ditto_application.queries.account_ledger.resolve_calendar_valuation_date",
                    return_value=date(2026, 8, 31),
                ),
                patch(
                    "ditto_application.queries.account_ledger.resolve_instrument_valuations",
                    return_value=resolution,
                ) as close,
            ):
                marked = asyncio.run(
                    _original(get_paper_account_ledger)(
                        account_id="paper-account-1",
                        as_of_date=date(2026, 8, 31),
                        mark_to_market=True,
                        query=AccountLedgerQuery(journal=journal, lake_query=lake),
                    )
                )
            close.assert_called_once_with(
                lake,
                lake.reference_store,
                clock=QueryClock.post_close(date(2026, 8, 31)),
                target_date=date(2026, 8, 31),
                instrument_ids=[600519],
                include_reference=True,
            )
            assert not ledger.data.snapshot.valuation_complete
            assert marked.data.snapshot.valuation_complete
            assert (
                marked.data.snapshot.total_value
                == ledger.data.snapshot.cash.total + Decimal("1234")
            )
            assert marked.data.snapshot.ledger_hash == ledger.data.snapshot.ledger_hash
        read = asyncio.run(
            _original(get_paper_session)(
                session_id="paper-session-1",
                query=query,
            )
        )
        reconciliation = asyncio.run(
            _original(reconcile_paper_session)(
                session_id="paper-session-1",
                handler=session_handler,
                idempotency_key="eod-1",
            )
        )
        paused = asyncio.run(
            _original(pause_paper_session)(
                session_id="paper-session-1",
                body=PausePaperSessionRequest(
                    reason="EOD complete",
                ),
                handler=session_handler,
                idempotency_key="pause-1",
            )
        )
        recovered = asyncio.run(
            _original(recover_paper_session)(
                session_id="paper-session-1",
                process=operator,
                idempotency_key="recover-1",
            )
        )

    assert account.data.account_kind == "paper"
    assert account.data.opening_event_id is not None
    assert session.data.session.status == "running"
    assert execution.data.status == "created"
    assert execution.data.reason == reason
    # 回执逐单回显行情快照来源（票 local-005）：读侧血统标注以此为准。
    assert execution.data.market_source == "tushare"
    assert replay.data.market_source == "tushare"
    assert read.data.executions[0].market_source == "tushare"
    assert (execution.data.fill is not None) == (reason is None)
    assert (execution.data.ledger_event_id is not None) == (reason is None)
    assert ledger.data.account.account_kind == "paper"
    assert len(ledger.data.events) == (2 if reason is None else 1)
    assert len(read.data.executions) == 1
    assert reconciliation.data.balanced is True
    assert reconciliation.data.fill_count == (1 if reason is None else 0)
    assert reconciliation.data.ledger_fill_count == (1 if reason is None else 0)
    assert paused.data.session.status == "paused"
    assert recovered.data.recovered_execution_count == 1
    store.close()
    journal.close()


def test_paper_ledger_route_binds_reads_to_the_recorded_cutoff(tmp_path: Path) -> None:
    database = str(tmp_path / "paper-ledger-cutoff.sqlite")
    journal = SqliteAccountEventJournal(database)
    account_handler = CreatePaperAccountHandler(journal=journal, clock=lambda: NOW)

    with patch(
        "ditto_apps.api.routes.paper.asyncio.to_thread",
        side_effect=_inline,
    ):
        asyncio.run(
            _original(create_paper_account)(
                body=CreatePaperAccountRequest(
                    account_id="paper-account-1",
                    name="Main Paper",
                    opened_at=NOW,
                    trade_date=date(2026, 8, 31),
                    initial_cash=Decimal("100000"),
                ),
                handler=account_handler,
                idempotency_key="paper-account-create-1",
            )
        )
        bound = asyncio.run(
            _original(get_paper_account_ledger)(
                account_id="paper-account-1",
                as_of_date=date(2026, 8, 31),
                query=AccountLedgerQuery(journal=journal),
                recorded_through=NOW,
            )
        )
        with pytest.raises(
            AppQueryError, match="hides events recorded after the cutoff"
        ) as cutoff_exc:
            asyncio.run(
                _original(get_paper_account_ledger)(
                    account_id="paper-account-1",
                    as_of_date=date(2026, 8, 31),
                    query=AccountLedgerQuery(journal=journal),
                    recorded_through=NOW - timedelta(minutes=1),
                )
            )
        assert cutoff_exc.value.category is AppErrorCategory.VALIDATION

    assert bound.data.snapshot.cash.total == Decimal("100000")
    journal.close()


def _paper_openapi_schema() -> dict[str, Any]:
    app = FastAPI()
    app.include_router(paper_router, prefix="/api/v1")
    return app.openapi()


def test_paper_openapi_surface_has_stable_operation_ids() -> None:
    schema = _paper_openapi_schema()
    expected = {
        "/api/v1/portfolio/paper/accounts": "portfolio_list_paper_accounts",
        "/api/v1/portfolio/paper/accounts/{account_id}/ledger": (
            "portfolio_get_paper_account_ledger"
        ),
        "/api/v1/portfolio/paper/accounts/{account_id}/history": (
            "portfolio_get_paper_account_history"
        ),
        "/api/v1/portfolio/paper/accounts/{account_id}/sessions": (
            "portfolio_list_paper_account_sessions"
        ),
        "/api/v1/portfolio/paper/sessions": "portfolio_create_paper_session",
        "/api/v1/portfolio/paper/sessions/{session_id}": (
            "portfolio_get_paper_session"
        ),
        "/api/v1/portfolio/paper/sessions/{session_id}/orders": (
            "portfolio_operate_paper_order"
        ),
        "/api/v1/portfolio/paper/sessions/{session_id}/pause": (
            "portfolio_pause_paper_session"
        ),
        "/api/v1/portfolio/paper/sessions/{session_id}/reconcile": (
            "portfolio_reconcile_paper_session"
        ),
        "/api/v1/portfolio/paper/sessions/{session_id}/recover": (
            "portfolio_recover_paper_session"
        ),
        "/api/v1/portfolio/paper/sessions/{session_id}/signal-suggestions": (
            "portfolio_get_paper_session_signal_suggestions"
        ),
    }
    for path, operation_id in expected.items():
        operations = schema["paths"][path]
        assert operation_id in {
            operation["operationId"] for operation in operations.values()
        }


def _history_snapshot() -> SimpleNamespace:
    return SimpleNamespace(snapshot_id="lake:eq_bars_daily:gen-1")


def _deposit(journal: SqliteAccountEventJournal, account_id: str) -> None:
    account = journal.get_account(account_id)
    if account is None:
        raise AssertionError("paper fixture account is missing")
    journal.append(
        create_account_event(
            account=account,
            draft=AccountEventDraft(
                event_type=AccountEventType.DEPOSIT,
                event_id="paper-history-deposit",
                trade_date="2026-09-01",
                settlement_date="2026-09-01",
                recorded_at=NOW,
                idempotency_key="paper-history-deposit",
                actor="paper-engine:account-topup",
                source=AccountEventSource.PAPER_ENGINE,
                gross_amount=Decimal("100"),
                flow_position=FlowPosition.START_OF_DAY,
            ),
        )
    )


def test_paper_history_route_replays_session_bound_series(tmp_path: Path) -> None:
    database = str(tmp_path / "paper-history.sqlite")
    journal = SqliteAccountEventJournal(database)
    store = SqlitePaperSessionStore(database)
    reconciler = ReconcilePaperAccount(store=store, account_journal=journal)
    session_handler = PaperSessionCommandHandler(
        store=store,
        account_journal=journal,
        clock=lambda: NOW,
        reconciler=reconciler,
    )
    account_handler = CreatePaperAccountHandler(journal=journal, clock=lambda: NOW)
    history_query = GetPaperHistoryQuery(
        journal=journal,
        session_store=store,
        lake_market=valuation_service(
            {}, _history_snapshot().snapshot_id, start="2026-08-31", end="2026-09-30"
        ),
    )

    with patch("ditto_apps.api.routes.paper.asyncio.to_thread", side_effect=_inline):
        asyncio.run(
            _original(create_paper_account)(
                body=CreatePaperAccountRequest(
                    account_id="paper-history-1",
                    name="历史模拟账户",
                    opened_at=NOW,
                    trade_date=date(2026, 8, 31),
                    initial_cash=Decimal("100"),
                ),
                handler=account_handler,
                idempotency_key="paper-history-account-1",
            )
        )
        asyncio.run(
            _original(create_paper_session)(
                body=CreatePaperSessionRequest(
                    session_id="paper-history-session-1",
                    account_id="paper-history-1",
                    strategy_id="strategy-1",
                    trade_date=date(2026, 8, 31),
                    start_immediately=True,
                ),
                handler=session_handler,
                idempotency_key="paper-history-session-1",
            )
        )
        _deposit(journal, "paper-history-1")
        events = journal.list_events("paper-history-1")
        result = asyncio.run(
            _original(get_paper_account_history)(
                account_id="paper-history-1",
                params=PaperHistoryQueryParams(
                    session_id="paper-history-session-1",
                    start_date=date(2026, 8, 31),
                    end_date=date(2026, 9, 1),
                    as_of_date=date(2026, 9, 1),
                    phase="POST_CLOSE",
                    data_version_ids=(_history_snapshot().snapshot_id,),
                    ledger_event_count=len(events),
                    ledger_hash=ledger_hash(events),
                ),
                query=history_query,
            )
        )

    points = result.data.points
    assert [point.on_date for point in points] == ["2026-08-31", "2026-09-01"]
    assert [point.total_value for point in points] == [
        Decimal("100.00"),
        Decimal("200.00"),
    ]
    assert points[1].period_return == Decimal("0")
    assert result.data.result_id.startswith("paper-history:sha256:")
    assert result.data.method == "twr-linked-v1"
    assert result.data.valuation_policy_version == "account-valuation-published-v2"
    store.close()
    journal.close()


def test_paper_history_route_rejects_session_account_conflict(tmp_path: Path) -> None:
    database = str(tmp_path / "paper-history-conflict.sqlite")
    journal = SqliteAccountEventJournal(database)
    store = SqlitePaperSessionStore(database)
    account_handler = CreatePaperAccountHandler(journal=journal, clock=lambda: NOW)
    session_handler = PaperSessionCommandHandler(
        store=store,
        account_journal=journal,
        clock=lambda: NOW,
        reconciler=ReconcilePaperAccount(store=store, account_journal=journal),
    )
    history_query = GetPaperHistoryQuery(
        journal=journal,
        session_store=store,
        lake_market=valuation_service(
            {}, _history_snapshot().snapshot_id, start="2026-08-31", end="2026-09-30"
        ),
    )

    with patch("ditto_apps.api.routes.paper.asyncio.to_thread", side_effect=_inline):
        for account_id, suffix in (
            ("paper-history-2", "2"),
            ("paper-history-3", "3"),
        ):
            asyncio.run(
                _original(create_paper_account)(
                    body=CreatePaperAccountRequest(
                        account_id=account_id,
                        name=f"账户{suffix}",
                        opened_at=NOW,
                        trade_date=date(2026, 8, 31),
                        initial_cash=Decimal("100"),
                    ),
                    handler=account_handler,
                    idempotency_key=f"paper-history-account-{suffix}",
                )
            )
            asyncio.run(
                _original(create_paper_session)(
                    body=CreatePaperSessionRequest(
                        session_id=f"paper-history-session-{suffix}",
                        account_id=account_id,
                        strategy_id="strategy-1",
                        trade_date=date(2026, 8, 31),
                        start_immediately=True,
                    ),
                    handler=session_handler,
                    idempotency_key=f"paper-history-session-{suffix}",
                )
            )
        events = journal.list_events("paper-history-2")
        with pytest.raises(AppQueryError) as raised:
            asyncio.run(
                _original(get_paper_account_history)(
                    account_id="paper-history-2",
                    params=PaperHistoryQueryParams(
                        # Session 3 is bound to a different account: the
                        # cross-account replay must fail closed.
                        session_id="paper-history-session-3",
                        start_date=date(2026, 8, 31),
                        end_date=date(2026, 9, 1),
                        as_of_date=date(2026, 9, 1),
                        phase="POST_CLOSE",
                        data_version_ids=(_history_snapshot().snapshot_id,),
                        ledger_event_count=len(events),
                        ledger_hash=ledger_hash(events),
                    ),
                    query=history_query,
                )
            )
        assert raised.value.category is AppErrorCategory.VALIDATION
        assert raised.value.error_code == "PAPER_HISTORY_SESSION_ACCOUNT_MISMATCH"
    store.close()
    journal.close()


def test_paper_history_route_maps_missing_session_to_not_found(tmp_path: Path) -> None:
    database = str(tmp_path / "paper-history-missing-session.sqlite")
    journal = SqliteAccountEventJournal(database)
    store = SqlitePaperSessionStore(database)
    account_handler = CreatePaperAccountHandler(journal=journal, clock=lambda: NOW)
    history_query = GetPaperHistoryQuery(
        journal=journal,
        session_store=store,
        lake_market=valuation_service(
            {}, _history_snapshot().snapshot_id, start="2026-08-31", end="2026-09-30"
        ),
    )

    with patch("ditto_apps.api.routes.paper.asyncio.to_thread", side_effect=_inline):
        asyncio.run(
            _original(create_paper_account)(
                body=CreatePaperAccountRequest(
                    account_id="paper-history-4",
                    name="无会话账户",
                    opened_at=NOW,
                    trade_date=date(2026, 8, 31),
                    initial_cash=Decimal("100"),
                ),
                handler=account_handler,
                idempotency_key="paper-history-account-4",
            )
        )
        events = journal.list_events("paper-history-4")
        with pytest.raises(AppQueryError) as raised:
            asyncio.run(
                _original(get_paper_account_history)(
                    account_id="paper-history-4",
                    params=PaperHistoryQueryParams(
                        session_id="paper-history-session-never-created",
                        start_date=date(2026, 8, 31),
                        end_date=date(2026, 9, 1),
                        as_of_date=date(2026, 9, 1),
                        phase="POST_CLOSE",
                        data_version_ids=(_history_snapshot().snapshot_id,),
                        ledger_event_count=len(events),
                        ledger_hash=ledger_hash(events),
                    ),
                    query=history_query,
                )
            )
        assert raised.value.category is AppErrorCategory.NOT_FOUND
        assert raised.value.error_code == "NOT_FOUND"
        assert "paper history query failed closed" in str(raised.value)
    store.close()
    journal.close()


def test_paper_history_query_params_coerce_plain_query_strings() -> None:
    """FastAPI hands query params as strings; the model must coerce them."""
    params = PaperHistoryQueryParams.model_validate(
        {
            "session_id": "paper-session-1",
            "start_date": "2026-08-31",
            "end_date": "2026-09-01",
            "as_of_date": "2026-09-01",
            "phase": "POST_CLOSE",
            "data_version_ids": ["snapshot:stock_daily:1"],
            "ledger_event_count": "2",
            "ledger_hash": "account-ledger:sha256:x",
        }
    )
    assert params.session_id == "paper-session-1"
    assert params.start_date == date(2026, 8, 31)
    assert params.ledger_event_count == 2
    assert params.data_version_ids == ("snapshot:stock_daily:1",)


def test_paper_history_openapi_declares_the_series_contract() -> None:
    schema = _paper_openapi_schema()
    schemas = schema["components"]["schemas"]
    assert "PaperHistoryResponse" in schemas
    properties = schemas["PaperHistoryResponse"]["properties"]
    assert "ledger_revision" in properties
    assert "points" in properties
    assert "segments" in properties
    operation = schema["paths"][
        "/api/v1/portfolio/paper/accounts/{account_id}/history"
    ]["get"]
    parameter_names = {parameter["name"] for parameter in operation["parameters"]}
    assert "session_id" in parameter_names
    assert "ledger_event_count" in parameter_names


def test_paper_catalog_routes_list_kind_filtered_accounts_and_sessions(
    tmp_path: Path,
) -> None:
    from ditto_application.queries.account_catalog import (
        ListPaperAccountsQuery,
        ListPaperSessionsQuery,
    )
    from ditto_apps.api.routes.paper import (
        list_paper_account_sessions,
        list_paper_accounts,
    )
    from ditto_portfolio.account_ledger import AccountDefinition, AccountKind

    database = str(tmp_path / "paper-catalog.sqlite")
    journal = SqliteAccountEventJournal(database)
    store = SqlitePaperSessionStore(database)
    reconciler = ReconcilePaperAccount(store=store, account_journal=journal)
    session_handler = PaperSessionCommandHandler(
        store=store,
        account_journal=journal,
        clock=lambda: NOW,
        reconciler=reconciler,
    )
    account_handler = CreatePaperAccountHandler(journal=journal, clock=lambda: NOW)
    journal.create_account(
        AccountDefinition(
            account_id="manual-bystander",
            kind=AccountKind.MANUAL,
            name="实盘账户-不应出现在 PAPER 目录",
            opened_at=NOW,
        )
    )

    with patch("ditto_apps.api.routes.paper.asyncio.to_thread", side_effect=_inline):
        for account_id, name, opened in (
            ("paper-catalog-2", "模拟账户乙", date(2026, 8, 31)),
            ("paper-catalog-1", "模拟账户甲", date(2026, 8, 28)),
        ):
            asyncio.run(
                _original(create_paper_account)(
                    body=CreatePaperAccountRequest(
                        account_id=account_id,
                        name=name,
                        opened_at=NOW,
                        trade_date=opened,
                        initial_cash=Decimal("100"),
                    ),
                    handler=account_handler,
                    idempotency_key=f"paper-catalog-{account_id}",
                )
            )
        for day, suffix in ((date(2026, 8, 31), "a"), (date(2026, 9, 1), "b")):
            asyncio.run(
                _original(create_paper_session)(
                    body=CreatePaperSessionRequest(
                        session_id=f"paper-catalog-session-{suffix}",
                        account_id="paper-catalog-1",
                        strategy_id="strategy-catalog",
                        trade_date=day,
                        start_immediately=True,
                    ),
                    handler=session_handler,
                    idempotency_key=f"paper-catalog-session-{suffix}",
                )
            )
        accounts = asyncio.run(
            _original(list_paper_accounts)(
                query=ListPaperAccountsQuery(journal=journal),
            )
        )
        sessions = asyncio.run(
            _original(list_paper_account_sessions)(
                account_id="paper-catalog-1",
                query=ListPaperSessionsQuery(store=store),
            )
        )
        other_sessions = asyncio.run(
            _original(list_paper_account_sessions)(
                account_id="paper-catalog-2",
                query=ListPaperSessionsQuery(store=store),
            )
        )

    assert [entry.account_id for entry in accounts.data.accounts] == [
        "paper-catalog-1",
        "paper-catalog-2",
    ]
    first = accounts.data.accounts[0]
    assert first.account_kind == "paper"
    assert first.account_name == "模拟账户甲"
    assert first.currency == "CNY"
    assert [entry.session_id for entry in sessions.data.sessions] == [
        "paper-catalog-session-a",
        "paper-catalog-session-b",
    ]
    assert sessions.data.sessions[0].trade_date == "2026-08-31"
    assert sessions.data.sessions[0].status == "running"
    assert other_sessions.data.sessions == ()
    store.close()
    journal.close()


class _StubSuggestionQuery:
    """Route 层只验证 DTO/错误映射；回放语义由查询单测覆盖。"""

    def __init__(self, result: StrategySignalSuggestions | Exception) -> None:
        self._result = result

    def for_session(
        self, *, session_id: str, signal_date: str
    ) -> StrategySignalSuggestions:
        if isinstance(self._result, Exception):
            raise self._result
        return self._result


def _suggestions_read_model(
    reason: SuggestionReason = "ok",
) -> StrategySignalSuggestions:
    with_package = reason != "signal_package_absent"
    return StrategySignalSuggestions(
        session_id="strategy-session-1",
        strategy_id="stock-selection",
        version=7,
        signal_date="2026-01-30",
        reason=reason,
        package_artifact_id=(
            "signal-package-stock-selection-v7-2026-01-30-eod-x"
            if with_package
            else None
        ),
        package_checksum="sha256:abc" if with_package else None,
        suggestions=(
            (
                StrategySignalSuggestion(
                    intent_id="sig-eod-2026-01-30-stock-selection-7-2026-01-30-r-3-sell",
                    instrument_id=3,
                    direction="sell",
                    target_weight=0.0,
                    current_weight=0.2,
                    delta_weight=-0.2,
                    rounded_quantity=2_000,
                    lot_size=100,
                    reference_price=10.0,
                    cash_impact=20_000.0,
                    sizing_readiness="ready",
                    sizing_reason=None,
                ),
            )
            if reason == "ok"
            else ()
        ),
    )


def test_signal_suggestions_route_maps_read_model_and_honest_empty() -> None:
    with patch("ditto_apps.api.routes.paper.asyncio.to_thread", side_effect=_inline):
        ok = asyncio.run(
            _original(get_paper_session_signal_suggestions)(
                session_id="strategy-session-1",
                signal_date=date(2026, 1, 30),
                query=_StubSuggestionQuery(_suggestions_read_model()),
            )
        )
        empty = asyncio.run(
            _original(get_paper_session_signal_suggestions)(
                session_id="strategy-session-1",
                signal_date=date(2026, 1, 30),
                query=_StubSuggestionQuery(
                    _suggestions_read_model(reason="signal_package_absent")
                ),
            )
        )
    assert ok.data.session_id == "strategy-session-1"
    assert ok.data.strategy_id == "stock-selection"
    assert ok.data.version == 7
    assert ok.data.signal_date == "2026-01-30"
    assert ok.data.reason == "ok"
    assert ok.data.package_artifact_id is not None
    assert ok.data.package_checksum == "sha256:abc"
    row = ok.data.suggestions[0]
    assert row.intent_id.endswith("3-sell")
    assert row.instrument_id == 3
    assert row.direction == "sell"
    assert row.delta_weight == pytest.approx(-0.2)
    assert row.rounded_quantity == 2_000
    assert row.reference_price == pytest.approx(10.0)
    assert empty.data.reason == "signal_package_absent"
    assert empty.data.suggestions == ()
    assert empty.data.package_artifact_id is None


def test_signal_suggestions_route_maps_identity_errors() -> None:
    with patch("ditto_apps.api.routes.paper.asyncio.to_thread", side_effect=_inline):
        with pytest.raises(AppConflictError) as conflict_exc:
            asyncio.run(
                _original(get_paper_session_signal_suggestions)(
                    session_id="free-session",
                    signal_date=date(2026, 1, 30),
                    query=_StubSuggestionQuery(
                        AppConflictError(
                            "paper session is not bound to a strategy version",
                            code="PAPER_SESSION_NOT_STRATEGY_BOUND",
                        )
                    ),
                )
            )
        assert conflict_exc.value.category is AppErrorCategory.CONFLICT
        assert conflict_exc.value.error_code == "PAPER_SESSION_NOT_STRATEGY_BOUND"

        with pytest.raises(AppQueryError) as nf_exc:
            asyncio.run(
                _original(get_paper_session_signal_suggestions)(
                    session_id="missing",
                    signal_date=date(2026, 1, 30),
                    query=_StubSuggestionQuery(
                        AppQueryError(
                            "paper session not found",
                            code="PAPER_SESSION_NOT_FOUND",
                        )
                    ),
                )
            )
        assert nf_exc.value.category is AppErrorCategory.NOT_FOUND
        assert nf_exc.value.error_code == "NOT_FOUND"

        with pytest.raises(AppQueryError) as invalid_exc:
            asyncio.run(
                _original(get_paper_session_signal_suggestions)(
                    session_id="strategy-session-1",
                    signal_date=date(2026, 1, 30),
                    query=_StubSuggestionQuery(
                        AppQueryError(
                            "signal date is invalid", code="SIGNAL_DATE_INVALID"
                        )
                    ),
                )
            )
        assert invalid_exc.value.category is AppErrorCategory.VALIDATION
        assert invalid_exc.value.error_code == "SIGNAL_DATE_INVALID"
