"""Real SQLite + Manual ledger + Hypothesis tests for SignalExecutionPlanService."""

from __future__ import annotations

import tempfile
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from ditto_application.commands.account_ledger import (
    CreateAccountCommand,
    CreateAccountHandler,
    ManualAccountCommandHandler,
    ManualEventInput,
    RecordManualEventCommand,
)
from ditto_application.commands.signal_plans import ManualAccountCommandLedgerAdapter
from ditto_application.exceptions import AppConflictError
from ditto_application.processes.portfolio.signal_plans import (
    BatchSimulateAppRequest,
    BatchSimulateItemRequest,
    BookConfirmedLegCommand,
    ConfirmLegCommand,
    SaveOrderDraftBatchCommand,
    SignalBatchSimulationService,
    SignalExecutionPlanService,
    UndoLastBookedLegCommand,
    UpsertSignalPlanCommand,
)
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.lake.cache import LakeHotCache
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.reference.store import ReferenceStore
from ditto_execution.storage.sqlite.account_journal import SqliteAccountEventJournal
from ditto_execution.storage.sqlite.schema import EXECUTION_DDL
from ditto_execution.storage.sqlite.signal_plans import SqliteSignalExecutionPlanStore
from ditto_kernel.identity import InstrumentId
from ditto_platform.foundation import SQLiteClient, SQLitePool
from ditto_portfolio.account_ledger import AccountEventType
from ditto_portfolio.account_projection import AccountLedgerRebuilder
from hypothesis import given, settings
from hypothesis import strategies as st

_NOW = datetime(2026, 12, 15, 7, 0, tzinfo=UTC)  # 15:00:00 CST


def _seed_trading_runtime(
    db_path: Path,
    *,
    opening_date: str = "2026-12-10",
    initial_cash: Decimal = Decimal("500000.00"),
    initial_shares: Decimal = Decimal("700"),
    initial_price: Decimal = Decimal("100.00"),
) -> tuple[
    SQLitePool,
    SqliteAccountEventJournal,
    SqliteSignalExecutionPlanStore,
    ManualAccountCommandHandler,
    SignalExecutionPlanService,
]:
    pool = SQLitePool(str(db_path))
    client = SQLiteClient(pool)
    client.executescript(EXECUTION_DDL)
    client.commit()
    journal = SqliteAccountEventJournal(client, ensure_schema=False)
    plan_store = SqliteSignalExecutionPlanStore(client, ensure_schema=False)

    CreateAccountHandler(journal=journal).handle(
        CreateAccountCommand.manual(
            account_id="manual-1",
            name="Live Manual",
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
                gross_amount=initial_cash,
            ),
        )
    )
    if initial_shares > Decimal("0"):
        manual_handler.record(
            RecordManualEventCommand(
                account_id="manual-1",
                event=ManualEventInput(
                    event_type=AccountEventType.BUY,
                    trade_date="2026-12-11",
                    settlement_date="2026-12-11",
                    idempotency_key="seed-buy-will",
                    actor="tester",
                    instrument_id=InstrumentId(603501),
                    quantity=initial_shares,
                    price=initial_price,
                    executed_at="10:00:00",
                ),
            )
        )

    adapter = ManualAccountCommandLedgerAdapter(manual_handler, journal=journal)
    service = SignalExecutionPlanService(
        store=plan_store,
        manual_ledger=adapter,
        clock=lambda: _NOW,
    )
    return pool, journal, plan_store, manual_handler, service


def _create_will_plan(service: SignalExecutionPlanService) -> None:
    service.upsert_plan(
        UpsertSignalPlanCommand(
            plan_id="plan-will-700",
            account_id="manual-1",
            signal_date="2026-12-14",
            basis_close_date="2026-12-14",
            earliest_executable_date="2026-12-15",
            instrument_id=603501,
            side="sell",
            planned_shares=700,
            plan_price=Decimal("106.90"),
            stop_price=Decimal("98.50"),
            target_price=Decimal("125.00"),
            risk_1r=Decimal("5880.00"),
        )
    )


@pytest.mark.integration
def test_withdraw_confirmation_writes_zero_manual_ledger_events(
    tmp_path: Path,
) -> None:
    """Confirming & withdrawing writes 0 events to Manual ledger; batches persist."""
    pool, journal, _store, _manual, service = _seed_trading_runtime(
        tmp_path / "trading.sqlite"
    )
    try:
        _create_will_plan(service)
        baseline_event_count = len(journal.list_events("manual-1"))

        confirmed = service.confirm_leg(
            ConfirmLegCommand(
                plan_id="plan-will-700",
                shares=300,
                price=Decimal("106.90"),
                executed_at="10:05:00",
            )
        )
        assert confirmed.progress.progress_label == "待登记 300 股"
        assert len(journal.list_events("manual-1")) == baseline_event_count

        withdrawn = service.withdraw_confirmation(
            "plan-will-700",
            account_id="manual-1",
            expected_plan_version=confirmed.plan.plan_version,
        )
        assert withdrawn.plan.confirmed_pending is None
        assert withdrawn.cleared_shares == 300
        assert len(journal.list_events("manual-1")) == baseline_event_count

        saved_batch = service.save_draft_batch(
            SaveOrderDraftBatchCommand(
                batch_id="batch-1",
                account_id="manual-1",
                signal_date="2026-12-14",
                items=({"plan_id": "plan-will-700", "shares": 200},),
                cash_summary={"full_batch_cash": 72520.0, "var_status": "uncomputed"},
            )
        )
        assert saved_batch.batch_id == "batch-1"
        assert len(service.list_draft_batches(account_id="manual-1")) == 1
    finally:
        pool.close_all()


@pytest.mark.integration
def test_multifill_book_isolation_and_immutable_reversal_undo(
    tmp_path: Path,
) -> None:
    """Booking preserves metadata; isolation blocks undo; undo writes REVERSAL."""
    pool, journal, _store, _manual, service = _seed_trading_runtime(
        tmp_path / "trading.sqlite"
    )
    try:
        _create_will_plan(service)

        # Book Leg 1: 400 @ 10:15:00 with full plan metadata
        service.confirm_leg(
            ConfirmLegCommand(
                plan_id="plan-will-700",
                shares=400,
                price=Decimal("106.90"),
                executed_at="10:15:00",
            )
        )
        booked_1 = service.book_confirmed_leg(
            BookConfirmedLegCommand(
                plan_id="plan-will-700",
                actor="trader",
                trade_date="2026-12-15",
                settlement_date="2026-12-15",
                signal_id="sig-will-20261214",
            )
        )
        assert booked_1.plan.status == "partially_booked"
        assert booked_1.booked_leg.leg_seq == 1
        assert booked_1.progress.progress_label == "已登记 400 / 700 股 · 余 300 股"

        evt_1 = journal.get_event("manual-1", booked_1.booked_leg.manual_entry_id)
        assert evt_1 is not None
        assert evt_1.event_type is AccountEventType.SELL
        assert evt_1.executed_at == "10:15:00"
        assert evt_1.planned_entry == Decimal("106.90")
        assert evt_1.planned_stop == Decimal("98.50")
        assert evt_1.planned_target == Decimal("125.00")
        assert evt_1.risk_1r == Decimal("5880.00")
        assert evt_1.signal_id == "sig-will-20261214"

        # Confirm Leg 2 -> isolation blocks veto, resize, and undo_last_booked_leg
        service.confirm_leg(
            ConfirmLegCommand(
                plan_id="plan-will-700",
                shares=200,
                price=Decimal("107.20"),
                executed_at="10:25:00",
            )
        )
        with pytest.raises(AppConflictError):
            service.veto_plan("plan-will-700")
        with pytest.raises(AppConflictError):
            service.upsert_plan(
                UpsertSignalPlanCommand(
                    plan_id="plan-will-700",
                    account_id="manual-1",
                    signal_date="2026-12-14",
                    basis_close_date="2026-12-14",
                    earliest_executable_date="2026-12-15",
                    instrument_id=603501,
                    side="sell",
                    planned_shares=600,
                    plan_price=Decimal("106.90"),
                )
            )
        with pytest.raises(AppConflictError):
            service.undo_last_booked_leg(
                UndoLastBookedLegCommand(plan_id="plan-will-700", actor="trader")
            )

        # Book Leg 2 -> Undo Leg 2 -> immutable REVERSAL event, zero deletions
        booked_2 = service.book_confirmed_leg(
            BookConfirmedLegCommand(
                plan_id="plan-will-700",
                actor="trader",
                trade_date="2026-12-15",
                settlement_date="2026-12-15",
            )
        )
        events_before_undo = journal.list_events("manual-1")

        undone = service.undo_last_booked_leg(
            UndoLastBookedLegCommand(
                plan_id="plan-will-700",
                actor="trader",
                note="mistyped price",
            )
        )
        events_after_undo = journal.list_events("manual-1")
        assert len(events_after_undo) == len(events_before_undo) + 1
        rev_event = events_after_undo[-1]
        assert rev_event.event_type is AccountEventType.REVERSAL
        assert rev_event.reverses_event_id == booked_2.booked_leg.manual_entry_id
        assert undone.reversed_leg.status == "reversed"
        assert undone.reversed_leg.reversal_entry_id == rev_event.event_id
        assert undone.restored_draft.shares == 200
        assert undone.restored_draft.price == Decimal("107.20")
        assert undone.restored_draft.executed_at == "10:25:00"
        assert undone.progress.progress_label == "已登记 400 / 700 股 · 余 300 股"

        account = journal.get_account("manual-1")
        assert account is not None
        snap = AccountLedgerRebuilder().rebuild(
            account=account,
            events=events_after_undo,
            as_of="2026-12-15",
        )
        assert snap.cash.available >= Decimal("0")
        pos_map = {int(p.instrument_id): p.quantity for p in snap.positions}
        assert pos_map[603501] == Decimal("300")
    finally:
        pool.close_all()


@pytest.mark.integration
def test_batch_simulation_service_hydrates_persisted_plan_and_account(
    tmp_path: Path,
) -> None:
    """SignalBatchSimulationService hydrates live account & persisted plans."""
    pool, journal, plan_store, _manual, plan_service = _seed_trading_runtime(
        tmp_path / "trading.sqlite",
        initial_cash=Decimal("323038.00"),  # minus 70,000 seed buy = 253,038 cash
        initial_shares=Decimal("700"),
        initial_price=Decimal("100.00"),
    )
    reference_store = ReferenceStore(tmp_path / "state")
    catalog_store = LakeCatalogStore(tmp_path / "state")
    reader = LakePartitionReader(tmp_path / "lake")
    lake_query = LakeQueryService(
        reference_store=reference_store,
        cache=LakeHotCache(reader=reader, catalog_store=catalog_store),
    )
    try:
        plan_service.upsert_plan(
            UpsertSignalPlanCommand(
                plan_id="plan-will-700",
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
        plan_service.confirm_leg(
            ConfirmLegCommand(
                plan_id="plan-will-700",
                shares=300,
                price=Decimal("106.90"),
                executed_at="10:15:00",
            )
        )

        sim_svc = SignalBatchSimulationService(
            plan_store=plan_store,
            account_journal=journal,
            lake_query=lake_query,
            reference_store=reference_store,
        )
        res = sim_svc.simulate(
            BatchSimulateAppRequest(
                account_id="manual-1",
                as_of_date=date(2026, 12, 15),
                items=(
                    BatchSimulateItemRequest(plan_id="plan-will-700", industry="电子"),
                    BatchSimulateItemRequest(
                        instrument_id=688981,
                        side="buy",
                        planned_shares=1000,
                        remaining_unconfirmed_shares=1000,
                        plan_price=95.64,
                        stop_price=85.628,
                        industry="电子",
                    ),
                ),
                focus_plan_id="plan-will-700",
            )
        )
        assert res.starting_cash == pytest.approx(253038.0, abs=0.01)
        assert res.baseline_confirmed_cash == pytest.approx(285108.0, abs=0.01)
        assert res.var_status == "uncomputed"
        assert res.stress_status == "uncomputed"
        will_opt = next(
            o for o in res.leave_one_out_cash_options if o.plan_id == "plan-will-700"
        )
        assert will_opt.fixed_confirmed_shares == 300
        assert will_opt.removable_shares == 400

        with pytest.raises(AppConflictError) as exc_info:
            sim_svc.simulate(
                BatchSimulateAppRequest(
                    account_id="manual-1",
                    as_of_date=date(2026, 12, 15),
                    total_equity=1_000_000.0,
                    items=(
                        BatchSimulateItemRequest(
                            plan_id="plan-will-700", industry="电子"
                        ),
                    ),
                )
            )
        assert exc_info.value.details["code"] == "ACCOUNT_BASE_OVERRIDE_FORBIDDEN"
    finally:
        pool.close_all()


@pytest.mark.integration
@settings(max_examples=25, deadline=None)
@given(
    ops=st.lists(
        st.one_of(
            st.tuples(
                st.just("confirm"),
                st.sampled_from([100, 200, 300, 400]),
                st.integers(min_value=10000, max_value=12000),
                st.integers(min_value=0, max_value=59),
            ),
            st.tuples(st.just("withdraw"), st.just(0), st.just(0), st.just(0)),
            st.tuples(st.just("book"), st.just(0), st.just(0), st.just(0)),
            st.tuples(st.just("undo"), st.just(0), st.just(0), st.just(0)),
        ),
        min_size=5,
        max_size=20,
    )
)
def test_hypothesis_multifill_ledger_conservation_and_immutable_reversal(
    ops: list[tuple[str, int, int, int]],
) -> None:
    """Property test over real SQLite + ManualAccountCommandHandler + Rebuilder."""
    with tempfile.TemporaryDirectory(prefix="ditto-n3a-prop-") as tmpdir:
        pool, journal, _store, _manual, service = _seed_trading_runtime(
            Path(tmpdir) / "trading.sqlite",
            initial_cash=Decimal("500000.00"),
            initial_shares=Decimal("700"),
            initial_price=Decimal("100.00"),
        )
        try:
            service.upsert_plan(
                UpsertSignalPlanCommand(
                    plan_id="plan-prop",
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
            prev_event_count = len(journal.list_events("manual-1"))
            prev_leg_count = 0
            account = journal.get_account("manual-1")
            assert account is not None
            rebuilder = AccountLedgerRebuilder()

            for step_idx, (kind, shares, price_cents, minute) in enumerate(ops):
                view = service.get_plan("plan-prop")
                if kind == "confirm":
                    price = Decimal(price_cents) / Decimal("100")
                    if (
                        view.plan.confirmed_pending is None
                        and view.plan.status
                        not in {"fully_booked", "vetoed", "blocked"}
                        and 0 < shares <= view.progress.remaining_shares
                    ):
                        service.confirm_leg(
                            ConfirmLegCommand(
                                plan_id="plan-prop",
                                shares=shares,
                                price=price,
                                executed_at=f"10:{minute:02d}:00",
                            )
                        )
                elif kind == "withdraw":
                    if view.plan.confirmed_pending is not None:
                        before_n = len(journal.list_events("manual-1"))
                        service.withdraw_confirmation(
                            "plan-prop",
                            account_id="manual-1",
                            expected_plan_version=view.plan.plan_version,
                        )
                        assert len(journal.list_events("manual-1")) == before_n
                elif kind == "book":
                    if view.plan.confirmed_pending is not None:
                        service.book_confirmed_leg(
                            BookConfirmedLegCommand(
                                plan_id="plan-prop",
                                actor="prop",
                                trade_date="2026-12-15",
                                settlement_date="2026-12-15",
                            )
                        )
                elif kind == "undo":
                    active_legs = [
                        leg for leg in view.plan.legs if leg.status == "active"
                    ]
                    if view.plan.confirmed_pending is not None:
                        with pytest.raises(AppConflictError):
                            service.undo_last_booked_leg(
                                UndoLastBookedLegCommand(
                                    plan_id="plan-prop",
                                    actor="prop",
                                    note=f"blocked-{step_idx}",
                                )
                            )
                    elif active_legs:
                        before_n = len(journal.list_events("manual-1"))
                        res = service.undo_last_booked_leg(
                            UndoLastBookedLegCommand(
                                plan_id="plan-prop",
                                actor="prop",
                                note=f"undo-{step_idx}",
                            )
                        )
                        after_events = journal.list_events("manual-1")
                        assert len(after_events) == before_n + 1
                        assert after_events[-1].event_type is AccountEventType.REVERSAL
                        assert (
                            after_events[-1].reverses_event_id
                            == res.reversed_leg.manual_entry_id
                        )

                cur = service.get_plan("plan-prop")
                assert (
                    cur.progress.booked_shares
                    + cur.progress.confirmed_pending_shares
                    + cur.progress.remaining_shares
                    == cur.plan.planned_shares
                )
                assert len(cur.plan.legs) >= prev_leg_count
                prev_leg_count = len(cur.plan.legs)

                events = journal.list_events("manual-1")
                assert len(events) >= prev_event_count
                prev_event_count = len(events)

                # Full ledger rebuild verifies intact hash chain & non-negativity
                snap = rebuilder.rebuild(
                    account=account,
                    events=events,
                    as_of="2026-12-15",
                )
                assert snap.cash.available >= Decimal("0")
                pos_qty = sum(
                    (
                        p.quantity
                        for p in snap.positions
                        if int(p.instrument_id) == 603501
                    ),
                    Decimal("0"),
                )
                assert pos_qty == Decimal(700 - cur.progress.booked_shares)
        finally:
            pool.close_all()


@pytest.mark.integration
def test_r03_duplicate_undo_and_stop_remaining_and_cross_channel_statement_dedup(
    tmp_path: Path,
) -> None:
    """C1.3/C1.4: Duplicate undo, stop-remaining, and cross-channel dedup."""
    pool, journal, _plan_store, manual_handler, service = _seed_trading_runtime(
        tmp_path / "c1_r03.sqlite",
        initial_cash=Decimal("278000.00"),  # -70000 buy = 208000 cash after seed
        initial_shares=Decimal("700"),
        initial_price=Decimal("100.00"),
    )
    try:
        service.upsert_plan(
            UpsertSignalPlanCommand(
                plan_id="plan-r03",
                account_id="manual-1",
                signal_date="2026-12-15",
                basis_close_date="2026-12-14",
                earliest_executable_date="2026-12-15",
                instrument_id=603501,
                side="sell",
                planned_shares=700,
                plan_price=Decimal("60.00"),
            )
        )
        # Book leg 1 (400 @ 60 -> +24,000 => 232,000)
        service.confirm_leg(
            ConfirmLegCommand(
                plan_id="plan-r03",
                shares=400,
                price=Decimal("60.00"),
                executed_at="10:15:00",
            )
        )
        leg1 = service.book_confirmed_leg(
            BookConfirmedLegCommand(
                plan_id="plan-r03",
                actor="trader",
                trade_date="2026-12-15",
                settlement_date="2026-12-15",
                external_reference="ORD-LEG-1",
            )
        ).booked_leg
        # Book leg 2 (200 @ 60 -> +12,000 => 244,000)
        service.confirm_leg(
            ConfirmLegCommand(
                plan_id="plan-r03",
                shares=200,
                price=Decimal("60.00"),
                executed_at="10:25:00",
            )
        )
        leg2_res = service.book_confirmed_leg(
            BookConfirmedLegCommand(
                plan_id="plan-r03",
                actor="trader",
                trade_date="2026-12-15",
                settlement_date="2026-12-15",
                external_reference="ORD-LEG-2",
            )
        )
        leg2 = leg2_res.booked_leg
        v_before_undo = leg2_res.plan.plan_version

        # First undo targeting leg2 with stable key -> cash 232,000, booked 400
        undo1 = service.undo_last_booked_leg(
            UndoLastBookedLegCommand(
                plan_id="plan-r03",
                actor="trader",
                account_id="manual-1",
                expected_plan_version=v_before_undo,
                target_leg_id=leg2.leg_id,
                idempotency_key="idem-undo-leg2",
                note="retry-safe undo",
            )
        )
        assert undo1.reversed_leg.leg_id == leg2.leg_id
        assert undo1.progress.booked_shares == 400

        # Exact duplicate retry with same key & payload replays without reversing leg1!
        undo2 = service.undo_last_booked_leg(
            UndoLastBookedLegCommand(
                plan_id="plan-r03",
                actor="trader",
                account_id="manual-1",
                expected_plan_version=v_before_undo,
                target_leg_id=leg2.leg_id,
                idempotency_key="idem-undo-leg2",
                note="retry-safe undo",
            )
        )
        assert undo2.reversed_leg.leg_id == leg2.leg_id
        assert undo2.progress.booked_shares == 400
        assert undo2.plan.legs[0].leg_id == leg1.leg_id
        assert undo2.plan.legs[0].status == "active"

        acct = journal.get_account("manual-1")
        assert acct is not None
        snap = AccountLedgerRebuilder().rebuild(
            account=acct,
            events=journal.list_events("manual-1"),
            as_of="2026-12-15",
        )
        assert snap.cash.available == Decimal("232000.00")

        # C1.4 cross-channel statement dedup against leg1 (ORD-LEG-1)
        csv_dup = (
            "event_type,trade_date,settlement_date,instrument_id,quantity,price,fees,tax,external_reference\n"
            "sell,2026-12-15,2026-12-15,603501,400,60.00,0,0,ORD-LEG-1\n"
        )
        prev_dup = manual_handler.preview_statement_import(
            account_id="manual-1",
            raw_content=csv_dup,
            actor="importer",
            parser_format="ditto_csv",
        )
        assert prev_dup.duplicate_count == 1
        assert prev_dup.items[0].status == "duplicate"
        assert prev_dup.items[0].matched_event_id == leg1.manual_entry_id

        csv_distinct = (
            "event_type,trade_date,settlement_date,instrument_id,quantity,price,fees,tax,external_reference\n"
            "sell,2026-12-15,2026-12-15,603501,100,60.00,0,0,ORD-DISTINCT-A\n"
        )
        prev_distinct = manual_handler.preview_statement_import(
            account_id="manual-1",
            raw_content=csv_distinct,
            actor="importer",
            parser_format="ditto_csv",
        )
        assert prev_distinct.new_count == 1

        csv_ambig = (
            "event_type,trade_date,settlement_date,instrument_id,quantity,price,fees,tax,external_reference\n"
            "sell,2026-12-15,2026-12-15,603501,400,60.00,5.00,0,\n"
        )
        prev_ambig = manual_handler.preview_statement_import(
            account_id="manual-1",
            raw_content=csv_ambig,
            actor="importer",
            parser_format="ditto_csv",
        )
        assert prev_ambig.ambiguous_count == 1
        assert prev_ambig.can_commit is False
        assert prev_ambig.items[0].fee_diff_cny == Decimal("5.00")

        # Stop remaining preserves planned_shares=700 & actionable_remaining_shares=0
        from ditto_application.processes.portfolio.signal_plans import (
            StopRemainingCommand,
        )

        stopped = service.stop_remaining(
            StopRemainingCommand(
                plan_id="plan-r03",
                reason="收盘前停止余量",
                account_id="manual-1",
                expected_plan_version=undo1.plan.plan_version,
            )
        )
        assert stopped.plan.planned_shares == 700
        assert stopped.progress.stopped_remaining_shares == 300
        assert stopped.progress.actionable_remaining_shares == 0

        # Same-key replay omitting previously non-empty note must fail with 409
        with pytest.raises(AppConflictError, match="payload mismatch on note"):
            service.undo_last_booked_leg(
                UndoLastBookedLegCommand(
                    plan_id="plan-r03",
                    actor="trader",
                    account_id="manual-1",
                    expected_plan_version=v_before_undo,
                    target_leg_id=leg2.leg_id,
                    idempotency_key="idem-undo-leg2",
                    note="",
                )
            )
    finally:
        pool.close_all()


@pytest.mark.integration
def test_unveto_legacy_plan_preserves_sibling_strategy_veto_and_rejects_sep(
    tmp_path: Path,
) -> None:
    """C1.1/C1.4: Legacy plan veto/unveto never wipes sibling strategy vetoes."""
    from ditto_application.processes.portfolio.signal_plans import VetoPlanAudit
    from ditto_execution.signal_vetoes import SignalVetoInput
    from ditto_execution.storage.sqlite.signal_vetoes import SQLiteSignalVetoStore

    pool, journal, plan_store, manual_handler, base_svc = _seed_trading_runtime(
        tmp_path / "c1_veto_scope.sqlite",
        opening_date="2026-06-04",
        initial_cash=Decimal("100000.00"),
        initial_shares=Decimal("0"),
        initial_price=Decimal("10.00"),
    )
    try:
        veto_store = SQLiteSignalVetoStore(pool)
        veto_store.init_schema()
        service = SignalExecutionPlanService(
            store=plan_store,
            manual_ledger=ManualAccountCommandLedgerAdapter(
                manual_handler, journal=journal
            ),
            veto_store=veto_store,
            clock=lambda: datetime(2026, 6, 5, 10, 0, tzinfo=UTC),
        )
        # Reject reserved delimiter in signal_id
        with pytest.raises(ValueError, match="::acct::"):
            veto_store.record_signal_veto(
                SignalVetoInput(
                    signal_id="bad::acct::inject",
                    strategy_id="strat-b",
                    signal_date=date(2026, 6, 5),
                    instrument_id=603501,
                    ticker="603501.SH",
                    direction="buy",
                    signal_weight=0.1,
                    reference_price=60.0,
                    veto_reason_code="PA_EXHAUSTION",
                    account_id="manual-1",
                )
            )
        # Refuse unscoped delete_signal_vetoes
        with pytest.raises(ValueError, match="requires signal_id or strategy_id"):
            veto_store.delete_signal_vetoes(
                signal_date=date(2026, 6, 5),
                instrument_id=603501,
                account_id="manual-1",
            )
        # Sibling strategy B veto on same date/instrument/account
        veto_store.record_signal_veto(
            SignalVetoInput(
                signal_id="sig-b",
                strategy_id="strat-b",
                signal_date=date(2026, 6, 5),
                instrument_id=603501,
                ticker="603501.SH",
                direction="sell",
                signal_weight=0.2,
                reference_price=60.0,
                veto_reason_code="ICT_FVG",
                account_id="manual-1",
            )
        )
        # Legacy plan without signal_id / strategy_id on T+1 earliest_executable_date
        service.upsert_plan(
            UpsertSignalPlanCommand(
                plan_id="plan-legacy-veto",
                account_id="manual-1",
                signal_date="2026-06-05",
                basis_close_date="2026-06-04",
                earliest_executable_date="2026-06-08",
                instrument_id=603501,
                side="buy",
                planned_shares=100,
                plan_price=Decimal("60.00"),
            )
        )
        service.veto_plan(
            "plan-legacy-veto",
            account_id="manual-1",
            audit=VetoPlanAudit(
                signal_id="sig-a",
                strategy_id="strat-a",
                veto_reason_code="WYCKOFF_UTAD",
                ticker="603501.SH",
            ),
        )
        service.unveto_plan("plan-legacy-veto", account_id="manual-1")
        # T+1 exact same-key book retry with trade_date=None must replay cleanly
        service.confirm_leg(
            ConfirmLegCommand(
                plan_id="plan-legacy-veto",
                shares=100,
                price=Decimal("60.00"),
                executed_at="10:00:00",
            )
        )
        book_cmd = BookConfirmedLegCommand(
            plan_id="plan-legacy-veto",
            actor="trader",
            idempotency_key="idem-t1-book",
        )
        b1 = service.book_confirmed_leg(book_cmd)
        b2 = service.book_confirmed_leg(book_cmd)
        assert b1.booked_leg.leg_id == b2.booked_leg.leg_id
        remaining = veto_store.list_signal_vetoes(
            start_date=date(2026, 6, 5),
            end_date=date(2026, 6, 5),
            account_id="manual-1",
        )
        assert [r.strategy_id for r in remaining] == ["strat-b"]
        assert remaining[0].signal_id == "sig-b"
        _ = base_svc
    finally:
        pool.close_all()
