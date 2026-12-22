"""PR-2 integration tests: Cross-Wave Tier 1/2 Signal Gate, B20, Hooks, and D7."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import polars as pl
import pytest
from ditto_application.processes.alerts.evaluators import (
    evaluate_upcoming_corporate_events_3d,
)
from ditto_application.processes.markets.calendar_workspace import (
    MarketsCalendarService,
)
from ditto_application.queries.fundamental import FundamentalQueryFacade
from ditto_backtest.lake_provider import (
    load_lake_cash_dividends,
)
from ditto_data.catalog.lake_catalog_store import (
    IngestionRunInput,
    LakeCatalogStore,
)
from ditto_data.ingestion.signal_gate import (
    evaluate_cross_wave_signal_gate,
)
from ditto_data.ingestion.wave_scheduler import (
    DataLakeWaveScheduler,
    WaveSchedulerHooks,
    WaveTaskPayload,
)
from ditto_data.ingestion.waves import WAVE_DEFINITIONS
from ditto_data.lake.cache import LakeHotCache
from ditto_data.lake.layout import LAKE_DATASET_SPECS
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.reference.store import ReferenceStore
from ditto_data.services.fundamental_store import FundamentalStore
from ditto_data.services.lake_market import LakeMarketReader
from ditto_execution.storage.sqlite.account_journal import SqliteAccountEventJournal
from ditto_execution.storage.sqlite.market_workspace import SqliteMarketWorkspaceStore
from ditto_execution.storage.sqlite.schema import EXECUTION_DDL
from ditto_execution.storage.sqlite.signal_plans import SqliteSignalExecutionPlanStore
from ditto_features.panel.strategy_dependencies import (
    extract_strategies_ast_datasets,
)
from ditto_kernel import InstrumentId
from ditto_kernel.query_clock import QueryClock
from ditto_kernel.reference import InstrumentMasterRow
from ditto_platform.foundation.db.sqlite_pool import SQLitePool
from ditto_platform.foundation.storage.sqlite_client import SQLiteClient
from ditto_portfolio.account_ledger import (
    AccountDefinition,
    AccountEventDraft,
    AccountEventSource,
    AccountEventType,
    AccountKind,
    FlowPosition,
    create_account_event,
)
from ditto_strategy.specs.models import (
    AlphaFactorTerm,
    AlphaRankingBlock,
    StrategySpec,
    UniverseMaskBlock,
)
from ditto_strategy.specs.store import (
    EodSignalItem,
    EodSignalPackage,
    SQLiteEodSignalStore,
)


def _seed_calendar(store: ReferenceStore, start: date, end: date) -> None:
    days: list[tuple[date, bool]] = []
    cur = start
    while cur <= end:
        days.append((cur, cur.weekday() < 5))
        cur += timedelta(days=1)
    store.upsert_trading_calendar("SSE", days)


def _seed_stock(store: ReferenceStore, iid: int, ts_code: str) -> None:
    store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=iid,
                ts_code=ts_code,
                ticker=ts_code.split(".", maxsplit=1)[0],
                name=f"Stock-{iid}",
                asset_class="stock",
                exchange="SSE" if ts_code.endswith(".SH") else "SZSE",
                board="main",
                is_active=True,
            )
        ]
    )


def _equity_daily_frame(day: date) -> pl.DataFrame:
    return pl.DataFrame(
        {
            "instrument_id": [1],
            "trade_date": [day],
            "open": [10.0],
            "high": [10.5],
            "low": [9.8],
            "close": [10.2],
            "pre_close": [10.0],
            "volume": [1000.0],
            "amount": [10200.0],
            "adj_factor": [1.0],
            "up_limit": [11.0],
            "down_limit": [9.0],
            "limit_rule": ["main_10pct"],
            "is_suspended": [False],
            "adj_status": ["OK"],
        }
    )


def _limit_list_frame(day: date) -> pl.DataFrame:
    return pl.DataFrame(
        {
            "instrument_id": [1],
            "trade_date": [day],
            "limit_type": ["U"],
            "limit_turnover_amount": [50000.0],
            "open_times": [0],
            "limit_times": [1],
        }
    )


def _etf_daily_frame(day: date) -> pl.DataFrame:
    return pl.DataFrame(
        {
            "instrument_id": [2],
            "trade_date": [day],
            "open": [4.0],
            "high": [4.1],
            "low": [3.95],
            "close": [4.05],
            "pre_close": [4.0],
            "volume": [10000.0],
            "amount": [40500.0],
            "adj_factor": [1.0],
            "adj_status": ["OK"],
            "up_limit": [4.4],
            "down_limit": [3.6],
            "limit_rule": ["etf_10pct"],
        }
    )


def _etf_nav_frame(day: date) -> pl.DataFrame:
    return pl.DataFrame(
        {
            "instrument_id": [2],
            "trade_date": [day],
            "available_date": [day + timedelta(days=1)],
            "unit_nav": [4.04],
            "accum_nav": [4.04],
            "fund_shares": [1_000_000.0],
            "share_available_date": [day + timedelta(days=1)],
        }
    )


@pytest.mark.integration
def test_b20_empty_master_and_open_day_zero_rows_never_succeed(
    tmp_path: Path,
) -> None:
    """B20: empty master or 0-row open-day daily table becomes empty_suspect."""
    ref_store = ReferenceStore(tmp_path / "state")
    cat_store = LakeCatalogStore(tmp_path / "state")
    _seed_calendar(ref_store, date(2026, 6, 1), date(2026, 6, 30))
    writer = LakePartitionWriter(lake_root=tmp_path / "lake", catalog_store=cat_store)
    reader = LakePartitionReader(lake_root=tmp_path / "lake")

    empty_limit = pl.DataFrame(
        schema={
            "instrument_id": pl.Int64,
            "ticker": pl.String,
            "trade_date": pl.Date,
        }
    )
    scheduler = DataLakeWaveScheduler(
        reference_store=ref_store,
        catalog_store=cat_store,
        lake_writer=writer,
        lake_reader=reader,
        task_handlers={
            "eq_limit_hit_daily": lambda d: WaveTaskPayload(
                frame=empty_limit, partition_key=str(d.year), source="tushare"
            ),
            "eq_margin_daily": lambda d: WaveTaskPayload(
                frame=empty_limit, partition_key=str(d.year), source="tushare"
            ),
        },
    ).with_empty_suspect_policy(max_attempts=1, backoff_seconds=0.0)

    # 1. Empty instrument_master -> empty_suspect (empty_instrument_master)
    r1 = scheduler.run_single_dataset(
        "eq_limit_hit_daily", target_date=date(2026, 6, 5), wave="wave2"
    )
    assert r1.status == "empty_suspect"
    assert r1.error_message is not None
    assert "empty_instrument_master" in r1.error_message

    # 2. Seed instrument_master -> still empty_suspect on open trading day!
    _seed_stock(ref_store, 1, "000001.SZ")
    r2 = scheduler.run_single_dataset(
        "eq_margin_daily", target_date=date(2026, 6, 5), wave="wave4"
    )
    assert r2.status == "empty_suspect"
    assert r2.error_message is not None
    assert "zero_rows_not_published_on_open_trading_day" in r2.error_message


@pytest.mark.integration
def test_cross_wave_tier1_blocks_tier2_degrades_wave3_recovers_wave4_never_triggers(
    tmp_path: Path,
) -> None:
    """PR-2 A1: Tier 1 blocks, Tier 2 degrades+alerts, W3 recovers, W4 never."""
    # Verify smart_limit_list is not permission-degradable & wave flags match.
    assert (
        LAKE_DATASET_SPECS["eq_limit_hit_daily"].auxiliary_permission_degradable
        is False
    )
    assert WAVE_DEFINITIONS["wave2"].triggers_eod_signal is True
    assert WAVE_DEFINITIONS["wave3"].can_recover_eod_signal is True
    assert WAVE_DEFINITIONS["wave4"].triggers_eod_signal is False
    assert WAVE_DEFINITIONS["wave4"].can_recover_eod_signal is False

    ref_store = ReferenceStore(tmp_path / "state")
    cat_store = LakeCatalogStore(tmp_path / "state")
    _seed_calendar(ref_store, date(2026, 6, 1), date(2026, 6, 30))
    _seed_stock(ref_store, 1, "000001.SZ")
    ref_store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=2,
                ts_code="510300.SH",
                ticker="510300",
                name="沪深300ETF",
                asset_class="etf",
                exchange="SSE",
                etf_category="broad_index",
                is_active=True,
            )
        ]
    )
    writer = LakePartitionWriter(lake_root=tmp_path / "lake", catalog_store=cat_store)
    reader = LakePartitionReader(lake_root=tmp_path / "lake")

    target = date(2026, 6, 5)
    etf_should_fail = {"flag": True}
    ref_div_should_fail = {"flag": True}
    signals_emitted: list[tuple[date, tuple[str, ...]]] = []
    tier2_alerts: list[tuple[date, tuple[str, ...]]] = []

    def _etf_handler(d: date) -> WaveTaskPayload:
        if etf_should_fail["flag"]:
            raise RuntimeError("etf_daily upstream timeout")
        return WaveTaskPayload(
            frame=_etf_daily_frame(d), partition_key=str(d.year), source="tushare"
        )

    def _ref_div_handler(_d: date) -> WaveTaskPayload:
        if ref_div_should_fail["flag"]:
            raise RuntimeError("ref_dividend transient outage")
        return WaveTaskPayload(frame=pl.DataFrame(), partition_key="all")

    scheduler = DataLakeWaveScheduler(
        reference_store=ref_store,
        catalog_store=cat_store,
        lake_writer=writer,
        lake_reader=reader,
        task_handlers={
            "eq_bar_daily": lambda d: WaveTaskPayload(
                frame=_equity_daily_frame(d),
                partition_key=str(d.year),
                source="tushare",
            ),
            "etf_bar_daily": _etf_handler,
            "eq_limit_hit_daily": lambda d: WaveTaskPayload(
                frame=_limit_list_frame(d),
                partition_key=str(d.year),
                source="tushare",
            ),
            "corp_dividend_events": _ref_div_handler,
        },
        on_eod_signal_ready=lambda d, *, degraded_datasets=(): signals_emitted.append(
            (d, degraded_datasets)
        ),
    ).with_hooks(
        WaveSchedulerHooks(
            on_tier2_degraded_alert=lambda d, ds: tier2_alerts.append((d, ds)),
        )
    )

    # 1. Wave 1: eq_bar_daily succeeds; etf_bar_daily (Tier 1) &
    # corp_dividend_events (Tier 2) FAIL.
    w1 = scheduler.run_wave("wave1", target_date=target)
    assert "etf_bar_daily" in w1.failed_datasets

    # 2. Wave 2: eq_limit_hit_daily succeeds, corp_dividend_events (Tier 2) still fails.
    # Because Wave 1 Tier 1 etf_bar_daily failed, Wave 2 MUST block EOD signal!
    w2 = scheduler.run_wave("wave2", target_date=target)
    assert w2.triggered_downstream_signal is False
    assert "etf_bar_daily" in w2.blocked_tier1_datasets
    assert signals_emitted == []

    # 3. Wave 3: etf_daily recovers! Tier 1 is now all ready, while Tier 2 ref_dividend
    # is still failed -> Wave 3 recovers EOD signal ONCE with degraded_datasets!
    etf_should_fail["flag"] = False
    w3 = scheduler.run_wave("wave3", target_date=target)
    assert w3.triggered_downstream_signal is True
    assert w3.blocked_tier1_datasets == ()
    assert "corp_dividend_events" in w3.degraded_signal_datasets
    assert len(signals_emitted) == 1
    assert signals_emitted[0][0] == target
    assert "corp_dividend_events" in signals_emitted[0][1]
    assert len(tier2_alerts) == 1
    assert "corp_dividend_events" in tier2_alerts[0][1]
    anomalies = cat_store.list_dq_anomalies(dataset_key="eod_signal", limit=10)
    assert any(a.rule_code == "EOD_SIGNAL_TIER2_DEGRADED" for a in anomalies)

    # 4. Re-running Wave 3 on the same date MUST NOT re-trigger EOD signal (idempotent)!
    w3_again = scheduler.run_wave("wave3", target_date=target)
    assert w3_again.triggered_downstream_signal is False
    assert len(signals_emitted) == 1

    # 5. Wave 4 on next day NEVER triggers EOD signal even if all handlers succeed.
    next_day = date(2026, 6, 8)
    w4 = scheduler.run_wave("wave4", target_date=next_day)
    assert w4.triggered_downstream_signal is False
    assert len(signals_emitted) == 1


@pytest.mark.integration
def test_active_strategy_dsl_dependency_promotes_dataset_to_tier1_and_persists_degraded(
    tmp_path: Path,
) -> None:
    """Active strategy DSL expressions dynamically promote datasets to Tier 1."""
    now = datetime(2026, 6, 1, 9, 0, tzinfo=UTC)
    spec = StrategySpec(
        strategy_id="strat-flow",
        version=1,
        name="Moneyflow + Margin",
        universe=UniverseMaskBlock(exclude_st=True),
        alpha=AlphaRankingBlock(
            factors=(
                AlphaFactorTerm(
                    name="flow",
                    expression="cs_rank(eq.net_amount)",
                    weight=0.5,
                ),
                AlphaFactorTerm(
                    name="margin",
                    expression="cs_zscore(eq.pledge_ratio)",
                    weight=0.5,
                ),
            ),
            top_k=5,
        ),
        created_at=now,
        updated_at=now,
    )
    deps = extract_strategies_ast_datasets([spec])
    assert {"eq_moneyflow_daily", "corp_equity_pledge_weekly"}.issubset(deps)

    # Verify EodSignalPackage persists and round-trips degraded_datasets in SQLite.
    pool = SQLitePool(str(tmp_path / "workstation.sqlite"))
    sig_store = SQLiteEodSignalStore(pool)
    sig_store.init_schema()
    pkg = EodSignalPackage(
        package_id="pkg-1",
        strategy_id="strat-flow",
        strategy_version=1,
        strategy_name="Moneyflow + Margin",
        signal_date=date(2026, 6, 5),
        intended_trade_date=date(2026, 6, 8),
        spec_hash="hash-1",
        created_at=now,
        items=(
            EodSignalItem(
                signal_id="sig-1",
                instrument_id=1,
                ts_code="000001.SZ",
                name="Stock-1",
                direction="buy",
                target_weight=0.2,
                score=1.0,
                rank=1,
                reference_price=10.2,
            ),
        ),
        degraded_datasets=("corp_dividend_events",),
    )
    sig_store.save_package(pkg)
    loaded = sig_store.list_by_date(date(2026, 6, 5))
    assert len(loaded) == 1
    assert loaded[0].degraded_datasets == ("corp_dividend_events",)


@pytest.mark.integration
def test_wave1_master_refresh_hook_and_weekly_reconcile_isolation(
    tmp_path: Path,
) -> None:
    """Wave 1 refreshes master/aliases (fail-closed if empty); weekly isolated."""
    ref_store = ReferenceStore(tmp_path / "state")
    cat_store = LakeCatalogStore(tmp_path / "state")
    _seed_calendar(ref_store, date(2026, 6, 1), date(2026, 6, 30))
    writer = LakePartitionWriter(lake_root=tmp_path / "lake", catalog_store=cat_store)
    reader = LakePartitionReader(lake_root=tmp_path / "lake")

    # 1. Empty master + failing refresh -> aborts Wave 1 fail-closed!
    abort_sched = DataLakeWaveScheduler(
        reference_store=ref_store,
        catalog_store=cat_store,
        lake_writer=writer,
        lake_reader=reader,
        task_handlers={
            "eq_bar_daily": lambda d: WaveTaskPayload(
                frame=_equity_daily_frame(d), partition_key=str(d.year)
            )
        },
    ).with_hooks(
        WaveSchedulerHooks(
            on_refresh_master=lambda _d: (_ for _ in ()).throw(
                RuntimeError("tushare stock_basic 503")
            ),
        )
    )
    aborted = abort_sched.run_wave("wave1", target_date=date(2026, 6, 5))
    assert aborted.failed_datasets == ("instrument_master",)
    assert aborted.outcomes == ()

    # 2. Seed master -> failing refresh records DQ anomaly and continues Wave 1!
    _seed_stock(ref_store, 1, "000001.SZ")
    cont = abort_sched.run_wave("wave1", target_date=date(2026, 6, 5))
    assert "eq_bar_daily" not in cont.failed_datasets
    anomalies = cat_store.list_dq_anomalies(dataset_key="instrument_master", limit=10)
    assert any(a.rule_code == "MASTER_REFRESH_FAILED" for a in anomalies)

    # 3. Weekly reconcile exception is isolated and never crashes weekly wave.
    reconcile_called: list[date] = []

    def _boom_reconcile(d: date) -> object:
        reconcile_called.append(d)
        raise RuntimeError("eltdx offline")

    weekly_sched = DataLakeWaveScheduler(
        reference_store=ref_store,
        catalog_store=cat_store,
        lake_writer=writer,
        lake_reader=reader,
        task_handlers={},
    ).with_hooks(WaveSchedulerHooks(on_weekly_dividend_reconcile=_boom_reconcile))
    w_rep = weekly_sched.run_wave("weekly", target_date=date(2026, 6, 6))
    assert reconcile_called == [date(2026, 6, 6)]
    assert w_rep.failed_datasets == ()


@pytest.mark.integration
def test_d7_unified_dividend_consumers_and_raw_annotated_inspection(
    tmp_path: Path,
) -> None:
    """D7: Backtest, Alerts, Calendar all resolve Shenhua [0.46,2.51,2.97] -> 2.97."""
    ref_store = ReferenceStore(tmp_path / "state")
    cat_store = LakeCatalogStore(tmp_path / "state")
    _seed_calendar(ref_store, date(2017, 3, 1), date(2017, 7, 31))
    _seed_stock(ref_store, 601088, "601088.SH")

    lake_root = tmp_path / "lake"
    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=cat_store)
    reader = LakePartitionReader(lake_root=lake_root)
    lake_query = LakeQueryService(
        cache=LakeHotCache(reader=reader, catalog_store=cat_store),
        reference_store=ref_store,
    )
    lake_market = LakeMarketReader(
        lake_query=lake_query, reference_store=ref_store, catalog_store=cat_store
    )

    # Seed stage row + China Shenhua 2017-07-10 component+total (0.46, 2.51, 2.97).
    writer.write_partition(
        "corp_dividend_events",
        pl.DataFrame(
            {
                "instrument_id": [601088] * 4,
                "ann_date": [
                    date(2017, 3, 18),
                    date(2017, 7, 3),
                    date(2017, 7, 3),
                    date(2017, 7, 3),
                ],
                "available_date": [
                    date(2017, 3, 20),
                    date(2017, 7, 4),
                    date(2017, 7, 4),
                    date(2017, 7, 4),
                ],
                "event_key": ["sh-1", "sh-2", "sh-3", "sh-4"],
                "is_cancelled": [False] * 4,
                "superseded_date": [date(9999, 12, 31)] * 4,
                "imp_ann_date": [
                    None,
                    date(2017, 7, 3),
                    date(2017, 7, 3),
                    date(2017, 7, 3),
                ],
                "ex_date": [date(2017, 7, 10)] * 4,
                "period_end_date": [date(2016, 12, 31)] * 4,
                "record_date": [date(2017, 7, 7)] * 4,
                "pay_date": [date(2017, 7, 10)] * 4,
                "cash_div_per_share_pretax": [0.46, 0.46, 2.51, 2.97],
                "stock_div_per_share": [0.0] * 4,
                "stage": ["预案", "实施", "实施", "实施"],
            }
        ),
        partition_key="all",
    )

    # 1. Backtest consumer -> 1 distribution of 2.97
    dists = load_lake_cash_dividends(
        lake_market,
        asset_class="stock",
        clock=QueryClock.post_close(date(2017, 7, 12)),
        start=date(2017, 7, 1),
        end=date(2017, 7, 12),
        instrument_ids=[601088],
    )
    assert len(dists) == 1
    assert dists[0].gross_per_share == pytest.approx(2.97)

    # 2. Alerts 3-day corporate event evaluator -> 1 event for 2.97 (holding 601088)
    trading_pool = SQLitePool(str(tmp_path / "trading.sqlite"))
    trading_client = SQLiteClient(trading_pool)
    trading_client.executescript(EXECUTION_DDL)
    trading_client.commit()
    journal = SqliteAccountEventJournal(trading_client)
    acct = journal.create_account(
        AccountDefinition(
            account_id="manual-1",
            kind=AccountKind.MANUAL,
            name="Manual",
            opened_at=datetime(2017, 6, 1, 0, 0, tzinfo=UTC),
            currency="CNY",
        )
    )
    dep_ev = create_account_event(
        account=acct,
        draft=AccountEventDraft(
            event_id="dep-1",
            event_type=AccountEventType.DEPOSIT,
            trade_date="2017-06-01",
            settlement_date="2017-06-01",
            recorded_at=datetime(2017, 6, 1, 9, 0, tzinfo=UTC),
            idempotency_key="dep-1",
            actor="user",
            source=AccountEventSource.MANUAL_ENTRY,
            gross_amount=Decimal("100000"),
            net_cash=Decimal("100000"),
            flow_position=FlowPosition.START_OF_DAY,
        ),
    )
    journal.append(dep_ev)
    buy_ev = create_account_event(
        account=acct,
        draft=AccountEventDraft(
            event_id="buy-1",
            event_type=AccountEventType.BUY,
            trade_date="2017-06-05",
            settlement_date="2017-06-06",
            recorded_at=datetime(2017, 6, 5, 10, 0, tzinfo=UTC),
            idempotency_key="buy-1",
            actor="user",
            source=AccountEventSource.MANUAL_ENTRY,
            instrument_id=InstrumentId(601088),
            quantity=Decimal("1000"),
            price=Decimal("20.0"),
            gross_amount=Decimal("20000"),
            net_cash=Decimal("-20000"),
        ),
    )
    journal.append(buy_ev)
    alert_events = evaluate_upcoming_corporate_events_3d(
        reference_store=ref_store,
        lake_query=lake_query,
        account_journal=journal,
        trade_date=date(2017, 7, 6),
    )
    div_alerts = [e for e in alert_events if e.event_type == "dividend_ex_date"]
    assert len(div_alerts) == 1
    assert "2.97" in div_alerts[0].detail

    # 3. Markets Calendar -> 1 dividend event with unique event_id and 2.97
    trading_client = SQLiteClient(trading_pool)
    cal_svc = MarketsCalendarService(
        lake_query=lake_query,
        reference_store=ref_store,
        account_journal=journal,
        plan_store=SqliteSignalExecutionPlanStore(trading_client, ensure_schema=False),
        market_store=SqliteMarketWorkspaceStore(trading_client, ensure_schema=False),
    )
    cal = cal_svc.get_calendar(
        start_date=date(2017, 7, 1),
        end_date=date(2017, 7, 31),
        clock=QueryClock.post_close(date(2017, 7, 5)),
    )
    cal_divs = [e for e in cal.events if e.category == "dividend"]
    assert len(cal_divs) == 1
    assert cal_divs[0].cash_div_per_share == pytest.approx(2.97)
    assert cal_divs[0].estimated_dividend_payout == pytest.approx(2970.0)

    # 4. FundamentalQueryFacade raw human inspection -> all 4 rows with annotations
    fund_store = FundamentalStore(lake_query=lake_query, catalog_store=cat_store)
    facade = FundamentalQueryFacade(fund_store)
    raw_view = facade.get_dividend(
        instrument_id=601088,
        as_of_date=date(2017, 7, 10),
        allow_experimental_data=True,
        clock=QueryClock.post_close(date(2017, 7, 10)),
    )
    assert raw_view is not None
    assert raw_view.height == 4
    assert "is_stage_row" in raw_view.columns
    assert "is_duplicate_ex_date" in raw_view.columns
    assert raw_view.filter(pl.col("is_stage_row")).height == 1


@pytest.mark.integration
def test_correctness_wave4_preopen_etf_refresh_cannot_bypass_tier1_eod_gate(
    tmp_path: Path,
) -> None:
    """Correctness #2: Wave 4 morning etf_daily refresh does not satisfy day-D gate."""
    ref_store = ReferenceStore(tmp_path / "state")
    cat_store = LakeCatalogStore(tmp_path / "state")
    _seed_calendar(ref_store, date(2026, 6, 1), date(2026, 6, 30))
    _seed_stock(ref_store, 1, "000001.SZ")
    ref_store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=2,
                ts_code="510300.SH",
                ticker="510300",
                name="沪深300ETF",
                asset_class="etf",
                exchange="SSE",
                etf_category="broad_index",
                is_active=True,
            )
        ]
    )
    writer = LakePartitionWriter(lake_root=tmp_path / "lake", catalog_store=cat_store)
    reader = LakePartitionReader(lake_root=tmp_path / "lake")

    emitted: list[date] = []
    scheduler = DataLakeWaveScheduler(
        reference_store=ref_store,
        catalog_store=cat_store,
        lake_writer=writer,
        lake_reader=reader,
        task_handlers={
            "eq_bar_daily": lambda d: WaveTaskPayload(
                frame=_equity_daily_frame(d), partition_key=str(d.year)
            ),
            "etf_bar_daily": lambda d: WaveTaskPayload(
                frame=_etf_daily_frame(d), partition_key=str(d.year)
            ),
            "etf_nav_daily": lambda d: WaveTaskPayload(
                frame=_etf_nav_frame(d), partition_key=str(d.year)
            ),
            "eq_limit_hit_daily": lambda d: WaveTaskPayload(
                frame=_limit_list_frame(d), partition_key=str(d.year)
            ),
        },
        on_eod_signal_ready=lambda d, **_kw: emitted.append(d),
    )

    day_d = date(2026, 6, 10)
    # 08:45 Wave 4 writes prior-session etf_nav_daily (latest_business_date = 06-09).
    w4 = scheduler.run_wave("wave4", target_date=day_d)
    assert w4.failed_datasets == ()

    # Wave 1 runs ONLY eq_bar_daily (etf_bar_daily missed!).
    scheduler.run_wave("wave1", target_date=day_d, only_datasets=("eq_bar_daily",))

    # 20:15 Wave 2 MUST block because day-D post-close etf_bar_daily was NOT ingested!
    w2 = scheduler.run_wave("wave2", target_date=day_d)
    assert w2.triggered_downstream_signal is False
    assert "etf_bar_daily" in w2.blocked_tier1_datasets
    assert emitted == []


@pytest.mark.integration
def test_correctness_weekly_strategy_dependency_and_partial_signal_recovery(
    tmp_path: Path,
) -> None:
    """Correctness #3/#8: weekly DSL dep does not deadlock; partial signal recovers."""
    ref_store = ReferenceStore(tmp_path / "state")
    cat_store = LakeCatalogStore(tmp_path / "state")
    _seed_calendar(ref_store, date(2026, 6, 1), date(2026, 6, 30))
    _seed_stock(ref_store, 1, "000001.SZ")
    writer = LakePartitionWriter(lake_root=tmp_path / "lake", catalog_store=cat_store)

    # Seed healthy Saturday weekly corp_holder_count_events + Monday daily eq_bar_daily.
    writer.write_partition(
        "corp_holder_count_events",
        pl.DataFrame(
            {
                "instrument_id": [1],
                "ann_date": [date(2026, 6, 6)],
                "available_date": [date(2026, 6, 8)],
                "event_key": ["hc-1"],
                "is_cancelled": [False],
                "superseded_date": [date(9999, 12, 31)],
                "record_date": [date(2026, 5, 31)],
                "holder_count": [50000],
            }
        ),
        partition_key="all",
    )
    writer.write_partition(
        "eq_bar_daily",
        _equity_daily_frame(date(2026, 6, 8)),
        partition_key="2026",
    )
    writer.write_partition(
        "etf_bar_daily",
        _etf_daily_frame(date(2026, 6, 8)),
        partition_key="2026",
    )

    # Monday 2026-06-08 with active strategy referencing holder_num (weekly dataset):
    decision_ok = evaluate_cross_wave_signal_gate(
        target_date=date(2026, 6, 8),
        catalog_store=cat_store,
        registered_datasets=frozenset({"eq_bar_daily", "corp_holder_count_events"}),
        current_wave_statuses={},
        active_strategy_datasets=frozenset({"corp_holder_count_events"}),
    )
    assert decision_ok.can_trigger is True

    # If weekly corp_holder_count_events watermark is failed -> MUST block!
    cat_store.record_ingestion_run(
        IngestionRunInput(
            run_id="weekly-fail-1",
            wave="weekly",
            dataset_key="corp_holder_count_events",
            source="tushare",
            target_date=date(2026, 6, 6),
            status="failed",
            rows_fetched=0,
            rows_written=0,
            duration_ms=1.0,
            error_message="upstream error",
        )
    )
    decision_blocked = evaluate_cross_wave_signal_gate(
        target_date=date(2026, 6, 8),
        catalog_store=cat_store,
        registered_datasets=frozenset({"eq_bar_daily", "corp_holder_count_events"}),
        current_wave_statuses={},
        active_strategy_datasets=frozenset({"corp_holder_count_events"}),
    )
    assert decision_blocked.can_trigger is False
    assert "corp_holder_count_events" in decision_blocked.blocked_tier1_datasets

    # Correctness #8: Partial emission across 2 active strategies S1 & S2.
    from ditto_strategy.specs.store import SQLiteStrategySpecStore

    now = datetime(2026, 6, 1, 9, 0, tzinfo=UTC)
    pool = SQLitePool(str(tmp_path / "ws_partial.sqlite"))
    strat_store = SQLiteStrategySpecStore(pool)
    strat_store.init_schema()
    sig_store = SQLiteEodSignalStore(pool)
    sig_store.init_schema()
    for sid in ("strat-s1", "strat-s2"):
        spec = StrategySpec(
            strategy_id=sid,
            version=1,
            name=sid,
            universe=UniverseMaskBlock(),
            alpha=AlphaRankingBlock(
                factors=(AlphaFactorTerm(name="mom", expression="close", weight=1.0),),
                top_k=5,
            ),
            state="active",
            created_at=now,
            updated_at=now,
        )
        strat_store.save(spec)
    # Only S1 emitted before Wave 2 crashed mid-loop.
    sig_store.save_package(
        EodSignalPackage(
            package_id="pkg-s1",
            strategy_id="strat-s1",
            strategy_version=1,
            strategy_name="strat-s1",
            signal_date=date(2026, 6, 8),
            intended_trade_date=date(2026, 6, 9),
            spec_hash="h1",
            created_at=now,
            items=(),
        )
    )

    def _all_active_emitted(d: date) -> bool:
        emitted_ids = {p.strategy_id for p in sig_store.list_by_date(d)}
        active = strat_store.list_active()
        return all(s.strategy_id in emitted_ids for s in active) if active else False

    assert _all_active_emitted(date(2026, 6, 8)) is False
    recovered: list[date] = []
    fresh_sched = DataLakeWaveScheduler(
        reference_store=ref_store,
        catalog_store=cat_store,
        lake_writer=writer,
        lake_reader=LakePartitionReader(lake_root=tmp_path / "lake"),
        task_handlers={
            "eq_bar_daily": lambda d: WaveTaskPayload(
                frame=_equity_daily_frame(d), partition_key=str(d.year)
            ),
        },
        on_eod_signal_ready=lambda d, **_kw: recovered.append(d),
    ).with_hooks(WaveSchedulerHooks(is_eod_signal_emitted=_all_active_emitted))
    w3 = fresh_sched.run_wave("wave3", target_date=date(2026, 6, 8))
    assert w3.triggered_downstream_signal is True
    assert recovered == [date(2026, 6, 8)]


@pytest.mark.integration
def test_signal_gate_dsl_extraction_wave4_fallbacks_and_reconcile_command(
    tmp_path: Path,
) -> None:
    """Cover DSL extraction, Wave 4 fallbacks, alert guard, and reconcile command."""
    from ditto_application.commands.quality_reconciliation import (
        reconcile_lake_dividends,
    )
    from ditto_application.providers.lake import AppLakeProvider
    from ditto_data.ingestion.wave_scheduler import (
        WaveSchedulerHooks,
    )
    from ditto_data.sources.eltdx.adapter import EldtxCapitalChangeRecord
    from ditto_strategy.specs.models import RegimeExitBlock, ScreenerFilterRule

    now = datetime(2026, 6, 1, 9, 0, tzinfo=UTC)
    etf_spec = StrategySpec(
        strategy_id="strat-etf-full",
        version=1,
        name="ETF Full Deps",
        universe=UniverseMaskBlock(
            asset_class="etf",
            exclude_recent_unlock_30d=True,
            exclude_recent_holder_reduce_30d=True,
            exclude_recent_earnings_loss_30d=True,
        ),
        alpha=AlphaRankingBlock(
            factors=(AlphaFactorTerm(name="mom", expression="close", weight=1.0),),
            filter_rules=(
                ScreenerFilterRule(
                    column="eq.net_amount", operator="gt", threshold=0.0
                ),
            ),
            top_k=5,
        ),
        regime=RegimeExitBlock(
            macro_regime_filter="risk_on_only",
            benchmark_ma_window=20,
        ),
        state="active",
        created_at=now,
        updated_at=now,
    )
    deps = extract_strategies_ast_datasets([etf_spec])
    assert {
        "etf_bar_daily",
        "corp_share_unlock_events",
        "corp_insider_trade_events",
        "fin_earnings_events",
        "eq_moneyflow_daily",
        "macro_cn_indicator_vintages",
        "idx_bar_daily",
    }.issubset(deps)

    # Older run on a prior date is skipped by _is_dataset_ready_on_date.
    ref_store = ReferenceStore(tmp_path / "cov_state")
    cat_store = LakeCatalogStore(tmp_path / "cov_state")
    writer = LakePartitionWriter(
        lake_root=tmp_path / "cov_lake", catalog_store=cat_store
    )
    reader = LakePartitionReader(lake_root=tmp_path / "cov_lake")
    cat_store.record_ingestion_run(
        IngestionRunInput(
            run_id="older-eq-1",
            wave="wave1",
            dataset_key="eq_bar_daily",
            source="tushare",
            target_date=date(2026, 6, 5),
            status="success",
            rows_fetched=10,
            rows_written=10,
            duration_ms=1.0,
        )
    )
    writer.write_partition(
        "eq_bar_daily",
        _equity_daily_frame(date(2026, 6, 8)),
        partition_key="2026",
    )
    writer.write_partition(
        "etf_bar_daily",
        _etf_daily_frame(date(2026, 6, 8)),
        partition_key="2026",
    )
    gate = evaluate_cross_wave_signal_gate(
        target_date=date(2026, 6, 8),
        catalog_store=cat_store,
        registered_datasets=frozenset({"eq_bar_daily"}),
        current_wave_statuses={},
    )
    assert gate.can_trigger is True

    # Wave 4 custom override handler & empty-calendar fallback + hook exception guards.
    override_seen: list[date] = []
    etf_nav_empty = pl.DataFrame(
        schema={
            "instrument_id": pl.Int64,
            "trade_date": pl.Date,
            "available_date": pl.Date,
            "unit_nav": pl.Float64,
            "accum_nav": pl.Float64,
            "fund_shares": pl.Float64,
            "share_available_date": pl.Date,
        }
    )

    def _boom_emitted(_d: date) -> bool:
        raise RuntimeError("emitted check failed")

    def _boom_alert(_d: date, _degraded: tuple[str, ...]) -> None:
        raise RuntimeError("alert failed")

    sched_override = DataLakeWaveScheduler(
        reference_store=ref_store,
        catalog_store=cat_store,
        lake_writer=writer,
        lake_reader=reader,
        task_handlers={
            "etf_nav_daily": lambda d: WaveTaskPayload(
                frame=etf_nav_empty, partition_key=str(d.year)
            ),
            "eq_bar_daily": lambda d: WaveTaskPayload(
                frame=_equity_daily_frame(d), partition_key=str(d.year)
            ),
            "corp_repurchase_events": lambda _d: (_ for _ in ()).throw(
                RuntimeError("tier2 transient failure")
            ),
        },
        on_eod_signal_ready=lambda _d, **_kw: None,
    ).with_hooks(
        WaveSchedulerHooks(
            is_eod_signal_emitted=_boom_emitted,
            on_tier2_degraded_alert=_boom_alert,
            wave_dataset_handlers={
                ("wave4", "etf_nav_daily"): lambda d: (
                    override_seen.append(d)
                    or WaveTaskPayload(
                        frame=etf_nav_empty,
                        partition_key=str(d.year),
                        optional_skip=True,
                    )
                )
            },
        )
    )
    sched_override.run_wave("wave4", target_date=date(2026, 6, 8))
    assert override_seen == [date(2026, 6, 8)]
    w2 = sched_override.run_wave("wave2", target_date=date(2026, 6, 8))
    assert w2.triggered_downstream_signal is True
    assert "corp_repurchase_events" in w2.degraded_signal_datasets

    # Wave 4 fallback when trading calendar has no sessions at all.
    fallback_seen: list[date] = []
    sched_no_cal = DataLakeWaveScheduler(
        reference_store=ref_store,
        catalog_store=cat_store,
        lake_writer=writer,
        lake_reader=reader,
        task_handlers={
            "etf_nav_daily": lambda d: (
                fallback_seen.append(d)
                or WaveTaskPayload(frame=etf_nav_empty, partition_key=str(d.year))
            )
        },
    )
    sched_no_cal.run_wave("wave4", target_date=date(2026, 6, 8))
    assert fallback_seen == [date(2026, 6, 8)]

    # Command reconcile_lake_dividends + default optional_capital_change_fetcher.
    rep = reconcile_lake_dividends(
        primary_frame=pl.DataFrame(
            {
                "instrument_id": [1],
                "ticker": ["600519.SH"],
                "ex_date": [date(2026, 5, 20)],
                "cash_div_per_share_pretax": [2.0],
                "stage": ["实施"],
            }
        ),
        eltdx_records=(EldtxCapitalChangeRecord("600519.SH", date(2026, 5, 20), 20.0),),
    )
    assert rep.passed is True
    assert AppLakeProvider().optional_capital_change_fetcher() is None
