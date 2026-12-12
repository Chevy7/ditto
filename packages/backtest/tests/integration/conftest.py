"""Shared fixtures for backtest integration tests.

纯辅助类、常量与数据构建函数位于同目录 ``_helpers.py``；本文件仅保留
pytest fixtures，并将 ``ditto_*`` 导入延迟到 fixture 执行时，避免收集期扇出。
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

_INITIAL_CASH = 1_000_000.0
_EMPTY_PARAMETER_HASH = (
    "4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945"
)


# ---------------------------------------------------------------------------
# Fixtures: 3-day backtest
# ---------------------------------------------------------------------------


@pytest.fixture
def three_day_data() -> dict[int, Any]:
    """3 日市场数据。"""
    from packages.backtest.tests.integration._helpers import generate_3day_data

    return generate_3day_data()


@pytest.fixture
def three_day_parquet_dir(
    tmp_path: Path,
    three_day_data: dict[int, Any],
) -> Path:
    """3 日 parquet 数据目录。"""
    from packages.backtest.tests.integration._helpers import write_parquet_data

    return write_parquet_data(tmp_path, three_day_data)


@pytest.fixture
def three_day_data_feed(three_day_parquet_dir: Path) -> Any:
    """3 日回测数据源。"""
    from packages.backtest.tests.integration._helpers import build_test_data_feed

    return build_test_data_feed(three_day_parquet_dir, "2026-01-05", "2026-01-07")


@pytest.fixture
def three_day_engine_config() -> Any:
    """3 日回测引擎配置。"""
    from ditto_backtest.engine import EngineConfig, EngineMode

    return EngineConfig(
        start_date="2026-01-05",
        end_date="2026-01-07",
        initial_cash=_INITIAL_CASH,
        spec_hash="e" * 64,
        base_spec_hash="e" * 64,
        parameter_hash=_EMPTY_PARAMETER_HASH,
        effective_parameters=(),
        research_snapshot_id=None,
        research_snapshot_manifest_hash=None,
        mode=EngineMode.BACKTEST,
        strategy_id="test-etf-rotation",
        strategy_run_id="run-3day",
    )


@pytest.fixture
def etf_rotation_pipeline() -> Any:
    """etf_rotation 策略 Pipeline — top_k=3, equal_weight。"""
    from ditto_strategy.alpha.pipeline import StrategyPipeline
    from ditto_strategy.alpha.templates.etf_rotation import (
        ETFRotationConfig,
        build_etf_rotation_pipeline,
    )

    config = ETFRotationConfig(top_k=3, cash_target=0.0)
    return StrategyPipeline(build_etf_rotation_pipeline(config))


@pytest.fixture
def etf_trend_swing_pipeline() -> Any:
    """etf_trend_swing 策略 Pipeline — top_k=3, equal_weight, trailing_stop=8%。"""
    from ditto_strategy.alpha.pipeline import StrategyPipeline
    from ditto_strategy.alpha.templates.etf_trend_swing import (
        ETFTrendSwingConfig,
        build_etf_trend_swing_pipeline,
    )

    config = ETFTrendSwingConfig(
        max_positions=3,
        cash_target=0.0,
        trailing_stop_pct=0.08,
        signal_column="signal_value",
    )
    return StrategyPipeline(build_etf_trend_swing_pipeline(config))


@pytest.fixture
def fee_model() -> Any:
    """统一手续费模型。"""
    from ditto_execution.reality import SimpleFeeModel

    return SimpleFeeModel()


@pytest.fixture
def backtest_account() -> Any:
    """初始资金 100 万的可变账户。"""
    from ditto_portfolio.accounting import Account, CashBook

    return Account(
        cash=CashBook(
            available=_INITIAL_CASH,
            settled=_INITIAL_CASH,
            frozen=0.0,
        ),
    )


@pytest.fixture
def pre_trade_check() -> Any:
    """组合 PreTrade 校验。"""
    from ditto_risk.pre_trade import (
        BuyingPowerCheck,
        CompositePreTradeCheck,
        LotSizeCheck,
    )

    return CompositePreTradeCheck(
        checks=(LotSizeCheck(), BuyingPowerCheck()),
    )


def _assemble_loop(
    *,
    config: Any,
    pipeline: Any,
    data_feed: Any,
    pre_trade_check: Any,
    fee_model: Any,
    account: Any | None = None,
    brokerage_model: Any | None = None,
) -> Any:
    from ditto_backtest.brokerage import BacktestBrokerage
    from ditto_backtest.engine import EngineLoop, EngineOptions
    from ditto_backtest.simulation import BrokerageModel
    from ditto_backtest.synchronizer import BacktestSynchronizer
    from ditto_execution.orders.book import OrderBook
    from ditto_execution.orders.journal import InMemoryOrderEventJournal
    from ditto_execution.planner import SimpleExecutionPlanner
    from ditto_kernel.clock import SimulatedClock
    from ditto_portfolio.accounting import Account, CashBook

    resolved_account = account or Account(
        cash=CashBook(
            available=_INITIAL_CASH,
            settled=_INITIAL_CASH,
            frozen=0.0,
        ),
    )
    resolved_model = brokerage_model or BrokerageModel(fee_model=fee_model)
    order_book = OrderBook(journal=InMemoryOrderEventJournal())
    brokerage = BacktestBrokerage(
        account=resolved_account,
        order_book=order_book,
        model=resolved_model,
    )
    planner = SimpleExecutionPlanner()
    clock = SimulatedClock(initial=datetime(2026, 1, 5, tzinfo=UTC))
    synchronizer = BacktestSynchronizer(
        data_feed=data_feed,
        clock=clock,
        start_date=config.start_date,
    )
    return EngineLoop(
        config=config,
        pipeline=pipeline,
        planner=planner,
        brokerage=brokerage,
        pre_trade_check=pre_trade_check,
        data_feed=data_feed,
        synchronizer=synchronizer,
        options=EngineOptions(fee_model=fee_model),
    )


@pytest.fixture
def assembled_engine_loop(
    three_day_engine_config: Any,
    etf_rotation_pipeline: Any,
    backtest_account: Any,
    pre_trade_check: Any,
    three_day_data_feed: Any,
    fee_model: Any,
) -> Any:
    """完整组装的 3 日回测引擎 — 所有组件均为真实实现。"""
    return _assemble_loop(
        config=three_day_engine_config,
        pipeline=etf_rotation_pipeline,
        data_feed=three_day_data_feed,
        pre_trade_check=pre_trade_check,
        fee_model=fee_model,
        account=backtest_account,
    )


# ---------------------------------------------------------------------------
# Fixtures: 5-day backtest
# ---------------------------------------------------------------------------


@pytest.fixture
def five_day_data() -> dict[int, Any]:
    """5 日市场数据。"""
    from packages.backtest.tests.integration._helpers import generate_5day_data

    return generate_5day_data()


@pytest.fixture
def five_day_parquet_dir(
    tmp_path: Path,
    five_day_data: dict[int, Any],
) -> Path:
    """5 日 parquet 数据目录。"""
    from packages.backtest.tests.integration._helpers import write_parquet_data

    return write_parquet_data(tmp_path, five_day_data)


@pytest.fixture
def five_day_data_feed(five_day_parquet_dir: Path) -> Any:
    """5 日回测数据源。"""
    from packages.backtest.tests.integration._helpers import build_test_data_feed

    return build_test_data_feed(five_day_parquet_dir, "2026-01-05", "2026-01-09")


@pytest.fixture
def five_day_engine_config() -> Any:
    """5 日回测引擎配置。"""
    from ditto_backtest.engine import EngineConfig, EngineMode

    return EngineConfig(
        start_date="2026-01-05",
        end_date="2026-01-09",
        initial_cash=_INITIAL_CASH,
        spec_hash="e" * 64,
        base_spec_hash="e" * 64,
        parameter_hash=_EMPTY_PARAMETER_HASH,
        effective_parameters=(),
        research_snapshot_id=None,
        research_snapshot_manifest_hash=None,
        mode=EngineMode.BACKTEST,
        strategy_id="test-etf-rotation",
        strategy_run_id="run-5day",
    )


@pytest.fixture
def five_day_engine_loop(
    five_day_engine_config: Any,
    etf_rotation_pipeline: Any,
    five_day_data_feed: Any,
    pre_trade_check: Any,
    fee_model: Any,
) -> Any:
    """完整组装的 5 日回测引擎。"""
    return _assemble_loop(
        config=five_day_engine_config,
        pipeline=etf_rotation_pipeline,
        data_feed=five_day_data_feed,
        pre_trade_check=pre_trade_check,
        fee_model=fee_model,
    )


# ---------------------------------------------------------------------------
# Fixtures: A-Share reality model scenarios (Phase 3)
# ---------------------------------------------------------------------------


@pytest.fixture
def ashare_brokerage_model() -> Any:
    """A 股完整 BrokerageModel — AShareFillModel + AShareSettlementModel。"""
    from ditto_backtest.simulation import (
        AShareFillModel,
        AShareSettlementModel,
        BrokerageModel,
        FixedBpsSlippage,
    )
    from ditto_execution.reality import AShareFeeModel

    return BrokerageModel(
        fill_model=AShareFillModel(),
        slippage_model=FixedBpsSlippage(),
        fee_model=AShareFeeModel(),
        settlement_model=AShareSettlementModel(),
    )


@pytest.fixture
def ashare_fee_model() -> Any:
    """A 股费用模型。"""
    from ditto_execution.reality import AShareFeeModel

    return AShareFeeModel()


@pytest.fixture
def limit_up_data() -> dict[int, Any]:
    """涨停场景市场数据。"""
    from packages.backtest.tests.integration._helpers import generate_limit_up_data

    return generate_limit_up_data()


@pytest.fixture
def limit_up_parquet_dir(
    tmp_path: Path,
    limit_up_data: dict[int, Any],
) -> Path:
    """涨停场景 parquet 数据目录。"""
    from packages.backtest.tests.integration._helpers import write_parquet_data

    return write_parquet_data(tmp_path, limit_up_data)


@pytest.fixture
def limit_up_data_feed(limit_up_parquet_dir: Path) -> Any:
    """涨停场景回测数据源。"""
    from packages.backtest.tests.integration._helpers import build_test_data_feed

    return build_test_data_feed(limit_up_parquet_dir, "2026-01-05", "2026-01-07")


@pytest.fixture
def limit_up_engine_loop(
    three_day_engine_config: Any,
    etf_rotation_pipeline: Any,
    limit_up_data_feed: Any,
    pre_trade_check: Any,
    ashare_brokerage_model: Any,
    ashare_fee_model: Any,
) -> Any:
    """涨停场景回测引擎 — 使用 AShareFillModel。"""
    return _assemble_loop(
        config=three_day_engine_config,
        pipeline=etf_rotation_pipeline,
        data_feed=limit_up_data_feed,
        pre_trade_check=pre_trade_check,
        fee_model=ashare_fee_model,
        brokerage_model=ashare_brokerage_model,
    )


@pytest.fixture
def limit_down_data() -> dict[int, Any]:
    """跌停场景市场数据。"""
    from packages.backtest.tests.integration._helpers import generate_limit_down_data

    return generate_limit_down_data()


@pytest.fixture
def limit_down_parquet_dir(
    tmp_path: Path,
    limit_down_data: dict[int, Any],
) -> Path:
    """跌停场景 parquet 数据目录。"""
    from packages.backtest.tests.integration._helpers import write_parquet_data

    return write_parquet_data(tmp_path, limit_down_data)


@pytest.fixture
def limit_down_data_feed(limit_down_parquet_dir: Path) -> Any:
    """跌停场景回测数据源。"""
    from packages.backtest.tests.integration._helpers import build_test_data_feed

    return build_test_data_feed(limit_down_parquet_dir, "2026-01-05", "2026-01-07")


@pytest.fixture
def limit_down_engine_loop(
    three_day_engine_config: Any,
    etf_rotation_pipeline: Any,
    limit_down_data_feed: Any,
    pre_trade_check: Any,
    ashare_brokerage_model: Any,
    ashare_fee_model: Any,
) -> Any:
    """跌停场景回测引擎 — 使用 AShareFillModel。"""
    return _assemble_loop(
        config=three_day_engine_config,
        pipeline=etf_rotation_pipeline,
        data_feed=limit_down_data_feed,
        pre_trade_check=pre_trade_check,
        fee_model=ashare_fee_model,
        brokerage_model=ashare_brokerage_model,
    )


@pytest.fixture
def st_data() -> dict[int, Any]:
    """ST 场景市场数据 — 5% 涨跌停。"""
    from packages.backtest.tests.integration._helpers import generate_st_data

    return generate_st_data()


@pytest.fixture
def st_parquet_dir(
    tmp_path: Path,
    st_data: dict[int, Any],
) -> Path:
    """ST 场景 parquet 数据目录。"""
    from packages.backtest.tests.integration._helpers import write_parquet_data

    return write_parquet_data(tmp_path, st_data)


@pytest.fixture
def st_data_feed(st_parquet_dir: Path) -> Any:
    """ST 场景回测数据源。"""
    from packages.backtest.tests.integration._helpers import build_test_data_feed

    return build_test_data_feed(st_parquet_dir, "2026-01-05", "2026-01-07")


@pytest.fixture
def st_engine_loop(
    three_day_engine_config: Any,
    etf_rotation_pipeline: Any,
    st_data_feed: Any,
    pre_trade_check: Any,
    ashare_brokerage_model: Any,
    ashare_fee_model: Any,
) -> Any:
    """ST 场景回测引擎 — 标的 1 为 ST 标的（5% 涨跌停）。"""
    return _assemble_loop(
        config=three_day_engine_config,
        pipeline=etf_rotation_pipeline,
        data_feed=st_data_feed,
        pre_trade_check=pre_trade_check,
        fee_model=ashare_fee_model,
        brokerage_model=ashare_brokerage_model,
    )
