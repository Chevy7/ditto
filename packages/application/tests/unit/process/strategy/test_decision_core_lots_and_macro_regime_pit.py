"""
Stage S4A verification suite (local-204):
1. StrategyDecisionCore 3-end parity (Track 1 / Track 2 / Wave 2 < 1e-9) & fees
2. Immutable PositionLot + Track 2 cash-constrained paid rights (0 negative cash)
3. MacroRegimeEvaluator over AlignedLakeReader + @pytest.mark.pit future sentinel
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Literal

import numpy as np
import polars as pl
import pytest
from ditto_application.processes.execution.dual_speed_backtest import (
    _append_defensive_etf_column,
)
from ditto_application.processes.execution.eod_signal_overlays import (
    compute_target_weights as wave2_compute_target_weights,
)
from ditto_application.processes.strategy.track2_runner import (
    _CausalContextData,
)
from ditto_application.processes.strategy.track2_runner import (
    _compute_raw_weights_for_day as track2_raw_weights,
)
from ditto_backtest.brokerage import BacktestBrokerage
from ditto_backtest.paid_rights import (
    PaidRightsPolicy,
    PaidRightsStage,
    PaidRightsTerms,
)
from ditto_backtest.result import BacktestSettlementStateSnapshot
from ditto_backtest.vectorized.engine import (
    _compute_target_weights_and_counts as track1_target_weights,
)
from ditto_backtest.vectorized.engine import (
    _TargetWeightSpec,
)
from ditto_backtest.vectorized.models import VectorizedMarketPanel
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.lake.cache import LakeHotCache
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.reference.store import ReferenceStore
from ditto_execution.brokerage import ProcessInput
from ditto_execution.orders.book import OrderBook
from ditto_execution.orders.journal import InMemoryOrderEventJournal
from ditto_kernel.identity import InstrumentId
from ditto_kernel.lake_alignment import (
    ClockBoundError,
    EvaluationSpine,
    EventWindowSpec,
    VintageAlignSpec,
)
from ditto_kernel.order import OrderSide
from ditto_kernel.query_clock import QueryClock
from ditto_kernel.reference import InstrumentMasterRow
from ditto_portfolio.accounting import (
    Account,
    CashBook,
    FillEvent,
    Position,
    PositionLot,
    consume_lots_fifo,
)
from ditto_portfolio.accounting.conversions import ShareConversion
from ditto_portfolio.accounting.dividends import Distribution
from ditto_strategy.decision_core import (
    CoreAllocationMethod,
    DecisionPipelineInput,
    DecisionWeightConfig,
    StrategyDecisionCore,
    TargetDiffExecutionPlannerStage,
    TargetDiffPlanRequest,
    TradeFeeConfig,
    clamp_target_weights,
    compute_trade_fees,
    historical_stamp_duty_rate,
)
from ditto_strategy.macro_regime import MacroRegimeEvaluator
from ditto_strategy.specs.models import (
    AllocationRebalanceBlock,
    AlphaFactorTerm,
    AlphaRankingBlock,
    StrategySpec,
    UniverseMaskBlock,
)


def _sample_panel_and_prices() -> tuple[
    list[date],
    tuple[int, ...],
    np.ndarray,
    pl.DataFrame,
    dict[int, float],
    dict[int, str],
]:
    rng = np.random.default_rng(204)
    start = date(2025, 1, 2)
    dates = [start + timedelta(days=i) for i in range(90)]
    iids = (101, 102, 103, 104, 105)
    vols = np.array([0.008, 0.012, 0.025, 0.035, 0.018])
    rets = rng.normal(0.0005, vols, size=(len(dates), len(iids)))
    close_mat = 10.0 * np.cumprod(1.0 + rets, axis=0)

    rows: list[dict[str, object]] = []
    for t_i, day in enumerate(dates):
        for c_i, iid in enumerate(iids):
            rows.append(
                {
                    "trade_date": day,
                    "instrument_id": iid,
                    "adj_close": float(close_mat[t_i, c_i]),
                    "close": float(close_mat[t_i, c_i]),
                }
            )
    panel_df = pl.DataFrame(rows)
    scores = {101: 2.5, 102: 2.1, 103: 1.4, 104: 0.9, 105: 0.2}
    ind_map = {
        101: "银行",
        102: "银行",
        103: "电子",
        104: "医药",
        105: "食品饮料",
    }
    return dates, iids, close_mat, panel_df, scores, ind_map


@pytest.mark.parametrize(
    "method",
    ["equal_weight", "score_weight", "inverse_vol", "risk_parity"],
)
def test_three_end_weight_parity_under_constraints(
    method: CoreAllocationMethod,
) -> None:
    """Track 1, Track 2, and Wave 2 produce identical weights (< 1e-9)."""
    dates, iids, close_mat, panel_df, scores, ind_map = _sample_panel_and_prices()
    signal_date = dates[-1]
    t_len, n_len = close_mat.shape

    # Compute exact 20d return std matching Wave 2 / Track 2
    vol_mat = np.full((t_len, n_len), np.nan, dtype=np.float64)
    for c_i in range(n_len):
        series = close_mat[:, c_i]
        rets = series[1:] / series[:-1] - 1.0
        for t_i in range(2, t_len):
            win = rets[max(0, t_i - 20) : t_i]
            vol_mat[t_i, c_i] = float(np.std(win, ddof=1))

    now = datetime(2025, 4, 1, 8, 0, tzinfo=UTC)
    spec = StrategySpec(
        strategy_id="s4a-parity",
        version=1,
        name="S4A Parity",
        universe=UniverseMaskBlock(asset_class="stock"),
        alpha=AlphaRankingBlock(
            factors=(AlphaFactorTerm(name="f1", expression="eq.close"),),
            top_k=5,
        ),
        allocation=AllocationRebalanceBlock(
            allocation_method=method,
            cash_target=0.10,
            max_single_weight=0.30,
            min_weight=0.05,
            max_industry_weight=0.45,
            enter_rank=5,
            exit_rank=5,
        ),
        created_at=now,
        updated_at=now,
    )

    # 1) Track 1 vectorized engine
    date_strs = tuple(d.isoformat() for d in dates)
    vec_panel = VectorizedMarketPanel(
        dates=date_strs,
        instrument_ids=iids,
        open=close_mat,
        close=close_mat,
        vwap=close_mat,
        is_suspended=np.zeros((t_len, n_len), dtype=np.bool_),
        is_one_word_limit=np.zeros((t_len, n_len), dtype=np.bool_),
        is_limit_up=np.zeros((t_len, n_len), dtype=np.bool_),
        is_limit_down=np.zeros((t_len, n_len), dtype=np.bool_),
        adv_20d=np.full((t_len, n_len), 1e8, dtype=np.float64),
        volatility_20d=vol_mat,
        industries=tuple(ind_map[i] for i in iids),
    )
    sig_mat = np.full((t_len, n_len), np.nan, dtype=np.float64)
    for c_i, iid in enumerate(iids):
        sig_mat[-1, c_i] = scores[iid]
    active_rows = np.zeros(t_len, dtype=np.bool_)
    active_rows[-1] = True
    t1_w_mat, _, _ = track1_target_weights(
        sig_mat,
        _TargetWeightSpec(
            top_k=5,
            allocation_method=method,
            cash_target=0.10,
            max_single_weight=0.30,
            min_weight=0.05,
            max_industry_weight=0.45,
        ),
        panel=vec_panel,
        active_rows=active_rows,
    )
    t1_weights = {
        iid: float(t1_w_mat[-1, c_i])
        for c_i, iid in enumerate(iids)
        if float(t1_w_mat[-1, c_i]) > 1e-12
    }

    # 2) Track 2 runner
    day_s = signal_date.isoformat()
    causal = _CausalContextData(
        external_signals=False,
        scores_by_date={day_s: scores},
        vol20_by_date={
            day_s: {iid: float(vol_mat[-1, c_i]) for c_i, iid in enumerate(iids)}
        },
        atr20_by_date={},
        industry_by_date={day_s: ind_map},
        close_history_dates=date_strs,
        close_history_ids=iids,
        close_history_idx={d: idx for idx, d in enumerate(date_strs)},
        close_id_col={iid: idx for idx, iid in enumerate(iids)},
        close_matrix=close_mat,
        breadth_by_date={},
        bench_below_by_date={},
        macro_risk_off_by_date={},
        one_word_bars=frozenset(),
    )
    t2_raw = track2_raw_weights(
        spec=spec,
        day_s=day_s,
        selected_ids=iids,
        scores=scores,
        causal=causal,
        investable=0.90,
    )
    t2_clamped = clamp_target_weights(
        t2_raw,
        cash_target=0.10,
        max_single_weight=0.30,
        min_weight=0.05,
        max_industry_weight=0.45,
        industries=tuple(ind_map[i] for i in iids),
    )
    t2_weights = {
        iid: float(w)
        for iid, w in zip(iids, t2_clamped.weights.tolist(), strict=True)
        if float(w) > 1e-12
    }

    # 3) Wave 2 signal automation
    w2_weights = wave2_compute_target_weights(
        selected=iids,
        scores=scores,
        panel=panel_df,
        signal_date=signal_date,
        spec=spec,
        industry_map=ind_map,
    )

    # 4) Direct StrategyDecisionCore facade
    core_out = StrategyDecisionCore.evaluate_targets(
        DecisionPipelineInput(
            scores=scores,
            current_holdings=set(),
            enter_rank=5,
            exit_rank=5,
            weight_config=DecisionWeightConfig(
                allocation_method=method,
                cash_target=0.10,
                max_single_weight=0.30,
                min_weight=0.05,
                max_industry_weight=0.45,
            ),
            volatilities={iid: float(vol_mat[-1, c_i]) for c_i, iid in enumerate(iids)},
            close_window=close_mat,
            close_window_ids=iids,
            industry_map=ind_map,
        )
    )

    for iid in iids:
        v_t1 = t1_weights.get(iid, 0.0)
        v_t2 = t2_weights.get(iid, 0.0)
        v_w2 = w2_weights.get(iid, 0.0)
        v_core = core_out.target_weights.get(iid, 0.0)
        assert abs(v_t1 - v_t2) < 1e-9
        assert abs(v_t1 - v_w2) < 1e-9
        assert abs(v_t1 - v_core) < 1e-9

    # Enforce SW L1 bank cap <= 0.45 and total <= 0.90 (cash_target=0.10)
    assert t1_weights.get(101, 0.0) + t1_weights.get(102, 0.0) <= 0.45 + 1e-9
    assert sum(t1_weights.values()) <= 0.90 + 1e-9


def test_unified_trade_fees_historical_stamp_and_exemptions() -> None:
    """Stamp duty halves on 2023-08-28 for A-shares; ETF and CB stay 0%."""
    assert historical_stamp_duty_rate(
        date(2023, 8, 25), asset_class="stock"
    ) == pytest.approx(0.001)
    assert historical_stamp_duty_rate(
        date(2023, 8, 28), asset_class="stock"
    ) == pytest.approx(0.0005)
    assert historical_stamp_duty_rate(date(2020, 1, 2), asset_class="etf") == 0.0
    assert historical_stamp_duty_rate(date(2020, 1, 2), asset_class="cb") == 0.0

    pre_sell = compute_trade_fees(
        100_000.0,
        side=OrderSide.SELL,
        trade_date=date(2023, 8, 25),
        asset_class="stock",
        board="star",
        config=TradeFeeConfig(commission_rate=0.0003),
    )
    post_sell = compute_trade_fees(
        100_000.0,
        side=OrderSide.SELL,
        trade_date=date(2023, 8, 28),
        asset_class="stock",
        board="chinext",
        config=TradeFeeConfig(commission_rate=0.0003),
    )
    etf_sell = compute_trade_fees(
        100_000.0,
        side=OrderSide.SELL,
        trade_date=date(2023, 8, 25),
        asset_class="etf",
        config=TradeFeeConfig(commission_rate=0.0003),
    )
    cb_sell = compute_trade_fees(
        100_000.0,
        side=OrderSide.SELL,
        trade_date=date(2023, 8, 25),
        asset_class="cb",
        config=TradeFeeConfig(commission_rate=0.0003),
    )
    assert pre_sell.stamp_duty_cny == pytest.approx(100.0)
    assert post_sell.stamp_duty_cny == pytest.approx(50.0)
    assert etf_sell.stamp_duty_cny == 0.0
    assert etf_sell.transfer_fee_cny == 0.0
    assert cb_sell.stamp_duty_cny == 0.0
    assert cb_sell.transfer_fee_cny == 0.0


def test_position_lot_fifo_and_corporate_action_conservation() -> None:
    """PositionLot FIFO, reverse-split conversion, and bonus shares conserve cost."""
    lot1 = PositionLot(
        lot_id="buy-1",
        instrument_id=9001,
        ticker="113050.SH",
        acquired_date=date(2025, 1, 10),
        shares=Decimal("100"),
        total_cost_cny=Decimal("11000.00"),
    )
    lot2 = PositionLot(
        lot_id="buy-2",
        instrument_id=9001,
        ticker="113050.SH",
        acquired_date=date(2025, 2, 10),
        shares=Decimal("100"),
        total_cost_cny=Decimal("12000.00"),
    )
    fifo = consume_lots_fifo(
        (lot1, lot2), instrument_id=9001, shares_to_consume=Decimal("150")
    )
    assert fifo.consumed_cost_cny == Decimal("17000.00")
    assert len(fifo.remaining_lots) == 1
    assert fifo.remaining_lots[0].shares == Decimal("50")
    assert fifo.remaining_lots[0].total_cost_cny == Decimal("6000.00")

    # (a) 1:2 reverse split + full exit leaves zero phantom PositionLots
    iid_a = InstrumentId(600001)
    conv = ShareConversion(
        instrument_id=iid_a,
        announcement_date=date(2025, 1, 10),
        effective_date=date(2025, 1, 15),
        ratio=0.5,
        source_snapshot_id="conv-1-to-2",
    )
    acct_conv = Account(
        cash=CashBook(available=20_000.0, settled=20_000.0, frozen=0.0),
        conversions=(conv,),
    )
    acct_conv.apply_fill(
        FillEvent(
            fill_id="f1",
            order_id="o1",
            instrument_id=iid_a,
            direction=OrderSide.BUY,
            filled_quantity=1000,
            fill_price=10.0,
            fee=0.0,
            slippage=0.0,
            event_time=datetime(2025, 1, 12, 10, 0, tzinfo=UTC),
            cumulative_quantity=1000,
            leaves_quantity=0,
        ),
        "2025-01-13",
    )
    acct_conv.thaw_position(iid_a, 1000)
    acct_conv.apply_share_conversions("2025-01-15")
    assert acct_conv.positions[iid_a].quantity == 500
    assert sum(
        (lot.shares for lot in acct_conv.position_lots), Decimal("0")
    ) == Decimal("500")
    assert sum(
        (lot.total_cost_cny for lot in acct_conv.position_lots), Decimal("0")
    ) == Decimal("10000.0")
    acct_conv.apply_fill(
        FillEvent(
            fill_id="f2",
            order_id="o2",
            instrument_id=iid_a,
            direction=OrderSide.SELL,
            filled_quantity=500,
            fill_price=20.0,
            fee=0.0,
            slippage=0.0,
            event_time=datetime(2025, 1, 16, 10, 0, tzinfo=UTC),
            cumulative_quantity=500,
            leaves_quantity=0,
        ),
        "2025-01-16",
    )
    assert acct_conv.position_lots == ()

    # (b) 10-for-10 bonus share dividend + half sell preserves remaining 1000 shares
    iid_b = InstrumentId(600002)
    bonus = Distribution(
        instrument_id=iid_b,
        announcement_date=date(2025, 1, 10),
        record_date=date(2025, 1, 14),
        ex_date=date(2025, 1, 15),
        pay_date=date(2025, 1, 15),
        gross_per_share=0.0,
        share_ratio=1.0,
        listing_date=date(2025, 1, 16),
        source_snapshot_id="div-bonus-10-10",
    )
    acct_div = Account(
        cash=CashBook(available=20_000.0, settled=20_000.0, frozen=0.0),
        dividends=(bonus,),
    )
    acct_div.apply_fill(
        FillEvent(
            fill_id="fd1",
            order_id="od1",
            instrument_id=iid_b,
            direction=OrderSide.BUY,
            filled_quantity=1000,
            fill_price=10.0,
            fee=0.0,
            slippage=0.0,
            event_time=datetime(2025, 1, 12, 10, 0, tzinfo=UTC),
            cumulative_quantity=1000,
            leaves_quantity=0,
        ),
        "2025-01-13",
    )
    acct_div.thaw_position(iid_b, 1000)
    acct_div.close_dividend_day("2025-01-14")
    acct_div.settle_dividends("2025-01-15")
    assert acct_div.positions[iid_b].quantity == 2000
    assert sum((lot.shares for lot in acct_div.position_lots), Decimal("0")) == Decimal(
        "2000"
    )
    assert sum(
        (lot.total_cost_cny for lot in acct_div.position_lots), Decimal("0")
    ) == Decimal("10000.0")
    acct_div.settle_dividends("2025-01-16")
    acct_div.apply_fill(
        FillEvent(
            fill_id="fd2",
            order_id="od2",
            instrument_id=iid_b,
            direction=OrderSide.SELL,
            filled_quantity=1000,
            fill_price=5.0,
            fee=0.0,
            slippage=0.0,
            event_time=datetime(2025, 1, 16, 10, 0, tzinfo=UTC),
            cumulative_quantity=1000,
            leaves_quantity=0,
        ),
        "2025-01-16",
    )
    assert acct_div.positions[iid_b].quantity == 1000
    assert sum((lot.shares for lot in acct_div.position_lots), Decimal("0")) == Decimal(
        "1000"
    )
    assert sum(
        (lot.total_cost_cny for lot in acct_div.position_lots), Decimal("0")
    ) == Decimal("5000.0")


def test_decision_core_min_weight_pruning_and_empty_available_qty() -> None:
    """min_weight drops move held stock to exited_ids; available_qty={} sells 0."""
    out = StrategyDecisionCore.evaluate_targets(
        DecisionPipelineInput(
            scores={1: 100.0, 2: 0.0, 3: 0.0},
            current_holdings={2},
            enter_rank=3,
            exit_rank=3,
            weight_config=DecisionWeightConfig(
                allocation_method="score_weight",
                min_weight=0.10,
                max_single_weight=1.0,
            ),
        )
    )
    assert out.selected_ids == (1,)
    assert 2 in out.exited_ids
    assert 3 not in out.exited_ids
    assert set(out.target_weights) == {1}

    # Empty available_qty={} must treat all holdings as 0 sellable (never "all").
    sells, buys = TargetDiffExecutionPlannerStage.plan_orders(
        TargetDiffPlanRequest(
            target_weights={2: 1.0},
            current_qty={1: 500},
            available_qty={},
            prices={1: 10.0, 2: 10.0},
            equity_cny=5000.0,
            available_cash_cny=0.0,
            trade_date=date(2025, 6, 2),
        )
    )
    assert sells == ()
    assert buys == ()


def test_append_defensive_etf_column_preserves_is_macro_risk_off() -> None:
    """Appending external defensive ETF never drops panel.is_macro_risk_off."""
    mask = np.array([False, True, False], dtype=np.bool_)
    panel = VectorizedMarketPanel(
        dates=("2025-01-02", "2025-01-03", "2025-01-06"),
        instrument_ids=(1,),
        open=np.full((3, 1), 10.0),
        close=np.full((3, 1), 10.0),
        vwap=np.full((3, 1), 10.0),
        is_suspended=np.zeros((3, 1), dtype=np.bool_),
        is_one_word_limit=np.zeros((3, 1), dtype=np.bool_),
        is_limit_up=np.zeros((3, 1), dtype=np.bool_),
        is_limit_down=np.zeros((3, 1), dtype=np.bool_),
        adv_20d=np.full((3, 1), 1e7),
        volatility_20d=np.full((3, 1), 0.02),
        is_macro_risk_off=mask,
    )
    def_df = pl.DataFrame(
        {
            "trade_date": [date(2025, 1, 2), date(2025, 1, 3), date(2025, 1, 6)],
            "close": [100.0, 100.1, 100.2],
            "open": [100.0, 100.1, 100.2],
        }
    )
    updated = _append_defensive_etf_column(
        panel,
        defensive_id=511010,
        defensive_frame=def_df,
        base_is_etf=False,
    )
    assert updated.is_macro_risk_off is not None
    assert np.array_equal(updated.is_macro_risk_off, mask)


def test_paid_rights_subscribe_affordable_never_overdrafts_cash_and_books_lot() -> None:
    """Cash-constrained rights subscription takes max affordable shares, >=0 cash."""
    iid = InstrumentId(1000346)
    issue = PaidRightsTerms(
        identity="000901.SZ:2014-10-24",
        instrument_id=iid,
        record_date=date(2014, 10, 15),
        payment_date=date(2014, 10, 22),
        ex_date=date(2014, 10, 24),
        sellable_on=date(2014, 11, 4),
        subscription_price=Decimal("10.00"),
        share_ratio=Decimal("0.3"),
    )
    # 100 shares -> quota 30 (cost 300), only 125 CNY cash -> max 12 shares.
    account = Account(
        positions={iid: Position(iid, 100, 100, 20.0, 2000.0, 0.0, 0.0, 0.0)},
        cash=CashBook(available=125.0, settled=125.0, frozen=0.0),
    )
    broker = BacktestBrokerage(
        account,
        OrderBook(InMemoryOrderEventJournal()),
        paid_rights=(issue,),
        paid_rights_policy=PaidRightsPolicy.SUBSCRIBE_AFFORDABLE,
    )
    nav_before = account.get_view().nav
    broker.process_pending(ProcessInput(datetime(2014, 10, 15), "2014-10-15", {}))
    broker.settle("2014-10-22")
    view_paid = account.get_view()
    assert view_paid.cash.available == pytest.approx(5.0)
    assert view_paid.cash.frozen == pytest.approx(120.0)
    assert view_paid.cash.available >= 0.0
    assert view_paid.nav == pytest.approx(nav_before)

    # Checkpoint round-trip preserves subscribed_quantity=12
    snap_json = broker.get_settlement_state_snapshot().to_json()
    restored_account = Account(
        positions=dict(view_paid.positions),
        cash=view_paid.cash,
        dividend_state=view_paid.dividends,
    )
    restored_account.seed_position_lots(view_paid.position_lots)
    restored_broker = BacktestBrokerage(
        restored_account,
        OrderBook(InMemoryOrderEventJournal()),
        paid_rights=(issue,),
        paid_rights_policy=PaidRightsPolicy.SUBSCRIBE_AFFORDABLE,
    )
    restored_broker.restore_settlement_state(
        BacktestSettlementStateSnapshot.from_json(snap_json)
    )
    restored_broker.settle("2014-10-24")
    view_ex = restored_account.get_view()
    assert view_ex.cash.frozen == 0.0
    assert view_ex.cash.available == pytest.approx(5.0)
    assert view_ex.positions[iid].quantity == 112
    assert view_ex.positions[iid].available_quantity == 100
    assert view_ex.nav == pytest.approx(nav_before)

    # Verify PositionLot created with acquired_date = ex_date
    rights_lots = [
        lot for lot in view_ex.position_lots if lot.lot_id == f"rights:{issue.identity}"
    ]
    assert len(rights_lots) == 1
    assert rights_lots[0].acquired_date == date(2014, 10, 24)
    assert rights_lots[0].shares == Decimal("12")
    assert rights_lots[0].total_cost_cny == Decimal("120.00")

    (decision,) = restored_broker.paid_rights_decisions("2014-10-24")
    assert decision.stage is PaidRightsStage.ALLOCATED
    assert decision.whole_share_quota == 30
    assert decision.allotted_quantity == 12
    assert decision.forfeited_quantity == 18


class _StrictAlignedOnlyProxy:
    """Wrapper exposing ONLY AlignedLakeReader methods; raises on raw .query()."""

    def __init__(self, inner: LakeQueryService) -> None:
        self._inner = inner

    def query_aligned(
        self,
        dataset_key: str,
        *,
        spine: EvaluationSpine[pl.DataFrame],
        clock: QueryClock,
        columns: Sequence[str] | None = None,
        partition_filter: Mapping[str, str] | None = None,
        vintage_spec: VintageAlignSpec | None = None,
        event_window: EventWindowSpec[pl.Expr] | None = None,
    ) -> pl.DataFrame:
        return self._inner.query_aligned(
            dataset_key,
            spine=spine,
            clock=clock,
            columns=columns,
            partition_filter=partition_filter,
            vintage_spec=vintage_spec,
            event_window=event_window,
        )

    def query_bar_spine(
        self,
        dataset_key: Literal["eq_bar_daily", "etf_bar_daily"],
        *,
        clock: QueryClock,
        start_date: date | None = None,
        end_date: date | None = None,
        instrument_ids: Sequence[int] | None = None,
        include_quarantined: bool = False,
        columns: Sequence[str] | None = None,
    ) -> pl.DataFrame:
        return self._inner.query_bar_spine(
            dataset_key,
            clock=clock,
            start_date=start_date,
            end_date=end_date,
            instrument_ids=instrument_ids,
            include_quarantined=include_quarantined,
            columns=columns,
        )

    def query(self, *args: object, **kwargs: object) -> pl.DataFrame:
        raise AssertionError("MacroRegimeEvaluator MUST NOT call RawLakeReader.query()")


def _seed_macro_lake(
    tmp_path: Path, *, tamper_future: bool = False
) -> tuple[
    LakeQueryService,
    ReferenceStore,
    list[date],
]:
    state_root = tmp_path / "state"
    lake_root = tmp_path / "lake"
    ref_store = ReferenceStore(state_root)
    catalog = LakeCatalogStore(state_root)
    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=catalog)

    base = date(2025, 1, 2)
    trading_days = [
        base + timedelta(days=i)
        for i in range(60)
        if (base + timedelta(days=i)).weekday() < 5
    ]
    ref_store.upsert_trading_calendar("SSE", [(d, True) for d in trading_days])
    ref_store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=1,
                vendor_code="000001.SZ",
                ticker="000001",
                exchange="SZSE",
                asset_class="stock",
                name="平安银行",
                board="main",
            ),
            InstrumentMasterRow(
                instrument_id=2,
                vendor_code="000002.SZ",
                ticker="000002",
                exchange="SZSE",
                asset_class="stock",
                name="万科A",
                board="main",
            ),
            InstrumentMasterRow(
                instrument_id=900300,
                vendor_code="000300.SH",
                ticker="000300",
                exchange="SSE",
                asset_class="index",
                name="沪深300",
            ),
            InstrumentMasterRow(
                instrument_id=910010,
                vendor_code="CN10Y",
                ticker="CN10Y",
                exchange="CFETS",
                asset_class="rate",
                name="中债10Y",
            ),
            InstrumentMasterRow(
                instrument_id=910011,
                vendor_code="US10Y",
                ticker="US10Y",
                exchange="FRED",
                asset_class="rate",
                name="美债10Y",
            ),
        ]
    )

    cutoff_idx = 25
    eq_rows: list[dict[str, object]] = []
    cn_rows: list[dict[str, object]] = []
    us_rows: list[dict[str, object]] = []
    idx_rows: list[dict[str, object]] = []

    for idx, day in enumerate(trading_days):
        # First 25 days: bullish uptrend; after cutoff_idx: optionally extreme crash
        for iid in (1, 2):
            if idx <= cutoff_idx:
                px = 10.0 + idx * 0.25
            else:
                px = 2.0 if tamper_future else (10.0 + idx * 0.25)
            eq_rows.append(
                {
                    "instrument_id": iid,
                    "trade_date": day,
                    "open": px,
                    "high": px,
                    "low": px,
                    "close": px,
                    "pre_close": px,
                    "volume": 10000.0,
                    "amount": px * 10000.0,
                    "adj_factor": 1.0,
                    "adj_status": "OK",
                    "up_limit": px * 1.1,
                    "down_limit": px * 0.9,
                    "limit_rule": "main_10pct",
                    "is_suspended": False,
                }
            )
        # Skip macro rows on first 5 days to test breadth_only_fallback!
        if idx >= 5:
            cn_y = 0.020 if (idx <= cutoff_idx or not tamper_future) else 0.095
            us_y = 0.035 if (idx <= cutoff_idx or not tamper_future) else 0.120
            pe = 12.0 if (idx <= cutoff_idx or not tamper_future) else 80.0
            cn_rows.append(
                {"instrument_id": 910010, "trade_date": day, "yield_rate": cn_y}
            )
            avail = trading_days[min(idx + 1, len(trading_days) - 1)]
            us_rows.append(
                {
                    "instrument_id": 910011,
                    "trade_date": day,
                    "available_date": avail,
                    "yield_rate": us_y,
                }
            )
            idx_rows.append(
                {
                    "instrument_id": 900300,
                    "trade_date": day,
                    "available_date": avail,
                    "total_market_cap": 1e13,
                    "float_market_cap": 8e12,
                    "pe": pe,
                    "pe_ttm": pe,
                    "pb": 1.4,
                    "turnover_rate": 0.01,
                }
            )

    writer.write_partition(
        dataset_key="eq_bar_daily", partition_key="2025", frame=pl.DataFrame(eq_rows)
    )
    writer.write_partition(
        dataset_key="rate_cn_yield_daily",
        partition_key="all",
        frame=pl.DataFrame(cn_rows),
    )
    writer.write_partition(
        dataset_key="rate_us_yield_daily",
        partition_key="all",
        frame=pl.DataFrame(us_rows),
    )
    writer.write_partition(
        dataset_key="idx_valuation_daily",
        partition_key="2025",
        frame=pl.DataFrame(idx_rows),
    )

    reader = LakePartitionReader(lake_root=lake_root)
    cache = LakeHotCache(reader=reader, catalog_store=catalog)
    qsvc = LakeQueryService(cache=cache, reference_store=ref_store)
    return qsvc, ref_store, trading_days


@pytest.mark.pit
def test_macro_regime_evaluator_aligned_only_fallback_and_future_sentinel(
    tmp_path: Path,
) -> None:
    """PIT future sentinel: tampering yields/PE/breadth after clock leaves history."""
    qsvc_clean, ref_clean, days = _seed_macro_lake(
        tmp_path / "clean", tamper_future=False
    )
    qsvc_tampered, ref_tampered, _ = _seed_macro_lake(
        tmp_path / "tampered", tamper_future=True
    )

    cutoff_day = days[25]
    clock = QueryClock.post_close(cutoff_day)
    eval_dates = days[:26]

    clean_snaps = MacroRegimeEvaluator(
        lake_reader=_StrictAlignedOnlyProxy(qsvc_clean),
        reference_store=ref_clean,
    ).evaluate_series(dates=eval_dates, clock=clock)

    tampered_snaps = MacroRegimeEvaluator(
        lake_reader=_StrictAlignedOnlyProxy(qsvc_tampered),
        reference_store=ref_tampered,
    ).evaluate_series(dates=eval_dates, clock=clock)

    assert clean_snaps == tampered_snaps
    # Early history without macro curves degrades explicitly to breadth_only_fallback
    assert clean_snaps[days[3]].regime_mode == "breadth_only_fallback"
    # Once macro curves are visible, regime switches to full_macro with ERP/spread.
    assert clean_snaps[cutoff_day].regime_mode == "full_macro"
    assert clean_snaps[cutoff_day].state == "risk_on"
    assert clean_snaps[cutoff_day].is_risk_on is True
    assert clean_snaps[cutoff_day].breadth_ratio == pytest.approx(1.0)
    assert clean_snaps[cutoff_day].csi300_erp == pytest.approx(1.0 / 12.0 - 0.020)
    assert clean_snaps[cutoff_day].cn_us_10y_spread == pytest.approx(0.020 - 0.035)

    # Sparse evaluate_series matches single-day evaluate_date identically.
    evaluator = MacroRegimeEvaluator(
        lake_reader=_StrictAlignedOnlyProxy(qsvc_clean),
        reference_store=ref_clean,
    )
    sparse = evaluator.evaluate_series(dates=[days[0], cutoff_day], clock=clock)
    single = evaluator.evaluate_date(trade_date=cutoff_day, clock=clock)
    assert single == sparse[cutoff_day]

    # PRE_OPEN(D) uses clock.clock_phase and never swallows ClockBoundError.
    pre_open_snap = evaluator.evaluate_date(
        trade_date=cutoff_day,
        clock=QueryClock.pre_open(cutoff_day),
    )
    assert pre_open_snap is not None
    assert pre_open_snap.regime_mode == "full_macro"
    assert pre_open_snap.cgb_10y_yield == pytest.approx(0.020)
    assert pre_open_snap.csi300_pe_ttm == pytest.approx(12.0)

    # ClockBoundError / contract errors propagate fail-closed (never swallowed).
    class _RaisingAlignedProxy(_StrictAlignedOnlyProxy):
        def query_aligned(
            self,
            dataset_key: str,
            *,
            spine: EvaluationSpine[pl.DataFrame],
            clock: QueryClock,
            columns: Sequence[str] | None = None,
            partition_filter: Mapping[str, str] | None = None,
            vintage_spec: VintageAlignSpec | None = None,
            event_window: EventWindowSpec[pl.Expr] | None = None,
        ) -> pl.DataFrame:
            raise ClockBoundError("simulated clock violation")

    with pytest.raises(ClockBoundError, match="simulated clock violation"):
        MacroRegimeEvaluator(
            lake_reader=_RaisingAlignedProxy(qsvc_clean),
            reference_store=ref_clean,
        ).evaluate_date(trade_date=cutoff_day, clock=clock)


@pytest.mark.unit
def test_position_lot_validation_and_edge_cases() -> None:
    """PositionLot invariants, FIFO errors, tiny-lot cost transfer & panel checks."""
    from ditto_backtest.vectorized.engine import (
        VectorizedBacktestConfig,
        VectorizedBacktestEngine,
    )
    from ditto_backtest.vectorized.models import VectorizedMarketPanel
    from ditto_features.panel.panel_builder import FactorPanelBuilder
    from ditto_portfolio.accounting.lots import (
        add_position_lot,
        apply_bonus_shares_to_lots,
        rescale_lots_for_conversion,
    )

    with pytest.raises(ValueError, match="lot_id"):
        PositionLot(
            lot_id=" ",
            instrument_id=1,
            ticker="000001.SZ",
            acquired_date=date(2025, 1, 2),
            shares=Decimal("100"),
            total_cost_cny=Decimal("1000"),
        )
    with pytest.raises(ValueError, match="instrument_id"):
        PositionLot(
            lot_id="l1",
            instrument_id=0,
            ticker="000001.SZ",
            acquired_date=date(2025, 1, 2),
            shares=Decimal("100"),
            total_cost_cny=Decimal("1000"),
        )
    with pytest.raises(ValueError, match="shares"):
        PositionLot(
            lot_id="l1",
            instrument_id=1,
            ticker="000001.SZ",
            acquired_date=date(2025, 1, 2),
            shares=Decimal("0"),
            total_cost_cny=Decimal("1000"),
        )
    with pytest.raises(ValueError, match="total_cost_cny"):
        PositionLot(
            lot_id="l1",
            instrument_id=1,
            ticker="000001.SZ",
            acquired_date=date(2025, 1, 2),
            shares=Decimal("100"),
            total_cost_cny=Decimal("-1"),
        )
    with pytest.raises(ValueError, match="cum_taxable_div_per_share"):
        PositionLot(
            lot_id="l1",
            instrument_id=1,
            ticker="000001.SZ",
            acquired_date=date(2025, 1, 2),
            shares=Decimal("100"),
            total_cost_cny=Decimal("1000"),
            cum_taxable_div_per_share=Decimal("-0.1"),
        )

    lot_a = PositionLot(
        lot_id="la",
        instrument_id=1,
        ticker="000001.SZ",
        acquired_date=date(2025, 1, 2),
        shares=Decimal("1"),
        total_cost_cny=Decimal("10"),
    )
    lot_b = PositionLot(
        lot_id="lb",
        instrument_id=1,
        ticker="000001.SZ",
        acquired_date=date(2025, 1, 3),
        shares=Decimal("10"),
        total_cost_cny=Decimal("100"),
    )
    lot_other = PositionLot(
        lot_id="lc",
        instrument_id=2,
        ticker="000002.SZ",
        acquired_date=date(2025, 1, 2),
        shares=Decimal("50"),
        total_cost_cny=Decimal("500"),
    )
    assert lot_a.unit_cost_cny == Decimal("10")
    lots = add_position_lot(add_position_lot((lot_a,), lot_b), lot_other)

    with pytest.raises(ValueError, match="shares_to_consume"):
        consume_lots_fifo(lots, instrument_id=1, shares_to_consume=Decimal("0"))
    with pytest.raises(ValueError, match="insufficient lot shares"):
        consume_lots_fifo(lots, instrument_id=1, shares_to_consume=Decimal("99"))
    partial = consume_lots_fifo(lots, instrument_id=1, shares_to_consume=Decimal("1"))
    assert len(partial.remaining_lots) == 2

    # Tiny lot rounding down to 0 transfers its cost to surviving lot
    rescaled = rescale_lots_for_conversion(
        lots,
        instrument_id=1,
        target_total_shares=2,
        exact_shares_fn=lambda q: Decimal(q) * Decimal("0.2"),
    )
    inst1_lots = [lot for lot in rescaled if lot.instrument_id == 1]
    assert sum((lot.shares for lot in inst1_lots), Decimal("0")) == Decimal("2")
    assert sum((lot.total_cost_cny for lot in inst1_lots), Decimal("0")) == Decimal(
        "110"
    )
    assert (
        rescale_lots_for_conversion(
            lots,
            instrument_id=999,
            target_total_shares=5,
            exact_shares_fn=Decimal,
        )
        == lots
    )
    cleared = rescale_lots_for_conversion(
        lots,
        instrument_id=1,
        target_total_shares=0,
        exact_shares_fn=Decimal,
    )
    assert all(lot.instrument_id != 1 for lot in cleared)
    assert apply_bonus_shares_to_lots(lots, instrument_id=1, credited_shares=0) == lots
    assert (
        apply_bonus_shares_to_lots(lots, instrument_id=999, credited_shares=10) == lots
    )

    # VectorizedMarketPanel is_macro_risk_off validation + risk_on_only cash hold
    close = np.array([[10.0], [11.0], [12.0]], dtype=np.float64)
    zeros = np.zeros_like(close, dtype=np.bool_)
    ones = np.ones_like(close, dtype=np.float64)
    with pytest.raises(ValueError, match="is_macro_risk_off"):
        VectorizedMarketPanel(
            dates=("2025-01-02", "2025-01-03", "2025-01-06"),
            instrument_ids=(1,),
            open=close,
            close=close,
            vwap=close,
            is_suspended=zeros,
            is_one_word_limit=zeros,
            is_limit_up=zeros,
            is_limit_down=zeros,
            adv_20d=ones * 1e7,
            volatility_20d=ones * 0.02,
            is_macro_risk_off=np.array([True, False], dtype=np.bool_),
        )
    panel = VectorizedMarketPanel(
        dates=("2025-01-02", "2025-01-03", "2025-01-06"),
        instrument_ids=(1,),
        open=close,
        close=close,
        vwap=close,
        is_suspended=zeros,
        is_one_word_limit=zeros,
        is_limit_up=zeros,
        is_limit_down=zeros,
        adv_20d=ones * 1e7,
        volatility_20d=ones * 0.02,
        is_macro_risk_off=np.array([True, True, True], dtype=np.bool_),
    )
    res = VectorizedBacktestEngine().run(
        panel,
        signals=ones,
        config=VectorizedBacktestConfig(
            macro_regime_filter="risk_on_only",
            rebalance_freq="daily",
        ),
    )
    assert res.total_return == pytest.approx(0.0)

    # FactorPanelBuilder.aligned_lake_reader property returns the configured reader
    from unittest.mock import MagicMock

    mock_reader = MagicMock()
    builder = FactorPanelBuilder(
        lake_query=mock_reader,
        reference_store=MagicMock(),
        catalog_store=MagicMock(),
    )
    assert builder.aligned_lake_reader is mock_reader
