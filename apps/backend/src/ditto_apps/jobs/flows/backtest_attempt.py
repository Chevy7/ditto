"""Use Prefect's exact states to prove the prior execution attempt ended."""

from collections.abc import Callable
from functools import partial
from itertools import pairwise
from uuid import UUID, uuid4

from ditto_application.exceptions import AppProcessError
from ditto_application.processes.execution.backtest_attempt import (
    claim_backtest_attempt,
)
from ditto_application.processes.execution.backtest_process import (
    BacktestCatalogRequestConfig,
)
from prefect.client.orchestration import SyncPrefectClient
from prefect.context import FlowRunContext
from prefect.exceptions import ObjectNotFound

from ditto_apps.registry.contexts.bundle import StrategyBundle

_WORKBENCH_OWNER = "workbench"


def claim_backtest_job(
    bundle: StrategyBundle,
    context: FlowRunContext,
    config: BacktestCatalogRequestConfig,
    *,
    request: bytes,
    matches_saved_request: Callable[[str], bool],
) -> bool:
    """Bind the accepted Running state to the application lifecycle."""
    runs, attempts = bundle.run_service, bundle.backtest_attempts
    flow = context.flow_run
    client = context.client
    if (
        runs is None
        or attempts is None
        or not isinstance(client, SyncPrefectClient)
        or flow is None
        or (state := flow.state) is None
        or not state.is_running()
        or state.id is None
    ):
        raise AppProcessError("Backtest job has no durable Prefect claim context")
    return claim_backtest_attempt(
        runs,
        attempts,
        config,
        request=request,
        running_state=(str(flow.id), str(state.id)),
        prior_end=partial(_prior_end_state, client, flow.id, state.id),
        matches_saved_request=matches_saved_request,
    )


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
    # Acquiring the same lock proves the recorded workbench attempt released it.
    return (state_id, "LOCK_RELEASED") if owner == _WORKBENCH_OWNER else None


def _prior_end_state(
    client: SyncPrefectClient,
    current_flow_id: UUID,
    current_state_id: UUID,
    previous_flow_id: str,
    previous_state_id: str,
    handled_report_error: bool,
) -> tuple[str, str] | None:
    """Match the first state after the exact accepted Running state."""
    try:
        original_flow_id = UUID(previous_flow_id)
        same_flow = original_flow_id == current_flow_id
        original = client.read_flow_run(original_flow_id)
        history = client.read_flow_run_states(original_flow_id)
    except (ObjectNotFound, ValueError):
        return None
    for index, (started, ended) in enumerate(pairwise(history)):
        if str(started.id) != previous_state_id or not started.is_running():
            continue
        if ended.id is None:
            return None
        failed = ended.is_failed() or ended.is_crashed()
        if same_flow:
            next_attempt = next(
                (state for state in history[index + 2 :] if state.is_running()),
                None,
            )
            handled = (
                handled_report_error
                and ended.is_scheduled()
                and ended.name == "AwaitingRetry"
            )
            if (
                next_attempt is not None
                and next_attempt.id == current_state_id
                and (failed or handled)
            ):
                return str(ended.id), ended.type.value
            return None
        return (
            (str(ended.id), ended.type.value)
            if failed and ended.id == original.state_id
            else None
        )
    return None
