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
from ditto_application.processes.ingestion.wave_scheduler import (
    DataLakeWaveScheduler,
    WaveTaskPayload,
)
from ditto_application.processes.strategy_v3.portfolio_service import (
    JointCashSimulationInput,
    StrategyPortfolioDeps,
    StrategyPortfolioService,
)
from ditto_application.processes.strategy_v3.service import (
    ScreenerV2Service,
    StrategyV3Service,
)
from ditto_backtest.vectorized.models import VectorizedMarketPanel
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.reference.store import ReferenceStore
from ditto_strategy.spec_v3.lifecycle import StrategyLifecycleError
from ditto_strategy.spec_v3.portfolio_store import (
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
        if dataset_key == "eq_bars_daily"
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
    svc_no_del = StrategyV3Service(
        store=cast(Any, store_without_delete),
        dual_speed=MagicMock(),
    )
    with pytest.raises(AppCommandError, match="does not support draft deletion"):
        svc_no_del.delete_draft("s1")

    store = MagicMock()
    svc = StrategyV3Service(store=store, dual_speed=MagicMock())
    store.delete_draft_strategy.side_effect = StrategyLifecycleError("not draft")
    with pytest.raises(AppCommandError, match="not draft"):
        svc.delete_draft("s1")

    store.delete_draft_strategy.side_effect = None
    store.delete_draft_strategy.return_value = False
    with pytest.raises(AppNotFoundError, match="strategy v3 not found"):
        svc.delete_draft("missing")

    store.delete_draft_strategy.return_value = True
    assert svc.delete_draft("draft-1") is True

    screener_no_del = ScreenerV2Service(
        screener_store=cast(Any, SimpleNamespace()),
        strategy_store=store,
        panel_builder=MagicMock(),
        reference_store=MagicMock(),
    )
    with pytest.raises(AppCommandError, match="does not support watched screener"):
        screener_no_del.delete_watched_filter("sc-1")

    sc_store = MagicMock()
    screener_svc = ScreenerV2Service(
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
    """Verify trial dedup keys survive restart and handle corrupt/non-list files."""
    dedup_file = tmp_path / "workstation" / "trial_dedup_keys.json"
    dedup_file.parent.mkdir(parents=True, exist_ok=True)

    dedup_file.write_text("{corrupt json", encoding="utf-8")
    svc = DualSpeedBacktestService(
        panel_builder=MagicMock(),
        validation=MagicMock(),
        state_root=tmp_path,
    )
    assert svc._recorded_trial_keys == set()

    dedup_file.write_text('{"not": "a list"}', encoding="utf-8")
    assert svc._load_persisted_trial_keys() == set()

    svc._recorded_trial_keys.add("fam\x00hash\x002026-01-01\x002026-06-01")
    svc._persist_trial_keys()
    assert svc._load_persisted_trial_keys() == {
        "fam\x00hash\x002026-01-01\x002026-06-01"
    }

    # Concurrent workers persisting disjoint trial keys merge atomically under flock
    svc_a = DualSpeedBacktestService(
        panel_builder=MagicMock(),
        validation=MagicMock(),
        state_root=tmp_path,
    )
    svc_b = DualSpeedBacktestService(
        panel_builder=MagicMock(),
        validation=MagicMock(),
        state_root=tmp_path,
    )
    barrier = threading.Barrier(2)

    def _worker(instance: DualSpeedBacktestService, prefix: str) -> None:
        barrier.wait()
        for idx in range(10):
            instance._recorded_trial_keys.add(f"{prefix}\x00{idx}")
            instance._persist_trial_keys()

    t1 = threading.Thread(target=_worker, args=(svc_a, "worker_a"))
    t2 = threading.Thread(target=_worker, args=(svc_b, "worker_b"))
    t1.start()
    t2.start()
    t1.join(timeout=10.0)
    t2.join(timeout=10.0)

    persisted = svc._load_persisted_trial_keys()
    for idx in range(10):
        assert f"worker_a\x00{idx}" in persisted
        assert f"worker_b\x00{idx}" in persisted


@pytest.mark.unit
@pytest.mark.pit
def test_joint_cash_service_uses_intended_trade_date_and_split_adjusted_prices() -> (
    None
):
    """Key targets by intended_trade_date and multiply close * adj_factor."""
    portfolio = _make_portfolio()
    portfolio_store = MagicMock()
    portfolio_store.get.return_value = portfolio

    # Signal generated on 2026-06-01 EOD executes on intended_trade_date 2026-06-02.
    # On 2026-06-03 stock 101 undergoes a 2:1 split (close 20->10, adj_factor 1.0->2.0).
    signal_store = MagicMock()
    signal_store.list_for_strategy_range.side_effect = lambda strategy_id, **_kw: [
        SimpleNamespace(
            signal_date=date(2026, 6, 1),
            intended_trade_date=date(2026, 6, 2),
            items=(SimpleNamespace(instrument_id=101, target_weight=1.0),),
        )
    ]

    lake_query = MagicMock()

    def _query(dataset_key: str, **_kwargs: Any) -> pl.DataFrame:
        if dataset_key == "eq_bars_daily":
            return pl.DataFrame(
                {
                    "trade_date": [
                        date(2026, 6, 1),
                        date(2026, 6, 2),
                        date(2026, 6, 3),
                    ],
                    "instrument_id": [101, 101, 101],
                    "close": [10.0, 20.0, 10.0],
                    "adj_factor": [1.0, 1.0, 2.0],
                }
            )
        return pl.DataFrame()

    lake_query.query.side_effect = _query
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
            start_date=date(2026, 6, 1),
            end_date=date(2026, 6, 3),
            as_of_date=date(2026, 6, 3),
            commission_rate=0.0,
            slippage_bps=0.0,
        ),
    )
    # If targets had leaked onto 2026-06-01 (close 10->20), NAV would jump +100%;
    # if unadjusted close were used on 2026-06-03 (20->10), NAV would crash -50%.
    # With intended_trade_date=2026-06-02 and adj_close=20.0 on both 06-02 and 06-03,
    # NAV stays flat (~1.00)!
    assert res.netted_nav_series[-1][1] == pytest.approx(1.0, abs=0.02)


@pytest.mark.unit
def test_wave2_trailing_stop_fails_closed_on_missing_adj_factor() -> None:
    """_load_peak_and_latest_closes skips rows with null or <=0 adj_factor."""
    lake_query = MagicMock()

    def _query(dataset_key: str, **_kwargs: Any) -> pl.DataFrame:
        if dataset_key == "eq_bars_daily":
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
                    "index_code": ["000300.SH"],
                    "trade_date": [target_date],
                    "market": ["CN"],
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
        task_handlers={"idx_bars_daily": _fetch_index_daily},
    )
    outcome = scheduler.run_date_range(
        "idx_bars_daily",
        start_date=date(2026, 6, 5),
        end_date=date(2026, 6, 8),
    )
    assert called_dates == [date(2026, 6, 5), date(2026, 6, 8)]
    assert outcome.status == "success"
    assert outcome.rows_written == 2
