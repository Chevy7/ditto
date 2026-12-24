"""Regression tests for Stage A1B: fees, Paper causality, ETF T+1, adj_close."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import numpy as np
import polars as pl
import pytest
from ditto_application.processes.execution.eod_signal_overlays import (
    _compute_inverse_vol_weights,
    _compute_realized_portfolio_vol_annual,
    _compute_risk_parity_weights,
)
from ditto_application.processes.execution.eod_signal_overlays import (
    evaluate_regime_overlay as _evaluate_regime_overlay,
)
from ditto_application.processes.execution.fee_override import OverrideFeeModel
from ditto_backtest.vectorized.engine import (
    VectorizedBacktestEngine,
    build_panel_from_dataframe,
)
from ditto_backtest.vectorized.models import (
    VectorizedBacktestConfig,
    VectorizedMarketPanel,
)
from ditto_execution.orders.ids import ClientOrderId
from ditto_execution.orders.model import Order
from ditto_execution.paper.contracts import (
    FillAssumption,
    MarketSnapshotLineage,
    PaperOrder,
    PaperRealityContext,
    PaperRealityStatus,
)
from ditto_execution.paper.reality import ASharePaperReality
from ditto_execution.reality.fee import AShareFeeModel
from ditto_kernel.identity import InstrumentId
from ditto_kernel.order import OrderSide, OrderType
from ditto_kernel.trading import (
    FeeSchedule,
    InstrumentDefinition,
    MarketSnapshot,
    TradingRuleSet,
)
from ditto_strategy.specs.models import (
    AllocationRebalanceBlock,
    AlphaRankingBlock,
    ExecutionAssumptionsBlock,
    RegimeExitBlock,
    StrategySpec,
    UniverseMaskBlock,
)


@pytest.mark.unit
def test_override_fee_model_zeros_transfer_and_preserves_stamp() -> None:
    """Pre-2015 SSE transfer fee must not double-charge; None preserves history."""
    iid = InstrumentId(1)
    sched_2014 = FeeSchedule(
        instrument_id=iid,
        as_of_date="2014-06-01",
        commission_rate=0.0003,
        min_commission=5.0,
        stamp_duty_rate=0.001,
        transfer_fee_rate=0.0,
        transfer_fee_per_share=0.0006,
    )
    order = Order(
        client_id=ClientOrderId("ord-1"),
        instrument_id=iid,
        direction=OrderSide.SELL,
        quantity=10_000,
        order_type=OrderType.MARKET,
    )
    # Explicit transfer_fee_rate must clear legacy transfer_fee_per_share
    model_custom_tf = OverrideFeeModel(
        _inner=AShareFeeModel(),
        _commission_rate=0.0003,
        _min_commission=5.0,
        _stamp_duty_rate=None,
        _transfer_fee_rate=0.00001,
    )
    comm, stamp, transfer = model_custom_tf.components(
        10.0, 10_000, OrderSide.SELL, sched_2014
    )
    assert comm == pytest.approx(30.0)
    # Historical 0.10% stamp duty preserved when _stamp_duty_rate is None
    assert stamp == pytest.approx(100.0)
    # Only rate-based transfer fee (100_000 * 0.00001 = 1.0), NOT +6.0 per-share!
    assert transfer == pytest.approx(1.0)
    assert model_custom_tf.calculate(order, 10.0, 10_000, sched_2014) == pytest.approx(
        131.0
    )


@pytest.mark.unit
@pytest.mark.pit
def test_paper_next_open_does_not_peek_eod_close_limit_up() -> None:
    """next_open buy fills if open < limit_up even when EOD close hits limit_up."""
    now = datetime(2026, 6, 1, 1, 30, tzinfo=UTC)
    iid = InstrumentId(101)
    rules = (
        InstrumentDefinition(
            instrument_id=iid,
            asset_class="stock",
            exchange="SSE",
            currency="CNY",
            multiplier=1.0,
            tick_size=0.01,
            lot_size=100,
            lifecycle_state="active",
            board_segment="main",
        ),
        TradingRuleSet(
            instrument_id=iid,
            as_of_date="2026-06-01",
            settlement_cycle=1,
            fund_settlement_cycle=0,
            price_limit_pct=0.10,
            order_types_supported=("market", "limit"),
            call_auction_sessions=("OPEN", "CLOSE"),
        ),
        FeeSchedule(
            instrument_id=iid,
            as_of_date="2026-06-01",
            commission_rate=0.0003,
            min_commission=5.0,
            stamp_duty_rate=0.0005,
            transfer_fee_rate=0.00001,
        ),
    )
    snap_open_flat_close_limit = MarketSnapshot(
        instrument_id=iid,
        trade_date="2026-06-01",
        open=10.2,
        high=11.0,
        low=10.1,
        close=11.0,
        prev_close=10.0,
        volume=100_000,
        amount=1_050_000.0,
        is_suspended=False,
        limit_up=11.0,
        limit_down=9.0,
    )
    snap_open_limit_up = MarketSnapshot(
        instrument_id=iid,
        trade_date="2026-06-01",
        open=11.0,
        high=11.0,
        low=10.8,
        close=10.9,
        prev_close=10.0,
        volume=100_000,
        amount=1_090_000.0,
        is_suspended=False,
        limit_up=11.0,
        limit_down=9.0,
    )
    assumption = FillAssumption(
        assumption_id="open-1",
        version=1,
        reference_price_field="open",
        slippage_bps=0.0,
    )
    ctx = PaperRealityContext(
        decision_at=now,
        execution_at=now,
        settlement_date="2026-06-02",
        position_quantity=0,
        available_quantity=0,
        cash_available=100_000.0,
    )

    def _mk_order(oid: str) -> PaperOrder:
        return PaperOrder.create(
            account_id="p1",
            session_id="sess-1",
            idempotency_key=oid,
            order=Order(
                client_id=ClientOrderId(oid),
                instrument_id=iid,
                direction=OrderSide.BUY,
                quantity=100,
                order_type=OrderType.MARKET,
                trade_date="2026-06-01",
            ),
            submitted_at=now,
        ).submit()

    res_fill = ASharePaperReality().execute(
        paper_order=_mk_order("o1"),
        lineage=MarketSnapshotLineage(
            snapshot=snap_open_flat_close_limit,
            dataset_id="equity_daily",
            source="lake_v2",
            source_snapshot_id="s1",
            observed_at=now,
            publication_cutoff=now,
            snapshot_hash="h1",
            lineage_hash="l1",
        ),
        rules=rules,
        assumption=assumption,
        context=ctx,
    )
    assert res_fill.status is PaperRealityStatus.FILLED

    res_defer = ASharePaperReality().execute(
        paper_order=_mk_order("o2"),
        lineage=MarketSnapshotLineage(
            snapshot=snap_open_limit_up,
            dataset_id="equity_daily",
            source="lake_v2",
            source_snapshot_id="s1",
            observed_at=now,
            publication_cutoff=now,
            snapshot_hash="h2",
            lineage_hash="l2",
        ),
        rules=rules,
        assumption=assumption,
        context=ctx,
    )
    assert res_defer.status is PaperRealityStatus.DEFERRED
    assert res_defer.reason == "limit_up_no_buy"


@pytest.mark.unit
def test_track1_enforces_domestic_etf_t_plus_1_and_uses_real_benchmark_close() -> None:
    """Domestic equity ETF enforces T+1; benchmark_close gates MA."""
    dates = [date(2025, 1, 2) + timedelta(days=i) for i in range(6)]
    df = pl.DataFrame(
        {
            "trade_date": dates * 2,
            "instrument_id": [2001] * 6 + [2002] * 6,
            "adj_close": [
                4.0,
                4.1,
                4.2,
                4.3,
                4.4,
                4.5,
                1.0,
                1.01,
                1.02,
                1.03,
                1.04,
                1.05,
            ],
            "adj_open": [
                4.0,
                4.1,
                4.2,
                4.3,
                4.4,
                4.5,
                1.0,
                1.01,
                1.02,
                1.03,
                1.04,
                1.05,
            ],
            "adj_vwap": [
                4.0,
                4.1,
                4.2,
                4.3,
                4.4,
                4.5,
                1.0,
                1.01,
                1.02,
                1.03,
                1.04,
                1.05,
            ],
            "adv_20d": [1e8] * 12,
            "settlement_cycle": [1] * 6 + [0] * 6,
            "sig": [1.0, 1.0, 1.0, 1.0, 1.0, 1.0, 0.1, 0.1, 0.1, 0.1, 0.1, 0.1],
        }
    )
    panel, _ = build_panel_from_dataframe(df, signal_col="sig")
    assert panel.t_plus_1_mask is not None
    assert panel.t_plus_1_mask.tolist() == [True, False]

    # Falling benchmark while universe rises must trigger MA gate
    bench_panel = VectorizedMarketPanel(
        dates=panel.dates,
        instrument_ids=panel.instrument_ids,
        open=panel.open,
        close=panel.close,
        vwap=panel.vwap,
        is_suspended=panel.is_suspended,
        is_one_word_limit=panel.is_one_word_limit,
        is_limit_up=panel.is_limit_up,
        is_limit_down=panel.is_limit_down,
        adv_20d=panel.adv_20d,
        volatility_20d=panel.volatility_20d,
        t_plus_1_mask=panel.t_plus_1_mask,
        benchmark_close=np.asarray([4000.0, 3900.0, 3800.0, 3700.0, 3600.0, 3500.0]),
    )
    res = VectorizedBacktestEngine().run(
        bench_panel,
        target_weights=np.tile([0.5, 0.5], (6, 1)),
        config=VectorizedBacktestConfig(
            rebalance_freq="daily",
            benchmark_ma_window=3,
            is_etf=True,
        ),
    )
    assert res.benchmark_ma_off_days >= 3


@pytest.mark.unit
def test_wave2_weights_and_vol_use_adj_close_immune_to_stock_split() -> None:
    """A 2-for-1 split in raw close must not distort Wave 2 vol or regime."""
    n_days = 25
    dates = [date(2025, 1, 2) + timedelta(days=i) for i in range(n_days)]
    # Instrument 1 has a 2-for-1 split on day 12 (raw close halves, adj_close smooth!)
    rows: list[dict[str, object]] = []
    for i, d in enumerate(dates):
        adj1 = 20.0 * (1.005**i)
        raw1 = adj1 if i < 12 else adj1 / 2.0
        adj2 = 20.0 * (1.005**i)
        rows.append(
            {
                "trade_date": d,
                "instrument_id": 1,
                "close": raw1,
                "adj_close": adj1,
                "is_tradable": True,
            }
        )
        rows.append(
            {
                "trade_date": d,
                "instrument_id": 2,
                "close": adj2,
                "adj_close": adj2,
                "is_tradable": True,
            }
        )
    panel = pl.DataFrame(rows)
    sig_date = dates[-1]

    inv_w = _compute_inverse_vol_weights(
        selected=(1, 2), panel=panel, signal_date=sig_date, cash_target=0.0
    )
    # Identical adjusted return paths yield 50/50 weights despite 2-for-1 split
    assert inv_w[1] == pytest.approx(inv_w[2], rel=1e-4)

    rp_w = _compute_risk_parity_weights(
        selected=(1, 2), panel=panel, signal_date=sig_date, cash_target=0.0
    )
    assert rp_w[1] == pytest.approx(rp_w[2], rel=1e-4)

    ann_vol = _compute_realized_portfolio_vol_annual(
        weights_by_id={1: 0.5, 2: 0.5}, panel=panel, signal_date=sig_date
    )
    # Constant +0.5% daily return yields near-zero realized vol
    assert ann_vol < 0.01

    spec = StrategySpec(
        strategy_id="s1",
        name="SplitTest",
        version=1,
        universe=UniverseMaskBlock(asset_class="stock"),
        alpha=AlphaRankingBlock(composite_expression="ts_mean(adj_close, 5)"),
        regime=RegimeExitBlock(benchmark_ma_window=10),
        allocation=AllocationRebalanceBlock(enter_rank=2, exit_rank=3),
        execution=ExecutionAssumptionsBlock(),
        created_at=datetime(2025, 1, 1, tzinfo=UTC),
        updated_at=datetime(2025, 1, 1, tzinfo=UTC),
    )
    # Smoothly rising adj_close must NOT falsely trigger benchmark_below_ma due to split
    assert _evaluate_regime_overlay(panel, spec=spec, signal_date=sig_date) is None
    # Passing falling real benchmark_vals MUST trigger benchmark_below_ma
    falling_bench = [4000.0 - 20.0 * i for i in range(15)]
    note = _evaluate_regime_overlay(
        panel, spec=spec, signal_date=sig_date, benchmark_vals=falling_bench
    )
    assert note == "benchmark_below_ma10"
