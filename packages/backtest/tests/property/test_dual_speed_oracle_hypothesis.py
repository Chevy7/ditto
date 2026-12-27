"""Hypothesis Oracle: Track 1 vs Track 2 zero-friction parity (<= 1e-8)."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date, datetime, timedelta
from typing import Literal

import numpy as np
from ditto_backtest.audit import ExecutionAuditCollector
from ditto_backtest.brokerage import BacktestBrokerage
from ditto_backtest.data_feed import Slice
from ditto_backtest.engine import EngineConfig, EngineLoop, EngineMode, EngineOptions
from ditto_backtest.simulation import (
    BrokerageModel,
    FixedBpsSlippage,
    SimpleFillModel,
    SimpleSettlementModel,
)
from ditto_backtest.simulation.slippage import (
    ExecutionPriceMode,
    resolve_execution_price,
)
from ditto_backtest.vectorized.engine import (
    VectorizedBacktestEngine,
    signals_to_target_weights,
)
from ditto_backtest.vectorized.models import (
    PriceMode,
    RebalanceFreq,
    VectorizedBacktestConfig,
    VectorizedMarketPanel,
)
from ditto_execution._planner_types import ExecutionPlan
from ditto_execution.orders.book import OrderBook
from ditto_execution.orders.ids import ClientOrderId
from ditto_execution.orders.journal import InMemoryOrderEventJournal
from ditto_execution.orders.model import Order
from ditto_execution.planner import PlanContext, SimpleExecutionPlanner
from ditto_execution.reality.fee import AShareFeeModel
from ditto_execution.targets import TargetPortfolioLike
from ditto_kernel.clock import SimulatedClock
from ditto_kernel.identity import InstrumentId
from ditto_kernel.order import OrderSide, OrderType
from ditto_kernel.synchronizer import TimeContext, TimeSlice
from ditto_kernel.trading import (
    FeeSchedule,
    InstrumentDefinition,
    InstrumentRules,
    MarketSnapshot,
    SizingReference,
    TradingRuleSet,
)
from ditto_portfolio.accounting import Account, AccountView, CashBook
from ditto_risk.pre_trade import CompositePreTradeCheck
from ditto_strategy.alpha.context import StrategyContext
from ditto_strategy.alpha.models import TargetPortfolio
from ditto_strategy.alpha.pipeline import StrategyInputBundle
from hypothesis import example, given, settings
from hypothesis import strategies as st

_EMPTY_PARAM_HASH = "4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945"
_SPEC_HASH = "a" * 64
_INITIAL_CASH = 1_000_000.0
_ZERO_TOL = 1e-12


def _zero_rules(
    iid: InstrumentId,
    trade_date: str,
    *,
    lot_size: int = 1,
) -> InstrumentRules:
    return (
        InstrumentDefinition(
            instrument_id=iid,
            asset_class="etf",
            exchange="XSHE",
            currency="CNY",
            tick_size=0.01,
            lot_size=lot_size,
            multiplier=1.0,
            board_segment="main",
            lifecycle_state="normal",
        ),
        TradingRuleSet(
            instrument_id=iid,
            as_of_date=trade_date,
            settlement_cycle=0,
            fund_settlement_cycle=0,
            price_limit_pct=None,
            order_types_supported=("market", "limit"),
            call_auction_sessions=(),
        ),
        FeeSchedule(
            instrument_id=iid,
            as_of_date=trade_date,
            commission_rate=0.0,
            min_commission=0.0,
            stamp_duty_rate=0.0,
            transfer_fee_rate=0.0,
        ),
    )


class _ZeroRuleProvider:
    def __init__(self, lot_size: int = 1) -> None:
        self._lot_size = lot_size

    def get_definition(self, instrument_id: InstrumentId) -> InstrumentDefinition:
        return _zero_rules(instrument_id, "2024-01-01", lot_size=self._lot_size)[0]

    def get_trading_rule(
        self,
        instrument_id: InstrumentId,
        as_of_date: str,
    ) -> TradingRuleSet:
        return _zero_rules(instrument_id, as_of_date, lot_size=self._lot_size)[1]

    def get_fee_schedule(
        self,
        instrument_id: InstrumentId,
        as_of_date: str,
    ) -> FeeSchedule:
        return _zero_rules(instrument_id, as_of_date, lot_size=self._lot_size)[2]

    def get_rules(
        self,
        as_of_date: str,
        instrument_ids: list[InstrumentId],
    ) -> dict[InstrumentId, InstrumentRules]:
        return {
            iid: _zero_rules(iid, as_of_date, lot_size=self._lot_size)
            for iid in instrument_ids
        }


class _InMemoryDataFeed:
    """Zero-I/O in-memory DataFeed exposing identical OHLCV snapshots to Track 2."""

    def __init__(
        self,
        dates: tuple[str, ...],
        slices: dict[str, dict[InstrumentId, MarketSnapshot]],
    ) -> None:
        self._dates = list(dates)
        self._slices = slices

    def trading_days(self) -> list[str]:
        return list(self._dates)

    def get_slice(self, trade_date: str) -> Slice:
        bars = self._slices[trade_date]
        dt = datetime.fromisoformat(f"{trade_date}T15:00:00+00:00")
        return Slice(
            trade_date=trade_date,
            step_time=dt,
            bars=bars,
            benchmark_close=None,
            source_snapshot_ids=dict.fromkeys(bars, "oracle"),
            eligible_ids=frozenset(bars),
        )


class _InMemorySynchronizer:
    """In-memory Synchronizer yielding daily TimeSlice objects for Track 2."""

    def __init__(
        self,
        dates: tuple[str, ...],
        slices: dict[str, dict[InstrumentId, MarketSnapshot]],
    ) -> None:
        self._dates = dates
        self._slices = slices
        first = datetime.fromisoformat(f"{dates[0]}T09:30:00+00:00")
        self._clock = SimulatedClock(initial=first)

    def clock(self) -> SimulatedClock:
        return self._clock

    def stream(self) -> Iterator[TimeSlice]:
        for dt_str in self._dates:
            bars = self._slices[dt_str]
            decision_dt = datetime.fromisoformat(f"{dt_str}T15:00:00+00:00")
            yield TimeSlice(
                time_context=TimeContext(
                    trade_date=dt_str,
                    decision_time=decision_dt,
                    knowledge_date=date.fromisoformat(dt_str),
                ),
                bars=bars,
                benchmark_close=None,
                source_snapshot_ids=dict.fromkeys(bars, "oracle"),
                eligible_ids=frozenset(bars),
            )


class _WeightMatrixPipeline:
    """Deterministic strategy pipeline returning precomputed target weights per day."""

    def __init__(
        self,
        weights_by_date: dict[str, dict[InstrumentId, float]],
    ) -> None:
        self._weights_by_date = weights_by_date

    def run(
        self,
        context: StrategyContext,
        bundle: StrategyInputBundle,
    ) -> TargetPortfolio:
        del context
        pos = self._weights_by_date.get(bundle.trade_date, {})
        return TargetPortfolio(
            trade_date=bundle.trade_date,
            strategy_id=bundle.strategy_id,
            run_id=bundle.run_id,
            positions=dict(pos),
        )


class _ExecPriceLotPlanner:
    """
    ExecutionPlanner sizing integer shares at execution price and rebalance-time equity.

    Aligns order sizing valuation base with Track 1 (``cash + sum(shares * exec_p)``)
    while executing 100% through Track 2's EngineLoop -> PreTradeStep -> ExecutionStep
    -> BacktestBrokerage -> SimpleFillModel -> Account -> AuditCollector stack.
    """

    def __init__(
        self,
        *,
        price_mode: ExecutionPriceMode,
        lot_size: int = 1,
    ) -> None:
        self._price_mode: ExecutionPriceMode = price_mode
        self._lot_size = lot_size
        self._seq = 0

    def plan(
        self,
        target: TargetPortfolioLike,
        account_view: AccountView,
        trade_date: str,
        context: PlanContext = PlanContext(),
    ) -> ExecutionPlan:
        bars = context.market_snapshots or {}
        exec_prices: dict[InstrumentId, float] = {
            iid: resolve_execution_price(bar, self._price_mode)
            for iid, bar in bars.items()
        }
        # This oracle generates cent prices, integer shares, equal weights and
        # zero costs. Use exact cents independently of the vectorized engine.
        equity_cents = round(
            100 * (account_view.cash.available + account_view.cash.frozen)
        )
        equity_cents += sum(
            pos.quantity * round(100 * exec_prices.get(iid, 0.0))
            for iid, pos in account_view.positions.items()
        )
        count = len(target.positions)

        all_iids = sorted(set(target.positions) | set(account_view.positions))
        sells: list[Order] = []
        buys: list[Order] = []
        for iid in all_iids:
            px = exec_prices.get(iid, 0.0)
            if px <= _ZERO_TOL:
                continue
            target_qty = 0
            if iid in target.positions:
                assert target.positions[iid] == 1.0 / count
                lot_cost_cents = round(100 * px) * self._lot_size
                target_qty = (equity_cents // (count * lot_cost_cents)) * self._lot_size
            pos = account_view.positions.get(iid)
            curr_qty = pos.quantity if pos is not None else 0
            diff = target_qty - curr_qty
            if diff < 0:
                self._seq += 1
                sells.append(
                    Order(
                        client_id=ClientOrderId(f"ord-{trade_date}-{self._seq}"),
                        instrument_id=iid,
                        direction=OrderSide.SELL,
                        quantity=-diff,
                        order_type=OrderType.MARKET,
                    )
                )
            elif diff > 0:
                self._seq += 1
                buys.append(
                    Order(
                        client_id=ClientOrderId(f"ord-{trade_date}-{self._seq}"),
                        instrument_id=iid,
                        direction=OrderSide.BUY,
                        quantity=diff,
                        order_type=OrderType.MARKET,
                    )
                )
        return ExecutionPlan(
            plan_id=f"plan-{trade_date}",
            trade_date=trade_date,
            orders=tuple(sells + buys),
            blocked_orders=(),
            estimated_turnover=0.0,
            estimated_cost=0.0,
        )


def _trading_weekdays(count: int, start: date = date(2024, 1, 2)) -> tuple[str, ...]:
    days: list[str] = []
    cur = start
    while len(days) < count:
        if cur.weekday() < 5:
            days.append(cur.isoformat())
        cur += timedelta(days=1)
    return tuple(days)


def _build_panel_and_bars(
    *,
    t_len: int,
    n_len: int,
    seed: int,
    flat_intraday: bool = False,
) -> tuple[
    VectorizedMarketPanel,
    np.ndarray,
    dict[str, dict[InstrumentId, MarketSnapshot]],
]:
    rng = np.random.default_rng(seed)
    dates = _trading_weekdays(t_len)
    inst_ids = tuple(range(1, n_len + 1))

    rets = rng.uniform(-0.04, 0.04, size=(t_len, n_len))
    raw_close = rng.uniform(8.0, 60.0, size=(1, n_len)) * np.cumprod(1.0 + rets, axis=0)
    close = np.asarray(np.round(np.maximum(raw_close, 2.0), 2), dtype=np.float64)
    if flat_intraday:
        open_p = close.copy()
        vwap = close.copy()
    else:
        open_p = np.asarray(
            np.round(
                np.maximum(close * rng.uniform(0.97, 1.03, size=(t_len, n_len)), 2.0),
                2,
            ),
            dtype=np.float64,
        )
        vwap = np.asarray(
            np.round(
                np.maximum(
                    0.5
                    * (open_p + close)
                    * rng.uniform(0.99, 1.01, size=(t_len, n_len)),
                    2.0,
                ),
                2,
            ),
            dtype=np.float64,
        )
    high = np.maximum(np.maximum(open_p, close), vwap)
    low = np.minimum(np.minimum(open_p, close), vwap)

    false_b = np.zeros((t_len, n_len), dtype=np.bool_)
    adv = np.full((t_len, n_len), 1e9, dtype=np.float64)
    vol = np.full((t_len, n_len), 0.02, dtype=np.float64)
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
        adv_20d=adv,
        volatility_20d=vol,
    )
    # Distinct deterministic signals per (t, i) so Top-K selection has zero ties
    base_sig = rng.uniform(-10.0, 10.0, size=(t_len, n_len))
    tie_break = np.arange(n_len, dtype=np.float64)[None, :] * 1e-4
    signals = base_sig + tie_break

    bars_by_date: dict[str, dict[InstrumentId, MarketSnapshot]] = {}
    for t, dt_str in enumerate(dates):
        day_bars: dict[InstrumentId, MarketSnapshot] = {}
        for j, raw_id in enumerate(inst_ids):
            iid = InstrumentId(raw_id)
            prev_c = float(close[t - 1, j]) if t > 0 else float(close[t, j])
            day_bars[iid] = MarketSnapshot(
                trade_date=dt_str,
                instrument_id=iid,
                open=float(open_p[t, j]),
                high=float(high[t, j]),
                low=float(low[t, j]),
                close=float(close[t, j]),
                prev_close=prev_c,
                volume=10_000_000.0,
                amount=float(vwap[t, j]) * 10_000_000.0,
                vwap=float(vwap[t, j]),
                adv_20d=1e9,
                volatility_20d=0.02,
                is_one_word_limit=False,
                sizing_reference=SizingReference(
                    price=float(close[t, j]), known_on=dt_str
                ),
            )
        bars_by_date[dt_str] = day_bars
    return panel, signals, bars_by_date


def _run_track2(
    *,
    panel: VectorizedMarketPanel,
    weights_mat: np.ndarray,
    bars_by_date: dict[str, dict[InstrumentId, MarketSnapshot]],
    price_mode: PriceMode,
    rebalance_freq: RebalanceFreq,
    execution_delay: int,
    use_default_planner: bool = False,
) -> tuple[np.ndarray, np.ndarray]:
    weights_by_date: dict[str, dict[InstrumentId, float]] = {}
    for t, dt_str in enumerate(panel.dates):
        weights_by_date[dt_str] = {
            InstrumentId(iid): float(weights_mat[t, j])
            for j, iid in enumerate(panel.instrument_ids)
            if weights_mat[t, j] > 0.0
        }

    audit = ExecutionAuditCollector()
    account = Account(
        cash=CashBook(
            available=_INITIAL_CASH,
            settled=_INITIAL_CASH,
            frozen=0.0,
        )
    )
    zero_fee = AShareFeeModel()
    brokerage = BacktestBrokerage(
        account=account,
        order_book=OrderBook(journal=InMemoryOrderEventJournal()),
        model=BrokerageModel(
            fill_model=SimpleFillModel(price_mode=price_mode),
            slippage_model=FixedBpsSlippage(bps=0.0),
            fee_model=zero_fee,
            settlement_model=SimpleSettlementModel(),
        ),
        rules_getter=lambda iid, td: _zero_rules(iid, td, lot_size=1),
    )
    feed = _InMemoryDataFeed(panel.dates, bars_by_date)
    sync = _InMemorySynchronizer(panel.dates, bars_by_date)
    planner = (
        SimpleExecutionPlanner(default_lot_size=1)
        if use_default_planner
        else _ExecPriceLotPlanner(price_mode=price_mode, lot_size=1)
    )
    engine_version = "0.1.0" if use_default_planner else "0.3.0"
    cfg = EngineConfig(
        start_date=panel.dates[0],
        end_date=panel.dates[-1],
        initial_cash=_INITIAL_CASH,
        spec_hash=_SPEC_HASH,
        base_spec_hash=_SPEC_HASH,
        parameter_hash=_EMPTY_PARAM_HASH,
        effective_parameters=(),
        research_snapshot_id=None,
        research_snapshot_manifest_hash=None,
        mode=EngineMode.BACKTEST,
        rebalance_freq=rebalance_freq,
        execution_delay=execution_delay,
        strategy_id="oracle-strategy",
        strategy_run_id="oracle-run",
        engine_version=engine_version,
    )
    loop = EngineLoop(
        config=cfg,
        pipeline=_WeightMatrixPipeline(weights_by_date),
        planner=planner,
        brokerage=brokerage,
        pre_trade_check=CompositePreTradeCheck(()),
        data_feed=feed,
        synchronizer=sync,
        options=EngineOptions(
            fee_model=zero_fee,
            rule_provider=_ZeroRuleProvider(lot_size=1),
            audit_collector=audit,
            checkpoint_interval_days=0,
        ),
    )
    loop.run()

    nav_list = [view.nav for _, view in audit.snapshot_state().daily_snapshots]
    nav_arr = np.asarray(nav_list, dtype=np.float64)
    prev_nav = np.empty_like(nav_arr)
    prev_nav[0] = _INITIAL_CASH
    if nav_arr.size > 1:
        prev_nav[1:] = nav_arr[:-1]
    daily_rets = (nav_arr - prev_nav) / prev_nav
    return nav_arr, daily_rets


@settings(max_examples=24, deadline=None)
@example(
    t_len=11,
    n_len=4,
    seed=1116,
    price_mode="next_vwap",
    rebalance_freq="daily",
    top_k=4,
)
@example(
    t_len=11,
    n_len=4,
    seed=2263,
    price_mode="next_vwap",
    rebalance_freq="daily",
    top_k=4,
)
@example(
    t_len=11,
    n_len=4,
    seed=3366,
    price_mode="next_vwap",
    rebalance_freq="daily",
    top_k=4,
)
@example(
    t_len=11,
    n_len=4,
    seed=4,
    price_mode="next_vwap",
    rebalance_freq="daily",
    top_k=4,
)
@example(
    t_len=11,
    n_len=4,
    seed=967,
    price_mode="next_vwap",
    rebalance_freq="daily",
    top_k=4,
)
@given(
    t_len=st.integers(min_value=8, max_value=28),
    n_len=st.integers(min_value=2, max_value=5),
    seed=st.integers(min_value=0, max_value=100_000),
    price_mode=st.sampled_from(["close", "next_open", "next_vwap"]),
    rebalance_freq=st.sampled_from(["daily", "weekly", "monthly"]),
    top_k=st.integers(min_value=1, max_value=4),
)
def test_track1_track2_zero_friction_oracle_exact_parity(
    t_len: int,
    n_len: int,
    seed: int,
    price_mode: PriceMode,
    rebalance_freq: RebalanceFreq,
    top_k: int,
) -> None:
    """Track 1 and Track 2 agree to <= 1e-8 daily NAV & return under zero friction."""
    k = min(top_k, n_len)
    panel, signals, bars_by_date = _build_panel_and_bars(
        t_len=t_len, n_len=n_len, seed=seed
    )
    delay = 0 if price_mode == "close" else 1
    weights_mat = signals_to_target_weights(signals, top_k=k, weight_scheme="equal")

    res_t1 = VectorizedBacktestEngine().run(
        panel,
        signals=signals,
        config=VectorizedBacktestConfig(
            initial_cash=_INITIAL_CASH,
            rebalance_freq=rebalance_freq,
            price_mode=price_mode,
            top_k=k,
            commission_rate=0.0,
            stamp_duty_rate=0.0,
            transfer_fee_rate=0.0,
            is_etf=True,
            base_slippage_bps=0.0,
            impact_model="none",
            impact_y=0.0,
            max_adv_participation=0.0,
            enforce_t_plus_1=False,
            signal_lag=delay,
            lot_size=1,
        ),
    )
    nav_t2, ret_t2 = _run_track2(
        panel=panel,
        weights_mat=weights_mat,
        bars_by_date=bars_by_date,
        price_mode=price_mode,
        rebalance_freq=rebalance_freq,
        execution_delay=delay,
        use_default_planner=False,
    )

    nav_t1 = np.asarray(res_t1.nav, dtype=np.float64)
    ret_t1 = np.asarray(res_t1.daily_returns, dtype=np.float64)
    assert nav_t1.shape == nav_t2.shape
    max_nav_rel_err = float(np.max(np.abs(nav_t1 - nav_t2) / _INITIAL_CASH))
    max_ret_err = float(np.max(np.abs(ret_t1 - ret_t2)))
    assert max_nav_rel_err <= 1e-8, (
        f"NAV mismatch {max_nav_rel_err} > 1e-8 "
        f"(mode={price_mode}, freq={rebalance_freq})"
    )
    assert max_ret_err <= 1e-8, (
        f"Return mismatch {max_ret_err} > 1e-8 "
        f"(mode={price_mode}, freq={rebalance_freq})"
    )


@settings(max_examples=12, deadline=None)
@given(
    t_len=st.integers(min_value=6, max_value=15),
    n_len=st.integers(min_value=2, max_value=4),
    seed=st.integers(min_value=0, max_value=100_000),
    top_k=st.integers(min_value=1, max_value=3),
)
def test_track1_track2_unmodified_simple_planner_buy_and_hold_parity(
    t_len: int,
    n_len: int,
    seed: int,
    top_k: int,
) -> None:
    """Default Track 2 SimpleExecutionPlanner matches Track 1 to <= 1e-8 on buy-hold."""
    k = min(top_k, n_len)
    panel, signals, bars_by_date = _build_panel_and_bars(
        t_len=t_len, n_len=n_len, seed=seed, flat_intraday=True
    )
    # Single rebalance on day 0 (monthly over <=15 trading days inside Jan 2024)
    weights_mat = signals_to_target_weights(signals, top_k=k, weight_scheme="equal")
    freq: Literal["monthly"] = "monthly"

    res_t1 = VectorizedBacktestEngine().run(
        panel,
        signals=signals,
        config=VectorizedBacktestConfig(
            initial_cash=_INITIAL_CASH,
            rebalance_freq=freq,
            price_mode="close",
            top_k=k,
            commission_rate=0.0,
            stamp_duty_rate=0.0,
            transfer_fee_rate=0.0,
            is_etf=True,
            base_slippage_bps=0.0,
            impact_model="none",
            impact_y=0.0,
            max_adv_participation=0.0,
            enforce_t_plus_1=False,
            signal_lag=0,
            lot_size=1,
        ),
    )
    nav_t2, ret_t2 = _run_track2(
        panel=panel,
        weights_mat=weights_mat,
        bars_by_date=bars_by_date,
        price_mode="close",
        rebalance_freq=freq,
        execution_delay=0,
        use_default_planner=True,
    )
    nav_t1 = np.asarray(res_t1.nav, dtype=np.float64)
    ret_t1 = np.asarray(res_t1.daily_returns, dtype=np.float64)
    assert float(np.max(np.abs(nav_t1 - nav_t2) / _INITIAL_CASH)) <= 1e-8
    assert float(np.max(np.abs(ret_t1 - ret_t2))) <= 1e-8
