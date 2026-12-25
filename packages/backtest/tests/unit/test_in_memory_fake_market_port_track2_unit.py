"""Pure in-memory Fake ``BacktestMarketPort`` Track 2 backtest test (local-228 E5).

Verifies that ``ditto_backtest`` executes a full Track 2 event-driven backtest
using ONLY an in-memory ``BacktestMarketPort`` fake (zero disk Parquet files,
zero ``ditto_data`` imports, zero ``loguru`` imports) across:
- ``601899.SH`` (``par_value = 0.1``) ex-date cash + bonus-share corporate action,
- full-day suspension blocking order execution,
- one-word limit-up blocking buy fill, and
- injected ``LoggerPort`` capturing engine diagnostic events.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path

import polars as pl
import pytest
from ditto_backtest.audit import ExecutionAuditCollector
from ditto_backtest.brokerage import BacktestBrokerage
from ditto_backtest.config import EngineConfig, EngineMode
from ditto_backtest.data_feed import ProviderBackedDataFeed
from ditto_backtest.engine import EngineLoop, EngineOptions
from ditto_backtest.market_port import (
    BacktestMarketPort,
    BarQuery,
    CorporateActionQuery,
)
from ditto_backtest.simulation import BrokerageModel
from ditto_backtest.simulation.fill import AShareFillModel
from ditto_backtest.simulation.settlement import AShareSettlementModel
from ditto_backtest.synchronizer import BacktestSynchronizer
from ditto_execution.orders.book import OrderBook
from ditto_execution.orders.journal import InMemoryOrderEventJournal
from ditto_execution.planner import SimpleExecutionPlanner
from ditto_execution.reality import AShareFeeModel
from ditto_execution.reality.ordinary_equity import (
    CashEquityListing,
    stock_rule_history,
)
from ditto_execution.rules import InMemoryRuleProvider
from ditto_kernel.clock import SimulatedClock
from ditto_kernel.identity import InstrumentId
from ditto_kernel.logger_port import LoggerPort
from ditto_kernel.reference import InstrumentMasterRow
from ditto_kernel.trading import FeeSchedule, TradingRuleSet
from ditto_portfolio.accounting import Account, CashBook
from ditto_portfolio.accounting.dividends import Distribution
from ditto_risk.pre_trade import (
    BuyingPowerCheck,
    CompositePreTradeCheck,
    LotSizeCheck,
)
from ditto_strategy.alpha.context import StrategyContext
from ditto_strategy.alpha.models import TargetPortfolio
from ditto_strategy.alpha.pipeline import StrategyInputBundle, StrategyPipeline


@dataclass(frozen=True)
class RawCorporateActionFact:
    """Raw in-memory dividend & bonus-share disclosure before par_value derivation."""

    ticker: str
    announcement_date: date
    record_date: date
    ex_date: date
    pay_date: date
    cash_div_per_share_pretax: float
    bonus_share_ratio: float
    source_snapshot_id: str = "mem:div:gen-1"


class InMemoryFakeMarketPort:
    """Zero-disk in-memory ``BacktestMarketPort`` adapter for pure unit tests."""

    def __init__(
        self,
        bars: pl.DataFrame,
        trading_days: list[str],
        *,
        masters: tuple[InstrumentMasterRow, ...] = (),
        raw_actions: tuple[RawCorporateActionFact, ...] = (),
    ) -> None:
        self._bars = bars
        self._masters = {m.vendor_code: m for m in masters}
        self._raw_actions = raw_actions
        self._schedule = pl.DataFrame(
            {"trade_date": trading_days, "is_open": [True] * len(trading_days)},
            schema={"trade_date": pl.String, "is_open": pl.Boolean},
        )

    def get_bars(self, query: BarQuery) -> pl.DataFrame:
        return self._bars.filter(
            pl.col("ticker").is_in(list(query.instruments))
            & (pl.col("trade_date") >= query.start)
            & (pl.col("trade_date") <= query.end)
        )

    def get_schedule(self, start: str, end: str) -> pl.DataFrame:
        return self._schedule.filter(
            (pl.col("trade_date") >= start) & (pl.col("trade_date") <= end)
        )

    def get_corporate_actions(
        self, query: CorporateActionQuery
    ) -> tuple[Distribution, ...]:
        start_d = date.fromisoformat(query.start)
        end_d = date.fromisoformat(query.end)
        cutoff = date.fromisoformat(query.asof) if query.asof is not None else end_d
        requested = set(query.instruments)
        out: list[Distribution] = []
        for fact in self._raw_actions:
            master = self._masters.get(fact.ticker)
            if (
                master is None
                or fact.ticker not in requested
                or not (start_d <= fact.ex_date <= end_d)
                or fact.announcement_date > cutoff
            ):
                continue
            out.append(
                Distribution(
                    instrument_id=InstrumentId(master.instrument_id),
                    record_date=fact.record_date,
                    ex_date=fact.ex_date,
                    pay_date=fact.pay_date,
                    gross_per_share=fact.cash_div_per_share_pretax,
                    announcement_date=fact.announcement_date,
                    source_snapshot_id=fact.source_snapshot_id,
                    source_ticker=fact.ticker,
                    share_ratio=fact.bonus_share_ratio,
                    listing_date=fact.ex_date,
                    taxable_share_income=fact.bonus_share_ratio * master.par_value,
                    share_tax_basis=(
                        f"bonus_share_face_value_cny_{master.par_value:g}"
                        if fact.bonus_share_ratio > 0.0
                        else ""
                    ),
                    asset_class="stock" if master.asset_class == "stock" else "etf",
                )
            )
        return tuple(out)


@dataclass
class CapturingLogger:
    """In-memory ``LoggerPort`` spy verifying zero ``loguru`` coupling."""

    messages: list[tuple[str, str]]

    def debug(self, message: str, /, *args: object, **kwargs: object) -> None:
        self.messages.append(("debug", message))

    def info(self, message: str, /, *args: object, **kwargs: object) -> None:
        self.messages.append(("info", message))

    def warning(self, message: str, /, *args: object, **kwargs: object) -> None:
        self.messages.append(("warning", message))

    def error(self, message: str, /, *args: object, **kwargs: object) -> None:
        self.messages.append(("error", message))


class _ScheduledTargetPipeline(StrategyPipeline):
    """Deterministic test pipeline emitting scheduled target weights by date."""

    def __init__(self, schedule: dict[str, dict[InstrumentId, float]]) -> None:
        super().__init__([])
        self._schedule = schedule

    def run(
        self,
        context: StrategyContext,
        input_bundle: StrategyInputBundle,
    ) -> TargetPortfolio:
        _ = context
        td = input_bundle.trade_date
        weights = self._schedule.get(td, {})
        return TargetPortfolio(
            trade_date=td,
            strategy_id=input_bundle.strategy_id,
            run_id=input_bundle.run_id,
            positions=dict(weights),
            cash_target=max(0.0, 1.0 - sum(weights.values())),
        )


@pytest.mark.unit
def test_pure_in_memory_fake_market_port_drives_track2_par01_dividend_halt_and_limits(
    tmp_path: Path,
) -> None:
    """E5 Main Example: 0 Parquet; Fake BacktestMarketPort + par_value=0.1 Track 2."""
    zijin_master = InstrumentMasterRow(
        instrument_id=1001,
        vendor_code="601899.SH",
        ticker="601899",
        name="紫金矿业",
        asset_class="stock",
        exchange="SSE",
        list_date=date(2008, 4, 25),
    )
    peer_master = InstrumentMasterRow(
        instrument_id=1002,
        vendor_code="600519.SH",
        ticker="600519",
        name="贵州茅台",
        asset_class="stock",
        exchange="SSE",
        list_date=date(2001, 8, 27),
    )
    assert zijin_master.par_value == pytest.approx(0.1)
    assert peer_master.par_value == pytest.approx(1.0)

    z_id = InstrumentId(zijin_master.instrument_id)
    p_id = InstrumentId(peer_master.instrument_id)
    days = [
        "2026-03-02",  # D0: signal 50% Zijin (1001) + 40% Peer (1002)
        "2026-03-03",  # D1: Zijin fills @ 10.00; Peer 1-word limit-up -> blocked
        "2026-03-04",  # D2: Zijin record_date; Peer suspended -> blocked
        "2026-03-05",  # D3: Zijin ex-date: 0.20 cash + 0.50 bonus (par=0.1)
        "2026-03-06",  # D4: signal liquidate all (0%); Peer resumes
        "2026-03-09",  # D5: Zijin sells 1.5x sh (<1m 20% div tax on par=0.1)
    ]

    bars = pl.DataFrame(
        [
            # 601899.SH (Zijin, par_value=0.1): ex-date drop on 2026-03-05 10.40 -> 6.80
            {
                "instrument_id": 1001,
                "ticker": "601899.SH",
                "trade_date": "2026-03-02",
                "open": 10.0,
                "high": 10.2,
                "low": 9.9,
                "close": 10.0,
                "pre_close": 9.9,
                "volume": 5_000_000.0,
                "amount": 50_000_000.0,
                "limit_up": 10.89,
                "limit_down": 8.91,
                "is_suspended": False,
                "is_st": False,
                "source_snapshot_id": "mem:eq:gen-1",
            },
            {
                "instrument_id": 1001,
                "ticker": "601899.SH",
                "trade_date": "2026-03-03",
                "open": 10.0,
                "high": 10.3,
                "low": 9.95,
                "close": 10.2,
                "pre_close": 10.0,
                "volume": 5_000_000.0,
                "amount": 50_500_000.0,
                "limit_up": 11.00,
                "limit_down": 9.00,
                "is_suspended": False,
                "is_st": False,
                "source_snapshot_id": "mem:eq:gen-1",
            },
            {
                "instrument_id": 1001,
                "ticker": "601899.SH",
                "trade_date": "2026-03-04",
                "open": 10.2,
                "high": 10.5,
                "low": 10.1,
                "close": 10.4,
                "pre_close": 10.2,
                "volume": 5_000_000.0,
                "amount": 51_500_000.0,
                "limit_up": 11.22,
                "limit_down": 9.18,
                "is_suspended": False,
                "is_st": False,
                "source_snapshot_id": "mem:eq:gen-1",
            },
            {
                "instrument_id": 1001,
                "ticker": "601899.SH",
                "trade_date": "2026-03-05",
                "open": 6.80,
                "high": 7.00,
                "low": 6.75,
                "close": 6.90,
                "pre_close": 6.80,
                "volume": 6_000_000.0,
                "amount": 41_400_000.0,
                "limit_up": 7.48,
                "limit_down": 6.12,
                "is_suspended": False,
                "is_st": False,
                "source_snapshot_id": "mem:eq:gen-1",
            },
            {
                "instrument_id": 1001,
                "ticker": "601899.SH",
                "trade_date": "2026-03-06",
                "open": 6.90,
                "high": 7.10,
                "low": 6.85,
                "close": 7.00,
                "pre_close": 6.90,
                "volume": 5_500_000.0,
                "amount": 38_500_000.0,
                "limit_up": 7.59,
                "limit_down": 6.21,
                "is_suspended": False,
                "is_st": False,
                "source_snapshot_id": "mem:eq:gen-1",
            },
            {
                "instrument_id": 1001,
                "ticker": "601899.SH",
                "trade_date": "2026-03-09",
                "open": 7.00,
                "high": 7.15,
                "low": 6.95,
                "close": 7.05,
                "pre_close": 7.00,
                "volume": 5_500_000.0,
                "amount": 38_775_000.0,
                "limit_up": 7.70,
                "limit_down": 6.30,
                "is_suspended": False,
                "is_st": False,
                "source_snapshot_id": "mem:eq:gen-1",
            },
            # 600519.SH (Peer): 1-word limit-up on D1 and suspended on D2
            {
                "instrument_id": 1002,
                "ticker": "600519.SH",
                "trade_date": "2026-03-02",
                "open": 20.0,
                "high": 20.2,
                "low": 19.8,
                "close": 20.0,
                "pre_close": 19.9,
                "volume": 2_000_000.0,
                "amount": 40_000_000.0,
                "limit_up": 21.89,
                "limit_down": 17.91,
                "is_suspended": False,
                "is_st": False,
                "source_snapshot_id": "mem:eq:gen-1",
            },
            {
                "instrument_id": 1002,
                "ticker": "600519.SH",
                "trade_date": "2026-03-03",
                "open": 22.0,
                "high": 22.0,
                "low": 22.0,
                "close": 22.0,
                "pre_close": 20.0,
                "volume": 50_000.0,
                "amount": 1_100_000.0,
                "limit_up": 22.0,
                "limit_down": 18.0,
                "is_suspended": False,
                "is_st": False,
                "source_snapshot_id": "mem:eq:gen-1",
            },
            {
                "instrument_id": 1002,
                "ticker": "600519.SH",
                "trade_date": "2026-03-04",
                "open": 22.0,
                "high": 22.0,
                "low": 22.0,
                "close": 22.0,
                "pre_close": 22.0,
                "volume": 0.0,
                "amount": 0.0,
                "limit_up": 24.2,
                "limit_down": 19.8,
                "is_suspended": True,
                "is_st": False,
                "source_snapshot_id": "mem:eq:gen-1",
            },
            {
                "instrument_id": 1002,
                "ticker": "600519.SH",
                "trade_date": "2026-03-05",
                "open": 21.5,
                "high": 21.8,
                "low": 21.2,
                "close": 21.6,
                "pre_close": 22.0,
                "volume": 2_000_000.0,
                "amount": 43_200_000.0,
                "limit_up": 24.2,
                "limit_down": 19.8,
                "is_suspended": False,
                "is_st": False,
                "source_snapshot_id": "mem:eq:gen-1",
            },
            {
                "instrument_id": 1002,
                "ticker": "600519.SH",
                "trade_date": "2026-03-06",
                "open": 21.6,
                "high": 22.0,
                "low": 21.4,
                "close": 21.8,
                "pre_close": 21.6,
                "volume": 2_000_000.0,
                "amount": 43_600_000.0,
                "limit_up": 23.76,
                "limit_down": 19.44,
                "is_suspended": False,
                "is_st": False,
                "source_snapshot_id": "mem:eq:gen-1",
            },
            {
                "instrument_id": 1002,
                "ticker": "600519.SH",
                "trade_date": "2026-03-09",
                "open": 21.8,
                "high": 22.1,
                "low": 21.6,
                "close": 22.0,
                "pre_close": 21.8,
                "volume": 2_000_000.0,
                "amount": 44_000_000.0,
                "limit_up": 23.98,
                "limit_down": 19.62,
                "is_suspended": False,
                "is_st": False,
                "source_snapshot_id": "mem:eq:gen-1",
            },
        ],
        infer_schema_length=None,
    )

    fake_port = InMemoryFakeMarketPort(
        bars=bars,
        trading_days=days,
        masters=(zijin_master, peer_master),
        raw_actions=(
            RawCorporateActionFact(
                ticker="601899.SH",
                announcement_date=date(2026, 3, 2),
                record_date=date(2026, 3, 4),
                ex_date=date(2026, 3, 5),
                pay_date=date(2026, 3, 5),
                cash_div_per_share_pretax=0.20,
                bonus_share_ratio=0.50,
            ),
        ),
    )
    assert isinstance(fake_port, BacktestMarketPort)
    assert list(tmp_path.rglob("*.parquet")) == []

    calendar_days = [
        "2026-02-23",
        "2026-02-24",
        "2026-02-25",
        "2026-02-26",
        "2026-02-27",
        *days,
    ]

    # Build A-share rules using authoritative par_value from InstrumentMasterRow
    rule_tuples = [
        *stock_rule_history(
            CashEquityListing(
                instrument_id=z_id,
                ticker=zijin_master.ticker,
                asset_class="stock",
                exchange=zijin_master.exchange,
                list_date="2008-04-25",
                delist_date=None,
                par_value=zijin_master.par_value,
            ),
            commission_rate=0.0002,
            start=days[0],
            end=days[-1],
            trading_days=calendar_days,
        ),
        *stock_rule_history(
            CashEquityListing(
                instrument_id=p_id,
                ticker=peer_master.ticker,
                asset_class="stock",
                exchange=peer_master.exchange,
                list_date="2001-08-27",
                delist_date=None,
                par_value=peer_master.par_value,
            ),
            commission_rate=0.0002,
            start=days[0],
            end=days[-1],
            trading_days=calendar_days,
        ),
    ]
    defs = {r[0].instrument_id: r[0] for r in rule_tuples}
    tr_by_id: dict[InstrumentId, list[TradingRuleSet]] = {}
    fee_by_id: dict[InstrumentId, list[FeeSchedule]] = {}
    for defn, tr, fee in rule_tuples:
        tr_by_id.setdefault(defn.instrument_id, []).append(tr)
        fee_by_id.setdefault(defn.instrument_id, []).append(fee)
    rule_provider = InMemoryRuleProvider(
        definitions=defs,
        trading_rules={
            k: list({r.as_of_date: r for r in v}.values()) for k, v in tr_by_id.items()
        },
        fee_schedules={
            k: list({r.as_of_date: r for r in v}.values()) for k, v in fee_by_id.items()
        },
    )
    fee_model = AShareFeeModel()

    # Load corporate actions strictly through consumer-owned BacktestMarketPort:
    # 0.50 bonus * 0.1 CNY par value = 0.05 CNY taxable share income per old share
    port_dividends = fake_port.get_corporate_actions(
        CorporateActionQuery(
            instruments=("601899.SH", "600519.SH"),
            start=days[0],
            end=days[-1],
            asof=days[-1],
        )
    )
    assert len(port_dividends) == 1
    assert port_dividends[0].taxable_share_income == pytest.approx(0.05)

    feed = ProviderBackedDataFeed(
        fake_port,
        tickers=("601899.SH", "600519.SH"),
        start_date=days[0],
        end_date=days[-1],
        id_map={"601899.SH": z_id, "600519.SH": p_id},
    )
    clock = SimulatedClock(initial=datetime(2026, 3, 2, tzinfo=UTC))
    sync = BacktestSynchronizer(data_feed=feed, clock=clock, start_date=days[0])

    schedule: dict[str, dict[InstrumentId, float]] = {
        "2026-03-02": {
            z_id: 0.50,
            p_id: 0.40,
        },  # D1 fill: Zijin fills, Peer blocked by 1-word limit-up
        "2026-03-03": {
            z_id: 0.50,
            p_id: 0.40,
        },  # D2 fill: Peer blocked by full-day suspension
        "2026-03-04": {z_id: 0.50},
        "2026-03-05": {z_id: 0.50},
        "2026-03-06": {},  # D5 liquidate all Zijin shares (incl. 0.5x bonus)
        "2026-03-09": {},
    }
    pipeline = _ScheduledTargetPipeline(schedule)
    audit = ExecutionAuditCollector()
    spy_logger = CapturingLogger(messages=[])
    assert isinstance(spy_logger, LoggerPort)

    initial_cash = 100_000.0
    account = Account(
        cash=CashBook(available=initial_cash, settled=initial_cash, frozen=0.0),
        floor_fractional_shares=True,
        dividends=port_dividends,
    )
    brokerage = BacktestBrokerage(
        account=account,
        order_book=OrderBook(journal=InMemoryOrderEventJournal()),
        model=BrokerageModel(
            fill_model=AShareFillModel(),
            settlement_model=AShareSettlementModel(
                trading_calendar=tuple(calendar_days)
            ),
            fee_model=fee_model,
        ),
        rules_getter=lambda iid, day: rule_provider.get_rules(day, [iid])[iid],
    )
    config = EngineConfig(
        start_date=days[0],
        end_date=days[-1],
        initial_cash=initial_cash,
        spec_hash="a" * 64,
        base_spec_hash="a" * 64,
        parameter_hash="4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945",
        effective_parameters=(),
        research_snapshot_id=None,
        research_snapshot_manifest_hash=None,
        mode=EngineMode.BACKTEST,
        strategy_id="fake-port-e5",
        strategy_run_id="fake-port-e5-run",
        rebalance_freq="daily",
        execution_delay=1,
    )
    engine = EngineLoop(
        config=config,
        pipeline=pipeline,
        planner=SimpleExecutionPlanner(),
        brokerage=brokerage,
        pre_trade_check=CompositePreTradeCheck((LotSizeCheck(), BuyingPowerCheck())),
        data_feed=feed,
        synchronizer=sync,
        options=EngineOptions(
            fee_model=fee_model,
            rule_provider=rule_provider,
            audit_collector=audit,
            logger=spy_logger,
        ),
    )

    result = engine.run()
    assert result.skipped_dates == ()
    assert result.failure_artifacts == ()

    # Peer (1002) blocked by limit-up on D1 and suspension on D2 -> 0 fills
    peer_fills = [f for f in result.fills if f.instrument_id == p_id]
    assert peer_fills == []

    # Zijin (1001): bought 5,000 sh, +2,500 bonus on 2026-03-05 -> sold all 7,500 sh
    zijin_fills = [f for f in result.fills if f.instrument_id == z_id]
    buy_fills = [f for f in zijin_fills if f.direction.value == "buy"]
    sell_fills = [f for f in zijin_fills if f.direction.value == "sell"]
    assert len(buy_fills) == 1
    assert buy_fills[0].filled_quantity == 5000
    assert sum(f.filled_quantity for f in sell_fills) == 7500
    assert result.account_view is not None
    assert result.account_view.positions == {}

    # Exact dividend + par_value=0.1 tax verification:
    # Pretax cash dividend = 5,000 * 0.20 = 1,000.00 CNY
    # Statutory taxable base (par=0.1) = 5,000 * (0.20 + 0.50 * 0.1) = 1,250.00 CNY
    # Holding <= 1 month (20%) withholding tax = 1,250.00 * 0.20 = 250.00 CNY
    # (Wrong par=1.0 would have taxed 5,000 * 0.70 * 0.20 = 700.00 CNY!)
    snapshots = dict(audit.get_daily_snapshots())
    assert len(snapshots) == len(days)
    assert snapshots["2026-03-05"].positions[z_id].quantity == 7500
    gross_trade_pnl = sum(f.filled_quantity * f.fill_price for f in sell_fills) - sum(
        f.filled_quantity * f.fill_price for f in buy_fills
    )
    total_fees = sum(f.fee for f in zijin_fills)
    assert result.final_nav == pytest.approx(
        initial_cash + gross_trade_pnl + 1000.0 - 250.0 - total_fees,
        abs=0.05,
    )
