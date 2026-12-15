"""Durable local-lock claim semantics for workbench backtest execution."""

from __future__ import annotations

from collections.abc import Callable
from uuid import uuid4

from ditto_application.exceptions import AppProcessError
from ditto_application.processes.execution.backtest_attempt import (
    claim_backtest_attempt,
)
from ditto_application.processes.execution.backtest_process import (
    BacktestCatalogRequestConfig,
)

from ditto_apps.registry.contexts.bundle import StrategyBundle

__all__ = ["claim_workbench_job"]

_WORKBENCH_OWNER = "workbench"


def claim_workbench_job(
    bundle: StrategyBundle,
    config: BacktestCatalogRequestConfig,
    *,
    request: bytes,
    matches_saved_request: Callable[[str], bool],
) -> bool:
    """Record the owner while the caller holds the kernel-enforced workbench lock."""
    runs, attempts = bundle.run_service, bundle.backtest_attempts
    if runs is None or attempts is None:
        raise AppProcessError("Workbench backtest has no durable claim store")
    return claim_backtest_attempt(
        runs,
        attempts,
        config,
        request=request,
        running_state=(_WORKBENCH_OWNER, str(uuid4())),
        prior_end=_prior_workbench_end,
        matches_saved_request=matches_saved_request,
    )


def _prior_workbench_end(
    owner: str, state_id: str, _handled_report_error: bool
) -> tuple[str, str] | None:
    # Acquiring the same OS file lock proves the recorded workbench attempt released it.
    return (state_id, "LOCK_RELEASED") if owner == _WORKBENCH_OWNER else None
