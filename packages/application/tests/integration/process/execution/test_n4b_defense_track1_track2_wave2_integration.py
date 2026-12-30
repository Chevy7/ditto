"""Integration & PIT tests for Track 1, Track 2 & Wave 2 N4B defense features."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock

import polars as pl
import pytest
from ditto_application.exceptions import AppProcessError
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
from ditto_application.processes.execution.portfolio_netting import (
    NettedPortfolioPackageRequest,
    PortfolioNettingCoordinator,
    build_netted_portfolio_package,
)
from ditto_application.processes.execution.signal_readiness_gate import (
    Wave2AutomationStores,
)
from ditto_application.processes.execution.wave2_signal_automation import (
    Wave2EodSignalAutomation,
)
from ditto_application.processes.strategy.portfolio_service import (
    StrategyPortfolioDeps,
    StrategyPortfolioService,
)
from ditto_application.processes.strategy.service import StrategyService
from ditto_application.processes.strategy.track2_runner import (
    Track2RunRequest,
    run_strategy_track2,
)
from ditto_application.providers.lake import (
    AppLakeProvider,
    WaveSchedulerSignalContext,
    WaveSchedulerSources,
)
from ditto_data.catalog.lake_catalog_store import IngestionRunInput, LakeCatalogStore
from ditto_data.config import DataSourceSettings
from ditto_data.ingestion.guards import FuyaoEmergencyFallbackGuard
from ditto_data.ingestion.wave_scheduler import DataLakeWaveScheduler
from ditto_data.lake.cache import LakeHotCache
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.reference.store import ReferenceStore
from ditto_data.services.lake_market import LakeMarketReader
from ditto_execution.paper.sqlite_store import SqlitePaperSessionStore
from ditto_execution.storage.sqlite.account_journal import SqliteAccountEventJournal
from ditto_execution.storage.sqlite.schema import EXECUTION_DDL
from ditto_features.panel.panel_builder import FactorPanelBuilder
from ditto_kernel.query_clock import QueryClock
from ditto_kernel.reference import InstrumentMasterRow, TaxonomySectorRow
from ditto_platform.foundation import SQLiteClient, SQLitePool
from ditto_risk.kill_switch import KillSwitchLevel, KillSwitchPolicy
from ditto_strategy.specs import (
    AllocationRebalanceBlock,
    AlphaFactorTerm,
    AlphaRankingBlock,
    ExecutionAssumptionsBlock,
    RegimeExitBlock,
    SQLiteEodSignalStore,
    SQLiteStrategySpecStore,
    StrategySpec,
    UniverseMaskBlock,
    activate_strategy,
)
from ditto_strategy.specs.portfolio_store import (
    SQLiteStrategyPortfolioStore,
    StrategyPortfolio,
    StrategyPortfolioMember,
)
from ditto_strategy.specs.store import EodSignalItem, EodSignalPackage

_NOW = datetime(2025, 6, 1, 16, 0, tzinfo=UTC)
_DEF_ETF_ID = 9001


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
    reference_store: ReferenceStore
    catalog_store: LakeCatalogStore
    lake_query: LakeQueryService
    lake_market: LakeMarketReader
    panel_builder: FactorPanelBuilder
    dual_speed: DualSpeedBacktestService
    wave2: Wave2EodSignalAutomation
    strategy_store: SQLiteStrategySpecStore
    signal_store: SQLiteEodSignalStore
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
    initial_etf_close: float,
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
                    "trade_date": d,
                    "open": open_p,
                    "high": high,
                    "low": low,
                    "close": close,
                    "pre_close": pre_close,
                    "volume": vol,
                    "amount": round(close * vol, 2),
                    "adj_factor": 1.0,
                    "adj_status": "OK",
                    "limit_rule": "10pct",
                    "up_limit": up_limit,
                    "down_limit": down_limit,
                    "is_suspended": False,
                }
            )
            basic_rows.append(
                {
                    "instrument_id": i,
                    "trade_date": d,
                    "pe": 15.0,
                    "pe_ttm": 15.0,
                    "pb": 2.0,
                    "ps": 1.5,
                    "ps_ttm": 1.5,
                    "dividend_yield": 0.01,
                    "dividend_yield_ttm": 0.01,
                    "total_market_cap": 6_000_000_000.0 * i,
                    "float_market_cap": 5_000_000_000.0 * i,
                    "free_float_shares": 100_000_000.0,
                    "free_float_turnover_rate": 0.015,
                    "volume_ratio": 1.0,
                }
            )
            px = close
        ind_rows.append(
            {
                "taxonomy": "sw_pit",
                "instrument_id": i,
                "l1_code": "SW_ELEC" if i <= 3 else "SW_BANK",
                "raw_effective_from": date(2020, 1, 1),
                "effective_from": date(2020, 1, 1),
                "effective_to": date(9999, 12, 31),
                "available_date": date(2020, 1, 1),
            }
        )

    etf_px = initial_etf_close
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
                "trade_date": d,
                "open": o,
                "high": round(max(o, c) * 1.001, 3),
                "low": round(min(o, c) * 0.999, 3),
                "close": c,
                "pre_close": pre_c,
                "volume": 5_000_000.0,
                "amount": round(c * 5_000_000.0, 2),
                "adj_factor": 1.0,
                "adj_status": "OK",
                "up_limit": round(pre_c * 1.10, 3),
                "down_limit": round(pre_c * 0.90, 3),
                "limit_rule": "etf_10pct",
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
    missing_equity_bar: tuple[int, date] | None = None,
    missing_etf_bar: date | None = None,
    initial_etf_close: float = 100.0,
    etf_limit_day: date | None = None,
) -> _LakeFixture:
    state_dir = tmp_path / "state"
    lake_dir = tmp_path / "lake"
    ref_store = ReferenceStore(state_dir)
    cat_store = LakeCatalogStore(state_dir)
    writer = LakePartitionWriter(lake_root=lake_dir, catalog_store=cat_store)
    reader = LakePartitionReader(lake_root=lake_dir)
    cache = LakeHotCache(reader=reader, catalog_store=cat_store)
    lake_query = LakeQueryService(cache=cache, reference_store=ref_store)
    lake_market = LakeMarketReader(
        lake_query=lake_query, reference_store=ref_store, catalog_store=cat_store
    )

    days = _trading_days(start, num_days)
    open_set = set(days)
    cal_rows: list[tuple[date, bool]] = []
    cur = days[0]
    while cur <= days[-1]:
        cal_rows.append((cur, cur in open_set))
        cur += timedelta(days=1)
    ref_store.upsert_trading_calendar("SSE", cal_rows)

    masters = [
        InstrumentMasterRow(
            instrument_id=i,
            vendor_code=f"60000{i}.SH",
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
            vendor_code="511010.SH",
            ticker="511010",
            name="国债ETF",
            asset_class="etf",
            exchange="SSE",
            board="MAIN",
            etf_category="bond",
            settlement_cycle=0,
            price_limit_rate=0.10,
            list_date=date(2020, 1, 1),
            is_active=True,
        )
    )
    ref_store.upsert_instruments(masters)
    ref_store.upsert_taxonomy_sectors(
        [
            TaxonomySectorRow(
                taxonomy="sw_pit", sector_code="SW_ELEC", sector_name="电子", level=1
            ),
            TaxonomySectorRow(
                taxonomy="sw_pit", sector_code="SW_BANK", sector_name="银行", level=1
            ),
        ]
    )

    eq_rows, basic_rows, ind_rows, etf_rows = _build_fixture_rows(
        days,
        mode=mode,
        mutate_after_date=mutate_after_date,
        initial_etf_close=initial_etf_close,
    )
    if missing_equity_bar is not None:
        eq_rows = [
            row
            for row in eq_rows
            if (row["instrument_id"], row["trade_date"]) != missing_equity_bar
        ]
    if missing_etf_bar is not None:
        etf_rows = [row for row in etf_rows if row["trade_date"] != missing_etf_bar]
    if etf_limit_day is not None:
        row = next(r for r in etf_rows if r["trade_date"] == etf_limit_day)
        row.update(
            open=110.044, high=110.044, low=110.0439995, close=110.044, up_limit=110.044
        )
    writer.write_partition("eq_bar_daily", pl.DataFrame(eq_rows), partition_key="2025")
    writer.write_partition(
        "eq_valuation_daily", pl.DataFrame(basic_rows), partition_key="2025"
    )
    writer.write_partition(
        "ref_industry_intervals", pl.DataFrame(ind_rows), partition_key="all"
    )
    writer.write_partition(
        "etf_bar_daily", pl.DataFrame(etf_rows), partition_key="2025"
    )

    panel_builder = FactorPanelBuilder(
        lake_query=lake_query, reference_store=ref_store, catalog_store=cat_store
    )
    dual_speed = DualSpeedBacktestService(
        panel_builder=panel_builder,
        state_root=state_dir,
    )
    strat_pool = SQLitePool(str(tmp_path / "metadata.sqlite"))
    trading_pool = SQLitePool(str(tmp_path / "trading.sqlite"))
    strategy_store = SQLiteStrategySpecStore(strat_pool)
    strategy_store.init_schema()
    signal_store = SQLiteEodSignalStore(strat_pool)
    signal_store.init_schema()
    trading_client = SQLiteClient(trading_pool)
    trading_client.executescript(EXECUTION_DDL)
    trading_client.commit()
    account_journal = SqliteAccountEventJournal(trading_client)
    paper_store = SqlitePaperSessionStore(trading_client)
    operate_paper = OperatePaperSession(
        store=paper_store,
        account_journal=account_journal,
    )
    wave2 = Wave2EodSignalAutomation(
        stores=Wave2AutomationStores(
            strategy_store=strategy_store,
            signal_store=signal_store,
            reference_store=ref_store,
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
        reference_store=ref_store,
        catalog_store=cat_store,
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
) -> StrategySpec:
    draft = StrategySpec(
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
        t2_cash = run_strategy_track2(
            Track2RunRequest(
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
        t2_etf = run_strategy_track2(
            Track2RunRequest(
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
        t2_cut_clean = run_strategy_track2(
            Track2RunRequest(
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
            t2_cut_mut = run_strategy_track2(
                Track2RunRequest(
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

        r_no_stop = run_strategy_track2(
            Track2RunRequest(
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
        r_hwm = run_strategy_track2(
            Track2RunRequest(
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
        r_atr = run_strategy_track2(
            Track2RunRequest(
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
        r_cvx = run_strategy_track2(
            Track2RunRequest(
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


@pytest.mark.pit
def test_wave2_missing_exit_close_blocks_entire_rebalance(tmp_path: Path) -> None:
    """Neither an earlier holding price nor a later bar can fund today's exit."""
    today = date(2025, 3, 11)
    fx = _seed_cross_asset_lake(tmp_path, missing_equity_bar=(4, today))
    try:
        spec = _make_spec("wave2-unpriced-exit")
        prior = fx.wave2.generate_signal_package(spec, signal_date=date(2025, 3, 10))
        assert any(i.instrument_id == 4 and i.target_weight > 0 for i in prior.items)
        with pytest.raises(AppProcessError, match="标的 4 ") as err:
            fx.wave2.generate_signal_package(spec, signal_date=today)
        assert err.value.details["instrument_id"] == 4
        assert fx.signal_store.list_by_date(today) == ()
        assert fx.signal_store.latest_for_strategy(spec.strategy_id) == prior
    finally:
        fx.close()


@pytest.mark.pit
def test_wave2_defensive_etf_requires_a_visible_close_before_saving(
    tmp_path: Path,
) -> None:
    fx = _seed_cross_asset_lake(tmp_path, num_days=3)
    try:
        spec = _make_spec(
            "wave2-no-visible-etf-price",
            regime=RegimeExitBlock(
                macro_regime_filter="defensive_cash",
                defensive_asset_instrument_id=_DEF_ETF_ID,
            ),
        )
        before = date(2025, 2, 7)
        fx.reference_store.upsert_trading_calendar(
            "SSE", [(before + timedelta(days=i), i == 0) for i in range(3)]
        )
        with pytest.raises(AppProcessError, match="9001") as err:
            fx.wave2.generate_signal_package(spec, signal_date=before)
        assert err.value.details["signal_date"] == before.isoformat()
        assert fx.signal_store.list_by_date(before) == ()
        pkg = fx.wave2.generate_signal_package(spec, signal_date=fx.days[0])
        assert pkg.items[0].reference_price == 100.04
    finally:
        fx.close()


@pytest.mark.pit
@pytest.mark.parametrize(
    ("day", "missing_iid", "direction"),
    [
        (date(2025, 3, 31), _DEF_ETF_ID, "buy"),
        (date(2025, 3, 31), 4, "sell"),
        (date(2025, 4, 2), _DEF_ETF_ID, "hold"),
        (date(2025, 4, 30), _DEF_ETF_ID, "sell"),
    ],
)
def test_wave2_defensive_switch_needs_exact_signal_day_close(
    tmp_path: Path, day: date, missing_iid: int, direction: str
) -> None:
    """An earlier close and a future close must not price today's switch."""
    is_etf = missing_iid == _DEF_ETF_ID
    fx = _seed_cross_asset_lake(
        tmp_path,
        missing_equity_bar=None if is_etf else (missing_iid, day),
        missing_etf_bar=day if is_etf else None,
    )
    try:
        spec = _make_spec(
            "wave2-april-exact-price",
            regime=RegimeExitBlock(
                april_small_cap_empty=True,
                defensive_asset_instrument_id=_DEF_ETF_ID,
            ),
        )
        index = fx.days.index(day)
        before, after = fx.days[index - 1], fx.days[index + 1]
        prior = fx.wave2.generate_signal_package(spec, signal_date=before)
        assert (missing_iid in {i.instrument_id for i in prior.items}) == (
            direction != "buy"
        )
        with pytest.raises(AppProcessError, match="缺少有效参考价") as err:
            fx.wave2.generate_signal_package(spec, signal_date=day)
        assert err.value.details == {
            "instrument_id": missing_iid,
            "signal_date": day.isoformat(),
        }
        assert fx.signal_store.list_by_date(day) == ()
        assert fx.signal_store.latest_for_strategy(spec.strategy_id) == prior
        recovered = fx.wave2.generate_signal_package(spec, signal_date=after)
        (item,) = (i for i in recovered.items if i.instrument_id == missing_iid)
        assert item.direction == direction
        bar = fx.lake_query.query(
            "etf_bar_daily" if is_etf else "eq_bar_daily",
            clock=QueryClock.post_close(after),
            start_date=after,
            end_date=after,
            instrument_ids=[missing_iid],
        )
        assert item.reference_price == bar["close"].item()
    finally:
        fx.close()


def test_wave2_defensive_etf_and_netting_preserve_sub_cent_close(
    tmp_path: Path,
) -> None:
    fx = _seed_cross_asset_lake(tmp_path, num_days=3, initial_etf_close=0.007)
    try:
        spec = _make_spec(
            "wave2-etf-price",
            regime=RegimeExitBlock(
                macro_regime_filter="defensive_cash",
                defensive_asset_instrument_id=_DEF_ETF_ID,
            ),
        )
        pkg = fx.wave2.generate_signal_package(spec, signal_date=fx.days[0])
        assert pkg.items[0].reference_price == 0.007
        other = _make_spec(
            "wave2-cash", regime=RegimeExitBlock(macro_regime_filter="defensive_cash")
        )
        cash = fx.wave2.generate_signal_package(other, signal_date=fx.days[0])
        req = NettedPortfolioPackageRequest(
            portfolio=StrategyPortfolio(
                portfolio_id="combined",
                name="ETF and cash",
                weighting_mode="fixed",
                members=(
                    StrategyPortfolioMember(spec.strategy_id, fixed_weight=0.5),
                    StrategyPortfolioMember(other.strategy_id, fixed_weight=0.5),
                ),
                created_at=_NOW,
                updated_at=_NOW,
            ),
            member_weights={spec.strategy_id: 0.5, other.strategy_id: 0.5},
            member_packages={spec.strategy_id: pkg, other.strategy_id: cash},
            prior_packages={},
            signal_date=pkg.signal_date,
            intended_trade_date=pkg.intended_trade_date,
            now=_NOW,
            inst_meta={},
            industry_map={},
        )
        netted, _ = build_netted_portfolio_package(req)
        assert netted.items[0].reference_price == 0.007
        bad = replace(pkg, items=(replace(pkg.items[0], reference_price=0.0),))
        with pytest.raises(AppProcessError, match="9001"):
            build_netted_portfolio_package(
                replace(
                    req,
                    member_packages={spec.strategy_id: bad, other.strategy_id: cash},
                )
            )
    finally:
        fx.close()


def _netting_example(
    fx: _LakeFixture, *, weekly_first: bool, etf: bool = False
) -> tuple[
    PortfolioNettingCoordinator,
    StrategyPortfolioService,
    EodSignalPackage,
    EodSignalPackage,
]:
    weekly_id, daily_id = ("a", "b") if weekly_first else ("b", "a")
    weekly = _make_spec(weekly_id)
    daily = _make_spec(
        daily_id, allocation=AllocationRebalanceBlock(rebalance_freq="daily")
    )
    fx.strategy_store.save(weekly)
    fx.strategy_store.save(daily)
    portfolios = SQLiteStrategyPortfolioStore(fx.pools[0])
    portfolios.init_schema()
    portfolios.create(
        StrategyPortfolio(
            portfolio_id="mixed",
            name="Weekly and daily",
            weighting_mode="fixed",
            rebalance_sync_mode="independent",
            members=(
                StrategyPortfolioMember(weekly_id, fixed_weight=0.5),
                StrategyPortfolioMember(daily_id, fixed_weight=0.5),
            ),
            created_at=_NOW,
            updated_at=_NOW,
        )
    )
    client = SQLiteClient(fx.pools[1])
    coordinator = PortfolioNettingCoordinator(
        panel_builder=fx.panel_builder,
        stores=Wave2AutomationStores(
            strategy_store=fx.strategy_store,
            signal_store=fx.signal_store,
            reference_store=fx.reference_store,
            portfolio_store=portfolios,
            paper_store=SqlitePaperSessionStore(client),
            account_journal=SqliteAccountEventJournal(client),
        ),
        lake_query=fx.lake_query,
        clock_fn=lambda: _NOW,
    )
    manual = StrategyPortfolioService(
        StrategyPortfolioDeps(
            portfolio_store=portfolios,
            strategy_store=fx.strategy_store,
            signal_store=fx.signal_store,
            reference_store=fx.reference_store,
            lake_query=fx.lake_query,
            strategy_service=StrategyService(
                store=fx.strategy_store, dual_speed=fx.dual_speed
            ),
            wave2_automation=fx.wave2,
        ),
        clock_fn=lambda: _NOW,
    )

    def package(spec: StrategySpec, index: int, price: float) -> EodSignalPackage:
        key = f"{spec.strategy_id}-{index}"
        return EodSignalPackage(
            package_id=key,
            strategy_id=spec.strategy_id,
            strategy_version=1,
            strategy_name=spec.name,
            spec_hash=spec.spec_hash,
            created_at=_NOW,
            signal_date=fx.days[index],
            intended_trade_date=fx.days[index + 1],
            items=(
                EodSignalItem(
                    signal_id=key,
                    instrument_id=_DEF_ETF_ID if etf else 1,
                    ticker="511010.SH" if etf else "600001.SH",
                    name="国债ETF" if etf else "Stock1",
                    direction="buy",
                    target_weight=0.4,
                    rank=1,
                    score=1,
                    reference_price=price,
                    is_one_word_limit=index == 0,
                    is_suspended=index == 1,
                ),
            ),
        )

    prior = fx.signal_store.save_package(package(weekly, 0, 10.0))
    current = package(daily, 1, 12.0)
    return coordinator, manual, prior, current


@pytest.mark.pit
@pytest.mark.parametrize("weekly_first", [True, False])
def test_netting_current_quote_wins_in_both_member_orders(
    tmp_path: Path, weekly_first: bool
) -> None:
    fx = _seed_cross_asset_lake(tmp_path, num_days=3)
    try:
        auto, manual, _, daily = _netting_example(fx, weekly_first=weekly_first)
        fx.signal_store.save_package(daily)
        day = daily.signal_date
        preview = manual.generate_netted_signals(
            "mixed", signal_date=day, persist=False
        )
        (generated,) = auto.generate_active_portfolio_packages(
            clock=QueryClock.post_close(day),
            pkg_by_strategy={daily.strategy_id: daily},
        )
        for result in (preview, generated):
            (item,) = result.items
            assert (item.direction, item.target_weight, item.reference_price) == (
                "buy",
                0.4,
                12.0,
            )
            assert item.is_suspended
            assert not item.is_one_word_limit
    finally:
        fx.close()


@pytest.mark.pit
@pytest.mark.parametrize("weekly_first", [True, False])
@pytest.mark.parametrize("weekly_price", [12.0, 13.0])
def test_netting_current_weekly_risks_and_price_conflicts(
    tmp_path: Path, weekly_first: bool, weekly_price: float
) -> None:
    fx = _seed_cross_asset_lake(tmp_path, num_days=3)
    try:
        auto, manual, prior, daily = _netting_example(fx, weekly_first=weekly_first)
        day = daily.signal_date
        weekly = replace(
            prior,
            package_id="weekly-today",
            signal_date=day,
            intended_trade_date=daily.intended_trade_date,
            items=(
                replace(
                    prior.items[0],
                    reference_price=weekly_price,
                    direction="sell",
                    target_weight=0,
                    is_one_word_limit=False,
                    has_recent_unlock_30d=True,
                ),
            ),
        )
        fx.signal_store.save_package(weekly)
        fx.signal_store.save_package(daily)
        if weekly_price != 12.0:
            with pytest.raises(AppProcessError, match="参考价冲突"):
                manual.generate_netted_signals("mixed", signal_date=day)
            with pytest.raises(AppProcessError, match="参考价冲突"):
                auto.generate_active_portfolio_packages(
                    clock=QueryClock.post_close(day),
                    pkg_by_strategy={daily.strategy_id: daily},
                )
            assert not fx.signal_store.list_by_date(day, strategy_id="portfolio:mixed")
            return
        preview = manual.generate_netted_signals(
            "mixed", signal_date=day, persist=False
        )
        (generated,) = auto.generate_active_portfolio_packages(
            clock=QueryClock.post_close(day),
            pkg_by_strategy={daily.strategy_id: daily, weekly.strategy_id: weekly},
        )
        for result in (preview, generated):
            (item,) = result.items
            assert (item.direction, item.target_weight, item.reference_price) == (
                "buy",
                0.4,
                12.0,
            )
            assert item.is_suspended
            assert item.has_recent_unlock_30d
            assert not item.is_one_word_limit
    finally:
        fx.close()


@pytest.mark.pit
@pytest.mark.parametrize(
    ("missing", "etf", "source"),
    [
        (True, False, "absent"),
        (False, False, "ready"),
        (False, False, "other-stock"),
        (False, True, "absent"),
        (False, False, "absent"),
        (False, False, "failed"),
    ],
)
def test_netting_hold_only_requires_a_current_bar(
    tmp_path: Path, missing: bool, etf: bool, source: str
) -> None:
    day = date(2025, 2, 11)
    fx = _seed_cross_asset_lake(
        tmp_path,
        num_days=3,
        missing_equity_bar=(1, day) if missing else None,
        etf_limit_day=day if etf else None,
    )
    try:
        auto, manual, _, daily = _netting_example(fx, weekly_first=True, etf=etf)
        cash = fx.signal_store.save_package(replace(daily, items=()))
        if source != "absent":
            LakePartitionWriter(
                lake_root=tmp_path / "lake", catalog_store=fx.catalog_store
            ).write_partition(
                "corp_share_unlock_events",
                pl.DataFrame(
                    [
                        {
                            "instrument_id": 2 if source == "other-stock" else 1,
                            "event_key": "unlock",
                            "available_date": day,
                            "superseded_date": date.max,
                            "is_cancelled": False,
                            "unlock_date": day,
                            "ann_date": fx.days[0],
                            "unlock_shares": 1000.0,
                            "unlock_share_ratio": 0.1,
                            "holder_name": "甲",
                            "share_type": "首发原股东限售股份",
                        }
                    ]
                ),
                partition_key="all",
            )
        if source == "failed":
            fx.catalog_store.record_ingestion_run(
                IngestionRunInput(
                    wave="wave2",
                    dataset_key="corp_share_unlock_events",
                    target_date=day,
                    status="failed",
                    update_watermark_status="failed",
                )
            )
        if missing or (not etf and source in {"failed", "absent"}):
            reason = "缺少有效参考价" if missing else "corp_share_unlock_events"
            with pytest.raises(AppProcessError, match=reason):
                manual.generate_netted_signals("mixed", signal_date=day)
            with pytest.raises(AppProcessError, match=reason):
                auto.generate_active_portfolio_packages(
                    clock=QueryClock.post_close(day),
                    pkg_by_strategy={cash.strategy_id: cash},
                )
            assert not fx.signal_store.list_by_date(day, strategy_id="portfolio:mixed")
            return
        preview = manual.generate_netted_signals(
            "mixed", signal_date=day, persist=False
        )
        (generated,) = auto.generate_active_portfolio_packages(
            clock=QueryClock.post_close(day),
            pkg_by_strategy={cash.strategy_id: cash},
        )
        for result in (preview, generated):
            (item,) = result.items
            assert (item.direction, item.target_weight, item.reference_price) == (
                "hold",
                0.2,
                110.044 if etf else 12.10,
            )
            assert item.is_one_word_limit is etf
            assert item.has_recent_unlock_30d is (source == "ready")
    finally:
        fx.close()


@pytest.mark.pit
@pytest.mark.parametrize("missing_prior", [False, True])
def test_netting_rejects_missing_bars_even_with_a_risk_suffix(
    tmp_path: Path, missing_prior: bool
) -> None:
    fx = _seed_cross_asset_lake(tmp_path, num_days=3)
    try:
        auto, manual, prior, daily = _netting_example(fx, weekly_first=True)
        day = daily.signal_date
        missing = replace(
            prior if missing_prior else daily,
            items=(),
            regime_note="empty_panel; kill_switch:halt_new_orders:drawdown",
        )
        current = daily if missing_prior else missing
        if missing_prior:
            fx.signal_store.save_package(missing)
        else:
            # A valid same-day quote from another member cannot cure missing bars.
            fx.signal_store.save_package(
                replace(
                    prior,
                    package_id="weekly-today",
                    signal_date=day,
                    intended_trade_date=daily.intended_trade_date,
                )
            )
        fx.signal_store.save_package(current)
        with pytest.raises(AppProcessError, match="缺少当日行情"):
            manual.generate_netted_signals("mixed", signal_date=day)
        with pytest.raises(AppProcessError, match="缺少当日行情"):
            auto.generate_active_portfolio_packages(
                clock=QueryClock.post_close(day),
                pkg_by_strategy={current.strategy_id: current},
            )
        assert not fx.signal_store.list_by_date(day, strategy_id="portfolio:mixed")
        if not missing_prior:
            fx.signal_store.save_package(
                replace(missing, regime_note="macro_defensive_cash_active")
            )
            assert manual.generate_netted_signals("mixed", signal_date=day).items
    finally:
        fx.close()


@pytest.mark.pit
def test_netting_blocked_portfolio_does_not_skip_independent_portfolio(
    tmp_path: Path,
) -> None:
    fx = _seed_cross_asset_lake(tmp_path, num_days=3)
    try:
        auto, _, prior, daily = _netting_example(fx, weekly_first=True)
        fx.signal_store.save_package(
            replace(prior, items=(), regime_note="no_bars_on_signal_date")
        )
        portfolios = SQLiteStrategyPortfolioStore(fx.pools[0])
        members = ("c", "d")
        for sid in members:
            fx.strategy_store.save(_make_spec(sid))
        portfolios.create(
            StrategyPortfolio(
                portfolio_id="other",
                name="Unrelated",
                weighting_mode="fixed",
                members=tuple(
                    StrategyPortfolioMember(sid, fixed_weight=0.5) for sid in members
                ),
                created_at=_NOW - timedelta(days=1),
                updated_at=_NOW - timedelta(days=1),
            )
        )
        assert [p.portfolio_id for p in portfolios.list_all(status="active")] == [
            "mixed",
            "other",
        ]
        packages = {daily.strategy_id: daily}
        for sid in members:
            packages[sid] = replace(
                daily, strategy_id=sid, package_id=f"today-{sid}", strategy_name=sid
            )
        day = daily.signal_date
        with pytest.raises(AppProcessError, match="缺少当日行情"):
            auto.generate_active_portfolio_packages(
                clock=QueryClock.post_close(day), pkg_by_strategy=packages
            )
        assert not fx.signal_store.list_by_date(day, strategy_id="portfolio:mixed")
        valid = fx.signal_store.list_by_date(day, strategy_id="portfolio:other")
        assert len(valid) == 1
        assert valid[0].items[0].reference_price == 12.0
    finally:
        fx.close()


@pytest.mark.pit
def test_netting_rejects_a_future_member_even_when_today_has_a_bar(
    tmp_path: Path,
) -> None:
    fx = _seed_cross_asset_lake(tmp_path, num_days=4)
    try:
        auto, _, _, daily = _netting_example(fx, weekly_first=True)
        future = replace(daily, signal_date=fx.days[2], intended_trade_date=fx.days[3])
        with pytest.raises(AppProcessError, match="信号日"):
            auto.generate_active_portfolio_packages(
                clock=QueryClock.post_close(daily.signal_date),
                pkg_by_strategy={daily.strategy_id: future},
            )
        assert not fx.signal_store.list_by_date(
            daily.signal_date, strategy_id="portfolio:mixed"
        )
    finally:
        fx.close()


@pytest.mark.integration
@pytest.mark.parametrize(
    "change", ["none", "active_version", "spec_hash", "trade_date"]
)
def test_wave3_reopens_and_writes_only_missing_portfolio(
    tmp_path: Path, change: str
) -> None:
    fx = _seed_cross_asset_lake(tmp_path, num_days=12)
    day = fx.days[-2]
    client = SQLiteClient(fx.pools[1])
    paper = SqlitePaperSessionStore(client)
    journal = SqliteAccountEventJournal(client)

    backup = MagicMock(
        return_value=MagicMock(
            succeeded=True, archive_path=None, status="skipped_unchanged", error=None
        )
    )

    def scheduler(pool: SQLitePool) -> DataLakeWaveScheduler:
        strategies = SQLiteStrategySpecStore(pool)
        signals = SQLiteEodSignalStore(pool)
        automation = Wave2EodSignalAutomation(
            stores=Wave2AutomationStores(
                strategy_store=strategies,
                signal_store=signals,
                reference_store=fx.reference_store,
                portfolio_store=SQLiteStrategyPortfolioStore(pool),
                paper_store=paper,
                account_journal=journal,
            ),
            panel_builder=fx.panel_builder,
            lake_query=fx.lake_query,
            operate_paper=OperatePaperSession(store=paper, account_journal=journal),
            clock_fn=lambda: _NOW,
        )
        return AppLakeProvider().data_lake_wave_scheduler(
            fx.reference_store,
            fx.catalog_store,
            LakePartitionWriter(
                lake_root=tmp_path / "lake", catalog_store=fx.catalog_store
            ),
            LakePartitionReader(lake_root=tmp_path / "lake"),
            backup,
            WaveSchedulerSources(
                cn_bond_provider=MagicMock(),
                source_settings=DataSourceSettings(),
                fallback_guard=FuyaoEmergencyFallbackGuard(state_root=tmp_path),
            ),
            WaveSchedulerSignalContext(automation, strategies, signals),
        )

    try:
        pool = fx.pools[0]
        portfolios = SQLiteStrategyPortfolioStore(pool)
        portfolios.init_schema()
        for sid in ("a", "b", "c"):
            fx.strategy_store.save(_make_spec(sid))
        for offset, pid in enumerate(("first", "missing", "independent")):
            portfolios.create(
                StrategyPortfolio(
                    portfolio_id=pid,
                    name=pid,
                    weighting_mode="fixed",
                    members=tuple(
                        StrategyPortfolioMember(sid, fixed_weight=0.5)
                        for sid in (("b", "c") if pid == "independent" else ("a", "b"))
                    ),
                    created_at=_NOW - timedelta(days=offset),
                    updated_at=_NOW - timedelta(days=offset),
                )
            )
        pool.get_connection().execute("""
            CREATE TEMP TRIGGER interrupt_package BEFORE INSERT ON eod_signal_package
            WHEN NEW.strategy_id = 'portfolio:missing'
            BEGIN SELECT RAISE(ABORT, 'portfolio write interrupted'); END
        """)
        with pytest.raises(sqlite3.IntegrityError, match="portfolio write interrupted"):
            scheduler(pool).run_wave("wave2", target_date=day, only_datasets=())
        with pytest.raises(sqlite3.IntegrityError, match="portfolio write interrupted"):
            scheduler(pool).run_wave("wave3", target_date=day, only_datasets=())
        backup.assert_called_once()
        pool.close_all()

        reopened = SQLitePool(str(tmp_path / "metadata.sqlite"))
        fx.pools.append(reopened)
        signals = SQLiteEodSignalStore(reopened)
        before = {p.strategy_id: p for p in signals.list_by_date(day)}
        assert set(before) == {"a", "b", "c", "portfolio:first"}
        if change == "spec_hash":
            before["a"] = signals.save_package(replace(before["a"], spec_hash="0" * 64))
        reopened.get_connection().execute("""
            CREATE TEMP TRIGGER forbid_reissue BEFORE INSERT ON eod_signal_package
            WHEN NEW.strategy_id NOT IN ('portfolio:missing', 'portfolio:independent')
            BEGIN SELECT RAISE(ABORT, 'already issued'); END
        """)
        fresh = scheduler(reopened)
        blocked_bar = IngestionRunInput(
            wave="wave3", dataset_key="eq_bar_daily", status="failed", target_date=day
        )
        fx.catalog_store.record_ingestion_run(blocked_bar)
        blocked = fresh.run_wave("wave3", target_date=day, only_datasets=())
        assert not blocked.triggered_downstream_signal
        assert {p.strategy_id: p for p in signals.list_by_date(day)} == before
        fx.catalog_store.record_ingestion_run(replace(blocked_bar, status="success"))
        if change == "active_version":
            strategies = SQLiteStrategySpecStore(reopened)
            assert strategies.clone_latest("a", now=_NOW) is not None
            activated = strategies.activate_version("a", now=_NOW)
            assert activated is not None
            assert activated.version == 2
        elif change == "trade_date":
            next_day = fx.days[-1]
            fx.reference_store.upsert_trading_calendar(
                "SSE", [(next_day, False), (next_day + timedelta(days=1), True)]
            )
        if change != "none":
            with pytest.raises(AppProcessError, match="成员信号"):
                fresh.run_wave("wave3", target_date=day, only_datasets=())
            kept = {p.strategy_id: p for p in signals.list_by_date(day)}
            if change != "trade_date":
                assert (
                    kept.pop("portfolio:independent").intended_trade_date == fx.days[-1]
                )
            assert kept == before
            return

        retry = fresh.run_wave("wave3", target_date=day, only_datasets=())
        assert retry.triggered_downstream_signal
        after = {p.strategy_id: p for p in signals.list_by_date(day)}
        assert after.pop("portfolio:missing").intended_trade_date == fx.days[-1]
        assert after.pop("portfolio:independent").intended_trade_date == fx.days[-1]
        assert after == before
        repeat = fresh.run_wave("wave3", target_date=day, only_datasets=())
        assert not repeat.triggered_downstream_signal
    finally:
        fx.close()


@pytest.mark.pit
def test_wave2_requires_a_complete_calendar_before_publishing(tmp_path: Path) -> None:
    fx = _seed_cross_asset_lake(tmp_path, start=date(2025, 9, 29), num_days=3)
    try:
        auto, _, _, daily = _netting_example(fx, weekly_first=True)
        day = daily.signal_date
        fx.reference_store.upsert_trading_calendar("SSE", [(fx.days[2], False)])
        spec = _make_spec(
            "holiday-cash", regime=RegimeExitBlock(macro_regime_filter="defensive_cash")
        )

        def net() -> tuple[EodSignalPackage, ...]:
            return auto.generate_active_portfolio_packages(
                clock=QueryClock.post_close(day),
                pkg_by_strategy={daily.strategy_id: daily},
            )

        # No following session, then a later open with a hole in the holiday.
        reopen = date(2025, 10, 9)
        for next_open in (None, reopen):
            if next_open:
                fx.reference_store.upsert_trading_calendar("SSE", [(next_open, True)])
            with pytest.raises(AppProcessError, match="下一交易日"):
                net()
            with pytest.raises(AppProcessError, match="下一交易日"):
                fx.wave2.generate_signal_package(spec, signal_date=day)
            assert fx.signal_store.list_by_date(day) == ()
        fx.reference_store.upsert_trading_calendar(
            "SSE", [(date(2025, 10, d), False) for d in range(2, 9)]
        )
        cash = fx.wave2.generate_signal_package(spec, signal_date=day)
        assert not cash.items
        assert cash.intended_trade_date == reopen
        (netted,) = net()
        assert netted.intended_trade_date == reopen
    finally:
        fx.close()


@pytest.mark.pit
def test_netting_never_promotes_pre_open_to_post_close(tmp_path: Path) -> None:
    fx = _seed_cross_asset_lake(tmp_path, num_days=3)
    try:
        auto, _, _, daily = _netting_example(fx, weekly_first=True)
        with pytest.raises(AppProcessError, match="盘后"):
            auto.generate_active_portfolio_packages(
                clock=QueryClock.pre_open(daily.signal_date),
                pkg_by_strategy={daily.strategy_id: replace(daily, items=())},
            )
        assert not fx.signal_store.list_by_date(
            daily.signal_date, strategy_id="portfolio:mixed"
        )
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


@pytest.mark.integration
def test_track2_2_to_1_split_does_not_corrupt_vol_or_trigger_fake_trailing_stop(
    tmp_path: Path,
) -> None:
    """Regression (#5): 2:1 split mid-window must not inflate vol20 or fire HWM stop."""
    from ditto_application.processes.strategy.track2_runner import (
        _build_causal_context,
    )

    def _seed_split_lake(root: Path, *, with_split: bool) -> _LakeFixture:
        fx = _seed_cross_asset_lake(root)
        # Modify existing valid equity_daily rows for stock 1: keep adjusted price flat
        # (~100.0) across the whole window; when with_split=True, day 25+ halves raw
        # prices and doubles adj_factor so adj_close stays identical!
        split_day = fx.days[25]
        raw_eq = fx.lake_query.query(
            "eq_bar_daily",
            clock=QueryClock.post_close(fx.days[-1]),
            start_date=fx.days[0],
            end_date=fx.days[-1],
        )
        rows = raw_eq.to_dicts()
        for row in rows:
            if int(row["instrument_id"]) == 1:
                idx = fx.days.index(row["trade_date"])
                adj_px = 100.0 * (1.0 + 0.001 * (idx % 3 - 1))
                factor = 2.0 if (with_split and row["trade_date"] >= split_day) else 1.0
                px = adj_px / factor
                row["open"] = px
                row["high"] = px * 1.005
                row["low"] = px * 0.995
                row["close"] = px
                row["pre_close"] = px
                row["up_limit"] = round(px * 1.10, 2)
                row["down_limit"] = round(px * 0.90, 2)
                row["adj_factor"] = factor
        eq_df = pl.DataFrame(rows, schema=raw_eq.schema)
        writer = LakePartitionWriter(
            lake_root=root / "lake", catalog_store=fx.catalog_store
        )
        from ditto_data.lake.writer import LakeWriteOptions

        for yr in sorted({d.year for d in fx.days}):
            yr_df = eq_df.filter(pl.col("trade_date").dt.year() == yr)
            writer.write_partition(
                "eq_bar_daily",
                yr_df,
                partition_key=str(yr),
                options=LakeWriteOptions(allow_historical_rewrite=True),
            )
        return fx

    fx_plain = _seed_split_lake(tmp_path / "plain", with_split=False)
    fx_split = _seed_split_lake(tmp_path / "split", with_split=True)
    try:
        spec = _make_spec(
            "split-hwm-test",
            regime=RegimeExitBlock(
                trailing_stop_mode="hwm_pct",
                trailing_stop_value=0.15,
            ),
            allocation=AllocationRebalanceBlock(
                allocation_method="inverse_vol",
                enter_rank=2,
                exit_rank=2,
                max_single_weight=0.60,
            ),
        )
        start_d = fx_split.days[15]
        end_d = fx_split.days[40]
        clock = QueryClock.post_close(end_d)

        causal_plain = _build_causal_context(
            spec=spec,
            dual_speed=fx_plain.dual_speed,
            clock=clock,
            start_date=start_d,
            cutoff=end_d,
        )
        causal_split = _build_causal_context(
            spec=spec,
            dual_speed=fx_split.dual_speed,
            clock=clock,
            start_date=start_d,
            cutoff=end_d,
        )
        split_day_s = fx_split.days[26].isoformat()
        assert causal_split.vol20_by_date[split_day_s][1] == pytest.approx(
            causal_plain.vol20_by_date[split_day_s][1], rel=1e-6
        )

        # Run full Track 2 backtest -> 2:1 split must cause ZERO trailing-stop exits!
        res_split = run_strategy_track2(
            Track2RunRequest(
                spec=spec,
                start_date=start_d,
                end_date=end_d,
                as_of_date=end_d,
                initial_cash=1_000_000.0,
            ),
            dual_speed=fx_split.dual_speed,
            lake_market=fx_split.lake_market,
            backtest_services=BacktestServiceOptions(),
        )
        assert res_split.rule_triggers.trailing_stop_exits == 0
    finally:
        fx_plain.close()
        fx_split.close()


@pytest.mark.integration
def test_etf_fund_adj_applied_in_load_adjusted_close_series(tmp_path: Path) -> None:
    """Regression (#6): etf_daily.fund_adj must adjust ETF closes across 2:1 split."""
    from ditto_data.services.lake_market_lookup import load_adjusted_close_series

    fx = _seed_cross_asset_lake(tmp_path)
    try:
        d1, d2, d3 = fx.days[5], fx.days[6], fx.days[7]
        raw_etf = fx.lake_query.query(
            "etf_bar_daily",
            clock=QueryClock.post_close(fx.days[-1]),
            start_date=fx.days[0],
            end_date=fx.days[-1],
        )
        rows = raw_etf.to_dicts()
        for row in rows:
            if row["trade_date"] == d1:
                row["open"] = row["high"] = row["low"] = row["close"] = 4.0
                row["pre_close"] = 4.0
                row["adj_factor"] = 1.0
            elif row["trade_date"] in {d2, d3}:
                row["open"] = row["high"] = row["low"] = row["close"] = 2.0
                row["pre_close"] = 2.0
                row["adj_factor"] = 2.0
        etf_df = pl.DataFrame(rows, schema=raw_etf.schema)
        writer = LakePartitionWriter(
            lake_root=tmp_path / "lake", catalog_store=fx.catalog_store
        )
        writer.write_partition("etf_bar_daily", etf_df, partition_key=str(d1.year))

        series = load_adjusted_close_series(
            fx.lake_query,
            instrument_ids=[_DEF_ETF_ID],
            start_date=d1,
            clock=QueryClock.post_close(d3),
        )
        pts = series[_DEF_ETF_ID]
        assert len(pts) == 3
        prices = [px for _, px in pts]
        assert prices == pytest.approx([4.0, 4.0, 4.0], rel=1e-9)
    finally:
        fx.close()


@pytest.mark.integration
def test_adjusted_close_series_leaves_out_a_bar_without_a_usable_factor(
    tmp_path: Path,
) -> None:
    """A raw price inside an adjusted series would read as a one-day crash."""
    from ditto_data.services.lake_market_lookup import load_adjusted_close_series

    fx = _seed_cross_asset_lake(tmp_path)
    try:
        d1, d2, d3 = fx.days[5], fx.days[6], fx.days[7]
        raw_etf = fx.lake_query.query(
            "etf_bar_daily",
            clock=QueryClock.post_close(fx.days[-1]),
            start_date=fx.days[0],
            end_date=fx.days[-1],
        )
        rows = raw_etf.to_dicts()
        for row in rows:
            if row["trade_date"] == d1:
                row["open"] = row["high"] = row["low"] = row["close"] = 4.0
                row["pre_close"] = 4.0
                row["adj_factor"] = 1.0
            elif row["trade_date"] in {d2, d3}:
                row["open"] = row["high"] = row["low"] = row["close"] = 2.0
                row["pre_close"] = 2.0
                row["adj_factor"] = 2.0
            if row["trade_date"] == d2:
                # A suspended valuation the supplier gave no factor for.
                row["adj_factor"] = None
        writer = LakePartitionWriter(
            lake_root=tmp_path / "lake", catalog_store=fx.catalog_store
        )
        writer.write_partition(
            "etf_bar_daily",
            pl.DataFrame(rows, schema=raw_etf.schema),
            partition_key=str(d1.year),
        )

        pts = load_adjusted_close_series(
            fx.lake_query,
            instrument_ids=[_DEF_ETF_ID],
            start_date=d1,
            clock=QueryClock.post_close(d3),
        )[_DEF_ETF_ID]

        assert [day for day, _ in pts] == [d1, d3]
        assert [px for _, px in pts] == pytest.approx([4.0, 4.0], rel=1 - 1e-9)
    finally:
        fx.close()


def test_walk_forward_slice_panel_preserves_pre_window_index_for_benchmark_ma() -> None:
    """Regression (#19): _slice_panel preserves causal pre-window index close."""
    import numpy as np
    from ditto_application.processes.execution.dual_speed_backtest import _slice_panel
    from ditto_backtest.vectorized.engine import VectorizedBacktestEngine
    from ditto_backtest.vectorized.models import (
        VectorizedBacktestConfig,
        VectorizedMarketPanel,
    )

    t_len = 120
    dates = tuple(
        (date(2025, 1, 2) + timedelta(days=i)).isoformat() for i in range(t_len)
    )
    # Strictly declining bear market: 100.0 * 0.995^t
    c = (100.0 * (0.995 ** np.arange(t_len, dtype=np.float64)))[:, None]
    close = np.hstack([c, c * 1.05])
    false_b = np.zeros((t_len, 2), dtype=np.bool_)
    panel = VectorizedMarketPanel(
        dates=dates,
        instrument_ids=(1, 2),
        open=close.copy(),
        close=close,
        vwap=close.copy(),
        is_suspended=false_b,
        is_one_word_limit=false_b,
        is_limit_up=false_b,
        is_limit_down=false_b,
        adv_20d=np.full((t_len, 2), 1e9, dtype=np.float64),
        volatility_20d=np.full((t_len, 2), 0.02, dtype=np.float64),
    )
    # OOS fold covers indices 60..119 (60 days), with benchmark_ma_window=60.
    oos_panel = _slice_panel(panel, list(range(60, 120)))
    assert oos_panel.pre_window_index_close is not None
    assert oos_panel.pre_window_index_close.size == 60

    eng = VectorizedBacktestEngine()
    res = eng.run(
        oos_panel,
        signals=np.ones((60, 2), dtype=np.float64),
        config=VectorizedBacktestConfig(
            rebalance_freq="daily",
            top_k=2,
            benchmark_ma_window=60,
            commission_rate=0.0,
            stamp_duty_rate=0.0,
            transfer_fee_rate=0.0,
            base_slippage_bps=0.0,
            impact_model="none",
        ),
    )
    # With pre_window_index_close preserved, bear-market filter stays active from day 1!
    assert res.benchmark_ma_off_days > 50


@pytest.mark.integration
def test_wave2_on_eod_signal_ready_exercises_kill_switch_and_gates_buys(
    tmp_path: Path,
) -> None:
    """Regression (Spec A3): on_eod_signal_ready invokes KillSwitch & gates buys."""
    from ditto_application.processes.execution.signal_readiness_gate import (
        default_wave2_kill_switch_policy,
    )

    assert default_wave2_kill_switch_policy().halt_drawdown is not None

    ks_policy = KillSwitchPolicy(
        alert_drawdown=0.05,
        halt_drawdown=0.10,
        halt_concentration=0.10,
    )
    fx = _seed_cross_asset_lake(tmp_path, kill_switch_policy=ks_policy)
    try:
        spec = _make_spec(
            "strat-ks-eod",
            allocation=AllocationRebalanceBlock(
                rebalance_freq="daily",
                enter_rank=2,
                allocation_method="equal_weight",
            ),
        )
        fx.strategy_store.save(spec)

        sig_date = fx.days[25]
        receipt = fx.wave2.on_eod_signal_ready(sig_date)
        assert len(receipt.precheck_results) == 1
        precheck = receipt.precheck_results[0]
        assert precheck.passed is False
        assert precheck.kill_switch_decision is not None
        assert precheck.kill_switch_decision.level is KillSwitchLevel.HALT_NEW_ORDERS
        assert precheck.blocked_buy_count > 0

        # Persisted signal package MUST have regime_active=False, explicit reason,
        # and ZERO buy items!
        saved_pkgs = fx.signal_store.list_by_date(sig_date, strategy_id="strat-ks-eod")
        assert len(saved_pkgs) == 1
        assert saved_pkgs[0].regime_active is False
        assert "kill_switch" in saved_pkgs[0].regime_note
        assert all(item.direction != "buy" for item in saved_pkgs[0].items)
    finally:
        fx.close()


@pytest.mark.pit
def test_empty_portfolio_run_does_not_require_a_future_session(tmp_path: Path) -> None:
    fx = _seed_cross_asset_lake(tmp_path, num_days=3)
    try:
        auto, _, _, daily = _netting_example(fx, weekly_first=True)
        assert SQLiteStrategyPortfolioStore(fx.pools[0]).delete("mixed")
        assert (
            auto.generate_active_portfolio_packages(
                clock=QueryClock.post_close(fx.days[-1]),
                pkg_by_strategy={daily.strategy_id: daily},
            )
            == ()
        )
    finally:
        fx.close()
