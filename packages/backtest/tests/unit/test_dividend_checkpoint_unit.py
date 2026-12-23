"""Checkpoint and persisted report retain the same unspent entitlement."""

from datetime import date
from typing import Any

import pytest
from ditto_backtest.audit.collector import ExecutionAuditCollector
from ditto_backtest.audit.state import ExecutionAuditStateSnapshot
from ditto_backtest.brokerage import BacktestBrokerage
from ditto_backtest.result import (
    BacktestAccountStateSnapshot,
    BacktestFrozenQuantitySnapshot,
    BacktestSettlementStateSnapshot,
)
from ditto_execution.orders.book import OrderBook
from ditto_execution.orders.journal import InMemoryOrderEventJournal
from ditto_kernel.identity import InstrumentId
from ditto_portfolio.accounting.account import Account
from ditto_portfolio.accounting.cash import CashBook
from ditto_portfolio.accounting.dividends import Distribution
from ditto_portfolio.accounting.position import Position


def test_sz_same_day_record_ex_survives_checkpoint_resume_and_pays_once():
    """Same-day record==ex (159902.SZ) keeps one payable right after restore."""
    event = Distribution(
        InstrumentId(1),
        date(2020, 6, 3),
        date(2020, 6, 3),
        date(2020, 6, 5),
        1,
        date(2020, 5, 28),
        "snapshot:same-day",
        source_ticker="159902.SZ",
        asset_class="etf",
    )
    from ditto_portfolio.accounting.dividends import DividendBook

    book = DividendBook.start((event,)).close("2020-06-02", {InstrumentId(1): 100})
    account = Account(
        cash=CashBook(1000, 1000, 0),
        positions={
            InstrumentId(1): Position(InstrumentId(1), 100, 100, 10, 1000, 0, 0, 0)
        },
        dividend_state=book,
    )
    account.settle_dividends("2020-06-03")
    assert account.get_view().dividends.receivable == 100
    snapshot = BacktestAccountStateSnapshot.from_account_view(account.get_view())
    restored = BacktestAccountStateSnapshot.from_json(snapshot.to_json())
    assert restored.dividends.events[0].record_date == date(2020, 6, 3)
    assert restored.state_hash == snapshot.state_hash
    resumed = Account(
        cash=account.cash,
        positions=dict(account.positions),
        dividend_state=restored.dividends,
    )
    resumed.settle_dividends("2020-06-05")
    resumed.settle_dividends("2020-06-05")
    assert resumed.cash.available == 1100
    assert resumed.get_view().dividends.receivable == 0


@pytest.mark.parametrize("asset_class", ["stock", "etf"])
def test_saved_receivable_and_fifo_tax_resume_without_second_payment(asset_class):
    event = Distribution(
        InstrumentId(1),
        date(2020, 6, 2),
        date(2020, 6, 3),
        date(2020, 6, 5),
        1,
        date(2020, 5, 20),
        "snapshot:cash",
        asset_class=asset_class,
    )
    from ditto_portfolio.accounting.dividends import DividendBook

    book = DividendBook.start((event,)).close("2020-06-02", {InstrumentId(1): 100})
    account = Account(
        cash=CashBook(1000, 1000, 0),
        positions={
            InstrumentId(1): Position(InstrumentId(1), 100, 100, 10, 1000, 0, 0, 0)
        },
        dividend_state=book,
    )
    account.settle_dividends("2020-06-03")
    snapshot = BacktestAccountStateSnapshot.from_account_view(account.get_view())
    restored = BacktestAccountStateSnapshot.from_json(snapshot.to_json())
    assert restored.dividends.events[0].asset_class == asset_class
    assert restored.dividends.receivable == 100
    assert restored.state_hash == snapshot.state_hash
    resumed = Account(
        cash=account.cash,
        positions=dict(account.positions),
        dividend_state=restored.dividends,
    )
    resumed.settle_dividends("2020-06-05")
    resumed.settle_dividends("2020-06-05")
    assert resumed.get_view().nav == 2000
    assert resumed.cash.available == 1100
    collector = ExecutionAuditCollector()
    collector.record_account_view("2020-06-03", account.get_view())
    stored = ExecutionAuditStateSnapshot.from_canonical_json(
        collector.snapshot_state().to_json()
    )
    assert stored.to_daily_snapshots()[0][1].dividends.receivable == 100


@pytest.mark.pit
def test_future_dividend_is_not_visible_to_the_strategy_account_view():
    event = Distribution(
        InstrumentId(1),
        date(2020, 6, 10),
        date(2020, 6, 11),
        date(2020, 6, 12),
        999,
        date(2020, 6, 5),
        "snapshot:future",
    )
    account = Account(cash=CashBook(1000, 1000, 0), dividends=(event,))
    account.settle_dividends("2020-06-04")
    assert account.get_view().dividends.events == ()
    assert account.get_view().nav == 1000
    account.settle_dividends("2020-06-08")
    assert account.get_view().dividends.events == (event,)


def test_saved_unlisted_shares_unlock_once_after_restore():
    from dataclasses import replace

    from ditto_portfolio.accounting.dividends import DividendBook

    event = Distribution(
        InstrumentId(1),
        date(2020, 6, 2),
        date(2020, 6, 3),
        None,
        0,
        date(2020, 5, 20),
        "snapshot:shares",
        share_ratio=0.5,
        listing_date=date(2020, 6, 5),
        share_tax_basis="issuer:premium-capital",
    )
    book = DividendBook.start((event,)).close("2020-06-02", {InstrumentId(1): 100})
    account = Account(
        cash=CashBook(800, 800, 0),
        positions={
            InstrumentId(1): Position(InstrumentId(1), 100, 100, 12, 1200, 0, 0, 0)
        },
        dividend_state=book,
    )
    account.settle_dividends("2020-06-03")
    snapshot = BacktestAccountStateSnapshot.from_account_view(account.get_view())
    restored = BacktestAccountStateSnapshot.from_json(snapshot.to_json())
    assert restored.state_hash == snapshot.state_hash
    resumed = Account(
        cash=account.cash,
        positions=dict(account.positions),
        dividend_state=restored.dividends,
    )
    resumed.settle_dividends("2020-06-04")
    assert resumed.positions[InstrumentId(1)].available_quantity == 100
    resumed.settle_dividends("2020-06-05")
    resumed.settle_dividends("2020-06-05")
    assert resumed.positions[InstrumentId(1)] == replace(
        account.positions[InstrumentId(1)], available_quantity=150
    )
    assert resumed.get_view().nav == 2000


@pytest.mark.parametrize("method", ["fifo", "flat_to_flat"])
def test_trade_matching_survives_share_credit_restore_and_listing(method):
    from datetime import datetime

    from ditto_backtest._trade_builder_checkpoint import (
        trade_builder_from_payload,
        trade_builder_to_payload,
    )
    from ditto_execution.trade_builder import FifoTradeBuilder, FlatToFlatTradeBuilder
    from ditto_kernel.order import OrderSide
    from ditto_portfolio.accounting.dividends import DividendBook
    from ditto_portfolio.accounting.fills import FillEvent

    factory = FifoTradeBuilder if method == "fifo" else FlatToFlatTradeBuilder
    builder = factory()
    account = Account(cash=CashBook(5000, 5000, 0))

    def fill(day, side, quantity, price):
        item = FillEvent(
            day,
            day,
            InstrumentId(1),
            side,
            quantity,
            price,
            6 if day == "2020-06-02" else 0,
            0,
            datetime.fromisoformat(day),
            quantity,
            0,
        )
        builder.on_fill(item, account.get_view())

    fill("2020-06-02", OrderSide.BUY, 100, 12)
    event = Distribution(
        InstrumentId(1),
        date(2020, 6, 2),
        date(2020, 6, 3),
        None,
        0,
        date(2020, 5, 20),
        "source:shares",
        share_ratio=0.5,
        listing_date=date(2020, 6, 5),
        share_tax_basis="issuer",
    )
    book, _ = (
        DividendBook.start((event,))
        .close("2020-06-02", {InstrumentId(1): 100})
        .settle("2020-06-03")
    )
    builder.apply_distributions(book)
    saved = trade_builder_from_payload(
        trade_builder_to_payload(builder.snapshot_state()), strict=True
    )
    builder = factory()
    builder.restore_state(saved)
    builder.apply_distributions(book)
    assert sum(t.quantity for t in builder.get_open_trades()) == 150
    fill("2020-06-03", OrderSide.BUY, 100, 8)
    fill("2020-06-03", OrderSide.SELL, 100, 8)
    fill("2020-06-04", OrderSide.SELL, 100, 8)
    if method == "fifo":
        locked = builder.snapshot_state().fifo_open_entries
        assert len(locked) == 1
        assert locked[0].available_from == date(2020, 6, 5)
    fill("2020-06-05", OrderSide.SELL, 50, 8)
    assert sum(t.quantity for t in builder.get_closed_trades()) == 250
    gross_pnls = [t.gross_pnl for t in builder.get_closed_trades()]
    assert None not in gross_pnls
    assert sum(pnl for pnl in gross_pnls if pnl is not None) == pytest.approx(0)
    assert builder.get_open_trades() == ()
    assert sum(t.fees for t in builder.get_closed_trades()) == pytest.approx(6)


def test_fifo_attributes_whole_share_credit_across_fractional_cost_lots():
    from datetime import datetime

    from ditto_execution.trade_builder import FifoTradeBuilder
    from ditto_kernel.order import OrderSide
    from ditto_portfolio.accounting.dividends import DividendBook
    from ditto_portfolio.accounting.fills import FillEvent

    builder = FifoTradeBuilder()
    account = Account(cash=CashBook(100, 100, 0))
    for day, price, fee in [("2020-06-01", 10, 1), ("2020-06-02", 20, 2)]:
        builder.on_fill(
            FillEvent(
                day,
                day,
                InstrumentId(1),
                OrderSide.BUY,
                1,
                price,
                fee,
                0,
                datetime.fromisoformat(day),
                1,
                0,
            ),
            account.get_view(),
        )
    event = Distribution(
        InstrumentId(1),
        date(2020, 6, 2),
        date(2020, 6, 3),
        None,
        0,
        date(2020, 5, 20),
        "source:shares",
        share_ratio=0.5,
        listing_date=date(2020, 6, 5),
        share_tax_basis="issuer",
    )
    book, _ = (
        DividendBook.start((event,))
        .close("2020-06-02", {InstrumentId(1): 2})
        .settle("2020-06-03")
    )
    builder.apply_distributions(book)
    assert sum(t.quantity for t in builder.get_open_trades()) == 3
    builder.on_fill(
        FillEvent(
            "sell",
            "sell",
            InstrumentId(1),
            OrderSide.SELL,
            3,
            10,
            0,
            0,
            datetime(2020, 6, 5),
            3,
            0,
        ),
        account.get_view(),
    )
    assert sum(t.quantity for t in builder.get_closed_trades()) == 3
    gross_pnls = [t.gross_pnl for t in builder.get_closed_trades()]
    assert None not in gross_pnls
    assert sum(pnl for pnl in gross_pnls if pnl is not None) == pytest.approx(0)
    assert sum(t.fees for t in builder.get_closed_trades()) == pytest.approx(3)


def test_share_conversion_checkpoint_resume_never_converts_twice():
    from ditto_portfolio.accounting.conversions import ShareConversion

    conversion = ShareConversion(
        InstrumentId(1),
        date(2020, 6, 3),
        4.0,
        date(2020, 5, 28),
        "config:etf-share-conversions:snap",
    )
    account = Account(
        cash=CashBook(5000, 5000, 0),
        positions={
            InstrumentId(1): Position(InstrumentId(1), 100, 0, 2.384, 238.4, 0, 0, 0)
        },
        conversions=(conversion,),
    )
    brokerage = BacktestBrokerage(
        account=account,
        order_book=OrderBook(journal=InMemoryOrderEventJournal()),
    )
    # 100 shares bought on 06-02 stay T+1-frozen through the conversion open.
    brokerage.restore_settlement_state(
        BacktestSettlementStateSnapshot(
            frozen_quantities=(
                BacktestFrozenQuantitySnapshot(InstrumentId(1), "2020-06-03", 100),
            )
        )
    )
    brokerage.settle("2020-06-03")
    position = account.positions[InstrumentId(1)]
    assert position.quantity == 400
    assert position.available_quantity == 400
    assert position.average_cost == pytest.approx(2.384 / 4)
    assert account.get_view().nav == pytest.approx(5000 + 400 * 2.384 / 4)

    snapshot = BacktestAccountStateSnapshot.from_account_view(account.get_view())
    restored = BacktestAccountStateSnapshot.from_json(snapshot.to_json())
    assert restored.state_hash == snapshot.state_hash
    assert restored.dividends.conversions == (conversion,)
    assert restored.dividends.entries[-1].kind == "share_conversion"
    resumed = Account(
        cash=account.cash,
        positions=dict(account.positions),
        dividend_state=restored.dividends,
    )
    resumed.settle_dividends("2020-06-04")
    resumed.apply_share_conversions("2020-06-04")
    assert resumed.positions[InstrumentId(1)].quantity == 400


def test_floor_conversion_checkpoint_round_trip_and_legacy_payload_stability():
    """票 local-003：碎份规则折算可恢复；升级前载荷往返哈希不漂移。"""
    from ditto_backtest._dividend_checkpoint import (
        dividend_from_payload,
        dividend_payload,
    )
    from ditto_portfolio.accounting.conversions import ShareConversion

    conversion = ShareConversion(
        InstrumentId(1),
        date(2020, 6, 3),
        0.28032483,
        date(2020, 5, 28),
        "config:etf-share-conversions:snap",
        odd_lot_rounding="floor_to_integer",
        odd_lot_remainder="fund_property",
        factor_drift_quanta=2,
    )
    account = Account(
        cash=CashBook(5000, 5000, 0),
        positions={
            InstrumentId(1): Position(InstrumentId(1), 100, 100, 2.243, 224.3, 0, 0, 0)
        },
        conversions=(conversion,),
    )
    account.settle_dividends("2020-06-03")
    account.apply_share_conversions("2020-06-03")
    assert account.positions[InstrumentId(1)].quantity == 28

    snapshot = BacktestAccountStateSnapshot.from_account_view(account.get_view())
    restored = BacktestAccountStateSnapshot.from_json(snapshot.to_json())
    assert restored.state_hash == snapshot.state_hash
    assert restored.dividends.conversions == (conversion,)

    # 升级前的存量载荷（无 local-003 可选键）：解码按缺省恢复，再序列化
    # 省略缺省键——同键载荷往返逐字节一致，state_hash 不因新增字段漂移。
    legacy_conversion = {
        "instrument_id": 1,
        "effective_date": "2020-06-03",
        "ratio": 4.0,
        "announcement_date": "2020-05-28",
        "source_snapshot_id": "config:etf-share-conversions:snap",
        "source_ticker": "159941.SZ",
        "rounding_note": "1:4 whole-split",
    }
    legacy_payload = {
        "events": [],
        "lots": [],
        "rights": [],
        "entries": [],
        "conversions": [dict(legacy_conversion)],
        "tax_payable": 0.0,
        "closed_day": "",
        "settled_day": "",
    }
    book = dividend_from_payload(legacy_payload)
    assert book.conversions[0].factor_drift_quanta == 0
    assert book.conversions[0].odd_lot_rounding == ""
    assert dividend_payload(book)["conversions"] == [legacy_conversion]
    with pytest.raises(ValueError):
        dividend_from_payload(
            {
                "conversions": [
                    {**legacy_conversion, "factor_drift_quanta": -1},
                ]
            }
        )


def _floor_conversion_account(quantity: int, available: int):
    from ditto_portfolio.accounting.conversions import ShareConversion

    conversion = ShareConversion(
        InstrumentId(1),
        date(2020, 6, 3),
        0.28032483,
        date(2020, 5, 28),
        "config:etf-share-conversions:snap",
        odd_lot_rounding="floor_to_integer",
        odd_lot_remainder="fund_property",
    )
    account = Account(
        cash=CashBook(5000, 5000, 0),
        positions={
            InstrumentId(1): Position(
                InstrumentId(1), quantity, available, 2.243, quantity * 2.243, 0, 0, 0
            )
        },
        conversions=(conversion,),
    )
    brokerage = BacktestBrokerage(
        account=account,
        order_book=OrderBook(journal=InMemoryOrderEventJournal()),
    )
    return account, brokerage


def test_floor_conversion_rejects_frozen_buckets_that_drift_from_the_account():
    """跨折算晨的冻结桶逐桶 floor 与账户差额错位时 fail-closed，不锁死份额。"""
    _, brokerage = _floor_conversion_account(quantity=100, available=60)
    # 桶在折算次日才到期（settlement_cycle >= 2 的形态），晨间解冻不释放。
    brokerage.restore_settlement_state(
        BacktestSettlementStateSnapshot(
            frozen_quantities=(
                BacktestFrozenQuantitySnapshot(InstrumentId(1), "2020-06-04", 40),
            )
        )
    )
    # 账户：floor(28.03)=28、floor(16.82)=16 → 冻结 12；桶 floor(11.21)=11。
    with pytest.raises(ValueError, match="frozen settlement quantities inconsistent"):
        brokerage.settle("2020-06-03")


def test_floor_conversion_scales_frozen_buckets_that_match_the_account():
    """桶与账户差额一致时照常缩放（对照组）。"""
    account, brokerage = _floor_conversion_account(quantity=200, available=100)
    brokerage.restore_settlement_state(
        BacktestSettlementStateSnapshot(
            frozen_quantities=(
                BacktestFrozenQuantitySnapshot(InstrumentId(1), "2020-06-04", 100),
            )
        )
    )
    # floor(56.06)=56、floor(28.03)=28 → 冻结 28；桶 floor(28.03)=28。
    brokerage.settle("2020-06-03")
    position = account.positions[InstrumentId(1)]
    assert (position.quantity, position.available_quantity) == (56, 28)
    snapshot = brokerage.get_settlement_state_snapshot()
    assert [(f.settle_date, f.quantity) for f in snapshot.frozen_quantities] == [
        ("2020-06-04", 28)
    ]
    brokerage.settle("2020-06-04")
    assert account.positions[InstrumentId(1)].available_quantity == 56


def test_conflicting_conversion_checkpoint_fails_closed():
    from ditto_portfolio.accounting.conversions import ShareConversion

    conversion = ShareConversion(
        InstrumentId(1),
        date(2020, 6, 3),
        4.0,
        date(2020, 5, 28),
        "config:etf-share-conversions:snap",
    )
    declared = {
        "instrument_id": 1,
        "effective_date": "2020-06-03",
        "ratio": 4.0,
        "announcement_date": "2020-05-28",
        "source_snapshot_id": "config:etf-share-conversions:snap",
        "source_ticker": "159941.SZ",
        "rounding_note": "1:4 whole-split",
    }
    account = Account(cash=CashBook(10, 10, 0), conversions=(conversion,))
    payload: dict[str, Any] = BacktestAccountStateSnapshot.from_account_view(
        account.get_view()
    ).to_payload()
    payload["dividends"]["conversions"] = [
        declared,
        {**declared, "ratio": 2.0},
    ]
    with pytest.raises(ValueError, match="conflicting conversion revision"):
        BacktestAccountStateSnapshot.from_payload(payload)


@pytest.mark.pit
def test_daily_audit_retains_visible_declarations_once_and_restores_every_date():
    import json
    from dataclasses import replace

    from ditto_portfolio.accounting.dividends import DividendBook

    def declaration(iid):
        return Distribution(
            InstrumentId(iid),
            date(2020, 6, 2),
            date(2020, 6, 3),
            date(2020, 6, 5),
            1,
            date(2020, 5, iid),
            f"snapshot:declaration-{iid}",
        )

    first, middle, last = map(declaration, (1, 2, 3))
    collector = ExecutionAuditCollector()
    view = Account(cash=CashBook(1000, 1000, 0)).get_view()
    for day, visible in [
        ("2020-05-02", (first,)),
        ("2020-05-04", (first, last)),
        ("2020-05-05", (first, middle, last)),
        ("2020-05-06", (first, middle, last)),
    ]:
        collector.record_account_view(
            day, replace(view, dividends=DividendBook(events=visible, settled_day=day))
        )
    expected = collector.snapshot_state()
    encoded = expected.to_json()
    assert encoded.count("snapshot:declaration-") == 3
    restored = ExecutionAuditStateSnapshot.from_canonical_json(encoded)
    assert restored == expected
    payload = json.loads(encoded)
    for invalid in (-1, True, 4):
        payload["daily_snapshots"][2]["event_insertions"] = [invalid]
        with pytest.raises(ValueError, match="event insertion"):
            ExecutionAuditStateSnapshot.from_payload(payload)
    payload["daily_snapshots"][2]["event_insertions"] = [1]
    payload["daily_snapshots"][2]["account"]["dividends"]["events"][0][
        "instrument_id"
    ] = 1
    with pytest.raises(ValueError, match="conflicting dividend revision"):
        ExecutionAuditStateSnapshot.from_payload(payload)


def test_daily_audit_stores_shared_ledger_and_right_prefixes_once():
    import json
    from dataclasses import replace

    from ditto_portfolio.accounting.dividends import (
        DividendBook,
        DividendEntry,
        DividendRight,
    )

    event = Distribution(
        InstrumentId(1),
        date(2020, 6, 2),
        date(2020, 6, 3),
        date(2020, 6, 5),
        1,
        date(2020, 5, 28),
        "snapshot:issuer",
    )
    right = DividendRight(event, date(2020, 5, 1), 10, 10)
    accrued = replace(right, accrued=True)
    first = DividendEntry("first-entry", "2020-06-03", "receivable", 10.0, 10)
    second = DividendEntry("second-entry", "2020-06-05", "payment", 10.0, 10)
    collector = ExecutionAuditCollector()
    view = Account(cash=CashBook(1000, 1000, 0)).get_view()
    for day, rights, entries in [
        ("2020-06-02", (right,), ()),
        ("2020-06-03", (accrued,), (first,)),
        ("2020-06-04", (accrued,), (first,)),
        ("2020-06-05", (replace(accrued, paid=True),), (first, second)),
    ]:
        collector.record_account_view(
            day,
            replace(
                view,
                dividends=DividendBook(
                    rights=rights,
                    entries=entries,
                    settled_day=day,
                ),
            ),
        )
    snapshot = collector.snapshot_state()
    encoded = snapshot.to_json()
    assert encoded.count("first-entry") == 1
    ExecutionAuditStateSnapshot.verify_canonical_json(encoded)
    assert ExecutionAuditStateSnapshot.from_canonical_json(encoded) == snapshot
    data = json.loads(encoded)
    assert data["daily_snapshots"][2]["right_prefix"] == 1
    for bad in (True, 0, 2):
        data["daily_snapshots"][2]["right_prefix"] = bad
        with pytest.raises(ValueError, match="prefix"):
            ExecutionAuditStateSnapshot.from_payload(data)
        with pytest.raises(ValueError, match="prefix"):
            ExecutionAuditStateSnapshot.verify_canonical_json(
                json.dumps(
                    data, ensure_ascii=False, separators=(",", ":"), sort_keys=True
                )
            )


def test_daily_audit_prefix_preserves_exact_signed_zero_account_hashes():
    from dataclasses import replace

    from ditto_portfolio.accounting.dividends import DividendBook, DividendEntry

    event = Distribution(
        InstrumentId(1),
        date(2020, 6, 2),
        date(2020, 6, 3),
        date(2020, 6, 5),
        1,
        date(2020, 5, 28),
        "snapshot:issuer",
    )
    entry = DividendEntry(event.identity, "2020-06-03", "cash", 0.0, 10)
    view = Account(cash=CashBook(1000, 1000, 0)).get_view()
    collector = ExecutionAuditCollector()
    for day, value in [("2020-06-03", 0.0), ("2020-06-04", -0.0)]:
        book = DividendBook(
            events=(replace(event, taxable_share_income=value),),
            entries=(replace(entry, amount=value),),
        )
        collector.record_account_view(day, replace(view, dividends=book))
    source = collector.snapshot_state()
    restored = ExecutionAuditStateSnapshot.from_canonical_json(source.to_json())
    assert [a.state_hash for _, a in restored.daily_snapshots] == [
        a.state_hash for _, a in source.daily_snapshots
    ]

    import json

    from ditto_backtest._checkpoint_validation import is_canonical_audit_state_json

    incomplete = json.loads(source.to_json())
    del incomplete["daily_snapshots"][0]["account"]["dividends"]["events"][0][
        "pay_date"
    ]
    encoded = json.dumps(
        incomplete, ensure_ascii=False, separators=(",", ":"), sort_keys=True
    )
    assert not is_canonical_audit_state_json(encoded)
    with pytest.raises(ValueError, match="pay_date"):
        ExecutionAuditStateSnapshot.from_canonical_json(encoded)


@pytest.mark.parametrize("day", ["2020-06-03", "2020-06-02", "20200604"])
def test_checkpoint_requires_canonical_increasing_account_dates(day):
    import json

    collector = ExecutionAuditCollector()
    view = Account(cash=CashBook(1000, 1000, 0)).get_view()
    collector.record_account_view("2020-06-03", view)
    collector.record_account_view("2020-06-04", view)
    raw = collector.snapshot_state().to_payload()
    payload = json.loads(
        json.dumps(raw, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    )
    payload["daily_snapshots"][1]["trade_date"] = day
    encoded = json.dumps(
        payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True
    )
    for check in (
        ExecutionAuditStateSnapshot.verify_canonical_json,
        ExecutionAuditStateSnapshot.from_canonical_json,
    ):
        with pytest.raises(ValueError, match="account date"):
            check(encoded)
