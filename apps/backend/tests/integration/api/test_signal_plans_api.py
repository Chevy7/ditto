"""ASGI HTTP integration tests for all 12 Stage N3A signal plan & simulation APIs."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from dishka import Provider, Scope, make_async_container, provide
from dishka.integrations.fastapi import setup_dishka
from ditto_application.commands.account_ledger import (
    CreateAccountCommand,
    CreateAccountHandler,
    ManualAccountCommandHandler,
    ManualEventInput,
    RecordManualEventCommand,
)
from ditto_application.commands.signal_plans import ManualAccountCommandLedgerAdapter
from ditto_application.processes.portfolio.signal_plans import (
    SignalBatchSimulationService,
    SignalExecutionPlanService,
)
from ditto_application.queries.account_ledger import AccountLedgerQuery
from ditto_application.queries.signals import SignalsQueryFacade
from ditto_apps.openapi_contract import create_openapi_app, iter_api_routes
from ditto_apps.registry.container import make_async_app_container
from ditto_apps.registry.infra.workstation_storage import (
    initialize_workstation_storage,
)
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.lake.cache import LakeHotCache
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.reference.store import ReferenceStore
from ditto_execution.signal_vetoes import SignalVetoInput
from ditto_execution.storage.sqlite.account_journal import SqliteAccountEventJournal
from ditto_execution.storage.sqlite.signal_plans import SqliteSignalExecutionPlanStore
from ditto_execution.storage.sqlite.signal_vetoes import SQLiteSignalVetoStore
from ditto_kernel.identity import InstrumentId
from ditto_kernel.reference import InstrumentMasterRow
from ditto_platform.foundation import SQLiteClient, SQLitePool
from ditto_portfolio.account_ledger import AccountEventType
from ditto_strategy.specs.store import (
    EodDataLineageSummary,
    EodSignalItem,
    EodSignalPackage,
    SQLiteEodSignalStore,
    SQLiteStrategySpecStore,
)
from fastapi.testclient import TestClient

_NOW = datetime(2026, 12, 15, 7, 0, tzinfo=UTC)  # 15:00:00 CST


class _TestSignalPlansProvider(Provider):
    scope = Scope.APP

    def __init__(
        self,
        *,
        plan_service: SignalExecutionPlanService,
        sim_service: SignalBatchSimulationService,
        ledger_query: AccountLedgerQuery,
    ) -> None:
        super().__init__()
        self._plan_service = plan_service
        self._sim_service = sim_service
        self._ledger_query = ledger_query

    @provide
    def plan_service(self) -> SignalExecutionPlanService:
        return self._plan_service

    @provide
    def sim_service(self) -> SignalBatchSimulationService:
        return self._sim_service

    @provide
    def ledger_query(self) -> AccountLedgerQuery:
        return self._ledger_query


def _make_client(
    tmp_path: Path,
    *,
    opening: str = "323038.00",
    holding_price: str = "100.00",
    opening_date: str = "2026-12-10",
    holding_date: str = "2026-12-11",
) -> tuple[TestClient, SQLitePool, SqliteAccountEventJournal]:
    pool = SQLitePool(str(tmp_path / "trading.sqlite"))
    initialize_workstation_storage(pool)
    client = SQLiteClient(pool)
    journal = SqliteAccountEventJournal(client, ensure_schema=False)
    plan_store = SqliteSignalExecutionPlanStore(client, ensure_schema=False)

    CreateAccountHandler(journal=journal).handle(
        CreateAccountCommand.manual(
            account_id="manual-1",
            name="Primary Manual",
            opened_at=datetime(2026, 1, 1, 0, 0, tzinfo=UTC),
        )
    )
    manual_handler = ManualAccountCommandHandler(
        journal=journal,
        clock=lambda: _NOW,
    )
    manual_handler.record(
        RecordManualEventCommand(
            account_id="manual-1",
            event=ManualEventInput(
                event_type=AccountEventType.OPENING_CASH,
                trade_date=opening_date,
                settlement_date=opening_date,
                idempotency_key="open-cash",
                actor="tester",
                gross_amount=Decimal(opening),
            ),
        )
    )
    manual_handler.record(
        RecordManualEventCommand(
            account_id="manual-1",
            event=ManualEventInput(
                event_type=AccountEventType.BUY,
                trade_date=holding_date,
                settlement_date=holding_date,
                idempotency_key="seed-will",
                actor="tester",
                instrument_id=InstrumentId(603501),
                quantity=Decimal("700"),
                price=Decimal(holding_price),
                executed_at="10:00:00",
            ),
        )
    )

    state_root = tmp_path / "state"
    ref_store = ReferenceStore(state_root)
    cal_rows: list[tuple[date, bool]] = []
    cal_day = date(2026, 6, 1)
    while cal_day <= date(2026, 12, 31):
        cal_rows.append((cal_day, cal_day.weekday() < 5))
        cal_day += timedelta(days=1)
    ref_store.upsert_trading_calendar("SSE", cal_rows)
    cat_store = LakeCatalogStore(state_root)
    reader = LakePartitionReader(tmp_path / "lake")
    lake_query = LakeQueryService(
        reference_store=ref_store,
        cache=LakeHotCache(reader=reader, catalog_store=cat_store),
    )
    adapter = ManualAccountCommandLedgerAdapter(manual_handler, journal=journal)
    plan_service = SignalExecutionPlanService(
        store=plan_store,
        manual_ledger=adapter,
        clock=lambda: _NOW,
    )
    sim_service = SignalBatchSimulationService(
        signal_store=SQLiteEodSignalStore(pool),
        veto_store=SQLiteSignalVetoStore(pool),
        plan_store=plan_store,
        account_journal=journal,
        lake_query=lake_query,
        reference_store=ref_store,
    )
    ledger_query = AccountLedgerQuery(journal=journal, lake_query=lake_query)

    app = create_openapi_app(include_debug=False)
    container = make_async_container(
        _TestSignalPlansProvider(
            plan_service=plan_service,
            sim_service=sim_service,
            ledger_query=ledger_query,
        )
    )
    setup_dishka(container, app)
    return TestClient(app), pool, journal


def _upsert_will_plan(client: TestClient) -> dict[str, object]:
    resp = client.post(
        "/api/v1/portfolio/signal-plans",
        json={
            "plan_id": "plan-will-700",
            "account_id": "manual-1",
            "signal_date": "2026-12-14",
            "basis_close_date": "2026-12-14",
            "earliest_executable_date": "2026-12-15",
            "instrument_id": 603501,
            "side": "sell",
            "planned_shares": 700,
            "plan_price": "106.90",
            "stop_price": "98.50",
            "target_price": "125.00",
            "risk_1r": "5880.00",
        },
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["data"]


@pytest.mark.integration
def test_openapi_mounts_all_12_n3a_operation_ids() -> None:
    """All 12 Stage N3A endpoints are mounted with exact required operation_ids."""
    app = create_openapi_app(include_debug=False)
    ops = {route.operation_id: path for path, route in iter_api_routes(app)}
    base = "/api/v1/portfolio"
    plan_base = f"{base}/signal-plans/{{plan_id}}"
    expected = {
        "portfolio_signals_batch_simulate": f"{base}/signals/batch-simulate",
        "portfolio_signals_preview_veto": f"{base}/signals/veto/preview",
        "portfolio_list_signal_plans": f"{base}/signal-plans",
        "portfolio_upsert_signal_plan": f"{base}/signal-plans",
        "portfolio_confirm_signal_plan_leg": f"{plan_base}/confirm",
        "portfolio_withdraw_signal_plan_confirm": f"{plan_base}/withdraw-confirm",
        "portfolio_book_signal_plan_leg": f"{plan_base}/book",
        "portfolio_undo_last_signal_plan_leg": f"{plan_base}/undo-last-leg",
        "portfolio_veto_signal_plan": f"{plan_base}/veto",
        "portfolio_unveto_signal_plan": f"{plan_base}/unveto",
        "portfolio_list_order_draft_batches": f"{base}/order-draft-batches",
        "portfolio_save_order_draft_batch": f"{base}/order-draft-batches",
    }
    for op_id, expected_path in expected.items():
        assert ops.get(op_id) == expected_path


@pytest.mark.integration
def test_withdraw_preserves_account_with_internal_space(tmp_path: Path) -> None:
    client, pool, _ = _make_client(tmp_path)
    try:
        api = "/api/v1/portfolio/signal-plans"
        plan = client.post(
            api,
            json={
                "plan_id": "space",
                "account_id": "manual A",
                "signal_date": "2026-06-05",
                "basis_close_date": "2026-06-04",
                "earliest_executable_date": "2026-06-05",
                "instrument_id": 688981,
                "side": "buy",
                "planned_shares": 200,
                "plan_price": "95.64",
            },
        )
        assert plan.status_code == 200, plan.text
        confirmed = client.post(
            api + "/space/confirm",
            json={
                "account_id": "manual A",
                "shares": 200,
                "price": "95.64",
                "executed_at": "10:10:00",
            },
        )
        assert confirmed.status_code == 200
        cleared = client.post(
            api + "/space/withdraw-confirm",
            json={
                "account_id": "manual A",
                "expected_plan_version": confirmed.json()["data"]["plan_version"],
            },
        )
        assert cleared.status_code == 200, cleared.text
        assert cleared.json()["data"]["plan"]["account_id"] == "manual A"
    finally:
        pool.close_all()


@pytest.mark.integration
def test_signal_plan_http_confirm_isolation_withdraw_veto_and_batches(
    tmp_path: Path,
) -> None:
    """HTTP test for upsert, list, confirm isolation (409), withdraw, veto, batches."""
    client, pool, journal = _make_client(tmp_path)
    try:
        d_plan = _upsert_will_plan(client)
        assert d_plan["plan_id"] == "plan-will-700"

        r_list = client.get(
            "/api/v1/portfolio/signal-plans",
            params={"account_id": "manual-1", "signal_date": "2026-12-14"},
        )
        assert r_list.status_code == 200
        assert len(r_list.json()["data"]["plans"]) == 1

        # Confirm 300 -> isolation rejects veto & undo (HTTP 409)
        r_conf = client.post(
            "/api/v1/portfolio/signal-plans/plan-will-700/confirm",
            json={"shares": 300, "price": "106.90", "executed_at": "10:15:00"},
        )
        assert r_conf.status_code == 200, r_conf.text
        assert r_conf.json()["data"]["progress"]["progress_label"] == "待登记 300 股"

        assert (
            client.post("/api/v1/portfolio/signal-plans/plan-will-700/veto").status_code
            == 409
        )
        assert (
            client.post(
                "/api/v1/portfolio/signal-plans/plan-will-700/undo-last-leg",
                json={"actor": "trader"},
            ).status_code
            == 409
        )

        # Withdraw confirmation -> zero Manual ledger writes
        events_before = len(journal.list_events("manual-1"))
        withdraw = "/api/v1/portfolio/signal-plans/plan-will-700/withdraw-confirm"
        version = r_conf.json()["data"]["plan_version"]
        assert client.post(withdraw).status_code == 422
        assert client.post(withdraw, json={"account_id": "manual-1"}).status_code == 422
        assert (
            client.post(withdraw, json={"expected_plan_version": version}).status_code
            == 422
        )
        assert (
            client.post(
                withdraw, json={"account_id": "  ", "expected_plan_version": version}
            ).status_code
            == 422
        )
        r_wd = client.post(
            withdraw, json={"account_id": "manual-1", "expected_plan_version": version}
        )
        assert r_wd.status_code == 200
        assert r_wd.json()["data"]["cleared_shares"] == 300
        assert r_wd.json()["data"]["plan"]["confirmed_pending"] is None
        assert len(journal.list_events("manual-1")) == events_before

        # Veto & Unveto while unconfirmed and unbooked
        r_veto = client.post("/api/v1/portfolio/signal-plans/plan-will-700/veto")
        assert r_veto.status_code == 200
        assert r_veto.json()["data"]["status"] == "vetoed"
        r_unveto = client.post("/api/v1/portfolio/signal-plans/plan-will-700/unveto")
        assert r_unveto.status_code == 200
        assert r_unveto.json()["data"]["status"] == "pending"

        # Missing plan returns 404
        assert (
            client.post("/api/v1/portfolio/signal-plans/missing-plan/veto").status_code
            == 404
        )

        # Order draft batches save (201) & list (200)
        r_save_batch = client.post(
            "/api/v1/portfolio/order-draft-batches",
            json={
                "batch_id": "batch-n3a-1",
                "account_id": "manual-1",
                "signal_date": "2026-12-14",
                "items": [{"plan_id": "plan-will-700", "shares": 200}],
                "cash_summary": {
                    "full_batch_cash": 72520.0,
                    "var_status": "uncomputed",
                },
            },
        )
        assert r_save_batch.status_code == 201, r_save_batch.text
        assert r_save_batch.json()["data"]["batch_id"] == "batch-n3a-1"

        r_list_batch = client.get(
            "/api/v1/portfolio/order-draft-batches",
            params={"account_id": "manual-1", "signal_date": "2026-12-14"},
        )
        assert r_list_batch.status_code == 200
        assert len(r_list_batch.json()["data"]["batches"]) == 1
    finally:
        pool.close_all()


@pytest.mark.integration
@pytest.mark.pit
@pytest.mark.parametrize(
    ("withdrawal", "ending", "shortfall"),
    [("208000", -19128, 19128), ("207999", -19127, 19127)],
)
def test_plan_pre_open_retains_its_cash_clock(
    tmp_path: Path, withdrawal: str, ending: int, shortfall: int
) -> None:
    client, pool, journal = _make_client(
        tmp_path,
        opening="250000",
        holding_price="60",
        opening_date="2026-06-01",
        holding_date="2026-06-04",
    )
    handler = ManualAccountCommandHandler(journal=journal, clock=lambda: _NOW)
    try:
        plan = client.post(
            "/api/v1/portfolio/signal-plans",
            json={
                "plan_id": "smic",
                "account_id": "manual-1",
                "signal_date": "2026-06-05",
                "basis_close_date": "2026-06-04",
                "earliest_executable_date": "2026-06-05",
                "instrument_id": 688981,
                "side": "buy",
                "planned_shares": 200,
                "plan_price": "95.64",
            },
        )
        assert plan.status_code == 200, plan.text
        item = {
            "plan_id": "smic",
            "expected_plan_version": plan.json()["data"]["plan_version"],
        }
        request = {
            "account_id": "manual-1",
            "as_of_date": "2026-06-05",
            "items": [item],
            "focus_plan_id": "smic",
        }
        endpoint = "/api/v1/portfolio/signals/batch-simulate"
        before = client.post(endpoint, json={**request, "phase": "PRE_OPEN"})
        assert before.status_code == 200, before.text
        original = before.json()["data"]
        assert original["starting_cash"] == 208000
        assert original["full_batch_cash"] == 188872
        assert original["phase"] == "PRE_OPEN"
        generation = original["lake_generation_id"]
        assert original["account_id"] == "manual-1"
        ledger = original["ledger_hash"]
        assert ledger
        assert (
            client.post(
                endpoint, json={**request, "lake_generation_id": generation + 1}
            ).status_code
            == 409
        )
        for day, kind, amount in [
            ("2026-06-05", AccountEventType.WITHDRAWAL, withdrawal),
            ("2026-06-06", AccountEventType.DEPOSIT, "500000"),
        ]:
            handler.record(
                RecordManualEventCommand(
                    account_id="manual-1",
                    event=ManualEventInput(
                        event_type=kind,
                        trade_date=day,
                        settlement_date=day,
                        idempotency_key=day,
                        actor="tester",
                        gross_amount=Decimal(amount),
                    ),
                )
            )
            events = journal.list_events("manual-1")
            pre = client.post(
                endpoint,
                json={**request, "phase": "PRE_OPEN", "lake_generation_id": generation},
            )
            assert pre.json()["data"] == original
            stale = client.post(
                endpoint,
                json={**request, "phase": "POST_CLOSE", "expected_ledger_hash": ledger},
            )
            assert stale.status_code == 409
            assert (
                client.post(
                    endpoint,
                    json={
                        **request,
                        "phase": "PRE_OPEN",
                        "expected_ledger_hash": ledger,
                    },
                ).json()["data"]
                == original
            )
            post = client.post(
                endpoint,
                json={
                    **request,
                    "phase": "POST_CLOSE",
                    "lake_generation_id": generation,
                },
            )
            assert post.status_code == 200, post.text
            result = post.json()["data"]
            assert result["starting_cash"] == 208000 - int(withdrawal)
            assert result["full_batch_cash"] == ending
            assert result["full_batch_shortfall_amount"] == shortfall
            assert result["lake_generation_id"] == generation
            assert result["phase"] == "POST_CLOSE"
            assert journal.list_events("manual-1") == events
    finally:
        pool.close_all()


@pytest.mark.integration
def test_no_delete_while_confirmation_is_pending(tmp_path: Path) -> None:
    client, pool, journal = _make_client(tmp_path)
    path = "/api/v1/portfolio/signal-plans/plan-will-700"
    try:
        old = _upsert_will_plan(client)
        events = journal.list_events("manual-1")
        confirmed = client.post(
            path + "/confirm",
            json={"shares": 300, "price": "60.00", "executed_at": "10:10:00"},
        ).json()["data"]
        current = {
            "account_id": "manual-1",
            "expected_plan_version": confirmed["plan_version"],
        }
        stale = client.delete(
            path, params={**current, "expected_plan_version": str(old["plan_version"])}
        )
        assert stale.status_code == 409
        assert stale.json()["error_code"] == "SIGNAL_PLAN_VERSION_CONFLICT"
        wrong = client.delete(path, params={**current, "account_id": "manual-2"})
        assert wrong.status_code == 409
        assert wrong.json()["error_code"] == "SIGNAL_PLAN_ACCOUNT_MISMATCH"
        for params in (current, {}):
            blocked = client.delete(path, params=params)
            assert blocked.status_code == 409
            assert blocked.json()["error_code"] == "CONFIRMED_PENDING_ALREADY_EXISTS"
        reopened = client.get(
            "/api/v1/portfolio/signal-plans", params={"account_id": "manual-1"}
        ).json()["data"]["plans"][0]
        assert reopened["confirmed_pending"]["shares"] == 300
        assert reopened["plan_version"] == confirmed["plan_version"]
        cleared = client.post(path + "/withdraw-confirm", json=current).json()["data"][
            "plan"
        ]
        assert client.delete(path, params=current).status_code == 409
        delete = client.delete(
            path, params={**current, "expected_plan_version": cleared["plan_version"]}
        )
        assert delete.status_code == 200
        assert delete.json()["data"]["deleted_id"] == old["plan_id"]
        assert journal.list_events("manual-1") == events
    finally:
        pool.close_all()


@pytest.mark.integration
def test_old_tab_cannot_withdraw_replacement_confirmation(tmp_path: Path) -> None:
    client, pool, journal = _make_client(tmp_path)
    path = "/api/v1/portfolio/signal-plans/plan-will-700"
    try:
        _upsert_will_plan(client)
        first = {"shares": 300, "price": "60.00", "executed_at": "10:10:00"}
        assert client.post(path + "/confirm", json=first).status_code == 200
        assert (
            client.post(path + "/book", json={"trade_date": "2026-12-15"}).status_code
            == 200
        )
        events = journal.list_events("manual-1")
        booked = client.delete(path)
        assert booked.status_code == 409
        assert booked.json()["error_code"] == "PLAN_HAS_BOOKED_LEGS"
        old = client.post(path + "/confirm", json=first).json()["data"]
        guard = {"account_id": "manual-1", "expected_plan_version": old["plan_version"]}
        assert client.post(path + "/withdraw-confirm", json=guard).status_code == 200
        latest = client.post(path + "/confirm", json={**first, "shares": 200}).json()[
            "data"
        ]
        for action in ("withdraw-confirm", "book", "veto", "confirm"):
            body = first if action == "confirm" else {}
            stale = client.post(f"{path}/{action}", json={**body, **guard})
            assert stale.status_code == 409, stale.text
            assert stale.json()["error_code"] == "SIGNAL_PLAN_VERSION_CONFLICT"
            wrong = client.post(
                f"{path}/{action}",
                json={
                    **body,
                    "account_id": "manual-2",
                    "expected_plan_version": latest["plan_version"],
                },
            )
            assert wrong.status_code == 409, wrong.text
            assert wrong.json()["error_code"] == "SIGNAL_PLAN_ACCOUNT_MISMATCH"
        for invalid in ("10:1", "25:15:00", "10:60:00", "", None):
            invalid_result = client.post(path + "/book", json={"executed_at": invalid})
            assert invalid_result.status_code == 422, invalid_result.text
        reopened = client.get(
            "/api/v1/portfolio/signal-plans", params={"account_id": "manual-1"}
        ).json()["data"]["plans"][0]
        assert reopened["confirmed_pending"]["shares"] == 200
        assert reopened["progress"]["booked_shares"] == 300
        assert reopened["plan_version"] == latest["plan_version"]
        assert journal.list_events("manual-1") == events
    finally:
        pool.close_all()


@pytest.mark.integration
@pytest.mark.parametrize(("initial", "cash"), [(300, "226000.00"), (400, "232000.00")])
def test_lost_undo_receipt_preserves_balance_and_first_leg(
    tmp_path: Path, initial: int, cash: str
) -> None:
    client, pool, journal = _make_client(
        tmp_path, opening="250000.00", holding_price="60.00"
    )
    path = "/api/v1/portfolio/signal-plans/plan-will-700"
    try:
        _upsert_will_plan(client)
        for shares, when in [(initial, "10:10:00"), (200, "10:20:00")]:
            confirm = client.post(
                path + "/confirm",
                json={"shares": shares, "price": "60.00", "executed_at": when},
            )
            assert confirm.status_code == 200, confirm.text
            book = client.post(path + "/book", json={"trade_date": "2026-12-15"})
            assert book.status_code == 200, book.text
            assert book.json()["data"]["plan"]["progress"]["booked_shares"] == (
                initial if shares == initial else initial + 200
            )
        expected = None
        for _ in range(2):
            result = client.post(
                path + "/undo-last-leg",
                json={"trade_date": "2026-12-15"},
                headers={"Idempotency-Key": "same-reversal"},
            )
            assert result.status_code == 200, result.text
            undo = result.json()["data"]
            event = undo["reversed_leg"]["reversal_entry_id"]
            assert event
            assert expected is None or event == expected
            expected = event
            assert undo["plan"]["progress"]["booked_shares"] == initial
            ledger = client.get(
                "/api/v1/portfolio/accounts/manual-1/ledger",
                params={"as_of_date": "2026-12-15"},
            ).json()["data"]
            assert Decimal(str(ledger["snapshot"]["cash"]["available"])) == Decimal(
                cash
            )
            assert len(journal.list_events("manual-1")) == 5
    finally:
        pool.close_all()


@pytest.mark.integration
def test_signal_plan_http_book_two_legs_and_immutable_reversal_undo(
    tmp_path: Path,
) -> None:
    """HTTP test for booking 400 + 200, undoing leg 2 via REVERSAL, checking ledger."""
    client, pool, _journal = _make_client(tmp_path)
    try:
        _upsert_will_plan(client)

        assert (
            client.post(
                "/api/v1/portfolio/signal-plans/plan-will-700/confirm",
                json={"shares": 400, "price": "106.90", "executed_at": "10:15:00"},
            ).status_code
            == 200
        )
        r_book1 = client.post(
            "/api/v1/portfolio/signal-plans/plan-will-700/book",
            json={"actor": "trader", "trade_date": "2026-12-15"},
        )
        assert r_book1.status_code == 200, r_book1.text
        assert (
            r_book1.json()["data"]["plan"]["progress"]["progress_label"]
            == "已登记 400 / 700 股 · 余 300 股"
        )

        assert (
            client.post(
                "/api/v1/portfolio/signal-plans/plan-will-700/confirm",
                json={"shares": 200, "price": "107.20", "executed_at": "10:25:00"},
            ).status_code
            == 200
        )
        assert (
            client.post(
                "/api/v1/portfolio/signal-plans/plan-will-700/book",
                json={"actor": "trader", "trade_date": "2026-12-15"},
            ).status_code
            == 200
        )

        r_undo = client.post(
            "/api/v1/portfolio/signal-plans/plan-will-700/undo-last-leg",
            json={"actor": "trader", "note": "undo leg 2"},
        )
        assert r_undo.status_code == 200, r_undo.text
        undo_data = r_undo.json()["data"]
        assert undo_data["reversed_leg"]["status"] == "reversed"
        assert undo_data["reversed_leg"]["reversal_entry_id"] is not None
        assert undo_data["restored_draft"]["shares"] == 200
        assert undo_data["restored_draft"]["executed_at"] == "10:25:00"
        assert (
            undo_data["plan"]["progress"]["progress_label"]
            == "已登记 400 / 700 股 · 余 300 股"
        )

        r_ledger = client.get(
            "/api/v1/portfolio/accounts/manual-1/ledger",
            params={"as_of_date": "2026-12-15"},
        )
        assert r_ledger.status_code == 200
        assert r_ledger.json()["data"]["events"][-1]["event_type"] == "reversal"
    finally:
        pool.close_all()


@pytest.mark.integration
def test_batch_simulate_and_veto_preview_http_endpoints(tmp_path: Path) -> None:
    """ASGI HTTP test for batch-simulate (300+400, 1.0012%, uncomputed) & veto."""
    client, pool, _journal = _make_client(tmp_path)
    try:
        buys = [
            {
                "instrument_id": 688981,
                "ticker": "688981.SH",
                "name": "中芯国际",
                "side": "buy",
                "planned_shares": 1000,
                "remaining_unconfirmed_shares": 1000,
                "plan_price": 95.64,
                "stop_price": 85.628,
                "industry": "电子",
            },
            {
                "instrument_id": 600519,
                "ticker": "600519.SH",
                "name": "贵州茅台",
                "side": "buy",
                "planned_shares": 100,
                "remaining_unconfirmed_shares": 100,
                "plan_price": 1597.08,
                "stop_price": 1550.0,
                "industry": "食品饮料",
            },
        ]
        # 95,640 + 159,708 = 255,348 V15 total buys (hypothetical, plan_id=None)
        r_sim = client.post(
            "/api/v1/portfolio/signals/batch-simulate",
            json={
                "starting_cash": 253038.0,
                "total_equity": 1000000.0,
                "holdings": [
                    {
                        "instrument_id": 603501,
                        "market_value": 295360.0,
                        "industry": "电子",
                    }
                ],
                "items": [
                    *buys,
                    {
                        "instrument_id": 603501,
                        "ticker": "603501.SH",
                        "name": "韦尔股份",
                        "side": "sell",
                        "planned_shares": 700,
                        "confirmed_pending_shares": 300,
                        "confirmed_pending_price": 106.90,
                        "remaining_unconfirmed_shares": 400,
                        "plan_price": 106.90,
                        "industry": "电子",
                    },
                ],
                "focus_instrument_id": 603501,
            },
        )
        assert r_sim.status_code == 200, r_sim.text
        data = r_sim.json()["data"]
        assert data["var_status"] == "uncomputed"
        assert data["stress_status"] == "uncomputed"
        assert data["full_batch_cash"] == pytest.approx(72520.0, abs=0.01)
        assert data["baseline_confirmed_cash"] == pytest.approx(285108.0, abs=0.01)

        will_opt = next(
            o
            for o in data["leave_one_out_cash_options"]
            if o["instrument_id"] == 603501
        )
        assert data["buys_first_cash"] == -2310.0
        assert will_opt["fixed_cash_delta"] == 32070.0
        assert will_opt["removable_shares"] == 400
        assert will_opt["cash_after_removing"] == pytest.approx(29760.0, abs=0.01)
        assert will_opt["is_shortfall"] is False

        smic_risk = next(
            r for r in data["single_position_risks"] if r["instrument_id"] == 688981
        )
        assert smic_risk["risk_1r_rate"] == pytest.approx(0.010012, abs=1e-7)
        assert float(smic_risk["risk_1r_excess_cny"]) == pytest.approx(12.0, abs=0.01)
        assert smic_risk["exceeds_1r_budget"] is True

        cmp = data["same_origin_comparison"]
        assert cmp["mutually_exclusive"] is True
        assert cmp["this_leg_scenario"]["ending_cash"] == pytest.approx(
            285108.0, abs=0.01
        )
        assert cmp["whole_plan_scenario"]["ending_cash"] == pytest.approx(
            327868.0, abs=0.01
        )

        # Veto preview not_in_batch -> batch_cash_delta == 0.0
        r_vp = client.post(
            "/api/v1/portfolio/signals/veto/preview",
            json={
                "mode": "not_in_batch",
                "starting_cash": 200000.0,
                "total_equity": 1000000.0,
                "holdings": [],
                "target": buys[0],
                "batch_items": [buys[1]],
            },
        )
        assert r_vp.status_code == 200, r_vp.text
        vp = r_vp.json()["data"]
        assert vp["mode"] == "not_in_batch"
        assert vp["batch_cash_delta"] == 0.0
        assert vp["industry_weight_after"] is not None
        assert vp["conflict_count_delta"] == 0
        assert vp["standalone_cash_delta"] == pytest.approx(95640.0, abs=0.01)
        assert vp["var_status"] == "uncomputed"
    finally:
        pool.close_all()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_real_app_container_resolves_signal_plan_services(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Composition root resolves SignalExecutionPlanService & SimulationService."""
    monkeypatch.setenv("DITTO_STATE_ROOT", str(tmp_path / "state"))
    monkeypatch.setenv("DITTO_CONFIG_ROOT", str(tmp_path / "config"))
    monkeypatch.setenv("DITTO_CACHE_ROOT", str(tmp_path / "cache"))
    monkeypatch.setenv("DITTO_ENV", "testing")
    (tmp_path / "config").mkdir(parents=True, exist_ok=True)

    container = make_async_app_container()
    try:
        plan_svc = await container.get(SignalExecutionPlanService)
        sim_svc = await container.get(SignalBatchSimulationService)
        assert isinstance(plan_svc, SignalExecutionPlanService)
        assert isinstance(sim_svc, SignalBatchSimulationService)
        assert plan_svc.list_plans() == ()
    finally:
        await container.close()


@pytest.mark.integration
def test_signal_plan_book_and_undo_failure_roll_back_ledger_atomically(
    tmp_path: Path,
) -> None:
    """Regression (#2): injected save_plan failure leaves zero orphan ledger entries."""
    from ditto_application.processes.portfolio.signal_plans import (
        BookConfirmedLegCommand,
        ConfirmLegCommand,
        UndoLastBookedLegCommand,
        UpsertSignalPlanCommand,
    )

    pool = SQLitePool(str(tmp_path / "atomic.sqlite"))
    try:
        initialize_workstation_storage(pool)
        client = SQLiteClient(pool)
        journal = SqliteAccountEventJournal(client, ensure_schema=False)

        CreateAccountHandler(journal=journal).handle(
            CreateAccountCommand.manual(
                account_id="manual-1",
                name="Primary Manual",
                opened_at=datetime(2026, 1, 1, 0, 0, tzinfo=UTC),
            )
        )
        manual_handler = ManualAccountCommandHandler(
            journal=journal, clock=lambda: _NOW
        )
        manual_handler.record(
            RecordManualEventCommand(
                account_id="manual-1",
                event=ManualEventInput(
                    event_type=AccountEventType.OPENING_CASH,
                    trade_date="2026-12-10",
                    settlement_date="2026-12-10",
                    idempotency_key="open-cash",
                    actor="tester",
                    gross_amount=Decimal("200000.00"),
                ),
            )
        )
        manual_handler.record(
            RecordManualEventCommand(
                account_id="manual-1",
                event=ManualEventInput(
                    event_type=AccountEventType.BUY,
                    trade_date="2026-12-11",
                    settlement_date="2026-12-11",
                    idempotency_key="seed-will",
                    actor="tester",
                    instrument_id=InstrumentId(603501),
                    quantity=Decimal("700"),
                    price=Decimal("100.00"),
                    executed_at="10:00:00",
                ),
            )
        )
        adapter = ManualAccountCommandLedgerAdapter(manual_handler, journal=journal)

        fail_next_save = [False]

        class _FlakyPlanStore(SqliteSignalExecutionPlanStore):
            def save_plan(self, plan, *, expected_version=None):
                if fail_next_save[0]:
                    fail_next_save[0] = False
                    raise RuntimeError("simulated crash during save_plan")
                return super().save_plan(plan, expected_version=expected_version)

        flaky_store = _FlakyPlanStore(client, ensure_schema=False)
        svc = SignalExecutionPlanService(
            store=flaky_store,
            manual_ledger=adapter,
            clock=lambda: _NOW,
        )
        svc.upsert_plan(
            UpsertSignalPlanCommand(
                plan_id="plan-atomic",
                account_id="manual-1",
                signal_date="2026-12-14",
                basis_close_date="2026-12-14",
                earliest_executable_date="2026-12-15",
                instrument_id=603501,
                side="sell",
                planned_shares=700,
                plan_price=Decimal("106.90"),
            )
        )
        svc.confirm_leg(
            ConfirmLegCommand(
                plan_id="plan-atomic",
                shares=400,
                price=Decimal("106.90"),
                executed_at="10:15:00",
            )
        )

        # 1. Inject failure during book_confirmed_leg -> ZERO new account_events!
        events_before = len(journal.list_events("manual-1"))
        fail_next_save[0] = True
        with pytest.raises(RuntimeError, match="simulated crash"):
            svc.book_confirmed_leg(
                BookConfirmedLegCommand(
                    plan_id="plan-atomic",
                    actor="trader",
                    trade_date="2026-12-15",
                )
            )
        assert len(journal.list_events("manual-1")) == events_before
        assert svc.get_plan("plan-atomic").plan.confirmed_pending is not None

        # Retry book cleanly succeeds with deterministic key
        booked = svc.book_confirmed_leg(
            BookConfirmedLegCommand(
                plan_id="plan-atomic",
                actor="trader",
                trade_date="2026-12-15",
            )
        )
        assert booked.progress.booked_shares == 400
        assert len(journal.list_events("manual-1")) == events_before + 1

        # 2. Inject failure during undo_last_booked_leg -> ZERO orphan REVERSAL!
        events_after_book = len(journal.list_events("manual-1"))
        fail_next_save[0] = True
        with pytest.raises(RuntimeError, match="simulated crash"):
            svc.undo_last_booked_leg(
                UndoLastBookedLegCommand(plan_id="plan-atomic", actor="trader")
            )
        assert len(journal.list_events("manual-1")) == events_after_book
        assert svc.get_plan("plan-atomic").plan.legs[0].status == "active"
    finally:
        pool.close_all()


def _seed_manual_holding_for_plan_race(
    journal: SqliteAccountEventJournal,
) -> ManualAccountCommandHandler:
    CreateAccountHandler(journal=journal).handle(
        CreateAccountCommand.manual(
            account_id="manual-1",
            name="Primary Manual",
            opened_at=datetime(2026, 1, 1, 0, 0, tzinfo=UTC),
        )
    )
    manual_handler = ManualAccountCommandHandler(journal=journal, clock=lambda: _NOW)
    manual_handler.record(
        RecordManualEventCommand(
            account_id="manual-1",
            event=ManualEventInput(
                event_type=AccountEventType.OPENING_CASH,
                trade_date="2026-12-10",
                settlement_date="2026-12-10",
                idempotency_key="open-cash",
                actor="tester",
                gross_amount=Decimal("200000.00"),
            ),
        )
    )
    manual_handler.record(
        RecordManualEventCommand(
            account_id="manual-1",
            event=ManualEventInput(
                event_type=AccountEventType.BUY,
                trade_date="2026-12-11",
                settlement_date="2026-12-11",
                idempotency_key="seed-will",
                actor="tester",
                instrument_id=InstrumentId(603501),
                quantity=Decimal("700"),
                price=Decimal("100.00"),
                executed_at="10:00:00",
            ),
        )
    )
    return manual_handler


class _BarrierPlanStore(SqliteSignalExecutionPlanStore):
    def __init__(self, client: SQLiteClient) -> None:
        super().__init__(client, ensure_schema=False)
        import threading

        self.barrier = threading.Barrier(2, timeout=5.0)
        self.undo_done = threading.Event()
        self.active = False

    def get_plan(self, plan_id: str):
        import threading

        res = super().get_plan(plan_id)
        if self.active:
            self.barrier.wait()
            if threading.current_thread().name == "confirm-thread":
                self.undo_done.wait(timeout=5.0)
        return res


@pytest.mark.integration
def test_signal_plan_concurrent_confirm_and_undo_prevents_leg_resurrection(
    tmp_path: Path,
) -> None:
    """Regression (#2): concurrent confirm vs undo fails stale writer with conflict."""
    import threading

    from ditto_application.exceptions import AppConflictError
    from ditto_application.processes.portfolio.signal_plans import (
        BookConfirmedLegCommand,
        ConfirmLegCommand,
        UndoLastBookedLegCommand,
        UpsertSignalPlanCommand,
    )

    pool = SQLitePool(str(tmp_path / "race.sqlite"))
    try:
        initialize_workstation_storage(pool)
        client = SQLiteClient(pool)
        journal = SqliteAccountEventJournal(client, ensure_schema=False)
        manual_handler = _seed_manual_holding_for_plan_race(journal)
        barrier_store = _BarrierPlanStore(client)
        svc = SignalExecutionPlanService(
            store=barrier_store,
            manual_ledger=ManualAccountCommandLedgerAdapter(
                manual_handler, journal=journal
            ),
            clock=lambda: _NOW,
        )
        svc.upsert_plan(
            UpsertSignalPlanCommand(
                plan_id="plan-race",
                account_id="manual-1",
                signal_date="2026-12-14",
                basis_close_date="2026-12-14",
                earliest_executable_date="2026-12-15",
                instrument_id=603501,
                side="sell",
                planned_shares=700,
                plan_price=Decimal("106.90"),
            )
        )
        svc.confirm_leg(
            ConfirmLegCommand(
                plan_id="plan-race",
                shares=400,
                price=Decimal("106.90"),
                executed_at="10:15:00",
            )
        )
        svc.book_confirmed_leg(
            BookConfirmedLegCommand(
                plan_id="plan-race",
                actor="trader",
                trade_date="2026-12-15",
            )
        )

        barrier_store.active = True
        outcomes: dict[str, object] = {}

        def _run_undo() -> None:
            try:
                outcomes["undo"] = svc.undo_last_booked_leg(
                    UndoLastBookedLegCommand(plan_id="plan-race", actor="trader")
                )
            except BaseException as exc:
                outcomes["undo"] = exc
            finally:
                barrier_store.undo_done.set()

        def _run_confirm() -> None:
            try:
                outcomes["confirm"] = svc.confirm_leg(
                    ConfirmLegCommand(
                        plan_id="plan-race",
                        shares=200,
                        price=Decimal("107.00"),
                        executed_at="10:20:00",
                    )
                )
            except BaseException as exc:
                outcomes["confirm"] = exc

        t_undo = threading.Thread(target=_run_undo, name="undo-thread")
        t_conf = threading.Thread(target=_run_confirm, name="confirm-thread")
        t_undo.start()
        t_conf.start()
        t_undo.join(timeout=10.0)
        t_conf.join(timeout=10.0)

        barrier_store.active = False
        assert not isinstance(outcomes["undo"], BaseException), outcomes["undo"]
        assert isinstance(outcomes["confirm"], AppConflictError)

        final_plan = svc.get_plan("plan-race").plan
        assert final_plan.legs[0].status == "reversed"
        assert final_plan.legs[0].reversal_entry_id is not None
        assert final_plan.confirmed_pending is None
    finally:
        pool.close_all()


@pytest.mark.integration
@pytest.mark.parametrize("bad_account", ["ALL_MANUAL", "all_manual", "  ALL_MANUAL  "])
def test_signal_plan_http_rejects_all_manual_writes(
    tmp_path: Path,
    bad_account: str,
) -> None:
    """Regression (#13 / C2): ALL_MANUAL write attempts fail closed with 422."""
    client, pool, _journal = _make_client(tmp_path)
    try:
        r_plan = client.post(
            "/api/v1/portfolio/signal-plans",
            json={
                "plan_id": "plan-virtual",
                "account_id": bad_account,
                "signal_date": "2026-12-14",
                "basis_close_date": "2026-12-14",
                "earliest_executable_date": "2026-12-15",
                "instrument_id": 603501,
                "side": "sell",
                "planned_shares": 100,
                "plan_price": "106.90",
            },
        )
        assert r_plan.status_code == 422, r_plan.text
        assert r_plan.json()["error_code"] == "CONSOLIDATED_ACCOUNT_READ_ONLY"

        r_batch = client.post(
            "/api/v1/portfolio/order-draft-batches",
            json={
                "batch_id": "batch-virtual",
                "account_id": bad_account,
                "signal_date": "2026-12-14",
                "items": [],
                "cash_summary": {},
            },
        )
        assert r_batch.status_code == 422, r_batch.text
        assert r_batch.json()["error_code"] == "CONSOLIDATED_ACCOUNT_READ_ONLY"

        # R02/R09: invalid plan_id must NEVER fall back to custom qty/price scenario
        r_missing = client.post(
            "/api/v1/portfolio/signals/batch-simulate",
            json={
                "starting_cash": 100000.0,
                "total_equity": 100000.0,
                "items": [
                    {
                        "plan_id": "plan-does-not-exist",
                        "instrument_id": 603501,
                        "ticker": "603501.SH",
                        "name": "韦尔股份",
                        "side": "buy",
                        "planned_shares": 100,
                        "plan_price": 100.0,
                    }
                ],
            },
        )
        assert r_missing.status_code == 404, r_missing.text
    finally:
        pool.close_all()


@pytest.mark.integration
def test_signal_plan_leg_idempotency_guards_and_target_leg_errors(
    tmp_path: Path,
) -> None:
    """Cover booked/reversal idempotency replay, mismatch, guard, & leg errors."""
    client, pool, _journal = _make_client(tmp_path)
    try:
        _upsert_will_plan(client)

        # Account mismatch & version conflict on confirm
        r_wrong_acct = client.post(
            "/api/v1/portfolio/signal-plans/plan-will-700/confirm",
            json={
                "account_id": "manual-other",
                "shares": 300,
                "price": "106.90",
                "executed_at": "10:15:00",
            },
        )
        assert r_wrong_acct.status_code == 409
        assert r_wrong_acct.json()["error_code"] == "SIGNAL_PLAN_ACCOUNT_MISMATCH"

        r_stale_ver = client.post(
            "/api/v1/portfolio/signal-plans/plan-will-700/confirm",
            json={
                "expected_plan_version": 999,
                "shares": 300,
                "price": "106.90",
                "executed_at": "10:15:00",
            },
        )
        assert r_stale_ver.status_code == 409
        assert r_stale_ver.json()["error_code"] == "SIGNAL_PLAN_VERSION_CONFLICT"

        # Confirm & book leg 1 (300 shares)
        r_c1 = client.post(
            "/api/v1/portfolio/signal-plans/plan-will-700/confirm",
            json={"shares": 300, "price": "106.90", "executed_at": "10:15:00"},
        )
        assert r_c1.status_code == 200, r_c1.text
        book_payload = {
            "actor": "trader",
            "trade_date": "2026-12-15",
            "fees": "5.00",
            "tax": "10.00",
            "executed_at": "10:16:00",
            "note": "leg one",
            "external_reference": "ext-leg-1",
        }
        book_headers = {"Idempotency-Key": "idem-book-1"}
        r_b1 = client.post(
            "/api/v1/portfolio/signal-plans/plan-will-700/book",
            json=book_payload,
            headers=book_headers,
        )
        assert r_b1.status_code == 200, r_b1.text
        leg1_id = r_b1.json()["data"]["booked_leg"]["leg_id"]

        # Exact idempotent replay succeeds with same leg
        r_b1_replay = client.post(
            "/api/v1/portfolio/signal-plans/plan-will-700/book",
            json=book_payload,
            headers=book_headers,
        )
        assert r_b1_replay.status_code == 200, r_b1_replay.text
        assert r_b1_replay.json()["data"]["booked_leg"]["leg_id"] == leg1_id

        # Payload mismatches on fees/tax/trade_date/note/ext/executed_at -> 409
        for field, bad_val in (
            ("executed_at", "10:20:00"),
            ("fees", "9.00"),
            ("tax", "12.00"),
            ("trade_date", "2026-12-16"),
            ("note", "tampered"),
            ("external_reference", "ext-other"),
        ):
            r_bad = client.post(
                "/api/v1/portfolio/signal-plans/plan-will-700/book",
                json={**book_payload, field: bad_val},
                headers=book_headers,
            )
            assert r_bad.status_code == 409, f"{field}: {r_bad.text}"
            assert r_bad.json()["error_code"] == "IDEMPOTENCY_PAYLOAD_MISMATCH"

        # Confirm & book leg 2 (200 shares)
        r_c2 = client.post(
            "/api/v1/portfolio/signal-plans/plan-will-700/confirm",
            json={"shares": 200, "price": "107.00", "executed_at": "10:25:00"},
        )
        assert r_c2.status_code == 200, r_c2.text
        r_b2 = client.post(
            "/api/v1/portfolio/signal-plans/plan-will-700/book",
            json={"actor": "trader", "trade_date": "2026-12-15"},
        )
        assert r_b2.status_code == 200, r_b2.text
        leg2_id = r_b2.json()["data"]["booked_leg"]["leg_id"]

        # target_leg_id not found & non-tail reversal errors
        r_nf = client.post(
            "/api/v1/portfolio/signal-plans/plan-will-700/undo-last-leg",
            json={"actor": "trader", "target_leg_id": "plan-will-700:leg:999"},
        )
        assert r_nf.status_code == 404
        assert "fill leg not found" in r_nf.json()["detail"]

        r_nt = client.post(
            "/api/v1/portfolio/signal-plans/plan-will-700/undo-last-leg",
            json={"actor": "trader", "target_leg_id": leg1_id},
        )
        assert r_nt.status_code == 409
        assert r_nt.json()["error_code"] == "NON_TAIL_LEG_REVERSAL"

        # Reversal replay & mismatches using explicit Idempotency-Key header
        undo_payload = {
            "actor": "trader",
            "target_leg_id": leg2_id,
            "trade_date": "2026-12-15",
            "note": "undo leg 2",
        }
        undo_headers = {"Idempotency-Key": "idem-undo-2"}
        r_u2 = client.post(
            "/api/v1/portfolio/signal-plans/plan-will-700/undo-last-leg",
            json=undo_payload,
            headers=undo_headers,
        )
        assert r_u2.status_code == 200, r_u2.text

        r_u2_replay = client.post(
            "/api/v1/portfolio/signal-plans/plan-will-700/undo-last-leg",
            json=undo_payload,
            headers=undo_headers,
        )
        assert r_u2_replay.status_code == 200, r_u2_replay.text

        for field, bad_val in (
            ("target_leg_id", leg1_id),
            ("trade_date", "2026-12-16"),
            ("note", "different undo note"),
        ):
            r_ubad = client.post(
                "/api/v1/portfolio/signal-plans/plan-will-700/undo-last-leg",
                json={**undo_payload, field: bad_val},
                headers=undo_headers,
            )
            assert r_ubad.status_code == 409, f"{field}: {r_ubad.text}"
            assert r_ubad.json()["error_code"] == "IDEMPOTENCY_PAYLOAD_MISMATCH"

        # Already reversed leg error with fresh key
        r_rev = client.post(
            "/api/v1/portfolio/signal-plans/plan-will-700/undo-last-leg",
            json={"actor": "trader", "target_leg_id": leg2_id},
        )
        assert r_rev.status_code == 409
        assert r_rev.json()["error_code"] == "FILL_LEG_ALREADY_REVERSED"

        # Using booked leg idempotency key on undo -> foreign key mismatch
        r_foreign = client.post(
            "/api/v1/portfolio/signal-plans/plan-will-700/undo-last-leg",
            json={"actor": "trader"},
            headers=book_headers,
        )
        assert r_foreign.status_code == 409
        assert r_foreign.json()["error_code"] == "IDEMPOTENCY_PAYLOAD_MISMATCH"

        # Stop remaining shares cleanly (covers route lines 268/277 & service 680-695)
        r_stop = client.post(
            "/api/v1/portfolio/signal-plans/plan-will-700/stop-remaining",
            json={"reason": "manual stop remaining", "account_id": "manual-1"},
        )
        assert r_stop.status_code == 200, r_stop.text
        stopped_data = r_stop.json()["data"]
        assert stopped_data["stopped_remaining_shares"] == 400
        assert stopped_data["stopped_remaining_reason"] == "manual stop remaining"
        assert stopped_data["progress"]["remaining_shares"] == 400
        undo = client.post(
            "/api/v1/portfolio/signal-plans/plan-will-700/undo-last-leg",
            json={
                **undo_payload,
                "target_leg_id": leg1_id,
                "note": "Undo only the executed leg",
            },
            headers={"Idempotency-Key": "undo-after-stop"},
        )
        assert undo.status_code == 200, undo.text
        sim = client.post(
            "/api/v1/portfolio/signals/batch-simulate",
            json={
                "account_id": "manual-1",
                "as_of_date": "2026-12-15",
                "phase": "POST_CLOSE",
                "focus_plan_id": "plan-will-700",
                "items": [{"plan_id": "plan-will-700", "instrument_id": 603501}],
            },
        )
        assert sim.status_code == 200, sim.text
        data = sim.json()["data"]
        assert data["same_origin_comparison"]["whole_plan_scenario"]["shares"] == 300
        assert data["leave_one_out_cash_options"][0]["removable_shares"] == 300
        stale = client.post(
            "/api/v1/portfolio/signals/batch-simulate",
            json={
                "account_id": "manual-1",
                "as_of_date": "2026-12-15",
                "phase": "POST_CLOSE",
                "items": [
                    {
                        "plan_id": "plan-will-700",
                        "instrument_id": 603501,
                        "expected_stopped_shares": 0,
                    }
                ],
            },
        )
        assert stale.status_code == 409, stale.text
        assert data["full_batch_cash"] == pytest.approx(
            data["starting_cash"] + 300 * 106.90
        )
    finally:
        pool.close_all()


@pytest.mark.integration
def test_batch_simulate_account_guards_identity_and_sellable_checks(
    tmp_path: Path,
) -> None:
    """Cover batch-simulate C1 base override, identity & sellable checks."""
    from datetime import date
    from unittest.mock import Mock

    from ditto_application.commands.signals import (
        DeleteSignalVetoCommand,
        SignalVetoCommandHandler,
    )
    from ditto_application.exceptions import AppCommandError

    client, pool, journal = _make_client(tmp_path)
    try:
        _upsert_will_plan(client)

        CreateAccountHandler(journal=journal).handle(
            CreateAccountCommand.manual(
                account_id="manual-empty",
                name="Empty Manual",
                opened_at=datetime(2026, 1, 1, 0, 0, tzinfo=UTC),
            )
        )
        CreateAccountHandler(journal=journal).handle(
            CreateAccountCommand.manual(
                account_id="manual-2",
                name="Second Manual",
                opened_at=datetime(2026, 1, 1, 0, 0, tzinfo=UTC),
            )
        )
        ManualAccountCommandHandler(journal=journal, clock=lambda: _NOW).record(
            RecordManualEventCommand(
                account_id="manual-2",
                event=ManualEventInput(
                    event_type=AccountEventType.OPENING_CASH,
                    trade_date="2026-12-10",
                    settlement_date="2026-12-10",
                    idempotency_key="open-cash-2",
                    actor="tester",
                    gross_amount=Decimal("100000.00"),
                ),
            )
        )

        plan_item = {
            "plan_id": "plan-will-700",
            "instrument_id": 603501,
            "ticker": "603501.SH",
            "name": "韦尔股份",
            "side": "sell",
            "planned_shares": 700,
            "plan_price": 106.90,
        }

        # Empty account rejected (ACCOUNT_UNFUNDED)
        r_empty = client.post(
            "/api/v1/portfolio/signals/batch-simulate",
            json={"account_id": "manual-empty", "items": [plan_item]},
        )
        assert r_empty.status_code == 422, r_empty.text
        assert r_empty.json()["error_code"] == "ACCOUNT_UNFUNDED"

        # Holdings & starting_cash_includes_booked overrides forbidden in account mode
        r_hold = client.post(
            "/api/v1/portfolio/signals/batch-simulate",
            json={
                "account_id": "manual-1",
                "holdings": [{"instrument_id": 603501, "market_value": 10000.0}],
                "items": [],
            },
        )
        assert r_hold.status_code == 409, r_hold.text
        assert r_hold.json()["error_code"] == "ACCOUNT_BASE_OVERRIDE_FORBIDDEN"

        r_inc = client.post(
            "/api/v1/portfolio/signals/batch-simulate",
            json={
                "account_id": "manual-1",
                "starting_cash_includes_booked": True,
                "items": [],
            },
        )
        assert r_inc.status_code == 409, r_inc.text
        assert r_inc.json()["error_code"] == "ACCOUNT_BASE_OVERRIDE_FORBIDDEN"

        # Plan item identity checks: missing/wrong account, version, iid, side
        r_no_acct = client.post(
            "/api/v1/portfolio/signals/batch-simulate",
            json={
                "starting_cash": 100000.0,
                "total_equity": 100000.0,
                "items": [plan_item],
            },
        )
        assert r_no_acct.status_code == 409, r_no_acct.text
        assert r_no_acct.json()["error_code"] == "SIGNAL_PLAN_ACCOUNT_MISMATCH"

        r_wrong_acct = client.post(
            "/api/v1/portfolio/signals/batch-simulate",
            json={"account_id": "manual-2", "items": [plan_item]},
        )
        assert r_wrong_acct.status_code == 409, r_wrong_acct.text
        assert r_wrong_acct.json()["error_code"] == "SIGNAL_PLAN_ACCOUNT_MISMATCH"

        r_ver = client.post(
            "/api/v1/portfolio/signals/batch-simulate",
            json={
                "account_id": "manual-1",
                "items": [{**plan_item, "expected_plan_version": 999}],
            },
        )
        assert r_ver.status_code == 409, r_ver.text
        assert r_ver.json()["error_code"] == "SIGNAL_PLAN_VERSION_CONFLICT"

        r_iid = client.post(
            "/api/v1/portfolio/signals/batch-simulate",
            json={
                "account_id": "manual-1",
                "items": [{**plan_item, "instrument_id": 688981}],
            },
        )
        assert r_iid.status_code == 409, r_iid.text
        assert r_iid.json()["error_code"] == "SIGNAL_PLAN_IDENTITY_CONFLICT"

        r_side = client.post(
            "/api/v1/portfolio/signals/batch-simulate",
            json={
                "account_id": "manual-1",
                "items": [{**plan_item, "side": "buy"}],
            },
        )
        assert r_side.status_code == 409, r_side.text
        assert r_side.json()["error_code"] == "SIGNAL_PLAN_IDENTITY_CONFLICT"

        # Sellable availability: before exec date (total) vs on exec date (sellable)
        for day_iso in ("2026-12-14", "2026-12-15"):
            r_ok = client.post(
                "/api/v1/portfolio/signals/batch-simulate",
                json={
                    "account_id": "manual-1",
                    "as_of_date": day_iso,
                    "phase": "POST_CLOSE",
                    "items": [plan_item],
                },
            )
            assert r_ok.status_code == 200, f"{day_iso}: {r_ok.text}"

        # Unheld sell plan rejected with INSUFFICIENT_SELLABLE_POSITION
        r_unheld_plan = client.post(
            "/api/v1/portfolio/signal-plans",
            json={
                "plan_id": "plan-unheld-sell",
                "account_id": "manual-1",
                "signal_date": "2026-12-14",
                "basis_close_date": "2026-12-14",
                "earliest_executable_date": "2026-12-15",
                "instrument_id": 688981,
                "side": "sell",
                "planned_shares": 200,
                "plan_price": "50.00",
            },
        )
        assert r_unheld_plan.status_code == 200, r_unheld_plan.text
        r_insuff = client.post(
            "/api/v1/portfolio/signals/batch-simulate",
            json={
                "account_id": "manual-1",
                "as_of_date": "2026-12-15",
                "phase": "POST_CLOSE",
                "items": [
                    {
                        "plan_id": "plan-unheld-sell",
                        "instrument_id": 688981,
                        "ticker": "688981.SH",
                        "name": "中芯国际",
                        "side": "sell",
                        "planned_shares": 200,
                        "plan_price": 50.0,
                    }
                ],
            },
        )
        assert r_insuff.status_code == 409, r_insuff.text
        assert r_insuff.json()["error_code"] == "INSUFFICIENT_SELLABLE_POSITION"

        # SignalVetoCommandHandler.delete rejects ALL_MANUAL, delegates scoped deletes
        veto_store = Mock()
        veto_store.delete_signal_vetoes.return_value = 1
        veto_handler = SignalVetoCommandHandler(veto_store=veto_store)
        with pytest.raises(AppCommandError, match="ALL_MANUAL"):
            veto_handler.delete(
                DeleteSignalVetoCommand(
                    signal_date=date(2026, 12, 14),
                    instrument_id=603501,
                    signal_id="sig-1",
                    strategy_id="strat-1",
                    account_id="ALL_MANUAL",
                )
            )
        deleted = veto_handler.delete(
            DeleteSignalVetoCommand(
                signal_date=date(2026, 12, 14),
                instrument_id=603501,
                signal_id="sig-1",
                strategy_id="strat-1",
                account_id="manual-1",
            )
        )
        assert deleted == 1
        veto_store.delete_signal_vetoes.assert_called_once()
    finally:
        pool.close_all()


def _assert_pre_booking_list(
    client: TestClient, rewind_date: str, rewind_phase: str, revision: str
) -> None:
    listed = client.get(
        "/api/v1/portfolio/signal-plans",
        params={
            "account_id": "manual-e1",
            "as_of_date": rewind_date,
            "phase": rewind_phase,
        },
    )
    assert listed.status_code == 200, listed.text
    projected = next(
        p for p in listed.json()["data"]["plans"] if p["plan_id"] == "plan-e1-sell-700"
    )
    assert projected["progress"]["booked_shares"] == 0
    assert projected["progress"]["remaining_shares"] == 700
    assert projected["legs"] == []
    assert projected["status"] == "pending"
    assert listed.json()["data"]["ledger_hash"] == revision
    shared = client.get(
        "/api/v1/portfolio/signal-plans",
        params={"as_of_date": rewind_date, "phase": rewind_phase},
    )
    assert shared.status_code == 200, shared.text
    assert shared.json()["data"]["ledger_hash"] is None
    assert projected in shared.json()["data"]["plans"]
    incomplete = client.get(
        "/api/v1/portfolio/signal-plans", params={"as_of_date": rewind_date}
    )
    assert incomplete.status_code == 422


@pytest.mark.pit
@pytest.mark.integration
def test_pre_open_t_plus_1_sellable_and_cross_day_partial_fill_conservation(
    tmp_path: Path,
) -> None:
    """E1: PRE_OPEN(D) T+1 sellable shares and cross-day fill cutoff conservation."""
    pool = SQLitePool(str(tmp_path / "e1.sqlite"))
    initialize_workstation_storage(pool)
    client_db = SQLiteClient(pool)
    journal = SqliteAccountEventJournal(client_db, ensure_schema=False)
    plan_store = SqliteSignalExecutionPlanStore(client_db, ensure_schema=False)

    CreateAccountHandler(journal=journal).handle(
        CreateAccountCommand.manual(
            account_id="manual-e1",
            name="E1 Manual",
            opened_at=datetime(2026, 1, 1, 0, 0, tzinfo=UTC),
        )
    )
    manual_handler = ManualAccountCommandHandler(journal=journal, clock=lambda: _NOW)
    manual_handler.record(
        RecordManualEventCommand(
            account_id="manual-e1",
            event=ManualEventInput(
                event_type=AccountEventType.OPENING_CASH,
                trade_date="2026-12-10",
                settlement_date="2026-12-10",
                idempotency_key="e1-open-cash",
                actor="tester",
                gross_amount=Decimal("250000.00"),
            ),
        )
    )
    # T+1 BUY on 2026-12-14 settles on 2026-12-15 (cost = 42,000 -> cash = 208,000)
    manual_handler.record(
        RecordManualEventCommand(
            account_id="manual-e1",
            event=ManualEventInput(
                event_type=AccountEventType.BUY,
                trade_date="2026-12-14",
                settlement_date="2026-12-15",
                idempotency_key="e1-buy-t1",
                actor="tester",
                instrument_id=InstrumentId(603501),
                quantity=Decimal("700"),
                price=Decimal("60.00"),
                executed_at="14:30:00",
            ),
        )
    )

    state_root = tmp_path / "state-e1"
    ref_store = ReferenceStore(state_root)
    cat_store = LakeCatalogStore(state_root)
    reader = LakePartitionReader(tmp_path / "lake-e1")
    lake_query = LakeQueryService(
        reference_store=ref_store,
        cache=LakeHotCache(reader=reader, catalog_store=cat_store),
    )
    adapter = ManualAccountCommandLedgerAdapter(manual_handler, journal=journal)
    plan_service = SignalExecutionPlanService(
        store=plan_store, manual_ledger=adapter, clock=lambda: _NOW
    )
    sim_service = SignalBatchSimulationService(
        plan_store=plan_store,
        account_journal=journal,
        lake_query=lake_query,
        reference_store=ref_store,
    )
    ledger_query = AccountLedgerQuery(journal=journal)
    app = create_openapi_app(include_debug=False)
    container = make_async_container(
        _TestSignalPlansProvider(
            plan_service=plan_service,
            sim_service=sim_service,
            ledger_query=ledger_query,
        )
    )
    setup_dishka(container, app)
    client = TestClient(app)

    try:
        # Next-day sell plan (signal_date=2026-12-14, executable=2026-12-15)
        r_plan = client.post(
            "/api/v1/portfolio/signal-plans",
            json={
                "plan_id": "plan-e1-sell-700",
                "account_id": "manual-e1",
                "signal_date": "2026-12-14",
                "basis_close_date": "2026-12-14",
                "earliest_executable_date": "2026-12-15",
                "instrument_id": 603501,
                "side": "sell",
                "planned_shares": 700,
                "plan_price": "60.00",
            },
        )
        assert r_plan.status_code == 200, r_plan.text

        plan_item = {
            "plan_id": "plan-e1-sell-700",
            "instrument_id": 603501,
            "ticker": "603501.SH",
            "name": "韦尔股份",
            "side": "sell",
            "planned_shares": 700,
            "plan_price": 60.0,
        }

        # 1. PRE_OPEN(2026-12-15): T+1 buy from 2026-12-14 IS sellable!
        r_pre = client.post(
            "/api/v1/portfolio/signals/batch-simulate",
            json={
                "account_id": "manual-e1",
                "as_of_date": "2026-12-15",
                "phase": "PRE_OPEN",
                "items": [plan_item],
                "focus_plan_id": "plan-e1-sell-700",
            },
        )
        assert r_pre.status_code == 200, r_pre.text
        d_pre = r_pre.json()["data"]
        assert d_pre["starting_cash"] == pytest.approx(208000.0, abs=0.01)
        assert d_pre["full_batch_cash"] == pytest.approx(250000.0, abs=0.01)
        assert d_pre["cash_basis"] == "pre_booking"

        # Veto preview at PRE_OPEN(2026-12-15) also succeeds
        r_vp_pre = client.post(
            "/api/v1/portfolio/signals/veto/preview",
            json={
                "mode": "single_view",
                "account_id": "manual-e1",
                "as_of_date": "2026-12-15",
                "phase": "PRE_OPEN",
                "target": plan_item,
            },
        )
        assert r_vp_pre.status_code == 200, r_vp_pre.text
        assert d_pre["is_valuation_complete"] is False
        preview = r_vp_pre.json()["data"]
        assert preview["standalone_cash_delta"] == pytest.approx(-42000.0)
        for measure in (
            "industry_weight_before",
            "industry_weight_after",
            "industry_weight_delta",
            "standalone_industry_weight_delta",
            "conflict_count_before",
            "conflict_count_after",
            "conflict_count_delta",
        ):
            assert preview[measure] is None, measure

        # Adjacent boundary: next-day plan simulated at POST_CLOSE(2026-12-14) succeeds
        r_eod_next = client.post(
            "/api/v1/portfolio/signals/batch-simulate",
            json={
                "account_id": "manual-e1",
                "as_of_date": "2026-12-14",
                "phase": "POST_CLOSE",
                "items": [plan_item],
            },
        )
        assert r_eod_next.status_code == 200, r_eod_next.text

        # Adjacent boundary: illegal same-day sell at POST_CLOSE(2026-12-14) fails 409
        r_same_day_plan = client.post(
            "/api/v1/portfolio/signal-plans",
            json={
                "plan_id": "plan-e1-illegal-same-day",
                "account_id": "manual-e1",
                "signal_date": "2026-12-14",
                "basis_close_date": "2026-12-14",
                "earliest_executable_date": "2026-12-14",
                "instrument_id": 603501,
                "side": "sell",
                "planned_shares": 700,
                "plan_price": "60.00",
            },
        )
        assert r_same_day_plan.status_code == 200, r_same_day_plan.text
        r_illegal = client.post(
            "/api/v1/portfolio/signals/batch-simulate",
            json={
                "account_id": "manual-e1",
                "as_of_date": "2026-12-14",
                "phase": "POST_CLOSE",
                "items": [{**plan_item, "plan_id": "plan-e1-illegal-same-day"}],
            },
        )
        assert r_illegal.status_code == 409, r_illegal.text
        assert r_illegal.json()["error_code"] == "INSUFFICIENT_SELLABLE_POSITION"

        # 2. Book Leg 1 (300 @ 60) & Leg 2 (200 @ 60) on 2026-12-15
        for shares, executed_at in ((300, "09:40:00"), (200, "10:20:00")):
            assert (
                client.post(
                    "/api/v1/portfolio/signal-plans/plan-e1-sell-700/confirm",
                    json={
                        "shares": shares,
                        "price": "60.00",
                        "executed_at": executed_at,
                    },
                ).status_code
                == 200
            )
            assert (
                client.post(
                    "/api/v1/portfolio/signal-plans/plan-e1-sell-700/book",
                    json={
                        "actor": "tester",
                        "trade_date": "2026-12-15",
                        "settlement_date": "2026-12-15",
                        "fees": "0.00",
                        "tax": "0.00",
                    },
                ).status_code
                == 200
            )

        # Simulate at POST_CLOSE(2026-12-15): cash=238k, full=250k, removable=200
        r_d15 = client.post(
            "/api/v1/portfolio/signals/batch-simulate",
            json={
                "account_id": "manual-e1",
                "as_of_date": "2026-12-15",
                "phase": "POST_CLOSE",
                "items": [plan_item],
                "focus_plan_id": "plan-e1-sell-700",
            },
        )
        assert r_d15.status_code == 200, r_d15.text
        d15 = r_d15.json()["data"]
        assert d15["starting_cash"] == pytest.approx(238000.0, abs=0.01)
        assert d15["full_batch_cash"] == pytest.approx(250000.0, abs=0.01)
        assert d15["cash_basis"] == "includes_booked"
        assert d15["leave_one_out_cash_options"][0]["removable_shares"] == 200

        # Rewind to historical POST_CLOSE(2026-12-14) and PRE_OPEN(2026-12-15):
        # MUST NOT leak 2026-12-15 fills into plan progress (250k, not 220k)
        for rewind_date, rewind_phase in (
            ("2026-12-14", "POST_CLOSE"),
            ("2026-12-15", "PRE_OPEN"),
        ):
            r_rw = client.post(
                "/api/v1/portfolio/signals/batch-simulate",
                json={
                    "account_id": "manual-e1",
                    "as_of_date": rewind_date,
                    "phase": rewind_phase,
                    "items": [plan_item],
                    "focus_plan_id": "plan-e1-sell-700",
                },
            )
            assert r_rw.status_code == 200, f"{rewind_date} {rewind_phase}: {r_rw.text}"
            drw = r_rw.json()["data"]
            assert drw["starting_cash"] == pytest.approx(208000.0, abs=0.01)
            assert drw["full_batch_cash"] == pytest.approx(250000.0, abs=0.01)
            assert drw["cash_basis"] == "pre_booking"
            assert drw["leave_one_out_cash_options"][0]["removable_shares"] == 700
            _assert_pre_booking_list(
                client, rewind_date, rewind_phase, drw["ledger_hash"]
            )

        # Future-dated reversal on 2026-12-16 must NOT alter POST_CLOSE(2026-12-15)
        r_undo = client.post(
            "/api/v1/portfolio/signal-plans/plan-e1-sell-700/undo-last-leg",
            json={
                "actor": "tester",
                "trade_date": "2026-12-16",
                "settlement_date": "2026-12-16",
                "note": "next day reversal",
            },
        )
        assert r_undo.status_code == 200, r_undo.text
        r_d15_after_rev = client.post(
            "/api/v1/portfolio/signals/batch-simulate",
            json={
                "account_id": "manual-e1",
                "as_of_date": "2026-12-15",
                "phase": "POST_CLOSE",
                "items": [plan_item],
            },
        )
        assert r_d15_after_rev.status_code == 200, r_d15_after_rev.text
        d15_rev = r_d15_after_rev.json()["data"]
        assert d15_rev["starting_cash"] == pytest.approx(238000.0, abs=0.01)
        assert d15_rev["full_batch_cash"] == pytest.approx(250000.0, abs=0.01)
        assert d15_rev["leave_one_out_cash_options"][0]["removable_shares"] == 200

        # At POST_CLOSE(2026-12-16), reversal IS visible: cash=226k, rem=400, tot=250k
        r_d16 = client.post(
            "/api/v1/portfolio/signals/batch-simulate",
            json={
                "account_id": "manual-e1",
                "as_of_date": "2026-12-16",
                "phase": "POST_CLOSE",
                "items": [plan_item],
            },
        )
        assert r_d16.status_code == 200, r_d16.text
        d16 = r_d16.json()["data"]
        assert d16["starting_cash"] == pytest.approx(226000.0, abs=0.01)
        assert d16["full_batch_cash"] == pytest.approx(250000.0, abs=0.01)
        assert d16["leave_one_out_cash_options"][0]["removable_shares"] == 400
    finally:
        pool.close_all()


@pytest.mark.integration
@pytest.mark.parametrize(
    ("cash", "fee", "shortfall"),
    [("0", 0, 19128), ("19127.99", 0, 0.01), ("19128", 0, 0), ("19128", 0.0003, 5.74)],
)
def test_offline_basket_reserves_unbooked_buys_before_sell_proceeds(
    tmp_path: Path, offline_quotes: None, cash: str, fee: float, shortfall: float
) -> None:
    client, pool, journal = _make_client(tmp_path, opening=str(Decimal(cash) + 70000))
    _offline_sources(pool)
    endpoint = "/api/v1/portfolio/signals/batch-simulate"
    ref = ReferenceStore(tmp_path / "state")
    ref.upsert_instruments(
        [
            InstrumentMasterRow(
                688981, "688981.SH", "688981", "中芯国际", "stock", "SSE", "star"
            ),
            InstrumentMasterRow(
                603501, "603501.SH", "603501", "韦尔股份", "stock", "SSE", "main"
            ),
        ]
    )
    buy = {
        "signal_id": "buy",
        "strategy_id": "st",
        "instrument_id": 688981,
        "side": "buy",
        "plan_price": 95.64,
        "planned_shares": 200,
        "stop_price": 95.4,
    }
    sell = {
        "signal_id": "sell",
        "strategy_id": "st",
        "instrument_id": 603501,
        "side": "sell",
        "plan_price": 100,
        "planned_shares": 700,
    }
    body: dict[str, object] = {
        "account_id": "manual-1",
        "as_of_date": "2026-12-15",
        "items": [sell, buy],
    }
    try:
        base = client.post(endpoint, json=body).json()["data"]
        assert base["full_batch_cash"] > 0
        request = {
            **body,
            "order_check": {"signal_date": "2026-12-15", "fee_rate": fee},
            "lake_generation_id": base["lake_generation_id"],
            "expected_ledger_hash": base["ledger_hash"],
        }
        checked = client.post(endpoint, json=request)
        assert checked.status_code == 200, checked.text
        data = checked.json()["data"]["order_check"]
        assert Decimal(data["shortfall"]) == Decimal(str(shortfall))
        assert data["rows"][1]["price_increment"] == "0.01"
        assert data["rows"][1]["quantity"] == 200
        assert bool(data["reasons"]) == bool(shortfall)
        assert (
            client.post(endpoint, json={**request, "starting_cash": 100000}).status_code
            == 409
        )
        assert (
            client.post(
                endpoint, json={**request, "expected_ledger_hash": None}
            ).status_code
            == 409
        )
        only_sell = client.post(endpoint, json={**request, "items": [sell]}).json()[
            "data"
        ]["order_check"]
        assert only_sell["reasons"] == []
        assert only_sell["rows"][0]["quantity"] == 700
        # A prior session's unbooked buys and sells still consume account capacity.
        if shortfall == 0:
            plans = "/api/v1/portfolio/signal-plans"
            for index, row in enumerate((buy, sell)):
                pid = f"previous-{index}"
                response = client.post(
                    plans,
                    json={
                        **row,
                        "plan_id": pid,
                        "account_id": "manual-1",
                        "signal_date": "2026-12-14",
                        "earliest_executable_date": "2026-12-14",
                        "basis_close_date": "2026-12-11",
                    },
                )
                assert response.status_code == 200, response.text
                confirmed = client.post(
                    f"{plans}/{pid}/confirm",
                    json={
                        "account_id": "manual-1",
                        "expected_plan_version": response.json()["data"][
                            "plan_version"
                        ],
                        "shares": 100,
                        "price": row["plan_price"],
                        "executed_at": "10:10:00",
                    },
                )
                assert confirmed.status_code == 200, confirmed.text
            again = client.post(endpoint, json=request).json()["data"]["order_check"]
            assert Decimal(again["pending_buy_reserve"]) == 9564
            assert Decimal(again["shortfall"]) == 9564
            assert any("可卖 600" in reason for reason in again["reasons"])
            assert (
                client.post(
                    endpoint,
                    json={**request, "items": [{**sell, "planned_shares": 600}]},
                ).json()["data"]["order_check"]["reasons"]
                == []
            )
        if fee == 0:
            bad = client.post(
                endpoint, json={**request, "items": [{**sell, "planned_shares": 101}]}
            ).json()["data"]["order_check"]
            assert any("余股" in reason for reason in bad["reasons"])
        ManualAccountCommandHandler(journal=journal, clock=lambda: _NOW).record(
            RecordManualEventCommand(
                account_id="manual-1",
                event=ManualEventInput(
                    event_type=AccountEventType.DEPOSIT,
                    trade_date="2026-12-15",
                    settlement_date="2026-12-15",
                    idempotency_key="another-tab",
                    actor="tester",
                    gross_amount=Decimal("1"),
                ),
            )
        )
        assert client.post(endpoint, json=request).status_code == 409
    finally:
        client.close()
        pool.close_all()


@pytest.mark.integration
def test_offline_basket_exact_tick_and_plan_guard(
    tmp_path: Path, offline_quotes: None
) -> None:
    client, pool, _ = _make_client(tmp_path)
    _offline_sources(pool)
    endpoint = "/api/v1/portfolio/signals/batch-simulate"
    ref = ReferenceStore(tmp_path / "state")
    ref.upsert_instruments(
        [
            InstrumentMasterRow(
                510300, "510300.SH", "510300", "沪深300ETF", "etf", "SSE", "etf"
            )
        ]
    )
    etf = {
        "signal_id": "etf",
        "strategy_id": "st",
        "instrument_id": 510300,
        "planned_shares": 9000,
        "plan_price": 6.212,
        "stop_price": 6.1,
        "side": "buy",
    }
    body: dict[str, object] = {
        "account_id": "manual-1",
        "as_of_date": "2026-12-15",
        "items": [etf],
    }
    try:
        base = client.post(endpoint, json=body).json()["data"]
        request = {
            **body,
            "order_check": {"signal_date": "2026-12-15", "fee_rate": 0},
            "lake_generation_id": base["lake_generation_id"],
            "expected_ledger_hash": base["ledger_hash"],
        }
        ok = client.post(endpoint, json=request).json()["data"]
        assert ok["single_position_risks"][0]["price"] == "6.212"
        assert ok["order_check"]["reasons"] == []
        assert ok["order_check"]["rows"][0]["price_increment"] == "0.001"
        assert Decimal(ok["order_check"]["required_cash"]) == 55908
        for changed in (
            {"instrument_id": 999999},
            {"signal_id": None},
            {"strategy_id": "different"},
            {"side": "sell"},
        ):
            assert (
                client.post(
                    endpoint, json={**request, "items": [{**etf, **changed}]}
                ).status_code
                == 409
            )
        duplicate = client.post(endpoint, json={**request, "items": [etf, etf]}).json()[
            "data"
        ]["order_check"]
        assert any("重复证券" in msg for msg in duplicate["reasons"])
        for invalid in (
            {"plan_price": 6.2121},
            {"planned_shares": 8999},
            {"stop_price": 5},
        ):
            rejected = client.post(
                endpoint, json={**request, "items": [{**etf, **invalid}]}
            )
            assert rejected.json()["data"]["order_check"]["reasons"], rejected.text
        plan = client.post(
            "/api/v1/portfolio/signal-plans",
            json={
                **etf,
                "plan_id": "p-etf",
                "account_id": "manual-1",
                "signal_date": "2026-12-15",
                "earliest_executable_date": "2026-12-15",
                "basis_close_date": "2026-12-14",
            },
        )
        assert plan.status_code == 200, plan.text
        assert client.post(endpoint, json=request).status_code == 409
        version = plan.json()["data"]["plan_version"]
        guarded = {"plan_id": "p-etf", "expected_plan_version": version}
        for override in (
            {"expected_plan_version": None},
            {"expected_plan_version": version + 1},
            {"plan_price": 5},
        ):
            assert (
                client.post(
                    endpoint, json={**request, "items": [{**guarded, **override}]}
                ).status_code
                == 409
            )
        assert (
            client.post(endpoint, json={**request, "items": [guarded]}).json()["data"][
                "order_check"
            ]["reasons"]
            == []
        )
    finally:
        client.close()
        pool.close_all()


def _offline_sources(
    pool: SQLitePool, *, intended: date = date(2026, 12, 15), suspended: bool = False
) -> None:
    SQLiteEodSignalStore(pool).save_package(
        EodSignalPackage(
            package_id="orders",
            strategy_id="st",
            strategy_name="basket",
            strategy_version=1,
            spec_hash="basis",
            signal_date=date(2026, 12, 15),
            intended_trade_date=intended,
            created_at=_NOW,
            data_lineage_summary=EodDataLineageSummary(date(2026, 12, 14), 0, 0),
            items=(
                EodSignalItem(
                    "buy",
                    688981,
                    "688981.SH",
                    "中芯国际",
                    "buy",
                    0.2,
                    1.0,
                    1,
                    95.64,
                    industry="电子",
                ),
                EodSignalItem(
                    "sell",
                    603501,
                    "603501.SH",
                    "韦尔股份",
                    "sell",
                    0.0,
                    1.0,
                    2,
                    100.0,
                    industry="硬件",
                ),
                EodSignalItem(
                    "etf",
                    510300,
                    "510300.SH",
                    "沪深300ETF",
                    "buy",
                    0.1,
                    1.0,
                    3,
                    6.212,
                    is_suspended=suspended,
                ),
            ),
        )
    )


@pytest.mark.integration
def test_offline_order_must_not_reuse_a_pre_open_ledger_after_cash_moves(
    tmp_path: Path, offline_quotes: None
) -> None:
    client, pool, journal = _make_client(tmp_path)
    try:
        _offline_sources(pool)
        ReferenceStore(tmp_path / "state").upsert_instruments(
            [
                InstrumentMasterRow(
                    510300, "510300.SH", "510300", "沪深300ETF", "etf", "SSE", "etf"
                )
            ]
        )
        endpoint = "/api/v1/portfolio/signals/batch-simulate"
        row = {
            "signal_id": "etf",
            "strategy_id": "st",
            "instrument_id": 510300,
            "planned_shares": 9000,
            "plan_price": 6.212,
            "stop_price": 6.1,
            "side": "buy",
        }
        body = {
            "account_id": "manual-1",
            "as_of_date": "2026-12-15",
            "phase": "PRE_OPEN",
            "items": [row],
        }
        before = client.post(endpoint, json=body).json()["data"]
        request = {
            **body,
            "order_check": {"signal_date": "2026-12-15", "fee_rate": 0},
            "lake_generation_id": before["lake_generation_id"],
            "expected_ledger_hash": before["ledger_hash"],
        }
        assert client.post(endpoint, json=request).status_code == 200
        ManualAccountCommandHandler(journal=journal, clock=lambda: _NOW).record(
            RecordManualEventCommand(
                account_id="manual-1",
                event=ManualEventInput(
                    event_type=AccountEventType.WITHDRAWAL,
                    trade_date="2026-12-15",
                    settlement_date="2026-12-15",
                    actor="tester",
                    idempotency_key="second-tab",
                    gross_amount=Decimal("245000"),
                ),
            )
        )
        assert (
            client.post(endpoint, json=body).json()["data"]["starting_cash"]
            == before["starting_cash"]
        )
        assert client.post(endpoint, json=request).status_code == 409
    finally:
        client.close()
        pool.close_all()


@pytest.mark.integration
def test_offline_order_rechecks_veto_and_trading_day_even_without_plan(
    tmp_path: Path, offline_quotes: None
) -> None:
    client, pool, _ = _make_client(tmp_path)
    try:
        _offline_sources(pool)
        ReferenceStore(tmp_path / "state").upsert_instruments(
            [
                InstrumentMasterRow(
                    510300, "510300.SH", "510300", "沪深300ETF", "etf", "SSE", "etf"
                )
            ]
        )
        endpoint = "/api/v1/portfolio/signals/batch-simulate"
        row = {
            "signal_id": "etf",
            "strategy_id": "st",
            "instrument_id": 510300,
            "planned_shares": 9000,
            "plan_price": 6.212,
            "stop_price": 6.1,
            "side": "buy",
        }
        body = {"account_id": "manual-1", "as_of_date": "2026-12-15", "items": [row]}
        before = client.post(endpoint, json=body).json()["data"]
        request = {
            **body,
            "order_check": {"signal_date": "2026-12-15", "fee_rate": 0},
            "lake_generation_id": before["lake_generation_id"],
            "expected_ledger_hash": before["ledger_hash"],
        }
        assert not client.post(endpoint, json=request).json()["data"]["order_check"][
            "reasons"
        ]
        _offline_sources(pool, intended=date(2026, 12, 16))
        assert client.post(endpoint, json=request).status_code == 409
        _offline_sources(pool, suspended=True)
        assert client.post(endpoint, json=request).status_code == 409
        _offline_sources(pool)
        SQLiteSignalVetoStore(pool).record_signal_veto(
            SignalVetoInput(
                signal_id="etf",
                strategy_id="st",
                signal_date=date(2026, 12, 15),
                instrument_id=510300,
                direction="buy",
                signal_weight=0.1,
                reference_price=6.212,
                veto_reason_code="other",
                account_id="manual-1",
            )
        )
        assert client.post(endpoint, json=request).status_code == 409
    finally:
        client.close()
        pool.close_all()


@pytest.fixture
def offline_quotes(monkeypatch: pytest.MonkeyPatch) -> None:
    # The fixture has a funded ledger and one marked stock. Only the portfolio
    # marks and sector labels are stubbed, not the source or account stores.
    from ditto_application.processes.portfolio import signal_plans

    monkeypatch.setattr(
        signal_plans,
        "load_close_prices_on",
        lambda *_, **__: {InstrumentId(603501): Decimal("100")},
    )
    monkeypatch.setattr(
        signal_plans, "load_industry_map", lambda *_: {603501: "硬件", 688981: "电子"}
    )


@pytest.mark.integration
@pytest.mark.parametrize(
    ("equity", "price", "stop", "proposed", "accepted"),
    [
        ("100000", "50", "47.14", 349, True),
        ("100000", "50", "47.14", 350, False),
        ("250000", "95.64", "83.125", 200, False),
        ("250300", "95.64", "83.125", 200, True),
        ("250299.99", "95.64", "83.125", 200, True),
    ],
)
def test_offline_reduction_preserves_original_and_reprices_stop(
    tmp_path: Path,
    offline_quotes: None,
    equity: str,
    price: str,
    stop: str,
    proposed: int,
    accepted: bool,
) -> None:
    client, pool, _ = _make_client(tmp_path, opening=equity)
    try:
        _offline_sources(pool)
        ReferenceStore(tmp_path / "state").upsert_instruments(
            [
                InstrumentMasterRow(
                    688981, "688981.SH", "688981", "中芯国际", "stock", "SSE", "star"
                ),
                InstrumentMasterRow(
                    603501, "603501.SH", "603501", "韦尔股份", "stock", "SSE", "main"
                ),
            ]
        )
        plans = "/api/v1/portfolio/signal-plans"
        ident = {
            "signal_id": "buy",
            "strategy_id": "st",
            "signal_date": "2026-12-15",
            "earliest_executable_date": "2026-12-15",
            "basis_close_date": "2026-12-14",
            "account_id": "manual-1",
            "instrument_id": 688981,
            "side": "buy",
            "plan_id": "big",
        }
        plan = client.post(
            plans,
            json={
                **ident,
                "planned_shares": 500,
                "plan_price": float(price),
                "stop_price": float(stop),
            },
        )
        assert plan.status_code == 200, plan.text
        endpoint = "/api/v1/portfolio/signals/batch-simulate"
        raw = {
            "plan_id": "big",
            "expected_plan_version": plan.json()["data"]["plan_version"],
        }
        body = {"account_id": "manual-1", "as_of_date": "2026-12-15", "items": [raw]}
        before = client.post(endpoint, json=body).json()["data"]
        request = {
            **body,
            "order_check": {"signal_date": "2026-12-15", "fee_rate": 0},
            "lake_generation_id": before["lake_generation_id"],
            "expected_ledger_hash": before["ledger_hash"],
        }

        def send(**extra: object):
            return client.post(
                endpoint,
                json={
                    **request,
                    "items": [{**raw, "proposed_shares": proposed, **extra}],
                },
            )

        response = send()
        assert response.status_code == 200, response.text
        checked = response.json()["data"]["order_check"]
        assert checked["rows"][0]["quantity"] == proposed
        assert (not checked["reasons"]) == accepted
        assert send(proposed_shares=501).status_code == 409
        assert send(proposed_stop="47.145").status_code == 409
        if equity == "250000":
            near = send(proposed_stop="83.13").json()["data"]
            assert Decimal(near["single_position_risks"][0]["risk_1r_cny"]) == 2502
            assert near["order_check"]["reasons"]
            fits = send(proposed_stop="83.14").json()["data"]
            assert Decimal(fits["single_position_risks"][0]["risk_1r_cny"]) == 2500
            assert not fits["order_check"]["reasons"]
        original = client.post(endpoint, json=body).json()["data"][
            "single_position_risks"
        ][0]
        assert original["shares"] == 500
        assert Decimal(original["stop_price"]) == Decimal(stop)
    finally:
        client.close()
        pool.close_all()


@pytest.mark.integration
@pytest.mark.parametrize(
    ("opening", "short"), [("71012.03", "0.01"), ("71012.04", "0")]
)
def test_offline_half_cent_fee(
    tmp_path: Path, offline_quotes: None, opening: str, short: str
) -> None:
    client, pool, _ = _make_client(tmp_path, opening=opening)
    try:
        _offline_sources(pool)
        ReferenceStore(tmp_path / "state").upsert_instruments(
            [
                InstrumentMasterRow(
                    510300, "510300.SH", "510300", "沪深300ETF", "etf", "SSE", "etf"
                )
            ]
        )
        endpoint = "/api/v1/portfolio/signals/batch-simulate"
        row = {
            "signal_id": "etf",
            "strategy_id": "st",
            "instrument_id": 510300,
            "planned_shares": 100,
            "plan_price": 10.05,
            "stop_price": 10,
            "side": "buy",
        }
        body = {"account_id": "manual-1", "as_of_date": "2026-12-15", "items": [row]}
        before = client.post(endpoint, json=body).json()["data"]
        request = {
            **body,
            "order_check": {"signal_date": "2026-12-15", "fee_rate": "0.007"},
            "lake_generation_id": before["lake_generation_id"],
            "expected_ledger_hash": before["ledger_hash"],
        }
        order = client.post(endpoint, json=request).json()["data"]["order_check"]
        assert order["rows"][0]["estimated_fee"] == "7.04"
        assert Decimal(order["shortfall"]) == Decimal(short)
    finally:
        client.close()
        pool.close_all()


@pytest.mark.integration
def test_offline_sector_reads_deduplicated_holdings_and_withholds_unpriced_weight(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ditto_application.queries import signals

    client, pool, journal = _make_client(tmp_path, opening="241276")
    try:
        _offline_sources(pool)
        state = tmp_path / "state"
        ref = ReferenceStore(state)
        ref.upsert_instruments(
            [
                InstrumentMasterRow(
                    688981, "688981.SH", "688981", "中芯国际", "stock", "SSE", "star"
                ),
                InstrumentMasterRow(
                    603501, "603501.SH", "603501", "韦尔股份", "stock", "SSE", "main"
                ),
                InstrumentMasterRow(
                    510300, "510300.SH", "510300", "沪深300ETF", "etf", "SSE", "etf"
                ),
            ]
        )
        query = SignalsQueryFacade(
            strategy_store=SQLiteStrategySpecStore(pool),
            signal_store=SQLiteEodSignalStore(pool),
            reference_store=ref,
            account_journal=journal,
            lake_query=LakeQueryService(
                reference_store=ref,
                cache=LakeHotCache(
                    reader=LakePartitionReader(tmp_path / "lake"),
                    catalog_store=LakeCatalogStore(state),
                ),
            ),
        )

        def read():
            return query.get_today_signals(
                signal_date=date(2026, 12, 15), manual_account_id="manual-1"
            ).signals

        assert all(row.manual_industry_weight is None for row in read())
        from ditto_application.queries.published_valuation import (
            InstrumentValuationMark,
            ValuationResolution,
        )

        marks = {InstrumentId(603501): Decimal(78724) / 700}
        industries = {688981: "电子", 603501: "电子"}

        def _fake_val_res(
            *_args: object,
            target_date: date,
            instrument_ids: object,
            **_kwargs: object,
        ) -> ValuationResolution:
            _ = instrument_ids
            return ValuationResolution(
                target_date=target_date,
                effective_quote_date=target_date,
                day_status="open_day",
                marks={
                    int(iid): InstrumentValuationMark(
                        instrument_id=int(iid),
                        valuation_status="exact_close",
                        valued_price=px,
                        quote_date=target_date,
                    )
                    for iid, px in marks.items()
                },
            )

        monkeypatch.setattr(signals, "resolve_instrument_valuations", _fake_val_res)
        monkeypatch.setattr(signals, "load_industry_map", lambda *_: industries)
        by_id = {row.signal_id: row for row in read()}
        assert by_id["buy"].manual_current_weight == 0
        assert by_id["buy"].manual_industry_weight == pytest.approx(78724 / 250000)
        assert by_id["etf"].manual_industry_weight is None
        del industries[603501]
        assert all(row.manual_industry_weight is None for row in read())
    finally:
        client.close()
        pool.close_all()


@pytest.mark.integration
def test_chart_sizing_requests_visible_marks_without_changing_ledger_events(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ditto_application.queries import account_ledger
    from ditto_application.queries.published_valuation import (
        InstrumentValuationMark,
        ValuationResolution,
    )
    from ditto_kernel.query_clock import QueryClock

    client, pool, _ = _make_client(
        tmp_path,
        opening="250000",
        holding_price="60",
        opening_date="2026-06-01",
        holding_date="2026-06-04",
    )
    clocks: list[QueryClock] = []

    def quote(
        *_args: object,
        clock: QueryClock,
        target_date: date,
        instrument_ids: object,
        **_kwargs: object,
    ) -> ValuationResolution:
        _ = instrument_ids
        clocks.append(clock)
        if clock.as_of_date != date(2026, 6, 5):
            return ValuationResolution(
                target_date=target_date,
                effective_quote_date=target_date,
                day_status="open_day",
                marks={
                    603501: InstrumentValuationMark(
                        instrument_id=603501,
                        valuation_status="missing_quote",
                        valued_price=None,
                        quote_date=None,
                    )
                },
            )
        price = Decimal("61" if clock.phase == "PRE_OPEN" else "65")
        return ValuationResolution(
            target_date=target_date,
            effective_quote_date=target_date,
            day_status="open_day",
            marks={
                603501: InstrumentValuationMark(
                    instrument_id=603501,
                    valuation_status="exact_close",
                    valued_price=price,
                    quote_date=target_date,
                )
            },
        )

    monkeypatch.setattr(account_ledger, "resolve_instrument_valuations", quote)

    def snapshot(**options: str):
        params = {"as_of_date": "2026-06-05", "phase": "PRE_OPEN", **options}
        response = client.get(
            "/api/v1/portfolio/accounts/manual-1/ledger", params=params
        )
        assert response.status_code == 200, response.text
        return response.json()["data"]["snapshot"]

    try:
        plain = snapshot()
        assert not plain["valuation_complete"]
        assert not clocks
        before = snapshot(mark_to_market="true")
        assert before["valuation_complete"]
        assert before["as_of"] == "2026-06-04"
        assert Decimal(before["total_value"]) == Decimal("250700")
        after = snapshot(mark_to_market="true", phase="POST_CLOSE")
        assert after["valuation_complete"]
        assert after["as_of"] == "2026-06-05"
        assert Decimal(after["total_value"]) == Decimal("253500")
        assert before["ledger_hash"] == plain["ledger_hash"]
        assert not snapshot(mark_to_market="true", as_of_date="2026-06-06")[
            "valuation_complete"
        ]
        assert clocks == [
            QueryClock.pre_open(date(2026, 6, 5)),
            QueryClock.post_close(date(2026, 6, 5)),
            QueryClock.pre_open(date(2026, 6, 6)),
        ]
        generations = iter([7, 8])
        monkeypatch.setattr(
            LakeQueryService, "latest_generation_id", lambda _: next(generations)
        )
        conflict = client.get(
            "/api/v1/portfolio/accounts/manual-1/ledger",
            params={
                "as_of_date": "2026-06-05",
                "phase": "POST_CLOSE",
                "mark_to_market": "true",
            },
        )
        assert conflict.status_code == 409
        assert "LAKE_GENERATION_CHANGED" in conflict.text
    finally:
        client.close()
        pool.close_all()
