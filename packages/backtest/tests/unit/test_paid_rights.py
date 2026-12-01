"""Paid offering exercise from record close through reopening and sale."""

from datetime import date, datetime
from decimal import Decimal

import pytest
from ditto_backtest.brokerage import BacktestBrokerage
from ditto_backtest.paid_rights import PaidRightsPolicy, PaidRightsTerms
from ditto_backtest.result import BacktestSettlementStateSnapshot
from ditto_execution.brokerage import ProcessInput
from ditto_execution.orders.book import OrderBook
from ditto_execution.orders.journal import InMemoryOrderEventJournal
from ditto_kernel.identity import InstrumentId
from ditto_portfolio.accounting import Account, Position
from ditto_portfolio.accounting.cash import CashBook

IID = InstrumentId(1000346)
ISSUE = PaidRightsTerms(
    identity="000901.SZ:2014-10-24",
    instrument_id=IID,
    record_date=date(2014, 10, 15),
    payment_date=date(2014, 10, 22),
    ex_date=date(2014, 10, 24),
    sellable_on=date(2014, 11, 4),
    subscription_price=Decimal("6.65"),
    share_ratio=Decimal("0.3"),
)


@pytest.mark.parametrize(("registered", "allotted"), [(56, 16), (67, 20), (0, 0)])
@pytest.mark.parametrize(
    "policy", [PaidRightsPolicy.SUBSCRIBE, PaidRightsPolicy.DECLINE]
)
def test_paid_rights_resumes_without_fabricating_a_fill(
    registered: int, allotted: int, policy: PaidRightsPolicy
) -> None:
    if policy is PaidRightsPolicy.DECLINE:
        allotted = 0
    account = _account(registered, 1000)
    broker = BacktestBrokerage(
        account,
        OrderBook(InMemoryOrderEventJournal()),
        paid_rights=(ISSUE,),
        paid_rights_policy=policy,
    )
    assert broker.process_pending(_session(ISSUE.record_date)) == ()
    broker.settle(str(ISSUE.payment_date))
    broker.settle(str(ISSUE.payment_date))
    assert account.get_view().cash.frozen == pytest.approx(allotted * 6.65)
    assert account.get_view().cash.available == pytest.approx(1000 - allotted * 6.65)

    snapshot = broker.get_settlement_state_snapshot()
    broker = BacktestBrokerage(
        account,
        OrderBook(InMemoryOrderEventJournal()),
        paid_rights=(ISSUE,),
        paid_rights_policy=policy,
    )
    broker.restore_settlement_state(
        BacktestSettlementStateSnapshot.from_json(snapshot.to_json())
    )
    assert broker.process_pending(_session(ISSUE.ex_date)) == ()
    assert account.get_view().cash.frozen == 0
    if not registered:
        assert IID not in account.positions
        return
    assert account.positions[IID].quantity == registered + allotted
    assert account.positions[IID].available_quantity == registered
    broker.settle(str(ISSUE.sellable_on))
    broker.settle(str(ISSUE.sellable_on))
    assert account.positions[IID].available_quantity == registered + allotted


@pytest.mark.parametrize(
    ("policy", "message"),
    [
        (None, "paid rights policy missing"),
        (PaidRightsPolicy.SUBSCRIBE, "insufficient"),
    ],
)
def test_paid_rights_failure_preserves_cash_and_quantity(
    policy: PaidRightsPolicy | None, message: str
) -> None:
    account = _account(56, 100)
    broker = BacktestBrokerage(
        account,
        OrderBook(InMemoryOrderEventJournal()),
        paid_rights=(ISSUE,),
        paid_rights_policy=policy,
    )
    broker.process_pending(_session(ISSUE.record_date))
    before = account.get_view()
    with pytest.raises(ValueError, match=message):
        broker.settle(str(ISSUE.payment_date))
    assert account.get_view().cash == before.cash
    assert account.get_view().positions == before.positions


def _session(day: date) -> ProcessInput:
    return ProcessInput(datetime.fromisoformat(day.isoformat()), day.isoformat(), {})


def _account(quantity: int, cash: float) -> Account:
    positions = (
        {IID: Position(IID, quantity, quantity, 34.72, 34.72 * quantity, 0, 0, 0)}
        if quantity
        else {}
    )
    return Account(positions=positions, cash=CashBook(cash, cash, 0))
