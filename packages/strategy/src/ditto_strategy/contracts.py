"""Strategy domain contracts — Protocol definitions for strategy consumers."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from ditto_strategy.alpha.context import StrategyContext
from ditto_strategy.alpha.models import TargetPortfolio
from ditto_strategy.alpha.pipeline import StrategyInputBundle
from ditto_strategy.runs.models import BacktestJobAttempt

__all__ = [
    "BacktestAttemptStore",
    "SignalProvider",
    "StrategyRunStatusWriter",
]


class BacktestAttemptStore(Protocol):
    """Append-only execution ownership evidence for backtest jobs."""

    def unfinished_workbench_backtests(
        self, report_error_prefix: str
    ) -> tuple[str, ...]:
        """Read the IDs of workbench submissions that still need execution."""
        ...

    def latest_backtest_attempt(self, run_id: str) -> BacktestJobAttempt | None:
        """Read the currently recorded backtest job owner."""
        ...

    def claim_backtest_attempt(
        self,
        run_id: str,
        *,
        expected_status: str,
        expected_config_json: str,
        previous: BacktestJobAttempt | None,
        attempt: BacktestJobAttempt,
    ) -> bool:
        """Compare the saved request, status and owner, then append one attempt."""
        ...


@runtime_checkable
class SignalProvider(Protocol):
    """策略信号生成接口 — 输入上下文与数据包，输出目标组合."""

    def run(
        self,
        context: StrategyContext,
        input_bundle: StrategyInputBundle,
    ) -> TargetPortfolio:
        """执行策略评估，返回目标组合权重."""
        ...


@runtime_checkable
class StrategyRunStatusWriter(Protocol):
    """Stable strategy run status writer contract for orchestration fallbacks."""

    def update_status(
        self,
        run_id: str,
        status: str,
        error_message: str = "",
    ) -> bool:
        """更新运行状态，成功返回 True."""
        ...
