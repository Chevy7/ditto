"""Unit tests for IndustryConcentrationPreCheck and KillSwitch wiring."""

from __future__ import annotations

from dataclasses import dataclass, replace

import pytest
from ditto_kernel.identity import InstrumentId
from ditto_kernel.order import OrderSide, OrderType
from ditto_kernel.trading import MarketSnapshot
from ditto_portfolio.accounting import (
    Account,
    CashAccountBuyingPower,
    CashBook,
    Position,
)
from ditto_risk.constraints.context import Decision, PreTradeContext
from ditto_risk.continuous_gate import (
    ContinuousRiskGate,
    DailyRiskInput,
    RiskDecisionKind,
    RiskGateContext,
)
from ditto_risk.exposure.checks import IndustryConcentrationPreCheck
from ditto_risk.kill_switch import (
    KillSwitchDecision,
    KillSwitchLevel,
    KillSwitchPolicy,
)
from ditto_risk.pre_trade import CompositePreTradeCheck, NoShortSellCheck

_I1 = InstrumentId(1)
_I2 = InstrumentId(2)
_I3 = InstrumentId(3)


@dataclass(frozen=True)
class _Order:
    instrument_id: InstrumentId
    quantity: int
    direction: OrderSide = OrderSide.BUY
    order_id: str = "ord-1"
    order_type: OrderType = OrderType.MARKET
    price: float | None = None

    def with_quantity(self, qty: int) -> _Order:
        return replace(self, quantity=qty)


def _snapshot(iid: InstrumentId, close: float) -> MarketSnapshot:
    return MarketSnapshot(
        instrument_id=iid,
        trade_date="2026-04-10",
        open=close,
        high=close,
        low=close,
        close=close,
        prev_close=close,
        volume=1_000_000.0,
        amount=close * 1_000_000.0,
    )


def _make_account_view(
    *,
    cash: float = 100_000.0,
    positions: dict[InstrumentId, tuple[int, float]] | None = None,
):
    pos_map: dict[InstrumentId, Position] = {}
    for iid, (qty, px) in (positions or {}).items():
        pos_map[iid] = Position(
            instrument_id=iid,
            quantity=qty,
            available_quantity=qty,
            average_cost=px,
            market_value=qty * px,
            unrealized_pnl=0.0,
            realized_pnl=0.0,
            total_fees=0.0,
        )
    account = Account(
        cash=CashBook(available=cash, settled=cash, frozen=0.0),
        positions=pos_map,
    )
    return account.get_view()


def test_industry_concentration_precheck_blocks_buy_exceeding_sw_l1_cap() -> None:
    """Combined existing + accepted + new BUY over SW L1 limit must REJECT."""
    # NAV = 100_000: cash 80_000 + I1 (20_000, Electronics)
    view = _make_account_view(cash=80_000.0, positions={_I1: (2000, 10.0)})
    ctx = PreTradeContext(
        account_view=view,
        rules={},
        market_snapshots={
            _I1: _snapshot(_I1, 10.0),
            _I2: _snapshot(_I2, 10.0),
            _I3: _snapshot(_I3, 10.0),
        },
        buying_power_model=CashAccountBuyingPower(),
        instrument_industries={_I1: "电子", _I2: "电子", _I3: "银行"},
    )
    check = IndustryConcentrationPreCheck(max_industry_weight=0.30)

    # Buying 1_500 shares of I2 (15_000 in Electronics) -> 35% > 30% -> REJECT
    over = check.check_order(
        _Order(instrument_id=_I2, quantity=1500, order_id="buy-over"), ctx
    )
    assert over.decision is Decision.REJECT
    assert "industry_concentration" in over.triggered_checks
    assert "电子" in (over.reason or "")

    # Buying 1_000 shares of I2 (10_000 in Electronics) -> 30% <= 30% -> ACCEPT
    ok = check.check_order(
        _Order(instrument_id=_I2, quantity=1000, order_id="buy-ok"), ctx
    )
    assert ok.decision is Decision.ACCEPT

    # After accepting buy-ok in same batch, 100 more of I1 -> 31% > 30% -> REJECT
    rolling_ctx = ctx.with_order_accepted(
        _Order(instrument_id=_I2, quantity=1000, order_id="buy-ok")
    )
    second_buy = check.check_order(
        _Order(instrument_id=_I1, quantity=100, order_id="buy-second"), rolling_ctx
    )
    assert second_buy.decision is Decision.REJECT
    assert "industry_concentration" in second_buy.triggered_checks

    # Buying 2_000 shares of I3 (20_000 in Bank = 20% <= 30%) -> ACCEPT
    other_ind = check.check_order(
        _Order(instrument_id=_I3, quantity=2000, order_id="buy-bank"), rolling_ctx
    )
    assert other_ind.decision is Decision.ACCEPT

    # Selling I1 is always allowed even if Electronics is at/above cap
    sell_res = check.check_order(
        _Order(
            instrument_id=_I1,
            quantity=500,
            direction=OrderSide.SELL,
            order_id="sell-i1",
        ),
        rolling_ctx,
    )
    assert sell_res.decision is Decision.ACCEPT


def test_industry_concentration_precheck_works_in_composite_and_empty_industries() -> (
    None
):
    """Empty instrument_industries accepts backward-compatibly; Composite propagates."""
    view = _make_account_view(cash=100_000.0)
    ctx_empty = PreTradeContext(
        account_view=view,
        rules={},
        market_snapshots={_I1: _snapshot(_I1, 10.0)},
        buying_power_model=CashAccountBuyingPower(),
    )
    composite = CompositePreTradeCheck(
        checks=(NoShortSellCheck(), IndustryConcentrationPreCheck(0.25))
    )
    assert (
        composite.check_order(
            _Order(instrument_id=_I1, quantity=4000, order_id="no-ind"), ctx_empty
        ).decision
        is Decision.ACCEPT
    )

    ctx_ind = replace(ctx_empty, instrument_industries={_I1: "医药生物"})
    rejected = composite.check_order(
        _Order(instrument_id=_I1, quantity=4000, order_id="with-ind"), ctx_ind
    )
    assert rejected.decision is Decision.REJECT
    assert "industry_concentration" in rejected.triggered_checks


def test_kill_switch_policy_levels_and_continuous_risk_gate_wiring() -> None:
    """KillSwitchPolicy integrates with ContinuousRiskGate across all 3 levels."""
    policy = KillSwitchPolicy(
        alert_drawdown=0.05,
        halt_drawdown=0.10,
        liquidate_drawdown=0.20,
    )
    gate = ContinuousRiskGate(
        account_id="paper-1",
        sleeve_id="core",
        max_drawdown=0.25,
        kill_switch=policy,
    )
    view = _make_account_view(cash=50_000.0, positions={_I1: (5000, 10.0)})
    pre_ctx = PreTradeContext(
        account_view=view,
        rules={},
        market_snapshots={_I1: _snapshot(_I1, 10.0)},
        buying_power_model=CashAccountBuyingPower(),
        instrument_industries={_I1: "电子"},
    )
    gate_ctx = RiskGateContext(
        account_id="paper-1",
        sleeve_id="core",
        trade_date="2026-04-10",
        account_view=view,
        position_fingerprint="pos:v1",
        pre_trade_context=pre_ctx,
    )

    # Peak NAV = 100k -> no kill switch
    r0 = gate.daily_scan(DailyRiskInput(context=gate_ctx, nav=100_000.0))
    assert r0.readiness == "ready"
    assert r0.kill_switch_decision is None

    # 7% drawdown -> ALERT_ONLY (does not lock gate, buy still allowed)
    r1 = gate.daily_scan(DailyRiskInput(context=gate_ctx, nav=93_000.0))
    assert r1.readiness == "ready"
    assert r1.kill_switch_decision is not None
    assert r1.kill_switch_decision.level is KillSwitchLevel.ALERT_ONLY
    assert "drawdown" in r1.kill_switch_decision.reason
    assert (
        gate.pre_trade(
            _Order(instrument_id=_I1, quantity=100, order_id="buy-alert"), gate_ctx
        ).kind
        is RiskDecisionKind.ALLOW
    )

    # 12% drawdown -> HALT_NEW_ORDERS (locks gate and blocks new BUY)
    r2 = gate.daily_scan(DailyRiskInput(context=gate_ctx, nav=88_000.0))
    assert r2.readiness == "blocked"
    assert r2.kill_switch_decision is not None
    assert r2.kill_switch_decision.level is KillSwitchLevel.HALT_NEW_ORDERS
    buy_halt = gate.pre_trade(
        _Order(instrument_id=_I1, quantity=100, order_id="buy-halted"), gate_ctx
    )
    assert buy_halt.kind is RiskDecisionKind.REJECT
    assert buy_halt.kill_switch_decision is not None
    assert buy_halt.kill_switch_decision.level is KillSwitchLevel.HALT_NEW_ORDERS
    assert "drawdown" in (buy_halt.reason or "")

    # 22% drawdown -> LIQUIDATE_ALL (blocks BUY, allows risk-reducing SELL)
    r3 = gate.daily_scan(DailyRiskInput(context=gate_ctx, nav=78_000.0))
    assert r3.readiness == "blocked"
    assert r3.kill_switch_decision is not None
    assert r3.kill_switch_decision.level is KillSwitchLevel.LIQUIDATE_ALL
    buy_liq = gate.pre_trade(
        _Order(instrument_id=_I1, quantity=100, order_id="buy-liq"), gate_ctx
    )
    assert buy_liq.kind is RiskDecisionKind.REJECT
    assert buy_liq.kill_switch_decision is not None
    assert buy_liq.kill_switch_decision.level is KillSwitchLevel.LIQUIDATE_ALL

    sell_liq = gate.pre_trade(
        _Order(
            instrument_id=_I1,
            quantity=100,
            direction=OrderSide.SELL,
            order_id="sell-liq",
        ),
        gate_ctx,
    )
    assert sell_liq.kind is RiskDecisionKind.ALLOW


def test_kill_switch_manual_trigger_and_industry_breach() -> None:
    """Manual trigger and SW L1 industry breach emit KillSwitchDecision."""
    policy = KillSwitchPolicy(halt_industry_concentration=0.35)
    gate = ContinuousRiskGate(
        account_id="paper-2",
        sleeve_id="core",
        kill_switch=policy,
    )
    view = _make_account_view(
        cash=50_000.0,
        positions={_I1: (2500, 10.0), _I2: (2500, 10.0)},  # 50% Electronics
    )
    pre_ctx = PreTradeContext(
        account_view=view,
        rules={},
        market_snapshots={
            _I1: _snapshot(_I1, 10.0),
            _I2: _snapshot(_I2, 10.0),
        },
        buying_power_model=CashAccountBuyingPower(),
        instrument_industries={_I1: "电子", _I2: "电子"},
    )
    gate_ctx = RiskGateContext(
        account_id="paper-2",
        sleeve_id="core",
        trade_date="2026-04-10",
        account_view=view,
        position_fingerprint="pos:v2",
        pre_trade_context=pre_ctx,
    )
    report = gate.daily_scan(DailyRiskInput(context=gate_ctx, nav=100_000.0))
    assert report.readiness == "blocked"
    assert report.kill_switch_decision is not None
    assert report.kill_switch_decision.level is KillSwitchLevel.HALT_NEW_ORDERS
    assert "industry" in report.kill_switch_decision.reason

    # Manual trigger on a clean gate
    gate2 = ContinuousRiskGate(account_id="paper-3", sleeve_id="core")
    manual = KillSwitchDecision(
        level=KillSwitchLevel.HALT_NEW_ORDERS,
        reason="manual_operator_halt",
        triggered_at="2026-04-10T09:30:00+08:00",
    )
    gate2.trigger_kill_switch(manual)
    assert gate2.kill_switch_decision == manual
    with pytest.raises(ValueError, match="ordered"):
        KillSwitchPolicy(alert_drawdown=0.15, halt_drawdown=0.10)
