"""Unit tests for A4B joint-cash orchestration, draft CRUD & trial dedup."""

from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import MagicMock

import polars as pl
import pytest
from ditto_application.exceptions import (
    AppCommandError,
    AppNotFoundError,
    AppValidationError,
)
from ditto_application.processes.execution.dual_speed_backtest import (
    DualSpeedBacktestService,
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
            "ts_code": ["IF2603.CFX", "IF2603.CFX", "IC2603.CFX"],
            "futures_close": [3800.0, 3810.0, 5200.0],
            "spot_close": [3810.0, 3825.0, 5220.0],
            "annualized_basis_rate": [-0.02, -0.02, -0.04],
        }
    )

    lake_query = MagicMock()
    lake_query.query.side_effect = lambda dataset_key, **_: (
        eq_df
        if dataset_key == "equity_daily"
        else (fut_df if dataset_key == "index_futures_basis" else pl.DataFrame())
    )

    svc = StrategyPortfolioService(
        StrategyPortfolioDeps(
            portfolio_store=portfolio_store,
            strategy_store=MagicMock(),
            signal_store=signal_store,
            control_store=MagicMock(),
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
        control_store=MagicMock(),
    )
    with pytest.raises(AppCommandError, match="does not support watched screener"):
        screener_no_del.delete_watched_filter("sc-1")

    sc_store = MagicMock()
    screener_svc = ScreenerV2Service(
        screener_store=sc_store,
        strategy_store=store,
        panel_builder=MagicMock(),
        control_store=MagicMock(),
    )
    sc_store.delete_watched_filter.return_value = False
    with pytest.raises(AppNotFoundError, match="watched screener not found"):
        screener_svc.delete_watched_filter("missing")
    sc_store.delete_watched_filter.return_value = True
    assert screener_svc.delete_watched_filter("sc-1") is True


@pytest.mark.unit
def test_dual_speed_backtest_trial_dedup_persistence(tmp_path: Path) -> None:
    """Verify trial dedup keys survive restart and handle corrupt/non-list files."""
    dedup_file = tmp_path / "trial_dedup_keys.json"
    control_store = SimpleNamespace(state_root=tmp_path)

    dedup_file.write_text("{corrupt json", encoding="utf-8")
    svc = DualSpeedBacktestService(
        panel_builder=MagicMock(),
        control_store=cast(Any, control_store),
        validation=MagicMock(),
    )
    assert svc._recorded_trial_keys == set()

    dedup_file.write_text('{"not": "a list"}', encoding="utf-8")
    assert svc._load_persisted_trial_keys() == set()

    svc._recorded_trial_keys.add("fam\x00hash\x002026-01-01\x002026-06-01")
    svc._persist_trial_keys()
    assert svc._load_persisted_trial_keys() == {
        "fam\x00hash\x002026-01-01\x002026-06-01"
    }
