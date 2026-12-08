"""端到端事前定量：真实行情流、计划器、盘前校验、经纪与成交一起跑。

同一份提交前已见的参考价，执行日收盘分别取 9.5 与 10.5：提交的股数与事前
资金校验结果一致，成交金额按各自成交价变化。没有交易所参考昨收的行情在
引擎 0.2.0 下跳过该证券并披露；旧版 0.1.0 仍按执行日收盘定量。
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
from ditto_backtest.simulation import BrokerageModel
from ditto_backtest.synchronizer import BacktestSynchronizer
from ditto_execution.orders.book import OrderBook
from ditto_execution.orders.journal import InMemoryOrderEventJournal
from ditto_execution.planner import SimpleExecutionPlanner
from ditto_execution.reality import SimpleFeeModel
from ditto_kernel.clock import SimulatedClock
from ditto_kernel.identity import InstrumentId
from ditto_kernel.order import OrderSide
from ditto_portfolio.accounting import Account, CashBook
from ditto_risk.pre_trade import (
    BuyingPowerCheck,
    CompositePreTradeCheck,
    LotSizeCheck,
)
from ditto_strategy.alpha.context import StrategyContext
from ditto_strategy.alpha.models import TargetPortfolio
from ditto_strategy.alpha.pipeline import StrategyInputBundle

_conftest_path = Path(__file__).parent / "conftest.py"
_spec = importlib.util.spec_from_file_location("_conftest", _conftest_path)
# conftest.py 必然存在，对真实 .py 文件返回的 spec 含 loader；断言收窄而非忽略。
assert _spec is not None
assert _spec.loader is not None
_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_mod)

pytestmark = pytest.mark.pit

INITIAL_CASH = _mod.INITIAL_CASH
build_test_data_feed = _mod.build_test_data_feed
write_parquet_data = _mod.write_parquet_data

_DAY = "2026-01-05"
_EMPTY_PARAMETER_HASH = (
    "4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945"
)


class _FixedTargetPipeline:
    """固定目标权重，把订单定量与信号变化分开。"""

    def __init__(self, weights: dict[int, float]) -> None:
        self._weights = {InstrumentId(k): v for k, v in weights.items()}

    def run(
        self, context: StrategyContext, bundle: StrategyInputBundle
    ) -> TargetPortfolio:
        return TargetPortfolio(
            trade_date=bundle.trade_date,
            strategy_id="fixed-target",
            run_id="run-e2e",
            positions=dict(self._weights),
            cash_target=1.0 - sum(self._weights.values()),
        )


def _bars(close: float, *, reference: float | None) -> pl.DataFrame:
    """一个交易日的行情；reference 为 None 时不带交易所参考昨收列。"""
    columns: dict[str, object] = {
        "trade_date": [_DAY],
        "open": [close],
        "high": [close],
        "low": [close],
        "close": [close],
        "prev_close": [close],
        "volume": [1_000_000.0],
        "amount": [close * 1_000_000.0],
        "is_suspended": [False],
    }
    if reference is not None:
        columns["pre_close"] = [reference]
    return pl.DataFrame(columns)


def _run(
    tmp_path: Path,
    data: dict[int, pl.DataFrame],
    engine_version: str,
    weights: dict[int, float] | None = None,
):
    data_dir = write_parquet_data(tmp_path, data)
    data_feed = build_test_data_feed(data_dir, _DAY, _DAY)
    audit = ExecutionAuditCollector()
    config = EngineConfig(
        start_date=_DAY,
        end_date=_DAY,
        initial_cash=INITIAL_CASH,
        spec_hash="e" * 64,
        base_spec_hash="e" * 64,
        parameter_hash=_EMPTY_PARAMETER_HASH,
        effective_parameters=(),
        research_snapshot_id=None,
        research_snapshot_manifest_hash=None,
        strategy_id="fixed-target",
        strategy_run_id="run-e2e",
        engine_version=engine_version,
    )
    engine = EngineLoop(
        config=config,
        pipeline=_FixedTargetPipeline(weights if weights is not None else {1: 0.1}),
        planner=SimpleExecutionPlanner(),
        brokerage=BacktestBrokerage(
            account=Account(cash=CashBook(INITIAL_CASH, INITIAL_CASH, 0.0)),
            order_book=OrderBook(journal=InMemoryOrderEventJournal()),
            model=BrokerageModel(fee_model=SimpleFeeModel()),
        ),
        pre_trade_check=CompositePreTradeCheck(
            checks=(LotSizeCheck(), BuyingPowerCheck())
        ),
        data_feed=data_feed,
        synchronizer=BacktestSynchronizer(
            data_feed=data_feed,
            clock=SimulatedClock(initial=datetime(2026, 1, 5, tzinfo=UTC)),
            start_date=_DAY,
        ),
        options=EngineOptions(fee_model=SimpleFeeModel(), audit_collector=audit),
    )
    return engine.run(), audit


class TestExAnteSizingEndToEnd:
    @pytest.mark.parametrize("execution_close", [9.5, 10.5])
    def test_same_reference_same_shares_fill_amount_follows_the_close(
        self, tmp_path: Path, execution_close: float
    ) -> None:
        """参考价 10 元：两次都提交并成交 10,000 股；成交价各随 9.5 与 10.5 走。"""
        result, audit = _run(
            tmp_path, {1: _bars(execution_close, reference=10.0)}, "0.2.0"
        )

        assert [(o.direction, o.quantity) for o in result.orders] == [
            (OrderSide.BUY, 10_000)
        ]
        # 成交价跟随各自的执行日收盘（买入另含少量滑点），成交金额因此不同。
        (fill,) = result.fills
        assert fill.filled_quantity == 10_000
        assert execution_close <= fill.fill_price < execution_close * 1.001
        assert [(r.decision, r.reason) for r in audit.get_pre_trade_log()] == [
            ("accepted", None)
        ]

    @pytest.mark.parametrize(
        ("execution_close", "expected"), [(9.5, 10_500), (10.5, 9_500)]
    )
    def test_engine_0_1_0_sizes_at_the_execution_close(
        self, tmp_path: Path, execution_close: float, expected: int
    ) -> None:
        """旧版归档按原口径重放：执行日收盘决定成交股数。"""
        result, _ = _run(tmp_path, {1: _bars(execution_close, reference=10.0)}, "0.1.0")

        assert [(o.direction, o.quantity) for o in result.orders] == [
            (OrderSide.BUY, expected)
        ]

    @pytest.mark.parametrize("execution_close", [9.5, 10.5])
    def test_first_session_without_exchange_reference_is_skipped(
        self, tmp_path: Path, execution_close: float
    ) -> None:
        """行情只有执行日收盘（首行 prev_close 由它补出）：不下单，披露事前价缺失。"""
        result, audit = _run(
            tmp_path, {1: _bars(execution_close, reference=None)}, "0.2.0"
        )

        assert result.orders == ()
        assert result.fills == ()
        assert [
            (r.instrument_id, r.decision, r.reason) for r in audit.get_pre_trade_log()
        ] == [(InstrumentId(1), "rejected", "missing_sizing_reference")]

    def test_same_data_still_trades_under_engine_0_1_0(self, tmp_path: Path) -> None:
        """同一份缺参考价的行情在旧版下照常下单，说明跳过来自 0.2.0 的事前口径。"""
        result, audit = _run(tmp_path, {1: _bars(10.5, reference=None)}, "0.1.0")

        assert [(o.direction, o.quantity) for o in result.orders] == [
            (OrderSide.BUY, 9_500)
        ]
        assert [r.decision for r in audit.get_pre_trade_log()] == ["accepted"]

    def test_missing_reference_only_skips_that_instrument(self, tmp_path: Path) -> None:
        """一只缺参考价被跳过，另一只有参考价的证券照常买入。"""
        data = {1: _bars(10.5, reference=None), 2: _bars(10.5, reference=20.0)}

        result, audit = _run(tmp_path, data, "0.2.0", weights={1: 0.1, 2: 0.1})

        # 标的 2 的参考价是 20 元：目标 10 万元对应 5,000 股。
        assert [(o.instrument_id, o.quantity) for o in result.orders] == [
            (InstrumentId(2), 5_000)
        ]
        assert [
            (r.instrument_id, r.decision, r.reason) for r in audit.get_pre_trade_log()
        ] == [
            (InstrumentId(1), "rejected", "missing_sizing_reference"),
            (InstrumentId(2), "accepted", None),
        ]

    def test_unfunded_part_of_a_buy_is_cancelled_not_borrowed(
        self, tmp_path: Path
    ) -> None:
        """按参考价 10 定 95,000 股、收盘 11：只成交买得起的整手，现金不为负。"""
        result, _ = _run(
            tmp_path, {1: _bars(11.0, reference=10.0)}, "0.2.0", weights={1: 0.95}
        )

        assert [o.quantity for o in result.orders] == [95_000]
        (fill,) = result.fills
        cash_after = INITIAL_CASH - fill.filled_quantity * fill.fill_price - fill.fee
        assert 0 < fill.filled_quantity < 95_000
        assert fill.filled_quantity % 100 == 0
        assert fill.leaves_quantity == 95_000 - fill.filled_quantity
        # 不透支，且成交后不够再买一手。
        assert 0 <= cash_after < 100 * fill.fill_price
