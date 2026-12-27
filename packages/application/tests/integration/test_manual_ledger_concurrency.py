"""Manual commands on two real connections, with the same prefix held at read time."""

from __future__ import annotations

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from threading import Barrier, Event

import pytest
from ditto_application.commands.account_ledger import (
    CorrectManualEventCommand,
    ManualAccountCommandHandler,
    ManualEventInput,
    RecordManualEventCommand,
    ReverseManualEventCommand,
)
from ditto_application.exceptions import AppCommandError, AppConflictError
from ditto_application.queries.account_ledger import AccountLedgerQuery
from ditto_execution.storage.sqlite.account_journal import (
    AccountJournalConflictError,
    SqliteAccountEventJournal,
)
from ditto_kernel.identity import InstrumentId
from ditto_platform.foundation import SQLiteClient, SQLitePool
from ditto_portfolio.account_ledger import (
    AccountDefinition,
    AccountEvent,
    AccountEventType,
    AccountKind,
    ledger_hash,
)
from ditto_portfolio.account_projection import AccountLedgerRebuilder

_NOW = datetime(2026, 12, 25, 6, 30, tzinfo=UTC)
_ACCOUNT = AccountDefinition(
    account_id="cash",
    kind=AccountKind.MANUAL,
    name="cash",
    currency="CNY",
    opened_at=_NOW,
)


def _handler(store: SqliteAccountEventJournal) -> ManualAccountCommandHandler:
    return ManualAccountCommandHandler(journal=store, clock=lambda: _NOW)


def _cash(
    key: str, amount: str, *, day: str = "2026-12-23"
) -> RecordManualEventCommand:
    return RecordManualEventCommand(
        account_id="cash",
        event=ManualEventInput(
            event_type=AccountEventType.OPENING_CASH
            if key == "open"
            else AccountEventType.WITHDRAWAL,
            gross_amount=Decimal(amount),
            actor="user",
            idempotency_key=key,
            trade_date=day,
            settlement_date=day,
        ),
    )


def _seed(path: str) -> None:
    with SqliteAccountEventJournal(path) as store:
        store.create_account(_ACCOUNT)
        _handler(store).record(_cash("open", "1000", day="2026-12-22"))


def _race(
    path: str,
    first: RecordManualEventCommand,
    second: RecordManualEventCommand,
) -> list[str]:
    gate = Barrier(2, timeout=5)
    committed = Event()

    class PausedJournal(SqliteAccountEventJournal):
        paused = False
        wait_for_winner = False

        def list_events(self, account_id: str) -> tuple[AccountEvent, ...]:
            snapshot = super().list_events(account_id)
            if not self.paused:
                self.paused = True
                gate.wait()
                if self.wait_for_winner:
                    assert committed.wait(timeout=5)
            return snapshot

    def submit(index: int) -> str:
        store = PausedJournal(path, ensure_schema=False)
        store.wait_for_winner = index == 1
        with store:
            try:
                return _handler(store).record((first, second)[index]).status
            except AppCommandError as exc:
                return str(exc)
            finally:
                if index == 0:
                    committed.set()

    with ThreadPoolExecutor(max_workers=2) as pool:
        return list(pool.map(submit, (0, 1)))


@pytest.mark.parametrize(("first", "second"), [("A", "B"), ("B", "A")])
def test_two_withdrawals_share_only_the_committed_remaining_cash(
    tmp_path: Path, first: str, second: str
) -> None:
    path = str(tmp_path / "ledger.sqlite")
    _seed(path)
    winner, loser = _race(path, _cash(first, "800"), _cash(second, "800"))
    assert winner == "created"
    assert "insufficient available cash" in loser
    with SqliteAccountEventJournal(path, ensure_schema=False) as reopened:
        events = reopened.list_events("cash")
        assert [ev.idempotency_key for ev in events] == ["open", first]
        snapshot = AccountLedgerRebuilder().rebuild(
            account=_ACCOUNT, events=events, as_of="2026-12-23"
        )
        assert snapshot.cash.available == Decimal("200")
        assert snapshot.ledger_hash == ledger_hash(events)
        with pytest.raises(AppConflictError, match="payload conflict"):
            _handler(reopened).record(_cash(first, "801"))
        assert reopened.list_events("cash") == events


@pytest.mark.parametrize(
    ("key", "amount", "status", "count"),
    [
        ("B", "400", "created", 3),
        ("A", "800", "replayed", 2),
        ("A", "801", "idempotency_key payload conflict", 2),
    ],
)
def test_independent_intents_and_exact_replays(
    tmp_path: Path, key: str, amount: str, status: str, count: int
) -> None:
    path = str(tmp_path / "ledger.sqlite")
    _seed(path)
    first = _cash("A", "400" if key == "B" else "800")
    assert _race(path, first, _cash(key, amount)) == ["created", status]
    with SqliteAccountEventJournal(path, ensure_schema=False) as store:
        events = store.list_events("cash")
        assert len(events) == count
        assert _handler(store).record(first).event == events[1]
        assert AccountLedgerRebuilder().rebuild(
            account=_ACCOUNT, events=events, as_of="2026-12-23"
        ).cash.available == Decimal("200")


def test_same_inventory_cannot_be_sold_twice(tmp_path: Path) -> None:
    path = str(tmp_path / "ledger.sqlite")
    _seed(path)

    def trade(key: str, kind: AccountEventType, day: str) -> RecordManualEventCommand:
        return RecordManualEventCommand(
            account_id="cash",
            event=ManualEventInput(
                event_type=kind,
                actor="user",
                idempotency_key=key,
                trade_date=day,
                settlement_date=day,
                instrument_id=InstrumentId(600519),
                price=Decimal("10"),
                quantity=Decimal("100"),
            ),
        )

    with SqliteAccountEventJournal(path, ensure_schema=False) as store:
        _handler(store).record(trade("buy", AccountEventType.BUY, "2026-12-22"))
    winner, loser = _race(
        path,
        trade("A", AccountEventType.SELL, "2026-12-23"),
        trade("B", AccountEventType.SELL, "2026-12-23"),
    )
    assert winner == "created"
    assert "insufficient available position" in loser
    with SqliteAccountEventJournal(path, ensure_schema=False) as store:
        events = store.list_events("cash")
        assert len(events) == 3
        assert (
            AccountLedgerRebuilder()
            .rebuild(account=_ACCOUNT, events=events, as_of="2026-12-23")
            .positions
            == ()
        )


@pytest.mark.parametrize("delayed_opening", [True, False])
def test_merge_cannot_break_a_future_settlement_or_oversell(
    tmp_path: Path,
    *,
    delayed_opening: bool,
) -> None:
    path = str(tmp_path / "merge.sqlite")
    _seed(path)

    def position(
        key: str, event_type: AccountEventType, day: int, due: int, qty: int
    ) -> RecordManualEventCommand:
        price = Decimal("0") if event_type is AccountEventType.MERGE else Decimal("10")
        return RecordManualEventCommand(
            account_id="cash",
            event=ManualEventInput(
                event_type=event_type,
                actor="user",
                idempotency_key=key,
                trade_date=f"2026-12-{day}",
                settlement_date=f"2026-12-{due}",
                instrument_id=InstrumentId(600519),
                price=price,
                quantity=Decimal(qty),
                gross_amount=price * qty,
            ),
        )

    with SqliteAccountEventJournal(path, ensure_schema=False) as store:
        handler = _handler(store)
        handler.record(
            position(
                "seed",
                AccountEventType.TRANSFER_IN,
                22,
                25 if delayed_opening else 22,
                100,
            )
        )
        if delayed_opening:
            with pytest.raises(AppCommandError, match="available quantity"):
                handler.record(position("too-soon", AccountEventType.MERGE, 23, 24, 50))
        handler.record(position("merge", AccountEventType.MERGE, 23, 25, 80))
        with pytest.raises(AppCommandError, match="insufficient available position"):
            handler.record(position("sell", AccountEventType.SELL, 24, 24, 50))
    with SqliteAccountEventJournal(path, ensure_schema=False) as store:
        events = store.list_events("cash")
        assert len(events) == 3
        for day in (23, 24, 25):
            snapshot = AccountLedgerRebuilder().rebuild(
                account=_ACCOUNT, events=events, as_of=f"2026-12-{day}"
            )
            current = snapshot.positions[0]
            assert current.quantity == 20
            assert current.available_quantity == (
                0 if delayed_opening and day < 25 else 20
            )
        _handler(store).record(position("legal", AccountEventType.SELL, 25, 25, 20))


def test_backfill_cannot_spend_later_funding(tmp_path: Path) -> None:
    path = str(tmp_path / "ledger.sqlite")
    _seed(path)
    with SqliteAccountEventJournal(path, ensure_schema=False) as store:
        handler = _handler(store)
        handler.record(_cash("later", "200", day="2026-12-25"))
        assert handler.record(_cash("A", "400")).status == "created"
        with pytest.raises(AppCommandError, match="insufficient available cash"):
            handler.record(_cash("B", "100", day="2026-12-21"))
        assert len(store.list_events("cash")) == 3


_BATCH = """event_type,trade_date,settlement_date,gross_amount
withdrawal,2026-12-23,2026-12-23,200
withdrawal,2026-12-24,2026-12-24,600
"""


def test_preview_and_commit_both_reject_a_backdated_withdrawal_before_funding(
    tmp_path: Path,
) -> None:
    path = str(tmp_path / "ledger.sqlite")
    _seed(path)
    with SqliteAccountEventJournal(path, ensure_schema=False) as store:
        handler = _handler(store)
        funding = _cash("later", "1000", day="2026-12-24")
        handler.record(
            replace(
                funding,
                event=replace(funding.event, event_type=AccountEventType.DEPOSIT),
            )
        )
        content = _BATCH.replace(",200", ",1200")
        preview = handler.preview_statement_import(
            account_id="cash", raw_content=content, actor="user"
        )
        assert not preview.can_commit
        assert (
            preview.after_cash_available
            == preview.before_cash_available
            == Decimal("2000")
        )
        result = handler.import_csv(account_id="cash", csv_text=content, actor="user")
        assert result.failed_count == 1
        assert len(store.list_events("cash")) == 2
        # Day-0 and earlier rows are already covered by opening, not new posts.
        prior = _BATCH.replace("12-23", "12-21")
        seen = handler.preview_statement_import(
            account_id="cash", raw_content=prior, actor="user"
        )
        assert seen.can_commit
        assert seen.duplicate_count == 1
        done = handler.import_csv(
            account_id="cash",
            csv_text=prior,
            actor="user",
            expected_ledger_hash=seen.ledger_hash,
        )
        assert done.imported_count == 1
        assert done.replayed_count == 0
        replay = handler.import_csv(
            account_id="cash",
            csv_text=prior,
            actor="user",
            expected_ledger_hash=seen.ledger_hash,
        )
        assert replay.replayed_count == 1
        assert replay.event_ids == done.event_ids
        assert len(store.list_events("cash")) == 3


def test_import_validates_against_the_same_revision_it_commits(tmp_path: Path) -> None:
    path = str(tmp_path / "ledger.sqlite")
    _seed(path)

    class InterleavedJournal(SqliteAccountEventJournal):
        changed = False

        def list_events(self, account_id: str) -> tuple[AccountEvent, ...]:
            prefix = super().list_events(account_id)
            if not self.changed:
                self.changed = True
                with SqliteAccountEventJournal(path, ensure_schema=False) as other:
                    _handler(other).record(_cash("other", "400"))
            return prefix

    with InterleavedJournal(path, ensure_schema=False) as store:
        with pytest.raises(AppConflictError, match="ledger changed"):
            _handler(store).import_csv(account_id="cash", csv_text=_BATCH, actor="user")
    with SqliteAccountEventJournal(path, ensure_schema=False) as reopened:
        assert [ev.idempotency_key for ev in reopened.list_events("cash")] == [
            "open",
            "other",
        ]
        result = _handler(reopened).import_csv(
            account_id="cash", csv_text=_BATCH, actor="user"
        )
        assert result.failed_count == 1
        assert len(reopened.list_events("cash")) == 2


def test_distinct_accounts_may_share_a_key(tmp_path: Path) -> None:
    path = str(tmp_path / "ledger.sqlite")
    _seed(path)
    with SqliteAccountEventJournal(path, ensure_schema=False) as store:
        store.create_account(replace(_ACCOUNT, account_id="other"))
        _handler(store).record(replace(_cash("open", "1000"), account_id="other"))
    assert _race(
        path, _cash("A", "800"), replace(_cash("A", "800"), account_id="other")
    ) == ["created", "created"]
    with SqliteAccountEventJournal(path, ensure_schema=False) as reopened:
        a, b = (reopened.list_events(account) for account in ("cash", "other"))
        assert len(a) == len(b) == 2
        assert a[1].event_id != b[1].event_id


def test_failed_second_insert_and_busy_writer_leave_the_exact_prefix(
    tmp_path: Path,
) -> None:
    path = str(tmp_path / "ledger.sqlite")
    _seed(path)
    pool = SQLitePool(path, synchronous="FULL")
    try:
        client = SQLiteClient(pool)
        client.conn.execute("PRAGMA busy_timeout=1")
        with SqliteAccountEventJournal(client, ensure_schema=False) as store:
            prefix = store.list_events("cash")
            with closing(sqlite3.connect(path)) as other:
                other.execute("BEGIN IMMEDIATE")
                with pytest.raises(sqlite3.OperationalError, match="locked"):
                    _handler(store).record(_cash("A", "800"))
                other.rollback()
            client.conn.execute(
                """CREATE TEMP TRIGGER reject_tail BEFORE INSERT ON ledger_event
                WHEN NEW.trade_date = '2026-12-24'
                BEGIN SELECT RAISE(ABORT, 'reject tail'); END"""
            )
            with pytest.raises(AccountJournalConflictError):
                _handler(store).import_csv(
                    account_id="cash", csv_text=_BATCH, actor="user"
                )
            assert not client.conn.in_transaction
    finally:
        pool.close_all()
    with SqliteAccountEventJournal(path, ensure_schema=False) as reopened:
        assert reopened.list_events("cash") == prefix
        assert _handler(reopened).record(_cash("A", "800")).status == "created"


def test_backfilled_reversal_rechecks_prior_controls_at_its_own_date(
    tmp_path: Path,
) -> None:
    path = str(tmp_path / "ledger.sqlite")
    _seed(path)
    with SqliteAccountEventJournal(path, ensure_schema=False) as store:
        handler = _handler(store)

        def reverse(day: str, key: str, target: AccountEvent) -> AccountEvent:
            event = handler.reverse(
                ReverseManualEventCommand(
                    account_id="cash",
                    actor="user",
                    note="duplicate",
                    trade_date=day,
                    settlement_date=day,
                    idempotency_key=key,
                    reverses_event_id=target.event_id,
                    expected_ledger_hash=ledger_hash(store.list_events("cash")),
                )
            ).event
            assert event is not None
            return event

        (initial,) = store.list_events("cash")
        first = reverse("2026-12-23", "first", initial)
        reverse("2026-12-25", "restore", first)
        with pytest.raises(AppConflictError, match="already corrected or reversed"):
            handler.correct(
                CorrectManualEventCommand(
                    account_id="cash",
                    corrects_event_id=initial.event_id,
                    replacement=replace(
                        _cash("open", "900", day="2026-12-24").event,
                        idempotency_key="late-note",
                    ),
                    expected_ledger_hash=ledger_hash(store.list_events("cash")),
                )
            )
        with pytest.raises(AppCommandError, match="already reversed"):
            reverse("2026-12-24", "backfill", initial)

    with SqliteAccountEventJournal(path, ensure_schema=False) as reopened:
        events = reopened.list_events("cash")
        assert len(events) == 3
        for day, cash in [(22, 1000), (23, 0), (24, 0), (25, 1000)]:
            assert (
                AccountLedgerRebuilder()
                .rebuild(account=_ACCOUNT, events=events, as_of=f"2026-12-{day}")
                .cash.available
                == cash
            )


def test_settled_debit_cannot_precede_funding_but_same_day_clearing_is_valid(
    tmp_path: Path,
) -> None:
    path = str(tmp_path / "ledger.sqlite")
    with SqliteAccountEventJournal(path) as store:
        store.create_account(_ACCOUNT)
        handler = _handler(store)
        handler.record(_cash("open", "100", day="2026-12-22"))
        funding = _cash("fund", "800", day="2026-12-22")
        handler.record(
            replace(
                funding,
                event=replace(
                    funding.event,
                    event_type=AccountEventType.DEPOSIT,
                    settlement_date="2026-12-25",
                ),
            )
        )
        debit = _cash("debit", "800")
        with pytest.raises(AppCommandError, match="settled cash"):
            handler.record(
                replace(debit, event=replace(debit.event, settlement_date="2026-12-24"))
            )
        handler.record(
            replace(debit, event=replace(debit.event, settlement_date="2026-12-25"))
        )
        events = store.list_events("cash")
        assert len(events) == 3
        for day in (23, 24, 25):
            assert (
                AccountLedgerRebuilder()
                .rebuild(account=_ACCOUNT, events=events, as_of=f"2026-12-{day}")
                .cash.settled
                == 100
            )


def test_reversal_preview_uses_the_same_settlement_check_as_commit(
    tmp_path: Path,
) -> None:
    with SqliteAccountEventJournal(str(tmp_path / "reversal.sqlite")) as store:
        store.create_account(_ACCOUNT)
        handler = _handler(store)
        opening = handler.record(_cash("open", "800", day="2026-12-22")).event
        assert opening is not None
        funding = _cash("fund", "800")
        handler.record(
            replace(
                funding,
                event=replace(
                    funding.event,
                    event_type=AccountEventType.DEPOSIT,
                    settlement_date="2026-12-25",
                ),
            )
        )
        debit = _cash("debit", "800", day="2026-12-24")
        handler.record(debit)
        for day in ("2026-12-24", "2026-12-25"):
            preview = AccountLedgerQuery(journal=store).preview_reversal(
                account_id="cash",
                reverses_event_id=opening.event_id,
                trade_date=day,
                settlement_date=day,
            )
            assert preview.ledger_hash == ledger_hash(store.list_events("cash"))
            reverse = ReverseManualEventCommand(
                account_id="cash",
                actor="user",
                note="retry",
                trade_date=day,
                settlement_date=day,
                idempotency_key=day,
                reverses_event_id=opening.event_id,
                expected_ledger_hash=preview.ledger_hash,
            )
            if day == "2026-12-24":
                assert not preview.can_reverse
                assert "settled cash" in (preview.reason or "")
                with pytest.raises(AppCommandError, match="settled cash"):
                    handler.reverse(reverse)
            else:
                assert preview.can_reverse
                assert preview.after_cash_available == 0
                assert handler.reverse(reverse).event is not None
