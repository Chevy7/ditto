"""Unit tests for A4B joint-cash orchestration, draft CRUD & trial dedup."""

from __future__ import annotations

import threading
from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import MagicMock

import numpy as np
import polars as pl
import pytest
from ditto_application.exceptions import (
    AppCommandError,
    AppNotFoundError,
    AppValidationError,
)
from ditto_application.processes.execution.dual_speed_backtest import (
    DualSpeedBacktestService,
    _slice_panel,
)
from ditto_application.processes.execution.wave2_signal_automation import (
    _load_peak_and_latest_closes,
)
from ditto_application.processes.strategy.portfolio_service import (
    JointCashSimulationInput,
    StrategyPortfolioDeps,
    StrategyPortfolioService,
)
from ditto_application.processes.strategy.service import (
    ScreenerService,
    StrategyService,
)
from ditto_backtest.vectorized.models import VectorizedMarketPanel
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.ingestion.wave_scheduler import (
    DataLakeWaveScheduler,
    WaveTaskPayload,
)
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.reference.store import ReferenceStore
from ditto_strategy.specs.lifecycle import StrategyLifecycleError
from ditto_strategy.specs.portfolio_store import (
    StrategyPortfolio,
    StrategyPortfolioMember,
)


def _make_portfolio() -> StrategyPortfolio:
    now = datetime(2026, 6, 1, tzinfo=UTC)
    return StrategyPortfolio(
        portfolio_id="pf-joint-1",
        name="双策略合池净额组合",
        weighting_mode="fixed",
        rebalance_sync_mode="independent",
        status="active",
        members=(
            StrategyPortfolioMember(
                strategy_id="strat_a", fixed_weight=0.5, enabled=True
            ),
            StrategyPortfolioMember(
                strategy_id="strat_b", fixed_weight=0.5, enabled=True
            ),
        ),
        created_at=now,
        updated_at=now,
    )


@pytest.mark.unit
@pytest.mark.pit
def test_portfolio_service_simulate_joint_cash_with_gc001_and_futures_hedge() -> None:
    """Orchestrates PIT signal targets, prices, GC001 idle cash & IF hedge cleanly."""
    portfolio = _make_portfolio()
    portfolio_store = MagicMock()
    portfolio_store.get.return_value = portfolio

    def _pkg(sig_date: date, weights: dict[int, float]) -> SimpleNamespace:
        return SimpleNamespace(
            signal_date=sig_date,
            items=tuple(
                SimpleNamespace(instrument_id=iid, target_weight=w)
                for iid, w in weights.items()
            ),
        )

    signal_store = MagicMock()
    signal_store.list_for_strategy_range.side_effect = lambda sid, **_: (
        [
            _pkg(date(2026, 1, 5), {1001: 0.6, 1002: 0.2}),
            _pkg(date(2026, 1, 6), {1001: 0.0, 1002: 0.8}),
            # Future record past cutoff must be strictly ignored by PIT guard!
            _pkg(date(2026, 1, 20), {1001: 1.0}),
        ]
        if sid == "strat_a"
        else [
            _pkg(date(2026, 1, 5), {1002: 0.6}),
            _pkg(date(2026, 1, 6), {1001: 0.8, 1002: 0.0}),
        ]
    )

    eq_df = pl.DataFrame(
        {
            "trade_date": [
                date(2026, 1, 5),
                date(2026, 1, 5),
                date(2026, 1, 6),
                date(2026, 1, 6),
                date(2026, 1, 7),
                date(2026, 1, 7),
            ],
            "instrument_id": [1001, 1002, 1001, 1002, 1001, 1002],
            "close": [10.0, 20.0, 10.5, 19.6, 11.0, 20.2],
        }
    )
    fut_df = pl.DataFrame(
        {
            "trade_date": [date(2026, 1, 5), date(2026, 1, 6), date(2026, 1, 7)],
            "product": ["IF", "IF", "IC"],
            "ticker": ["IF2603.CFX", "IF2603.CFX", "IC2603.CFX"],
            "futures_close": [3800.0, 3810.0, 5200.0],
            "spot_close": [3810.0, 3825.0, 5220.0],
            "annualized_basis_rate": [-0.02, -0.02, -0.04],
        }
    )

    lake_query = MagicMock()
    lake_query.query.side_effect = lambda dataset_key, **_: (
        eq_df
        if dataset_key == "eq_bar_daily"
        else (fut_df if dataset_key == "fut_index_basis_daily" else pl.DataFrame())
    )

    svc = StrategyPortfolioService(
        StrategyPortfolioDeps(
            portfolio_store=portfolio_store,
            strategy_store=MagicMock(),
            signal_store=signal_store,
            reference_store=MagicMock(),
            lake_query=lake_query,
            strategy_v3_service=MagicMock(),
            wave2_automation=MagicMock(),
        )
    )

    res = svc.simulate_joint_cash_backtest(
        "pf-joint-1",
        JointCashSimulationInput(
            start_date=date(2026, 1, 5),
            end_date=date(2026, 1, 10),
            as_of_date=date(2026, 1, 7),
            initial_cash_cny=1_000_000.0,
            enable_gc001=True,
            hedge_product="IF",
            target_beta=0.0,
        ),
    )
    assert len(res.dates) == 3
    assert res.saved_turnover > 0.0
    assert res.realized_netting_savings_cny >= 0.0
    assert res.gc001_repo_income_cny >= 0.0
    assert res.dates[-1] == "2026-01-07"

    # Invalid window cutoff < start_date fails closed
    with pytest.raises(AppValidationError, match="cannot precede start_date"):
        svc.simulate_joint_cash_backtest(
            "pf-joint-1",
            JointCashSimulationInput(
                start_date=date(2026, 2, 1),
                end_date=date(2026, 1, 10),
            ),
        )

    # Empty historical bars fails closed
    signal_store.list_for_strategy_range.side_effect = lambda _sid, **_: []
    lake_query.query.side_effect = lambda _ds, **_: pl.DataFrame()
    with pytest.raises(AppValidationError, match="no historical bars found"):
        svc.simulate_joint_cash_backtest(
            "pf-joint-1",
            JointCashSimulationInput(
                start_date=date(2026, 1, 5),
                end_date=date(2026, 1, 7),
            ),
        )


@pytest.mark.unit
def test_strategy_v3_delete_draft_and_screener_delete_watched_guards() -> None:
    """Cover delete_draft and delete_watched_filter error and success branches."""
    store_without_delete = SimpleNamespace()
    svc_no_del = StrategyService(
        store=cast(Any, store_without_delete),
        dual_speed=MagicMock(),
    )
    with pytest.raises(AppCommandError, match="does not support draft deletion"):
        svc_no_del.delete_draft("s1")

    store = MagicMock()
    svc = StrategyService(store=store, dual_speed=MagicMock())
    store.delete_draft_strategy.side_effect = StrategyLifecycleError("not draft")
    with pytest.raises(AppCommandError, match="not draft"):
        svc.delete_draft("s1")

    store.delete_draft_strategy.side_effect = None
    store.delete_draft_strategy.return_value = False
    with pytest.raises(AppNotFoundError, match="strategy v3 not found"):
        svc.delete_draft("missing")

    store.delete_draft_strategy.return_value = True
    assert svc.delete_draft("draft-1") is True

    screener_no_del = ScreenerService(
        screener_store=cast(Any, SimpleNamespace()),
        strategy_store=store,
        panel_builder=MagicMock(),
        reference_store=MagicMock(),
    )
    with pytest.raises(AppCommandError, match="does not support watched screener"):
        screener_no_del.delete_watched_filter("sc-1")

    sc_store = MagicMock()
    screener_svc = ScreenerService(
        screener_store=sc_store,
        strategy_store=store,
        panel_builder=MagicMock(),
        reference_store=MagicMock(),
    )
    sc_store.delete_watched_filter.return_value = False
    with pytest.raises(AppNotFoundError, match="watched screener not found"):
        screener_svc.delete_watched_filter("missing")
    sc_store.delete_watched_filter.return_value = True
    assert screener_svc.delete_watched_filter("sc-1") is True


@pytest.mark.unit
def test_dual_speed_backtest_trial_dedup_persistence(tmp_path: Path) -> None:
    """Verify trial dedup persists atomically in SQLite with zero JSON sidecar."""
    from ditto_strategy.storage.sqlite.trial_counter import (
        SQLiteStrategyTrialCounterStore,
    )
    from ditto_strategy.trial_counter import TrialDedupEntry

    db_path = tmp_path / "workstation" / "workstation.sqlite"
    store_a = SQLiteStrategyTrialCounterStore(db_path)
    store_b = SQLiteStrategyTrialCounterStore(db_path)

    # First insert records atomically; duplicate replay increments 0.
    r1 = store_a.record_strategy_trials_idempotent(
        "fam",
        (
            TrialDedupEntry(
                dedup_key="fam:candidate:abc",
                spec_fingerprint="abc",
                sharpe=1.25,
            ),
        ),
        trial_scope="candidate",
    )
    assert r1.newly_recorded_count == 1
    assert r1.counter.trial_count == 1
    r2 = store_b.record_strategy_trials_idempotent(
        "fam",
        (
            TrialDedupEntry(
                dedup_key="fam:candidate:abc",
                spec_fingerprint="abc",
                sharpe=1.25,
            ),
        ),
        trial_scope="candidate",
    )
    assert r2.newly_recorded_count == 0
    assert r2.counter.trial_count == 1

    # Concurrent workers submitting disjoint + overlapping keys commit atomically.
    barrier = threading.Barrier(2)

    def _worker(store: SQLiteStrategyTrialCounterStore, prefix: str) -> None:
        barrier.wait()
        for idx in range(10):
            store.record_strategy_trials_idempotent(
                "concurrent_fam",
                (
                    TrialDedupEntry(
                        dedup_key=f"shared:{idx}",
                        spec_fingerprint=f"fp-shared-{idx}",
                        sharpe=0.5 + idx * 0.05,
                    ),
                    TrialDedupEntry(
                        dedup_key=f"{prefix}:{idx}",
                        spec_fingerprint=f"fp-{prefix}-{idx}",
                        sharpe=1.0 + idx * 0.05,
                    ),
                ),
                trial_scope="candidate",
            )

    t1 = threading.Thread(target=_worker, args=(store_a, "worker_a"))
    t2 = threading.Thread(target=_worker, args=(store_b, "worker_b"))
    t1.start()
    t2.start()
    t1.join(timeout=10.0)
    t2.join(timeout=10.0)

    final_counter = store_a.get_strategy_trial_counter("concurrent_fam")
    assert final_counter is not None
    # 10 shared + 10 worker_a + 10 worker_b = 30 exact distinct trials
    assert final_counter.trial_count == 30
    assert not (tmp_path / "workstation" / "trial_dedup_keys.json").exists()


@pytest.mark.unit
@pytest.mark.pit
def test_joint_cash_service_unadjusted_prices_and_active_splits() -> None:
    """Use unadjusted real prices + active corp_dividend_events splits."""
    from ditto_kernel.reference import FuturesProductRow, InstrumentMasterRow
    from ditto_strategy.specs.models import (
        AllocationRebalanceBlock,
        AlphaFactorTerm,
        AlphaRankingBlock,
        ExecutionAssumptionsBlock,
        RegimeExitBlock,
        StrategySpec,
        UniverseMaskBlock,
    )

    portfolio = _make_portfolio()
    portfolio_store = MagicMock()
    portfolio_store.get.return_value = portfolio

    # Signal generated on 2026-06-01 EOD executes on intended_trade_date 2026-06-02.
    # Stock 101 has adj_factor=15.0 and real unadjusted price 1500 CNY (not 22,500 CNY)
    # and undergoes a 2:1 split on 2026-06-03 (close 1500 -> 750, stock_div=1.0).
    signal_store = MagicMock()
    signal_store.list_for_strategy_range.side_effect = lambda strategy_id, **_kw: [
        SimpleNamespace(
            signal_date=date(2026, 6, 1),
            intended_trade_date=date(2026, 6, 2),
            items=(SimpleNamespace(instrument_id=101, target_weight=0.9),),
        )
    ]

    lake_query = MagicMock()

    def _query(dataset_key: str, **_kwargs: Any) -> pl.DataFrame:
        if dataset_key == "eq_bar_daily":
            return pl.DataFrame(
                {
                    "trade_date": [
                        date(2026, 6, 1),
                        date(2026, 6, 2),
                        date(2026, 6, 3),
                    ],
                    "instrument_id": [101, 101, 101],
                    "open": [1000.0, 1500.0, 750.0],
                    "close": [1000.0, 1500.0, 750.0],
                    "adj_factor": [15.0, 15.0, 30.0],
                }
            )
        return pl.DataFrame()

    def _query_active_events(dataset_key: str, **_kwargs: Any) -> pl.DataFrame:
        if dataset_key == "corp_dividend_events":
            return pl.DataFrame(
                {
                    "instrument_id": [101],
                    "ex_date": [date(2026, 6, 3)],
                    "stage": ["实施"],
                    "is_cancelled": [False],
                    "cash_div_per_share_pretax": [0.0],
                    "stock_div_per_share": [1.0],
                }
            )
        return pl.DataFrame()

    lake_query.query.side_effect = _query
    lake_query.query_active_events.side_effect = _query_active_events

    ref_store = MagicMock()
    ref_store.get_instrument.return_value = InstrumentMasterRow(
        instrument_id=101,
        ts_code="600519.SH",
        ticker="600519",
        name="贵州茅台",
        asset_class="stock",
        exchange="SSE",
        board="main",
    )
    ref_store.get_futures_product.return_value = FuturesProductRow(
        product_code="IF",
        instrument_id=9001,
        spot_instrument_id=300,
        exchange="CFFEX",
        contract_multiplier=300.0,
        default_margin_ratio=0.12,
    )

    svc = StrategyPortfolioService(
        StrategyPortfolioDeps(
            portfolio_store=portfolio_store,
            strategy_store=MagicMock(),
            signal_store=signal_store,
            reference_store=ref_store,
            lake_query=lake_query,
            strategy_v3_service=MagicMock(),
            wave2_automation=MagicMock(),
        )
    )
    # 500,000 CNY account buys 300 shares @ 1,500 CNY (would be 0 shares if multiplied
    # by adj_factor=15 -> 22,500 CNY/share!), then 2:1 split keeps NAV at ~1.00!
    res = svc.simulate_joint_cash_backtest(
        "pf-joint-1",
        JointCashSimulationInput(
            start_date=date(2026, 6, 1),
            end_date=date(2026, 6, 3),
            as_of_date=date(2026, 6, 3),
            initial_cash_cny=500_000.0,
            commission_rate=0.0,
            slippage_bps=0.0,
        ),
    )
    assert res.netted_order_count >= 1
    assert res.netted_nav_series[-1][1] == pytest.approx(1.0, abs=0.01)

    # Zero persisted eod_signal_package: auto-generates PIT targets from StrategySpec!
    now = datetime(2026, 6, 1, tzinfo=UTC)

    def _make_spec(sid: str) -> StrategySpec:
        return StrategySpec(
            strategy_id=sid,
            version=1,
            name=sid,
            description="auto-pit",
            universe=UniverseMaskBlock(),
            alpha=AlphaRankingBlock(
                factors=(
                    AlphaFactorTerm(
                        name="mom",
                        expression="ts_return(eq.close, 5)",
                        weight=1.0,
                        direction="desc",
                    ),
                ),
                top_k=1,
            ),
            regime=RegimeExitBlock(),
            allocation=AllocationRebalanceBlock(rebalance_freq="daily"),
            execution=ExecutionAssumptionsBlock(),
            state="active",
            created_at=now,
            updated_at=now,
        )

    signal_store.list_for_strategy_range.side_effect = lambda _sid, **_kw: []
    strat_store = MagicMock()
    strat_store.get_active.side_effect = _make_spec
    strat_v3 = MagicMock()
    strat_v3.generate_pit_target_weights.side_effect = lambda sid, **_kw: (
        {"2026-06-02": {101: 0.8}}
    )
    svc_auto = StrategyPortfolioService(
        StrategyPortfolioDeps(
            portfolio_store=portfolio_store,
            strategy_store=strat_store,
            signal_store=signal_store,
            reference_store=ref_store,
            lake_query=lake_query,
            strategy_v3_service=strat_v3,
            wave2_automation=MagicMock(),
        )
    )
    auto_res = svc_auto.simulate_joint_cash_backtest(
        "pf-joint-1",
        JointCashSimulationInput(
            start_date=date(2026, 6, 1),
            end_date=date(2026, 6, 3),
            as_of_date=date(2026, 6, 3),
            initial_cash_cny=500_000.0,
            commission_rate=0.0,
            slippage_bps=0.0,
        ),
    )
    assert auto_res.signal_source == "pit_generated"
    assert auto_res.netted_order_count >= 1
    assert auto_res.netted_nav_series[-1][1] == pytest.approx(1.0, abs=0.01)


@pytest.mark.unit
def test_wave2_trailing_stop_fails_closed_on_missing_adj_factor() -> None:
    """_load_peak_and_latest_closes skips rows with null or <=0 adj_factor."""
    lake_query = MagicMock()

    def _query(dataset_key: str, **_kwargs: Any) -> pl.DataFrame:
        if dataset_key == "eq_bar_daily":
            return pl.DataFrame(
                {
                    "instrument_id": [101, 101, 102],
                    "trade_date": [
                        date(2026, 6, 1),
                        date(2026, 6, 2),
                        date(2026, 6, 2),
                    ],
                    "close": [20.0, 10.0, 15.0],
                    "adj_factor": [1.0, None, 0.0],
                }
            )
        return pl.DataFrame()

    lake_query.query.side_effect = _query
    peaks, latest = _load_peak_and_latest_closes(
        lake_query,
        entry_date_by_iid={101: date(2026, 6, 1), 102: date(2026, 6, 1)},
        signal_date=date(2026, 6, 2),
    )
    assert peaks[101] == pytest.approx(20.0)
    # Missing/zero adj_factor on 2026-06-02 fails closed (never falls back to raw).
    assert 101 not in latest
    assert 102 not in peaks
    assert 102 not in latest


@pytest.mark.unit
def test_dual_speed_slice_panel_compounds_continuous_ew_benchmark_without_jump() -> (
    None
):
    """_slice_panel compounds equal-weight returns continuously from pre_window."""
    dates = tuple(date(2026, 6, i).isoformat() for i in range(1, 6))
    close = np.array(
        [
            [10.0, 20.0],
            [11.0, 20.0],  # EW ret = (+10% + 0%) / 2 = +5%
            [11.0, 22.0],  # EW ret = (0% + 10%) / 2 = +5%
            [11.0, 22.0],
            [11.0, 22.0],
        ],
        dtype=np.float64,
    )
    zeros = np.zeros_like(close, dtype=bool)
    ones = np.ones_like(close, dtype=np.float64)
    panel = VectorizedMarketPanel(
        dates=dates,
        instrument_ids=(1, 2),
        open=close,
        close=close,
        vwap=close,
        is_suspended=zeros,
        is_one_word_limit=zeros,
        is_limit_up=zeros,
        is_limit_down=zeros,
        adv_20d=ones * 1e7,
        volatility_20d=ones * 0.02,
        pre_window_index_close=np.array([100.0, 102.0], dtype=np.float64),
        benchmark_close=None,
    )
    sliced = _slice_panel(panel, [3, 4])
    assert sliced.pre_window_index_close is not None
    # Anchor 102.0 -> day0=102.0, day1=107.1 (+5%), day2=112.455 (+5%).
    np.testing.assert_allclose(
        sliced.pre_window_index_close,
        np.array([100.0, 102.0, 102.0, 107.1, 112.455]),
        rtol=1e-9,
    )


@pytest.mark.unit
def test_wave_scheduler_run_date_range_skips_closed_weekends_cleanly(
    tmp_path: Path,
) -> None:
    """run_date_range skips closed weekends and succeeds when open days succeed."""
    ref_store = ReferenceStore(tmp_path / "state")
    cat_store = LakeCatalogStore(tmp_path / "state")
    ref_store.upsert_trading_calendar(
        "SSE",
        [
            (date(2026, 6, 5), True),  # Friday
            (date(2026, 6, 6), False),  # Saturday
            (date(2026, 6, 7), False),  # Sunday
            (date(2026, 6, 8), True),  # Monday
        ],
    )
    writer = LakePartitionWriter(lake_root=tmp_path / "lake", catalog_store=cat_store)
    called_dates: list[date] = []

    def _fetch_index_daily(target_date: date) -> WaveTaskPayload:
        called_dates.append(target_date)
        return WaveTaskPayload(
            frame=pl.DataFrame(
                {
                    "instrument_id": [300001],
                    "trade_date": [target_date],
                    "open": [3500.0],
                    "high": [3520.0],
                    "low": [3490.0],
                    "close": [3510.0],
                    "pre_close": [3500.0],
                    "volume": [100_000.0],
                    "amount": [1e9],
                    "change_rate": [0.28],
                }
            ),
            partition_key="2026",
            source="tushare",
        )

    scheduler = DataLakeWaveScheduler(
        reference_store=ref_store,
        catalog_store=cat_store,
        lake_writer=writer,
        task_handlers={"idx_bar_daily": _fetch_index_daily},
    )
    outcome = scheduler.run_date_range(
        "idx_bar_daily",
        start_date=date(2026, 6, 5),
        end_date=date(2026, 6, 8),
    )
    assert called_dates == [date(2026, 6, 5), date(2026, 6, 8)]
    assert outcome.status == "success"
    assert outcome.rows_written == 2


def _seed_joint_real_lake(
    tmp_path: Path,
) -> tuple[list[date], ReferenceStore, LakeCatalogStore, Path]:
    from datetime import timedelta

    from ditto_kernel.reference import FuturesProductRow, InstrumentMasterRow

    state_root = tmp_path / "state"
    lake_root = tmp_path / "lake"
    ref_store = ReferenceStore(state_root)
    cat_store = LakeCatalogStore(state_root)
    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=cat_store)

    days: list[date] = []
    cur = date(2025, 3, 3)
    while len(days) < 35:
        if cur.weekday() < 5:
            days.append(cur)
        cur += timedelta(days=1)
    ref_store.upsert_trading_calendar("SSE", [(d, True) for d in days])
    ref_store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=1001,
                ts_code="600519.SH",
                ticker="600519",
                name="低波高价股",
                asset_class="stock",
                exchange="SSE",
                board="main",
                list_date=date(2010, 1, 4),
            ),
            InstrumentMasterRow(
                instrument_id=1002,
                ts_code="000001.SZ",
                ticker="000001",
                name="高波中小股",
                asset_class="stock",
                exchange="SZSE",
                board="main",
                list_date=date(2010, 1, 4),
            ),
            InstrumentMasterRow(
                instrument_id=300,
                ts_code="000300.SH",
                ticker="000300",
                name="沪深300",
                asset_class="index",
                exchange="SSE",
            ),
            InstrumentMasterRow(
                instrument_id=9001,
                ts_code="IF.CFX",
                ticker="IF",
                name="沪深300股指期货",
                asset_class="futures",
                exchange="CFFEX",
            ),
        ]
    )
    ref_store.upsert_futures_products(
        [
            FuturesProductRow(
                product_code="IF",
                instrument_id=9001,
                spot_instrument_id=300,
                exchange="CFFEX",
                contract_multiplier=300.0,
                default_margin_ratio=0.14,
            )
        ]
    )

    eq_rows: list[dict[str, object]] = []
    fut_rows: list[dict[str, object]] = []
    p1 = 1200.0
    p2 = 20.0
    for idx, td in enumerate(days):
        if idx > 0:
            p1 *= 1.0 + (0.002 if idx % 2 == 0 else -0.001)
            p2 *= 1.0 + (0.035 if idx % 2 == 0 else -0.030)
        for iid, px, adj in ((1001, p1, 15.0), (1002, p2, 1.0)):
            eq_rows.append(
                {
                    "instrument_id": iid,
                    "trade_date": td,
                    "open": px,
                    "high": px * 1.01,
                    "low": px * 0.99,
                    "close": px,
                    "pre_close": px,
                    "volume": 500_000.0,
                    "amount": px * 500_000.0,
                    "adj_factor": adj,
                    "adj_status": "OK",
                    "limit_rule": "10pct",
                    "up_limit": px * 1.10,
                    "down_limit": px * 0.90,
                    "is_suspended": False,
                }
            )
        is_roll = idx == 28
        fut_rows.append(
            {
                "instrument_id": 9001,
                "trade_date": td,
                "dominant_contract": "IF2506.CFX" if idx >= 28 else "IF2503.CFX",
                "futures_close": 3950.0 if is_roll else 3995.0,
                "futures_settle": 3950.0 if is_roll else 3995.0,
                "pre_settle": 3950.0 if is_roll else 3995.0,
                "spot_close": 4000.0,
                "basis": -50.0 if is_roll else -5.0,
                "basis_rate": -0.0125 if is_roll else -0.00125,
                "annualized_basis_rate": -0.05 if is_roll else -0.01,
                "is_roll_day": is_roll,
                "volume": 50_000.0,
                "open_interest": 80_000.0,
            }
        )

    writer.write_partition("eq_bar_daily", pl.DataFrame(eq_rows), partition_key="2025")
    writer.write_partition(
        "fut_index_basis_daily", pl.DataFrame(fut_rows), partition_key="2025"
    )
    return days, ref_store, cat_store, lake_root


@pytest.mark.unit
@pytest.mark.pit
def test_real_lake_auto_pit_joint_backtest_with_futures_and_risk_parity(
    tmp_path: Path,
) -> None:
    """Real lake + ReferenceStore end-to-end joint backtest with 0 persisted signals."""
    from ditto_data.lake.cache import LakeHotCache
    from ditto_data.lake.query_service import LakeQueryService
    from ditto_data.lake.reader import LakePartitionReader
    from ditto_features.panel.panel_builder import FactorPanelBuilder
    from ditto_strategy.specs.models import (
        AllocationRebalanceBlock,
        AlphaFactorTerm,
        AlphaRankingBlock,
        ExecutionAssumptionsBlock,
        RegimeExitBlock,
        StrategySpec,
        UniverseMaskBlock,
    )

    days, ref_store, cat_store, lake_root = _seed_joint_real_lake(tmp_path)
    state_root = tmp_path / "state"
    hot_cache = LakeHotCache(
        reader=LakePartitionReader(lake_root),
        catalog_store=cat_store,
    )
    lake_query = LakeQueryService(
        cache=hot_cache,
        reference_store=ref_store,
    )
    panel_builder = FactorPanelBuilder(
        lake_query=lake_query,
        reference_store=ref_store,
        catalog_store=MagicMock(),
    )
    validation = MagicMock()
    validation.compute_deflated_sharpe.return_value = SimpleNamespace(
        dsr=0.5, is_significant=False, observed_sharpe=0.5, expected_max_sharpe=0.0
    )
    dual_speed = DualSpeedBacktestService(
        panel_builder=panel_builder,
        validation=validation,
        state_root=state_root,
    )

    now = datetime(2025, 3, 1, tzinfo=UTC)

    def _spec(sid: str, iid: int) -> StrategySpec:
        return StrategySpec(
            strategy_id=sid,
            version=1,
            name=sid,
            description=f"targets {iid}",
            universe=UniverseMaskBlock(
                asset_class="stock",
                instrument_ids=(iid,),
                exclude_st=False,
                exclude_suspended=False,
                min_listing_days=0,
                min_adv_20d=0.0,
            ),
            alpha=AlphaRankingBlock(
                factors=(
                    AlphaFactorTerm(
                        name="c", expression="eq.close", weight=1.0, direction="desc"
                    ),
                ),
                top_k=1,
            ),
            regime=RegimeExitBlock(),
            allocation=AllocationRebalanceBlock(
                allocation_method="equal_weight",
                rebalance_freq="weekly",
                max_single_weight=1.0,
            ),
            execution=ExecutionAssumptionsBlock(),
            state="active",
            created_at=now,
            updated_at=now,
        )

    specs_map = {"s_low": _spec("s_low", 1001), "s_high": _spec("s_high", 1002)}
    strat_store = MagicMock()
    strat_store.get.side_effect = lambda sid, version=None: specs_map.get(sid)
    strat_store.get_active.side_effect = specs_map.get

    strat_svc = StrategyService(store=strat_store, dual_speed=dual_speed)
    pf = StrategyPortfolio(
        portfolio_id="pf-joint-real",
        name="Joint Real Lake",
        weighting_mode="risk_parity",
        rebalance_sync_mode="unified",
        status="active",
        members=(
            StrategyPortfolioMember(strategy_id="s_low", enabled=True),
            StrategyPortfolioMember(strategy_id="s_high", enabled=True),
        ),
        created_at=now,
        updated_at=now,
    )
    pf_store = MagicMock()
    pf_store.get.return_value = pf
    empty_signals = MagicMock()
    empty_signals.list_for_strategy_range.return_value = []

    svc = StrategyPortfolioService(
        StrategyPortfolioDeps(
            portfolio_store=pf_store,
            strategy_store=strat_store,
            signal_store=empty_signals,
            reference_store=ref_store,
            lake_query=lake_query,
            strategy_v3_service=strat_svc,
            wave2_automation=MagicMock(),
        )
    )
    res = svc.simulate_joint_cash_backtest(
        "pf-joint-real",
        JointCashSimulationInput(
            start_date=days[15],
            end_date=days[-1],
            as_of_date=days[-1],
            initial_cash_cny=2_000_000.0,
            enable_gc001=True,
            hedge_product="IF",
            target_beta=0.0,
        ),
    )
    assert res.signal_source == "pit_generated"
    assert res.netted_order_count >= 2
    assert res.member_weights["s_low"] > 0.65
    assert res.peak_locked_futures_margin_cny > 100_000.0
    assert res.futures_roll_count == 1
    assert res.futures_roll_basis_spread_cny > 10_000.0
    assert res.futures_roll_cost_cny > 0.0


@pytest.mark.unit
def test_pit_target_schedule_regime_gates_and_defensive_asset() -> None:
    """Cover defensive_cash, april_small_cap_empty, benchmark MA & defensive asset."""
    from ditto_application.processes.execution._pit_target_schedule import (
        format_pit_weight_schedule,
        select_pit_signal_rows,
    )
    from ditto_backtest.vectorized.models import VectorizedBacktestConfig

    dates = ("2025-03-31", "2025-04-01", "2025-04-02", "2025-05-06")
    close = np.array(
        [[10.0, 100.0], [10.0, 100.0], [10.0, 100.0], [10.0, 100.0]],
        dtype=np.float64,
    )
    zeros = np.zeros_like(close, dtype=bool)
    ones = np.ones_like(close, dtype=np.float64)
    panel = VectorizedMarketPanel(
        dates=dates,
        instrument_ids=(101, 511010),
        open=close,
        close=close,
        vwap=close,
        is_suspended=zeros,
        is_one_word_limit=zeros,
        is_limit_up=zeros,
        is_limit_down=zeros,
        adv_20d=ones * 1e7,
        volatility_20d=ones * 0.02,
        benchmark_close=np.array([100.0, 90.0, 80.0, 110.0], dtype=np.float64),
    )
    weights = np.array([[1.0, 0.0]] * 4, dtype=np.float64)

    # 1. april_small_cap_empty redirects April rows to defensive asset 511010
    cfg_april = VectorizedBacktestConfig(
        rebalance_freq="daily",
        april_small_cap_empty=True,
        defensive_asset_instrument_id=511010,
        cash_target=0.05,
    )
    active, exec_map = select_pit_signal_rows(
        dates,
        start_iso="2025-04-01",
        cutoff_iso="2025-05-06",
        cfg=cfg_april,
        rebalance_dates_override=None,
    )
    assert bool(active.any())
    sched_april = format_pit_weight_schedule(
        vec_panel=panel, weights_mat=weights, exec_for_sig=exec_map, cfg=cfg_april
    )
    assert sched_april["2025-04-01"] == {511010: pytest.approx(0.95)}
    assert sched_april["2025-05-06"] == {101: pytest.approx(1.0)}

    # 2. defensive_cash forces all dates to cash (empty target when no defensive asset)
    cfg_cash = VectorizedBacktestConfig(
        rebalance_freq="daily",
        macro_regime_filter="defensive_cash",
    )
    sched_cash = format_pit_weight_schedule(
        vec_panel=panel, weights_mat=weights, exec_for_sig=exec_map, cfg=cfg_cash
    )
    assert all(len(v) == 0 for v in sched_cash.values())


@pytest.mark.unit
@pytest.mark.pit
def test_joint_backtest_loader_corp_action_dedup_etf_bars_and_hybrid() -> None:
    """Cover corporate action revision dedup/cancel, ETF bars, and hybrid provenance."""
    from ditto_application.processes.strategy._joint_backtest_loader import (
        SleeveTargetLoadRequest,
        collect_or_generate_sleeve_targets,
        load_active_corporate_actions,
        load_unadjusted_bars_and_microstructures,
        resolve_futures_hedge_config,
    )
    from ditto_kernel.query_clock import QueryClock
    from ditto_strategy.specs.models import (
        AllocationRebalanceBlock,
        AlphaFactorTerm,
        AlphaRankingBlock,
        ExecutionAssumptionsBlock,
        RegimeExitBlock,
        StrategySpec,
        UniverseMaskBlock,
    )

    clock = QueryClock(as_of_date=date(2025, 6, 10), phase="POST_CLOSE")
    lake_query = MagicMock()
    lake_query.query_active_events.side_effect = lambda ds, **_: (
        pl.DataFrame(
            {
                "instrument_id": [101, 101, 102, 102],
                "ex_date": [
                    date(2025, 6, 5),
                    date(2025, 6, 5),
                    date(2025, 6, 6),
                    date(2025, 6, 6),
                ],
                "available_date": [
                    date(2025, 6, 1),
                    date(2025, 6, 3),
                    date(2025, 6, 1),
                    date(2025, 6, 4),
                ],
                "superseded_date": [date(2025, 6, 3), None, None, None],
                "stage": ["实施", "实施", "实施", "实施"],
                "is_cancelled": [False, False, False, True],
                "cash_div_per_share_pretax": [0.5, 1.2, 2.0, 0.0],
                "bonus_share_ratio": [0.0, 0.2, 0.0, 0.0],
                "transfer_share_ratio": [0.0, 0.1, 0.0, 0.0],
            }
        )
        if ds == "corp_dividend_events"
        else pl.DataFrame(
            {
                "instrument_id": [510300],
                "ex_date": [date(2025, 6, 5)],
                "available_date": [date(2025, 6, 2)],
                "stage": [None],
                "is_cancelled": [False],
                "cash_div_per_unit": [0.08],
            }
        )
    )
    actions = load_active_corporate_actions(
        instrument_ids={101, 102, 510300},
        clock=clock,
        start_date=date(2025, 6, 1),
        cutoff=date(2025, 6, 10),
        lake_query=lake_query,
    )
    # 101 keeps latest revision (1.2 cash, 0.3 share_ratio); 102 is cancelled!
    assert "2025-06-06" not in actions
    by_iid = {a.instrument_id: a for a in actions["2025-06-05"]}
    assert by_iid[101].cash_div_per_share == pytest.approx(1.2)
    assert by_iid[101].share_ratio == pytest.approx(0.3)
    assert by_iid[510300].cash_div_per_share == pytest.approx(0.08)

    # Suspended bar with null close falls back to pre_close; ETF bar infers ETF class
    lake_query.query.side_effect = lambda ds, **_: (
        pl.DataFrame(
            {
                "instrument_id": [101],
                "trade_date": [date(2025, 6, 5)],
                "open": [None],
                "close": [None],
                "pre_close": [15.5],
                "is_suspended": [True],
            }
        )
        if ds == "eq_bar_daily"
        else pl.DataFrame(
            {
                "instrument_id": [510300],
                "trade_date": [date(2025, 6, 5)],
                "open": [4.0],
                "close": [4.05],
                "is_suspended": [False],
            }
        )
    )
    ref_store = MagicMock()
    ref_store.get_instrument.return_value = None
    ref_store.get_futures_product.return_value = None
    ref_store.list_trading_days.return_value = [date(2025, 6, 5), date(2025, 6, 6)]
    ref_store.next_trading_day.return_value = date(2025, 6, 6)
    mkt = load_unadjusted_bars_and_microstructures(
        instrument_ids={101, 510300},
        clock=clock,
        start_date=date(2025, 6, 1),
        cutoff=date(2025, 6, 10),
        lake_query=lake_query,
        reference_store=ref_store,
    )
    assert mkt.bars_by_date["2025-06-05"][101].is_suspended is True
    assert mkt.bars_by_date["2025-06-05"][101].close == pytest.approx(15.5)
    assert mkt.microstructures[510300].asset_class == "etf"

    # Hybrid provenance (s1 persisted, s2 PIT-generated) + margin_ratio_override clamp
    now = datetime(2025, 6, 1, tzinfo=UTC)
    spec_s2 = StrategySpec(
        strategy_id="s2",
        version=1,
        name="s2",
        description="gen",
        universe=UniverseMaskBlock(),
        alpha=AlphaRankingBlock(
            factors=(AlphaFactorTerm(name="c", expression="eq.close"),), top_k=1
        ),
        regime=RegimeExitBlock(),
        allocation=AllocationRebalanceBlock(rebalance_freq="daily"),
        execution=ExecutionAssumptionsBlock(),
        state="active",
        created_at=now,
        updated_at=now,
    )
    sig_store = MagicMock()
    sig_store.list_for_strategy_range.side_effect = lambda sid, **_: (
        [
            SimpleNamespace(
                signal_date=date(2025, 6, 5),
                items=(SimpleNamespace(instrument_id=101, target_weight=0.5),),
            )
        ]
        if sid == "s1"
        else []
    )
    strat_store = MagicMock()
    strat_store.get_active.side_effect = lambda sid: spec_s2 if sid == "s2" else None
    strat_store.get.return_value = None
    strat_svc = MagicMock()
    strat_svc.generate_pit_target_weights.return_value = {"2025-06-06": {510300: 0.7}}

    loaded = collect_or_generate_sleeve_targets(
        SleeveTargetLoadRequest(
            strategy_ids=("s1", "s2"),
            rebalance_sync_mode="unified",
            start_date=date(2025, 6, 5),
            cutoff=date(2025, 6, 6),
            effective_as_of=date(2025, 6, 6),
            signal_store=sig_store,
            strategy_store=strat_store,
            strategy_service=strat_svc,
            reference_store=ref_store,
        )
    )
    assert loaded.signal_source == "hybrid"
    assert loaded.instrument_ids == {101, 510300}

    fut_cfg, fut_iid = resolve_futures_hedge_config(
        product="IC",
        target_beta=0.0,
        margin_ratio_override=0.09,
        reference_store=ref_store,
    )
    assert fut_iid is None
    assert fut_cfg.margin_ratio == pytest.approx(0.09)
    assert fut_cfg.maintenance_margin_ratio == pytest.approx(0.06)
