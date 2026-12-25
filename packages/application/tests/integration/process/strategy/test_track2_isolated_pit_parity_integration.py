"""PIT & parity integration tests for isolated vs persisted Track 2 backtests."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import polars as pl
import pytest
from ditto_application.contracts.core import CostConfig
from ditto_application.exceptions import AppValidationError
from ditto_application.processes.execution.backtest_process import (
    BacktestServiceOptions,
)
from ditto_application.processes.execution.dual_speed_backtest import (
    DualSpeedBacktestService,
)
from ditto_application.processes.research.sdk import (
    backtest_track2 as sdk_backtest_track2,
)
from ditto_application.processes.strategy.track2_runner import (
    Track2RunRequest,
    run_strategy_track2,
    run_strategy_track2_isolated,
)
from ditto_application.research import open_research_client
from ditto_apps.registry.infra.workstation_storage import (
    initialize_workstation_storage,
)
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.lake.cache import LakeHotCache
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.schemas import get_lake_schema
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.reference.store import ReferenceStore
from ditto_data.services.lake_market import LakeMarketReader
from ditto_features.panel.panel_builder import FactorPanelBuilder
from ditto_kernel.reference import InstrumentMasterRow, TaxonomySectorRow
from ditto_platform.foundation import SQLitePool
from ditto_strategy.services.strategy_run_service import StrategyRunLifecycleStore
from ditto_strategy.specs import (
    AllocationRebalanceBlock,
    AlphaFactorTerm,
    AlphaRankingBlock,
    ExecutionAssumptionsBlock,
    RegimeExitBlock,
    StrategySpec,
    UniverseMaskBlock,
)
from ditto_strategy.storage.sqlite.strategy_run_store import (
    SQLiteStrategyRunReader,
    SQLiteStrategyRunWriter,
)


def _trading_days(start: date, end: date) -> list[date]:
    days: list[date] = []
    cur = start
    while cur <= end:
        if cur.weekday() < 5:
            days.append(cur)
        cur += timedelta(days=1)
    return days


def _make_spec() -> StrategySpec:
    now = datetime(2026, 5, 1, 16, 0, tzinfo=UTC)
    return StrategySpec(
        strategy_id="strat-isolated-parity",
        version=1,
        name="Isolated Parity Strategy",
        universe=UniverseMaskBlock(
            asset_class="stock",
            min_listing_days=0,
            min_adv_20d=0.0,
            exclude_st=False,
            exclude_suspended=False,
            exclude_one_word_limit=False,
        ),
        alpha=AlphaRankingBlock(
            factors=(
                AlphaFactorTerm(
                    name="mom3",
                    expression="ts_pct_change(eq.close, 3)",
                ),
            ),
            top_k=2,
        ),
        allocation=AllocationRebalanceBlock(
            enter_rank=2,
            exit_rank=3,
            rebalance_freq="daily",
            allocation_method="equal_weight",
            max_single_weight=0.60,
            cash_target=0.05,
        ),
        regime=RegimeExitBlock(),
        execution=ExecutionAssumptionsBlock(
            price_mode="next_open",
            commission_rate=0.0003,
            stamp_duty_rate=0.0005,
            base_slippage_bps=2.0,
            impact_model="none",
            max_adv_participation=0.20,
        ),
        created_at=now,
        updated_at=now,
    )


def _write_lake(
    root: Path,
    *,
    sentinel_after_cutoff: bool = False,
) -> tuple[ReferenceStore, LakeMarketReader, DualSpeedBacktestService]:
    ref_store = ReferenceStore(root)
    cat_store = LakeCatalogStore(root)
    writer = LakePartitionWriter(lake_root=root / "lake", catalog_store=cat_store)
    reader = LakePartitionReader(lake_root=root / "lake")
    cache = LakeHotCache(reader=reader, catalog_store=cat_store)
    lake_query = LakeQueryService(cache=cache, reference_store=ref_store)
    lake_market = LakeMarketReader(
        lake_query=lake_query, reference_store=ref_store, catalog_store=cat_store
    )

    days = _trading_days(date(2026, 4, 1), date(2026, 6, 30))
    open_set = set(days)
    cal_rows: list[tuple[date, bool]] = []
    cur = days[0]
    while cur <= days[-1]:
        cal_rows.append((cur, cur in open_set))
        cur += timedelta(days=1)
    ref_store.upsert_trading_calendar("SSE", cal_rows)
    ref_store.upsert_instruments(
        [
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
    )
    ref_store.upsert_taxonomy_sectors(
        [
            TaxonomySectorRow(
                taxonomy="sw_pit", sector_code="SW_ELEC", sector_name="电子", level=1
            )
        ]
    )

    cutoff = date(2026, 6, 10)
    eq_rows: list[dict[str, object]] = []
    val_rows: list[dict[str, object]] = []
    ind_rows: list[dict[str, object]] = []
    for i in range(1, 5):
        px = 10.0 + i * 3.0
        for idx, d in enumerate(days):
            pre_close = round(px, 2)
            # Trigger ranking rotation on 2026-06-03 and a sharp move on 2026-06-10.
            if sentinel_after_cutoff and d >= cutoff:
                ret = 0.095 if i == 1 else -0.095
                close = round(
                    pre_close * 4.0
                    if d == cutoff and i == 1
                    else pre_close * (1.0 + ret),
                    2,
                )
                open_p = round(
                    pre_close * 3.5
                    if d == cutoff and i == 1
                    else pre_close * (1.0 + ret * 0.5),
                    2,
                )
                up_limit = round(max(open_p, close) * 1.10, 2)
                down_limit = round(min(open_p, close) * 0.90, 2)
            else:
                if d == cutoff:
                    ret = 0.08 if i == 1 else (-0.06 if i == 4 else 0.02)
                elif d == date(2026, 6, 3):
                    ret = 0.07 if i == 1 else -0.02
                else:
                    ret = (0.008 if idx % 3 == 0 else -0.004) + 0.001 * i
                up_limit = round(pre_close * 1.10, 2)
                down_limit = round(pre_close * 0.90, 2)
                close = round(
                    max(1.0, min(up_limit, max(down_limit, pre_close * (1.0 + ret)))), 2
                )
                open_p = round(
                    max(down_limit, min(up_limit, pre_close * (1.0 + ret * 0.4))), 2
                )
            high = round(max(open_p, close) * 1.005, 2)
            low = round(min(open_p, close) * 0.995, 2)
            vol = 4_000_000.0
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
            val_rows.append(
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
                "l1_code": "SW_ELEC",
                "raw_effective_from": date(2020, 1, 1),
                "effective_from": date(2020, 1, 1),
                "effective_to": date(9999, 12, 31),
                "available_date": date(2020, 1, 1),
            }
        )

    writer.write_partition("eq_bar_daily", pl.DataFrame(eq_rows), partition_key="2026")
    writer.write_partition(
        "eq_valuation_daily", pl.DataFrame(val_rows), partition_key="2026"
    )
    writer.write_partition(
        "ref_industry_intervals", pl.DataFrame(ind_rows), partition_key="all"
    )

    div_schema = get_lake_schema("corp_dividend_events")
    div_row: dict[str, object] = dict.fromkeys(div_schema)
    div_row.update(
        {
            "instrument_id": 4,
            "ann_date": date(2026, 6, 9),
            "available_date": date(2026, 6, 10),
            "event_key": "div-4-2026-06-10",
            "ex_date": date(2026, 6, 10),
            "record_date": date(2026, 6, 9),
            "pay_date": date(2026, 6, 10),
            "cash_div_per_share_pretax": 25.0 if sentinel_after_cutoff else 2.5,
            "stock_div_per_share": 0.0,
            "stage": "实施",
            "is_cancelled": False,
            "superseded_date": date(9999, 12, 31),
        }
    )
    writer.write_partition(
        "corp_dividend_events",
        pl.DataFrame([div_row], schema=div_schema),
        partition_key="all",
    )

    panel_builder = FactorPanelBuilder(
        lake_query=lake_query, reference_store=ref_store, catalog_store=cat_store
    )
    dual_speed = DualSpeedBacktestService(
        panel_builder=panel_builder,
        state_root=root,
    )
    return ref_store, lake_market, dual_speed


def _init_workstation_db(root: Path) -> Path:
    ws_path = root / "workstation" / "workstation.sqlite"
    ws_path.parent.mkdir(parents=True, exist_ok=True)
    pool = SQLitePool(str(ws_path), synchronous="FULL")
    try:
        initialize_workstation_storage(pool)
    finally:
        pool.close_all()
    return ws_path


def _table_row_counts(ws_path: Path) -> dict[str, int]:
    with closing(sqlite3.connect(ws_path)) as conn:
        return {
            tbl: int(conn.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0])
            for tbl in (
                "backtest_run",
                "strategy_trial_counter",
                "strategy_trial_dedup",
            )
        }


@pytest.mark.integration
@pytest.mark.pit
def test_isolated_and_persisted_track2_match_pre_open_post_close_and_custom_cost(
    tmp_path: Path,
) -> None:
    """PRE_OPEN truncation, custom cost_config parity, zero writes, & sentinel."""
    iso_root = tmp_path / "iso_root"
    persisted_ws_root = tmp_path / "persisted_ws"
    sentinel_root = tmp_path / "sentinel_root"
    iso_ws = _init_workstation_db(iso_root)
    persisted_ws = _init_workstation_db(persisted_ws_root)
    _init_workstation_db(sentinel_root)

    _, lake_market, dual_speed = _write_lake(iso_root, sentinel_after_cutoff=False)
    _, sentinel_market, sentinel_dual = _write_lake(
        sentinel_root, sentinel_after_cutoff=True
    )

    spec = _make_spec()
    start = date(2026, 6, 1)
    end = date(2026, 6, 10)
    as_of = date(2026, 6, 10)
    initial_cash = 500_000.0
    custom_cost = CostConfig(
        commission_rate=0.0015,
        commission_min=12.0,
        stamp_duty_rate=0.001,
        slippage_bps=20.0,
        price_mode="next_open",
        max_adv_participation=0.05,
    )

    # 1. PRE_OPEN isolated direct call vs ResearchClient vs top-level sdk vs persisted.
    pre_req = Track2RunRequest(
        spec=spec,
        start_date=start,
        end_date=end,
        as_of_date=as_of,
        initial_cash=initial_cash,
        phase="PRE_OPEN",
        cost_config=custom_cost,
    )
    iso_pre = run_strategy_track2_isolated(
        pre_req, lake_market=lake_market, dual_speed=dual_speed
    )
    iso_pre_default = run_strategy_track2_isolated(
        Track2RunRequest(
            spec=spec,
            start_date=start,
            end_date=end,
            as_of_date=as_of,
            initial_cash=initial_cash,
            phase="PRE_OPEN",
            cost_config=None,
        ),
        lake_market=lake_market,
        dual_speed=dual_speed,
    )
    rc_pre = open_research_client(iso_root, read_only=True).backtest_track2(
        spec,
        start_date=start,
        end_date=end,
        as_of_date=as_of,
        initial_cash=initial_cash,
        phase="PRE_OPEN",
        cost_config=custom_cost,
    )
    sdk_pre = sdk_backtest_track2(
        iso_root,
        spec,
        start_date=start,
        end_date=end,
        as_of_date=as_of,
        initial_cash=initial_cash,
        phase="PRE_OPEN",
        cost_config=custom_cost,
    )
    iso_pre_implicit_as_of = run_strategy_track2_isolated(
        Track2RunRequest(
            spec=spec,
            start_date=start,
            end_date=end,
            as_of_date=None,
            initial_cash=initial_cash,
            phase="PRE_OPEN",
            cost_config=custom_cost,
        ),
        lake_market=lake_market,
        dual_speed=dual_speed,
    )

    persisted_pool = SQLitePool(str(persisted_ws), synchronous="FULL")
    try:
        run_reader = SQLiteStrategyRunReader(persisted_pool)
        run_writer = SQLiteStrategyRunWriter(persisted_pool)
        run_service = StrategyRunLifecycleStore(run_reader, run_writer)
        persisted_pre = run_strategy_track2(
            pre_req,
            lake_market=lake_market,
            dual_speed=dual_speed,
            backtest_services=BacktestServiceOptions(run_service=run_service),
        )

        # Effective cutoff strictly truncates 2026-06-10 bar & dividend.
        assert iso_pre.nav_series[-1][0] == "2026-06-09"
        assert persisted_pre.screen.result.dates[-1] == "2026-06-09"
        assert "2026-06-10" not in {d for d, _ in iso_pre.nav_series}

        # Custom cost_config materially changes fees & slippage vs spec defaults.
        assert iso_pre.fill_log, "expected fills during rebalance window"
        assert iso_pre.alpha_stats.total_fees > iso_pre_default.alpha_stats.total_fees
        assert (
            iso_pre.alpha_stats.total_slippage
            > iso_pre_default.alpha_stats.total_slippage
        )

        # 100% day-by-day parity across isolated, ResearchClient, SDK, and persisted.
        expected_nav = tuple(
            zip(
                persisted_pre.screen.result.dates,
                persisted_pre.screen.result.nav,
                strict=True,
            )
        )
        assert iso_pre.nav_series == expected_nav
        assert iso_pre_implicit_as_of.nav_series == expected_nav
        assert rc_pre.nav_series == expected_nav
        assert sdk_pre.nav_series == expected_nav
        assert iso_pre.final_nav == persisted_pre.final_nav
        assert rc_pre.final_nav == persisted_pre.final_nav
        assert len(iso_pre.fill_log) == persisted_pre.total_trades
        assert iso_pre.alpha_stats.total_fees == persisted_pre.screen.result.total_fees
        assert (
            iso_pre.alpha_stats.total_slippage
            == persisted_pre.screen.result.total_slippage
        )

        # Isolated runs wrote ZERO rows to workstation.sqlite.
        assert _table_row_counts(iso_ws) == {
            "backtest_run": 0,
            "strategy_trial_counter": 0,
            "strategy_trial_dedup": 0,
        }

        # 2. Adjacent boundary: POST_CLOSE includes 2026-06-10 and matches persisted.
        post_req = Track2RunRequest(
            spec=spec,
            start_date=start,
            end_date=end,
            as_of_date=as_of,
            initial_cash=initial_cash,
            phase="POST_CLOSE",
            cost_config=custom_cost,
        )
        iso_post = run_strategy_track2_isolated(
            post_req, lake_market=lake_market, dual_speed=dual_speed
        )
        persisted_post = run_strategy_track2(
            post_req,
            lake_market=lake_market,
            dual_speed=dual_speed,
            backtest_services=BacktestServiceOptions(run_service=run_service),
        )
        assert iso_post.nav_series[-1][0] == "2026-06-10"
        assert iso_post.nav_series == tuple(
            zip(
                persisted_post.screen.result.dates,
                persisted_post.screen.result.nav,
                strict=True,
            )
        )
        assert iso_post.final_nav != iso_pre.final_nav

        # 3. Future-sentinel invariant: mutating >= 2026-06-10 cannot move PRE_OPEN.
        iso_sentinel = run_strategy_track2_isolated(
            pre_req, lake_market=sentinel_market, dual_speed=sentinel_dual
        )
        persisted_sentinel = run_strategy_track2(
            pre_req,
            lake_market=sentinel_market,
            dual_speed=sentinel_dual,
            backtest_services=BacktestServiceOptions(run_service=run_service),
        )
        assert iso_sentinel.nav_series == iso_pre.nav_series
        assert [
            (f.event_time, int(f.instrument_id), f.filled_quantity, f.fill_price, f.fee)
            for f in iso_sentinel.fill_log
        ] == [
            (f.event_time, int(f.instrument_id), f.filled_quantity, f.fill_price, f.fee)
            for f in iso_pre.fill_log
        ]
        assert persisted_sentinel.screen.result.nav == persisted_pre.screen.result.nav
    finally:
        persisted_pool.close_all()

    # 4. Adjacent empty-window refusal when PRE_OPEN steps cutoff before start_date.
    with pytest.raises(AppValidationError) as exc_info:
        run_strategy_track2_isolated(
            Track2RunRequest(
                spec=spec,
                start_date=date(2026, 6, 10),
                end_date=date(2026, 6, 10),
                as_of_date=date(2026, 6, 10),
                initial_cash=initial_cash,
                phase="PRE_OPEN",
            ),
            lake_market=lake_market,
            dual_speed=dual_speed,
        )
    assert exc_info.value.error_code == "INVALID_DATE_RANGE"

    with pytest.raises(AppValidationError) as rc_exc:
        open_research_client(iso_root, read_only=True).backtest_track2(
            spec,
            start_date=date(2026, 6, 10),
            end_date=date(2026, 6, 10),
            as_of_date=date(2026, 6, 10),
            initial_cash=initial_cash,
            phase="PRE_OPEN",
        )
    assert rc_exc.value.error_code == "INVALID_DATE_RANGE"
