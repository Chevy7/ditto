"""
回测查询路由 — 列表/详情/成交/审计/报告/NAV/基准.

端点:
- GET    /backtests/runs                     列出运行记录
- GET    /backtests/runs/{id}                获取运行详情
- GET    /backtests/runs/{id}/trades         成交明细
- GET    /backtests/runs/{id}/audit          审计记录
- GET    /backtests/runs/{id}/report         回测报告
- GET    /backtests/runs/{id}/nav            NAV 序列
- GET    /backtests/runs/{id}/benchmark      基准 NAV
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from typing import Annotated

from dishka import FromComponent
from dishka.integrations.fastapi import inject
from ditto_application.commands.backtest import parse_candidate_parameters
from ditto_application.contracts.published_history import BacktestPublicationRequest
from ditto_application.exceptions import AppError
from ditto_application.queries.backtest import (
    BacktestHistoricalCoverageQuery,
    BacktestQueryFacade,
    RunSummary,
)
from ditto_application.queries.backtest_trade import TradeRecord
from fastapi import APIRouter, Depends, Query

from ditto_apps.api.deps import paginate, pagination_params
from ditto_apps.api.errors import NotFoundError, raise_business_error
from ditto_apps.models.backtest import (
    AuditRecordResponse,
    BacktestFinancialCoverage,
    BacktestHistoricalCoverageResponse,
    BacktestPublicationOption,
    BacktestReportResponse,
    BacktestRequestResponse,
    BacktestSuggestedWindow,
    BenchmarkNavResponse,
    NavPointResponse,
    ParticipationPageResponse,
    RunResponse,
    TradeResponse,
    to_audit_record_response,
)
from ditto_apps.models.common import (
    APIResponse,
    PaginationRequest,
    PaginationResponse,
)
from ditto_apps.models.unit_normalization import pct_to_rate

router = APIRouter()


async def run_blocking[**P, R](
    func: Callable[P, R], /, *args: P.args, **kwargs: P.kwargs
) -> R:
    """Run blocking application work off the event loop."""
    return await asyncio.to_thread(func, *args, **kwargs)


# ---------------------------------------------------------------------------
# Mappers (App DTO -> API Response)
# ---------------------------------------------------------------------------


def to_run_response(summary: RunSummary) -> RunResponse:
    """将 App RunSummary 转为 API 响应."""
    return RunResponse(
        run_id=summary.run_id,
        strategy_id=summary.strategy_id,
        strategy_version=summary.strategy_version,
        mode=summary.mode,
        status=summary.status,
        started_at=summary.started_at,
        completed_at=summary.completed_at,
        error_message=summary.error_message,
        parent_run_id=summary.parent_run_id,
        progress_pct=summary.progress_pct,
        current_step=summary.current_step,
        completed_days=summary.completed_days,
        total_days=summary.total_days,
        report_state=summary.report_state,
        frequency_issue=summary.frequency_issue,
        spec_hash=summary.spec_hash,
        engine_track=summary.engine_track,
        strategy_name=summary.strategy_name,
        start_date=summary.start_date,
        end_date=summary.end_date,
        annualized_return=summary.annualized_return,
        sharpe_ratio=summary.sharpe_ratio,
        max_drawdown=summary.max_drawdown,
        turnover=summary.turnover,
        total_cost=summary.total_cost,
    )


def to_trade_response(record: TradeRecord) -> TradeResponse:
    """将 TradeRecord 转为 API 响应."""
    return TradeResponse(
        trade_date=record.trade_date,
        instrument_id=record.instrument_id,
        direction=record.direction,
        entry_date=record.entry_date,
        exit_date=record.exit_date,
        entry_price=record.entry_price,
        exit_price=record.exit_price,
        quantity=record.quantity,
        pnl=record.pnl,
        symbol=record.symbol,
        commission=record.commission,
        stamp_duty=record.stamp_duty,
        transfer_fee=record.transfer_fee,
        slippage=record.slippage,
        total_fee=record.total_fee,
    )


# ---------------------------------------------------------------------------
# Query
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _HistoricalCoverageOptions:
    start_date: date | None = None
    end_date: date | None = None
    historical_reconstruction: bool = True
    allow_experimental_data: bool = False
    preview: bool = False


@router.get(
    "/historical-coverage",
    response_model=APIResponse[BacktestHistoricalCoverageResponse],
    operation_id="backtests_get_historical_coverage",
)
@inject
async def get_historical_coverage(
    query: Annotated[BacktestHistoricalCoverageQuery, FromComponent()],
    strategy_id: Annotated[str, Query(min_length=1)],
    strategy_version: Annotated[int, Query(gt=0)],
    options: Annotated[_HistoricalCoverageOptions, Depends()],
    data_version_id: Annotated[
        str | None,
        Query(pattern=r"^(?:[a-f0-9]{64}|lake-v2:[a-z0-9_]+:gen-[0-9]+)$"),
    ] = None,
    parameter_overrides: Annotated[list[str] | None, Query()] = None,
) -> APIResponse[BacktestHistoricalCoverageResponse]:
    """Qualify an exact publication against the strategy's runtime inputs."""
    try:
        coverage = await run_blocking(
            query.read,
            BacktestPublicationRequest(
                strategy_id=strategy_id,
                strategy_version=strategy_version,
                data_version_id=data_version_id,
                start_date=options.start_date,
                end_date=options.end_date,
                historical_reconstruction=options.historical_reconstruction,
                allow_experimental_data=options.allow_experimental_data,
                preview=options.preview,
                candidate_parameters=parse_candidate_parameters(
                    tuple(parameter_overrides or ())
                ),
            ),
        )
    except (AppError, ValueError) as exc:
        raise_business_error(exc)
    return APIResponse(
        data=BacktestHistoricalCoverageResponse(
            data_version_id=coverage.data_version_id,
            start_date=coverage.start_date,
            end_date=coverage.end_date,
            effective_start_date=coverage.effective_start_date,
            effective_end_date=coverage.effective_end_date,
            warmup_sessions=coverage.warmup_sessions,
            planned_trading_days=coverage.planned_trading_days,
            suggested_window=BacktestSuggestedWindow.model_validate(
                coverage.suggested_window, from_attributes=True
            )
            if coverage.suggested_window is not None
            else None,
            scope_key=coverage.scope_key,
            eligible=coverage.eligible,
            preview_only=coverage.preview_only,
            reason=coverage.reason,
            missing_datasets=coverage.missing_datasets,
            limitations=coverage.limitations,
            rebalance_freq=coverage.rebalance_freq,
            decision_dates=coverage.decision_dates,
            financial_coverage=tuple(
                BacktestFinancialCoverage.model_validate(item)
                for item in coverage.financial_coverage
            ),
            alternatives=tuple(
                BacktestPublicationOption(
                    data_version_id=item.data_version_id,
                    start_date=item.start_date,
                    end_date=item.end_date,
                )
                for item in coverage.alternatives
            ),
        ),
        read_semantics="latest_available",
    )


@router.get(
    "/runs",
    response_model=APIResponse[list[RunResponse]],
    operation_id="backtests_list_runs",
)
@inject
async def list_runs(
    facade: Annotated[BacktestQueryFacade, FromComponent()],
    strategy_id: str | None = Query(None, description="策略 ID"),
    status: str | None = Query(None, description="运行状态筛选"),
    start_date: str | None = Query(None, description="起始日期(含)"),
    end_date: str | None = Query(None, description="结束日期(含)"),
    pagination: PaginationRequest = Depends(pagination_params),
) -> APIResponse[list[RunResponse]]:
    """列出回测运行记录."""
    summaries, total = await run_blocking(
        facade.list_runs_page,
        strategy_id=strategy_id,
        status=status,
        start_date=start_date,
        end_date=end_date,
        limit=pagination.limit,
        offset=pagination.offset,
    )
    return APIResponse(
        data=[to_run_response(summary) for summary in summaries],
        pagination=PaginationResponse(
            total=total, limit=pagination.limit, offset=pagination.offset
        ),
        read_semantics="latest_available",
    )


@router.get(
    "/runs/{run_id}",
    response_model=APIResponse[RunResponse],
    operation_id="backtests_get_run",
)
@inject
async def get_run(
    run_id: str,
    facade: Annotated[BacktestQueryFacade, FromComponent()],
) -> APIResponse[RunResponse]:
    """获取回测运行详情."""
    summary = await run_blocking(facade.get_run, run_id)
    if summary is None:
        raise NotFoundError(f"Run not found: {run_id}")
    return APIResponse(data=to_run_response(summary), read_semantics="frozen_snapshot")


@router.get(
    "/runs/{run_id}/request",
    response_model=APIResponse[BacktestRequestResponse],
    operation_id="backtests_get_request",
)
@inject
async def get_request(
    run_id: str,
    facade: Annotated[BacktestQueryFacade, FromComponent()],
) -> APIResponse[BacktestRequestResponse]:
    """重开原始请求与冻结来源；预检失败不需要伪造绩效报告。"""
    request = await run_blocking(facade.get_request, run_id)
    if request is None:
        raise NotFoundError(f"Run not found: {run_id}")
    return APIResponse(
        data=BacktestRequestResponse.from_saved_request(request),
        read_semantics="frozen_snapshot",
    )


@router.get(
    "/runs/{run_id}/participation",
    response_model=APIResponse[ParticipationPageResponse],
    operation_id="backtests_get_participation",
)
@inject
async def get_participation(
    run_id: str,
    facade: Annotated[BacktestQueryFacade, FromComponent()],
    identity: str = Query(..., pattern="^[a-f0-9]{64}$"),
    trade_date: str | None = Query(None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
    status: str | None = Query(None),
    offset: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=500),
) -> APIResponse[ParticipationPageResponse]:
    """按原运行文件身份读取逐日参与明细；默认请求详情仅提供摘要。"""
    page = await run_blocking(
        facade.get_participation,
        run_id,
        identity=identity,
        trade_date=trade_date,
        status=status,
        offset=offset,
        limit=limit,
    )
    if page is None:
        raise NotFoundError(f"Run not found: {run_id}")
    return APIResponse(
        data=ParticipationPageResponse.model_validate(page),
        read_semantics="frozen_snapshot",
    )


@router.get(
    "/runs/{run_id}/trades",
    response_model=APIResponse[list[TradeResponse]],
    operation_id="backtests_get_trades",
)
@inject
async def get_trades(
    run_id: str,
    facade: Annotated[BacktestQueryFacade, FromComponent()],
    start_date: str | None = Query(None, description="起始日期(含)"),
    end_date: str | None = Query(None, description="结束日期(含)"),
    trade_date: str | None = Query(
        None,
        pattern=r"^\d{4}-\d{2}-\d{2}$",
        description="精确单日成交与逐项费用筛选(YYYY-MM-DD)",
    ),
    pagination: PaginationRequest = Depends(pagination_params),
) -> APIResponse[list[TradeResponse]]:
    """获取回测成交明细."""
    records = await run_blocking(
        facade.get_trades,
        run_id=run_id,
        start_date=start_date,
        end_date=end_date,
        trade_date=trade_date,
    )
    return paginate([to_trade_response(r) for r in records], pagination).model_copy(
        update={"read_semantics": "frozen_snapshot"}
    )


@router.get(
    "/runs/{run_id}/audit",
    response_model=APIResponse[list[AuditRecordResponse]],
    operation_id="backtests_get_audit",
)
@inject
async def get_audit(
    run_id: str,
    facade: Annotated[BacktestQueryFacade, FromComponent()],
    record_type: str | None = Query(None, description="审计记录类型筛选"),
    start_date: str | None = Query(None, description="起始日期(含)"),
    end_date: str | None = Query(None, description="结束日期(含)"),
) -> APIResponse[list[AuditRecordResponse]]:
    """获取回测审计记录."""
    rows = await run_blocking(
        facade.get_audit,
        run_id,
        record_type=record_type,
        start_date=start_date,
        end_date=end_date,
    )
    records = [to_audit_record_response(row) for row in rows]
    return APIResponse(data=records, read_semantics="frozen_snapshot")


@router.get(
    "/runs/{run_id}/report",
    response_model=APIResponse[BacktestReportResponse],
    operation_id="backtests_get_report",
)
@inject
async def get_report(
    run_id: str,
    facade: Annotated[BacktestQueryFacade, FromComponent()],
) -> APIResponse[BacktestReportResponse]:
    """获取回测报告 (backtest_report.json 元数据 + 年度派生汇总)."""
    report = await run_blocking(facade.get_report, run_id, include_yearly=True)
    if report is None:
        raise NotFoundError(f"Report not found for run: {run_id}")
    return APIResponse(
        data=BacktestReportResponse.model_validate(report),
        read_semantics="frozen_snapshot",
    )


# ---------------------------------------------------------------------------
# NAV
# ---------------------------------------------------------------------------


@router.get(
    "/runs/{run_id}/nav",
    response_model=APIResponse[list[NavPointResponse]],
    operation_id="backtests_get_nav_series",
)
@inject
async def get_nav_series(
    run_id: str,
    facade: Annotated[BacktestQueryFacade, FromComponent()],
    require_report: Annotated[
        bool, Query(description="报告缺失时拒绝读取净值")
    ] = False,
) -> APIResponse[list[NavPointResponse]]:
    """获取回测 NAV 序列."""
    if require_report and await run_blocking(facade.get_report, run_id) is None:
        raise NotFoundError(f"Report not found for run: {run_id}")
    nav_series = await run_blocking(facade.get_nav_series, run_id)
    return APIResponse(
        data=[NavPointResponse.model_validate(item) for item in nav_series],
        read_semantics="frozen_snapshot",
    )


# ---------------------------------------------------------------------------
# Benchmark
# ---------------------------------------------------------------------------


_RESP_BENCHMARK = APIResponse[BenchmarkNavResponse]


@router.get(
    "/runs/{run_id}/benchmark",
    response_model=_RESP_BENCHMARK,
    operation_id="backtests_get_benchmark",
)
@inject
async def get_benchmark(
    run_id: str,
    facade: Annotated[BacktestQueryFacade, FromComponent()],
) -> _RESP_BENCHMARK:
    """获取回测基准 NAV 序列与基准收益率."""
    nav_series, benchmark_return = await run_blocking(facade.get_benchmark, run_id)

    if nav_series is None and benchmark_return is None:
        raise NotFoundError(f"No benchmark data for run: {run_id}")

    dates: list[str] = []
    navs: list[float] = []
    if nav_series is not None:
        dates = [d for d, _ in nav_series]
        navs = [v for _, v in nav_series]

    return APIResponse(
        data=BenchmarkNavResponse(
            run_id=run_id,
            dates=dates,
            navs=navs,
            benchmark_return=pct_to_rate(benchmark_return),
        ),
        read_semantics="frozen_snapshot",
    )
