"""ASGI integration tests sunken from backtest-decade.spec.ts & backtest-nav.spec.ts.

Preserves all 2014-2026 12-ETF decade rotation/trend lifecycle, yearly table
reconciliation, split continuity, NAV-vs-benchmark partial gap, unconfigured
benchmark 404, and exact-version preflight blocking assertions without Chromium.
"""

from __future__ import annotations

import json
import math
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import polars as pl
import pytest
from apps.backend.tests.fixtures.lake_v2_seed import default_etf_share_conversions
from apps.backend.tests.fixtures.retained_payload import (
    publish_fixture_market,
    retain_fixture_payload,
)
from apps.backend.tests.integration.backtest._harness import (
    BacktestAsgiEnv,
    HistoryPreparation,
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
from ditto_platform.foundation import SQLiteClient, SQLitePool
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
from ditto_strategy.services.strategy_artifact_service import (
    StrategyArtifactService,
)
from ditto_strategy.services.strategy_catalog_service import (
    StrategyCatalogService,
)
from ditto_strategy.services.strategy_run_service import (
    StrategyRunLifecycleStore,
)

# ---------------------------------------------------------------------------
# 1. Decade 12-ETF rotation & trend (backtest-decade.spec.ts)
# ---------------------------------------------------------------------------

_DECADE_UNIVERSE = "etf_decade_fixture"
_DECADE_RUN_START = date(2014, 1, 1)
_DECADE_RUN_END = date(2026, 11, 6)
_DECADE_CALENDAR = (date(2012, 1, 1), date(2027, 6, 30))
_DIV_CASH = 0.1
_DIV_RECORD = date(2015, 6, 8)
_DIV_EX = date(2015, 6, 9)
_DIV_PAY = date(2015, 6, 15)
_SPLIT = date(2022, 7, 5)
_HALTED = date(2022, 7, 6)
_LIMIT_DAY = date(2016, 7, 5)

_DECADE_ETFS = (
    (2_009_181, "510180.SH", "SSE", "2006-04-13", None, 6.0),
    (2_009_901, "159901.SZ", "SZSE", "2006-04-24", None, 1.2),
    (2_009_881, "510880.SH", "SSE", "2007-01-18", None, 2.6),
    (2_009_915, "159915.SZ", "SZSE", "2011-12-09", None, 1.8),
    (2_009_101, "511010.SH", "SSE", "2013-03-25", None, 100.0),
    (2_009_900, "510900.SH", "SSE", "2012-10-22", None, 1.5),
    (2_009_917, "159917.SZ", "SZSE", "2012-04-06", "2015-08-27", 1.7),
    (2_009_941, "159941.SZ", "SZSE", "2014-12-15", None, 2.384),
    (2_012_880, "512880.SH", "SSE", "2016-07-08", None, 1.0),
    (2_009_985, "159985.SZ", "SZSE", "2019-12-05", None, 0.8),
    (2_008_800, "588000.SH", "SSE", "2020-11-16", None, 1.4),
    (2_012_100, "512100.SZ", "SZSE", "2016-11-03", None, 1.1),
)
_159917_FINAL = {
    date(2015, 8, 24): 1.746,
    date(2015, 8, 25): 1.615,
    date(2015, 8, 26): 1.77,
}
_MONTH_ANCHORS = (1, 9, 17, 25)
_PINNED = frozenset(
    {
        _DIV_RECORD,
        _DIV_EX,
        _DIV_PAY,
        date(2015, 8, 24),
        date(2015, 8, 25),
        date(2015, 8, 26),
        _LIMIT_DAY,
        date(2022, 7, 1),
        date(2022, 7, 4),
        _SPLIT,
        _HALTED,
        date(2022, 7, 7),
        date(2020, 11, 16),
        date(2020, 11, 17),
    }
)


def _first_weekday_on_or_after(day: date) -> date:
    while day.weekday() >= 5:
        day += timedelta(days=1)
    return day


def _decade_open_days(start: date, end: date) -> list[date]:
    days: set[date] = set()
    cursor = date(start.year, start.month, 1)
    while cursor <= end:
        for anchor in _MONTH_ANCHORS:
            day = _first_weekday_on_or_after(date(cursor.year, cursor.month, anchor))
            if start <= day <= end:
                days.add(day)
        cursor = date(cursor.year + (cursor.month == 12), cursor.month % 12 + 1, 1)
    return sorted(days | {day for day in _PINNED if start <= day <= end})


def _decade_drift(index: int, day: date) -> float:
    phase = (day.year + index) % 4
    yearly = {0: 0.18, 1: -0.12, 2: 0.06, 3: -0.04}[phase]
    daily = (1.0 + yearly) ** (1.0 / 260.0) - 1.0
    wobble = 0.0008 if day.day % 3 == 0 else -0.0004 if day.day % 3 == 1 else 0.0
    return daily + wobble


def _decade_prices(
    index: int, ticker: str, base: float, days: list[date]
) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    previous = base
    for day in days:
        if ticker == "159917.SZ":
            price = (
                _159917_FINAL[day]
                if day in _159917_FINAL
                else round(previous * (1.008 if day >= date(2015, 4, 1) else 1.0005), 3)
            )
        elif ticker == "159941.SZ":
            if day >= _SPLIT:
                price = 0.596 if day == _SPLIT else round(previous * 1.0005, 3)
            else:
                price = round(previous * (1 + _decade_drift(index, day)), 3)
        else:
            price = round(previous * (1 + _decade_drift(index, day)), 3)
        if ticker == "159901.SZ" and day == _DIV_EX:
            price = round(previous - _DIV_CASH, 3)
        if ticker == "510880.SH" and day == _LIMIT_DAY:
            price = round(previous * 1.1, 3)
        pre_close = previous
        if ticker == "159941.SZ" and day == _SPLIT:
            pre_close = round(previous / 4, 3)
        if ticker == "159901.SZ" and day == _DIV_EX:
            pre_close = price
        halted = ticker == "159941.SZ" and day == _HALTED
        rows.append(
            {
                "source_ticker": ticker,
                "trade_date": day,
                "knowledge_date": day + timedelta(days=1),
                "open": pre_close,
                "high": max(pre_close, price),
                "low": min(pre_close, price),
                "close": price,
                "pre_close": pre_close,
                "volume": 0.0 if halted else 2_000_000.0,
                "amount": 0.0 if halted else round(price * 2_000_000.0, 2),
            }
        )
        if not halted:
            previous = price
    return rows


def _decade_bars() -> tuple[pl.DataFrame, pl.DataFrame]:
    etf_rows: list[dict[str, object]] = []
    for index, (_, ticker, _, listed, delisted, base) in enumerate(_DECADE_ETFS):
        first = max(date.fromisoformat(listed), date(2012, 1, 1))
        last = (
            date.fromisoformat(delisted) - timedelta(days=1)
            if delisted
            else _DECADE_RUN_END
        )
        etf_rows += _decade_prices(index, ticker, base, _decade_open_days(first, last))
    benchmark = _decade_prices(
        0, "000300.SH", 3300.0, _decade_open_days(date(2013, 1, 1), _DECADE_RUN_END)
    )
    return pl.DataFrame(etf_rows), pl.DataFrame(benchmark)


def _decade_fund_adj(etfs: pl.DataFrame) -> pl.DataFrame:
    dividend = etfs.filter(
        (pl.col("source_ticker") == "159901.SZ") & (pl.col("trade_date") == _DIV_EX)
    )
    pre_ex = etfs.filter(
        (pl.col("source_ticker") == "159901.SZ") & (pl.col("trade_date") < _DIV_EX)
    )["close"][-1]
    ex_ratio = round(float(pre_ex) / float(dividend["pre_close"][0]), 4)
    return etfs.select("source_ticker", "trade_date", "knowledge_date").with_columns(
        pl.when(pl.col("source_ticker") == "159941.SZ")
        .then(pl.when(pl.col("trade_date") >= _SPLIT).then(4.0).otherwise(1.0))
        .when(
            (pl.col("source_ticker") == "159901.SZ") & (pl.col("trade_date") >= _DIV_EX)
        )
        .then(ex_ratio)
        .otherwise(1.0)
        .alias("adj_factor")
    )


def _seed_decade_fixture(env: BacktestAsgiEnv) -> tuple[pl.DataFrame, str]:
    for iid, ticker, exchange, listed, delisted, _ in _DECADE_ETFS:
        env.register_instrument(
            iid,
            InstrumentRegistration(
                source_ticker=ticker,
                ticker=ticker[:6],
                name="ETF十年窗固定样例",
                exchange=exchange,
                asset_class="etf",
                list_date=listed,
                delist_date=delisted,
            ),
        )
    env.create_universe(
        _DECADE_UNIVERSE,
        "ETF十年窗固定样例",
        [
            {
                "instrument_id": iid,
                "effective_from": "2014-01-01",
                "source": "synthetic",
            }
            for iid, *_ in _DECADE_ETFS
        ],
    )
    cal_days = pl.date_range(_DECADE_CALENDAR[0], _DECADE_CALENDAR[1], eager=True)
    open_set = pl.Series(
        "_open", _decade_open_days(_DECADE_CALENDAR[0], _DECADE_CALENDAR[1])
    ).cast(pl.Date)
    env.retain_payload(
        "calendar",
        pl.DataFrame({"trade_date": cal_days}).with_columns(
            pl.col("trade_date").is_in(open_set).alias("is_open")
        ),
        period=(_DECADE_CALENDAR[0].isoformat(), _DECADE_CALENDAR[1].isoformat()),
    )
    etfs, benchmark = _decade_bars()
    data_end_iso = _DECADE_RUN_END.isoformat()
    env.retain_payload("etf_daily", etfs, period=("2006-01-01", data_end_iso))
    env.retain_payload("index_daily", benchmark, period=("2013-01-01", data_end_iso))
    env.retain_payload(
        "etf_dividend",
        pl.DataFrame(
            [
                {
                    "source_ticker": "159901.SZ",
                    "knowledge_date": date(2015, 6, 1),
                    "implementation_date": date(2015, 6, 1),
                    "div_proc": "实施",
                    "record_date": _DIV_RECORD,
                    "ex_dividend_date": _DIV_EX,
                    "pay_date": _DIV_PAY,
                    "gross_dividend_per_share": _DIV_CASH,
                    "stock_dividend_ratio": 0.0,
                }
            ]
        ),
        period=("2006-01-01", data_end_iso),
    )
    env.retain_payload(
        "etf_share_conversions",
        default_etf_share_conversions().filter(pl.col("source_ticker") == "159941.SZ"),
        period=("2006-01-01", data_end_iso),
        source="config",
    )
    rule_fields = (
        ("trading_category", "equity", "text"),
        ("trading_currency", "CNY", "text"),
        ("lot_size", "100", "count"),
        ("tick_size", "0.001", "price"),
        ("settlement_cycle", "1", "days"),
    )
    ref_rows = []
    for _, ticker, _, listed, _, _ in _DECADE_ETFS:
        start = max(date.fromisoformat(listed), _DECADE_RUN_START).isoformat()
        for field, val, unit in rule_fields:
            ref_rows.append(
                {
                    "source_ticker": ticker,
                    "field": field,
                    "value": val,
                    "unit": unit,
                    "effective_from": start,
                    "effective_to": None,
                    "basis": "synthetic dated exchange declaration (decade fixture)",
                }
            )
        limit = "0.2" if ticker == "588000.SH" else "0.1"
        ref_rows.append(
            {
                "source_ticker": ticker,
                "field": "price_limit_pct",
                "value": limit,
                "unit": "ratio",
                "effective_from": start,
                "effective_to": "2020-08-23" if ticker == "159915.SZ" else None,
                "basis": "synthetic dated exchange declaration (decade fixture)",
            }
        )
        if ticker == "159915.SZ":
            ref_rows.append(
                {
                    "source_ticker": ticker,
                    "field": "price_limit_pct",
                    "value": "0.2",
                    "unit": "ratio",
                    "effective_from": "2020-08-24",
                    "effective_to": None,
                    "basis": "szse 2020-08-24 first 20% band list (decade fixture)",
                }
            )
    env.retain_payload(
        "etf_reference",
        pl.DataFrame(
            ref_rows,
            schema={
                "source_ticker": pl.String,
                "field": pl.String,
                "value": pl.String,
                "unit": pl.String,
                "effective_from": pl.String,
                "effective_to": pl.String,
                "basis": pl.String,
            },
        ),
        period=("2006-01-01", data_end_iso),
        source="config",
    )
    for strat_id, seed_id, name in (
        (
            "etf_decade_rotation_fixture",
            "seed_etf_industry_rotation",
            "ETF轮动十年窗固定样例",
        ),
        ("etf_decade_trend_fixture", "seed_etf_trend_swing", "ETF趋势十年窗固定样例"),
    ):
        base = env.seed_spec_template(seed_id)
        env.create_and_publish_strategy(
            strat_id,
            name,
            {
                **base,
                "strategy_id": strat_id,
                "name": name,
                "universe": _DECADE_UNIVERSE,
            },
        )
    return etfs, data_end_iso


def _assert_decade_yearly_and_events(rep: dict[str, Any]) -> None:
    yearly = rep["yearly_performance"]
    assert [r["year"] for r in yearly] == list(range(2014, 2027))
    fills = rep["fee_statement"]["fills"]
    fees_by_year: dict[int, float] = {}
    trades_by_year: dict[int, int] = {}
    for fill in fills:
        yr = int(fill["trade_date"][:4])
        fees_by_year[yr] = fees_by_year.get(yr, 0.0) + fill["total_fee"]
        trades_by_year[yr] = trades_by_year.get(yr, 0) + 1
    for row in yearly:
        yr = row["year"]
        assert row["trade_count"] == trades_by_year.get(yr, 0)
        assert row["total_fees"] == pytest.approx(fees_by_year.get(yr, 0.0), abs=1e-2)

    terminated_fills = [f for f in fills if f["instrument_id"] == 2_009_917]
    assert any(
        f["direction"] == "buy" and f["trade_date"] < "2015-08-27"
        for f in terminated_fills
    )
    assert not any(f["trade_date"] >= "2015-08-27" for f in terminated_fills)
    assert not any(
        f["instrument_id"] == 2_009_941 and f["trade_date"] == "2022-07-06"
        for f in fills
    )
    assert len(rep["dividend_statement"]["conversions"]) == 1
    conv = rep["dividend_statement"]["conversions"][0]
    assert conv["instrument_id"] == 2_009_941
    assert conv["ratio"] == 4.0
    assert conv["effective_date"] == "2022-07-05"
    assert any(
        ev["instrument_id"] == 2_009_901 and ev["ex_date"] == "2015-06-09"
        for ev in rep["dividend_statement"]["events"]
    )


# 13 年双策略全周期容量回测（实测 ~22s），打 capacity 标进专用慢车道。
@pytest.mark.capacity
@pytest.mark.asyncio
async def test_decade_etf_rotation_and_trend_lifecycle_yearly_and_split_continuity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = BacktestAsgiEnv(tmp_path, monkeypatch)
    etfs, data_end_iso = _seed_decade_fixture(env)

    prep = HistoryPreparation(
        universe=_DECADE_UNIVERSE,
        asset_class="etf",
        start="2013-01-01",
        trading_from="2014-01-01",
        end="2026-11-06",
    )
    with pytest.raises(ValueError, match="missing retained fund_adj"):
        env.prepare_history(prep)

    env.retain_payload(
        "fund_adj", _decade_fund_adj(etfs), period=("2006-01-01", data_end_iso)
    )
    version = env.prepare_history(prep)

    async with env.client() as client:
        # 1. Rotation strategy
        rot_id = await env.submit_and_wait(
            client,
            {
                "strategy_id": "etf_decade_rotation_fixture",
                "strategy_version": 1,
                "start_date": "2014-01-01",
                "end_date": "2026-11-06",
                "initial_cash": 1_000_000,
                "historical_reconstruction": True,
                "data_version_id": version,
            },
        )
        saved = (await client.get(f"/api/v1/backtests/runs/{rot_id}/request")).json()[
            "data"
        ]
        assert saved["data_version_id"] == version
        assert len(saved["members"]) == 12

        rows = await env.participation_rows(
            client, rot_id, saved["participation_summary"]
        )
        by_key = {(r["instrument_id"], r["trade_date"]): r for r in rows}
        assert by_key[(2_008_800, "2020-11-09")]["status"] == "not_listed"
        assert by_key[(2_008_800, "2020-11-16")]["status"] == "warmup"
        assert by_key[(2_008_800, "2022-06-01")]["status"] == "eligible"
        assert by_key[(2_009_941, "2022-07-06")]["status"] == "zero_volume"
        exited = [
            r
            for r in rows
            if r["instrument_id"] == 2_009_917 and r["status"] == "delisted"
        ]
        assert len(exited) > 0
        assert exited[0]["trade_date"] == "2015-09-01"
        assert "已终止上市 2015-08-27" in (exited[0]["execution_rule"] or "")

        rep = (await client.get(f"/api/v1/backtests/runs/{rot_id}/report")).json()[
            "data"
        ]
        _assert_decade_yearly_and_events(rep)

        # 2. Trend strategy: split/halt NAV continuity
        trend_id = await env.submit_and_wait(
            client,
            {
                "strategy_id": "etf_decade_trend_fixture",
                "strategy_version": 1,
                "start_date": "2014-01-01",
                "end_date": "2026-11-06",
                "initial_cash": 1_000_000,
                "historical_reconstruction": True,
                "data_version_id": version,
            },
        )
        trend_nav = (await client.get(f"/api/v1/backtests/runs/{trend_id}/nav")).json()[
            "data"
        ]
        nav_by_date = {pt["trade_date"]: pt["nav"] for pt in trend_nav}
        for day in (
            "2022-07-01",
            "2022-07-04",
            "2022-07-05",
            "2022-07-06",
            "2022-07-07",
            "2022-07-11",
        ):
            val = nav_by_date.get(day)
            assert val is not None
            assert math.isfinite(val)
            assert val > 0
        pre_split, split_day, post_split = (
            nav_by_date["2022-07-04"],
            nav_by_date["2022-07-05"],
            nav_by_date["2022-07-06"],
        )
        assert abs(split_day / pre_split - 1.0) < 0.1
        assert abs(post_split / split_day - 1.0) < 0.1

        trend_rep = (
            await client.get(f"/api/v1/backtests/runs/{trend_id}/report")
        ).json()["data"]
        assert not any(
            f["instrument_id"] == 2_009_941 and f["trade_date"] == "2022-07-06"
            for f in trend_rep["fee_statement"]["fills"]
        )
        assert len(trend_rep["dividend_statement"]["conversions"]) == 1


# ---------------------------------------------------------------------------
# 2. Backtest NAV, benchmark 5-day gap, 404 no-benchmark, version preflight
# ---------------------------------------------------------------------------


class _NavStoreProvider:
    def __init__(
        self, frames: dict[InstrumentId, pl.DataFrame], id_map: dict[str, InstrumentId]
    ) -> None:
        self._frames = frames
        self._id_map = id_map

    def get_bars(self, query: BarQuery) -> pl.DataFrame:
        frames = [
            frame.with_columns(instrument_id=pl.lit(int(iid)))
            for ticker, iid in self._id_map.items()
            if ticker in query.instruments
            and (frame := self._frames.get(iid)) is not None
        ]
        if not frames:
            return pl.DataFrame()
        return pl.concat(frames, how="diagonal").filter(
            (pl.col("trade_date") >= query.start) & (pl.col("trade_date") <= query.end)
        )

    def get_schedule(self, start: str, end: str) -> pl.DataFrame:
        dates = sorted(
            {
                td
                for frame in self._frames.values()
                for td in frame["trade_date"].cast(pl.String).to_list()
                if start <= td <= end
            }
        )
        return pl.DataFrame({"trade_date": dates})

    def get_instruments(self, query: InstrumentQuery) -> pl.DataFrame:
        raise NotImplementedError

    def get_factor(
        self,
        name: str,
        instruments: tuple[str, ...],
        start: str,
        end: str,
        asof: str | None = None,
    ) -> pl.DataFrame:
        raise NotImplementedError


def _run_nav_engine_for_run(
    provider: _NavStoreProvider,
    id_map: dict[str, InstrumentId],
    *,
    run_id: str,
    start_iso: str,
    end_iso: str,
    initial_cash: float,
) -> BacktestReport:
    account = Account(
        cash=CashBook(available=initial_cash, settled=initial_cash, frozen=0.0)
    )
    fee_model = SimpleFeeModel()
    audit = ExecutionAuditCollector()
    feed = ProviderBackedDataFeed(
        provider=provider,
        tickers=tuple(id_map.keys()),
        start_date=start_iso,
        end_date=end_iso,
        id_map=id_map,
    )
    cfg = EngineConfig(
        start_date=start_iso,
        end_date=end_iso,
        initial_cash=initial_cash,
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
        config=cfg,
        pipeline=StrategyPipeline(
            [
                SignalStage(source_column="signal_value"),
                ScoringStage(method=ScoringMethod.RANK, ascending=False),
                RiskLockFilter(),
                SelectionStage(top_k=2),
            ]
        ),
        planner=SimpleExecutionPlanner(),
        brokerage=BacktestBrokerage(
            account=account,
            order_book=OrderBook(journal=InMemoryOrderEventJournal()),
            model=BrokerageModel(fee_model=fee_model),
        ),
        pre_trade_check=CompositePreTradeCheck(
            checks=(LotSizeCheck(), BuyingPowerCheck())
        ),
        data_feed=feed,
        synchronizer=BacktestSynchronizer(
            data_feed=feed,
            clock=SimulatedClock(
                initial=datetime(
                    int(start_iso[:4]),
                    int(start_iso[5:7]),
                    int(start_iso[8:10]),
                    tzinfo=UTC,
                )
            ),
            start_date=start_iso,
        ),
        options=EngineOptions(fee_model=fee_model, audit_collector=audit),
    )
    result = engine.run()
    assert not result.cancelled
    assert not result.skipped_dates
    return build_report(audit, run_id=run_id)


def _persist_nav_benchmark_run(
    env: BacktestAsgiEnv,
    *,
    run_svc: StrategyRunLifecycleStore,
    audit_svc: ExecutionAuditService,
    art_svc: StrategyArtifactService,
    provider: _NavStoreProvider,
    id_map: dict[str, InstrumentId],
    run_id: str,
    b_id: int | None,
    trading_days: list[date],
    initial_cash: float,
) -> None:
    start_iso = trading_days[0].isoformat()
    end_iso = trading_days[-1].isoformat()
    rep = _run_nav_engine_for_run(
        provider,
        id_map,
        run_id=run_id,
        start_iso=start_iso,
        end_iso=end_iso,
        initial_cash=initial_cash,
    )
    run_svc.create_run(
        run_id=run_id,
        strategy_id="sys-fx-etf-rotation",
        strategy_version="1",
        mode="backtest",
        parent_run_id="",
        config_json=json.dumps(
            {
                "start_date": start_iso,
                "end_date": end_iso,
                "planned_sessions": [d.isoformat() for d in trading_days],
                "planned_trading_days": len(trading_days),
                "initial_cash": initial_cash,
                "benchmark_id": b_id,
                "strategy_version": "1",
            },
            ensure_ascii=False,
            separators=(",", ":"),
        ),
    )
    run_svc.mark_running(run_id)
    run_svc.mark_completed(run_id)
    persist_audit(run_id, rep, audit_svc)
    persist_artifact(
        ArtifactPersistContext(run_id=run_id, report=rep),
        ArtifactPersistConfig(
            strategy_id="sys-fx-etf-rotation",
            strategy_version="1",
            initial_cash=initial_cash,
            rebalance_freq="daily",
            artifact_service=art_svc,
            write_fn=write_backtest_artifacts,
            base_spec_hash="e" * 64,
            spec_hash="e" * 64,
            parameter_hash="4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945",
            effective_parameters=(),
            research_snapshot_id=None,
            research_snapshot_manifest_hash=None,
            artifact_dir=str(env.root / "artifacts"),
            benchmark_id=InstrumentId(b_id) if b_id else None,
        ),
    )


def _build_nav_synthetic_frames(
    trading_days: list[date],
    universe_ids: tuple[int, int],
    bench_id: int,
    bench_hole: set[int],
) -> pl.DataFrame:
    def _closes(base: float, *, hump: bool) -> list[float]:
        out: list[float] = []
        for idx in range(len(trading_days)):
            drift = (
                -0.005 * (idx - 24)
                if hump and 24 <= idx <= 38
                else (0.004 if idx % 3 else 0.001)
            )
            prev = out[-1] if out else base
            out.append(round(prev * (1 + drift), 4))
        return out

    def _bars(
        iid: int, closes: list[float], *, skip: set[int] | None = None
    ) -> pl.DataFrame:
        skipped = skip or set()
        rows = []
        prev = closes[0]
        for idx, (day, close) in enumerate(zip(trading_days, closes, strict=True)):
            if idx not in skipped:
                open_ = round(prev + (close - prev) * 0.3, 4)
                rows.append(
                    {
                        "instrument_id": iid,
                        "trade_date": day.isoformat(),
                        "open": open_,
                        "high": round(max(open_, close) * 1.01, 4),
                        "low": round(min(open_, close) * 0.99, 4),
                        "close": close,
                        "pre_close": prev,
                        "volume": 1_200_000 + (idx % 7) * 35_000,
                        "amount": round(close * 1_200_000, 2),
                        "turnover_rate": 0.83,
                    }
                )
            prev = close
        return pl.DataFrame(rows)

    return pl.concat(
        [
            _bars(universe_ids[0], _closes(4.0, hump=True)),
            _bars(universe_ids[1], _closes(6.0, hump=False)),
            _bars(bench_id, _closes(4.0, hump=False), skip=bench_hole),
        ]
    )


def _seed_nav_benchmark_runs(
    env: BacktestAsgiEnv,
) -> tuple[str, str, list[date], set[int]]:
    run_with_bench = "asgi-fx-nav-001"
    run_no_bench = "asgi-fx-nav-002"
    bench_id = 2_001_003
    universe_ids = (2_001_001, 2_001_002)
    initial_cash = 1_000_000.0

    trading_days: list[date] = []
    cursor = date(2026, 1, 5)
    while len(trading_days) < 60:
        if cursor.weekday() < 5:
            trading_days.append(cursor)
        cursor += timedelta(days=1)
    bench_hole = set(range(30, 35))

    env.register_instrument(
        bench_id,
        InstrumentRegistration(
            source_ticker="159919.SZ",
            ticker="159919",
            name="沪深300ETF-基准验收",
            exchange="SZSE",
            asset_class="etf",
            list_date="2012-05-28",
        ),
    )
    raw_frames = _build_nav_synthetic_frames(
        trading_days, universe_ids, bench_id, bench_hole
    )
    pool = SQLitePool(str(env.state / "metadata/metadata.sqlite"))
    try:
        sql_client = SQLiteClient(pool)
        observed = datetime.now(UTC)
        bars_with_ticker = raw_frames.with_columns(
            pl.col("trade_date").alias("event_time"),
            pl.col("instrument_id")
            .replace_strict(
                {
                    universe_ids[0]: "510300.SH",
                    universe_ids[1]: "510500.SH",
                    bench_id: "159919.SZ",
                }
            )
            .alias("source_ticker"),
        )
        quotes = retain_fixture_payload(
            sql_client,
            env.state,
            dataset_id="etf_daily",
            source="tushare",
            payload=bars_with_ticker,
            created_at=observed,
        )
        cal_dates = pl.date_range(date(2025, 1, 1), date(2026, 6, 30), eager=True)
        cal_frame = pl.DataFrame(
            {
                "trade_date": cal_dates.dt.to_string("%Y-%m-%d"),
                "is_open": cal_dates.dt.weekday() <= 5,
            }
        )
        cal_receipt = retain_fixture_payload(
            sql_client,
            env.state,
            dataset_id="calendar",
            source="recorded",
            payload=cal_frame,
            created_at=observed,
        )
        publish_fixture_market(
            env.state,
            {
                "etf_daily": (quotes, bars_with_ticker),
                "calendar": (cal_receipt, cal_frame),
            },
            asset_class="etf",
        )
    finally:
        pool.close_all()

    seeded = (
        LakePartitionReader(env.state / "lake")
        .read_dataset("etf_bar_daily")
        .with_columns(pl.col("trade_date").cast(pl.String))
    )
    frames = {
        InstrumentId(iid): seeded.filter(pl.col("instrument_id") == iid).drop(
            "instrument_id"
        )
        for iid in universe_ids
    }
    id_map = {str(iid): InstrumentId(iid) for iid in universe_ids}
    provider = _NavStoreProvider(frames, id_map)

    container = make_app_container()
    try:
        catalog = container.get(StrategyCatalogService)
        orig_trend = catalog.get_spec("seed_etf_trend_swing", 1)
        assert orig_trend is not None
        catalog.save_spec(
            replace(
                orig_trend,
                version=2,
                parent_version=1,
                created_at="2026-11-09T00:00:00Z",
            ),
            state="draft",
        )
        run_svc = container.get(StrategyRunLifecycleStore)
        audit_svc = container.get(ExecutionAuditService)
        art_svc = container.get(StrategyArtifactService)
        for run_id, b_id in ((run_with_bench, bench_id), (run_no_bench, None)):
            _persist_nav_benchmark_run(
                env,
                run_svc=run_svc,
                audit_svc=audit_svc,
                art_svc=art_svc,
                provider=provider,
                id_map=id_map,
                run_id=run_id,
                b_id=b_id,
                trading_days=trading_days,
                initial_cash=initial_cash,
            )
    finally:
        container.close()
    return run_with_bench, run_no_bench, trading_days, bench_hole


@pytest.mark.asyncio
async def test_backtest_nav_benchmark_gap_404_and_version_preflight(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = BacktestAsgiEnv(tmp_path, monkeypatch)
    run_with_bench, run_no_bench, trading_days, bench_hole = _seed_nav_benchmark_runs(
        env
    )

    async with env.client() as client:
        # 1. Run with benchmark: NAV + non-interpolated benchmark + drawdown check
        nav_resp = await client.get(f"/api/v1/backtests/runs/{run_with_bench}/nav")
        assert nav_resp.status_code == 200
        nav_pts = nav_resp.json()["data"]
        assert len(nav_pts) == 60

        bench_resp = await client.get(
            f"/api/v1/backtests/runs/{run_with_bench}/benchmark"
        )
        assert bench_resp.status_code == 200
        bench_data = bench_resp.json()["data"]
        # 5-day hole is omitted (not interpolated!)
        assert len(bench_data["dates"]) == 55
        assert len(bench_data["navs"]) == 55
        hole_dates = {trading_days[i].isoformat() for i in bench_hole}
        assert set(bench_data["dates"]).isdisjoint(hole_dates)

        rep_resp = await client.get(f"/api/v1/backtests/runs/{run_with_bench}/report")
        assert rep_resp.status_code == 200
        kpi_mdd_pct = abs(float(rep_resp.json()["data"]["alpha_stats"]["max_drawdown"]))
        peak = 0.0
        deepest = 0.0
        for pt in nav_pts:
            v = float(pt["nav"])
            peak = max(peak, v)
            if peak > 0:
                deepest = max(deepest, (peak - v) / peak * 100.0)
        assert deepest > 0
        assert abs(deepest - kpi_mdd_pct) <= 0.1

        # 2. Run without configured benchmark: /benchmark returns honest 404
        no_bench_nav = await client.get(f"/api/v1/backtests/runs/{run_no_bench}/nav")
        assert no_bench_nav.status_code == 200
        assert len(no_bench_nav.json()["data"]) == 60
        no_bench = await client.get(f"/api/v1/backtests/runs/{run_no_bench}/benchmark")
        assert no_bench.status_code == 404

        # 3. Exact version preflight without canonical data returns 400 (zero runs)
        preflight = await client.get(
            "/api/v1/backtests/historical-coverage",
            params={
                "strategy_id": "seed_etf_trend_swing",
                "strategy_version": 1,
                "start_date": "2025-01-02",
                "end_date": "2025-01-31",
            },
        )
        assert preflight.status_code == 400
        assert "no completed canonical data; prepare data first" in preflight.text
        runs = await client.get(
            "/api/v1/backtests/runs", params={"strategy_id": "seed_etf_trend_swing"}
        )
        assert runs.status_code == 200
        assert runs.json()["data"] == []
