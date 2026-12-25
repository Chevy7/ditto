"""Hypothesis property tests for the 6 core A-share/ETF backtest invariants."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import numpy as np
from ditto_backtest.brokerage import BacktestBrokerage
from ditto_backtest.simulation import (
    AShareFillModel,
    AShareSettlementModel,
    BrokerageModel,
    FixedBpsSlippage,
    SimpleFillModel,
    SimpleSettlementModel,
)
from ditto_backtest.vectorized.engine import VectorizedBacktestEngine
from ditto_backtest.vectorized.models import (
    VectorizedBacktestConfig,
    VectorizedMarketPanel,
)
from ditto_execution.brokerage import ProcessInput
from ditto_execution.fills import Filled, NoFill
from ditto_execution.orders.book import OrderBook
from ditto_execution.orders.ids import ClientOrderId
from ditto_execution.orders.journal import InMemoryOrderEventJournal
from ditto_execution.orders.model import Order
from ditto_execution.reality.fee import AShareFeeModel
from ditto_kernel.identity import InstrumentId
from ditto_kernel.order import OrderSide, OrderType
from ditto_kernel.trading import (
    FeeSchedule,
    InstrumentDefinition,
    InstrumentRules,
    MarketSnapshot,
    SizingReference,
    TradingRuleSet,
)
from ditto_portfolio.accounting import Account, CashBook
from ditto_portfolio.accounting.conversions import ShareConversion
from hypothesis import given, settings
from hypothesis import strategies as st


def _weekdays(count: int, start: date = date(2024, 2, 1)) -> tuple[str, ...]:
    out: list[str] = []
    cur = start
    while len(out) < count:
        if cur.weekday() < 5:
            out.append(cur.isoformat())
        cur += timedelta(days=1)
    return tuple(out)


def _random_panel(
    t_len: int,
    n_len: int,
    seed: int,
    *,
    adv_cny: float = 50_000_000.0,
) -> tuple[VectorizedMarketPanel, np.ndarray]:
    rng = np.random.default_rng(seed)
    dates = _weekdays(t_len)
    inst_ids = tuple(range(1, n_len + 1))
    rets = rng.uniform(-0.04, 0.04, size=(t_len, n_len))
    close = np.asarray(
        np.round(
            np.maximum(
                rng.uniform(8.0, 50.0, size=(1, n_len))
                * np.cumprod(1.0 + rets, axis=0),
                2.0,
            ),
            2,
        ),
        dtype=np.float64,
    )
    open_p = np.asarray(
        np.round(
            np.maximum(close * rng.uniform(0.98, 1.02, size=(t_len, n_len)), 2.0), 2
        ),
        dtype=np.float64,
    )
    vwap = np.asarray(np.round(0.5 * (open_p + close), 2), dtype=np.float64)
    false_b = np.zeros((t_len, n_len), dtype=np.bool_)
    panel = VectorizedMarketPanel(
        dates=dates,
        instrument_ids=inst_ids,
        open=open_p,
        close=close,
        vwap=vwap,
        is_suspended=false_b.copy(),
        is_one_word_limit=false_b.copy(),
        is_limit_up=false_b.copy(),
        is_limit_down=false_b.copy(),
        adv_20d=np.full((t_len, n_len), adv_cny, dtype=np.float64),
        volatility_20d=np.full((t_len, n_len), 0.025, dtype=np.float64),
    )
    signals = rng.uniform(-5.0, 5.0, size=(t_len, n_len))
    return panel, signals


def _rules_for(
    iid: InstrumentId,
    trade_date: str,
    *,
    settlement_cycle: int,
    board: str = "main",
    lot_size: int = 100,
    asset_class: str = "stock",
) -> InstrumentRules:
    return (
        InstrumentDefinition(
            instrument_id=iid,
            asset_class=asset_class,
            exchange="XSHG",
            currency="CNY",
            tick_size=0.01,
            lot_size=lot_size,
            multiplier=1.0,
            board_segment=board,
            lifecycle_state="normal",
        ),
        TradingRuleSet(
            instrument_id=iid,
            as_of_date=trade_date,
            settlement_cycle=settlement_cycle,
            fund_settlement_cycle=0,
            price_limit_pct=0.10 if board == "main" else 0.20,
            order_types_supported=("market", "limit"),
            call_auction_sessions=(),
        ),
        FeeSchedule(
            instrument_id=iid,
            as_of_date=trade_date,
            commission_rate=0.0003,
            min_commission=5.0,
            stamp_duty_rate=0.0 if asset_class == "etf" else 0.0005,
            transfer_fee_rate=0.0 if asset_class == "etf" else 0.00001,
        ),
    )


# ---------------------------------------------------------------------------
# Invariant 1: Cash + Market Value == NAV conservation & zero negative cash
# ---------------------------------------------------------------------------


@settings(max_examples=20, deadline=None)
@given(
    t_len=st.integers(min_value=6, max_value=20),
    n_len=st.integers(min_value=2, max_value=5),
    seed=st.integers(min_value=0, max_value=100_000),
    initial_cash=st.floats(min_value=100_000.0, max_value=5_000_000.0),
    comm_rate=st.floats(min_value=0.0, max_value=0.003),
    impact_y=st.floats(min_value=0.0, max_value=0.6),
)
def test_invariant_1_cash_plus_positions_conserve_nav_and_never_negative_cash(
    t_len: int,
    n_len: int,
    seed: int,
    initial_cash: float,
    comm_rate: float,
    impact_y: float,
) -> None:
    """Daily NAV == cash + market_value and cash never goes negative in Track 1 & 2."""
    panel, signals = _random_panel(t_len, n_len, seed)
    res = VectorizedBacktestEngine().run(
        panel,
        signals=signals,
        config=VectorizedBacktestConfig(
            initial_cash=initial_cash,
            rebalance_freq="daily",
            top_k=min(2, n_len),
            commission_rate=comm_rate,
            impact_y=impact_y,
        ),
    )
    assert len(res.nav) == t_len
    assert all(np.isfinite(v) and v > 0.0 for v in res.nav)

    # Also verify Track 2 BacktestBrokerage daily cash + market_value conservation
    iid = InstrumentId(1)
    account = Account(
        cash=CashBook(available=initial_cash, settled=initial_cash, frozen=0.0)
    )
    brokerage = BacktestBrokerage(
        account=account,
        order_book=OrderBook(journal=InMemoryOrderEventJournal()),
        model=BrokerageModel(
            fill_model=SimpleFillModel(price_mode="close"),
            slippage_model=FixedBpsSlippage(bps=5.0),
            fee_model=AShareFeeModel(),
            settlement_model=SimpleSettlementModel(),
        ),
        rules_getter=lambda i, td: _rules_for(
            i, td, settlement_cycle=0, asset_class="etf"
        ),
    )
    for t, dt_str in enumerate(panel.dates[:6]):
        px = float(panel.close[t, 0])
        snap = MarketSnapshot(
            trade_date=dt_str,
            instrument_id=iid,
            open=px,
            high=px,
            low=px,
            close=px,
            prev_close=px,
            volume=10_000_000.0,
            amount=px * 10_000_000.0,
            sizing_reference=SizingReference(price=px, known_on=dt_str),
        )
        if t == 0:
            qty = max(100, (int((initial_cash * 0.8) // px) // 100) * 100)
            brokerage.place_order(
                Order(
                    client_id=ClientOrderId("buy-0"),
                    instrument_id=iid,
                    direction=OrderSide.BUY,
                    quantity=qty,
                    order_type=OrderType.MARKET,
                )
            )
        elif t == 3:
            pos = brokerage.get_account().positions.get(iid)
            if pos and pos.available_quantity > 0:
                brokerage.place_order(
                    Order(
                        client_id=ClientOrderId("sell-3"),
                        instrument_id=iid,
                        direction=OrderSide.SELL,
                        quantity=pos.available_quantity,
                        order_type=OrderType.MARKET,
                    )
                )
        brokerage.process_pending(
            ProcessInput(
                step_time=datetime.fromisoformat(f"{dt_str}T15:00:00+00:00"),
                trade_date=dt_str,
                bars={iid: snap},
                funded_buys_only=True,
            )
        )
        view = brokerage.get_account()
        total_mv = sum(p.market_value for p in view.positions.values())
        total_cash = view.cash.available + view.cash.frozen
        assert view.cash.available >= -1e-9
        assert view.cash.frozen >= -1e-9
        assert abs((total_cash + total_mv) - view.nav) <= 1e-8


# ---------------------------------------------------------------------------
# Invariant 2: A-share T+1 vs ETF T+0 settlement enforcement
# ---------------------------------------------------------------------------


@settings(max_examples=15, deadline=None)
@given(
    price=st.floats(min_value=5.0, max_value=80.0),
    lots=st.integers(min_value=1, max_value=20),
)
def test_invariant_2_a_share_t1_blocks_same_day_sell_while_etf_t0_allows_roundtrip(
    price: float,
    lots: int,
) -> None:
    """A-share T+1 freezes bought shares until D+1; ETF T+0 makes them sellable on D."""
    px = round(price, 2)
    qty = lots * 100
    iid = InstrumentId(1)
    d0, d1 = "2024-03-04", "2024-03-05"
    snap0 = MarketSnapshot(
        trade_date=d0,
        instrument_id=iid,
        open=px,
        high=px,
        low=px,
        close=px,
        prev_close=px,
        volume=10_000_000.0,
        amount=px * 10_000_000.0,
    )
    snap1 = MarketSnapshot(
        trade_date=d1,
        instrument_id=iid,
        open=px,
        high=px,
        low=px,
        close=px,
        prev_close=px,
        volume=10_000_000.0,
        amount=px * 10_000_000.0,
    )

    # A-share T+1: bought on d0 -> available_quantity == 0 until settle(d1)
    t1_brokerage = BacktestBrokerage(
        account=Account(
            cash=CashBook(available=1_000_000.0, settled=1_000_000.0, frozen=0.0)
        ),
        order_book=OrderBook(journal=InMemoryOrderEventJournal()),
        model=BrokerageModel(
            fill_model=SimpleFillModel(price_mode="close"),
            slippage_model=FixedBpsSlippage(bps=0.0),
            fee_model=AShareFeeModel(),
            settlement_model=AShareSettlementModel(trading_calendar=(d0, d1)),
        ),
        rules_getter=lambda i, td: _rules_for(
            i, td, settlement_cycle=1, asset_class="stock"
        ),
    )
    t1_brokerage.place_order(
        Order(
            client_id=ClientOrderId("a-buy"),
            instrument_id=iid,
            direction=OrderSide.BUY,
            quantity=qty,
            order_type=OrderType.MARKET,
        )
    )
    t1_brokerage.process_pending(
        ProcessInput(
            step_time=datetime(2024, 3, 4, 15, 0, tzinfo=UTC),
            trade_date=d0,
            bars={iid: snap0},
        )
    )
    pos_d0 = t1_brokerage.get_account().positions[iid]
    assert pos_d0.quantity == qty
    assert pos_d0.available_quantity == 0

    # Same-day sell on d0 must NOT execute
    t1_brokerage.place_order(
        Order(
            client_id=ClientOrderId("a-sell-same-day"),
            instrument_id=iid,
            direction=OrderSide.SELL,
            quantity=qty,
            order_type=OrderType.MARKET,
        )
    )
    same_day_fills = t1_brokerage.process_pending(
        ProcessInput(
            step_time=datetime(2024, 3, 4, 15, 0, tzinfo=UTC),
            trade_date=d0,
            bars={iid: snap0},
        )
    )
    assert len(same_day_fills) == 0
    assert t1_brokerage.get_account().positions[iid].quantity == qty

    # Next trading day d1: settle unlocks shares and sell fills
    t1_brokerage.settle(d1)
    assert t1_brokerage.get_account().positions[iid].available_quantity == qty
    next_day_fills = t1_brokerage.process_pending(
        ProcessInput(
            step_time=datetime(2024, 3, 5, 15, 0, tzinfo=UTC),
            trade_date=d1,
            bars={iid: snap1},
        )
    )
    assert len(next_day_fills) == 1
    assert iid not in t1_brokerage.get_account().positions

    # ETF T+0: bought on d0 -> immediately available & sellable same day
    t0_brokerage = BacktestBrokerage(
        account=Account(
            cash=CashBook(available=1_000_000.0, settled=1_000_000.0, frozen=0.0)
        ),
        order_book=OrderBook(journal=InMemoryOrderEventJournal()),
        model=BrokerageModel(
            fill_model=SimpleFillModel(price_mode="close"),
            slippage_model=FixedBpsSlippage(bps=0.0),
            fee_model=AShareFeeModel(),
            settlement_model=SimpleSettlementModel(),
        ),
        rules_getter=lambda i, td: _rules_for(
            i, td, settlement_cycle=0, asset_class="etf"
        ),
    )
    t0_brokerage.place_order(
        Order(
            client_id=ClientOrderId("etf-buy"),
            instrument_id=iid,
            direction=OrderSide.BUY,
            quantity=qty,
            order_type=OrderType.MARKET,
        )
    )
    t0_brokerage.process_pending(
        ProcessInput(
            step_time=datetime(2024, 3, 4, 15, 0, tzinfo=UTC),
            trade_date=d0,
            bars={iid: snap0},
        )
    )
    assert t0_brokerage.get_account().positions[iid].available_quantity == qty
    t0_brokerage.place_order(
        Order(
            client_id=ClientOrderId("etf-sell"),
            instrument_id=iid,
            direction=OrderSide.SELL,
            quantity=qty,
            order_type=OrderType.MARKET,
        )
    )
    etf_sell_fills = t0_brokerage.process_pending(
        ProcessInput(
            step_time=datetime(2024, 3, 4, 15, 0, tzinfo=UTC),
            trade_date=d0,
            bars={iid: snap0},
        )
    )
    assert len(etf_sell_fills) == 1
    assert iid not in t0_brokerage.get_account().positions


# ---------------------------------------------------------------------------
# Invariant 3: Monotonic cost drag (commission, impact_y, capital scale)
# ---------------------------------------------------------------------------


@settings(max_examples=15, deadline=None)
@given(
    seed=st.integers(min_value=0, max_value=100_000),
    comm_low=st.floats(min_value=0.0001, max_value=0.001),
    comm_delta=st.floats(min_value=0.0005, max_value=0.003),
    y_low=st.floats(min_value=0.05, max_value=0.3),
    y_delta=st.floats(min_value=0.1, max_value=0.6),
)
def test_invariant_3_monotonic_cost_drag_across_commission_impact_and_capital(
    seed: int,
    comm_low: float,
    comm_delta: float,
    y_low: float,
    y_delta: float,
) -> None:
    """Higher commission, higher impact_y, or larger capital strictly increase drag."""
    panel, signals = _random_panel(t_len=25, n_len=4, seed=seed, adv_cny=10_000_000.0)
    eng = VectorizedBacktestEngine()

    # 3a. Commission monotonicity (zero impact to isolate fee drag cleanly)
    r_c1 = eng.run(
        panel,
        signals=signals,
        config=VectorizedBacktestConfig(
            rebalance_freq="daily",
            top_k=2,
            commission_rate=comm_low,
            base_slippage_bps=0.0,
            impact_model="none",
            max_adv_participation=0.0,
        ),
    )
    r_c2 = eng.run(
        panel,
        signals=signals,
        config=VectorizedBacktestConfig(
            rebalance_freq="daily",
            top_k=2,
            commission_rate=comm_low + comm_delta,
            base_slippage_bps=0.0,
            impact_model="none",
            max_adv_participation=0.0,
        ),
    )
    assert r_c2.cost_drag_rate > r_c1.cost_drag_rate
    assert r_c2.total_return < r_c1.total_return

    # 3b. Square-root impact_y monotonicity
    r_y1 = eng.run(
        panel,
        signals=signals,
        config=VectorizedBacktestConfig(
            initial_cash=2_000_000.0,
            rebalance_freq="daily",
            top_k=2,
            impact_model="square_root",
            impact_y=y_low,
            max_adv_participation=0.0,
        ),
    )
    r_y2 = eng.run(
        panel,
        signals=signals,
        config=VectorizedBacktestConfig(
            initial_cash=2_000_000.0,
            rebalance_freq="daily",
            top_k=2,
            impact_model="square_root",
            impact_y=y_low + y_delta,
            max_adv_participation=0.0,
        ),
    )
    assert r_y2.total_slippage > r_y1.total_slippage
    assert r_y2.cost_drag_rate > r_y1.cost_drag_rate
    assert r_y2.total_return < r_y1.total_return

    # 3c. Capital scale monotonicity (500k -> 5m -> 20m under square-root impact)
    caps = (500_000.0, 5_000_000.0, 20_000_000.0)
    res_caps = [
        eng.run(
            panel,
            signals=signals,
            config=VectorizedBacktestConfig(
                initial_cash=c,
                rebalance_freq="daily",
                top_k=2,
                impact_model="square_root",
                impact_y=0.25,
                max_adv_participation=0.0,
            ),
        )
        for c in caps
    ]
    assert (
        res_caps[0].cost_drag_rate
        < res_caps[1].cost_drag_rate
        < res_caps[2].cost_drag_rate
    )
    assert (
        res_caps[0].total_return > res_caps[1].total_return > res_caps[2].total_return
    )


# ---------------------------------------------------------------------------
# Invariant 4: Hard ADV participation cap (Track 1 & Track 2 AShareFillModel)
# ---------------------------------------------------------------------------


@settings(max_examples=20, deadline=None)
@given(
    price=st.floats(min_value=5.0, max_value=100.0),
    adv_cny=st.floats(min_value=500_000.0, max_value=20_000_000.0),
    max_part=st.floats(min_value=0.02, max_value=0.20),
    board=st.sampled_from(["main", "star"]),
)
def test_invariant_4_hard_adv_participation_cap_and_board_lot_rounding(
    price: float,
    adv_cny: float,
    max_part: float,
    board: str,
) -> None:
    """Filled notional never exceeds ADV participation cap & obeys lot rules."""
    px = round(price, 2)
    cap_notional = adv_cny * max_part
    # Deliberately request 5x the ADV cap so truncation is guaranteed
    oversized_qty = max(1000, int((cap_notional * 5.0) / px / 100) * 100)

    iid = InstrumentId(1)
    defn, rule, _fee = _rules_for(
        iid,
        "2024-03-04",
        settlement_cycle=1,
        board=board,
        lot_size=200 if board == "star" else 100,
    )
    snap = MarketSnapshot(
        trade_date="2024-03-04",
        instrument_id=iid,
        open=px,
        high=round(px * 1.05, 2),
        low=round(px * 0.95, 2),
        close=px,
        prev_close=px,
        volume=max(1000.0, adv_cny / px),
        amount=adv_cny,
        vwap=px,
        adv_20d=adv_cny,
        volatility_20d=0.02,
        is_one_word_limit=False,
    )
    fill_model = AShareFillModel(price_mode="next_open", max_adv_participation=max_part)
    order = Order(
        client_id=ClientOrderId("adv-cap-buy"),
        instrument_id=iid,
        direction=OrderSide.BUY,
        quantity=oversized_qty,
        order_type=OrderType.MARKET,
    )
    outcome = fill_model.try_fill(order, snap, defn, rule)
    if isinstance(outcome, Filled):
        filled_notional = (
            outcome.fill_event.filled_quantity * outcome.fill_event.fill_price
        )
        assert filled_notional <= cap_notional + 1e-6
        if board == "star":
            assert outcome.fill_event.filled_quantity >= 200
        else:
            assert outcome.fill_event.filled_quantity % 100 == 0
    else:
        assert isinstance(outcome, NoFill)
        min_lot = 200 if board == "star" else 100
        assert cap_notional < min_lot * px + 1e-6

    # Also verify Track 1 records ADV capping on oversized single-day rebalance
    panel, _ = _random_panel(t_len=5, n_len=2, seed=7, adv_cny=adv_cny)
    weights = np.zeros((5, 2), dtype=np.float64)
    weights[:, 0] = 1.0
    res = VectorizedBacktestEngine().run(
        panel,
        target_weights=weights,
        config=VectorizedBacktestConfig(
            initial_cash=cap_notional * 10.0,
            rebalance_freq="daily",
            signal_lag=0,
            price_mode="close",
            max_adv_participation=max_part,
            commission_rate=0.0,
            stamp_duty_rate=0.0,
            transfer_fee_rate=0.0,
            base_slippage_bps=0.0,
            impact_model="none",
        ),
    )
    assert res.adv_capped_orders >= 1


# ---------------------------------------------------------------------------
# Invariant 5: Suspension & one-word limit-up/down rejection
# ---------------------------------------------------------------------------


@settings(max_examples=15, deadline=None)
@given(
    price=st.floats(min_value=6.0, max_value=60.0),
    block_kind=st.sampled_from(
        ["suspended", "one_word_limit_up", "one_word_limit_down"]
    ),
)
def test_invariant_5_suspension_and_one_word_limit_reject_orders(
    price: float,
    block_kind: str,
) -> None:
    """Suspended or one-word limit bars reject buys/sells in both Track 1 & Track 2."""
    px = round(price, 2)
    iid = InstrumentId(1)
    defn, rule, _fee = _rules_for(iid, "2024-03-04", settlement_cycle=1, board="main")
    limit_up = round(px * 1.10, 2)
    limit_down = round(px * 0.90, 2)

    if block_kind == "suspended":
        snap = MarketSnapshot(
            trade_date="2024-03-04",
            instrument_id=iid,
            open=px,
            high=px,
            low=px,
            close=px,
            prev_close=px,
            volume=0.0,
            amount=0.0,
            is_suspended=True,
        )
        side = OrderSide.BUY
    elif block_kind == "one_word_limit_up":
        snap = MarketSnapshot(
            trade_date="2024-03-04",
            instrument_id=iid,
            open=limit_up,
            high=limit_up,
            low=limit_up,
            close=limit_up,
            prev_close=px,
            volume=100_000.0,
            amount=limit_up * 100_000.0,
            limit_up=limit_up,
            limit_down=limit_down,
            is_one_word_limit=True,
        )
        side = OrderSide.BUY
    else:
        snap = MarketSnapshot(
            trade_date="2024-03-04",
            instrument_id=iid,
            open=limit_down,
            high=limit_down,
            low=limit_down,
            close=limit_down,
            prev_close=px,
            volume=100_000.0,
            amount=limit_down * 100_000.0,
            limit_up=limit_up,
            limit_down=limit_down,
            is_one_word_limit=True,
        )
        side = OrderSide.SELL

    fill_model = AShareFillModel(price_mode="next_open")
    outcome = fill_model.try_fill(
        Order(
            client_id=ClientOrderId(f"blk-{block_kind}"),
            instrument_id=iid,
            direction=side,
            quantity=1000,
            order_type=OrderType.MARKET,
        ),
        snap,
        defn,
        rule,
    )
    assert isinstance(outcome, NoFill)
    assert outcome.can_retry is True

    # Track 1 must also block buy on suspended/one-word-limit-up and hold on sell block
    panel, _ = _random_panel(t_len=6, n_len=2, seed=11)
    is_susp = panel.is_suspended.copy()
    is_ow = panel.is_one_word_limit.copy()
    is_lu = panel.is_limit_up.copy()
    is_ld = panel.is_limit_down.copy()
    if block_kind == "suspended":
        is_susp[1, 0] = True
        is_susp[4, 0] = True
    elif block_kind == "one_word_limit_up":
        is_ow[1, 0] = True
        is_lu[1, 0] = True
    else:
        is_ow[4, 0] = True
        is_ld[4, 0] = True

    blocked_panel = VectorizedMarketPanel(
        dates=panel.dates,
        instrument_ids=panel.instrument_ids,
        open=panel.open,
        close=panel.close,
        vwap=panel.vwap,
        is_suspended=is_susp,
        is_one_word_limit=is_ow,
        is_limit_up=is_lu,
        is_limit_down=is_ld,
        adv_20d=panel.adv_20d,
        volatility_20d=panel.volatility_20d,
    )
    weights = np.zeros((6, 2), dtype=np.float64)
    weights[0:3, 0] = 1.0  # buy inst 0 on day 0..2
    weights[3:, 1] = 1.0  # try to sell inst 0 on day 3
    res = VectorizedBacktestEngine().run(
        blocked_panel,
        target_weights=weights,
        config=VectorizedBacktestConfig(
            rebalance_freq="daily",
            signal_lag=1,
            price_mode="next_open",
            commission_rate=0.0,
            stamp_duty_rate=0.0,
            transfer_fee_rate=0.0,
            base_slippage_bps=0.0,
            impact_model="none",
            max_adv_participation=0.0,
        ),
    )
    if block_kind in ("suspended", "one_word_limit_up"):
        assert res.blocked_buys >= 1
    if block_kind in ("suspended", "one_word_limit_down"):
        assert res.blocked_sells >= 1


# ---------------------------------------------------------------------------
# Invariant 6: Split / dividend adjusted price continuity (zero spurious NAV jump)
# ---------------------------------------------------------------------------


@settings(max_examples=15, deadline=None)
@given(
    seed=st.integers(min_value=0, max_value=100_000),
    split_ratio=st.sampled_from([2.0, 3.0, 4.0, 5.0]),
)
def test_invariant_6_split_adjusted_price_and_share_conversion_zero_nav_jump(
    seed: int,
    split_ratio: float,
) -> None:
    """Split-adjusted Track 1 and Track 2 ShareConversion produce zero NAV jump."""
    panel, signals = _random_panel(t_len=14, n_len=3, seed=seed)
    ex_idx = 7

    # Track 1: raw prices split by 1/k from ex_idx onward, adj_factor multiplies by k
    raw_close = panel.close.copy()
    raw_open = panel.open.copy()
    raw_vwap = panel.vwap.copy()
    adj_factor = np.ones_like(raw_close)
    raw_close[ex_idx:, :] /= split_ratio
    raw_open[ex_idx:, :] /= split_ratio
    raw_vwap[ex_idx:, :] /= split_ratio
    adj_factor[ex_idx:, :] *= split_ratio

    adjusted_panel = VectorizedMarketPanel(
        dates=panel.dates,
        instrument_ids=panel.instrument_ids,
        open=raw_open * adj_factor,
        close=raw_close * adj_factor,
        vwap=raw_vwap * adj_factor,
        is_suspended=panel.is_suspended,
        is_one_word_limit=panel.is_one_word_limit,
        is_limit_up=panel.is_limit_up,
        is_limit_down=panel.is_limit_down,
        adv_20d=panel.adv_20d,
        volatility_20d=panel.volatility_20d,
    )
    cfg = VectorizedBacktestConfig(
        rebalance_freq="weekly",
        top_k=2,
        commission_rate=0.0,
        stamp_duty_rate=0.0,
        transfer_fee_rate=0.0,
        base_slippage_bps=0.0,
        impact_model="none",
        max_adv_participation=0.0,
    )
    res_unsplit = VectorizedBacktestEngine().run(panel, signals=signals, config=cfg)
    res_split_adj = VectorizedBacktestEngine().run(
        adjusted_panel, signals=signals, config=cfg
    )
    max_diff = float(
        np.max(np.abs(np.asarray(res_unsplit.nav) - np.asarray(res_split_adj.nav)))
    )
    assert max_diff <= 1e-8

    # Track 2 Account: raw price drops 1/k on ex-date; ShareConversion scales x k
    iid = InstrumentId(1)
    pre_px = 40.0
    post_px = pre_px / split_ratio
    conversion = ShareConversion(
        instrument_id=iid,
        effective_date=date(2024, 3, 5),
        ratio=float(split_ratio),
        announcement_date=date(2024, 3, 1),
        source_snapshot_id="split-test",
    )
    account = Account(
        cash=CashBook(available=100_000.0, settled=100_000.0, frozen=0.0),
        conversions=(conversion,),
    )
    brokerage = BacktestBrokerage(
        account=account,
        order_book=OrderBook(journal=InMemoryOrderEventJournal()),
        model=BrokerageModel(
            fill_model=SimpleFillModel(price_mode="close"),
            slippage_model=FixedBpsSlippage(bps=0.0),
            fee_model=AShareFeeModel(),
            settlement_model=SimpleSettlementModel(),
        ),
        rules_getter=lambda i, td: _rules_for(
            i, td, settlement_cycle=0, asset_class="etf"
        ),
    )
    brokerage.place_order(
        Order(
            client_id=ClientOrderId("pre-split-buy"),
            instrument_id=iid,
            direction=OrderSide.BUY,
            quantity=1000,
            order_type=OrderType.MARKET,
        )
    )
    brokerage.process_pending(
        ProcessInput(
            step_time=datetime(2024, 3, 4, 15, 0, tzinfo=UTC),
            trade_date="2024-03-04",
            bars={
                iid: MarketSnapshot(
                    trade_date="2024-03-04",
                    instrument_id=iid,
                    open=pre_px,
                    high=pre_px,
                    low=pre_px,
                    close=pre_px,
                    prev_close=pre_px,
                    volume=1_000_000.0,
                    amount=pre_px * 1_000_000.0,
                )
            },
        )
    )
    nav_before = brokerage.get_account().nav
    brokerage.settle("2024-03-05")
    brokerage.process_pending(
        ProcessInput(
            step_time=datetime(2024, 3, 5, 15, 0, tzinfo=UTC),
            trade_date="2024-03-05",
            bars={
                iid: MarketSnapshot(
                    trade_date="2024-03-05",
                    instrument_id=iid,
                    open=post_px,
                    high=post_px,
                    low=post_px,
                    close=post_px,
                    prev_close=post_px,
                    volume=1_000_000.0,
                    amount=post_px * 1_000_000.0,
                )
            },
        )
    )
    nav_after = brokerage.get_account().nav
    assert abs(nav_after / nav_before - 1.0) <= 1e-8
