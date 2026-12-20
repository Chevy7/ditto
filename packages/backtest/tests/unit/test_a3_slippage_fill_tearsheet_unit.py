"""Unit tests for Batch 2A A3: slippage, A-share fill, stats fixes, tearsheet."""

from __future__ import annotations

import math
from datetime import datetime
from types import MappingProxyType

import numpy as np
import pytest
from ditto_backtest._constants import TRADING_DAYS_PER_YEAR
from ditto_backtest.audit import ExecutionAuditCollector
from ditto_backtest.report_renderer import BacktestReportRenderer
from ditto_backtest.simulation.fill import AShareFillModel
from ditto_backtest.simulation.slippage import (
    FixedBpsSlippage,
    SquareRootImpactSlippage,
    VolumeShareSlippage,
    resolve_execution_price,
)
from ditto_backtest.statistics import (
    build_report,
    compute_aggregated_trade_statistics,
    compute_alpha_statistics,
)
from ditto_backtest.statistics.returns import arithmetic_sharpe_ratio
from ditto_backtest.tearsheet_analytics import (
    DEFAULT_CAPACITY_LEVELS,
    build_tearsheet_analytics,
    compute_capacity_curve,
    compute_monthly_return_matrix,
    compute_regime_performance,
    compute_rolling_metrics,
    compute_top_drawdowns,
)
from ditto_backtest.vectorized.models import (
    VectorizedBacktestConfig,
    VectorizedMarketPanel,
)
from ditto_execution.fills import Filled, NoFill
from ditto_execution.orders.ids import ClientOrderId
from ditto_execution.orders.model import Order
from ditto_execution.trade_builder import TradeRecord
from ditto_kernel.identity import InstrumentId
from ditto_kernel.order import OrderSide, OrderType
from ditto_kernel.trading import (
    InstrumentDefinition,
    MarketSnapshot,
    TradingRuleSet,
)
from ditto_portfolio.accounting import AccountView, CashBook, FillEvent


def _make_definition(
    *,
    iid: int = 1,
    board: str = "main",
    lot_size: int = 100,
) -> InstrumentDefinition:
    return InstrumentDefinition(
        instrument_id=InstrumentId(iid),
        asset_class="stock",
        exchange="XSHG",
        currency="CNY",
        tick_size=0.01,
        lot_size=lot_size,
        multiplier=1.0,
        board_segment=board,
        lifecycle_state="normal",
    )


def _make_rule(
    *,
    iid: int = 1,
    min_order_quantity: int = 1,
) -> TradingRuleSet:
    return TradingRuleSet(
        instrument_id=InstrumentId(iid),
        as_of_date="2025-01-01",
        settlement_cycle=1,
        fund_settlement_cycle=0,
        price_limit_pct=0.10,
        order_types_supported=("market", "limit", "market_on_close"),
        call_auction_sessions=("09:15-09:25", "14:57-15:00"),
        min_order_quantity=min_order_quantity,
    )


def _make_order(
    *,
    iid: int = 1,
    side: OrderSide = OrderSide.BUY,
    qty: int = 1000,
    order_type: OrderType = OrderType.MARKET,
    price: float | None = None,
) -> Order:
    return Order(
        client_id=ClientOrderId("ord-a3-1"),
        instrument_id=InstrumentId(iid),
        order_type=order_type,
        direction=side,
        quantity=qty,
        price=price,
    )


def _make_snapshot(
    *,
    open_p: float = 10.0,
    high: float = 10.5,
    low: float = 9.8,
    close: float = 10.2,
    volume: float = 1_000_000.0,
    amount: float = 10_150_000.0,
    limit_up: float | None = 11.0,
    limit_down: float | None = 9.0,
    vwap: float | None = None,
    volatility_20d: float | None = 0.02,
    adv_20d: float | None = 10_000_000.0,
    is_one_word_limit: bool = False,
    is_suspended: bool = False,
) -> MarketSnapshot:
    return MarketSnapshot(
        instrument_id=InstrumentId(1),
        trade_date="2025-02-10",
        open=open_p,
        high=high,
        low=low,
        close=close,
        volume=volume,
        amount=amount,
        prev_close=10.0,
        limit_up=limit_up,
        limit_down=limit_down,
        is_suspended=is_suspended,
        avg_volume_20d=volume,
        vwap=vwap,
        volatility_20d=volatility_20d,
        adv_20d=adv_20d,
        is_one_word_limit=is_one_word_limit,
    )


class TestSlippageAndExecutionPrice:
    def test_resolve_execution_price_modes(self) -> None:
        snap = _make_snapshot(
            open_p=10.1,
            high=10.5,
            low=9.9,
            close=10.4,
            volume=100_000.0,
            amount=1_025_000.0,
            vwap=10.22,
        )
        assert resolve_execution_price(snap, "close") == pytest.approx(10.4)
        assert resolve_execution_price(snap, "next_open") == pytest.approx(10.1)
        assert resolve_execution_price(snap, "next_vwap") == pytest.approx(10.22)

        # Fallback to amount / volume when explicit vwap is absent
        snap_no_vwap = _make_snapshot(
            open_p=10.1,
            high=10.5,
            low=9.9,
            close=10.4,
            volume=100_000.0,
            amount=1_025_000.0,
            vwap=None,
        )
        assert resolve_execution_price(snap_no_vwap, "next_vwap") == pytest.approx(
            10.25
        )

    def test_square_root_impact_formula_and_monotonicity(self) -> None:
        snap = _make_snapshot(
            open_p=10.0,
            close=10.0,
            volatility_20d=0.025,
            adv_20d=10_000_000.0,
        )
        defn = _make_definition()
        model = SquareRootImpactSlippage(
            base_bps=2.0,
            impact_y=0.25,
            price_mode="next_open",
        )
        buy_small = _make_order(side=OrderSide.BUY, qty=10_000)  # 100k order = 1% ADV
        buy_large = _make_order(side=OrderSide.BUY, qty=40_000)  # 400k order = 4% ADV
        sell_small = _make_order(side=OrderSide.SELL, qty=10_000)

        slip_small = model.estimate(buy_small, snap, defn)
        slip_large = model.estimate(buy_large, snap, defn)
        slip_sell = model.estimate(sell_small, snap, defn)

        # Hand calculation: base=2 bps + 0.25 * 250 bps * sqrt(0.01) = 8.25 bps
        expected_small = 10.0 * (2.0 + 0.25 * 250.0 * math.sqrt(0.01)) / 10_000.0
        assert slip_small == pytest.approx(expected_small, rel=1e-12)
        assert slip_large > slip_small > 0.0
        assert slip_sell == pytest.approx(-slip_small, rel=1e-12)

    def test_fixed_and_volume_share_respect_price_mode(self) -> None:
        snap = _make_snapshot(open_p=20.0, close=10.0, adv_20d=1_000_000.0)
        defn = _make_definition()
        order = _make_order(side=OrderSide.BUY, qty=1_000)
        fixed = FixedBpsSlippage(bps=5.0, price_mode="next_open")
        assert fixed.estimate(order, snap, defn) == pytest.approx(20.0 * 5.0 / 10_000.0)

        vol_model = VolumeShareSlippage(
            base_bps=2.0,
            impact_factor=10.0,
            price_mode="next_open",
        )
        # trade_amount = 20_000, adv = 1_000_000 -> share = 0.02 -> bps = 2.2
        assert vol_model.estimate(order, snap, defn) == pytest.approx(
            20.0 * 2.2 / 10_000.0
        )


class TestAShareFillModelA3:
    def test_next_open_and_next_vwap_fill_prices(self) -> None:
        snap = _make_snapshot(open_p=10.15, close=10.40, vwap=10.28)
        defn = _make_definition()
        rule = _make_rule()
        order = _make_order(qty=500)

        open_model = AShareFillModel(price_mode="next_open")
        vwap_model = AShareFillModel(price_mode="next_vwap")

        open_res = open_model.try_fill(order, snap, defn, rule)
        vwap_res = vwap_model.try_fill(order, snap, defn, rule)

        assert isinstance(open_res, Filled)
        assert open_res.fill_event.fill_price == pytest.approx(10.15)
        assert isinstance(vwap_res, Filled)
        assert vwap_res.fill_event.fill_price == pytest.approx(10.28)

    def test_one_word_limit_blocks_buy_and_sell_distinctly(self) -> None:
        defn = _make_definition()
        rule = _make_rule()
        model = AShareFillModel(price_mode="next_open")

        up_snap = _make_snapshot(
            open_p=11.0,
            high=11.0,
            low=11.0,
            close=11.0,
            limit_up=11.0,
            limit_down=9.0,
            is_one_word_limit=True,
        )
        up_buy = model.try_fill(_make_order(side=OrderSide.BUY), up_snap, defn, rule)
        up_sell = model.try_fill(_make_order(side=OrderSide.SELL), up_snap, defn, rule)
        assert isinstance(up_buy, NoFill)
        assert up_buy.reason == "one_word_limit_up_no_buy"
        assert isinstance(up_sell, Filled)

        down_snap = _make_snapshot(
            open_p=9.0,
            high=9.0,
            low=9.0,
            close=9.0,
            limit_up=11.0,
            limit_down=9.0,
            is_one_word_limit=True,
        )
        down_sell = model.try_fill(
            _make_order(side=OrderSide.SELL), down_snap, defn, rule
        )
        down_buy = model.try_fill(
            _make_order(side=OrderSide.BUY), down_snap, defn, rule
        )
        assert isinstance(down_sell, NoFill)
        assert down_sell.reason == "one_word_limit_down_no_sell"
        assert isinstance(down_buy, Filled)

    def test_adv_participation_cap_and_board_lot_rounding(self) -> None:
        # ADV = 100,000; max 5% = 5,000 yuan; price = 10.0 -> 500 shares max (5 lots)
        snap = _make_snapshot(open_p=10.0, close=10.0, adv_20d=100_000.0)
        model = AShareFillModel(price_mode="next_open", max_adv_participation=0.05)

        main_res = model.try_fill(
            _make_order(side=OrderSide.BUY, qty=2_000),
            snap,
            _make_definition(board="main", lot_size=100),
            _make_rule(),
        )
        assert isinstance(main_res, Filled)
        assert main_res.fill_event.filled_quantity == 500

        # Tiny ADV on STAR board: 5% of 20k = 1k / 10 = 100 shares < 200 min lot
        tiny_snap = _make_snapshot(open_p=10.0, close=10.0, adv_20d=20_000.0)
        star_res = model.try_fill(
            _make_order(side=OrderSide.BUY, qty=500),
            tiny_snap,
            _make_definition(board="star", lot_size=1),
            _make_rule(min_order_quantity=200),
        )
        assert isinstance(star_res, NoFill)
        assert star_res.reason == "adv_participation_cap"


class TestStatisticsFiveFixes:
    def test_trading_days_244_and_arithmetic_sharpe(self) -> None:
        assert TRADING_DAYS_PER_YEAR == 244
        rets = [0.01, -0.005, 0.015, 0.002, -0.004]
        mean_r = sum(rets) / len(rets)
        std_r = math.sqrt(sum((r - mean_r) ** 2 for r in rets) / (len(rets) - 1))
        expected = math.sqrt(244) * mean_r / std_r
        assert arithmetic_sharpe_ratio(rets) == pytest.approx(expected, rel=1e-12)

    def test_win_rate_and_pf_use_net_pnl_not_gross_pnl(self) -> None:
        collector = ExecutionAuditCollector()
        # Trade 1: gross +3, fees 10 -> net -7 (LOSS!)
        collector.record_closed_trade(
            TradeRecord(
                trade_id="t1",
                instrument_id=InstrumentId(1),
                direction=OrderSide.BUY,
                entry_date="2025-01-02",
                exit_date="2025-01-03",
                entry_price=10.0,
                exit_price=10.03,
                quantity=100,
                gross_pnl=3.0,
                fees=10.0,
                net_pnl=-7.0,
                holding_days=1,
                return_pct=-0.7,
                entry_order_ids=("o1",),
                exit_order_ids=("o2",),
            )
        )
        # Trade 2: gross +50, fees 10 -> net +40 (WIN!)
        collector.record_closed_trade(
            TradeRecord(
                trade_id="t2",
                instrument_id=InstrumentId(1),
                direction=OrderSide.BUY,
                entry_date="2025-01-06",
                exit_date="2025-01-08",
                entry_price=10.0,
                exit_price=10.50,
                quantity=100,
                gross_pnl=50.0,
                fees=10.0,
                net_pnl=40.0,
                holding_days=2,
                return_pct=4.0,
                entry_order_ids=("o3",),
                exit_order_ids=("o4",),
            )
        )
        stats = compute_aggregated_trade_statistics(collector)
        assert stats.win_trades == 1
        assert stats.loss_trades == 1
        assert stats.win_rate == pytest.approx(50.0)
        assert stats.profit_factor == pytest.approx(40.0 / 7.0)
        assert stats.best_trade == pytest.approx(40.0)
        assert stats.worst_trade == pytest.approx(-7.0)

    def test_cost_drag_includes_slippage_and_turnover_renders_as_x(self) -> None:
        collector = ExecutionAuditCollector()
        for dt, nav in (("2025-01-02", 100_000.0), ("2025-01-03", 100_500.0)):
            collector.record_account_view(
                dt,
                AccountView(
                    positions=MappingProxyType({}),
                    cash=CashBook(available=nav, settled=nav, frozen=0.0),
                    total_value=nav,
                    nav=nav,
                    exposure=0.0,
                ),
            )
        collector.record_fill(
            FillEvent(
                fill_id="f-1",
                order_id="o-1",
                instrument_id=InstrumentId(1),
                direction=OrderSide.BUY,
                filled_quantity=2_000,
                fill_price=10.0,
                fee=15.0,
                slippage=0.02,  # 0.02 * 2000 = 40.0
                event_time=datetime(2025, 1, 2, 15, 0),
                cumulative_quantity=2_000,
                leaves_quantity=0,
            )
        )
        alpha = compute_alpha_statistics(collector)
        assert alpha.total_fees == pytest.approx(15.0)
        assert alpha.total_slippage == pytest.approx(40.0)
        assert alpha.cost_drag == pytest.approx((15.0 + 40.0) / 100_000.0 * 100.0)

        report = build_report(collector, run_id="r-fmt")
        text = BacktestReportRenderer().render(report)
        assert f"{alpha.total_turnover:.2f}x" in text
        assert f"{alpha.total_turnover:.2f}%" not in text


class TestTearsheetAnalytics:
    def test_drawdowns_monthly_rolling_and_regime(self) -> None:
        # 140 synthetic trading days spanning 7 months (bull, bear, sideways)
        rng = np.random.default_rng(7)
        dates: list[str] = []
        month_starts = [
            (2024, 1),
            (2024, 2),
            (2024, 3),
            (2024, 4),
            (2024, 5),
            (2024, 6),
            (2024, 7),
        ]
        for year, month in month_starts:
            for day in range(1, 21):
                dates.append(f"{year:04d}-{month:02d}-{day:02d}")

        bench_rets = np.concatenate(
            [
                np.full(40, 0.005),  # bull
                np.full(40, -0.006),  # bear
                rng.normal(0.0, 0.002, 60),  # sideways
            ]
        )
        strat_rets = bench_rets * 0.8 + rng.normal(0.0005, 0.003, len(bench_rets))
        bench_nav = 100.0 * np.cumprod(1.0 + bench_rets)
        strat_nav = 100_000.0 * np.cumprod(1.0 + strat_rets)
        nav_series = tuple(zip(dates, strat_nav.tolist(), strict=True))
        bench_series = tuple(zip(dates, bench_nav.tolist(), strict=True))

        top_dd = compute_top_drawdowns(nav_series, top_n=5)
        assert len(top_dd) >= 1
        assert top_dd[0].depth_pct < 0.0
        for idx in range(1, len(top_dd)):
            assert top_dd[idx - 1].depth_pct <= top_dd[idx].depth_pct

        monthly = compute_monthly_return_matrix(nav_series)
        assert len(monthly) == 1
        assert monthly[0].year == 2024
        assert sum(1 for v in monthly[0].months.values() if v is not None) == 7

        rolling = compute_rolling_metrics(nav_series, bench_series)
        assert len(rolling) == len(nav_series) - 1
        assert rolling[0].rolling_sharpe_60d is None
        assert rolling[65].rolling_sharpe_60d is not None
        assert rolling[65].rolling_beta_60d is not None
        assert rolling[125].rolling_sharpe_120d is not None

        regimes = compute_regime_performance(nav_series, benchmark_series=bench_series)
        regime_names = {row.regime for row in regimes}
        assert {"bull", "bear", "sideways"}.issubset(regime_names)
        assert sum(row.days for row in regimes) == len(nav_series) - 1

        bundle = build_tearsheet_analytics(nav_series, benchmark_series=bench_series)
        assert bundle.top_drawdowns == top_dd
        assert bundle.monthly_returns == monthly
        assert len(bundle.rolling_metrics) == len(rolling)
        assert bundle.regime_performance == regimes

    def test_capacity_curve_degrades_monotonically_with_capital(self) -> None:
        n_days, n_inst = 30, 3
        dates = tuple(f"2025-01-{day + 1:02d}" for day in range(n_days))
        close = np.tile(np.linspace(10.0, 12.0, n_days)[:, None], (1, n_inst))
        open_p = close * 0.998
        vwap = close * 0.999
        adv = np.full((n_days, n_inst), 500_000_000.0, dtype=np.float64)
        vol = np.full((n_days, n_inst), 0.025, dtype=np.float64)
        zeros_b = np.zeros((n_days, n_inst), dtype=np.bool_)
        panel = VectorizedMarketPanel(
            dates=dates,
            instrument_ids=(1, 2, 3),
            open=open_p,
            close=close,
            vwap=vwap,
            adv_20d=adv,
            volatility_20d=vol,
            is_suspended=zeros_b,
            is_one_word_limit=zeros_b,
            is_limit_up=zeros_b,
            is_limit_down=zeros_b,
        )
        # Rotate weights every day so impact scales visibly with capital
        weights = np.zeros((n_days, n_inst), dtype=np.float64)
        for t in range(n_days):
            weights[t, t % n_inst] = 1.0
        cfg = VectorizedBacktestConfig(
            rebalance_freq="daily",
            price_mode="next_open",
            impact_y=0.35,
            base_slippage_bps=2.0,
            max_adv_participation=0.05,
        )
        curve = compute_capacity_curve(panel, target_weights=weights, base_config=cfg)
        assert tuple(p.capital_cny for p in curve) == DEFAULT_CAPACITY_LEVELS
        assert curve[0].annual_return_pct >= curve[1].annual_return_pct
        assert curve[1].annual_return_pct >= curve[2].annual_return_pct
        assert curve[2].cost_drag_pct >= curve[0].cost_drag_pct

    def test_adv_cap_partial_sell_respects_main_and_star_board_lots(self) -> None:
        """Regression #10: partial sell below lot returns NoFill, odd-lot fills."""
        fill_model = AShareFillModel(max_adv_participation=0.05)
        snap = _make_snapshot(close=10.0, volume=100_000.0, adv_20d=10_000.0)
        # raw_cap = int(10_000 * 0.05 / 10) = 50 shares
        main_def = _make_definition(iid=1, board="main", lot_size=100)
        star_def = _make_definition(iid=2, board="star", lot_size=1)
        for defn in (main_def, star_def):
            rule = _make_rule(iid=int(defn.instrument_id))
            partial_sell = Order(
                client_id=ClientOrderId(f"s-partial-{defn.board_segment}"),
                instrument_id=defn.instrument_id,
                order_type=OrderType.MARKET,
                direction=OrderSide.SELL,
                quantity=500,
            )
            outcome = fill_model.try_fill(partial_sell, snap, defn, rule)
            assert isinstance(outcome, NoFill)
            assert outcome.reason == "adv_participation_cap"
            assert outcome.can_retry is True

            full_odd_sell = Order(
                client_id=ClientOrderId(f"s-odd-{defn.board_segment}"),
                instrument_id=defn.instrument_id,
                order_type=OrderType.MARKET,
                direction=OrderSide.SELL,
                quantity=50,
            )
            odd_outcome = fill_model.try_fill(full_odd_sell, snap, defn, rule)
            assert isinstance(odd_outcome, Filled)
            assert odd_outcome.fill_event.filled_quantity == 50

    def test_brokerage_scales_sqrt_slippage_to_actual_adv_capped_quantity(self) -> None:
        """Regression #18: slippage is re-estimated at filled_quantity after ADV cap."""
        from ditto_backtest.brokerage import BacktestBrokerage
        from ditto_backtest.simulation import BrokerageModel
        from ditto_execution.brokerage import ProcessInput
        from ditto_execution.orders.book import OrderBook
        from ditto_execution.orders.journal import InMemoryOrderEventJournal
        from ditto_kernel.trading import FeeSchedule
        from ditto_portfolio.accounting.account import Account

        slippage_model = SquareRootImpactSlippage(
            base_bps=2.0, impact_y=0.25, price_mode="close"
        )
        fill_model = AShareFillModel(max_adv_participation=0.05)
        defn = _make_definition(iid=1, board="main", lot_size=100)
        rule = _make_rule(iid=1)
        fee_sched = FeeSchedule(
            instrument_id=InstrumentId(1),
            as_of_date="2025-01-01",
            commission_rate=0.0003,
            min_commission=5.0,
            stamp_duty_rate=0.0005,
            transfer_fee_rate=0.00001,
        )
        rules = (defn, rule, fee_sched)
        brokerage = BacktestBrokerage(
            account=Account(
                cash=CashBook(available=10_000_000.0, settled=10_000_000.0, frozen=0.0)
            ),
            order_book=OrderBook(journal=InMemoryOrderEventJournal()),
            model=BrokerageModel(
                fill_model=fill_model,
                slippage_model=slippage_model,
            ),
            rules_getter=lambda _iid, _dt: rules,
        )
        snap = _make_snapshot(
            close=10.0,
            volume=10_000_000.0,
            adv_20d=1_000_000.0,
            volatility_20d=0.02,
            limit_up=11.0,
            limit_down=9.0,
        )
        order = Order(
            client_id=ClientOrderId("buy-big"),
            instrument_id=InstrumentId(1),
            order_type=OrderType.MARKET,
            direction=OrderSide.BUY,
            quantity=100_000,
        )
        brokerage.place_order(order)
        fills = brokerage.process_pending(
            ProcessInput(
                step_time=datetime(2025, 1, 2, 15, 0),
                trade_date="2025-01-02",
                bars={InstrumentId(1): snap},
            )
        )
        assert len(fills) == 1
        assert fills[0].filled_quantity == 5_000
        expected_slip = slippage_model.estimate(order.with_quantity(5_000), snap, defn)
        uncapped_slip = slippage_model.estimate(order, snap, defn)
        assert abs(fills[0].slippage - expected_slip) < 0.01
        assert abs(fills[0].slippage) < abs(uncapped_slip) * 0.5

    def test_tearsheet_monthly_includes_day0_loss_and_regime_lags_without_benchmark(
        self,
    ) -> None:
        """Regression #24: monthly captures Day 0 PnL; fallback regime lags 1d."""
        rows = compute_monthly_return_matrix(
            [("2025-01-02", 95.0), ("2025-01-31", 95.0)],
            initial_cash=100.0,
        )
        assert len(rows) == 1
        assert rows[0].months[1] == pytest.approx(-5.0, abs=1e-9)
        assert rows[0].ytd_pct == pytest.approx(-5.0, abs=1e-9)

        # Alternating +10% / -10% sequence: without 1d lag, every +10% day self-labels
        # as "bull" (positive Sharpe) and every -10% day self-labels as "bear".
        # With strict 1d lag, prior +10% labels the NEXT (-10%) day as "bull"!
        nav = 100.0
        series = [("2025-01-01", nav)]
        for i in range(1, 31):
            r = 0.06 if i % 2 == 1 else -0.06
            nav *= 1.0 + r
            series.append((f"2025-01-{i + 1:02d}", nav))
        regimes = compute_regime_performance(series)
        by_reg = {row.regime: row for row in regimes}
        assert "bull" in by_reg
        # Day i=+6% sets trailing cum >= +5% -> labels day i+1 (-6%) as "bull"
        assert by_reg["bull"].annual_return_pct < 0.0
