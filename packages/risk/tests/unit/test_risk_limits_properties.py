"""Hypothesis property tests for pre-trade, drawdown, and concentration risk limits."""

from __future__ import annotations

import math
from dataclasses import dataclass
from types import MappingProxyType
from unittest.mock import MagicMock

from ditto_execution.orders.ids import ClientOrderId
from ditto_execution.orders.model import Order
from ditto_kernel.identity import InstrumentId
from ditto_kernel.order import OrderSide, OrderType
from ditto_kernel.trading import MarketSnapshot
from ditto_portfolio.accounting import AccountView, BuyingPowerModel, CashBook
from ditto_risk.constraints.checks import (
    BuyingPowerCheck,
    DailyTurnoverPreCheck,
    LotSizeCheck,
    PriceValidityCheck,
)
from ditto_risk.constraints.context import Decision, PreTradeContext
from ditto_risk.drawdown.rules import MaxDrawdownRule
from ditto_risk.portfolio_risk import (
    PositionRiskInput,
    compute_exposure_bars,
    compute_portfolio_concentration,
)
from ditto_risk.post_trade import BarSlice, RiskActionType, RiskSeverity
from hypothesis import given, settings
from hypothesis import strategies as st


@dataclass(frozen=True)
class _EmptySlice:
    bars: MappingProxyType[InstrumentId, BarSlice] = MappingProxyType({})


_IID = InstrumentId(1)


def _make_context(
    *,
    buying_power: float,
    nav: float,
    close: float,
    limit_down: float | None = None,
    limit_up: float | None = None,
) -> PreTradeContext:
    bp = MagicMock(spec=BuyingPowerModel)
    bp.available_buying_power.return_value = buying_power
    account = AccountView(
        positions=MappingProxyType({}),
        cash=CashBook(available=buying_power, settled=buying_power, frozen=0.0),
        total_value=nav,
        nav=nav,
        exposure=0.0,
    )
    snap = MarketSnapshot(
        trade_date="2026-03-02",
        instrument_id=_IID,
        open=close,
        high=close,
        low=close,
        close=close,
        prev_close=close,
        volume=1_000_000.0,
        amount=10_000_000.0,
        limit_down=limit_down,
        limit_up=limit_up,
    )
    return PreTradeContext(
        account_view=account,
        rules={},
        market_snapshots={_IID: snap},
        buying_power_model=bp,
    )


@settings(max_examples=40, deadline=None)
@given(
    limit_down=st.floats(
        min_value=1.0, max_value=100.0, allow_nan=False, allow_infinity=False
    ),
    spread=st.floats(
        min_value=0.1, max_value=30.0, allow_nan=False, allow_infinity=False
    ),
    order_price=st.floats(
        min_value=0.5, max_value=150.0, allow_nan=False, allow_infinity=False
    ),
)
def test_price_validity_exact_limit_band_boundary(
    limit_down: float, spread: float, order_price: float
) -> None:
    limit_up = limit_down + spread
    ctx = _make_context(
        buying_power=1_000_000.0,
        nav=1_000_000.0,
        close=(limit_down + limit_up) / 2.0,
        limit_down=limit_down,
        limit_up=limit_up,
    )
    order = Order(
        client_id=ClientOrderId("lim-1"),
        instrument_id=_IID,
        order_type=OrderType.LIMIT,
        direction=OrderSide.BUY,
        quantity=100,
        price=order_price,
    )
    res = PriceValidityCheck().check_order(order, ctx)
    if limit_down <= order_price <= limit_up:
        assert res.decision == Decision.ACCEPT
    else:
        assert res.decision == Decision.REJECT
        assert "price_validity" in res.triggered_checks


@settings(max_examples=40, deadline=None)
@given(
    qty=st.integers(min_value=1, max_value=20_000),
    side=st.sampled_from([OrderSide.BUY, OrderSide.SELL]),
)
def test_lot_size_check_enforces_exact_board_lot_for_buys(
    qty: int, side: OrderSide
) -> None:
    ctx = _make_context(buying_power=1_000_000.0, nav=1_000_000.0, close=10.0)
    order = Order(
        client_id=ClientOrderId("lot-1"),
        instrument_id=_IID,
        order_type=OrderType.MARKET,
        direction=side,
        quantity=qty,
    )
    res = LotSizeCheck().check_order(order, ctx)
    if side == OrderSide.SELL or qty % 100 == 0:
        assert res.decision == Decision.ACCEPT
    else:
        assert res.decision == Decision.RESIZE
        assert res.resized_quantity is not None
        assert res.resized_quantity % 100 == 0
        assert res.resized_quantity > qty


@settings(max_examples=40, deadline=None)
@given(
    nav=st.floats(
        min_value=10_000.0, max_value=5_000_000.0, allow_nan=False, allow_infinity=False
    ),
    price=st.floats(
        min_value=1.0, max_value=200.0, allow_nan=False, allow_infinity=False
    ),
    qty=st.integers(min_value=100, max_value=10_000),
    max_turnover=st.floats(
        min_value=0.05, max_value=0.95, allow_nan=False, allow_infinity=False
    ),
    buying_power=st.floats(
        min_value=0.0, max_value=5_000_000.0, allow_nan=False, allow_infinity=False
    ),
)
def test_buying_power_and_daily_turnover_limit_boundaries(
    nav: float,
    price: float,
    qty: int,
    max_turnover: float,
    buying_power: float,
) -> None:
    ctx = _make_context(buying_power=buying_power, nav=nav, close=price)
    order = Order(
        client_id=ClientOrderId("bp-1"),
        instrument_id=_IID,
        order_type=OrderType.MARKET,
        direction=OrderSide.BUY,
        quantity=qty,
    )
    cost = ctx.estimate_order_cost(order)
    bp_res = BuyingPowerCheck().check_order(order, ctx)
    assert bp_res.decision == (
        Decision.ACCEPT if buying_power >= cost else Decision.REJECT
    )

    turn_res = DailyTurnoverPreCheck(max_turnover=max_turnover).check_order(order, ctx)
    turnover = (qty * price) / nav
    assert turn_res.decision == (
        Decision.REJECT if turnover > max_turnover else Decision.ACCEPT
    )


@settings(max_examples=40, deadline=None)
@given(
    peak_nav=st.floats(
        min_value=10_000.0,
        max_value=10_000_000.0,
        allow_nan=False,
        allow_infinity=False,
    ),
    warn=st.floats(
        min_value=0.02, max_value=0.25, allow_nan=False, allow_infinity=False
    ),
    gap=st.floats(
        min_value=0.02, max_value=0.30, allow_nan=False, allow_infinity=False
    ),
    drawdown_ratio=st.floats(
        min_value=0.0, max_value=0.80, allow_nan=False, allow_infinity=False
    ),
)
def test_max_drawdown_monotonic_severity_and_checkpoint_roundtrip(
    peak_nav: float, warn: float, gap: float, drawdown_ratio: float
) -> None:
    emergency = min(0.95, warn + gap)
    rule = MaxDrawdownRule(warning_threshold=warn, emergency_threshold=emergency)
    empty_slice = _EmptySlice()

    peak_view = AccountView(
        positions=MappingProxyType({}),
        cash=CashBook(available=peak_nav, settled=peak_nav, frozen=0.0),
        total_value=peak_nav,
        nav=peak_nav,
        exposure=0.0,
    )
    assert rule.scan(peak_view, empty_slice) == []

    # Checkpoint & restore preserves peak NAV exactly
    ckpt = rule.checkpoint_state()
    restored = MaxDrawdownRule(warning_threshold=warn, emergency_threshold=emergency)
    restored.restore_checkpoint_state(ckpt)

    trough_nav = peak_nav * (1.0 - drawdown_ratio)
    trough_view = AccountView(
        positions=MappingProxyType({}),
        cash=CashBook(available=trough_nav, settled=trough_nav, frozen=0.0),
        total_value=trough_nav,
        nav=trough_nav,
        exposure=0.0,
    )
    actions = restored.scan(trough_view, empty_slice)
    actual_dd = (peak_nav - trough_nav) / peak_nav
    if actual_dd >= emergency:
        assert len(actions) == 1
        assert actions[0].severity == RiskSeverity.EMERGENCY
        assert actions[0].action_type == RiskActionType.LIQUIDATE
    elif actual_dd >= warn:
        assert len(actions) == 1
        assert actions[0].severity == RiskSeverity.WARNING
        assert actions[0].action_type == RiskActionType.ALERT
    else:
        assert actions == []


@settings(max_examples=40, deadline=None)
@given(
    mvs=st.lists(
        st.tuples(
            st.floats(
                min_value=100.0,
                max_value=500_000.0,
                allow_nan=False,
                allow_infinity=False,
            ),
            st.sampled_from(["银行", "电子", "医药生物"]),
            st.sampled_from(["大盘 (>=500亿)", "中盘 (100-500亿)", "小盘 (<100亿)"]),
        ),
        min_size=1,
        max_size=10,
    ),
    cash_buffer=st.floats(
        min_value=0.0, max_value=500_000.0, allow_nan=False, allow_infinity=False
    ),
)
def test_concentration_monotonicity_hhi_bounds_and_exposure_conservation(
    mvs: list[tuple[float, str, str]], cash_buffer: float
) -> None:
    positions = [
        PositionRiskInput(
            instrument_id=idx + 1,
            market_value=mv,
            industry=ind,
            market_cap_bucket=cap,
        )
        for idx, (mv, ind, cap) in enumerate(mvs)
    ]
    invested = sum(mv for mv, _, _ in mvs)
    total_equity = invested + cash_buffer

    conc = compute_portfolio_concentration(positions, total_equity=total_equity)
    assert conc.position_count == len(positions)
    assert (
        0.0
        <= conc.top1_weight_pct
        <= conc.top3_weight_pct
        <= conc.top5_weight_pct
        <= 100.01
    )
    assert 0.0 <= conc.hhi <= 1.000001

    ind_bars, cap_bars = compute_exposure_bars(positions, total_equity=total_equity)
    assert math.isclose(
        sum(b.market_value for b in ind_bars), invested, rel_tol=1e-4, abs_tol=0.1
    )
    assert math.isclose(
        sum(b.market_value for b in cap_bars), invested, rel_tol=1e-4, abs_tol=0.1
    )
    assert sum(b.position_count for b in ind_bars) == len(positions)
    assert sum(b.position_count for b in cap_bars) == len(positions)
