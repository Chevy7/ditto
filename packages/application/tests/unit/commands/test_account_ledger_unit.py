"""Application account commands preserve immutable and idempotent semantics."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

import pytest
from ditto_application.commands.account_ledger import (
    CorrectManualEventCommand,
    CreateAccountCommand,
    CreateAccountHandler,
    ManualAccountCommandHandler,
    ManualEventInput,
    RecordManualEventCommand,
    ReverseManualEventCommand,
    TradeEventTerms,
)
from ditto_application.exceptions import (
    AppCommandError,
    AppConflictError,
    AppNotFoundError,
)
from ditto_kernel.identity import InstrumentId
from ditto_portfolio.account_ledger import (
    AccountDefinition,
    AccountEvent,
    AccountEventType,
    AccountKind,
    AccountLedgerRevisionConflict,
    ledger_hash,
)
from ditto_portfolio.account_projection import AccountLedgerRebuilder

NOW = datetime(2026, 8, 31, 9, 30, tzinfo=UTC)


class _MemoryJournal:
    def __init__(self) -> None:
        self.accounts: dict[str, AccountDefinition] = {}
        self.events: dict[str, list[AccountEvent]] = {}

    def create_account(self, account: AccountDefinition) -> AccountDefinition:
        existing = self.accounts.get(account.account_id)
        if existing is not None and existing != account:
            raise RuntimeError("identity conflict")
        self.accounts[account.account_id] = account
        self.events.setdefault(account.account_id, [])
        return account

    def get_account(self, account_id: str) -> AccountDefinition | None:
        return self.accounts.get(account_id)

    def append(self, event: AccountEvent) -> AccountEvent:
        self.events[event.account_id].append(event)
        return event

    def append_manual_if_revision(
        self, events: tuple[AccountEvent, ...], *, expected_ledger_hash: str
    ) -> None:
        if ledger_hash(self.list_events(events[0].account_id)) != expected_ledger_hash:
            raise AccountLedgerRevisionConflict("stale ledger revision")
        self.events[events[0].account_id].extend(events)

    def append_if_revision(
        self,
        event: AccountEvent,
        *,
        expected_ledger_hash: str,
    ) -> AccountEvent:
        # 协议成员补齐：按账户流哈希做乐观校验后复用 append 路径；
        # 失配与生产同抛 AccountLedgerRevisionConflict；
        # 时间序守卫未建模（替身无时间轴）。
        current = tuple(self.events.get(event.account_id, ()))
        if ledger_hash(current) != expected_ledger_hash:
            raise AccountLedgerRevisionConflict("stale ledger revision")
        return self.append(event)

    def get_event(self, account_id: str, event_id: str) -> AccountEvent | None:
        return next(
            (
                event
                for event in self.events.get(account_id, [])
                if event.event_id == event_id
            ),
            None,
        )

    def find_by_idempotency_key(
        self,
        account_id: str,
        idempotency_key: str,
    ) -> AccountEvent | None:
        return next(
            (
                event
                for event in self.events.get(account_id, [])
                if event.idempotency_key == idempotency_key
            ),
            None,
        )

    def list_events(self, account_id: str) -> tuple[AccountEvent, ...]:
        return tuple(self.events.get(account_id, []))

    def list_accounts(self) -> tuple[AccountDefinition, ...]:
        return tuple(
            sorted(self.accounts.values(), key=lambda account: account.account_id)
        )


def _create(journal: _MemoryJournal) -> CreateAccountHandler:
    return CreateAccountHandler(journal=journal)


def _manual(journal: _MemoryJournal) -> ManualAccountCommandHandler:
    return ManualAccountCommandHandler(journal=journal, clock=lambda: NOW)


def _create_manual_account(journal: _MemoryJournal) -> None:
    _create(journal).handle(
        CreateAccountCommand(
            account_id="manual-main",
            kind=AccountKind.MANUAL,
            name="我的账户",
            opened_at=NOW,
        )
    )


def test_create_account_is_idempotent_but_never_converts_kind() -> None:
    journal = _MemoryJournal()
    handler = _create(journal)
    command = CreateAccountCommand(
        account_id="manual-main",
        kind=AccountKind.MANUAL,
        name="我的账户",
        opened_at=NOW,
    )

    assert handler.handle(command).status == "created"
    assert handler.handle(command).status == "replayed"
    with pytest.raises(AppConflictError, match="immutable identity"):
        handler.handle(
            CreateAccountCommand(
                account_id=command.account_id,
                kind=AccountKind.PAPER,
                name="Paper",
                opened_at=NOW,
            )
        )


def test_record_manual_event_is_idempotent_and_conflict_detecting() -> None:
    journal = _MemoryJournal()
    _create_manual_account(journal)
    handler = _manual(journal)
    handler.record(
        RecordManualEventCommand(
            account_id="manual-main",
            event=ManualEventInput.cash(
                event_type="opening_cash",
                trade_date="2026-08-31",
                settlement_date="2026-08-31",
                idempotency_key="opening-cash-idemp",
                actor="user:chevy",
                amount=Decimal("100000"),
            ),
        )
    )
    command = RecordManualEventCommand(
        account_id="manual-main",
        event=ManualEventInput.buy_or_sell(
            side="buy",
            trade_date="2026-08-31",
            settlement_date="2026-09-01",
            idempotency_key="buy-600519-1",
            actor="user:chevy",
            instrument_id=InstrumentId(600519),
            terms=TradeEventTerms(
                quantity=Decimal("100"),
                price=Decimal("100"),
                fees=Decimal("5"),
            ),
        ),
    )

    created = handler.record(command)
    replayed = handler.record(command)

    assert created.status == "created"
    assert replayed.status == "replayed"
    assert replayed.event == created.event
    assert len(journal.list_events(command.account_id)) == 2
    with pytest.raises(AppConflictError, match="idempotency_key"):
        handler.record(
            RecordManualEventCommand(
                account_id=command.account_id,
                event=ManualEventInput.buy_or_sell(
                    side="buy",
                    trade_date="2026-08-31",
                    settlement_date="2026-09-01",
                    idempotency_key="buy-600519-1",
                    actor="user:chevy",
                    instrument_id=InstrumentId(600519),
                    terms=TradeEventTerms(
                        quantity=Decimal("200"),
                        price=Decimal("100"),
                    ),
                ),
            )
        )


def test_correction_and_reversal_return_immutable_receipts() -> None:
    journal = _MemoryJournal()
    _create_manual_account(journal)
    handler = _manual(journal)
    opening = handler.record(
        RecordManualEventCommand(
            account_id="manual-main",
            event=ManualEventInput.cash(
                event_type="opening_cash",
                trade_date="2026-08-31",
                settlement_date="2026-08-31",
                idempotency_key="opening",
                actor="user:chevy",
                amount=Decimal("100000"),
            ),
        )
    )
    buy = handler.record(
        RecordManualEventCommand(
            account_id="manual-main",
            event=ManualEventInput.buy_or_sell(
                side="buy",
                trade_date="2026-08-31",
                settlement_date="2026-09-01",
                idempotency_key="buy",
                actor="user:chevy",
                instrument_id=InstrumentId(600519),
                terms=TradeEventTerms(
                    quantity=Decimal("100"),
                    price=Decimal("100"),
                ),
            ),
        )
    )

    # 成功写入的 receipt 一定携带事件；窄化后取不可变事件 id。
    buy_event = buy.event
    assert buy_event is not None
    correction = handler.correct(
        CorrectManualEventCommand(
            account_id="manual-main",
            corrects_event_id=buy_event.event_id,
            replacement=ManualEventInput.buy_or_sell(
                side="buy",
                trade_date="2026-08-31",
                settlement_date="2026-09-01",
                idempotency_key="correct-buy",
                actor="user:chevy",
                instrument_id=InstrumentId(600519),
                terms=TradeEventTerms(
                    quantity=Decimal("100"),
                    price=Decimal("90"),
                ),
            ),
        )
    )
    correction_event = correction.event
    assert correction_event is not None
    reversal = handler.reverse(
        ReverseManualEventCommand(
            account_id="manual-main",
            reverses_event_id=correction_event.event_id,
            trade_date="2026-08-31",
            settlement_date="2026-08-31",
            idempotency_key="reverse-correction",
            actor="user:chevy",
        )
    )
    reversal_event = reversal.event
    assert reversal_event is not None

    assert opening.status == "created"
    assert correction_event.corrects_event_id == buy_event.event_id
    assert reversal_event.reverses_event_id == correction_event.event_id
    assert tuple(
        event.event_type.value for event in journal.list_events("manual-main")
    ) == (
        "opening_cash",
        "buy",
        "correction",
        "reversal",
    )


def test_control_commands_reject_suppressed_targets_and_restore_state() -> None:
    journal = _MemoryJournal()
    _create_manual_account(journal)
    handler = _manual(journal)
    account = journal.get_account("manual-main")
    assert account is not None
    handler.record(
        RecordManualEventCommand(
            account_id="manual-main",
            event=ManualEventInput.cash(
                event_type="opening_cash",
                trade_date="2026-08-31",
                settlement_date="2026-08-31",
                idempotency_key="opening",
                actor="user:chevy",
                amount=Decimal("10000"),
            ),
        )
    )
    buy = handler.record(
        RecordManualEventCommand(
            account_id="manual-main",
            event=ManualEventInput.buy_or_sell(
                side="buy",
                trade_date="2026-08-31",
                settlement_date="2026-09-01",
                idempotency_key="buy",
                actor="user:chevy",
                instrument_id=InstrumentId(600519),
                terms=TradeEventTerms(quantity=Decimal("100"), price=Decimal("10")),
            ),
        )
    )
    buy_event = buy.event
    assert buy_event is not None

    handler.correct(
        CorrectManualEventCommand(
            account_id="manual-main",
            corrects_event_id=buy_event.event_id,
            replacement=ManualEventInput.buy_or_sell(
                side="buy",
                trade_date="2026-08-31",
                settlement_date="2026-09-01",
                idempotency_key="correct-buy",
                actor="user:chevy",
                instrument_id=InstrumentId(600519),
                terms=TradeEventTerms(quantity=Decimal("100"), price=Decimal("12")),
            ),
        )
    )
    corrected_snapshot = AccountLedgerRebuilder().rebuild(
        account=account,
        events=journal.list_events("manual-main"),
        as_of="2026-08-31",
    )
    assert corrected_snapshot.cash.available == Decimal("8800.00")

    # The corrected original stays reversible: the reversal must kill the
    # whole correction chain, not be silently ignored.
    handler.reverse(
        ReverseManualEventCommand(
            account_id="manual-main",
            reverses_event_id=buy_event.event_id,
            trade_date="2026-08-31",
            settlement_date="2026-08-31",
            idempotency_key="reverse-buy",
            actor="user:chevy",
        )
    )
    # Retries of already-recorded controls replay instead of tripping the
    # suppressed-target guard.
    replayed_correction = handler.correct(
        CorrectManualEventCommand(
            account_id="manual-main",
            corrects_event_id=buy_event.event_id,
            replacement=ManualEventInput.buy_or_sell(
                side="buy",
                trade_date="2026-08-31",
                settlement_date="2026-09-01",
                idempotency_key="correct-buy",
                actor="user:chevy",
                instrument_id=InstrumentId(600519),
                terms=TradeEventTerms(quantity=Decimal("100"), price=Decimal("12")),
            ),
        )
    )
    assert replayed_correction.status == "replayed"
    restored = AccountLedgerRebuilder().rebuild(
        account=account,
        events=journal.list_events("manual-main"),
        as_of="2026-08-31",
    )
    assert restored.cash.available == Decimal("10000.00")
    assert restored.positions == ()

    # After the reversal the target is dead: both controls must fail loudly.
    with pytest.raises(AppConflictError, match="already corrected or reversed"):
        handler.correct(
            CorrectManualEventCommand(
                account_id="manual-main",
                corrects_event_id=buy_event.event_id,
                replacement=ManualEventInput.buy_or_sell(
                    side="buy",
                    trade_date="2026-08-31",
                    settlement_date="2026-09-01",
                    idempotency_key="correct-dead",
                    actor="user:chevy",
                    instrument_id=InstrumentId(600519),
                    terms=TradeEventTerms(
                        quantity=Decimal("100"),
                        price=Decimal("9"),
                    ),
                ),
            )
        )
    with pytest.raises(AppConflictError, match="already reversed"):
        handler.reverse(
            ReverseManualEventCommand(
                account_id="manual-main",
                reverses_event_id=buy_event.event_id,
                trade_date="2026-09-01",
                settlement_date="2026-09-01",
                idempotency_key="reverse-dead",
                actor="user:chevy",
            )
        )
    # reverse→correct ends rejected-and-unchanged, i.e. also 恢复原状.
    after_rejections = AccountLedgerRebuilder().rebuild(
        account=account,
        events=journal.list_events("manual-main"),
        as_of="2026-09-01",
    )
    assert after_rejections.cash.available == Decimal("10000.00")
    assert after_rejections.positions == ()


def test_record_manual_event_rejects_unknown_or_non_manual_account() -> None:
    journal = _MemoryJournal()
    handler = _manual(journal)
    deposit = RecordManualEventCommand(
        account_id="missing",
        event=ManualEventInput.cash(
            event_type="deposit",
            trade_date="2026-08-31",
            settlement_date="2026-08-31",
            idempotency_key="deposit",
            actor="user:chevy",
            amount=Decimal("100"),
        ),
    )

    with pytest.raises(AppNotFoundError, match="account not found"):
        handler.record(deposit)

    _create(journal).handle(
        CreateAccountCommand(
            account_id="paper-main",
            kind=AccountKind.PAPER,
            name="Paper",
            opened_at=NOW,
        )
    )
    with pytest.raises(AppConflictError, match="MANUAL account"):
        handler.record(
            RecordManualEventCommand(
                account_id="paper-main",
                event=deposit.event,
            )
        )


def test_attachment_ref_validation_allows_legacy_refs_and_blocks_unsafe_paths() -> None:
    journal = _MemoryJournal()
    _create_manual_account(journal)
    handler = _manual(journal)

    # Legacy single-segment broker statement filenames & opaque receipt ids stay valid.
    ok_receipt = handler.record(
        RecordManualEventCommand(
            account_id="manual-main",
            event=ManualEventInput(
                event_type=AccountEventType.OPENING_CASH,
                trade_date="2026-08-31",
                settlement_date="2026-08-31",
                idempotency_key="att-legacy-ok",
                actor="user:chevy",
                gross_amount=Decimal("1000"),
                net_cash=Decimal("1000"),
                attachment_refs=("stmt.pdf", "receipt:1", "2026/08/snap.png"),
            ),
        )
    )
    assert ok_receipt.event is not None
    assert ok_receipt.event.attachment_refs == (
        "stmt.pdf",
        "receipt:1",
        "2026/08/snap.png",
    )

    for idx, bad_refs in enumerate(
        (
            ("../evil.png",),
            ("/etc/passwd",),
            ("C:evil.png",),
            ("evil.exe",),
            ("2026/08/evil.pdf",),
            ("a.png", "b.png", "c.png", "d.png"),
        )
    ):
        with pytest.raises(AppCommandError):
            handler.record(
                RecordManualEventCommand(
                    account_id="manual-main",
                    event=ManualEventInput(
                        event_type=AccountEventType.DEPOSIT,
                        trade_date="2026-08-31",
                        settlement_date="2026-08-31",
                        idempotency_key=f"att-bad-{idx}",
                        actor="user:chevy",
                        gross_amount=Decimal("10"),
                        net_cash=Decimal("10"),
                        attachment_refs=bad_refs,
                    ),
                )
            )


def test_executed_at_rejects_same_day_future_and_allows_historical_backfill() -> None:
    from zoneinfo import ZoneInfo

    cst = ZoneInfo("Asia/Shanghai")
    # 2026-08-31 10:15:00 CST == 2026-08-31 02:15:00 UTC
    clock_now = datetime(2026, 8, 31, 10, 15, 0, tzinfo=cst)
    journal = _MemoryJournal()
    _create_manual_account(journal)
    handler = ManualAccountCommandHandler(journal=journal, clock=lambda: clock_now)

    handler.record(
        RecordManualEventCommand(
            account_id="manual-main",
            event=ManualEventInput.cash(
                event_type="opening_cash",
                trade_date="2026-08-25",
                settlement_date="2026-08-25",
                idempotency_key="open-exec",
                actor="user:chevy",
                amount=Decimal("200000"),
            ),
        )
    )

    # Historical backfill in 09:15:00-15:00:00 succeeds even at 10:15 CST.
    hist_receipt = handler.record(
        RecordManualEventCommand(
            account_id="manual-main",
            event=ManualEventInput(
                event_type=AccountEventType.BUY,
                trade_date="2026-08-28",
                settlement_date="2026-08-29",
                idempotency_key="hist-buy",
                actor="user:chevy",
                instrument_id=InstrumentId(600519),
                quantity=Decimal("100"),
                price=Decimal("100"),
                executed_at="14:55:00",
            ),
        )
    )
    assert hist_receipt.event is not None
    assert hist_receipt.event.executed_at == "14:55:00"

    # Same-day executed_at <= now_cst succeeds.
    today_ok = handler.record(
        RecordManualEventCommand(
            account_id="manual-main",
            event=ManualEventInput(
                event_type=AccountEventType.BUY,
                trade_date="2026-08-31",
                settlement_date="2026-09-01",
                idempotency_key="today-ok",
                actor="user:chevy",
                instrument_id=InstrumentId(600519),
                quantity=Decimal("100"),
                price=Decimal("100"),
                executed_at="10:15:00",
            ),
        )
    )
    assert today_ok.event is not None
    assert today_ok.event.executed_at == "10:15:00"

    # Same-day executed_at > now_cst is rejected fail-closed.
    with pytest.raises(AppCommandError, match="future"):
        handler.record(
            RecordManualEventCommand(
                account_id="manual-main",
                event=ManualEventInput(
                    event_type=AccountEventType.BUY,
                    trade_date="2026-08-31",
                    settlement_date="2026-09-01",
                    idempotency_key="today-future",
                    actor="user:chevy",
                    instrument_id=InstrumentId(600519),
                    quantity=Decimal("100"),
                    price=Decimal("100"),
                    executed_at="10:15:01",
                ),
            )
        )


@pytest.mark.parametrize(
    ("column_name", "raw_value", "expected"),
    [
        ("executed_at", "09:35:12", "09:35:12"),
        ("成交时间", "9:35", "09:35:00"),
        ("成交时刻", "2026-08-28 14:30:05", "14:30:05"),
        ("委托成交时间", "093512", "09:35:12"),
    ],
)
def test_csv_import_detects_and_normalizes_executed_at_columns(
    column_name: str,
    raw_value: str,
    expected: str,
) -> None:
    journal = _MemoryJournal()
    _create_manual_account(journal)
    handler = _manual(journal)
    handler.record(
        RecordManualEventCommand(
            account_id="manual-main",
            event=ManualEventInput.cash(
                event_type="opening_cash",
                trade_date="2026-08-25",
                settlement_date="2026-08-25",
                idempotency_key="open-csv",
                actor="user:chevy",
                amount=Decimal("200000"),
            ),
        )
    )

    csv_text = (
        f"event_type,trade_date,settlement_date,instrument_id,quantity,price,{column_name}\n"
        f"buy,2026-08-28,2026-08-29,600519,100,100,{raw_value}\n"
    )
    result = handler.import_csv(
        account_id="manual-main",
        csv_text=csv_text,
        actor="user:chevy",
    )
    assert result.failed_count == 0, result.errors
    assert result.imported_count == 1
    imported = journal.get_event("manual-main", result.event_ids[0])
    assert imported is not None
    assert imported.executed_at == expected


def test_import_csv_reverse_chronological_ths_atomic_and_reordered_reimport() -> None:
    """Regression (#9 & #10): reverse THS commits atomically & re-imports cleanly."""
    journal = _MemoryJournal()
    CreateAccountHandler(journal=journal).handle(
        CreateAccountCommand.manual(
            account_id="manual-ths",
            name="THS Account",
            opened_at=datetime(2026, 1, 1, tzinfo=UTC),
        )
    )

    def _resolver(symbol: str, trade_date: object) -> int | None:
        del trade_date
        return 600519 if symbol in {"600519", "600519.SH"} else None

    handler = ManualAccountCommandHandler(
        journal=journal,
        clock=lambda: datetime(2026, 6, 10, 8, 0, tzinfo=UTC),
        symbol_resolver=_resolver,
    )

    # 1. Reverse-ordered THS export (SELL -> BUY -> DEPOSIT with 成交金额=0.00)
    reverse_ths = "\n".join(
        [
            "成交日期\t成交时间\t证券代码\t证券名称\t业务名称\t成交数量\t成交均价\t成交金额\t发生金额\t佣金\t印花税",
            "20260605\t14:00:00\t600519\t贵州茅台\t证券卖出\t100\t12.00\t1200.00\t1193.80\t5.00\t1.20",
            "20260604\t10:02:00\t600519\t贵州茅台\t证券买入\t100\t10.00\t1000.00\t-1005.00\t5.00\t0",
            "20260604\t10:01:00\t600519\t贵州茅台\t证券买入\t100\t10.00\t1000.00\t-1005.00\t5.00\t0",
            "20260603\t09:00:00\t\t\t银证转入\t0\t0.00\t0.00\t50000.00\t0\t0",
        ]
    )
    res1 = handler.import_csv(
        account_id="manual-ths",
        csv_text=reverse_ths,
        actor="user:chevy",
        parser_format="tonghuashun",
    )
    assert res1.failed_count == 0, res1.errors
    assert res1.imported_count == 4
    assert res1.replayed_count == 0

    # 2. Re-import exact same fills in opposite order -> 0 conflicts, 4 replayed!
    forward_ths = "\n".join(
        [
            "成交日期\t成交时间\t证券代码\t证券名称\t业务名称\t成交数量\t成交均价\t成交金额\t发生金额\t佣金\t印花税",
            "20260603\t09:00:00\t\t\t银证转入\t0\t0.00\t0.00\t50000.00\t0\t0",
            "20260604\t10:01:00\t600519\t贵州茅台\t证券买入\t100\t10.00\t1000.00\t-1005.00\t5.00\t0",
            "20260604\t10:02:00\t600519\t贵州茅台\t证券买入\t100\t10.00\t1000.00\t-1005.00\t5.00\t0",
            "20260605\t14:00:00\t600519\t贵州茅台\t证券卖出\t100\t12.00\t1200.00\t1193.80\t5.00\t1.20",
        ]
    )
    res2 = handler.import_csv(
        account_id="manual-ths",
        csv_text=forward_ths,
        actor="user:chevy",
        parser_format="tonghuashun",
    )
    assert res2.failed_count == 0, res2.errors
    assert res2.imported_count == 0
    assert res2.replayed_count == 4

    # 3. Invalid batch (oversell) commits ZERO partial rows (no orphaned DEPOSIT)!
    before_count = len(journal.list_events("manual-ths"))
    bad_batch = "\n".join(
        [
            "成交日期\t成交时间\t证券代码\t证券名称\t业务名称\t成交数量\t成交均价\t成交金额\t发生金额\t佣金\t印花税",
            "20260608\t09:00:00\t\t\t银证转入\t0\t0.00\t0.00\t10000.00\t0\t0",
            "20260609\t10:00:00\t600519\t贵州茅台\t证券卖出\t99900\t12.00\t1198800.00\t1198800.00\t0\t0",
        ]
    )
    res_bad = handler.import_csv(
        account_id="manual-ths",
        csv_text=bad_batch,
        actor="user:chevy",
        parser_format="tonghuashun",
    )
    assert res_bad.failed_count >= 1
    assert res_bad.imported_count == 0
    assert len(journal.list_events("manual-ths")) == before_count


def test_manual_handler_embeds_ts_code_and_replays_legacy_without_conflict() -> None:
    """ADR 0024: new instrument events embed ts_code; legacy replays stay valid."""
    journal = _MemoryJournal()
    CreateAccountHandler(journal=journal).handle(
        CreateAccountCommand.manual(
            account_id="manual-ts",
            name="TS Replay",
            opened_at=NOW,
        )
    )
    opening_cmd = RecordManualEventCommand(
        account_id="manual-ts",
        event=ManualEventInput.cash(
            event_type="opening_cash",
            trade_date="2026-08-30",
            settlement_date="2026-08-30",
            idempotency_key="open-ts",
            actor="user:chevy",
            amount=Decimal("200000"),
        ),
    )
    legacy_buy_cmd = RecordManualEventCommand(
        account_id="manual-ts",
        event=ManualEventInput.buy_or_sell(
            side="buy",
            trade_date="2026-08-31",
            settlement_date="2026-09-01",
            idempotency_key="buy-legacy",
            actor="user:chevy",
            instrument_id=InstrumentId(600519),
            terms=TradeEventTerms(
                quantity=Decimal("100"),
                price=Decimal("100.00"),
                fees=Decimal("5.00"),
            ),
        ),
    )
    # 1. Pre-ADR-0024 handler (no lookup) writes event with ts_code=None.
    legacy_handler = ManualAccountCommandHandler(journal=journal, clock=lambda: NOW)
    legacy_handler.record(opening_cmd)
    legacy_receipt = legacy_handler.record(legacy_buy_cmd)
    assert legacy_receipt.event is not None
    assert legacy_receipt.event.ticker is None

    # 2. ADR-0024 handler WITH instrument_label_lookup:
    #    - Replaying legacy_buy_cmd keeps ts_code=None (zero payload conflict!).
    #    - Recording a brand-new buy embeds normalized uppercase ts_code.
    #    - Cash-only events keep ts_code=None.
    def _resolver(symbol: str, trade_date: object) -> int | None:
        del trade_date
        return 600519 if symbol in {"600519", "600519.SH"} else None

    modern_handler = ManualAccountCommandHandler(
        journal=journal,
        clock=lambda: NOW,
        symbol_resolver=_resolver,
        instrument_label_lookup=lambda iid: (
            (" 600519.sh ", "贵州茅台") if iid == 600519 else None
        ),
    )
    replayed = modern_handler.record(legacy_buy_cmd)
    assert replayed.status == "replayed"
    assert replayed.event is not None
    assert replayed.event.ticker is None
    assert replayed.event.event_hash == legacy_receipt.event.event_hash

    new_buy = modern_handler.record(
        RecordManualEventCommand(
            account_id="manual-ts",
            event=ManualEventInput.buy_or_sell(
                side="buy",
                trade_date="2026-08-31",
                settlement_date="2026-09-01",
                idempotency_key="buy-modern",
                actor="user:chevy",
                instrument_id=InstrumentId(600519),
                terms=TradeEventTerms(
                    quantity=Decimal("100"),
                    price=Decimal("101.00"),
                    fees=Decimal("5.00"),
                ),
            ),
        )
    )
    assert new_buy.status == "created"
    assert new_buy.event is not None
    assert new_buy.event.ticker == "600519.SH"

    # 3. CSV import embeds ts_code on new trade rows & replays legacy CSV rows cleanly.
    # Use distinct price (100.50) so C1 ambiguous_match cross-channel dedup does not
    # flag it against the manual buy at 100.00 lacking external_reference.
    ths_csv = "\n".join(
        [
            "成交日期\t成交时间\t证券代码\t证券名称\t业务名称\t成交数量\t成交均价\t成交金额\t发生金额\t佣金\t印花税",
            "20260831\t10:01:00\t600519\t贵州茅台\t证券买入\t100\t100.50\t10050.00\t-10055.00\t5.00\t0",
        ]
    )
    legacy_csv = ManualAccountCommandHandler(
        journal=journal,
        clock=lambda: NOW,
        symbol_resolver=_resolver,
    ).import_csv(
        account_id="manual-ts",
        csv_text=ths_csv,
        actor="user:chevy",
        parser_format="tonghuashun",
    )
    assert legacy_csv.imported_count == 1
    assert journal.list_events("manual-ts")[-1].ticker is None

    replayed_csv = modern_handler.import_csv(
        account_id="manual-ts",
        csv_text=ths_csv,
        actor="user:chevy",
        parser_format="tonghuashun",
    )
    assert replayed_csv.failed_count == 0
    assert replayed_csv.replayed_count == 1
    assert replayed_csv.imported_count == 0

    new_ths_csv = "\n".join(
        [
            "成交日期\t成交时间\t证券代码\t证券名称\t业务名称\t成交数量\t成交均价\t成交金额\t发生金额\t佣金\t印花税",
            "20260831\t10:05:00\t600519\t贵州茅台\t证券买入\t100\t102.00\t10200.00\t-10205.00\t5.00\t0",
        ]
    )
    modern_csv = modern_handler.import_csv(
        account_id="manual-ts",
        csv_text=new_ths_csv,
        actor="user:chevy",
        parser_format="tonghuashun",
    )
    assert modern_csv.failed_count == 0
    assert modern_csv.imported_count == 1
    assert journal.list_events("manual-ts")[-1].ticker == "600519.SH"


def test_csv_import_cross_channel_conflict_and_ambiguous_match() -> None:
    journal = _MemoryJournal()
    _create_manual_account(journal)

    def _resolver(symbol: str, trade_date: object) -> int | None:
        del trade_date
        return 600519 if symbol in {"600519", "600519.SH"} else None

    handler = ManualAccountCommandHandler(
        journal=journal,
        clock=lambda: NOW,
        symbol_resolver=_resolver,
    )
    handler.record(
        RecordManualEventCommand(
            account_id="manual-main",
            event=ManualEventInput(
                event_type=AccountEventType.OPENING_CASH,
                trade_date="2026-08-30",
                settlement_date="2026-08-30",
                idempotency_key="open-cross",
                actor="user:chevy",
                gross_amount=Decimal("200000.00"),
            ),
        )
    )
    handler.record(
        RecordManualEventCommand(
            account_id="manual-main",
            event=ManualEventInput.buy_or_sell(
                side="buy",
                trade_date="2026-08-31",
                settlement_date="2026-09-01",
                idempotency_key="manual-no-ext",
                actor="user:chevy",
                instrument_id=InstrumentId(600519),
                terms=TradeEventTerms(
                    quantity=Decimal("100"),
                    price=Decimal("100.00"),
                    fees=Decimal("5.00"),
                ),
            ),
        )
    )
    handler.record(
        RecordManualEventCommand(
            account_id="manual-main",
            event=ManualEventInput(
                event_type=AccountEventType.BUY,
                trade_date="2026-08-31",
                settlement_date="2026-09-01",
                idempotency_key="manual-with-ext",
                actor="user:chevy",
                instrument_id=InstrumentId(600519),
                quantity=Decimal("100"),
                price=Decimal("105.00"),
                fees=Decimal("5.00"),
                external_reference="HT-999",
            ),
        )
    )

    # Same fields as manual-no-ext without external_reference -> ambiguous_match
    amb_csv = "\n".join(
        [
            "成交日期\t成交时间\t证券代码\t证券名称\t业务名称\t成交数量\t成交均价\t成交金额\t发生金额\t佣金\t印花税",
            "20260831\t10:01:00\t600519\t贵州茅台\t证券买入\t100\t100.00\t10000.00\t-10006.00\t6.00\t0",
        ]
    )
    amb_res = handler.import_csv(
        account_id="manual-main",
        csv_text=amb_csv,
        actor="user:chevy",
        parser_format="tonghuashun",
    )
    assert amb_res.imported_count == 0
    assert amb_res.failed_count == 1
    assert "疑似与已有非交割单成交" in amb_res.errors[0].reason

    # Same external_reference with different price -> conflict
    conf_csv = "\n".join(
        [
            "成交日期\t成交时间\t证券代码\t证券名称\t业务名称\t成交数量\t成交均价\t成交金额\t发生金额\t佣金\t印花税\t委托编号",
            "20260831\t10:02:00\t600519\t贵州茅台\t证券买入\t100\t106.00\t10600.00\t-10605.00\t5.00\t0\tHT-999",
        ]
    )
    conf_res = handler.import_csv(
        account_id="manual-main",
        csv_text=conf_csv,
        actor="user:chevy",
        parser_format="tonghuashun",
    )
    assert conf_res.imported_count == 0
    assert conf_res.failed_count == 1
    assert "核心字段冲突" in conf_res.errors[0].reason
