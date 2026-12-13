"""Strategy domain contracts — Protocol definitions for strategy consumers."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from ditto_strategy.alpha.context import StrategyContext
from ditto_strategy.alpha.models import TargetPortfolio
from ditto_strategy.alpha.pipeline import StrategyInputBundle
from ditto_strategy.models import (
    StrategyActivePointerRecord,
    StrategyActiveSnapshot,
    StrategyCatalogState,
    StrategyMutationReceipt,
    StrategySpecRecord,
)
from ditto_strategy.runs.models import BacktestJobAttempt

__all__ = [
    "BacktestAttemptStore",
    "SignalProvider",
    "StrategyCatalogDetailReader",
    "StrategyCatalogReader",
    "StrategyCatalogRepository",
    "StrategyCatalogWriter",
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
class StrategyCatalogReader(Protocol):
    """Stable strategy catalog query contract for application composition."""

    def get_spec(
        self, strategy_id: str, version: int | None = None
    ) -> StrategySpecRecord | None:
        """获取策略 Spec，version=None 返回最新版本."""
        ...

    def list_specs(self) -> list[StrategySpecRecord]:
        """列出所有策略 Spec（最新版本）."""
        ...

    def list_versions(self, strategy_id: str) -> list[StrategySpecRecord]:
        """列出策略的所有版本."""
        ...

    def get_active_published(self, strategy_id: str) -> StrategySpecRecord | None:
        """
        获取 governance active pointer 指向的 published payload.

        无 active pointer 时返回 None（调用方走 fail-closed）。
        这是生产读取的唯一入口（R1/EOD/backtest）。
        """
        ...


@runtime_checkable
class StrategyCatalogDetailReader(StrategyCatalogReader, Protocol):
    """Extended catalog query contract exposing version state and atomic active view."""

    def get_version_state(self, strategy_id: str, version: int) -> str | None:
        """返回轻量状态（draft/published/archived），不存在则返回 None."""
        ...

    def get_active_pointer(
        self, strategy_id: str
    ) -> StrategyActivePointerRecord | None:
        """返回 active pointer（无则返回 None）."""
        ...

    def get_active_snapshot(self, strategy_id: str) -> StrategyActiveSnapshot | None:
        """在单次原子查询中同时返回 active pointer 与对应 Spec payload."""
        ...


@runtime_checkable
class StrategyCatalogRepository(Protocol):
    """Catalog command contract for append-only spec writes, activation, receipts."""

    def get_spec(
        self, strategy_id: str, version: int | None = None
    ) -> StrategySpecRecord | None:
        """获取策略 Spec，version=None 返回最新版本."""
        ...

    def save_spec(
        self,
        record: StrategySpecRecord,
        *,
        state: StrategyCatalogState = "draft",
        receipt: StrategyMutationReceipt | None = None,
    ) -> None:
        """原子写入策略 Spec、轻量状态与可选幂等收据."""
        ...

    def activate_version(
        self,
        strategy_id: str,
        version: int,
        *,
        updated_at: str = "",
    ) -> StrategyActivePointerRecord:
        """原子将指定版本标记为 published 并推进 active 指针."""
        ...

    def get_mutation_receipt(self, event_id: str) -> StrategyMutationReceipt | None:
        """按幂等事件 ID 读取持久化收据（损坏时抛出 CorruptMutationReceiptError）."""
        ...


@runtime_checkable
class StrategyCatalogWriter(Protocol):
    """Stable strategy catalog write contract for application composition."""

    def save(self, record: StrategySpecRecord) -> None:
        """保存策略 Spec 记录（append-only immutable payload）."""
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
