"""
回测运行管理路由 — trigger / cancel / delete / retry 及其内部辅助函数.

端点:
- POST    /backtests/runs                触发单轨 5 积木异步回测
- POST    /backtests/runs/{id}/cancel    取消回测
- DELETE  /backtests/runs/{id}           删除终态失败/已取消回测
- POST    /backtests/runs/{id}/retry     重试回测
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Callable
from typing import Annotated, Literal

from dishka import FromComponent
from dishka.integrations.fastapi import inject
from ditto_application.commands.backtest import (
    BacktestRunCommand,
    BacktestRunHandler,
    CancelRunCommand,
    CancelRunHandler,
    CostConfig,
    RetryRunCommand,
    RetryRunHandler,
)
from ditto_application.exceptions import AppError
from ditto_application.queries.backtest import BacktestQueryFacade
from ditto_kernel.strategy import RunStatus
from ditto_platform.foundation import current_request_id
from fastapi import APIRouter, Header, Query

from ditto_apps.api.mutation_idempotency import mutation_idempotency
from ditto_apps.errors import APIError, NotFoundError
from ditto_apps.jobs.flows.backtest import (
    delete_workbench_run,
    submit_workbench_backtest,
    workbench_submission,
)
from ditto_apps.models.backtest import (
    BacktestRunTriggerResponse,
    CancelRunResponse,
    CreateBacktestRunRequest,
    RetryRunResponse,
)
from ditto_apps.models.envelope import APIResponse, DeleteReceipt

router = APIRouter()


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
        impact_y=cfg.impact_y,
        max_adv_participation=cfg.max_adv_participation,
        price_mode=cfg.price_mode,
    )


def submit_backtest_flow(run_id: str) -> None:
    """Dispatch an immutable workbench backtest to the bounded subprocess pool."""
    submit_workbench_backtest(run_id, request_id=current_request_id())


def _submit_backtest_with_rollback(
    run_id: str,
    *,
    mark_submission_failed: Callable[[str, str], object],
) -> None:
    """Submit a backtest run and mark it failed in storage if submission raises."""
    try:
        submit_backtest_flow(run_id)
    except Exception as exc:
        reason = exc.error_code if isinstance(exc, AppError) else type(exc).__name__
        mark_submission_failed(
            run_id,
            f"Failed to submit backtest worker: {reason}",
        )
        raise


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
    """触发单轨 5 积木异步回测 — 校验参数 + 创建记录 + 后台提交子进程，返回 202."""
    command = BacktestRunCommand(
        strategy_id=body.strategy_id,
        strategy_version=body.strategy_version,
        expected_spec_hash=body.expected_spec_hash,
        studio_validation=body.studio_validation,
        start_date=body.start_date,
        end_date=body.end_date,
        as_of_date=body.as_of_date.isoformat() if body.as_of_date is not None else None,
        phase=body.phase,
        initial_cash=body.initial_cash,
        cost_config=to_cost_config(body),
        workbench_code_version=os.getenv("DITTO_GIT_SHA", ""),
        parent_run_id=body.parent_run_id,
        rerun_mode=body.rerun_mode,
        input_diff=body.input_diff,
        idempotency=(
            mutation_idempotency(
                operation_id="backtests_trigger_backtest",
                resource_id="backtests",
                raw_key=idempotency_key,
                request_payload=body.model_dump(
                    mode="json",
                    exclude_none=True,
                    exclude=None if body.studio_validation else {"studio_validation"},
                ),
            )
            if idempotency_key is not None
            else None
        ),
    )

    def accept() -> APIResponse[BacktestRunTriggerResponse]:
        with workbench_submission(command.idempotency):
            result = handler.handle(command)

            if result.status in (RunStatus.PENDING, RunStatus.RUNNING):
                _submit_backtest_with_rollback(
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

    return await run_blocking(accept)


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
    await run_blocking(handler.handle, CancelRunCommand(run_id=run_id))
    return APIResponse(
        data=CancelRunResponse(run_id=run_id, status=RunStatus.CANCELLED)
    )


@router.delete(
    "/runs/{run_id}",
    response_model=APIResponse[DeleteReceipt],
    operation_id="backtests_delete_run",
)
@inject
async def delete_terminal_run(
    run_id: str,
    handler: Annotated[CancelRunHandler, FromComponent()],
) -> APIResponse[DeleteReceipt]:
    """删除已失败或已取消的回测运行记录（运行中/已完成记录不可删）."""
    deleted = await run_blocking(delete_workbench_run, run_id, handler.delete_terminal)
    if not deleted:
        raise NotFoundError(f"Backtest run '{run_id}' not found")
    return APIResponse(data=DeleteReceipt(deleted_id=run_id))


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
    mode: Literal["reproduce", "modified_rerun"] | None = None,
    expected_generation: Annotated[int | None, Query(gt=0)] = None,
    expected_rerun_fingerprint: Annotated[
        str | None, Query(pattern=r"^[0-9a-f]{64}$")
    ] = None,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> APIResponse[RetryRunResponse]:
    """重试回测运行 — 创建新子运行并提交子进程执行."""
    command = RetryRunCommand(
        run_id=run_id,
        mode=mode,
        expected_generation=expected_generation,
        expected_rerun_fingerprint=expected_rerun_fingerprint,
        workbench_code_version=os.getenv("DITTO_GIT_SHA", ""),
        idempotency=(
            mutation_idempotency(
                operation_id="backtests_retry_run",
                resource_id=run_id,
                raw_key=idempotency_key,
                request_payload={
                    "run_id": run_id,
                    **({"mode": mode} if mode else {}),
                    **(
                        {"expected_rerun_fingerprint": expected_rerun_fingerprint}
                        if expected_rerun_fingerprint is not None
                        else {}
                    ),
                    **(
                        {"expected_generation": expected_generation}
                        if expected_generation is not None
                        else {}
                    ),
                },
            )
            if idempotency_key is not None
            else None
        ),
    )

    def accept() -> APIResponse[RetryRunResponse]:
        with workbench_submission(command.idempotency):
            new_run_id = handler.handle(command)
            record = facade.get_run(new_run_id)
            if record is None:
                raise APIError(
                    f"Retry created run {new_run_id} but record not found",
                    status_code=500,
                    error_code="INTERNAL_ERROR",
                )

            if record.status in (RunStatus.PENDING, RunStatus.RUNNING):
                _submit_backtest_with_rollback(
                    new_run_id,
                    mark_submission_failed=handler.mark_submission_failed,
                )

            return APIResponse(
                data=RetryRunResponse(
                    run_id=new_run_id,
                    parent_run_id=run_id,
                    status=RunStatus(record.status)
                    if record.status
                    else RunStatus.PENDING,
                ),
            )

    return await run_blocking(accept)
