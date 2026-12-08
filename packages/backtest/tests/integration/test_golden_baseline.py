"""Golden test baseline — 回测关键指标回归基线 (inline-snapshot).

使用确定性回测数据验证引擎输出的一致性，作为后续 Phase 迁移的回归安全网。
任何破坏回测结果一致性的代码变更都会导致断言失败。

快照值通过 inline-snapshot 自动管理，更新方式（须关掉 xdist 才会生效）:
  .venv/bin/pytest packages/backtest/tests/integration/ \\
    test_golden_baseline.py --inline-snapshot=fix -n 0 -v

基线值通过 3 日 / 5 日固定 parquet 数据 + etf_rotation 策略建立。引擎 0.1.0
按执行日收盘定量，0.2.0 起按提交前可见的参考价定量，0.3.0 起同批次卖出款项可用于
买单，三版各有一组金样：旧版对照保证归档运行按原口径重放，新版锁定各版口径下的读数。
"""

from __future__ import annotations

import importlib.util
from datetime import UTC, datetime
from pathlib import Path

import pytest
from ditto_backtest.audit import ExecutionAuditCollector
from ditto_backtest.brokerage import BacktestBrokerage
from ditto_backtest.engine import (
    EngineConfig,
    EngineLoop,
    EngineMode,
    EngineOptions,
)
from ditto_backtest.simulation import BrokerageModel
from ditto_backtest.statistics import build_report
from ditto_backtest.synchronizer import BacktestSynchronizer
from ditto_execution.orders.book import OrderBook
from ditto_execution.orders.journal import InMemoryOrderEventJournal
from ditto_execution.planner import SimpleExecutionPlanner
from ditto_kernel.clock import SimulatedClock
from ditto_portfolio.accounting import Account, CashBook
from inline_snapshot import snapshot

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


def _build_engine_with_audit(
    data_dir,
    pipeline,
    pre_trade_check,
    fee_model,
    start_date: str,
    end_date: str,
    engine_version: str,
) -> tuple[EngineLoop, ExecutionAuditCollector]:
    """组装带审计收集器的回测引擎。"""
    audit = ExecutionAuditCollector()
    data_feed = build_test_data_feed(data_dir, start_date, end_date)
    account = Account(
        cash=CashBook(
            available=INITIAL_CASH,
            settled=INITIAL_CASH,
            frozen=0.0,
        ),
    )
    config = EngineConfig(
        start_date=start_date,
        end_date=end_date,
        initial_cash=INITIAL_CASH,
        spec_hash="e" * 64,
        base_spec_hash="e" * 64,
        parameter_hash="4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945",
        effective_parameters=(),
        research_snapshot_id=None,
        research_snapshot_manifest_hash=None,
        mode=EngineMode.BACKTEST,
        strategy_id="golden-baseline",
        strategy_run_id="golden-baseline",
        engine_version=engine_version,
    )
    clock = SimulatedClock(
        initial=datetime(
            int(start_date[:4]),
            int(start_date[5:7]),
            int(start_date[8:10]),
            tzinfo=UTC,
        ),
    )
    synchronizer = BacktestSynchronizer(
        data_feed=data_feed,
        clock=clock,
        start_date=start_date,
    )
    engine = EngineLoop(
        config=config,
        pipeline=pipeline,
        # 定量价由引擎按版本选，装配点不另行接线。
        planner=SimpleExecutionPlanner(),
        brokerage=BacktestBrokerage(
            account=account,
            order_book=OrderBook(journal=InMemoryOrderEventJournal()),
            model=BrokerageModel(fee_model=fee_model),
        ),
        pre_trade_check=pre_trade_check,
        data_feed=data_feed,
        synchronizer=synchronizer,
        options=EngineOptions(
            fee_model=fee_model,
            audit_collector=audit,
        ),
    )
    return engine, audit


def _baseline_metrics(
    data_dir,
    pipeline,
    pre_trade_check,
    fee_model,
    start_date: str,
    end_date: str,
    engine_version: str,
) -> dict[str, float | tuple[tuple[str, float], ...]]:
    """跑一遍金样场景，返回要锁定的关键指标。"""
    engine, audit = _build_engine_with_audit(
        data_dir,
        pipeline,
        pre_trade_check,
        fee_model,
        start_date,
        end_date,
        engine_version,
    )

    result = engine.run()
    report = build_report(audit, run_id=result.run_id)

    return {
        "final_nav": result.final_nav,
        # 逐日净值一并锁定：归档运行重放后须与原净值逐日一致。
        "nav_series": report.nav_series,
        "total_trades": result.total_trades,
        "annualized_return": report.alpha_stats.annualized_return,
        "max_drawdown": report.alpha_stats.max_drawdown,
        "sharpe_ratio": report.alpha_stats.sharpe_ratio,
        "closed_trades": report.aggregated_trade_stats.total_trades,
        "win_rate": report.aggregated_trade_stats.win_rate,
    }


@pytest.mark.snapshot
class TestGoldenBaselineEngine010:
    """引擎 0.1.0 的金样：订单按执行日收盘定量。

    归档运行按此口径重放，这组数值同时证明新增交易所参考昨收列不改变旧版读数。
    """

    def test_3day_etf_rotation_baseline(
        self,
        tmp_path,
        three_day_data,
        etf_rotation_pipeline,
        pre_trade_check,
        fee_model,
    ) -> None:
        """3 日 ETF 轮动回测 — 验证关键指标与快照一致。"""
        data_dir = write_parquet_data(tmp_path, three_day_data)

        assert _baseline_metrics(
            data_dir,
            etf_rotation_pipeline,
            pre_trade_check,
            fee_model,
            start_date="2026-01-05",
            end_date="2026-01-07",
            engine_version="0.1.0",
        ) == {
            "final_nav": snapshot(998115.2921199998),
            "nav_series": snapshot(
                (
                    ("2026-01-05", 999500.9401199998),
                    ("2026-01-06", 1009478.3921199997),
                    ("2026-01-07", 998115.2921199998),
                )
            ),
            "total_trades": snapshot(9),
            "annualized_return": snapshot(-16.037508558250934),
            "max_drawdown": snapshot(-1.1256407357205929),
            "sharpe_ratio": snapshot(-0.6726990448347621),
            "closed_trades": snapshot(4),
            "win_rate": snapshot(100.0),
        }

    def test_5day_etf_rotation_baseline(
        self,
        tmp_path,
        five_day_data,
        etf_rotation_pipeline,
        pre_trade_check,
        fee_model,
    ) -> None:
        """5 日 ETF 轮动回测 — 验证关键指标与快照一致。"""
        data_dir = write_parquet_data(tmp_path, five_day_data)

        assert _baseline_metrics(
            data_dir,
            etf_rotation_pipeline,
            pre_trade_check,
            fee_model,
            start_date="2026-01-05",
            end_date="2026-01-09",
            engine_version="0.1.0",
        ) == {
            "final_nav": snapshot(1040603.6391199998),
            "nav_series": snapshot(
                (
                    ("2026-01-05", 999500.9401199998),
                    ("2026-01-06", 1009478.3921199997),
                    ("2026-01-07", 998115.2921199998),
                    ("2026-01-08", 1031010.5391199999),
                    ("2026-01-09", 1040603.6391199998),
                )
            ),
            "total_trades": snapshot(18),
            "annualized_return": snapshot(1166.5851854730113),
            "max_drawdown": snapshot(-1.1256407357205929),
            "sharpe_ratio": snapshot(40.6780293064285),
            "closed_trades": snapshot(10),
            "win_rate": snapshot(100.0),
        }

    def test_3day_etf_trend_swing_baseline(
        self,
        tmp_path,
        three_day_data,
        etf_trend_swing_pipeline,
        pre_trade_check,
        fee_model,
    ) -> None:
        """3 日 ETF 趋势追踪回测 — 验证关键指标与快照一致。"""
        data_dir = write_parquet_data(tmp_path, three_day_data)

        assert _baseline_metrics(
            data_dir,
            etf_trend_swing_pipeline,
            pre_trade_check,
            fee_model,
            start_date="2026-01-05",
            end_date="2026-01-07",
            engine_version="0.1.0",
        ) == {
            "final_nav": snapshot(992353.9949999998),
            "nav_series": snapshot(
                (
                    ("2026-01-05", 999500.9401199998),
                    ("2026-01-06", 1009335.9560399998),
                    ("2026-01-07", 992353.9949999998),
                )
            ),
            "total_trades": snapshot(6),
            "annualized_return": snapshot(-59.51348939962793),
            "max_drawdown": snapshot(-1.6824884656469217),
            "sharpe_ratio": snapshot(-1.9883444783030038),
            "closed_trades": snapshot(3),
            "win_rate": snapshot(33.33333333333333),
        }


@pytest.mark.snapshot
class TestGoldenBaselineEngine020:
    """引擎 0.2.0 的金样：订单按提交前可见的参考价定量。"""

    def test_3day_etf_rotation_baseline(
        self,
        tmp_path,
        three_day_data,
        etf_rotation_pipeline,
        pre_trade_check,
        fee_model,
    ) -> None:
        """3 日 ETF 轮动回测 — 事前定量下的关键指标。"""
        data_dir = write_parquet_data(tmp_path, three_day_data)

        assert _baseline_metrics(
            data_dir,
            etf_rotation_pipeline,
            pre_trade_check,
            fee_model,
            start_date="2026-01-05",
            end_date="2026-01-07",
            engine_version="0.2.0",
        ) == {
            "final_nav": snapshot(997809.7001199998),
            "nav_series": snapshot(
                (
                    ("2026-01-05", 999500.9401199998),
                    ("2026-01-06", 1009500.9401199998),
                    ("2026-01-07", 997809.7001199998),
                )
            ),
            "total_trades": snapshot(7),
            "annualized_return": snapshot(-19.215350751350456),
            "max_drawdown": snapshot(-1.1581207639697937),
            "sharpe_ratio": snapshot(-0.7930249158927534),
            "closed_trades": snapshot(4),
            "win_rate": snapshot(50.0),
        }

    def test_5day_etf_rotation_baseline(
        self,
        tmp_path,
        five_day_data,
        etf_rotation_pipeline,
        pre_trade_check,
        fee_model,
    ) -> None:
        """5 日 ETF 轮动回测 — 事前定量下的关键指标。"""
        data_dir = write_parquet_data(tmp_path, five_day_data)

        assert _baseline_metrics(
            data_dir,
            etf_rotation_pipeline,
            pre_trade_check,
            fee_model,
            start_date="2026-01-05",
            end_date="2026-01-09",
            engine_version="0.2.0",
        ) == {
            "final_nav": snapshot(1040694.5701199999),
            "nav_series": snapshot(
                (
                    ("2026-01-05", 999500.9401199998),
                    ("2026-01-06", 1009500.9401199998),
                    ("2026-01-07", 997809.7001199998),
                    ("2026-01-08", 1030831.3701199999),
                    ("2026-01-09", 1040694.5701199999),
                )
            ),
            "total_trades": snapshot(11),
            "annualized_return": snapshot(1173.576816884818),
            "max_drawdown": snapshot(-1.1581207639697937),
            "sharpe_ratio": snapshot(40.51291151986429),
            "closed_trades": snapshot(6),
            "win_rate": snapshot(66.66666666666666),
        }

    def test_3day_etf_trend_swing_baseline(
        self,
        tmp_path,
        three_day_data,
        etf_trend_swing_pipeline,
        pre_trade_check,
        fee_model,
    ) -> None:
        """3 日 ETF 趋势追踪回测 — 事前定量下的关键指标。"""
        data_dir = write_parquet_data(tmp_path, three_day_data)

        assert _baseline_metrics(
            data_dir,
            etf_trend_swing_pipeline,
            pre_trade_check,
            fee_model,
            start_date="2026-01-05",
            end_date="2026-01-07",
            engine_version="0.2.0",
        ) == {
            "final_nav": snapshot(992353.9949999998),
            "nav_series": snapshot(
                (
                    ("2026-01-05", 999500.9401199998),
                    ("2026-01-06", 1009335.9560399998),
                    ("2026-01-07", 992353.9949999998),
                )
            ),
            "total_trades": snapshot(6),
            "annualized_return": snapshot(-59.51348939962793),
            "max_drawdown": snapshot(-1.6824884656469217),
            "sharpe_ratio": snapshot(-1.9883444783030038),
            "closed_trades": snapshot(3),
            "win_rate": snapshot(33.33333333333333),
        }


@pytest.mark.snapshot
class TestGoldenBaselineEngine030:
    """引擎 0.3.0 的金样：同批次卖出款项可用于买单，新运行默认走这版。"""

    def test_3day_etf_rotation_baseline(
        self,
        tmp_path,
        three_day_data,
        etf_rotation_pipeline,
        pre_trade_check,
        fee_model,
    ) -> None:
        """3 日 ETF 轮动回测 — 换仓日用当日卖出款买入后的关键指标。"""
        data_dir = write_parquet_data(tmp_path, three_day_data)

        assert _baseline_metrics(
            data_dir,
            etf_rotation_pipeline,
            pre_trade_check,
            fee_model,
            start_date="2026-01-05",
            end_date="2026-01-07",
            engine_version="0.3.0",
        ) == {
            "final_nav": snapshot(997803.5001199999),
            "nav_series": snapshot(
                (
                    ("2026-01-05", 999500.9401199998),
                    ("2026-01-06", 1009500.9401199998),
                    ("2026-01-07", 997803.5001199999),
                )
            ),
            "total_trades": snapshot(8),
            "annualized_return": snapshot(-19.278573694435476),
            "max_drawdown": snapshot(-1.1587349288262638),
            "sharpe_ratio": snapshot(-0.7954078437404197),
            "closed_trades": snapshot(4),
            "win_rate": snapshot(50.0),
        }

    def test_5day_etf_rotation_baseline(
        self,
        tmp_path,
        five_day_data,
        etf_rotation_pipeline,
        pre_trade_check,
        fee_model,
    ) -> None:
        """5 日 ETF 轮动回测 — 换仓日用当日卖出款买入后的关键指标。"""
        data_dir = write_parquet_data(tmp_path, five_day_data)

        assert _baseline_metrics(
            data_dir,
            etf_rotation_pipeline,
            pre_trade_check,
            fee_model,
            start_date="2026-01-05",
            end_date="2026-01-09",
            engine_version="0.3.0",
        ) == {
            "final_nav": snapshot(1040963.4731199999),
            "nav_series": snapshot(
                (
                    ("2026-01-05", 999500.9401199998),
                    ("2026-01-06", 1009500.9401199998),
                    ("2026-01-07", 997803.5001199999),
                    ("2026-01-08", 1030932.1681199998),
                    ("2026-01-09", 1040963.4731199999),
                )
            ),
            "total_trades": snapshot(16),
            "annualized_return": snapshot(1194.4756052295356),
            "max_drawdown": snapshot(-1.1587349288262638),
            "sharpe_ratio": snapshot(41.13226839368926),
            "closed_trades": snapshot(9),
            "win_rate": snapshot(77.77777777777779),
        }

    def test_3day_etf_trend_swing_baseline(
        self,
        tmp_path,
        three_day_data,
        etf_trend_swing_pipeline,
        pre_trade_check,
        fee_model,
    ) -> None:
        """3 日 ETF 趋势追踪回测 — 换仓日用当日卖出款买入后的关键指标。"""
        data_dir = write_parquet_data(tmp_path, three_day_data)

        assert _baseline_metrics(
            data_dir,
            etf_trend_swing_pipeline,
            pre_trade_check,
            fee_model,
            start_date="2026-01-05",
            end_date="2026-01-07",
            engine_version="0.3.0",
        ) == {
            "final_nav": snapshot(983598.97532),
            "nav_series": snapshot(
                (
                    ("2026-01-05", 999500.9401199998),
                    ("2026-01-06", 1009172.4986599997),
                    ("2026-01-07", 983598.97532),
                )
            ),
            "total_trades": snapshot(9),
            "annualized_return": snapshot(-86.74461193996346),
            "max_drawdown": snapshot(-2.5341082296591297),
            "sharpe_ratio": snapshot(-2.206848254157098),
            "closed_trades": snapshot(5),
            "win_rate": snapshot(20.0),
        }
