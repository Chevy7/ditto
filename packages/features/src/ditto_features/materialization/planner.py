"""Execution planning for unified derived materialization."""

from __future__ import annotations

from datetime import date

from ditto_features.derived_types import DerivedSpec
from ditto_features.expression.contracts import CompiledDerivedExpression
from ditto_features.materialization.contracts import (
    DerivedExecutionPlan,
    DerivedMaterializationRequest,
)

__all__ = ["DerivedExecutionPlanner"]


class DerivedExecutionPlanner:
    """Resolve compute windows and partition targets for one run."""

    def plan(
        self,
        *,
        spec: DerivedSpec,
        compiled: CompiledDerivedExpression,
        request: DerivedMaterializationRequest,
    ) -> DerivedExecutionPlan:
        """Build a profile-aware execution plan."""
        # Application binds the actual published prefix; no calendar-day estimate
        # can certify an observation-count lookback across exchange holidays.
        partitions = _partition_years(request.request_start, request.request_end)
        return DerivedExecutionPlan(
            derived_id=spec.id,
            version=spec.version,
            profile=spec.materialization_profile,
            mode=request.mode,
            request_start=request.request_start,
            request_end=request.request_end,
            compute_start=request.request_start,
            compute_end=request.request_end,
            partitions=partitions,
            lookback=compiled.analysis.lookback,
            requires_full_day=compiled.analysis.requires_full_day,
        )


def _partition_years(start: str, end: str) -> tuple[str, ...]:
    """Return durable yearly partition keys covering the request window."""
    start_year = date.fromisoformat(start).year
    end_year = date.fromisoformat(end).year
    return tuple(str(year) for year in range(start_year, end_year + 1))
