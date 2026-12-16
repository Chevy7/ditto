"""Integration & PIT tests for Track 1, Track 2 & Wave 2 N4B defense features."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import polars as pl
import pytest
from ditto_analysis.validation.cscv_pbo import compute_cscv_pbo
from ditto_analysis.validation.deflated_sharpe import compute_deflated_sharpe
from ditto_analysis.validation.walk_forward import (
    WalkForwardFoldMetrics,
    build_walk_forward_splits,
    summarize_walk_forward,
)
from ditto_application.factor_engine.panel_builder import FactorPanelBuilder
from ditto_application.lake_market import LakeMarketReader
from ditto_application.processes.execution.backtest_process import (
    BacktestServiceOptions,
)
from ditto_application.processes.execution.dual_speed_backtest import (
    DualSpeedBacktestService,
    DualSpeedScreenConfig,
    FastScreenRequest,
)
from ditto_application.processes.execution.operate_paper_session import (
    OperatePaperSession,
)
from ditto_application.processes.execution.wave2_signal_automation import (
    Wave2AutomationStores,
    Wave2EodSignalAutomation,
)
from ditto_application.processes.strategy_v3.track2_runner import (
    Track2V3RunRequest,
    run_strategy_v3_track2,
)
from ditto_application.validation_contracts import (
    CscvPboView,
    DeflatedSharpeView,
    WalkForwardFoldSpec,
    WalkForwardSplitView,
    WalkForwardSummaryView,
    WalkForwardVerificationStatus,
)
from ditto_data.lake.cache import LakeHotCache
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.state.control_store import InstrumentMasterRow, StateControlStore
from ditto_execution.di.storage import initialize_execution_storage
from ditto_execution.paper.sqlite_store import SqlitePaperSessionStore
from ditto_execution.storage.sqlite.account_journal import SqliteAccountEventJournal
from ditto_kernel.query_clock import QueryClock
from ditto_platform.foundation import SQLiteClient, SQLitePool
from ditto_risk.kill_switch import KillSwitchLevel, KillSwitchPolicy
from ditto_strategy.spec_v3 import (
    AllocationRebalanceBlock,
    AlphaFactorTerm,
    AlphaRankingBlock,
    ExecutionAssumptionsBlock,
    RegimeExitBlock,
    SQLiteEodSignalV3Store,
    SQLiteStrategySpecV3Store,
    StrategySpecV3,
    UniverseMaskBlock,
    activate_strategy,
)

_NOW = datetime(2025, 6, 1, 16, 0, tzinfo=UTC)
_DEF_ETF_ID = 9001


@dataclass(frozen=True, slots=True)
class _WalkForwardSummaryAdapter:
    folds: tuple[WalkForwardFoldSpec, ...]
    oos_sharpe_mean: float
    oos_sharpe_median: float
    oos_positive_fold_ratio: float
    is_oos_sharpe_ratio: float
    combined_oos_return_pct: float
    combined_oos_sharpe: float
    verification_status: WalkForwardVerificationStatus = "verified"
    required_min_days: int | None = None
    observed_days: int | None = None


class _ValidationAdapter:
    def compute_deflated_sharpe(
        self,
        daily_returns: Sequence[float],
        *,
        n_trials: int = 1,
        trial_sharpes: Sequence[float] = (),
    ) -> DeflatedSharpeView:
        return compute_deflated_sharpe(
            daily_returns, n_trials=n_trials, trial_sharpes=trial_sharpes
        )

    def compute_cscv_pbo(
        self,
        trial_returns: Sequence[Sequence[float]],
        *,
        n_partitions: int = 8,
    ) -> CscvPboView:
        return compute_cscv_pbo(trial_returns, n_partitions=n_partitions)

    def build_walk_forward_splits(
        self,
        dates: Sequence[str],
        *,
        train_days: int,
        test_days: int,
        step_days: int | None = None,
        purge_days: int = 5,
        embargo_days: int = 5,
        expanding: bool = False,
    ) -> tuple[WalkForwardSplitView, ...]:
        return build_walk_forward_splits(
            dates,
            train_days=train_days,
            test_days=test_days,
            step_days=step_days,
            purge_days=purge_days,
            embargo_days=embargo_days,
            expanding=expanding,
        )

    def summarize_walk_forward(
        self,
        folds: Sequence[WalkForwardFoldSpec],
        *,
        combined_oos_daily_returns: Sequence[float],
        required_min_days: int | None = None,
        observed_days: int | None = None,
    ) -> WalkForwardSummaryView:
        converted = [
            WalkForwardFoldMetrics(
                fold_index=f.fold_index,
                train_start=f.train_start,
                train_end=f.train_end,
                test_start=f.test_start,
                test_end=f.test_end,
                in_sample_sharpe=f.in_sample_sharpe,
                out_of_sample_sharpe=f.out_of_sample_sharpe,
                out_of_sample_annual_return_pct=f.out_of_sample_annual_return_pct,
                out_of_sample_max_drawdown_pct=f.out_of_sample_max_drawdown_pct,
                best_params=f.best_params,
            )
            for f in folds
        ]
        summary = summarize_walk_forward(
            converted,
            combined_oos_daily_returns=combined_oos_daily_returns,
            required_min_days=required_min_days,
            observed_days=observed_days,
        )
        return _WalkForwardSummaryAdapter(
            folds=tuple(folds),
            oos_sharpe_mean=summary.oos_sharpe_mean,
            oos_sharpe_median=summary.oos_sharpe_median,
            oos_positive_fold_ratio=summary.oos_positive_fold_ratio,
            is_oos_sharpe_ratio=summary.is_oos_sharpe_ratio,
            combined_oos_return_pct=summary.combined_oos_return_pct,
            combined_oos_sharpe=summary.combined_oos_sharpe,
            verification_status=summary.verification_status,
            required_min_days=summary.required_min_days,
            observed_days=summary.observed_days,
        )


def _trading_days(start: date, count: int) -> list[date]:
    out: list[date] = []
    cur = start
    while len(out) < count:
        if cur.weekday() < 5:
            out.append(cur)
        cur += timedelta(days=1)
    return out


@dataclass
class _LakeFixture:
    days: list[date]
    store: StateControlStore
    lake_query: LakeQueryService
    lake_market: LakeMarketReader
    panel_builder: FactorPanelBuilder
    dual_speed: DualSpeedBacktestService
    wave2: Wave2EodSignalAutomation
    strategy_store: SQLiteStrategySpecV3Store
    signal_store: SQLiteEodSignalV3Store
    pools: list[SQLitePool]

    def close(self) -> None:
        for pool in self.pools:
            pool.close_all()


def _equity_daily_return(
    *,
    i: int,
    idx: int,
    d: date,
    mode: str,
    mutate_after_date: date | None,
) -> float:
    if mutate_after_date is not None and d > mutate_after_date:
        ret = 0.08 if i % 2 == 0 else -0.08
    elif mode == "hwm_pullback":
        ret = 0.012 + 0.001 * i if idx <= 38 else (-0.055 if idx <= 41 else -0.025)
    elif mode == "high_vol":
        ret = (0.035 if idx % 2 == 0 else -0.032) + 0.001 * i
    elif d.month == 4:
        ret = -0.005
    elif d.month == 5:
        ret = 0.008 + 0.001 * i
    else:
        ret = 0.003 + 0.001 * i
    return ret


def _build_fixture_rows(
    days: list[date],
    *,
    mode: str,
    mutate_after_date: date | None,
) -> tuple[
    list[dict[str, object]],
    list[dict[str, object]],
    list[dict[str, object]],
    list[dict[str, object]],
]:
    eq_rows: list[dict[str, object]] = []
    basic_rows: list[dict[str, object]] = []
    ind_rows: list[dict[str, object]] = []
    etf_rows: list[dict[str, object]] = []

    for i in range(1, 5):
        px = 10.0 + i * 2.0
        for idx, d in enumerate(days):
            pre_close = round(px, 2)
            up_limit = round(pre_close * 1.10, 2)
            down_limit = round(pre_close * 0.90, 2)
            ret = _equity_daily_return(
                i=i, idx=idx, d=d, mode=mode, mutate_after_date=mutate_after_date
            )
            close = round(
                max(1.0, min(up_limit, max(down_limit, pre_close * (1.0 + ret)))), 2
            )
            open_p = round(
                max(down_limit, min(up_limit, pre_close * (1.0 + ret * 0.3))), 2
            )
            high = min(up_limit, round(max(open_p, close) * 1.006, 2))
            low = max(down_limit, round(min(open_p, close) * 0.994, 2))
            vol = 3_000_000.0
            eq_rows.append(
                {
                    "instrument_id": i,
                    "ts_code": f"60000{i}.SH",
                    "board": "MAIN",
                    "trade_date": d,
                    "open": open_p,
                    "high": high,
                    "low": low,
                    "close": close,
                    "pre_close": pre_close,
                    "volume": vol,
                    "amount": round(close * vol, 2),
                    "adj_factor": 1.0,
                    "adj_status": "complete",
                    "limit_rule": "10pct",
                    "pct_chg": (close / pre_close - 1.0) * 100.0,
                    "up_limit": up_limit,
                    "down_limit": down_limit,
                    "is_suspended": False,
                    "is_st": False,
                    "is_limit_up": False,
                    "is_limit_down": False,
                    "is_one_word_limit": False,
                    "circ_mv": 5_000_000_000.0 * i,
                    "total_mv": 6_000_000_000.0 * i,
                    "pe_ttm": 15.0,
                    "pb": 2.0,
                    "turnover_rate": 1.5,
                    "source": "test",
                }
            )
            basic_rows.append(
                {
                    "instrument_id": i,
                    "trade_date": d,
                    "ts_code": f"60000{i}.SH",
                    "pe": 15.0,
                    "pe_ttm": 15.0,
                    "pb": 2.0,
                    "ps": 1.5,
                    "ps_ttm": 1.5,
                    "dv_ratio": 1.0,
                    "dv_ttm": 1.0,
                    "total_mv": 6_000_000_000.0 * i,
                    "circ_mv": 5_000_000_000.0 * i,
                    "free_share": 100_000_000.0,
                    "turnover_rate_f": 1.5,
                    "volume_ratio": 1.0,
                }
            )
            px = close
        ind_rows.append(
            {
                "instrument_id": i,
                "ts_code": f"60000{i}.SH",
                "industry_code": "SW_ELEC" if i <= 3 else "SW_BANK",
                "industry_name": "电子" if i <= 3 else "银行",
                "effective_from": date(2020, 1, 1),
                "effective_to": None,
            }
        )

    etf_px = 100.0
    for d in days:
        pre_c = round(etf_px, 3)
        if mutate_after_date is not None and d > mutate_after_date:
            etf_ret = -0.05
        elif d.month == 4:
            etf_ret = 0.003
        else:
            etf_ret = 0.0004
        c = round(pre_c * (1.0 + etf_ret), 3)
        o = round(pre_c * (1.0 + etf_ret * 0.5), 3)
        etf_rows.append(
            {
                "instrument_id": _DEF_ETF_ID,
                "ts_code": "511010.SH",
                "trade_date": d,
                "open": o,
                "high": round(max(o, c) * 1.001, 3),
                "low": round(min(o, c) * 0.999, 3),
                "close": c,
                "pre_close": pre_c,
                "volume": 5_000_000.0,
                "amount": round(c * 5_000_000.0, 2),
                "fund_adj": 1.0,
                "adj_status": "complete",
                "etf_category": "bond",
                "limit_pct": 0.10,
                "settlement_cycle": 0,
                "unit_nav": c,
                "accum_nav": c,
                "nav_as_of_date": d,
                "nav_premium_rate": 0.0,
                "lagged_premium_rate": 0.0,
                "nav_available_date": d,
                "fund_share": 1_000_000.0,
                "share_change_1d": 0.0,
                "est_net_flow_cny": 0.0,
                "share_as_of_date": d - timedelta(days=1),
                "source": "test",
            }
        )
        etf_px = c
    return eq_rows, basic_rows, ind_rows, etf_rows


def _seed_cross_asset_lake(
    tmp_path: Path,
    *,
    start: date = date(2025, 2, 10),
    num_days: int = 75,
    mode: str = "april_defensive",
    mutate_after_date: date | None = None,
    kill_switch_policy: KillSwitchPolicy | None = None,
) -> _LakeFixture:
    state_dir = tmp_path / "state"
    lake_dir = tmp_path / "lake"
    store = StateControlStore(state_dir)
    writer = LakePartitionWriter(lake_root=lake_dir, control_store=store)
    reader = LakePartitionReader(lake_root=lake_dir)
    cache = LakeHotCache(reader=reader, control_store=store)
    lake_query = LakeQueryService(cache=cache, control_store=store)
    lake_market = LakeMarketReader(lake_query=lake_query, control_store=store)

    days = _trading_days(start, num_days)
    open_set = set(days)
    cal_rows: list[tuple[date, bool]] = []
    cur = days[0]
    while cur <= days[-1]:
        cal_rows.append((cur, cur in open_set))
        cur += timedelta(days=1)
    store.upsert_trading_calendar("SSE", cal_rows)

    masters = [
        InstrumentMasterRow(
            instrument_id=i,
            ts_code=f"60000{i}.SH",
            ticker=f"60000{i}",
            name=f"Stock{i}",
            asset_class="stock",
            exchange="SSE",
            board="MAIN",
            list_date=date(2020, 1, 1),
            is_active=True,
        )
        for i in range(1, 5)
    ]
    masters.append(
        InstrumentMasterRow(
            instrument_id=_DEF_ETF_ID,
            ts_code="511010.SH",
            ticker="511010",
            name="国债ETF",
            asset_class="etf",
            exchange="SSE",
            board="MAIN",
            etf_category="bond",
            settlement_cycle=0,
            limit_pct=0.10,
            list_date=date(2020, 1, 1),
            is_active=True,
        )
    )
    store.upsert_instruments(masters)

    eq_rows, basic_rows, ind_rows, etf_rows = _build_fixture_rows(
        days, mode=mode, mutate_after_date=mutate_after_date
    )
    writer.write_partition("equity_daily", pl.DataFrame(eq_rows), partition_key="2025")
    writer.write_partition(
        "equity_daily_basic", pl.DataFrame(basic_rows), partition_key="2025"
    )
    writer.write_partition(
        "ref_industry_member", pl.DataFrame(ind_rows), partition_key="all"
    )
    writer.write_partition("etf_daily", pl.DataFrame(etf_rows), partition_key="2025")

    panel_builder = FactorPanelBuilder(lake_query=lake_query, control_store=store)
    dual_speed = DualSpeedBacktestService(
        panel_builder=panel_builder,
        control_store=store,
        validation=_ValidationAdapter(),
    )
    strat_pool = SQLitePool(str(tmp_path / "metadata.sqlite"))
    trading_pool = SQLitePool(str(tmp_path / "trading.sqlite"))
    strategy_store = SQLiteStrategySpecV3Store(strat_pool)
    strategy_store.init_schema()
    signal_store = SQLiteEodSignalV3Store(strat_pool)
    signal_store.init_schema()
    initialize_execution_storage(trading_pool)
    account_journal = SqliteAccountEventJournal(SQLiteClient(trading_pool))
    paper_store = SqlitePaperSessionStore(SQLiteClient(trading_pool))
    operate_paper = OperatePaperSession(
        store=paper_store,
        account_journal=account_journal,
    )
    wave2 = Wave2EodSignalAutomation(
        stores=Wave2AutomationStores(
            strategy_store=strategy_store,
            signal_store=signal_store,
            control_store=store,
            paper_store=paper_store,
            account_journal=account_journal,
        ),
        panel_builder=panel_builder,
        lake_query=lake_query,
        operate_paper=operate_paper,
        kill_switch_policy=kill_switch_policy,
        clock_fn=lambda: _NOW,
    )
    return _LakeFixture(
        days=days,
        store=store,
        lake_query=lake_query,
        lake_market=lake_market,
        panel_builder=panel_builder,
        dual_speed=dual_speed,
        wave2=wave2,
        strategy_store=strategy_store,
        signal_store=signal_store,
        pools=[strat_pool, trading_pool],
    )


def _make_spec(
    strategy_id: str,
    *,
    regime: RegimeExitBlock | None = None,
    allocation: AllocationRebalanceBlock | None = None,
) -> StrategySpecV3:
    draft = StrategySpecV3(
        strategy_id=strategy_id,
        version=1,
        name=strategy_id,
        universe=UniverseMaskBlock(
            asset_class="stock",
            min_listing_days=0,
            exclude_st=False,
            exclude_suspended=False,
            exclude_one_word_limit=False,
        ),
        alpha=AlphaRankingBlock(
            factors=(
                AlphaFactorTerm(name="mom5", expression="ts_pct_change(eq.close, 5)"),
            ),
            top_k=3,
        ),
        regime=regime if regime is not None else RegimeExitBlock(),
        allocation=(
            allocation
            if allocation is not None
            else AllocationRebalanceBlock(
                allocation_method="equal_weight",
                rebalance_freq="weekly",
                enter_rank=3,
                exit_rank=4,
                max_single_weight=0.50,
            )
        ),
        execution=ExecutionAssumptionsBlock(
            price_mode="next_open",
            commission_rate=0.0003,
            stamp_duty_rate=0.0005,
            base_slippage_bps=0.0,
            impact_model="none",
            max_adv_participation=1.0,
        ),
        created_at=_NOW,
        updated_at=_NOW,
    )
    return activate_strategy(draft, now=_NOW)


@pytest.mark.pit
def test_cross_asset_defensive_etf_switching_track1_track2_and_pit_sentinel(
    tmp_path: Path,
) -> None:
    """Track 1 & Track 2 switch stock -> defensive ETF in April and back in May."""
    fx = _seed_cross_asset_lake(tmp_path / "base", mode="april_defensive")
    try:
        start_d = fx.days[20]  # mid-March
        end_d = fx.days[-1]  # late May
        spec_cash = _make_spec(
            "strat-april-cash",
            regime=RegimeExitBlock(april_small_cap_empty=True),
        )
        spec_etf = _make_spec(
            "strat-april-etf",
            regime=RegimeExitBlock(
                april_small_cap_empty=True,
                defensive_asset_instrument_id=_DEF_ETF_ID,
            ),
        )

        # Track 1 comparison
        t1_cash = fx.dual_speed.run_fast_screen(
            FastScreenRequest(
                expression=spec_cash.alpha.composite_expression,
                clock=QueryClock.post_close(end_d),
                start_date=start_d,
                end_date=end_d,
                asset_class="stock",
                config=DualSpeedScreenConfig(
                    rebalance_freq="weekly",
                    top_k=3,
                    april_small_cap_empty=True,
                    max_single_weight=0.50,
                    impact_model="none",
                    base_slippage_bps=0.0,
                    max_adv_participation=1.0,
                ),
                record_trial=False,
            )
        )
        t1_etf = fx.dual_speed.run_fast_screen(
            FastScreenRequest(
                expression=spec_etf.alpha.composite_expression,
                clock=QueryClock.post_close(end_d),
                start_date=start_d,
                end_date=end_d,
                asset_class="stock",
                config=DualSpeedScreenConfig(
                    rebalance_freq="weekly",
                    top_k=3,
                    april_small_cap_empty=True,
                    defensive_asset_instrument_id=_DEF_ETF_ID,
                    max_single_weight=0.50,
                    impact_model="none",
                    base_slippage_bps=0.0,
                    max_adv_participation=1.0,
                ),
                record_trial=False,
            )
        )
        assert t1_etf.result.april_empty_days > 0
        assert t1_etf.result.nav[-1] > t1_cash.result.nav[-1] * 1.03

        # Track 2 comparison
        t2_cash = run_strategy_v3_track2(
            Track2V3RunRequest(
                spec=spec_cash,
                start_date=start_d,
                end_date=end_d,
                as_of_date=end_d,
                initial_cash=1_000_000.0,
            ),
            lake_market=fx.lake_market,
            dual_speed=fx.dual_speed,
            backtest_services=BacktestServiceOptions(),
        )
        t2_etf = run_strategy_v3_track2(
            Track2V3RunRequest(
                spec=spec_etf,
                start_date=start_d,
                end_date=end_d,
                as_of_date=end_d,
                initial_cash=1_000_000.0,
            ),
            lake_market=fx.lake_market,
            dual_speed=fx.dual_speed,
            backtest_services=BacktestServiceOptions(),
        )
        assert t2_etf.rule_triggers.april_empty_days > 0
        assert t2_etf.final_nav > t2_cash.final_nav * 1.03

        # PIT future-sentinel: mutate bars strictly after cutoff_d
        cutoff_d = fx.days[48]
        t2_cut_clean = run_strategy_v3_track2(
            Track2V3RunRequest(
                spec=spec_etf,
                start_date=start_d,
                end_date=cutoff_d,
                as_of_date=cutoff_d,
                initial_cash=1_000_000.0,
            ),
            lake_market=fx.lake_market,
            dual_speed=fx.dual_speed,
            backtest_services=BacktestServiceOptions(),
        )
        fx_mut = _seed_cross_asset_lake(
            tmp_path / "mut", mode="april_defensive", mutate_after_date=cutoff_d
        )
        try:
            t2_cut_mut = run_strategy_v3_track2(
                Track2V3RunRequest(
                    spec=spec_etf,
                    start_date=start_d,
                    end_date=cutoff_d,
                    as_of_date=cutoff_d,
                    initial_cash=1_000_000.0,
                ),
                lake_market=fx_mut.lake_market,
                dual_speed=fx_mut.dual_speed,
                backtest_services=BacktestServiceOptions(),
            )
            assert t2_cut_mut.final_nav == pytest.approx(
                t2_cut_clean.final_nav, rel=1e-12
            )
        finally:
            fx_mut.close()
    finally:
        fx.close()


def test_track2_hwm_atr_stops_cvxpy_and_industry_precheck(tmp_path: Path) -> None:
    """Track 2 verifies HWM stop, ATR stop, CVXPY allocation & SW L1 industry cap."""
    fx = _seed_cross_asset_lake(tmp_path / "hwm", mode="hwm_pullback")
    try:
        start_d = fx.days[20]
        end_d = fx.days[55]
        spec_no_stop = _make_spec(
            "strat-no-stop",
            allocation=AllocationRebalanceBlock(
                allocation_method="equal_weight",
                rebalance_freq="monthly",
                enter_rank=2,
                exit_rank=4,
                max_single_weight=0.50,
            ),
        )
        spec_hwm = _make_spec(
            "strat-hwm",
            regime=RegimeExitBlock(
                trailing_stop_mode="hwm_pct",
                trailing_stop_value=0.08,
            ),
            allocation=AllocationRebalanceBlock(
                allocation_method="equal_weight",
                rebalance_freq="monthly",
                enter_rank=2,
                exit_rank=4,
                max_single_weight=0.50,
            ),
        )
        spec_atr = _make_spec(
            "strat-atr",
            regime=RegimeExitBlock(
                trailing_stop_mode="atr_multiple",
                trailing_stop_value=2.0,
            ),
            allocation=AllocationRebalanceBlock(
                allocation_method="equal_weight",
                rebalance_freq="monthly",
                enter_rank=2,
                exit_rank=4,
                max_single_weight=0.50,
            ),
        )
        spec_cvx = _make_spec(
            "strat-cvxpy",
            allocation=AllocationRebalanceBlock(
                allocation_method="cvxpy_turnover_penalized",
                rebalance_freq="weekly",
                enter_rank=4,
                exit_rank=4,
                max_single_weight=0.45,
                max_industry_weight=0.55,
                turnover_penalty_lambda=0.005,
            ),
        )

        r_no_stop = run_strategy_v3_track2(
            Track2V3RunRequest(
                spec=spec_no_stop,
                start_date=start_d,
                end_date=end_d,
                as_of_date=end_d,
                initial_cash=1_000_000.0,
            ),
            lake_market=fx.lake_market,
            dual_speed=fx.dual_speed,
            backtest_services=BacktestServiceOptions(),
        )
        r_hwm = run_strategy_v3_track2(
            Track2V3RunRequest(
                spec=spec_hwm,
                start_date=start_d,
                end_date=end_d,
                as_of_date=end_d,
                initial_cash=1_000_000.0,
            ),
            lake_market=fx.lake_market,
            dual_speed=fx.dual_speed,
            backtest_services=BacktestServiceOptions(),
        )
        r_atr = run_strategy_v3_track2(
            Track2V3RunRequest(
                spec=spec_atr,
                start_date=start_d,
                end_date=end_d,
                as_of_date=end_d,
                initial_cash=1_000_000.0,
            ),
            lake_market=fx.lake_market,
            dual_speed=fx.dual_speed,
            backtest_services=BacktestServiceOptions(),
        )
        r_cvx = run_strategy_v3_track2(
            Track2V3RunRequest(
                spec=spec_cvx,
                start_date=start_d,
                end_date=end_d,
                as_of_date=end_d,
                initial_cash=1_000_000.0,
            ),
            lake_market=fx.lake_market,
            dual_speed=fx.dual_speed,
            backtest_services=BacktestServiceOptions(),
        )

        assert r_hwm.rule_triggers.trailing_stop_exits >= 1
        assert r_hwm.final_nav > r_no_stop.final_nav
        assert r_atr.rule_triggers.trailing_stop_exits >= 1
        assert r_cvx.total_trades > 0
        assert r_cvx.final_nav > 0.0
    finally:
        fx.close()


def test_wave2_defensive_etf_vol_target_cvxpy_and_kill_switch_precheck(
    tmp_path: Path,
) -> None:
    """Wave 2 emits defensive ETF, vol-target scaling, CVXPY & KillSwitch check."""
    ks_policy = KillSwitchPolicy(
        alert_drawdown=0.05,
        halt_drawdown=0.10,
        halt_industry_concentration=0.50,
    )
    fx = _seed_cross_asset_lake(
        tmp_path / "wave2", mode="high_vol", kill_switch_policy=ks_policy
    )
    try:
        # Pick a trading day whose next session is in April
        april_days = [d for d in fx.days if d.month == 4]
        sig_day_april = april_days[1]
        sig_day_march = fx.days[25]

        # 1) April defensive ETF switch in Wave 2
        spec_april_etf = _make_spec(
            "wave2-april-etf",
            regime=RegimeExitBlock(
                april_small_cap_empty=True,
                defensive_asset_instrument_id=_DEF_ETF_ID,
            ),
            allocation=AllocationRebalanceBlock(
                cash_target=0.10, enter_rank=3, exit_rank=4
            ),
        )
        pkg_april = fx.wave2.generate_signal_package(
            spec_april_etf, signal_date=sig_day_april
        )
        assert pkg_april.regime_active is False
        assert "defensive_asset" in pkg_april.regime_note
        assert len(pkg_april.items) == 1
        assert pkg_april.items[0].instrument_id == _DEF_ETF_ID
        assert pkg_april.items[0].target_weight == pytest.approx(0.90, abs=1e-4)

        # 2) Vol targeting routes freed weight to defensive ETF in Wave 2
        spec_vt = _make_spec(
            "wave2-vt",
            regime=RegimeExitBlock(
                target_vol_annual=0.12,
                defensive_asset_instrument_id=_DEF_ETF_ID,
            ),
            allocation=AllocationRebalanceBlock(
                allocation_method="equal_weight",
                enter_rank=3,
                exit_rank=4,
                max_single_weight=0.50,
            ),
        )
        pkg_vt = fx.wave2.generate_signal_package(spec_vt, signal_date=sig_day_march)
        weights_by_id = {i.instrument_id: i.target_weight for i in pkg_vt.items}
        assert _DEF_ETF_ID in weights_by_id
        assert weights_by_id[_DEF_ETF_ID] > 0.15
        assert sum(weights_by_id.values()) == pytest.approx(1.0, abs=1e-3)

        # 3) CVXPY allocation enforces SW L1 industry cap in Wave 2
        spec_cvx = _make_spec(
            "wave2-cvx",
            allocation=AllocationRebalanceBlock(
                allocation_method="cvxpy_turnover_penalized",
                enter_rank=4,
                exit_rank=4,
                max_single_weight=0.45,
                max_industry_weight=0.55,
                turnover_penalty_lambda=0.002,
            ),
        )
        pkg_cvx = fx.wave2.generate_signal_package(spec_cvx, signal_date=sig_day_march)
        elec_sum = sum(i.target_weight for i in pkg_cvx.items if i.industry == "电子")
        assert elec_sum <= 0.55 + 1e-3

        # 4) KillSwitch precheck blocks new buys with explicit KillSwitchDecision
        precheck = fx.wave2.evaluate_signal_precheck(
            pkg_cvx,
            current_drawdown=0.15,
            signal_date=sig_day_march,
        )
        assert precheck.kill_switch_decision is not None
        assert precheck.kill_switch_decision.level is KillSwitchLevel.HALT_NEW_ORDERS
        assert "drawdown" in precheck.kill_switch_decision.reason
        assert precheck.blocked_buy_count > 0
    finally:
        fx.close()
