"""
回测运行管理路由 — trigger / cancel / retry 及其内部辅助函数.

端点:
- POST  /backtests/runs                触发回测
- POST  /backtests/runs/{id}/cancel    取消回测
- POST  /backtests/runs/{id}/retry     重试回测
- POST  /backtests/runs/{id}/resume    从 checkpoint 恢复回测
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Callable
from typing import Annotated

from dishka import FromComponent
from dishka.integrations.fastapi import inject
from ditto_application.commands.backtest import (
    BacktestRunCommand,
    BacktestRunHandler,
    CancelRunCommand,
    CancelRunHandler,
    CostConfig,
    ResumeRunCommand,
    ResumeRunHandler,
    RetryRunCommand,
    RetryRunHandler,
)
from ditto_application.exceptions import AppError
from ditto_application.queries.backtest import BacktestQueryFacade
from ditto_kernel.strategy import RunStatus
from fastapi import APIRouter, Header

from ditto_apps.api.errors import (
    APIError,
    UnprocessableEntityError,
    raise_business_error,
)
from ditto_apps.api.mutation_idempotency import mutation_idempotency
from ditto_apps.jobs.flows.backtest import execute_workbench_backtest
from ditto_apps.jobs.subprocess_executor import get_subprocess_executor
from ditto_apps.models.backtest import (
    BacktestRunTriggerResponse,
    CancelRunResponse,
    CreateBacktestRunRequest,
    ResumeRunResponse,
    RetryRunResponse,
)
from ditto_apps.models.common import APIResponse

_DEFAULT_WORKBENCH_EXECUTOR = execute_workbench_backtest
router = APIRouter()


# ---------------------------------------------------------------------------
# Internal helpers (exposed for backward compat via facade re-export)
# ---------------------------------------------------------------------------


async def run_blocking[**P, R](
    func: Callable[P, R], /, *args: P.args, **kwargs: P.kwargs
) -> R:
    """Run blocking application work off the event loop."""
    return await asyncio.to_thread(func, *args, **kwargs)


def to_cost_config(body: CreateBacktestRunRequest) -> CostConfig | None:
    """将 API CostConfigRequest 转换为 App 层 CostConfig."""
    cfg = body.cost_config
    if cfg is None:
        return None
    return CostConfig(
        commission_rate=cfg.commission_rate,
        commission_min=cfg.commission_min,
        stamp_duty_rate=cfg.stamp_duty_rate,
        slippage_bps=cfg.slippage_bps,
        impact_model=cfg.impact_model,
        impact_y=cfg.impact_y if cfg.impact_y is not None else 0.25,
        max_adv_participation=(
            cfg.max_adv_participation if cfg.max_adv_participation is not None else 0.0
        ),
        price_mode=cfg.price_mode if cfg.price_mode is not None else "close",
    )


def submit_backtest_flow(run_id: str) -> None:
    """Dispatch an immutable workbench backtest to the bounded subprocess pool."""
    if execute_workbench_backtest is _DEFAULT_WORKBENCH_EXECUTOR:
        get_subprocess_executor().submit(execute_workbench_backtest, run_id)
        return
    asyncio.get_running_loop().run_in_executor(None, execute_workbench_backtest, run_id)


async def _submit_backtest_with_rollback(
    run_id: str,
    *,
    mark_submission_failed: Callable[[str, str], object],
) -> None:
    """Submit a backtest run and mark it failed in storage if submission raises."""
    try:
        submit_backtest_flow(run_id)
    except Exception as exc:
        await run_blocking(
            mark_submission_failed,
            run_id,
            f"Failed to submit backtest worker: {type(exc).__name__}: {exc}",
        )
        raise


# ---------------------------------------------------------------------------
# Trigger
# ---------------------------------------------------------------------------


@router.post(
    "/runs",
    status_code=202,
    response_model=APIResponse[BacktestRunTriggerResponse],
    operation_id="backtests_trigger_backtest",
)
@inject
async def trigger_backtest(
    body: CreateBacktestRunRequest,
    handler: Annotated[BacktestRunHandler, FromComponent()],
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> APIResponse[BacktestRunTriggerResponse]:
    """触发回测 — 校验参数 + 创建记录 + 后台提交 flow，返回 202 Accepted."""
    command = BacktestRunCommand(
        strategy_id=body.strategy_id,
        strategy_version=body.strategy_version,
        start_date=body.start_date,
        end_date=body.end_date,
        initial_cash=body.initial_cash,
        parameter_overrides=tuple(body.parameter_overrides),
        cost_config=to_cost_config(body),
        allow_experimental_data=body.allow_experimental_data,
        historical_reconstruction=body.historical_reconstruction,
        data_version_id=body.data_version_id,
        confirmed_window=(
            (body.confirmed_window.start_date, body.confirmed_window.end_date)
            if body.confirmed_window is not None
            else None
        ),
        workbench_code_version=os.getenv("DITTO_GIT_SHA", ""),
        idempotency=(
            mutation_idempotency(
                operation_id="backtests_trigger_backtest",
                resource_id="backtests",
                raw_key=idempotency_key,
                request_payload=body.model_dump(
                    mode="json",
                    exclude=(
                        {"historical_reconstruction"}
                        if not body.historical_reconstruction
                        else set()
                    )
                    | ({"data_version_id"} if body.data_version_id is None else set())
                    | (
                        {"confirmed_window"} if body.confirmed_window is None else set()
                    ),
                ),
            )
            if idempotency_key is not None
            else None
        ),
    )

    try:
        result = await run_blocking(handler.handle, command)
    except (AppError, ValueError) as exc:
        if (
            isinstance(exc, AppError)
            and exc.details.get("code") == "BACKTEST_INPUT_REFUSED"
        ):
            raise UnprocessableEntityError(
                str(exc), error_code="BACKTEST_INPUT_REFUSED"
            ) from exc
        raise_business_error(exc)

    if result.status in (RunStatus.PENDING, RunStatus.RUNNING):
        await _submit_backtest_with_rollback(
            result.run_id,
            mark_submission_failed=handler.mark_submission_failed,
        )

    return APIResponse(
        data=BacktestRunTriggerResponse(
            run_id=result.run_id,
            strategy_id=result.strategy_id,
            status=result.status,
        ),
    )


# ---------------------------------------------------------------------------
# Cancel / Retry
# ---------------------------------------------------------------------------


@router.post(
    "/runs/{run_id}/cancel",
    response_model=APIResponse[CancelRunResponse],
    operation_id="backtests_cancel_run",
)
@inject
async def cancel_run(
    run_id: str,
    handler: Annotated[CancelRunHandler, FromComponent()],
) -> APIResponse[CancelRunResponse]:
    """取消回测运行 — 检查 status in {pending, running}，更新为 cancelled."""
    try:
        await run_blocking(handler.handle, CancelRunCommand(run_id=run_id))
    except (AppError, ValueError) as exc:
        raise_business_error(exc, default_conflict=True)

    return APIResponse(
        data=CancelRunResponse(run_id=run_id, status=RunStatus.CANCELLED)
    )


@router.delete(
    "/runs/{run_id}",
    response_model=APIResponse[bool],
    operation_id="backtests_delete_run",
)
@inject
async def delete_terminal_run(
    run_id: str,
    handler: Annotated[CancelRunHandler, FromComponent()],
) -> APIResponse[bool]:
    """删除已失败或已取消的回测运行记录（运行中/已完成记录不可删）."""
    try:
        deleted = await run_blocking(handler.delete_terminal, run_id)
    except (AppError, ValueError) as exc:
        raise_business_error(exc, default_conflict=True)
    return APIResponse(data=deleted)


@router.post(
    "/runs/{run_id}/retry",
    status_code=202,
    response_model=APIResponse[RetryRunResponse],
    operation_id="backtests_retry_run",
)
@inject
async def retry_run(
    run_id: str,
    facade: Annotated[BacktestQueryFacade, FromComponent()],
    handler: Annotated[RetryRunHandler, FromComponent()],
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> APIResponse[RetryRunResponse]:
    """重试回测运行 — 检查 status in {failed, cancelled}，创建新 Run 并提交 flow."""
    try:
        new_run_id = await run_blocking(
            handler.handle,
            RetryRunCommand(
                run_id=run_id,
                workbench_code_version=os.getenv("DITTO_GIT_SHA", ""),
                idempotency=(
                    mutation_idempotency(
                        operation_id="backtests_retry_run",
                        resource_id=run_id,
                        raw_key=idempotency_key,
                        request_payload={"run_id": run_id},
                    )
                    if idempotency_key is not None
                    else None
                ),
            ),
        )
    except (AppError, ValueError) as exc:
        raise_business_error(exc, default_conflict=True)

    # 获取 strategy_id + config_json 用于 flow 提交
    record = await run_blocking(facade.get_run, new_run_id)
    if record is None:
        raise APIError(
            f"Retry created run {new_run_id} but record not found",
            status_code=500,
            error_code="INTERNAL_ERROR",
        )

    if record.status in (RunStatus.PENDING, RunStatus.RUNNING):
        await _submit_backtest_with_rollback(
            new_run_id,
            mark_submission_failed=handler.mark_submission_failed,
        )

    return APIResponse(
        data=RetryRunResponse(
            run_id=new_run_id,
            parent_run_id=run_id,
            status=RunStatus.PENDING,
        ),
    )


@router.post(
    "/runs/{run_id}/resume",
    status_code=202,
    response_model=APIResponse[ResumeRunResponse],
    operation_id="backtests_resume_run",
)
@inject
async def resume_run(
    run_id: str,
    facade: Annotated[BacktestQueryFacade, FromComponent()],
    handler: Annotated[ResumeRunHandler, FromComponent()],
) -> APIResponse[ResumeRunResponse]:
    """从 latest checkpoint 恢复回测运行，创建 child run 并提交 flow."""
    try:
        new_run_id = await run_blocking(
            handler.handle,
            ResumeRunCommand(
                run_id=run_id,
                workbench_code_version=os.getenv("DITTO_GIT_SHA", ""),
            ),
        )
    except (AppError, ValueError) as exc:
        raise_business_error(exc, default_conflict=True)

    record = await run_blocking(facade.get_run, new_run_id)
    if record is None:
        raise APIError(
            f"Resume created run {new_run_id} but record not found",
            status_code=500,
            error_code="INTERNAL_ERROR",
        )

    if record.status in (RunStatus.PENDING, RunStatus.RUNNING):
        await _submit_backtest_with_rollback(
            new_run_id,
            mark_submission_failed=handler.mark_submission_failed,
        )

    return APIResponse(
        data=ResumeRunResponse(
            run_id=new_run_id,
            parent_run_id=run_id,
            status=RunStatus.PENDING,
        ),
    )
