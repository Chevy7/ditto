"""端到端同批次卖出资金可用：换仓日的买单用当日卖出款当日成交。

盘前校验在成交之前逐单进行。引擎 0.3.0 起卖单先于买单，卖出款项按定量参考价
扣估算费用计入可用资金，整单买不起时缩到买得起的整手；成交时仍由资金闸兜底。
旧版 0.1.0、0.2.0 只看批次开始时的现金，换仓日依赖当日卖出款的买单被拒，净值不变。
"""

from __future__ import annotations

import importlib.util
from datetime import UTC, datetime
from pathlib import Path

import polars as pl
import pytest
from ditto_backtest.audit import ExecutionAuditCollector
from ditto_backtest.brokerage import BacktestBrokerage
from ditto_backtest.engine import EngineConfig, EngineLoop, EngineOptions
from ditto_backtest.simulation import (
    AShareFillModel,
    BrokerageModel,
    FillModel,
    SimpleFillModel,
)
from ditto_backtest.synchronizer import BacktestSynchronizer
from ditto_execution.orders.book import OrderBook
from ditto_execution.orders.journal import InMemoryOrderEventJournal
from ditto_execution.planner import SimpleExecutionPlanner
from ditto_execution.reality import SimpleFeeModel
from ditto_execution.reality.ordinary_equity import (
    CashEquityListing,
    stock_rule_history,
)
from ditto_kernel.clock import SimulatedClock
from ditto_kernel.identity import InstrumentId
from ditto_kernel.order import OrderSide
from ditto_portfolio.accounting import Account, CashBook
from ditto_risk.pre_trade import BuyingPowerCheck, CompositePreTradeCheck, LotSizeCheck
from ditto_strategy.alpha.context import StrategyContext
from ditto_strategy.alpha.models import TargetPortfolio
from ditto_strategy.alpha.pipeline import StrategyInputBundle, StrategyPipeline
from ditto_strategy.alpha.templates.etf_rotation import (
    ETFRotationConfig,
    build_etf_rotation_pipeline,
)

_conftest_path = Path(__file__).parent / "conftest.py"
_spec = importlib.util.spec_from_file_location("_conftest", _conftest_path)
# conftest.py 必然存在，对真实 .py 文件返回的 spec 含 loader；断言收窄而非忽略。
assert _spec is not None
assert _spec.loader is not None
_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_mod)

INITIAL_CASH = _mod.INITIAL_CASH
build_test_data_feed = _mod.build_test_data_feed
write_parquet_data = _mod.write_parquet_data

_EMPTY_PARAMETER_HASH = (
    "4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945"
)
_DATES = [
    "2026-01-05",
    "2026-01-06",
    "2026-01-07",
    "2026-01-08",
    "2026-01-09",
    "2026-01-12",
    "2026-01-13",
    "2026-01-14",
    "2026-01-15",
    "2026-01-16",
    "2026-01-19",
    "2026-01-20",
]


def _bars(
    closes: list[float],
    *,
    suspended: list[bool] | None = None,
    limit_down: list[float | None] | None = None,
    volume: list[float] | None = None,
) -> pl.DataFrame:
    """逐日行情；参考昨收取前一日的收盘，首日取当日收盘。"""
    reference = [closes[0], *closes[:-1]]
    return pl.DataFrame(
        {
            "trade_date": _DATES[: len(closes)],
            "open": reference,
            "high": [close * 1.01 for close in closes],
            "low": [close * 0.99 for close in closes],
            "close": closes,
            "pre_close": reference,
            "prev_close": reference,
            "volume": volume or [1_000_000.0] * len(closes),
            "amount": [close * 1_000_000.0 for close in closes],
            "is_suspended": suspended or [False] * len(closes),
            "limit_down": limit_down or [None] * len(closes),
        }
    )


class _DatedTargetPipeline:
    """按交易日给固定目标权重，只留订单定量、验资与成交。"""

    def __init__(self, targets: dict[str, dict[int, float]]) -> None:
        self._targets = {
            day: {InstrumentId(key): weight for key, weight in weights.items()}
            for day, weights in targets.items()
        }

    def run(
        self, context: StrategyContext, bundle: StrategyInputBundle
    ) -> TargetPortfolio:
        weights = self._targets[bundle.trade_date]
        return TargetPortfolio(
            trade_date=bundle.trade_date,
            strategy_id="dated-target",
            run_id="run-e2e",
            positions=dict(weights),
            cash_target=1.0 - sum(weights.values()),
        )


def _run(
    tmp_path: Path,
    data: dict[int, pl.DataFrame],
    engine_version: str,
    pipeline: StrategyPipeline | _DatedTargetPipeline,
    fill_model: FillModel | None = None,
    rules_getter=None,
):
    dates = next(iter(data.values()))["trade_date"].to_list()
    data_dir = write_parquet_data(tmp_path, data)
    data_feed = build_test_data_feed(data_dir, dates[0], dates[-1])
    audit = ExecutionAuditCollector()
    config = EngineConfig(
        start_date=dates[0],
        end_date=dates[-1],
        initial_cash=INITIAL_CASH,
        spec_hash="e" * 64,
        base_spec_hash="e" * 64,
        parameter_hash=_EMPTY_PARAMETER_HASH,
        effective_parameters=(),
        research_snapshot_id=None,
        research_snapshot_manifest_hash=None,
        strategy_id="same-batch-proceeds",
        strategy_run_id="run-e2e",
        engine_version=engine_version,
    )
    brokerage = BacktestBrokerage(
        account=Account(cash=CashBook(INITIAL_CASH, INITIAL_CASH, 0.0)),
        order_book=OrderBook(journal=InMemoryOrderEventJournal()),
        model=BrokerageModel(
            fill_model=fill_model or SimpleFillModel(), fee_model=SimpleFeeModel()
        ),
        record_execution_gaps=True,
        rules_getter=rules_getter,
    )
    engine = EngineLoop(
        config=config,
        pipeline=pipeline,
        planner=SimpleExecutionPlanner(),
        brokerage=brokerage,
        pre_trade_check=CompositePreTradeCheck(
            checks=(LotSizeCheck(), BuyingPowerCheck())
        ),
        data_feed=data_feed,
        synchronizer=BacktestSynchronizer(
            data_feed=data_feed,
            clock=SimulatedClock(initial=datetime(2026, 1, 5, tzinfo=UTC)),
            start_date=dates[0],
        ),
        options=EngineOptions(fee_model=SimpleFeeModel(), audit_collector=audit),
    )
    result = engine.run()
    return result, audit.get_pre_trade_log(), brokerage.execution_gaps() or ()


def _day(fill) -> str:
    return fill.event_time.date().isoformat()


def _cash_after(fills) -> float:
    """按成交逐笔推算成交后的可用现金。"""
    cash = float(INITIAL_CASH)
    for fill in fills:
        notional = fill.filled_quantity * fill.fill_price
        spent = (
            notional + fill.fee
            if fill.direction == OrderSide.BUY
            else -(notional - fill.fee)
        )
        cash -= spent
    return cash


# 标的 2 先涨后平，标的 1 先跌后涨，两者轮换成为动量第一名；标的 3 恒定不动。
# 每日收盘都比参考昨收高，成交价高于定量用的参考价。
_ROTATION_CLOSES = {
    1: [10.0, 9.9, 9.8, 9.7, 9.6, 9.6, 10.0, 10.5, 11.0, 11.5, 12.0, 12.0],
    2: [20.0, 20.5, 21.0, 21.5, 22.0, 22.5, 22.5, 22.5, 22.5, 22.5, 22.5, 22.5],
    3: [5.0] * 12,
}


def _rotation_pipeline() -> StrategyPipeline:
    return StrategyPipeline(
        build_etf_rotation_pipeline(ETFRotationConfig(top_k=1, cash_target=0.0))
    )


def _rotation_data() -> dict[int, pl.DataFrame]:
    return {iid: _bars(closes) for iid, closes in _ROTATION_CLOSES.items()}


class TestRotationDayBuys:
    def test_engine_0_3_0_buys_with_the_same_days_sale_proceeds(
        self, tmp_path: Path
    ) -> None:
        """换仓日：卖单与买单同日成交，验资不再因批次起始现金不足而拒单。"""
        result, decisions, _ = _run(
            tmp_path, _rotation_data(), "0.3.0", _rotation_pipeline()
        )

        sells = {
            _day(fill) for fill in result.fills if fill.direction == OrderSide.SELL
        }
        buys = {_day(fill) for fill in result.fills if fill.direction == OrderSide.BUY}
        assert sells
        # 每个有卖出的交易日都有买入，换仓不再顺延到之后的决策日。
        assert sells <= buys
        assert not [
            record.trade_date
            for record in decisions
            if record.decision == "rejected"
            and str(record.reason or "").startswith("buying_power")
            and record.trade_date in sells
        ]
        assert round(result.final_nav, 2) == 1_300_465.05

    @pytest.mark.parametrize(
        ("engine_version", "final_nav"),
        [("0.1.0", 1_245_785.81), ("0.2.0", 1_116_243.22)],
    )
    def test_older_engines_keep_rejecting_rotation_buys(
        self, tmp_path: Path, engine_version: str, final_nav: float
    ) -> None:
        """旧版按原口径重放：换仓日的买单被购买力校验拒掉，期末净值不变。"""
        result, decisions, _ = _run(
            tmp_path, _rotation_data(), engine_version, _rotation_pipeline()
        )

        rotation = [record for record in decisions if record.trade_date == "2026-01-13"]
        assert any(
            record.direction == "sell" and record.decision == "accepted"
            for record in rotation
        )
        assert any(
            record.direction == "buy"
            and record.decision == "rejected"
            and str(record.reason or "").startswith("buying_power")
            for record in rotation
        )
        assert round(result.final_nav, 2) == final_nav

    def test_instrument_ids_do_not_change_a_rotation(self, tmp_path: Path) -> None:
        """买卖标的的编号对调：逐笔成交与期末净值相同，先后不随编号变化。

        动量模板在首日按编号打破动量并列，所以这里用固定目标，只留执行顺序。
        """
        first, second = _DATES[:2]
        paths = {"sold": _bars([10.0, 8.0]), "bought": _bars([5.0, 5.0])}
        runs = {}
        for label, ids in {"sold_is_low": (1, 2), "sold_is_high": (2, 1)}.items():
            run_dir = tmp_path / label
            run_dir.mkdir()
            sold, bought = ids
            runs[label], _, _ = _run(
                run_dir,
                {sold: paths["sold"], bought: paths["bought"]},
                "0.3.0",
                _DatedTargetPipeline({first: {sold: 1.0}, second: {bought: 1.0}}),
            )

        def fills_by_role(result, ids: tuple[int, int]) -> list[tuple]:
            sold = InstrumentId(ids[0])
            return sorted(
                (
                    _day(fill),
                    "sold" if fill.instrument_id == sold else "bought",
                    fill.direction,
                    fill.filled_quantity,
                )
                for fill in result.fills
            )

        low, high = (
            fills_by_role(runs["sold_is_low"], (1, 2)),
            fills_by_role(runs["sold_is_high"], (2, 1)),
        )
        assert low == high
        # 换仓日的卖出与买入同日成交。
        assert {(day, role) for day, role, _, _ in low if day == second} == {
            (second, "sold"),
            (second, "bought"),
        }
        navs = [round(run.final_nav, 2) for run in runs.values()]
        assert navs[0] == navs[1]


class TestVolumeCappedBuys:
    def test_affordable_cap_below_the_dated_minimum_keeps_filling_at_0_2_0(
        self, tmp_path: Path
    ) -> None:
        """0.2.0 重放：科创板最低申报 200 股、上限只给 50 股，买得起就逐日成交。"""
        # 科创板规则要求日历带回看的前五个交易日。
        prior_sessions = [
            "2025-12-26",
            "2025-12-29",
            "2025-12-30",
            "2025-12-31",
            "2026-01-02",
        ]
        rules = stock_rule_history(
            CashEquityListing(
                InstrumentId(1), "688001", "stock", "SSE", "2019-07-22", None
            ),
            commission_rate=0.0003,
            start=_DATES[0],
            end=_DATES[2],
            trading_days=[*prior_sessions, *_DATES[:3]],
        )[-1]
        result, _, gaps = _run(
            tmp_path,
            {1: _bars([10.0] * 3, volume=[1_000.0] * 3)},
            "0.2.0",
            _DatedTargetPipeline({day: {1: 0.5} for day in _DATES[:3]}),
            fill_model=AShareFillModel(participation_rate=0.05),
            rules_getter=lambda _iid, _day: rules,
        )

        buys = [fill for fill in result.fills if fill.direction == OrderSide.BUY]
        assert [fill.filled_quantity for fill in buys] == [50, 50, 50]
        assert [gap for gap in gaps if gap.reason == "insufficient_cash"] == []
        # 价格不动：净值只少成交付出的手续费，没有被拒单吞掉的仓位。
        assert result.final_nav == pytest.approx(
            INITIAL_CASH - sum(fill.fee for fill in result.fills)
        )


class TestCashShortfall:
    def test_fee_gap_is_resized_to_the_affordable_lots(self, tmp_path: Path) -> None:
        """满仓买入差 300 元手续费：少买一手，当日成交，不再整单拒绝。"""
        result, decisions, _ = _run(
            tmp_path,
            {1: _bars([10.0])},
            "0.3.0",
            _DatedTargetPipeline({_DATES[0]: {1: 1.0}}),
        )

        [(order)] = result.orders
        (fill,) = result.fills
        assert (order.quantity, fill.filled_quantity) == (99_900, 99_900)
        assert [(r.original_quantity, r.final_quantity) for r in decisions] == [
            (100_000, 99_900)
        ]

    def test_buy_is_trimmed_at_fill_when_the_sale_falls_short(
        self, tmp_path: Path
    ) -> None:
        """卖出成交价低于参考价：买单按预估卖出款验资，成交时缩到实际买得起的数量。"""
        first, second = _DATES[:2]
        result, _, gaps = _run(
            tmp_path,
            {1: _bars([10.0, 8.0]), 2: _bars([5.0, 5.0])},
            "0.3.0",
            _DatedTargetPipeline({first: {1: 1.0}, second: {2: 1.0}}),
        )

        (buy,) = [
            order for order in result.orders if order.instrument_id == InstrumentId(2)
        ]
        (buy_fill,) = [
            fill
            for fill in result.fills
            if fill.direction == OrderSide.BUY and _day(fill) == second
        ]
        # 卖出按参考价 10 元计入买入资金，实际只以 8 元成交。
        assert 0 < buy_fill.filled_quantity < buy.quantity
        assert buy_fill.filled_quantity % 100 == 0
        assert [gap.reason for gap in gaps if gap.trade_date == second] == [
            "insufficient_cash"
        ]
        cash_after = _cash_after(result.fills)
        assert 0 <= cash_after < 100 * buy_fill.fill_price

    @pytest.mark.parametrize(
        ("blocked_by", "blocked_reason"),
        [
            ({"suspended": [False, True]}, "suspended"),
            ({"limit_down": [None, 8.0]}, "limit_down_no_sell"),
        ],
    )
    def test_blocked_sale_does_not_fund_a_buy(
        self, tmp_path: Path, blocked_by: dict, blocked_reason: str
    ) -> None:
        """卖单因停牌或跌停被拦：没有卖出款，买单照旧因资金不足被拒。"""
        first, second = _DATES[:2]
        result, decisions, _ = _run(
            tmp_path,
            {1: _bars([10.0, 8.0], **blocked_by), 2: _bars([5.0, 5.0])},
            "0.3.0",
            _DatedTargetPipeline({first: {1: 1.0}, second: {2: 1.0}}),
        )

        second_day = [record for record in decisions if record.trade_date == second]
        assert (second_day[0].direction, second_day[0].reason) == (
            "sell",
            blocked_reason,
        )
        assert all(record.decision == "rejected" for record in second_day)
        assert any(
            str(record.reason or "").startswith("buying_power") for record in second_day
        )
        assert not [_day(fill) for fill in result.fills if _day(fill) == second]

    def test_short_sale_leaves_the_buy_to_the_fill_time_cash_gate(
        self, tmp_path: Path
    ) -> None:
        """卖单受成交量限制只成交一部分：买单在成交时按实际到账的款项缩量。"""
        first, second = _DATES[:2]
        result, _, gaps = _run(
            tmp_path,
            {
                1: _bars([10.0, 8.0], volume=[10_000_000.0, 100_000.0]),
                2: _bars([5.0, 5.0]),
            },
            "0.3.0",
            _DatedTargetPipeline({first: {1: 1.0}, second: {2: 1.0}}),
            fill_model=AShareFillModel(participation_rate=0.05),
        )

        (buy,) = [
            order for order in result.orders if order.instrument_id == InstrumentId(2)
        ]
        (sale,) = [
            fill
            for fill in result.fills
            if _day(fill) == second and fill.direction == OrderSide.SELL
        ]
        (buy_fill,) = [
            fill
            for fill in result.fills
            if _day(fill) == second and fill.direction == OrderSide.BUY
        ]
        # 当日成交量 10 万股、参与率 5%：卖出只成交 5,000 股，
        # 远少于验资时计入的 99,900 股。
        assert sale.filled_quantity == 5_000
        assert 0 < buy_fill.filled_quantity < buy.quantity
        assert buy_fill.filled_quantity % 100 == 0
        assert [
            gap.reason
            for gap in gaps
            if gap.trade_date == second and gap.instrument_id == InstrumentId(2)
        ] == ["insufficient_cash"]
        cash_after = _cash_after(result.fills)
        assert 0 <= cash_after < 100 * buy_fill.fill_price
