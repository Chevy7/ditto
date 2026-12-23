"""Real engine backtest NAV fixture over a seeded isolated market store.

The chart page under test reads everything through the production API:
- NAV/trade/audit artifacts come from a real EngineLoop run (the same
  synthetic-provider golden E2E assembly), persisted through the production
  ``persist_audit``/``persist_artifact`` path into the fixture state.
- The benchmark NAV series is derived server-side from the run's
  ``config_json`` benchmark_id over the seeded benchmark bars (with a
  deliberate 5-day hole to exercise the honest gap path).
"""

from __future__ import annotations

import importlib
import json
import os
from copy import deepcopy
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import cast

import polars as pl
from apps.backend.tests.fixtures.lake_v2_seed import (
    record_fixture_watermark,
    register_fixture_instrument,
)
from apps.backend.tests.fixtures.retained_payload import (
    publish_fixture_market,
    retain_fixture_payload,
)
from ditto_application.processes.execution.backtest_audit import (
    ArtifactPersistConfig,
    ArtifactPersistContext,
    persist_artifact,
    persist_audit,
)
from ditto_application.processes.execution.strategy_input import (
    write_backtest_artifacts,
)
from ditto_apps.registry.container import make_app_container
from ditto_apps.registry.contexts.strategy import create_strategy_bundle
from ditto_apps.registry.fresh_runtime import create_fresh_runtime
from ditto_backtest.audit import ExecutionAuditCollector
from ditto_backtest.brokerage import BacktestBrokerage
from ditto_backtest.data_feed import ProviderBackedDataFeed
from ditto_backtest.engine import (
    EngineConfig,
    EngineLoop,
    EngineMode,
    EngineOptions,
)
from ditto_backtest.simulation import BrokerageModel
from ditto_backtest.statistics import BacktestReport, build_report
from ditto_backtest.synchronizer import BacktestSynchronizer
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.models.metadata import InstrumentRegistration
from ditto_data.provider import BarQuery, InstrumentQuery
from ditto_execution.audit.execution_audit_service import ExecutionAuditService
from ditto_execution.orders.book import OrderBook
from ditto_execution.orders.journal import InMemoryOrderEventJournal
from ditto_execution.planner import SimpleExecutionPlanner
from ditto_execution.reality import SimpleFeeModel
from ditto_kernel.clock import SimulatedClock
from ditto_kernel.identity import InstrumentId
from ditto_platform.foundation import (
    SQLiteClient,
    SQLitePool,
)
from ditto_portfolio.accounting import Account, CashBook
from ditto_risk.pre_trade import (
    BuyingPowerCheck,
    CompositePreTradeCheck,
    LotSizeCheck,
)
from ditto_strategy.alpha.builtins.filtering import RiskLockFilter
from ditto_strategy.alpha.builtins.scoring import ScoringMethod, ScoringStage
from ditto_strategy.alpha.builtins.selection import SelectionStage
from ditto_strategy.alpha.builtins.signal import SignalStage
from ditto_strategy.alpha.pipeline import StrategyPipeline
from ditto_strategy.alpha.spec_deserialization import (
    canonical_spec_hash_for_record,
)
from ditto_strategy.services.strategy_artifact_service import (
    StrategyArtifactService,
)
from ditto_strategy.services.strategy_catalog_service import (
    StrategyCatalogService,
)
from ditto_strategy.services.strategy_run_service import (
    StrategyRunLifecycleStore,
)
from ditto_strategy.specs.models import (
    AllocationRebalanceBlock,
    AlphaFactorTerm,
    AlphaRankingBlock,
    ExecutionAssumptionsBlock,
    RegimeExitBlock,
    StrategySpec,
    UniverseMaskBlock,
)
from ditto_strategy.specs.store import SQLiteStrategySpecStore

if os.environ.get("DITTO_ENVIRONMENT") != "testing":
    raise RuntimeError("backtest nav fixture requires testing mode")
_root = Path(os.environ["DITTO_ACCEPTANCE_DATA_ROOT"]).resolve()
if not _root.is_relative_to(Path("/tmp").resolve()):
    raise RuntimeError("backtest nav fixture requires isolated /tmp state")
_state = _root / "state"
os.environ.update(
    {
        "DITTO_STATE_ROOT": str(_state),
        "DITTO_WORKSTATION_SQLITE_PATH": str(_state / "workstation/workstation.sqlite"),
        "ENVIRONMENT": "testing",
    }
)

RUN_WITH_BENCHMARK = "sys-fx-nav-001"
RUN_NO_BENCHMARK = "sys-fx-nav-002"
BENCH_ID = 2_001_003
UNIVERSE_IDS = [2_001_001, 2_001_002]
INITIAL_CASH = 1_000_000.0

# 固定日历：2026-01-05 起 60 个交易日（跳过周末）。
TRADING_DAYS: list[date] = []
_cursor = date(2026, 1, 5)
while len(TRADING_DAYS) < 60:
    if _cursor.weekday() < 5:
        TRADING_DAYS.append(_cursor)
    _cursor += timedelta(days=1)
START_DATE = TRADING_DAYS[0].isoformat()
END_DATE = TRADING_DAYS[-1].isoformat()
# 基准行情挖空 5 个交易日（索引 30–34）→ benchmark-partial 断口路径。
BENCHMARK_HOLE = set(range(30, 35))


def _close_series(base: float, *, hump: bool) -> list[float]:
    """确定性收盘价：先扬后抑再修复，保证策略净值出现真实回撤区间."""
    closes: list[float] = []
    for index in range(len(TRADING_DAYS)):
        if hump and index >= 16 and index <= 41:
            # 回撤段：先温和下探再修复，合并整手+零股后仍产出 >20 笔平仓供分页验收
            drift = -0.003 * min(index - 16, 12)
        else:
            drift = 0.004 if index % 3 else 0.001
        previous = closes[-1] if closes else base
        closes.append(round(previous * (1 + drift), 4))
    return closes


def _bars_frame(instrument_id: int, closes: list[float]) -> pl.DataFrame:
    rows = []
    previous_close = closes[0]
    for index, day in enumerate(TRADING_DAYS):
        close = closes[index]
        open_ = round(previous_close + (close - previous_close) * 0.3, 4)
        rows.append(
            {
                "instrument_id": instrument_id,
                "trade_date": day.isoformat(),
                "open": open_,
                "high": round(max(open_, close) * 1.01, 4),
                "low": round(min(open_, close) * 0.99, 4),
                "close": close,
                "pre_close": previous_close,
                "volume": 1_200_000 + (index % 7) * 35_000,
                "amount": round(close * 1_200_000, 2),
                "turnover_rate": 0.83,
            }
        )
        previous_close = close
    return pl.DataFrame(rows)


def _benchmark_frame() -> pl.DataFrame:
    closes = _close_series(4.0, hump=False)
    rows = [
        {
            "instrument_id": BENCH_ID,
            "trade_date": day.isoformat(),
            "open": close,
            "high": round(close * 1.01, 4),
            "low": round(close * 0.99, 4),
            "close": close,
            "pre_close": closes[index - 1] if index else close,
            "volume": 9_000_000,
            "amount": round(close * 9_000_000, 2),
            "turnover_rate": 0.5,
        }
        for index, (day, close) in enumerate(zip(TRADING_DAYS, closes, strict=True))
        # 挖空洞内交易日：基准缺失区间必须以断口呈现，不得插值。
        if index not in BENCHMARK_HOLE
    ]
    return pl.DataFrame(rows)


class _SeededStoreProvider:
    """从已播种 parquet 读回 bar 数据的 Provider（引擎与 API 读同一份真相）."""

    def __init__(self, frames: dict[InstrumentId, pl.DataFrame]) -> None:
        self._frames = frames

    def get_bars(self, query: BarQuery) -> pl.DataFrame:
        frames = [
            frame.with_columns(instrument_id=pl.lit(int(instrument_id)))
            for ticker, instrument_id in _ID_MAP.items()
            if ticker in query.instruments
            and (frame := self._frames.get(instrument_id)) is not None
        ]
        if not frames:
            return pl.DataFrame()
        merged = pl.concat(frames, how="diagonal")
        return merged.filter(
            (pl.col("trade_date") >= query.start) & (pl.col("trade_date") <= query.end),
        )

    def get_schedule(self, start: str, end: str) -> pl.DataFrame:
        dates = sorted(
            {
                trade_date
                for frame in self._frames.values()
                for trade_date in frame["trade_date"].cast(pl.String).to_list()
                if start <= trade_date <= end
            },
        )
        return pl.DataFrame({"trade_date": dates})

    def get_instruments(self, query: InstrumentQuery) -> pl.DataFrame:
        """本 fixture 不消费标的元数据查询（协议完备性占位）."""
        raise NotImplementedError("fixture provider does not serve instrument queries")

    def get_factor(
        self,
        name: str,
        instruments: tuple[str, ...],
        start: str,
        end: str,
        asof: str | None = None,
    ) -> pl.DataFrame:
        """本 fixture 不消费因子查询（协议完备性占位）."""
        raise NotImplementedError("fixture provider does not serve factor queries")


_ID_MAP: dict[str, InstrumentId] = {
    str(instrument_id): InstrumentId(instrument_id) for instrument_id in UNIVERSE_IDS
}


def _run_engine(run_id: str, provider: _SeededStoreProvider) -> BacktestReport:
    """跑一次真实回测引擎（golden E2E 同款装配），返回 BacktestReport."""
    account = Account(
        cash=CashBook(available=INITIAL_CASH, settled=INITIAL_CASH, frozen=0.0),
    )
    fee_model = SimpleFeeModel()
    audit = ExecutionAuditCollector()
    data_feed = ProviderBackedDataFeed(
        provider=provider,
        tickers=tuple(_ID_MAP.keys()),
        start_date=START_DATE,
        end_date=END_DATE,
        id_map=_ID_MAP,
    )
    config = EngineConfig(
        start_date=START_DATE,
        end_date=END_DATE,
        initial_cash=INITIAL_CASH,
        spec_hash="e" * 64,
        base_spec_hash="e" * 64,
        parameter_hash="4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945",
        effective_parameters=(),
        research_snapshot_id=None,
        research_snapshot_manifest_hash=None,
        mode=EngineMode.BACKTEST,
        strategy_id="sys-fx-etf-rotation",
        strategy_run_id=run_id,
    )
    engine = EngineLoop(
        config=config,
        pipeline=StrategyPipeline(
            [
                SignalStage(source_column="signal_value"),
                ScoringStage(method=ScoringMethod.RANK, ascending=False),
                RiskLockFilter(),
                SelectionStage(top_k=2),
            ],
        ),
        planner=SimpleExecutionPlanner(),
        brokerage=BacktestBrokerage(
            account=account,
            order_book=OrderBook(journal=InMemoryOrderEventJournal()),
            model=BrokerageModel(fee_model=fee_model),
        ),
        pre_trade_check=CompositePreTradeCheck(
            checks=(LotSizeCheck(), BuyingPowerCheck()),
        ),
        data_feed=data_feed,
        synchronizer=BacktestSynchronizer(
            data_feed=data_feed,
            clock=SimulatedClock(
                initial=datetime(
                    int(START_DATE[:4]),
                    int(START_DATE[5:7]),
                    int(START_DATE[8:10]),
                    tzinfo=UTC,
                ),
            ),
            start_date=START_DATE,
        ),
        options=EngineOptions(fee_model=fee_model, audit_collector=audit),
    )
    result = engine.run()
    if result.cancelled or len(result.skipped_dates) > 0:
        raise RuntimeError("fixture engine run did not complete every session")
    report = build_report(audit, run_id=run_id)
    if not report.nav_series or report.final_nav <= 0:
        raise RuntimeError("fixture engine run produced no usable NAV series")
    return report


def _seed_market() -> dict[InstrumentId, pl.DataFrame]:
    create_fresh_runtime(_state)
    pool = SQLitePool(str(_state / "workstation/workstation.sqlite"))
    client = SQLiteClient(pool)
    try:
        registrations = [
            (UNIVERSE_IDS[0], "510300.SH", "510300", "沪深300ETF-回测验收", "etf"),
            (UNIVERSE_IDS[1], "510500.SH", "510500", "中证500ETF-回测验收", "etf"),
            (BENCH_ID, "159919.SZ", "159919", "沪深300ETF-基准验收", "etf"),
        ]
        for instrument_id, source_ticker, ticker, name, asset_class in registrations:
            register_fixture_instrument(
                _state,
                instrument_id,
                InstrumentRegistration(
                    source_ticker=source_ticker,
                    ticker=ticker,
                    name=name,
                    exchange="SSE" if source_ticker.endswith(".SH") else "SZSE",
                    asset_class=asset_class,
                    list_date="2012-05-28",
                ),
            )
        frames = {
            InstrumentId(UNIVERSE_IDS[0]): _bars_frame(
                UNIVERSE_IDS[0],
                _close_series(4.0, hump=True),
            ),
            InstrumentId(UNIVERSE_IDS[1]): _bars_frame(
                UNIVERSE_IDS[1],
                _close_series(6.0, hump=False),
            ),
        }
        _retain_chart_evidence(
            client,
            pl.concat([*frames.values(), _benchmark_frame()]),
        )
        # 从已写入的 Lake v2 parquet 读回，保证引擎与 API 查询看到同一份数据；
        # trade_date 统一转回字符串（引擎 Provider 与 golden E2E 同一口径）。
        seeded = (
            LakePartitionReader(_state / "lake")
            .read_dataset("etf_bar_daily")
            .with_columns(pl.col("trade_date").cast(pl.String))
        )
        # 最近完整交易日的摄取证据（#748 计划面板锚点）：calendar 数据集在样本
        # 末日成功摄取，/api/v1/ingestion/status 如实报告 latest_date/latest_status。
        record_fixture_watermark(
            _state,
            "calendar",
            TRADING_DAYS[-1],
            row_count=len(TRADING_DAYS),
        )
    finally:
        pool.close_all()
    return {
        instrument_id: seeded.filter(
            pl.col("instrument_id") == int(instrument_id),
        ).drop("instrument_id")
        for instrument_id in frames
    }


def _retain_chart_evidence(client: SQLiteClient, prices: pl.DataFrame) -> None:
    """Publish the backed chart observations used by trade drill-down."""
    observed = datetime.now(UTC)
    bars = prices.with_columns(
        pl.col("trade_date").alias("event_time"),
        pl.col("instrument_id")
        .replace_strict(
            {
                UNIVERSE_IDS[0]: "510300.SH",
                UNIVERSE_IDS[1]: "510500.SH",
                BENCH_ID: "159919.SZ",
            }
        )
        .alias("source_ticker"),
    )
    quotes = retain_fixture_payload(
        client,
        _state,
        dataset_id="etf_daily",
        source="tushare",
        payload=bars,
        created_at=observed,
    )
    dates = pl.date_range(
        date(2025, 1, 1), date.today() + timedelta(days=31), eager=True
    )
    calendar = pl.DataFrame(
        {
            "trade_date": dates.dt.to_string("%Y-%m-%d"),
            "is_open": dates.dt.weekday() <= 5,
        }
    )
    calendar_receipt = retain_fixture_payload(
        client,
        _state,
        dataset_id="calendar",
        source="recorded",
        payload=calendar,
        created_at=observed,
    )
    publish_fixture_market(
        _state,
        {"etf_daily": (quotes, bars), "calendar": (calendar_receipt, calendar)},
        asset_class="etf",
    )


def _persist_run(
    *,
    run_id: str,
    report: BacktestReport,
    benchmark_id: int | None,
    run_service: StrategyRunLifecycleStore,
    audit_service: ExecutionAuditService,
    artifact_service: StrategyArtifactService,
) -> None:
    config_json = json.dumps(
        {
            "start_date": START_DATE,
            "end_date": END_DATE,
            "planned_sessions": [day.isoformat() for day in TRADING_DAYS],
            "planned_trading_days": len(TRADING_DAYS),
            "initial_cash": INITIAL_CASH,
            "benchmark_id": benchmark_id,
            "strategy_version": "1",
        },
        ensure_ascii=False,
        separators=(",", ":"),
    )
    run_service.create_run(
        run_id=run_id,
        strategy_id="sys-fx-etf-rotation",
        strategy_version="1",
        mode="backtest",
        parent_run_id="",
        config_json=config_json,
    )
    run_service.mark_running(run_id)
    run_service.mark_completed(run_id)
    persist_audit(run_id, report, audit_service)
    persist_artifact(
        ArtifactPersistContext(run_id=run_id, report=report),
        ArtifactPersistConfig(
            strategy_id="sys-fx-etf-rotation",
            strategy_version="1",
            initial_cash=INITIAL_CASH,
            rebalance_freq="daily",
            artifact_service=artifact_service,
            write_fn=write_backtest_artifacts,
            base_spec_hash="e" * 64,
            spec_hash="e" * 64,
            parameter_hash="4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945",
            effective_parameters=(),
            research_snapshot_id=None,
            research_snapshot_manifest_hash=None,
            artifact_dir=str(_root / "artifacts"),
            benchmark_id=InstrumentId(benchmark_id) if benchmark_id else None,
        ),
    )


def _seed() -> None:
    frames = _seed_market()
    with create_strategy_bundle() as bundle:
        assert bundle.seed_bootstrap is not None
        bundle.seed_bootstrap.run()
    provider = _SeededStoreProvider(frames)
    container = make_app_container()
    try:
        catalog = container.get(StrategyCatalogService)
        original = catalog.get_spec("seed_etf_trend_swing", 1)
        assert original is not None
        catalog.save_spec(
            replace(
                original,
                version=2,
                parent_version=1,
                created_at="2026-11-09T00:00:00Z",
            ),
            state="draft",
        )
        # #748 判断「进入验证」目标：run 标注的 sys-fx-etf-rotation@1 真实可达。
        # 从既有 seed spec 克隆为独立内容（strategy_id/name/params 进入 spec_json，
        # canonical hash 与源 seed 不同）并发布 v1。
        rotation_spec = deepcopy(original.spec_json)
        rotation_spec["strategy_id"] = "sys-fx-etf-rotation"
        rotation_spec["name"] = "ETF 轮动-判断验证入口"
        source_params = cast(dict[str, object], rotation_spec["params"])
        rotation_spec["params"] = {**source_params, "slow_period": 20}
        rotation_record = replace(
            original,
            strategy_id="sys-fx-etf-rotation",
            name="ETF 轮动-判断验证入口",
            spec_json=rotation_spec,
            created_at="2026-11-09T00:00:00Z",
        )
        rotation_record = replace(
            rotation_record,
            spec_hash=canonical_spec_hash_for_record(rotation_record),
        )
        catalog.save_spec(rotation_record, state="draft")
        catalog.activate_version(
            strategy_id="sys-fx-etf-rotation",
            version=1,
            updated_at="2026-11-09T00:00:00Z",
        )
        v3_store = container.get(SQLiteStrategySpecStore)
        v3_now = datetime(2026, 11, 9, 0, 0, tzinfo=UTC)
        v3_store.save(
            StrategySpec(
                strategy_id="sys-fx-etf-rotation",
                version=1,
                name="ETF 轮动-判断验证入口",
                description=(
                    "Seeded v3 mirror for ResearchJudgment -> Strategy Studio v3."
                ),
                universe=UniverseMaskBlock(
                    asset_class="etf",
                    exclude_st=False,
                    exclude_suspended=True,
                    min_listing_days=0,
                    exclude_one_word_limit=False,
                    min_adv_20d=0.0,
                ),
                alpha=AlphaRankingBlock(
                    factors=(
                        AlphaFactorTerm(
                            name="mom_20d",
                            expression="ts_slope(etf.close, 20)",
                            weight=1.0,
                            direction="desc",
                        ),
                    ),
                    holding_period=5,
                    top_k=2,
                ),
                regime=RegimeExitBlock(),
                allocation=AllocationRebalanceBlock(
                    allocation_method="equal_weight",
                    rebalance_freq="weekly",
                    enter_rank=2,
                    exit_rank=3,
                ),
                execution=ExecutionAssumptionsBlock(),
                state="active",
                created_at=v3_now,
                updated_at=v3_now,
            )
        )
        run_service = container.get(StrategyRunLifecycleStore)
        audit_service = container.get(ExecutionAuditService)
        artifact_service = container.get(StrategyArtifactService)
        report_with_bench = _run_engine(RUN_WITH_BENCHMARK, provider)
        _persist_run(
            run_id=RUN_WITH_BENCHMARK,
            report=report_with_bench,
            benchmark_id=BENCH_ID,
            run_service=run_service,
            audit_service=audit_service,
            artifact_service=artifact_service,
        )
        report_without_bench = _run_engine(RUN_NO_BENCHMARK, provider)
        _persist_run(
            run_id=RUN_NO_BENCHMARK,
            report=report_without_bench,
            benchmark_id=None,
            run_service=run_service,
            audit_service=audit_service,
            artifact_service=artifact_service,
        )
    finally:
        container.close()


_seed()

app = importlib.import_module("ditto_apps.main").app
