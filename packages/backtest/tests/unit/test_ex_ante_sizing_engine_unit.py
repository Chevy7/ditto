"""引擎级事前定量：0.2.0 按提交前可见的参考价定量，缺价则跳过并披露。

真实计划器、真实盘前校验和真实步骤装配一起跑一个交易日；行情、策略与经纪
用替身，便于逐项改变执行日收盘与参考价。
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from datetime import datetime
from types import MappingProxyType
from typing import NamedTuple
from unittest.mock import Mock

import pytest
from ditto_backtest.audit import ExecutionAuditCollector
from ditto_backtest.config import EngineConfig, sizing_price_field_for
from ditto_backtest.data_feed import Slice
from ditto_backtest.engine import EngineLoop, EngineOptions
from ditto_execution.planner import SimpleExecutionPlanner
from ditto_kernel.clock import SimulatedClock
from ditto_kernel.identity import InstrumentId
from ditto_kernel.order import OrderSide
from ditto_kernel.synchronizer import Synchronizer, TimeSlice
from ditto_kernel.time_context import TimeContext
from ditto_kernel.trading import MarketSnapshot, SizingReference
from ditto_portfolio.accounting import AccountView, CashBook, Position
from ditto_risk.pre_trade import (
    BuyingPowerCheck,
    CompositePreTradeCheck,
    LotSizeCheck,
)
from ditto_strategy.alpha.models import TargetPortfolio

_DAY = "2026-03-02"
_IID = InstrumentId(1)
_EMPTY_PARAMETER_HASH = (
    "4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945"
)

pytestmark = pytest.mark.pit


class _Outcome(NamedTuple):
    orders: list[tuple[OrderSide, int]]
    decisions: list[tuple[str, str, str | None]]


def _bar(execution_close: float, reference: SizingReference | None) -> MarketSnapshot:
    return MarketSnapshot(
        trade_date=_DAY,
        instrument_id=_IID,
        open=execution_close,
        high=execution_close,
        low=execution_close,
        close=execution_close,
        prev_close=execution_close,
        volume=1_000_000.0,
        amount=execution_close * 1_000_000.0,
        sizing_reference=reference,
    )


def _all_cash_view(available: float) -> AccountView:
    return AccountView(
        positions=MappingProxyType({}),
        cash=CashBook(available=available, settled=available, frozen=0.0),
        total_value=available,
        nav=1_000_000.0,
        exposure=0.0,
    )


def _holding_view() -> AccountView:
    """已持有 300 股、可用 300 股，净值 733,000 元。"""
    position = Position(
        instrument_id=_IID,
        quantity=300,
        available_quantity=300,
        average_cost=100.0,
        market_value=33_000.0,
        unrealized_pnl=3_000.0,
        realized_pnl=0.0,
        total_fees=0.0,
    )
    return AccountView(
        positions=MappingProxyType({_IID: position}),
        cash=CashBook(available=700_000.0, settled=700_000.0, frozen=0.0),
        total_value=733_000.0,
        nav=733_000.0,
        exposure=33_000.0,
    )


def _run(
    execution_close: float,
    *,
    engine_version: str,
    reference: SizingReference | None,
    weight: float,
    account_view: AccountView,
) -> _Outcome:
    config = EngineConfig(
        start_date=_DAY,
        end_date=_DAY,
        initial_cash=1_000_000.0,
        spec_hash="d" * 64,
        base_spec_hash="d" * 64,
        parameter_hash=_EMPTY_PARAMETER_HASH,
        effective_parameters=(),
        research_snapshot_id=None,
        research_snapshot_manifest_hash=None,
        engine_version=engine_version,
    )
    clock = SimulatedClock(initial=datetime(2026, 3, 2, 15, 0))
    synchronizer = Mock(spec=Synchronizer)
    synchronizer.clock.return_value = clock

    def _stream() -> Iterator[TimeSlice]:
        # 真实 Synchronizer 把当日行情放进 TimeSlice；这里直接给带行情的切片。
        yield TimeSlice(
            time_context=TimeContext(
                decision_time=datetime(2026, 3, 2, 15, 0),
                knowledge_date=datetime(2026, 3, 1).date(),
                trade_date=_DAY,
            ),
            bars={_IID: _bar(execution_close, reference)},
        )

    synchronizer.stream.side_effect = _stream
    data_feed = Mock()
    data_feed.trading_days.return_value = [_DAY]
    data_feed.get_slice.return_value = Slice(
        trade_date=_DAY,
        step_time=datetime(2026, 3, 2, 15, 0),
        bars={_IID: _bar(execution_close, reference)},
    )
    pipeline = Mock()
    pipeline.run.return_value = TargetPortfolio(
        trade_date=_DAY,
        strategy_id="default",
        run_id="run-001",
        positions={_IID: weight},
        cash_target=1.0 - weight,
    )
    brokerage = Mock()
    brokerage.get_account.return_value = account_view
    brokerage.process_pending.return_value = ()
    order_book = Mock()
    order_book.get_pending.return_value = ()
    brokerage.get_order_book.return_value = order_book
    audit = ExecutionAuditCollector()
    loop = EngineLoop(
        config=config,
        pipeline=pipeline,
        # 引擎按版本给计划器和盘前校验选定量价，装配点不必各自接线。
        planner=SimpleExecutionPlanner(),
        brokerage=brokerage,
        pre_trade_check=CompositePreTradeCheck(
            checks=(LotSizeCheck(), BuyingPowerCheck())
        ),
        data_feed=data_feed,
        synchronizer=synchronizer,
        options=EngineOptions(audit_collector=audit),
    )

    loop.run()

    return _Outcome(
        orders=[
            (call.args[0].direction, call.args[0].quantity)
            for call in brokerage.place_order.call_args_list
        ],
        decisions=[
            (record.direction, record.decision, record.reason)
            for record in audit.get_pre_trade_log()
        ],
    )


class TestExAnteSizingEngine:
    _REFERENCE = SizingReference(price=10.0, known_on=_DAY)

    @pytest.mark.parametrize("execution_close", [9.5, 10.5])
    def test_same_reference_submits_the_same_buy(self, execution_close: float) -> None:
        """参考价 10 元、目标 10% → 10,000 股；可用现金恰好够，两次都通过资金校验。"""
        outcome = _run(
            execution_close,
            engine_version="0.2.0",
            reference=self._REFERENCE,
            weight=0.1,
            account_view=_all_cash_view(100_000.0),
        )

        assert outcome.orders == [(OrderSide.BUY, 10_000)]
        assert outcome.decisions == [("buy", "accepted", None)]

    @pytest.mark.parametrize("execution_close", [9.5, 10.5])
    def test_same_reference_submits_the_same_valuation_dependent_sell(
        self, execution_close: float
    ) -> None:
        """持有 300 股、目标约 0.1%：按参考价 10 元卖到 73 股，即卖出 227 股。"""
        outcome = _run(
            execution_close,
            engine_version="0.2.0",
            reference=self._REFERENCE,
            weight=733.0 / 733_000.0,
            account_view=_holding_view(),
        )

        assert outcome.orders == [(OrderSide.SELL, 200), (OrderSide.SELL, 27)]
        assert outcome.decisions == [
            ("sell", "accepted", None),
            ("sell", "accepted", None),
        ]

    @pytest.mark.parametrize(
        ("execution_close", "expected"), [(9.5, 10_500), (10.5, 9_500)]
    )
    def test_engine_0_1_0_still_sizes_at_the_execution_close(
        self, execution_close: float, expected: int
    ) -> None:
        """旧版归档按原口径重放：执行日收盘决定下单股数。"""
        outcome = _run(
            execution_close,
            engine_version="0.1.0",
            reference=self._REFERENCE,
            weight=0.1,
            account_view=_all_cash_view(100_000.0),
        )

        assert outcome.orders == [(OrderSide.BUY, expected)]
        assert outcome.decisions == [("buy", "accepted", None)]

    @pytest.mark.parametrize("execution_close", [9.5, 10.5])
    def test_missing_reference_skips_the_order_and_records_why(
        self, execution_close: float
    ) -> None:
        """没有事前参考价：不下单，盘前决策写明证券与原因。"""
        outcome = _run(
            execution_close,
            engine_version="0.2.0",
            reference=None,
            weight=0.1,
            account_view=_all_cash_view(100_000.0),
        )

        assert outcome.orders == []
        assert outcome.decisions == [("buy", "rejected", "missing_sizing_reference")]

    def test_reference_visible_only_after_submission_is_skipped(self) -> None:
        """参考价要到下一交易日才可用：同样跳过。"""
        outcome = _run(
            10.5,
            engine_version="0.2.0",
            reference=replace(self._REFERENCE, known_on="2026-03-03"),
            weight=0.1,
            account_view=_all_cash_view(100_000.0),
        )

        assert outcome.orders == []
        assert outcome.decisions == [("buy", "rejected", "missing_sizing_reference")]

    def test_new_runs_use_the_reference_engine_by_default(self) -> None:
        """不指定引擎版本的新运行等同 0.2.0。"""
        config = EngineConfig(
            start_date=_DAY,
            end_date=_DAY,
            initial_cash=1_000_000.0,
            spec_hash="d" * 64,
            base_spec_hash="d" * 64,
            parameter_hash=_EMPTY_PARAMETER_HASH,
            effective_parameters=(),
            research_snapshot_id=None,
            research_snapshot_manifest_hash=None,
        )

        assert sizing_price_field_for(config.engine_version) == "sizing_reference"
