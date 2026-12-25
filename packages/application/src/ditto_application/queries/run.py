"""回测运行统一查询 — 跨策略列表查询与过滤."""

from __future__ import annotations

from ditto_strategy.runs.models import StrategyRunRecord
from ditto_strategy.services.strategy_run_service import (
    StrategyRunLifecycleStore,
)

__all__ = ["RunReadModel"]


class RunReadModel:
    """回测运行读模型 — 跨策略列表查询与过滤."""

    def __init__(self, run_service: StrategyRunLifecycleStore) -> None:
        self._service = run_service

    def list_runs(
        self,
        *,
        strategy_id: str | None = None,
        status: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
        search: str | None = None,
        limit: int | None = None,
        offset: int | None = None,
    ) -> list[StrategyRunRecord]:
        """查询运行记录，支持多维度过滤."""
        return self._service.list_runs(
            strategy_id=strategy_id,
            status=status,
            start_date=start_date,
            end_date=end_date,
            limit=limit,
            offset=offset,
            **({"search": search} if search is not None else {}),
        )

    def list_runs_page(
        self,
        *,
        strategy_id: str | None,
        status: str | None,
        start_date: str | None,
        end_date: str | None,
        limit: int,
        offset: int,
        search: str | None = None,
    ) -> tuple[list[StrategyRunRecord], int]:
        """Read a filtered page and its total from one snapshot."""
        return self._service.list_runs_page(
            strategy_id=strategy_id,
            status=status,
            start_date=start_date,
            end_date=end_date,
            limit=limit,
            offset=offset,
            **({"search": search} if search is not None else {}),
        )

    def count_runs_by_status(
        self,
        *,
        strategy_id: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
        search: str | None = None,
    ) -> dict[str, int]:
        """Count catalog rows grouped by status under non-status filters."""
        return self._service.count_runs_by_status(
            strategy_id=strategy_id,
            start_date=start_date,
            end_date=end_date,
            search=search,
        )

    def get_run(self, run_id: str) -> StrategyRunRecord | None:
        """获取单个运行记录."""
        return self._service.get_run(run_id)
