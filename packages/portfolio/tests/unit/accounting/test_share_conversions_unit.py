"""Declared ETF share conversions rescale holdings without cash or tax (#762)."""

from dataclasses import replace
from datetime import date, datetime
from typing import Any

import pytest
from ditto_kernel.identity import InstrumentId
from ditto_kernel.order import OrderSide
from ditto_portfolio.accounting.account import Account
from ditto_portfolio.accounting.cash import CashBook
from ditto_portfolio.accounting.conversions import ShareConversion
from ditto_portfolio.accounting.dividends import DividendBook
from ditto_portfolio.accounting.fills import FillEvent

_IID = InstrumentId(2_000_941)


def _conversion(**overrides: Any) -> ShareConversion:
    facts: dict[str, Any] = {
        "instrument_id": _IID,
        "effective_date": date(2022, 7, 5),
        "ratio": 4.0,
        "announcement_date": date(2022, 6, 29),
        "source_snapshot_id": "config:etf-share-conversions:snap1",
        "source_ticker": "159941.SZ",
        "rounding_note": "1:4 整倍拆分、持有人份额恒整数、无碎份",
    }
    return ShareConversion(**{**facts, **overrides})


def trade(
    account: Account, day: str, side: OrderSide, quantity: int, price: float
) -> None:
    account.apply_fill(
        FillEvent(
            day,
            day,
            _IID,
            side,
            quantity,
            price,
            0,
            0,
            datetime.fromisoformat(day),
            quantity,
            0,
        ),
        day,
    )
    if side == OrderSide.BUY:
        account.thaw_position(_IID, quantity)
    account.mark_to_market({_IID: price})
    account.close_dividend_day(day)


def test_conversion_rejects_unknown_or_inconsistent_facts() -> None:
    assert _conversion().identity == f"{int(_IID)}:2022-07-05"
    assert _conversion().converted(3_537_052_541) == 14_148_210_164
    for overrides in (
        {"ratio": 0.0},
        {"ratio": -4.0},
        {"ratio": 1.0},
        {"ratio": float("nan")},
        {"ratio": float("inf")},
        {"announcement_date": date(2022, 7, 5)},
        {"effective_date": date(2022, 6, 29)},
        {"source_snapshot_id": ""},
        {"instrument_id": InstrumentId(0)},
    ):
        with pytest.raises(ValueError, match="unknown/invalid share conversion"):
            _conversion(**overrides)


def test_fractional_conversion_requires_evidence() -> None:
    with pytest.raises(ValueError, match="fractional conversion requires evidence"):
        _conversion(ratio=1.5).converted(3)
    assert _conversion(ratio=0.5).converted(6) == 3


def test_conflicting_conversion_identity_is_rejected() -> None:
    with pytest.raises(ValueError, match="conflicting conversion revision"):
        DividendBook.start((), conversions=(_conversion(), _conversion(ratio=2.0)))
    # Identical duplicate declarations collapse without a second entitlement.
    assert DividendBook.start((), conversions=(_conversion(), _conversion())) == (
        DividendBook(conversions=(_conversion(),))
    )


def test_effective_day_rescales_quantity_and_cost_without_cash() -> None:
    account = Account(cash=CashBook(10_000, 10_000, 0), conversions=(_conversion(),))
    trade(account, "2022-07-04", OrderSide.BUY, 100, 2.384)
    before = account.get_view()
    account.settle_dividends("2022-07-05")
    applied = account.apply_share_conversions("2022-07-05")
    assert applied == (_conversion(),)
    position = account.get_view().positions[_IID]
    assert position.quantity == 400
    assert position.available_quantity == 400
    assert position.average_cost == pytest.approx(2.384 / 4)
    assert position.quantity * position.average_cost == pytest.approx(238.4)
    assert position.market_value == pytest.approx(before.positions[_IID].market_value)
    assert account.get_view().cash.available == before.cash.available
    assert account.get_view().nav == pytest.approx(before.nav)
    entry = account.get_view().dividends.entries[-1]
    assert entry.kind == "share_conversion"
    assert entry.amount == 0.0
    assert entry.quantity == 300
    # Re-settling the same session and the next session never converts twice.
    assert account.apply_share_conversions("2022-07-05") == ()
    account.close_dividend_day("2022-07-05")
    account.settle_dividends("2022-07-06")
    assert account.apply_share_conversions("2022-07-06") == ()
    assert account.get_view().positions[_IID].quantity == 400


def test_conversion_waits_for_effective_date_and_skips_empty_positions() -> None:
    account = Account(cash=CashBook(100, 100, 0), conversions=(_conversion(),))
    account.settle_dividends("2022-07-04")
    assert account.apply_share_conversions("2022-07-04") == ()
    assert _IID not in account.get_view().positions
    account.settle_dividends("2022-07-05")
    # No holdings at the effective date: the event is still consumed once,
    # with a zero-quantity entry, so later acquisitions never rescale.
    assert account.apply_share_conversions("2022-07-05") == (_conversion(),)
    assert account.get_view().dividends.entries[-1].quantity == 0
    account.close_dividend_day("2022-07-05")
    # Acquiring after the conversion trades post-conversion shares only.
    trade(account, "2022-07-05", OrderSide.BUY, 100, 0.596)
    account.settle_dividends("2022-07-06")
    assert account.apply_share_conversions("2022-07-06") == ()
    assert account.get_view().positions[_IID].quantity == 100


def test_frozen_shares_and_average_cost_rescale_together() -> None:
    account = Account(cash=CashBook(10_000, 10_000, 0), conversions=(_conversion(),))
    # Bought one session before the conversion; still T+1 frozen at the open.
    account.apply_fill(
        FillEvent(
            "2022-07-04",
            "2022-07-04",
            _IID,
            OrderSide.BUY,
            100,
            2.384,
            0,
            0,
            datetime.fromisoformat("2022-07-04T15:00:00"),
            100,
            0,
        ),
        "2022-07-04",
    )
    account.mark_to_market({_IID: 2.384})
    account.close_dividend_day("2022-07-04")
    assert account.get_view().positions[_IID].available_quantity == 0
    account.settle_dividends("2022-07-05")
    account.apply_share_conversions("2022-07-05")
    position = account.get_view().positions[_IID]
    assert position.quantity == 400
    assert position.available_quantity == 0
    assert position.average_cost == pytest.approx(0.596)


def test_view_hides_unannounced_conversions() -> None:
    conversion = _conversion(announcement_date=date(2022, 7, 1))
    account = Account(cash=CashBook(10_000, 10_000, 0), conversions=(conversion,))
    trade(account, "2022-07-04", OrderSide.BUY, 100, 2.384)
    visible = account.get_view()
    assert visible.dividends.conversions == (conversion,)
    # Announced during the shown session: still hidden until the next day.
    hidden = replace(
        conversion, announcement_date=date(2022, 7, 4), effective_date=date(2022, 7, 6)
    )
    account = Account(cash=CashBook(10_000, 10_000, 0), conversions=(hidden,))
    trade(account, "2022-07-04", OrderSide.BUY, 100, 2.384)
    assert account.get_view().dividends.conversions == ()
    account.settle_dividends("2022-07-05")
    assert account.get_view().dividends.conversions == (hidden,)


def test_conversion_day_lots_rescale_without_phantom_acquisition() -> None:
    """Lots keep their real acquisition dates; only quantity scales (#762 F2)."""
    account = Account(cash=CashBook(10_000, 10_000, 0), conversions=(_conversion(),))
    trade(account, "2022-07-04", OrderSide.BUY, 100, 2.384)
    account.settle_dividends("2022-07-05")
    account.apply_share_conversions("2022-07-05")
    account.mark_to_market({_IID: 0.596})
    account.close_dividend_day("2022-07-05")
    # Lots are book-internal lineage (the PIT view only exposes lots for
    # instruments with visible distributions), so assert on the book itself.
    book = account._dividends
    position = account.get_view().positions[_IID]
    assert position.quantity == 400
    assert [(lot.acquired, lot.quantity) for lot in book.lots] == [
        (date(2022, 7, 4), 400)
    ]
    assert sum(lot.quantity for lot in book.lots) == position.quantity


def test_merge_declarations_restores_pit_filtered_book() -> None:
    """Resume must re-union declarations the checkpoint view dropped (#762 F1)."""
    conversion = _conversion()
    account = Account(cash=CashBook(10_000, 10_000, 0), conversions=(conversion,))
    trade(account, "2022-06-28", OrderSide.BUY, 100, 2.4)
    # Checkpoint book on/before the announcement day: the PIT view dropped
    # the conversion, but runtime state (lots, entries, clock) is live.
    filtered = account.get_view().dividends
    assert conversion not in filtered.conversions
    restored = filtered.merge_declarations((), conversions=(conversion,))
    assert restored.conversions == (conversion,)
    assert restored.lots == filtered.lots
    assert restored.entries == filtered.entries
    assert restored.settled_day == filtered.settled_day
    assert restored.closed_day == filtered.closed_day
    # Conflicting re-declaration of the same identity is still rejected.
    with pytest.raises(ValueError, match="conflicting conversion revision"):
        restored.merge_declarations((), conversions=(_conversion(ratio=2.0),))


# -- 票 local-003：按声明逐条的因子漂移与公告碎份规则 --------------------------


def test_factor_drift_quanta_must_be_a_non_negative_integer() -> None:
    assert _conversion(factor_drift_quanta=2).factor_drift_quanta == 2
    assert _conversion().factor_drift_quanta == 0
    for invalid in (-1, 1.5, True, "2"):
        with pytest.raises(ValueError, match="invalid factor_drift_quanta"):
            _conversion(factor_drift_quanta=invalid)


def test_odd_lot_rule_must_be_an_implemented_announcement_rule() -> None:
    declared = _conversion(
        ratio=0.28032483,
        effective_date=date(2015, 4, 15),
        announcement_date=date(2015, 4, 9),
        odd_lot_rounding="floor_to_integer",
        odd_lot_remainder="fund_property",
    )
    assert declared.odd_lot_rounding == "floor_to_integer"
    for overrides in (
        {"odd_lot_rounding": "ceil"},
        {"odd_lot_rounding": "floor"},
        {"odd_lot_remainder": "cash"},
        {"odd_lot_rounding": "floor_to_integer", "odd_lot_remainder": "cash"},
        {"odd_lot_rounding": "ceil", "odd_lot_remainder": "fund_property"},
    ):
        with pytest.raises(ValueError, match="unknown/invalid odd-lot"):
            _conversion(**overrides)


def test_floor_rule_converts_fractional_and_keeps_multiples_exact() -> None:
    conversion = _conversion(
        ratio=0.28032483,
        effective_date=date(2015, 4, 15),
        announcement_date=date(2015, 4, 9),
        odd_lot_rounding="floor_to_integer",
        odd_lot_remainder="fund_property",
    )
    # 510500 结果公告：份额总数 2,966,093,841 × 0.28032483 = 831,469,751.74；
    # 公告折算后总额 831,467,244 更小——登记机构按每位持有人分别取整，
    # 全体持有人的舍去零头（≈2,508 份）不再并入任何整数位。
    assert conversion.converted(2_966_093_841) == 831_469_751
    assert conversion.converted(100) == 28  # 28.032483 → 28
    assert conversion.converted(10_000) == 2_803  # 2803.2483 → 2803
    # 整倍事件在 floor 规则下保持精确（159941 ×4 全整）。
    whole = _conversion(
        odd_lot_rounding="floor_to_integer", odd_lot_remainder="fund_property"
    )
    assert whole.converted(3_537_052_541) == 14_148_210_164
    # 无规则的非整倍换算仍然 fail-closed。
    with pytest.raises(ValueError, match="fractional conversion requires evidence"):
        _conversion(
            ratio=0.28032483,
            effective_date=date(2015, 4, 15),
            announcement_date=date(2015, 4, 9),
        ).converted(100)


def _floor_conversion() -> ShareConversion:
    return _conversion(
        ratio=0.28032483,
        effective_date=date(2015, 4, 15),
        announcement_date=date(2015, 4, 9),
        odd_lot_rounding="floor_to_integer",
        odd_lot_remainder="fund_property",
    )


def test_fractional_floor_conversion_accounts_without_holder_cash() -> None:
    """510500 2015-04-15：总份额取整、舍去零头归基金财产、无现金腿。"""
    account = Account(
        cash=CashBook(10_000, 10_000, 0), conversions=(_floor_conversion(),)
    )
    trade(account, "2015-04-10", OrderSide.BUY, 100, 2.243)
    before = account.get_view()
    account.settle_dividends("2015-04-15")
    applied = account.apply_share_conversions("2015-04-15")
    assert applied == (_floor_conversion(),)
    account.mark_to_market({_IID: 8.001})
    position = account.get_view().positions[_IID]
    assert position.quantity == 28  # floor(100 × 0.28032483)
    assert position.available_quantity == 28
    # 成本总额保留并摊到折后整数份；持有人现金不动。
    assert position.average_cost == pytest.approx(100 * 2.243 / 28)
    assert account.get_view().cash.available == before.cash.available
    # 权益守恒（公告口径）：折前 100×2.243 = 224.30；折后 28×8.001 = 224.028；
    # 差额 = 舍去零头 0.032483 份 × 除权参考价 ≈ 0.26 元 < 1 份新份额参考价。
    shortfall = before.positions[_IID].market_value - position.market_value
    assert 0 <= shortfall < 8.001 + 0.001
    entry = account.get_view().dividends.entries[-1]
    assert (entry.kind, entry.amount, entry.quantity) == ("share_conversion", 0.0, -72)
    # 账本可重放：同日/次日重复触发不再二次折算，entry 序列保持一致。
    assert account.apply_share_conversions("2015-04-15") == ()
    account.close_dividend_day("2015-04-15")
    account.settle_dividends("2015-04-16")
    assert account.apply_share_conversions("2015-04-16") == ()
    assert account.get_view().positions[_IID].quantity == 28


def test_floor_conversion_below_one_share_removes_the_position() -> None:
    """整仓折后不足 1 份：全部舍去归基金财产，持仓移除而不是除零。"""
    account = Account(
        cash=CashBook(10_000, 10_000, 0), conversions=(_floor_conversion(),)
    )
    trade(account, "2015-04-10", OrderSide.BUY, 3, 2.243)
    cash_before = account.get_view().cash.available
    account.settle_dividends("2015-04-15")
    assert account.apply_share_conversions("2015-04-15") == (_floor_conversion(),)
    view = account.get_view()
    assert _IID not in view.positions  # floor(3 × 0.28032483) == 0
    assert view.cash.available == cash_before  # 无现金腿
    entry = view.dividends.entries[-1]
    assert (entry.kind, entry.amount, entry.quantity) == ("share_conversion", 0.0, -3)
    assert not [lot for lot in account._dividends.lots if lot.instrument_id == _IID]
    # 账本可重放：已记账的折算不再触发，日终结账不因空仓报错。
    assert account.apply_share_conversions("2015-04-15") == ()
    account.close_dividend_day("2015-04-15")


def test_floor_rule_lots_reconcile_to_the_holder_total_by_largest_remainder() -> None:
    """登记机构按持有人总额取整；lot 用最大余数法补齐，总额不变。"""
    account = Account(
        cash=CashBook(100_000, 100_000, 0), conversions=(_floor_conversion(),)
    )
    for day in ("2015-04-07", "2015-04-08", "2015-04-09", "2015-04-10"):
        trade(account, day, OrderSide.BUY, 1_000, 2.24)
    account.settle_dividends("2015-04-15")
    account.apply_share_conversions("2015-04-15")
    book = account._dividends
    position = account.get_view().positions[_IID]
    # 4,000 × 0.28032483 = 1121.29932 → 1121；逐 lot floor 4×280=1120，
    # 差 1 份按最大余数（并列取更早建仓）补给首日 lot。
    assert position.quantity == 1_121
    assert [(lot.acquired.isoformat(), lot.quantity) for lot in book.lots] == [
        ("2015-04-07", 281),
        ("2015-04-08", 280),
        ("2015-04-09", 280),
        ("2015-04-10", 280),
    ]
    assert sum(lot.quantity for lot in book.lots) == position.quantity
