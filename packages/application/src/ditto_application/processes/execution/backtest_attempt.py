"""Claim a durable backtest before opening its execution inputs."""

from collections.abc import Callable
from dataclasses import replace
from hashlib import sha256

from ditto_kernel.strategy import RunStatus
from ditto_strategy.contracts import BacktestAttemptStore
from ditto_strategy.runs.models import BacktestJobAttempt

from ditto_application.exceptions import AppProcessError
from ditto_application.processes.execution.backtest_audit import REPORT_WRITE_FAILURE
from ditto_application.processes.execution.backtest_process import (
    BacktestCatalogRequestConfig,
)
from ditto_application.processes.execution.strategy_types import RunLifecycleService


def claim_backtest_attempt(
    runs: RunLifecycleService,
    attempts: BacktestAttemptStore,
    config: BacktestCatalogRequestConfig,
    *,
    request: bytes,
    running_state: tuple[str, str],
    prior_end: Callable[[str, str, bool], tuple[str, str] | None],
    matches_saved_request: Callable[[str], bool] | None = None,
) -> bool:
    """Claim a pending job or take over one proved to have stopped."""
    run_id = config.run_id
    run = runs.get_run(run_id)
    if run is None:
        runs.create_run(
            run_id=run_id,
            strategy_id=config.strategy_id,
            strategy_version=config.strategy_version,
            parent_run_id=config.parent_run_id,
            config_json=request.decode(),
        )
        run = runs.get_run(run_id)
    if (
        run is None
        or run.mode != "backtest"
        or run.strategy_id != config.strategy_id
        or run.strategy_version != config.strategy_version
        or run.parent_run_id != config.parent_run_id
    ):
        raise AppProcessError(f"Backtest job identity conflicts with run {run_id}")

    request_hash = sha256(request).hexdigest()
    attempt = BacktestJobAttempt(*running_state, request_hash, config.code_version)
    previous = attempts.latest_backtest_attempt(run_id)
    if previous is not None:
        handled_report_error = (
            run.status == RunStatus.FAILED
            and run.error_message.startswith(REPORT_WRITE_FAILURE)
        )
        if (
            (run.status != RunStatus.RUNNING and not handled_report_error)
            or previous.request_hash != request_hash
            or previous.code_version != config.code_version
        ):
            raise AppProcessError(f"Backtest job cannot take over run {run_id}")
        terminal = prior_end(
            previous.flow_run_id, previous.running_state_id, handled_report_error
        )
        if terminal is None:
            raise AppProcessError(
                f"Backtest job requires a terminal original attempt for {run_id}"
            )
        attempt = replace(
            attempt,
            previous_state_id=terminal[0],
            previous_state_type=terminal[1],
        )
    elif run.status != RunStatus.PENDING:
        raise AppProcessError(f"Backtest job has no original claim for {run_id}")
    elif run.config_json.encode() != request and (
        matches_saved_request is None or not matches_saved_request(run.config_json)
    ):
        raise AppProcessError(f"Backtest job request conflicts with saved run {run_id}")
    if not attempts.claim_backtest_attempt(
        run_id,
        expected_status=run.status,
        expected_config_json=run.config_json,
        previous=previous,
        attempt=attempt,
    ):
        raise AppProcessError(f"Backtest job lost the claim for {run_id}")
    return previous is not None
