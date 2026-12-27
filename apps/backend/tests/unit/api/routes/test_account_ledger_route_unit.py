"""MANUAL account-ledger route and OpenAPI contract tests."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Coroutine
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import Any, Literal, cast
from unittest.mock import patch

import pytest
from ditto_application.commands.account_ledger import (
    CreateAccountHandler,
    ManualAccountCommandHandler,
)
from ditto_application.exceptions import (
    AppErrorCategory,
    AppNotFoundError,
    AppQueryError,
)
from ditto_application.queries.account_ledger import AccountLedgerQuery
from ditto_application.queries.portfolio_history import GetManualHistoryQuery
from ditto_apps.api.routes.account_ledger import (
    correct_manual_event,
    create_manual_account,
    get_manual_account_history,
    get_manual_account_ledger,
    record_manual_event,
    reverse_manual_event,
)
from ditto_apps.api.routes.account_ledger import (
    router as account_ledger_router,
)
from ditto_apps.models.account_ledger import (
    CorrectManualEventRequest,
    CreateManualAccountRequest,
    ManualBusinessEventType,
    ManualEventRequest,
    ManualHistoryQueryParams,
    ReverseManualEventRequest,
)
from ditto_execution.storage.sqlite.account_journal import SqliteAccountEventJournal
from ditto_kernel.identity import InstrumentId
from ditto_portfolio.account_ledger import ledger_hash
from fastapi import FastAPI
from packages.application.tests.fixtures.valuation_reader_fixture import (
    valuation_service,
)
from pydantic import ValidationError

NOW = datetime(2026, 8, 31, 9, 30, tzinfo=UTC)


async def _inline(function: Callable[..., object], /, *args, **kwargs):
    return function(*args, **kwargs)


def _original[T](
    function: Callable[..., Awaitable[T]],
) -> Callable[..., Coroutine[Any, Any, T]]:
    return cast(
        Callable[..., Coroutine[Any, Any, T]],
        function.__dict__["__dishka_orig_func__"],
    )


def _opening_body() -> ManualEventRequest:
    return ManualEventRequest(
        event_type="opening_cash",
        trade_date=date(2026, 8, 31),
        settlement_date=date(2026, 8, 31),
        actor="user:chevy",
        gross_amount=Decimal("100000"),
    )


def test_manual_routes_create_append_correct_reverse_and_rebuild(tmp_path) -> None:
    journal = SqliteAccountEventJournal(str(tmp_path / "account.sqlite"))
    create_handler = CreateAccountHandler(journal=journal)
    manual_handler = ManualAccountCommandHandler(journal=journal, clock=lambda: NOW)
    query = AccountLedgerQuery(journal=journal)

    with patch(
        "ditto_apps.api.routes.account_ledger.asyncio.to_thread",
        side_effect=_inline,
    ):
        created = asyncio.run(
            _original(create_manual_account)(
                body=CreateManualAccountRequest(
                    account_id="manual-main",
                    name="我的账户",
                    opened_at=NOW,
                ),
                handler=create_handler,
            )
        )
        opening = asyncio.run(
            _original(record_manual_event)(
                account_id="manual-main",
                body=_opening_body(),
                handler=manual_handler,
                idempotency_key="opening",
            )
        )
        replayed = asyncio.run(
            _original(record_manual_event)(
                account_id="manual-main",
                body=_opening_body(),
                handler=manual_handler,
                idempotency_key="opening",
            )
        )
        buy = asyncio.run(
            _original(record_manual_event)(
                account_id="manual-main",
                body=ManualEventRequest(
                    event_type="buy",
                    trade_date=date(2026, 8, 31),
                    settlement_date=date(2026, 9, 1),
                    actor="user:chevy",
                    instrument_id=InstrumentId(600519),
                    quantity=Decimal("100"),
                    price=Decimal("100"),
                    fees=Decimal("5"),
                ),
                handler=manual_handler,
                idempotency_key="buy",
            )
        )
        buy_event = buy.data.event
        assert buy_event is not None
        correction = asyncio.run(
            _original(correct_manual_event)(
                account_id="manual-main",
                body=CorrectManualEventRequest(
                    expected_ledger_hash=ledger_hash(
                        journal.list_events("manual-main")
                    ),
                    corrects_event_id=buy_event.event_id,
                    replacement=ManualEventRequest(
                        event_type="buy",
                        trade_date=date(2026, 8, 31),
                        settlement_date=date(2026, 9, 1),
                        actor="user:chevy",
                        instrument_id=InstrumentId(600519),
                        quantity=Decimal("100"),
                        price=Decimal("90"),
                        fees=Decimal("5"),
                    ),
                ),
                handler=manual_handler,
                idempotency_key="correct-buy",
            )
        )
        correction_event = correction.data.event
        assert correction_event is not None
        reversal = asyncio.run(
            _original(reverse_manual_event)(
                account_id="manual-main",
                body=ReverseManualEventRequest(
                    expected_ledger_hash=ledger_hash(
                        journal.list_events("manual-main")
                    ),
                    reverses_event_id=correction_event.event_id,
                    trade_date=date(2026, 8, 31),
                    settlement_date=date(2026, 8, 31),
                    actor="user:chevy",
                ),
                handler=manual_handler,
                idempotency_key="reverse-correction",
            )
        )
        reversal_event = reversal.data.event
        assert reversal_event is not None
        ledger = asyncio.run(
            _original(get_manual_account_ledger)(
                account_id="manual-main",
                as_of_date=date(2026, 8, 31),
                query=query,
            )
        )

    assert created.data.account.kind == "manual"
    assert created.data.event is None
    assert opening.data.status == "created"
    assert replayed.data.status == "replayed"
    assert correction_event.corrects_event_id == buy_event.event_id
    assert reversal_event.reverses_event_id == correction_event.event_id
    assert ledger.data.account.kind == "manual"
    assert ledger.data.snapshot.cash.available == Decimal("89995.00")
    assert ledger.data.snapshot.cash.settled == Decimal("100000.00")
    assert ledger.data.snapshot.positions[0].available_quantity == Decimal("0")
    assert len(ledger.data.events) == 4
    # 票 771: opening cash plus the surviving buy decompose and tie out to the
    # replayed snapshot cash (the corrected-then-reversed chain resolves back
    # to the original 100@100 buy with fee 5).
    assert ledger.data.cash_flow.opening_cash == Decimal("100000")
    assert ledger.data.cash_flow.trade_net_cash == Decimal("-10005.00")
    assert ledger.data.cash_flow.derived_cash_total == Decimal("89995.00")
    assert ledger.data.cash_flow.reconciles is True
    journal.close()


def test_manual_ledger_route_decomposes_non_trade_cash_sources(tmp_path) -> None:
    """票 771: external funding, fees, income, and P&L explain separately."""
    journal = SqliteAccountEventJournal(str(tmp_path / "account.sqlite"))
    create_handler = CreateAccountHandler(journal=journal)
    manual_handler = ManualAccountCommandHandler(journal=journal, clock=lambda: NOW)
    query = AccountLedgerQuery(journal=journal)

    def _body(
        event_type: ManualBusinessEventType,
        *,
        key: str,
        instrument_id: InstrumentId | None = None,
        quantity: Decimal = Decimal("0"),
        price: Decimal = Decimal("0"),
        gross_amount: Decimal = Decimal("0"),
        fees: Decimal = Decimal("0"),
        tax: Decimal = Decimal("0"),
        flow_position: Literal["start_of_day"] | None = None,
    ) -> tuple[str, ManualEventRequest]:
        return (
            key,
            ManualEventRequest(
                event_type=event_type,
                trade_date=date(2026, 8, 31),
                settlement_date=date(2026, 8, 31),
                actor="user:chevy",
                instrument_id=instrument_id,
                quantity=quantity,
                price=price,
                gross_amount=gross_amount,
                fees=fees,
                tax=tax,
                flow_position=flow_position,
            ),
        )

    with patch(
        "ditto_apps.api.routes.account_ledger.asyncio.to_thread",
        side_effect=_inline,
    ):
        asyncio.run(
            _original(create_manual_account)(
                body=CreateManualAccountRequest(
                    account_id="manual-cash",
                    name="我的账户",
                    opened_at=NOW,
                ),
                handler=create_handler,
            )
        )
        for key, body in (
            _body("opening_cash", key="opening", gross_amount=Decimal("100000")),
            # buy 100@10 fee 5 -> net -1005.00, average cost 10.05
            _body(
                "buy",
                key="buy",
                instrument_id=InstrumentId(42),
                quantity=Decimal("100"),
                price=Decimal("10"),
                gross_amount=Decimal("1000"),
                fees=Decimal("5"),
            ),
            # sell 50@12 fee 3 tax 2 -> net +595.00, realized 92.50
            _body(
                "sell",
                key="sell",
                instrument_id=InstrumentId(42),
                quantity=Decimal("50"),
                price=Decimal("12"),
                gross_amount=Decimal("600"),
                fees=Decimal("3"),
                tax=Decimal("2"),
            ),
            _body(
                "deposit",
                key="deposit",
                gross_amount=Decimal("50000"),
                flow_position="start_of_day",
            ),
            _body("withdrawal", key="withdrawal", gross_amount=Decimal("20000")),
            _body("fee", key="fee", gross_amount=Decimal("30")),
            _body(
                "dividend",
                key="dividend",
                instrument_id=InstrumentId(42),
                gross_amount=Decimal("500"),
            ),
            _body(
                "transfer_in",
                key="transfer-in",
                instrument_id=InstrumentId(43),
                quantity=Decimal("200"),
                price=Decimal("5"),
                gross_amount=Decimal("1000"),
            ),
            _body(
                "split",
                key="split",
                instrument_id=InstrumentId(42),
                quantity=Decimal("50"),
            ),
            _body(
                "transfer_out",
                key="transfer-out",
                instrument_id=InstrumentId(43),
                quantity=Decimal("200"),
                price=Decimal("5"),
                gross_amount=Decimal("1000"),
            ),
        ):
            asyncio.run(
                _original(record_manual_event)(
                    account_id="manual-cash",
                    body=body,
                    handler=manual_handler,
                    idempotency_key=key,
                )
            )
        ledger = asyncio.run(
            _original(get_manual_account_ledger)(
                account_id="manual-cash",
                as_of_date=date(2026, 8, 31),
                query=query,
            )
        )

    cash_flow = ledger.data.cash_flow
    assert cash_flow.opening_cash == Decimal("100000")
    assert cash_flow.external_inflows == Decimal("50000")
    assert cash_flow.external_outflows == Decimal("-20000")
    assert cash_flow.fees == Decimal("-30")
    assert cash_flow.taxes == Decimal("0")
    assert cash_flow.interest == Decimal("0")
    assert cash_flow.dividends == Decimal("500")
    assert cash_flow.trade_net_cash == Decimal("-410.00")
    assert cash_flow.security_transfer_count == 2
    assert cash_flow.corporate_action_count == 1
    # 100000 + 50000 - 20000 - 30 + 500 - 410 = 130060.00, tied to snapshot.
    assert cash_flow.derived_cash_total == Decimal("130060.00")
    assert cash_flow.snapshot_cash_total == Decimal("130060.00")
    assert cash_flow.reconciles is True
    # Investment P&L lives on the snapshot only: the 50,000 deposit and the
    # 500 dividend never enter realized/unrealized PnL, and the split moves
    # shares without manufacturing a trade return.
    assert ledger.data.snapshot.realized_pnl == Decimal("92.50")
    assert ledger.data.snapshot.unrealized_pnl == Decimal("0.00")
    positions = {
        position.instrument_id: position for position in ledger.data.snapshot.positions
    }
    assert positions[InstrumentId(42)].quantity == Decimal("100")
    assert positions[InstrumentId(42)].average_cost == Decimal("5.0250")
    assert InstrumentId(43) not in positions
    journal.close()


def test_manual_query_maps_unknown_account_to_not_found(tmp_path) -> None:
    journal = SqliteAccountEventJournal(str(tmp_path / "account.sqlite"))

    with (
        patch(
            "ditto_apps.api.routes.account_ledger.asyncio.to_thread",
            side_effect=_inline,
        ),
        pytest.raises(AppQueryError, match="account not found") as nf_exc,
    ):
        asyncio.run(
            _original(get_manual_account_ledger)(
                account_id="missing",
                as_of_date=date(2026, 8, 31),
                query=AccountLedgerQuery(journal=journal),
            )
        )
    assert nf_exc.value.category is AppErrorCategory.NOT_FOUND
    assert nf_exc.value.error_code == "NOT_FOUND"
    journal.close()


def test_manual_request_models_are_strict_and_exclude_control_events() -> None:
    with pytest.raises(ValidationError):
        ManualEventRequest.model_validate(
            {
                "event_type": "correction",
                "trade_date": date(2026, 8, 31),
                "settlement_date": date(2026, 8, 31),
                "actor": "user:chevy",
            }
        )
    with pytest.raises(ValidationError):
        CreateManualAccountRequest.model_validate(
            {
                "account_id": "manual-main",
                "name": "我的账户",
                "opened_at": NOW,
                "unexpected": True,
            }
        )


def test_manual_request_models_accept_canonical_json_scalars() -> None:
    """HTTP JSON strings and arrays must survive the strict request boundary."""
    account = CreateManualAccountRequest.model_validate(
        {
            "account_id": "manual-main",
            "name": "我的账户",
            "opened_at": "2026-08-31T09:30:00+08:00",
        }
    )
    event = ManualEventRequest.model_validate(
        {
            "event_type": "opening_cash",
            "trade_date": "2026-08-31",
            "settlement_date": "2026-08-31",
            "actor": "user:chevy",
            "gross_amount": "100000.00",
            "net_cash": "100000.00",
            "attachment_refs": ["receipt:1"],
        }
    )

    assert account.opened_at == datetime.fromisoformat("2026-08-31T09:30:00+08:00")
    assert event.trade_date == date(2026, 8, 31)
    assert event.gross_amount == Decimal("100000.00")
    assert event.attachment_refs == ("receipt:1",)


def test_manual_ledger_route_binds_reads_to_the_recorded_cutoff(tmp_path) -> None:
    journal = SqliteAccountEventJournal(str(tmp_path / "account.sqlite"))
    create_handler = CreateAccountHandler(journal=journal)
    manual_handler = ManualAccountCommandHandler(journal=journal, clock=lambda: NOW)

    with patch(
        "ditto_apps.api.routes.account_ledger.asyncio.to_thread",
        side_effect=_inline,
    ):
        asyncio.run(
            _original(create_manual_account)(
                body=CreateManualAccountRequest(
                    account_id="manual-main",
                    name="我的账户",
                    opened_at=NOW,
                ),
                handler=create_handler,
            )
        )
        asyncio.run(
            _original(record_manual_event)(
                account_id="manual-main",
                body=_opening_body(),
                handler=manual_handler,
                idempotency_key="opening",
            )
        )
        bound = asyncio.run(
            _original(get_manual_account_ledger)(
                account_id="manual-main",
                as_of_date=date(2026, 8, 31),
                query=AccountLedgerQuery(journal=journal),
                recorded_through=NOW,
            )
        )
        with pytest.raises(
            AppQueryError, match="hides events recorded after the cutoff"
        ) as cutoff_exc:
            asyncio.run(
                _original(get_manual_account_ledger)(
                    account_id="manual-main",
                    as_of_date=date(2026, 8, 31),
                    query=AccountLedgerQuery(journal=journal),
                    recorded_through=NOW - timedelta(minutes=1),
                )
            )
        assert cutoff_exc.value.category is AppErrorCategory.VALIDATION

    assert bound.data.snapshot.cash.total == Decimal("100000")
    journal.close()


def _manual_openapi_schema() -> dict[str, Any]:
    app = FastAPI()
    app.include_router(account_ledger_router, prefix="/api/v1")
    return app.openapi()


def test_manual_openapi_surface_has_stable_operation_ids() -> None:
    schema = _manual_openapi_schema()

    expected = {
        ("/api/v1/portfolio/accounts", "post"): "portfolio_create_account",
        ("/api/v1/portfolio/accounts", "get"): "portfolio_list_accounts",
        (
            "/api/v1/portfolio/accounts/{account_id}/events",
            "post",
        ): "portfolio_record_account_event",
        (
            "/api/v1/portfolio/accounts/{account_id}/corrections",
            "post",
        ): "portfolio_correct_account_event",
        (
            "/api/v1/portfolio/accounts/{account_id}/reversals",
            "post",
        ): "portfolio_reverse_account_event",
        (
            "/api/v1/portfolio/accounts/{account_id}/ledger",
            "get",
        ): "portfolio_get_account_ledger",
        (
            "/api/v1/portfolio/accounts/{account_id}/history",
            "get",
        ): "portfolio_get_account_history",
    }
    for (path, method), operation_id in expected.items():
        assert schema["paths"][path][method]["operationId"] == operation_id


def test_manual_catalog_route_lists_only_manual_accounts(tmp_path) -> None:
    from ditto_application.queries.account_catalog import ListManualAccountsQuery
    from ditto_apps.api.routes.account_ledger import list_manual_accounts
    from ditto_portfolio.account_ledger import AccountDefinition, AccountKind

    journal = SqliteAccountEventJournal(str(tmp_path / "manual-catalog.sqlite"))
    journal.create_account(
        AccountDefinition(
            account_id="manual-catalog-2",
            kind=AccountKind.MANUAL,
            name="实盘账户乙",
            opened_at=NOW,
        )
    )
    journal.create_account(
        AccountDefinition(
            account_id="manual-catalog-1",
            kind=AccountKind.MANUAL,
            name="实盘账户甲",
            opened_at=NOW,
        )
    )
    journal.create_account(
        AccountDefinition(
            account_id="paper-bystander",
            kind=AccountKind.PAPER,
            name="模拟账户-不应出现在 MANUAL 目录",
            opened_at=NOW,
        )
    )

    with patch(
        "ditto_apps.api.routes.account_ledger.asyncio.to_thread",
        side_effect=_inline,
    ):
        result = asyncio.run(
            _original(list_manual_accounts)(
                query=ListManualAccountsQuery(journal=journal),
            )
        )

    assert [entry.account_id for entry in result.data.accounts] == [
        "manual-catalog-1",
        "manual-catalog-2",
    ]
    first = result.data.accounts[0]
    assert first.account_kind == "manual"
    assert first.account_name == "实盘账户甲"
    assert first.currency == "CNY"
    journal.close()


def _history_query(journal: SqliteAccountEventJournal) -> GetManualHistoryQuery:
    return GetManualHistoryQuery(
        journal=journal,
        lake_market=valuation_service(
            {}, _history_snapshot().snapshot_id, start="2026-08-31", end="2026-09-30"
        ),
    )


def _history_snapshot() -> SimpleNamespace:
    return SimpleNamespace(snapshot_id="lake:eq_bars_daily:gen-1")


def test_manual_history_route_replays_cash_flow_adjusted_series(tmp_path) -> None:
    journal = SqliteAccountEventJournal(str(tmp_path / "account.sqlite"))
    create_handler = CreateAccountHandler(journal=journal)
    manual_handler = ManualAccountCommandHandler(journal=journal, clock=lambda: NOW)
    history_query = _history_query(journal)

    with patch(
        "ditto_apps.api.routes.account_ledger.asyncio.to_thread",
        side_effect=_inline,
    ):
        asyncio.run(
            _original(create_manual_account)(
                body=CreateManualAccountRequest(
                    account_id="manual-history",
                    name="历史账户",
                    opened_at=NOW,
                ),
                handler=create_handler,
            )
        )
        asyncio.run(
            _original(record_manual_event)(
                account_id="manual-history",
                body=ManualEventRequest(
                    event_type="opening_cash",
                    trade_date=date(2026, 8, 31),
                    settlement_date=date(2026, 8, 31),
                    actor="user:chevy",
                    gross_amount=Decimal("100"),
                ),
                handler=manual_handler,
                idempotency_key="opening",
            )
        )
        asyncio.run(
            _original(record_manual_event)(
                account_id="manual-history",
                body=ManualEventRequest(
                    event_type="deposit",
                    trade_date=date(2026, 9, 1),
                    settlement_date=date(2026, 9, 1),
                    actor="user:chevy",
                    gross_amount=Decimal("100"),
                    flow_position="start_of_day",
                ),
                handler=manual_handler,
                idempotency_key="deposit",
            )
        )
        ledger = asyncio.run(
            _original(get_manual_account_ledger)(
                account_id="manual-history",
                as_of_date=date(2026, 9, 1),
                query=AccountLedgerQuery(journal=journal),
            )
        )
        result = asyncio.run(
            _original(get_manual_account_history)(
                account_id="manual-history",
                params=ManualHistoryQueryParams(
                    start_date=date(2026, 8, 31),
                    end_date=date(2026, 9, 1),
                    as_of_date=date(2026, 9, 1),
                    phase="POST_CLOSE",
                    data_version_ids=(_history_snapshot().snapshot_id,),
                    ledger_event_count=ledger.data.ledger_revision.event_count,
                    ledger_hash=ledger.data.ledger_revision.ledger_hash,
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
    assert result.data.segments[0].linked_return == Decimal("0")
    assert result.data.method == "twr-linked-v1"
    assert result.data.currency == "CNY"
    assert result.data.result_id.startswith("manual-history:sha256:")
    # 票 777：同一响应携带服务端派生的风险视图，缺口与序列语义诚实。
    risk = result.data.risk
    assert risk.risk_policy_version == "account-history-risk-v1"
    assert risk.point_count == 2
    assert risk.gap_day_count == 0
    assert risk.segment_count == 1
    assert risk.window_twr == Decimal("0")
    assert risk.window_twr_reason is None
    (segment,) = risk.segments
    assert segment.return_count == 1
    assert segment.annualized_volatility is None
    assert segment.max_drawdown == Decimal("0")
    journal.close()


def test_manual_history_query_params_coerce_plain_query_strings() -> None:
    """FastAPI hands query params as strings; the model must coerce them."""
    params = ManualHistoryQueryParams.model_validate(
        {
            "start_date": "2026-08-31",
            "end_date": "2026-09-01",
            "as_of_date": "2026-09-01",
            "phase": "POST_CLOSE",
            "data_version_ids": ["snapshot:stock_daily:1"],
            "ledger_event_count": "2",
            "ledger_hash": "account-ledger:sha256:x",
        }
    )
    assert params.start_date == date(2026, 8, 31)
    assert params.end_date == date(2026, 9, 1)
    assert params.ledger_event_count == 2
    assert params.data_version_ids == ("snapshot:stock_daily:1",)


def test_manual_history_openapi_declares_flow_position_and_revision() -> None:
    schema = _manual_openapi_schema()
    schemas = schema["components"]["schemas"]
    assert "flow_position" in schemas["ManualEventRequest"]["properties"]
    assert "ledger_revision" in schemas["AccountLedgerResponse"]["properties"]
    # 票 771: the ledger response carries the cash-source decomposition.
    assert "cash_flow" in schemas["AccountLedgerResponse"]["properties"]
    assert "external_inflows" in schemas["CashFlowDecompositionResponse"]["properties"]
    assert "reconciles" in schemas["CashFlowDecompositionResponse"]["properties"]
    assert "ManualHistoryResponse" in schemas


def test_reconcile_account_snapshot_route_diffs_and_errors(tmp_path) -> None:
    """Stage A3A: HTTP route diffs broker snapshot vs Ditto ledger and maps errors."""
    from ditto_apps.api.routes.account_ledger import (
        reconcile_account_snapshot_route,
    )
    from ditto_apps.models.account_ledger import (
        BrokerPositionSnapshotItem,
        ReconcileAccountSnapshotRequest,
    )

    journal = SqliteAccountEventJournal(str(tmp_path / "reconcile-route.sqlite"))
    create_handler = CreateAccountHandler(journal=journal)
    manual_handler = ManualAccountCommandHandler(journal=journal, clock=lambda: NOW)

    with patch(
        "ditto_apps.api.routes.account_ledger.asyncio.to_thread",
        side_effect=_inline,
    ):
        asyncio.run(
            _original(create_manual_account)(
                body=CreateManualAccountRequest(
                    account_id="manual-rec",
                    name="对账账户",
                    opened_at=NOW,
                ),
                handler=create_handler,
            )
        )
        asyncio.run(
            _original(record_manual_event)(
                account_id="manual-rec",
                body=_opening_body(),
                handler=manual_handler,
                idempotency_key="rec-open",
            )
        )
        ok_resp = asyncio.run(
            _original(reconcile_account_snapshot_route)(
                account_id="manual-rec",
                body=ReconcileAccountSnapshotRequest(
                    as_of_date=date(2026, 8, 31),
                    broker_cash=Decimal("100050.00"),
                    broker_positions=(
                        BrokerPositionSnapshotItem(
                            ticker="42",
                            quantity=Decimal("100"),
                            avg_cost=Decimal("12.00"),
                            name="示例股",
                        ),
                    ),
                ),
                handler=manual_handler,
            )
        )
        assert ok_resp.data.ledger_hash == ledger_hash(
            journal.list_events("manual-rec")
        )
        assert ok_resp.data.reconciled is False
        assert ok_resp.data.cash_delta == Decimal("50.00")
        assert ok_resp.data.mismatch_count == 1
        assert len(ok_resp.data.adjustment_drafts) >= 2

        with pytest.raises(AppNotFoundError, match="account not found") as rec_nf:
            asyncio.run(
                _original(reconcile_account_snapshot_route)(
                    account_id="missing-account",
                    body=ReconcileAccountSnapshotRequest(
                        as_of_date=date(2026, 8, 31),
                        broker_cash=Decimal("0"),
                    ),
                    handler=manual_handler,
                )
            )
        assert rec_nf.value.category is AppErrorCategory.NOT_FOUND
    journal.close()
